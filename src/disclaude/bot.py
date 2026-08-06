"""The Discord side of the bridge.

One forum thread is one Claude Code session. The bot:

* launches a session when a new thread gets its first message,
* delivers subsequent messages into that session's terminal over tmux,
* drains the queue and renders reports, progress, questions and approvals,
* and answers the CLI's own permission prompt when you press a button.

Everything that touches Discord lives here. The queue format is the only
contract between this file and the hooks, so the two can be replaced
independently.
"""

from __future__ import annotations

import asyncio
import collections
import json
import time
from pathlib import Path

import discord
from discord import app_commands

from . import queue as q
from . import tmux
from .config import load as load_config
from .config import token as load_token
from .i18n import t
from .paths import ARCHIVE, ENV_THREAD_ID, HOME, INBOUND, LAUNCH, OUTBOX

# ---------------------------------------------------------------- constants

#: Discord's message limit is 2000; leave room for markers and fences.
DISCORD_LIMIT = 1900

#: How often the outbox is drained.
POLL_SECONDS = 0.4

#: On startup, queue entries older than this are dropped rather than delivered.
#: Replaying hours-old reports as though they were current creates threads for
#: work that finished long ago.
STALE_SECONDS = 300

#: Discord allows two thread renames per ten minutes. **Do not lower this.**
#: Exceeding the limit returns 429 and every later rename is dropped.
DEFAULT_RENAME_INTERVAL = 330

#: Give up re-queuing a title after this many failed thread lookups. A cache
#: miss right after startup clears in a few tries; a deleted thread never will.
TITLE_MISS_LIMIT = 3

#: Typing indicators last ten seconds. Refresh before they lapse.
TYPING_INTERVAL = 8

#: Shortest gap between progress edits; denser updates are coalesced.
PROGRESS_EDIT_MIN = 2.0

#: Lines kept in the progress message.
PROGRESS_MAX_LINES = 15
PROGRESS_TOOL_LINES = 5

#: A subagent's line is dropped after this much silence. ``SubagentStop`` covers
#: the normal case; this catches children that die without reporting.
AGENT_LINE_TTL = 90.0

#: Default lifetime of a question card, matching the MCP server's default.
DEFAULT_ASK_TTL = 1800.0

#: Let the card outlive the caller's wait slightly. Closing Discord first would
#: strand an answer pressed at the last second; the reverse costs a few seconds
#: of pointless card.
ASK_TTL_GRACE = 5.0

#: Messages coalesced into one input. Sending each as it arrives means the first
#: starts a turn and the rest land in the next one.
INPUT_COALESCE = 1.5

BUTTON_PREFIX = "dis:"
ANSWER_MODAL_PREFIX = "dis-answer:"
LONG_MODAL_ID = "dis-long"


def split_for_discord(content: str, limit: int = DISCORD_LIMIT) -> list[str]:
    """Split text into postable chunks without breaking code fences.

    Cutting at a fixed offset can drop a closing ```` ``` ````, after which
    everything that follows renders as one enormous code block. Track fence
    state and re-open across the boundary instead.
    """
    out: list[str] = []
    if not content or not content.strip():
        return out

    lines: list[str] = []
    for raw in content.split("\n"):
        if len(raw) <= limit:
            lines.append(raw)
            continue
        rest = raw
        while len(rest) > limit:
            lines.append(rest[:limit])
            rest = rest[limit:]
        lines.append(rest)

    cur: list[str] = []
    size = 0
    in_code = False
    for line in lines:
        need = len(line) + 1
        if size and size + need > limit:
            if in_code:
                cur.append("```")
            out.append("\n".join(cur))
            cur = ["```"] if in_code else []
            size = len(cur[0]) + 1 if cur else 0
        cur.append(line)
        size += need
        if line.strip().startswith("```"):
            in_code = not in_code
    if cur:
        out.append("\n".join(cur))
    return [c for c in out if c.strip()]


def truncate(s: str, limit: int) -> str:
    if not s:
        return ""
    return s if len(s) <= limit else s[: limit - 1] + "…"


class _Bounded(collections.OrderedDict):
    """A set-like mapping that forgets its oldest entries."""

    def __init__(self, cap: int):
        super().__init__()
        self.cap = cap

    def add(self, key) -> None:
        self[key] = True
        while len(self) > self.cap:
            self.popitem(last=False)


class AgentLine:
    __slots__ = ("name", "icon", "line", "touched")

    def __init__(self, name: str, icon: str, line: str, touched: float):
        self.name = name
        self.icon = icon
        self.line = line
        self.touched = touched


class Bridge(discord.Client):
    def __init__(self, cfg: dict):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

        self.cfg = cfg
        d = cfg.get("discord", {})
        self.forum_channel_id = str(d.get("forum_channel_id") or "")
        self.owner_user_id = str(d.get("owner_user_id") or "")

        th = cfg.get("thread", {})
        self.rename_interval = max(
            DEFAULT_RENAME_INTERVAL, int(th.get("rename_min_interval_sec") or DEFAULT_RENAME_INTERVAL)
        )
        self.tag_ids = {k: str(v) for k, v in (th.get("tags") or {}).items() if str(v or "").strip()}

        lc = cfg.get("launcher", {})
        self.launcher_enabled = bool(lc.get("enabled", True))
        self.default_cwd = str(lc.get("default_cwd") or "~")
        self.claude_command = str(lc.get("claude_command") or "claude")
        self.thread_for_manual = bool(lc.get("thread_for_manual_sessions", False))

        rp = cfg.get("report", {})
        self.echo_user_prompt = bool(rp.get("post_user_prompt", False))
        self.show_progress = bool(rp.get("post_progress", True))

        self.archive_keep_days = max(1, int(cfg.get("queue", {}).get("archive_after_days") or 7))

        # --- session bookkeeping ---------------------------------------
        self.threads: dict[str, str] = {}            # session id -> thread id
        self.thread_to_session: dict[str, str] = {}  # thread id -> session id
        self.launching: dict[str, float] = {}
        self.tmux_threads: set[str] = set()

        # --- input coalescing ------------------------------------------
        self.pending_input: dict[str, str] = {}
        self.input_tasks: dict[str, asyncio.Task] = {}
        self.last_send_error: dict[str, str] = {}

        # --- titles ------------------------------------------------------
        self.last_rename: dict[str, float] = {}
        self.pending_title: dict[str, str] = {}
        self.title_misses: dict[str, int] = {}
        self.current_tag: dict[str, str] = {}
        self.working_threads: set[str] = set()

        # --- progress ----------------------------------------------------
        self.progress_msg: dict[str, int] = {}
        self.progress_lines: dict[str, list[str]] = {}
        self.progress_tools: dict[str, list[str]] = {}
        self.agent_tools: dict[str, dict[str, AgentLine]] = {}
        self.agent_seq: dict[str, int] = {}
        self.last_progress_edit: dict[str, float] = {}
        self.progress_dirty: set[str] = set()
        self.progress_sending: set[str] = set()

        # --- asks --------------------------------------------------------
        self.pending_ask: dict[str, str] = {}        # thread id -> ask id
        self.permission_asks: dict[str, str] = {}    # ask id -> thread id
        self.ask_messages: dict[str, list[int]] = {}
        self.ask_timers: dict[str, asyncio.Task] = {}
        self.answered_asks = _Bounded(256)
        self.answered_ask_messages = _Bounded(2048)

        # --- presence ----------------------------------------------------
        self.last_prompt_at: dict[str, float] = {}

        self._queue_unreadable = False

    # ------------------------------------------------------------ startup

    async def setup_hook(self) -> None:
        register_commands(self)
        await self.tree.sync()
        self.recover_tmux_sessions()
        self.discard_stale_queue()
        for coro, period, name in (
            (self.drain_outbox, POLL_SECONDS, "outbox"),
            (self.flush_titles, 30, "titles"),
            (self.poke_typing, TYPING_INTERVAL, "typing"),
            (self.flush_progress, PROGRESS_EDIT_MIN, "progress"),
            (self.prune_archive, 6 * 3600, "archive"),
        ):
            self.loop.create_task(self._forever(coro, period, name))

    async def _forever(self, fn, period: float, name: str) -> None:
        """Run ``fn`` on a fixed delay, surviving anything it raises.

        **A periodic task that lets an exception escape stops running, silently.**
        A single malformed message would then freeze delivery for the whole
        process with nothing in the log. Catch ``BaseException`` short of
        cancellation, complain, and go round again.
        """
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001 - deliberate
                print(f"[dis-claude] periodic task {name!r} raised: {exc!r}")
            await asyncio.sleep(period)

    async def on_ready(self) -> None:
        print(f"[dis-claude] connected as {self.user} forum={self.forum_channel_id}")
        await self.self_check()

    async def self_check(self) -> None:
        """Say what is wrong now, rather than when someone first tries to use it."""
        problems = []
        if not self.forum_channel_id:
            problems.append("discord.forum_channel_id is not set")
        elif self.get_channel(int(self.forum_channel_id)) is None:
            problems.append(
                f"forum channel {self.forum_channel_id} was not found -- check the id, "
                "that the bot is in that server, and that it can view the channel"
            )
        if not self.owner_user_id:
            problems.append("discord.owner_user_id is empty; anyone who can see the channel could drive it")
        if not OUTBOX.is_dir():
            problems.append(f"queue directory is missing: {OUTBOX}")
        if self.launcher_enabled and not tmux.have_tmux():
            problems.append("tmux was not found; the launcher will not work")
        if problems:
            print(f"[dis-claude] self-check found {len(problems)} problem(s):")
            for p in problems:
                print(f"[dis-claude]   - {p}")
        else:
            print("[dis-claude] self-check: ok")

    def recover_tmux_sessions(self) -> None:
        """Rebuild the thread/session map from live tmux sessions.

        The map lives only in memory, but the Claude Code processes outlive this
        one. After a restart you would otherwise have running sessions that no
        Discord message can reach -- from the user's side, the thread simply
        stops working.

        Session ids cannot be recovered, so a placeholder stands in until the
        next hook arrives and :meth:`bind` replaces it.
        """
        found = 0
        for name in tmux.list_sessions():
            thread_id = name[len(tmux.SESSION_PREFIX):]
            if not thread_id.isdigit():
                continue
            self.tmux_threads.add(thread_id)
            placeholder = f"recovered-{thread_id}"
            self.threads.setdefault(placeholder, thread_id)
            self.thread_to_session.setdefault(thread_id, placeholder)
            found += 1
        if found:
            print(f"[dis-claude] recovered {found} live session(s)")

    def discard_stale_queue(self) -> None:
        """Drop queue entries written while the bot was down."""
        cutoff = time.time() - STALE_SECONDS
        dropped = 0
        try:
            entries = sorted(OUTBOX.glob("*.json"))
        except OSError:
            return
        for path in entries:
            try:
                msg = json.loads(path.read_text(encoding="utf-8"))
                if float(msg.get("ts") or 0) >= cutoff:
                    continue
            except (OSError, ValueError):
                pass
            self.archive(path)
            dropped += 1
        if dropped:
            print(f"[dis-claude] discarded {dropped} stale queue entr(ies)")

    # ------------------------------------------------------------ queue

    @staticmethod
    def archive(path: Path) -> None:
        try:
            ARCHIVE.mkdir(parents=True, exist_ok=True)
            path.replace(ARCHIVE / path.name)
        except OSError:
            try:
                path.unlink()
            except OSError:
                pass

    async def prune_archive(self) -> None:
        cutoff = time.time() - self.archive_keep_days * 86400
        removed = 0
        for directory in (ARCHIVE, LAUNCH):
            try:
                entries = list(directory.iterdir())
            except OSError:
                continue
            for path in entries:
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
                except OSError:
                    pass
        if removed:
            print(f"[dis-claude] removed {removed} old file(s)")

    async def drain_outbox(self) -> None:
        try:
            files = sorted(OUTBOX.glob("*.json"))
            if self._queue_unreadable:
                self._queue_unreadable = False
                print("[dis-claude] queue is readable again")
        except OSError as exc:
            if not self._queue_unreadable:
                self._queue_unreadable = True
                print(f"[dis-claude] cannot read the queue: {OUTBOX} ({exc})")
            return

        for path in files:
            try:
                msg = json.loads(path.read_text(encoding="utf-8"))
                await self.dispatch_message(msg)
            except Exception as exc:  # one bad message must not stop the rest
                print(f"[dis-claude] failed to handle {path.name}: {exc!r}")
            finally:
                self.archive(path)

    async def dispatch_message(self, msg: dict) -> None:
        kind = msg.get("type") or ""
        session = msg.get("session_id") or "unknown"

        # ``thread_id`` is the authoritative address. The MCP server is a child
        # process that may lack ``CLAUDE_SESSION_ID``, in which case the session
        # is "unknown" and the session map cannot resolve it.
        #
        # **Never bind "unknown".** It is shared by every session, so binding it
        # would overwrite the thread's real session id; the next hook rebinds,
        # and the two ping-pong on every message. Since binding also resets the
        # rename cooldown, that loop keeps the 330-second window permanently
        # open and the thread name stops updating entirely.
        tid = str(msg.get("thread_id") or "")
        if tid:
            bound = self.thread_to_session.get(tid)
            if session == "unknown" and bound:
                session = bound
            elif kind == "session_end" and bound and bound != session:
                # **Do not close a thread on behalf of an unbound session.**
                # A nested ``claude`` invocation emits ``SessionEnd`` too, and it
                # inherits the same thread id from the environment. Acting on it
                # would kill the tmux session the real one is running in.
                return
            elif self.threads.get(session) != tid:
                self.bind(session, tid)

        handler = {
            "session_start": self.on_session_start,
            "user_prompt": self.on_user_prompt,
            "report": self.on_report,
            "progress": self.on_progress,
            "tool": self.on_tool_line,
            "agent_start": self.on_agent_start,
            "agent_end": self.on_agent_end,
            "tell": self.on_tell,
            "ask": self.on_ask,
            "permission": self.on_ask,
            "thread_title": self.on_thread_title,
            "session_end": self.on_session_end,
        }.get(kind)
        if handler:
            await handler(session, msg)

    # ------------------------------------------------------------ threads

    def thread_of(self, session: str) -> discord.Thread | None:
        tid = self.threads.get(session)
        return self.channel_of(tid) if tid else None

    def channel_of(self, thread_id: str | None) -> discord.Thread | None:
        if not thread_id:
            return None
        ch = self.get_channel(int(thread_id))
        return ch if isinstance(ch, discord.Thread) else None

    def bind(self, session: str, thread_id: str) -> None:
        prev = self.thread_to_session.get(thread_id)
        self.thread_to_session[thread_id] = session
        if prev and prev != session:
            self.threads.pop(prev, None)
        self.threads[session] = thread_id
        # Start the rename cooldown only on the *first* bind. Creating the
        # thread already consumed one rename. Restarting it on every rebind
        # would extend the cooldown indefinitely and queued names would never
        # get out.
        if prev is None:
            self.last_rename[thread_id] = time.time()
        self.loop.create_task(self.set_tag(thread_id, "working"))

    async def on_session_start(self, session: str, msg: dict) -> None:
        prebound = str(msg.get("thread_id") or "")
        if prebound:
            self.bind(session, prebound)
            self.launching.pop(prebound, None)
            # No announcement: the user opened this thread themselves, and
            # reading the working directory back adds nothing.
            return

        # No thread id means the session was started by hand at a terminal.
        if not self.thread_for_manual:
            return
        forum = self.get_channel(int(self.forum_channel_id)) if self.forum_channel_id else None
        if not isinstance(forum, discord.ForumChannel):
            print(f"[dis-claude] forum channel not found: {self.forum_channel_id}")
            return
        project = str(msg.get("project") or "work")
        try:
            created = await forum.create_thread(
                name=truncate(f"[started] {project}", 100),
                content=t("session.opened", cwd=msg.get("cwd") or ""),
            )
        except discord.HTTPException as exc:
            print(f"[dis-claude] could not create a thread: {exc}")
            return
        self.bind(session, str(created.thread.id))

    async def on_session_end(self, session: str, msg: dict) -> None:
        thread_id = self.threads.get(session)
        done = msg.get("tasks_done") or 0
        total = msg.get("tasks_total") or 0
        summary = f"Session ended. {done}/{total} tasks." if total else "Session ended."
        await self.post(session, summary, silent=True)

        if thread_id:
            await self.set_tag(thread_id, "done")
            self.stop_typing(thread_id)
            ask_id = self.pending_ask.pop(thread_id, None)
            if ask_id:
                self.cancel_ask_timer(ask_id)
                self.permission_asks.pop(ask_id, None)
            self.forget_title(thread_id)
            self.progress_msg.pop(thread_id, None)
            self.progress_lines.pop(thread_id, None)
            self.progress_tools.pop(thread_id, None)
            self.agent_tools.pop(thread_id, None)
            self.agent_seq.pop(thread_id, None)
            task = self.input_tasks.pop(thread_id, None)
            if task:
                task.cancel()
            self.pending_input.pop(thread_id, None)
            await asyncio.to_thread(tmux.kill, thread_id)
            self.tmux_threads.discard(thread_id)
            self.thread_to_session.pop(thread_id, None)
            await self.rename_now(thread_id, truncate(
                t("session.title_done_prefix") + self.current_title_base(thread_id), 100))
        self.threads.pop(session, None)

    async def on_user_prompt(self, session: str, msg: dict) -> None:
        # A prompt means the person is present. Used to decide whether to ring.
        thread_id = self.threads.get(session)
        if thread_id:
            self.last_prompt_at[thread_id] = time.time()
            self.reset_progress(thread_id)
        if self.echo_user_prompt:
            text = str(msg.get("text") or "")
            body = "\n".join("> " + line for line in truncate(text, 1000).split("\n"))
            await self.post(session, "**Your message**\n" + body, silent=True)

    # ------------------------------------------------------------ titles

    @staticmethod
    def strip_title_prefix(name: str) -> str:
        if not name:
            return ""
        text = name.strip()
        for prefix in ("[done] ", "[完了] ", "[started] "):
            if text.startswith(prefix):
                text = text[len(prefix):]
        if text.startswith("[") and "]" in text:
            head, _, rest = text.partition("]")
            if "/" in head:
                text = rest.strip()
        return text.strip()

    def current_title_base(self, thread_id: str) -> str:
        base = self.pending_title.get(thread_id) or ""
        base = self.strip_title_prefix(base)
        if not base:
            ch = self.channel_of(thread_id)
            if ch:
                base = self.strip_title_prefix(ch.name)
        return base or "session"

    async def on_thread_title(self, session: str, msg: dict) -> None:
        title = str(msg.get("title") or "").strip()
        if not title:
            return
        thread_id = self.threads.get(session)
        if not thread_id:
            return
        due = time.time() - self.last_rename.get(thread_id, 0.0) >= self.rename_interval
        if due:
            await self.rename_now(thread_id, truncate(title, 100))
        else:
            # Keep only the newest request; the rest are already obsolete.
            self.pending_title[thread_id] = truncate(title, 100)

    async def flush_titles(self) -> None:
        for thread_id in list(self.pending_title):
            if time.time() - self.last_rename.get(thread_id, 0.0) < self.rename_interval:
                continue
            title = self.pending_title.pop(thread_id, None)
            if title:
                await self.rename_now(thread_id, title)

    async def rename_now(self, thread_id: str, title: str) -> None:
        ch = self.channel_of(thread_id)
        if ch is None:
            misses = self.title_misses.get(thread_id, 0) + 1
            self.title_misses[thread_id] = misses
            if misses < TITLE_MISS_LIMIT:
                self.pending_title.setdefault(thread_id, title)
            else:
                self.forget_title(thread_id)
            return
        self.title_misses.pop(thread_id, None)
        self.last_rename[thread_id] = time.time()
        try:
            await ch.edit(name=title)
        except discord.HTTPException as exc:
            print(f"[dis-claude] rename failed for {thread_id}: {exc}")
            self.pending_title.setdefault(thread_id, title)

    def forget_title(self, thread_id: str) -> None:
        self.pending_title.pop(thread_id, None)
        self.title_misses.pop(thread_id, None)
        self.last_rename.pop(thread_id, None)

    # ------------------------------------------------------------ tags

    async def set_tag(self, thread_id: str | None, key: str) -> None:
        """Show session state as a forum tag.

        Tags are used rather than the thread name because they are not
        rate-limited, and because they render as colour in the channel list.
        """
        if not thread_id:
            return
        # Typing state is tracked separately from tags on purpose: tags are
        # absent entirely when none are configured, and a single failed PATCH
        # would otherwise stop the typing indicator for the rest of the session.
        if key == "working":
            self.working_threads.add(thread_id)
        else:
            self.working_threads.discard(thread_id)

        tag_id = self.tag_ids.get(key)
        if not tag_id or self.current_tag.get(thread_id) == key:
            return
        ch = self.channel_of(thread_id)
        if ch is None or not isinstance(ch.parent, discord.ForumChannel):
            return
        tag = discord.utils.get(ch.parent.available_tags, id=int(tag_id))
        if tag is None:
            return
        try:
            # Exactly one tag at a time. Accumulating them produces unreadable
            # states like "working and done".
            await ch.edit(applied_tags=[tag])
            self.current_tag[thread_id] = key
        except discord.HTTPException:
            pass

    def stop_typing(self, thread_id: str | None) -> None:
        if thread_id:
            self.working_threads.discard(thread_id)

    async def poke_typing(self) -> None:
        for thread_id in list(self.working_threads):
            ch = self.channel_of(thread_id)
            if ch is None:
                continue
            try:
                await ch.typing()
            except discord.HTTPException:
                pass

    # ------------------------------------------------------------ reports

    def silent_for(self, thread_id: str | None, want_ring: bool) -> bool:
        """Whether to suppress the notification sound.

        Two axes. *What kind of message* it is (only questions and errors ring),
        and *whether the person is here* -- someone who gave an instruction two
        minutes ago is looking at the screen, and a sound tells them nothing.
        """
        if not want_ring:
            return True
        if not thread_id:
            return False
        return time.time() - self.last_prompt_at.get(thread_id, 0.0) < 300

    async def on_report(self, session: str, msg: dict) -> None:
        kind = str(msg.get("kind") or "")
        text = str(msg.get("text") or "")

        # ``Stop`` already announced the end of the turn; these would duplicate it.
        if kind in ("idle_prompt", "agent_completed"):
            return
        # Permission prompts are posted as cards by the permission hook. This
        # notification arrives *after* the user has already answered, and phrases
        # a question that can no longer be answered.
        if kind == "permission_prompt":
            return

        header = ""
        thread_id = self.threads.get(session)
        if kind == "error":
            header = t("report.error_header")
            await self.set_tag(thread_id, "error")
        elif kind == "agent_needs_input":
            header = t("report.waiting_header")
            await self.set_tag(thread_id, "waiting")
        elif kind == "stop":
            # A tool failed mid-turn: colour the tag, but **leave the heading
            # alone**. Writing "Error" on a turn that recovered makes it
            # indistinguishable from one that actually failed.
            await self.set_tag(thread_id, "error" if msg.get("failed") else "working")
            # The turn is over and the CLI is waiting for input. Keeping the
            # typing indicator up would suggest it is still thinking.
            self.stop_typing(thread_id)

        ring = kind in ("error", "agent_needs_input")
        await self.post(session, header + text, silent=self.silent_for(thread_id, ring))

        files = self.uploads_of(msg.get("attachments"))
        if files:
            # Always silent: the body already rang, and ringing again would mean
            # two notifications for one report.
            await self.send_to(session, files=files, silent=True)

    async def on_tell(self, session: str, msg: dict) -> None:
        await self.post(session, str(msg.get("message") or ""), silent=True)

    # ------------------------------------------------------------ progress

    async def on_progress(self, session: str, msg: dict) -> None:
        if not self.show_progress:
            return
        thread_id = self.threads.get(session)
        if not thread_id:
            return
        done = int(msg.get("done") or 0)
        total = int(msg.get("total") or 0)
        subject = str(msg.get("subject") or "")
        mark = "done" if msg.get("done_flag") else "start"
        lines = self.progress_lines.setdefault(thread_id, [])
        lines.append(f"`[{done}/{total}]` {mark}: {subject}")
        while len(lines) > PROGRESS_MAX_LINES:
            lines.pop(0)
        # A task moving means the tool lines below it are about the previous one.
        self.progress_tools.pop(thread_id, None)
        self.touch_progress(thread_id)

    async def on_tool_line(self, session: str, msg: dict) -> None:
        if not self.show_progress:
            return
        line = str(msg.get("line") or "")
        thread_id = self.threads.get(session)
        if not line.strip() or not thread_id:
            return

        agent_id = str(msg.get("agent_id") or "").strip()
        if agent_id:
            self.put_agent_line(thread_id, agent_id, str(msg.get("agent_type") or ""), line)
            self.touch_progress(thread_id)
            return

        # Parent tool lines are an embellishment on an existing progress message.
        # Creating one just for them would post a lone dim line into the thread.
        if thread_id not in self.progress_msg and thread_id not in self.progress_sending:
            return
        tools = self.progress_tools.setdefault(thread_id, [])
        if tools and tools[-1] == line:
            return  # collapse identical repeats
        tools.append(line)
        while len(tools) > PROGRESS_TOOL_LINES:
            tools.pop(0)
        self.touch_progress(thread_id)

    def agent_name(self, thread_id: str, agent_id: str, agent_type: str) -> tuple[str, str]:
        """Pick a display name for a subagent.

        Named agent types keep their own name. Everything else gets a number.

        **Numbering must not be derived from how many children are alive.** When
        one child expires the count drops and the next child reuses a live name.
        Increase monotonically and reset only once every child is gone.
        """
        if agent_type and agent_type not in ("general-purpose", "Agent", "Task"):
            return agent_type, "🔷"
        seq = self.agent_seq.get(thread_id, 0) + 1
        self.agent_seq[thread_id] = seq
        return f"agent {seq}", "👤"

    def put_agent_line(self, thread_id: str, agent_id: str, agent_type: str, line: str) -> None:
        by_agent = self.agent_tools.setdefault(thread_id, {})
        existing = by_agent.get(agent_id)
        if existing:
            existing.line = line
            existing.touched = time.time()
            return
        name, icon = self.agent_name(thread_id, agent_id, agent_type)
        by_agent[agent_id] = AgentLine(name, icon, line, time.time())

    async def on_agent_start(self, session: str, msg: dict) -> None:
        thread_id = self.threads.get(session)
        agent_id = str(msg.get("agent_id") or "").strip()
        if not thread_id or not agent_id:
            return
        self.put_agent_line(thread_id, agent_id, str(msg.get("agent_type") or ""), "started")
        self.touch_progress(thread_id)

    async def on_agent_end(self, session: str, msg: dict) -> None:
        thread_id = self.threads.get(session)
        agent_id = str(msg.get("agent_id") or "").strip()
        if not thread_id or not agent_id:
            return
        by_agent = self.agent_tools.get(thread_id)
        if not by_agent or by_agent.pop(agent_id, None) is None:
            return
        if not by_agent:
            self.agent_seq.pop(thread_id, None)  # everyone finished: renumber
        self.touch_progress(thread_id)

    def sweep_agent_lines(self) -> None:
        now = time.time()
        for thread_id, by_agent in list(self.agent_tools.items()):
            expired = [k for k, a in by_agent.items() if now - a.touched > AGENT_LINE_TTL]
            for key in expired:
                by_agent.pop(key, None)
            if expired:
                if not by_agent:
                    self.agent_seq.pop(thread_id, None)
                self.progress_dirty.add(thread_id)

    def reset_progress(self, thread_id: str) -> None:
        """Start a fresh progress message for a new instruction.

        Agent lines are kept: a follow-up instruction while children are running
        should not renumber them mid-turn.
        """
        self.progress_msg.pop(thread_id, None)
        self.progress_lines.pop(thread_id, None)
        self.progress_tools.pop(thread_id, None)

    def touch_progress(self, thread_id: str) -> None:
        if time.time() - self.last_progress_edit.get(thread_id, 0.0) >= PROGRESS_EDIT_MIN:
            self.progress_dirty.discard(thread_id)
            self.loop.create_task(self.push_progress(thread_id))
        else:
            self.progress_dirty.add(thread_id)

    async def flush_progress(self) -> None:
        self.sweep_agent_lines()
        for thread_id in list(self.progress_dirty):
            if time.time() - self.last_progress_edit.get(thread_id, 0.0) < PROGRESS_EDIT_MIN:
                continue
            self.progress_dirty.discard(thread_id)
            await self.push_progress(thread_id)

    def render_progress(self, thread_id: str) -> str | None:
        rows: list[str] = list(self.progress_lines.get(thread_id) or [])
        rows.extend(self.progress_tools.get(thread_id) or [])
        for agent in (self.agent_tools.get(thread_id) or {}).values():
            body = agent.line[3:] if agent.line.startswith("-# ") else agent.line
            rows.append(f"-# {agent.icon} **{agent.name}** {body}")
        if not rows:
            return None
        body = "\n".join(rows)
        while len(body) > DISCORD_LIMIT and len(rows) > 1:
            rows.pop(0)
            body = "\n".join(rows)
        return truncate(body, DISCORD_LIMIT)

    async def push_progress(self, thread_id: str) -> None:
        """Update the progress message, editing one message rather than posting.

        Posting each update buries the actual reports under a wall of
        "[1/3] start:" lines. Edits are also on a different rate-limit budget
        from thread renames, so they need no debouncing beyond the 2-second gap.
        """
        ch = self.channel_of(thread_id)
        if ch is None:
            return
        body = self.render_progress(thread_id)
        if body is None:
            return
        self.last_progress_edit[thread_id] = time.time()

        msg_id = self.progress_msg.get(thread_id)
        if msg_id is None:
            # ``drain_outbox`` handles queued messages back to back. Without this
            # guard, a second progress event arriving before the first message id
            # comes back would post a duplicate.
            if thread_id in self.progress_sending:
                self.progress_dirty.add(thread_id)
                return
            self.progress_sending.add(thread_id)
            try:
                sent = await ch.send(body, silent=True)
                self.progress_msg[thread_id] = sent.id
            except discord.HTTPException:
                pass
            finally:
                self.progress_sending.discard(thread_id)
            return

        try:
            await ch.get_partial_message(msg_id).edit(content=body)
        except discord.HTTPException:
            # Deleted, or too old to edit. A second message beats no progress.
            self.progress_msg.pop(thread_id, None)

    # ------------------------------------------------------------ asks

    async def on_ask(self, session: str, msg: dict) -> None:
        thread_id = self.threads.get(session)
        is_permission = msg.get("type") == "permission"
        question = str(msg.get("question") or "")
        context = str(msg.get("context") or "")
        ask_id = str(msg.get("id") or "")

        head = t("ask.permission_header") if is_permission else t("ask.header")
        body = head + question + (("\n" + context) if context.strip() else "")

        # Truncating would cut the closing fence off a code block and render the
        # rest of the thread as one code block. Split instead.
        chunks = split_for_discord(body)
        if not chunks:
            return

        # Buttons go on the last message only; anything earlier would leave the
        # remainder dangling after a press. Earlier parts are silent -- one card
        # should not ring once per chunk.
        for chunk in chunks[:-1]:
            await self.send_to(session, content=chunk, ask_id=ask_id, silent=True)

        colour = discord.Colour(0xE05252 if is_permission else 0x5865F2)
        embed = discord.Embed(description=chunks[-1], colour=colour)

        view = discord.ui.View(timeout=None)
        for i, opt in enumerate(msg.get("options") or []):
            if i >= 5:  # one action row holds five buttons
                break
            label = truncate(str(opt), 80)
            if not label.strip():
                continue
            danger = label.strip().lower() in ("deny", "no") or label.strip() in ("拒否", "いいえ")
            view.add_item(
                discord.ui.Button(
                    label=label,
                    style=discord.ButtonStyle.danger if danger else discord.ButtonStyle.primary,
                    custom_id=f"{BUTTON_PREFIX}{ask_id}:{i}",
                )
            )

        if thread_id:
            self.pending_ask[thread_id] = ask_id
            # Approvals are answered at the terminal prompt rather than through
            # the queue. Mark them so the button handler can tell them apart.
            if is_permission:
                self.permission_asks[ask_id] = thread_id
            await self.set_tag(thread_id, "waiting")

        # **Approval cards always ring, regardless of presence.** Someone who
        # sent an instruction and walked away would otherwise get a silent card,
        # and approvals have no expiry and no reminder by design -- if it is
        # missed, the CLI blocks forever. Question cards expire after 30 minutes;
        # these do not come back.
        silent = False if is_permission else self.silent_for(thread_id, True)
        sent = await self.send_to(
            session,
            embed=embed,
            view=view if view.children else None,
            ask_id=ask_id,
            silent=silent,
            files=self.uploads_of(msg.get("attachments")),
        )

        if sent is None:
            # The card never made it. Undo the waiting state, or the thread sits
            # "awaiting an answer" with nothing to press.
            if thread_id:
                if self.pending_ask.get(thread_id) == ask_id:
                    self.pending_ask.pop(thread_id, None)
                self.permission_asks.pop(ask_id, None)
                if thread_id in self.thread_to_session:
                    await self.set_tag(thread_id, "working")
            return

        if not is_permission and thread_id:
            ttl = float(msg.get("timeout_seconds") or 0) or DEFAULT_ASK_TTL
            self.schedule_ask_expiry(ask_id, thread_id, sent.id, ttl)

    def schedule_ask_expiry(self, ask_id: str, thread_id: str, msg_id: int, ttl: float) -> None:
        old = self.ask_timers.pop(ask_id, None)
        if old:
            old.cancel()

        async def expire() -> None:
            await asyncio.sleep(ttl + ASK_TTL_GRACE)
            if not self.claim_ask(thread_id, ask_id):
                return
            self.permission_asks.pop(ask_id, None)
            if thread_id in self.thread_to_session:
                await self.set_tag(thread_id, "working")
            ch = self.channel_of(thread_id)
            if ch is None:
                return
            try:
                await ch.get_partial_message(msg_id).edit(
                    content=t("ask.expired"), view=None
                )
            except discord.HTTPException:
                pass

        self.ask_timers[ask_id] = self.loop.create_task(expire())

    def cancel_ask_timer(self, ask_id: str) -> None:
        task = self.ask_timers.pop(ask_id, None)
        if task:
            task.cancel()

    def claim_ask(self, thread_id: str | None, ask_id: str | None) -> bool:
        """Take ownership of answering ``ask_id``. Succeeds exactly once.

        Disabling a button is a message edit, so there is a round trip during
        which it can be pressed again. Editing faster does not close that gap.

        **The test is "is this thread still waiting on that ask", not "do we
        remember answering it".** A remembered-set overflows, and an evicted
        entry makes a days-old card look unanswered, so pressing it would write
        a reply. The waiting state holds one entry per thread and clears on both
        answer and expiry, so it cannot overflow.
        """
        if not thread_id or not ask_id:
            return False
        if self.pending_ask.get(thread_id) != ask_id:
            return False
        del self.pending_ask[thread_id]
        self.answered_asks.add(ask_id)
        for mid in self.ask_messages.get(ask_id, []):
            self.answered_ask_messages.add(mid)
        return True

    async def clear_ask_messages(self, ask_id: str, thread_id: str) -> None:
        """Delete an answered approval's messages.

        Approvals are not worth re-reading, and a thread full of them buries the
        work itself. Split parts are removed too.
        """
        ids = self.ask_messages.pop(ask_id, None)
        ch = self.channel_of(thread_id)
        if not ids or ch is None:
            return
        for mid in ids:
            try:
                await ch.get_partial_message(mid).delete()
            except discord.HTTPException:
                pass

    def ask_id_of_message(self, message_id: int) -> str | None:
        """The unanswered, non-approval ask a message belongs to."""
        for ask_id, ids in self.ask_messages.items():
            if ask_id in self.permission_asks or ask_id in self.answered_asks:
                continue
            if message_id in ids:
                return ask_id
        return None

    def is_permission_message(self, message_id: int) -> bool:
        for ask_id, ids in self.ask_messages.items():
            if ask_id in self.permission_asks and message_id in ids:
                return True
        return False

    # ------------------------------------------------------------ sending

    def uploads_of(self, attachments) -> list[discord.File]:
        """Turn attachment descriptors into uploads.

        Paths are relative to the bridge home and **must stay inside it**. A
        queue message that could name any absolute path would be a way to read
        arbitrary files out of the machine.
        """
        out: list[discord.File] = []
        if not isinstance(attachments, list):
            return out
        for item in attachments:
            rel = str((item or {}).get("rel") or "")
            if not rel:
                continue
            path = (HOME / rel).resolve()
            try:
                path.relative_to(HOME.resolve())
            except ValueError:
                print(f"[dis-claude] refusing attachment outside the home directory: {rel}")
                continue
            if not path.is_file():
                continue
            try:
                out.append(discord.File(path, filename=str(item.get("name") or path.name)))
            except OSError:
                continue
            if len(out) >= 10:  # Discord's per-message limit
                break
        return out

    async def post(self, session: str, content: str, silent: bool = False) -> None:
        if not content or not content.strip():
            return
        chunks = split_for_discord(content)
        for i, chunk in enumerate(chunks):
            last = i == len(chunks) - 1
            await self.send_to(session, content=chunk, silent=silent or not last)

    async def send_to(
        self,
        session: str,
        content: str | None = None,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
        files: list[discord.File] | None = None,
        ask_id: str | None = None,
        silent: bool = False,
    ) -> discord.Message | None:
        ch = self.thread_of(session)
        if ch is None:
            return None
        try:
            sent = await ch.send(
                content=content,
                embed=embed,
                view=view,
                files=files or [],
                silent=silent,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            print(f"[dis-claude] send failed: {exc}")
            return None
        if ask_id:
            self.ask_messages.setdefault(ask_id, []).append(sent.id)
        return sent

    # ------------------------------------------------------------ input

    def owner_ok(self, user_id: int) -> bool:
        return not self.owner_user_id or str(user_id) == self.owner_user_id

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not isinstance(message.channel, discord.Thread):
            return
        if not self.owner_ok(message.author.id):
            return
        thread = message.channel
        if thread.parent is None or str(thread.parent.id) != self.forum_channel_id:
            return

        thread_id = str(thread.id)
        content = message.content or ""

        # 1) An outstanding question takes the message as its answer.
        #
        # Claim the ask first, exactly as the button path does. Failing to claim
        # means it was already answered or has expired -- expiry can race with an
        # answer -- so fall through and treat the text as a new instruction.
        ask_id = self.pending_ask.get(thread_id)
        if ask_id and self.claim_ask(thread_id, ask_id):
            self.cancel_ask_timer(ask_id)
            if self.permission_asks.pop(ask_id, None):
                text = content.strip().lower()
                allow = not (
                    text.startswith(("no", "deny", "n "))
                    or text in ("n", "no", "deny")
                    or content.strip().startswith(("拒否", "いや", "だめ"))
                )
                await asyncio.to_thread(
                    tmux.send_keys, thread_id, ["Enter"] if allow else ["Escape"]
                )
                await self.set_tag(thread_id, "working")
                await self.clear_ask_messages(ask_id, thread_id)
            else:
                self.ask_messages.pop(ask_id, None)
                q.write_reply(ask_id, content, "answer")
            try:
                await message.add_reaction("✅")
            except discord.HTTPException:
                pass
            return

        # 2) No session here yet: this message starts one.
        if thread_id not in self.thread_to_session:
            if not content.strip():
                return
            await self.launch_session(thread, content)
            return

        # 3) Live session: deliver as terminal input.
        body = content + await self.stash_attachments(message.attachments)
        if not body.strip():
            return
        try:
            await message.add_reaction("⌨️")
        except discord.HTTPException:
            pass
        self.queue_input(thread_id, body)

    def queue_input(self, thread_id: str, body: str) -> None:
        """Buffer input briefly so a burst of messages arrives as one instruction.

        Slash commands are never buffered: mixing ``/compact`` into surrounding
        prose changes what it means, and it should take effect immediately.
        """
        if body.strip().startswith("/"):
            self.loop.create_task(self._flush_then_deliver(thread_id, body))
            return
        prev = self.pending_input.get(thread_id)
        self.pending_input[thread_id] = (prev + "\n" + body) if prev else body
        task = self.input_tasks.pop(thread_id, None)
        if task:
            task.cancel()

        async def later() -> None:
            try:
                await asyncio.sleep(INPUT_COALESCE)
            except asyncio.CancelledError:
                return
            await self.flush_input(thread_id)

        self.input_tasks[thread_id] = self.loop.create_task(later())

    async def _flush_then_deliver(self, thread_id: str, body: str) -> None:
        await self.flush_input(thread_id)
        await self.deliver_input(thread_id, body)

    async def flush_input(self, thread_id: str) -> None:
        task = self.input_tasks.pop(thread_id, None)
        if task and not task.done():
            task.cancel()
        body = self.pending_input.pop(thread_id, None)
        if body and body.strip():
            await self.deliver_input(thread_id, body)

    async def deliver_input(self, thread_id: str, body: str) -> None:
        ok, why = await asyncio.to_thread(tmux.send_line, thread_id, body)
        ch = self.channel_of(thread_id)
        if not ok:
            if ch is not None:
                await ch.send(
                    t("input.send_failed", reason=why or t("input.no_tmux")),
                    suppress_embeds=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            return
        # A slash command produces no assistant message, so nothing would reach
        # Discord. Show the screen instead.
        if body.strip().startswith("/") and ch is not None:
            await asyncio.sleep(2)
            await self.post_pane_to_thread(thread_id, 25)

    async def stash_attachments(self, attachments) -> str:
        """Save Discord attachments locally and return the paths to append.

        Claude receives **the path only**. Inlining the contents breaks on
        images and binaries, and truncates anything long.
        """
        if not attachments:
            return ""
        parts = []
        INBOUND.mkdir(parents=True, exist_ok=True)
        for att in attachments:
            safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in att.filename)
            name = f"{int(time.time() * 1000)}-{safe}"
            try:
                await att.save(INBOUND / name)
                parts.append("\n" + str(INBOUND / name))
            except (discord.HTTPException, OSError) as exc:
                print(f"[dis-claude] could not save {att.filename}: {exc}")
                parts.append(t("input.attachment_failed", name=att.filename))
        return t("input.attachments_header") + "".join(parts) if parts else ""

    # ------------------------------------------------------------ launching

    def cwd_for(self, thread: discord.Thread) -> str:
        """``cwd:/path`` at the start of the thread name overrides the default."""
        name = (thread.name or "").strip()
        if name.startswith("cwd:"):
            path = name[4:].strip().split(" ", 1)[0]
            if path:
                return path
        return self.default_cwd

    async def launch_session(self, thread: discord.Thread, first_prompt: str) -> None:
        thread_id = str(thread.id)
        if not self.launcher_enabled:
            await thread.send(t("session.launcher_disabled"))
            return
        if thread_id in self.launching:
            return
        self.launching[thread_id] = time.time()

        ok, why = await asyncio.to_thread(
            tmux.launch,
            thread_id,
            self.cwd_for(thread),
            self.claude_command,
            first_prompt,
            ENV_THREAD_ID,
        )
        if not ok:
            self.launching.pop(thread_id, None)
            await thread.send(t("session.launch_error", error=why))
            return
        self.tmux_threads.add(thread_id)

        async def watchdog() -> None:
            await asyncio.sleep(90)
            if self.launching.pop(thread_id, None) and thread_id not in self.thread_to_session:
                await thread.send(t("session.launch_failed"))

        self.loop.create_task(watchdog())

    # ------------------------------------------------------------ screen

    async def post_pane_to_thread(self, thread_id: str, lines: int, note: str = "") -> None:
        pane = await asyncio.to_thread(tmux.capture_pane, thread_id, lines)
        ch = self.channel_of(thread_id)
        if ch is None or not pane or not pane.strip():
            return
        await ch.send(pane_body(pane, note), silent=True)

    # ------------------------------------------------------------ buttons

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Handle approval and question buttons.

        Views are never registered with the client, so every component
        interaction lands here. That is deliberate: a restart clears the pending
        state, and this way an orphaned card gets a clear "already answered"
        instead of Discord's opaque "interaction failed".
        """
        if interaction.type is not discord.InteractionType.component:
            return
        custom_id = (interaction.data or {}).get("custom_id") or ""
        if not custom_id.startswith(BUTTON_PREFIX):
            return
        if not self.owner_ok(interaction.user.id):
            await interaction.response.send_message(t("cmd.owner_only"), ephemeral=True)
            return

        parts = custom_id.split(":", 2)
        if len(parts) < 2:
            return
        ask_id = parts[1]
        thread_id = str(interaction.channel_id)
        label = ""
        for row in (interaction.message.components if interaction.message else []):
            for child in getattr(row, "children", []):
                if getattr(child, "custom_id", None) == custom_id:
                    label = getattr(child, "label", "") or ""

        # Handled before the approval branch so a re-pressed approval card does
        # not fall through and get written as a reply.
        if not self.claim_ask(thread_id, ask_id):
            await interaction.response.send_message(t("ask.already_answered"), ephemeral=True)
            return
        self.cancel_ask_timer(ask_id)

        if self.permission_asks.pop(ask_id, None):
            await interaction.response.defer()
            await self.clear_ask_messages(ask_id, thread_id)
            # The thing waiting for an answer is the CLI's own prompt, not the
            # queue. Send the keystroke it is expecting:
            #
            #   allow -> Enter  (the cursor already sits on "1. Yes")
            #   deny  -> Escape (the prompt itself says "Esc to cancel")
            #
            # Typing a number would break as soon as the option list changes;
            # Enter and Escape work whatever the choices are.
            allow = label.strip().lower() not in ("deny", "no") and label.strip() not in ("拒否",)
            await self.set_tag(thread_id, "working")
            ok, _ = await asyncio.to_thread(
                tmux.send_keys, thread_id, ["Enter"] if allow else ["Escape"]
            )
            if not ok:
                ch = self.channel_of(thread_id)
                if ch is not None:
                    await ch.send(t("ask.not_delivered"))
            return

        # A question: disable the buttons for appearance, then write the reply.
        # ``claim_ask`` is what actually prevents a double answer.
        try:
            await interaction.response.edit_message(view=None)
        except discord.HTTPException:
            pass
        self.ask_messages.pop(ask_id, None)
        await self.set_tag(thread_id, "working")
        q.write_reply(ask_id, label, "answer")
        try:
            await interaction.followup.send(t("ask.answer_prefix") + label)
        except discord.HTTPException:
            pass


def pane_body(pane: str, note: str = "") -> str:
    head = (note + "\n") if note else ""
    return head + "```\n" + truncate(pane, 1800) + "\n```"


# ---------------------------------------------------------------- commands


class LongModal(discord.ui.Modal):
    """Multi-line input. A slash-command option cannot contain newlines."""

    def __init__(self, bridge: Bridge, ask_id: str | None = None):
        title = t("modal.answer_title") if ask_id else t("modal.long_title")
        super().__init__(title=title, custom_id=(ANSWER_MODAL_PREFIX + ask_id) if ask_id else LONG_MODAL_ID)
        self.bridge = bridge
        self.ask_id = ask_id
        self.body = discord.ui.TextInput(
            label=t("modal.answer_label") if ask_id else t("modal.input_label"),
            style=discord.TextStyle.paragraph,
            placeholder=t("modal.answer_placeholder") if ask_id else t("modal.input_placeholder"),
            required=True,
            max_length=4000,
        )
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        text = str(self.body.value or "")
        thread_id = str(interaction.channel_id)
        if not text.strip():
            await interaction.response.send_message(t("input.empty"), ephemeral=True)
            return

        if self.ask_id:
            if not self.bridge.claim_ask(thread_id, self.ask_id):
                await interaction.response.send_message(t("ask.already_answered"), ephemeral=True)
                return
            self.bridge.cancel_ask_timer(self.ask_id)
            self.bridge.ask_messages.pop(self.ask_id, None)
            await self.bridge.set_tag(thread_id, "working")
            q.write_reply(self.ask_id, text, "answer")
            await interaction.response.send_message(
                t("ask.answer_prefix") + truncate(text, 1500),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        if thread_id not in self.bridge.thread_to_session:
            await interaction.response.send_message(t("session.none_here"), ephemeral=True)
            return
        await interaction.response.defer()
        ok, why = await asyncio.to_thread(tmux.send_line, thread_id, text)
        if ok:
            await interaction.followup.send(
                t("input.sent", body=truncate(text, 1500)),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            await interaction.followup.send(
                t("input.send_failed", reason=why or t("input.no_tmux")), ephemeral=True
            )


def register_commands(bridge: Bridge) -> None:
    tree = bridge.tree

    async def guard(interaction: discord.Interaction) -> bool:
        if bridge.owner_ok(interaction.user.id):
            return True
        await interaction.response.send_message(t("cmd.owner_only"), ephemeral=True)
        return False

    @tree.command(name="cc", description="Send a message to Claude Code")
    @app_commands.describe(text="Your message, or an answer to a pending question")
    async def cc(interaction: discord.Interaction, text: str) -> None:
        if not await guard(interaction):
            return
        thread_id = str(interaction.channel_id)
        ask_id = bridge.pending_ask.get(thread_id)
        if ask_id and bridge.claim_ask(thread_id, ask_id):
            bridge.cancel_ask_timer(ask_id)
            bridge.ask_messages.pop(ask_id, None)
            q.write_reply(ask_id, text, "answer")
            await interaction.response.send_message(t("ask.answer_prefix") + truncate(text, 1500))
            return
        if thread_id not in bridge.thread_to_session:
            await interaction.response.send_message(t("session.none_here"), ephemeral=True)
            return
        await interaction.response.defer()
        ok, why = await asyncio.to_thread(tmux.send_line, thread_id, text)
        if not ok:
            await interaction.followup.send(
                t("input.send_failed", reason=why or t("input.no_tmux")), ephemeral=True
            )
            return
        await asyncio.sleep(2)
        pane = await asyncio.to_thread(tmux.capture_pane, thread_id, 25)
        await interaction.followup.send(pane_body(pane or "", "Sent.") if pane else "Sent.")

    @tree.command(name="cc-long", description="Write a longer message in a dialog")
    async def cc_long(interaction: discord.Interaction) -> None:
        if not await guard(interaction):
            return
        await interaction.response.send_modal(LongModal(bridge))

    @tree.command(name="cc-status", description="Show running Claude Code sessions")
    async def cc_status(interaction: discord.Interaction) -> None:
        if not await guard(interaction):
            return
        lines = [t("cmd.status_header")]
        if not bridge.threads:
            lines.append(t("cmd.status_none"))
        else:
            for _session, tid in bridge.threads.items():
                state = t("cmd.status_waiting") if tid in bridge.pending_ask else t("cmd.status_working")
                extra = "" if tid in bridge.tmux_threads else t("cmd.status_no_input")
                lines.append(f"- <#{tid}> {state}{extra}")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @tree.command(name="cc-screen", description="Show the terminal screen")
    @app_commands.describe(lines="How many lines (default 30, max 60)")
    async def cc_screen(interaction: discord.Interaction, lines: int = 30) -> None:
        if not await guard(interaction):
            return
        await interaction.response.defer()
        pane = await asyncio.to_thread(
            tmux.capture_pane, str(interaction.channel_id), max(5, min(lines, 60))
        )
        await interaction.followup.send(pane_body(pane) if pane else t("cmd.no_screen"))

    @tree.command(name="cc-cmd", description="Run a Claude Code slash command (compact, model, clear...)")
    @app_commands.describe(name="Command name; the leading / is not needed")
    async def cc_cmd(interaction: discord.Interaction, name: str) -> None:
        if not await guard(interaction):
            return
        cmd = name.strip().lstrip("/")
        if not cmd:
            await interaction.response.send_message(t("cmd.empty_command"), ephemeral=True)
            return
        thread_id = str(interaction.channel_id)
        await interaction.response.defer()
        ok, why = await asyncio.to_thread(tmux.send_line, thread_id, "/" + cmd)
        if not ok:
            await interaction.followup.send(t("cmd.send_failed"), ephemeral=True)
            return
        # These open a TUI and produce no assistant message, so nothing would
        # otherwise appear. Show the screen.
        await asyncio.sleep(2)
        pane = await asyncio.to_thread(tmux.capture_pane, thread_id, 30)
        await interaction.followup.send(
            pane_body(pane or "", t("cmd.sent_command", name=cmd))
        )

    @tree.command(name="cc-key", description="Send raw keys to the terminal (Down Down Enter)")
    @app_commands.describe(keys="tmux key names, space separated")
    async def cc_key(interaction: discord.Interaction, keys: str) -> None:
        if not await guard(interaction):
            return
        parts = keys.split()
        if not parts:
            await interaction.response.send_message(t("cmd.empty_keys"), ephemeral=True)
            return
        thread_id = str(interaction.channel_id)
        await interaction.response.defer()
        ok, _ = await asyncio.to_thread(tmux.send_keys, thread_id, parts)
        if not ok:
            await interaction.followup.send(t("cmd.send_failed"), ephemeral=True)
            return
        await asyncio.sleep(1)
        pane = await asyncio.to_thread(tmux.capture_pane, thread_id, 30)
        await interaction.followup.send(pane_body(pane or "", t("cmd.sent_keys", keys=keys)))

    @tree.command(name="cc-stop", description="Interrupt what Claude Code is doing (Ctrl-C)")
    async def cc_stop(interaction: discord.Interaction) -> None:
        if not await guard(interaction):
            return
        thread_id = str(interaction.channel_id)
        await interaction.response.defer()
        ok, _ = await asyncio.to_thread(tmux.send_keys, thread_id, ["C-c"])
        if not ok:
            await interaction.followup.send(t("cmd.send_failed"), ephemeral=True)
            return
        await asyncio.sleep(1)
        pane = await asyncio.to_thread(tmux.capture_pane, thread_id, 30)
        await interaction.followup.send(pane_body(pane or "", t("cmd.interrupted")))

    @tree.command(name="cc-diff", description="Show git diff in the session's working directory")
    async def cc_diff(interaction: discord.Interaction) -> None:
        if not await guard(interaction):
            return
        thread_id = str(interaction.channel_id)
        await interaction.response.defer()
        cwd = await asyncio.to_thread(tmux.pane_cwd, thread_id)
        if not cwd:
            await interaction.followup.send(t("cmd.no_cwd"), ephemeral=True)
            return

        def run_diff() -> tuple[int, str]:
            import subprocess

            try:
                proc = subprocess.run(
                    ["git", "-C", cwd, "diff", "--stat", "--patch"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=30,
                    check=False,
                )
            except (subprocess.TimeoutExpired, OSError):
                return 1, ""
            return proc.returncode, proc.stdout.decode("utf-8", "replace")

        code, diff = await asyncio.to_thread(run_diff)
        if code != 0:
            await interaction.followup.send(t("cmd.diff_failed"), ephemeral=True)
            return
        if not diff.strip():
            await interaction.followup.send(t("cmd.diff_empty"))
            return
        if len(diff) <= DISCORD_LIMIT - 32:
            await interaction.followup.send("```diff\n" + diff + "\n```")
            return
        holder = q.stash(diff, "diff.patch")
        files = bridge.uploads_of([holder]) if holder else []
        await interaction.followup.send(f"`git diff` in `{cwd}`", files=files)

    @tree.command(name="cc-end", description="End the session in this thread")
    async def cc_end(interaction: discord.Interaction) -> None:
        if not await guard(interaction):
            return
        thread_id = str(interaction.channel_id)
        if thread_id not in bridge.tmux_threads:
            await interaction.response.send_message(t("session.no_session_to_end"), ephemeral=True)
            return
        await interaction.response.defer()
        await asyncio.to_thread(tmux.kill, thread_id)
        bridge.tmux_threads.discard(thread_id)
        session = bridge.thread_to_session.pop(thread_id, None)
        if session:
            bridge.threads.pop(session, None)
        bridge.pending_ask.pop(thread_id, None)
        await interaction.followup.send(t("session.ended"))

    @tree.context_menu(name="Answer this")
    async def ctx_answer(interaction: discord.Interaction, message: discord.Message) -> None:
        """Answer a question card you did not press a button on.

        Buttons only offer the choices that existed when the card was posted;
        this works on any message, at any time.
        """
        if not await guard(interaction):
            return
        thread_id = str(interaction.channel_id)
        if thread_id not in bridge.thread_to_session:
            await interaction.response.send_message(t("session.none_here"), ephemeral=True)
            return
        ask_id = bridge.ask_id_of_message(message.id)
        if ask_id is None:
            # Rejecting these matters: otherwise a plain instruction dialog opens
            # silently, and the user sends a new instruction to the terminal
            # believing they answered an old question.
            if message.id in bridge.answered_ask_messages:
                await interaction.response.send_message(t("ask.already_answered"), ephemeral=True)
                return
            if bridge.is_permission_message(message.id):
                await interaction.response.send_message(t("ask.use_buttons"), ephemeral=True)
                return
        await interaction.response.send_modal(LongModal(bridge, ask_id))

    @tree.context_menu(name="Interrupt")
    async def ctx_interrupt(interaction: discord.Interaction, message: discord.Message) -> None:
        if not await guard(interaction):
            return
        thread_id = str(interaction.channel_id)
        await interaction.response.defer(ephemeral=True)
        ok, _ = await asyncio.to_thread(tmux.send_keys, thread_id, ["C-c"])
        await interaction.followup.send(
            t("cmd.interrupted") if ok else t("cmd.send_failed"), ephemeral=True
        )


def run() -> int:
    cfg = load_config()
    tok = load_token(cfg)
    if not tok:
        print("[dis-claude] no bot token. Set DISCORD_TOKEN or discord.token in config.json.")
        return 2
    if not cfg.get("discord", {}).get("forum_channel_id"):
        print("[dis-claude] discord.forum_channel_id is not set. Run `disclaude init` first.")
        return 2
    q.ensure_dirs()
    bridge = Bridge(cfg)
    bridge.run(tok, log_handler=None)
    return 0
