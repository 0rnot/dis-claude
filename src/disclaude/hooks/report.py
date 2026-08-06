"""Turn Claude Code hook events into queue messages.

This is where *reporting* lives. Claude does not decide to report; the hooks do.
That is the central design choice of this project, and it is why you do not need
to write "please tell the user what you are doing" in a system prompt: it cannot
be forgotten, and it cannot be overdone.

Usage (wired up by ``disclaude init``)::

    disclaude hook <EventName>       # hook payload arrives on stdin

**Absolute rule: always exit 0, and write nothing to stdout except where the
hook protocol expects it (SessionStart / UserPromptSubmit).** If the queue is
unwritable or the bot is down, Claude Code must not notice.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import sys
import time

from .. import queue as q
from ..config import load as load_config
from ..i18n import t
from ..paths import HOME
from ..paths import thread_id as env_thread_id

# ---------------------------------------------------------------- transcript

#: How long ``Stop`` waits for the transcript to be flushed. 40 x 0.1s = 4s.
_STOP_RETRY_COUNT = 40
_STOP_RETRY_WAIT = 0.1

#: Re-reads when the final line is still being written, and the gap between them.
TAIL_RETRIES = 2
TAIL_RETRY_SLEEP = 0.06

#: How much of the transcript tail to read, and how far we will grow that window.
#: Growing costs time on every hook, so we only do it when the default is proven
#: insufficient (see :func:`_tail_records_covering_turn`).
TAIL_WINDOW = 262_144
TAIL_WINDOW_MAX = 16_777_216


def _read_tail_lines(transcript_path: str, window: int = TAIL_WINDOW) -> list:
    """Split the last ``window`` bytes of the transcript into lines."""
    try:
        size = os.path.getsize(transcript_path)
        with open(transcript_path, "rb") as fh:
            if size > window:
                fh.seek(size - window)
                fh.readline()  # discard the partial line we landed in
            return fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def _last_line_complete(lines: list) -> bool:
    """Whether the last non-empty line parses as JSON."""
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            json.loads(line)
        except ValueError:
            return False
        return True
    return True  # empty file: waiting will not help


def _tail_records(transcript_path: str, window: int = TAIL_WINDOW) -> list:
    """Parsed records from the transcript tail, oldest first."""
    if not transcript_path:
        return []

    lines = _read_tail_lines(transcript_path, window)
    # At the moment ``Stop`` fires, the final line may still be mid-write.
    # Discarding it would make us report the *previous* turn's message.
    for _ in range(TAIL_RETRIES):
        if _last_line_complete(lines):
            break
        time.sleep(TAIL_RETRY_SLEEP)
        lines = _read_tail_lines(transcript_path, window)

    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        # Bare scalars and arrays turn up occasionally. Downstream code calls
        # ``rec.get()``; an AttributeError here would kill the whole report,
        # silently, because this process always exits 0.
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _turn_had_tool_error(records: list) -> bool:
    """Whether any tool call failed during the most recent turn.

    Walk backwards until a *real* user message -- the turn boundary. Tool
    results also arrive with ``role == "user"``, so a user record containing
    ``tool_result`` blocks is not a boundary. Without that distinction we would
    stop at the first record every time and never see a failure.
    """
    for rec in reversed(records):
        # Subagent conversations share the transcript. Treating a child's
        # opening message as a boundary would both truncate the parent's turn
        # and attribute the child's failures to the parent.
        if rec.get("isSidechain"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            msg = rec
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            return False  # plain user message: start of the turn
        blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
        if not blocks:
            return False
        if any(b.get("is_error") for b in blocks):
            return True
    return False


def _has_tool_activity_after(records: list, idx: int) -> bool:
    """Whether any ``tool_use`` / ``tool_result`` appears after ``idx``.

    **This is how we tell a closing message from an opening one.** A remark
    written *before* a tool call ("I'll fix that now") also sits after the last
    user message, so position alone lets it through. Reporting it means the user
    receives the preamble while the real answer -- not yet written to the
    transcript when ``Stop`` fires -- is lost for good.

    If the turn has genuinely ended, no tool records follow the final message.
    """
    for rec in records[idx + 1:]:
        if rec.get("isSidechain"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            msg = rec
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") in ("tool_use", "tool_result") for b in content
        ):
            return True
    return False


def _tail_assistant_entry(records: list) -> tuple:
    """The most recent assistant text and its index, or ``(-1, "")``.

    The index matters because it tells us whether the message belongs to *this*
    turn -- see :func:`_await_new_assistant_text`.

    **Text is not truncated here.** The bot splits at 1900 characters and
    attaches anything longer, so length is handled where the limit lives.
    """
    for i in range(len(records) - 1, -1, -1):
        rec = records[i]
        if rec.get("isSidechain"):
            continue  # a subagent's prose is not a report to the user
        msg = rec.get("message")
        if not isinstance(msg, dict):
            msg = rec
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            # **Messages that also invoke a tool are never the report.** Text and
            # tool_use appear side by side ("let me check" + Bash). Accepting one
            # satisfies the position test -- it really is after the user message --
            # and the turn gets finalised before the actual answer exists.
            if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content):
                continue
            text = "\n".join(
                str(b.get("text") or "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            )
        else:
            continue
        text = text.strip()
        if text:
            return i, text
    return -1, ""


def _last_user_turn_index(records: list) -> int:
    """Index of the most recent *real* user message, or -1."""
    for i in range(len(records) - 1, -1, -1):
        rec = records[i]
        if rec.get("isSidechain"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            msg = rec
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            continue  # tool result, not a turn boundary
        return i
    return -1


def _tail_records_covering_turn(transcript_path: str) -> list:
    """Read backwards, widening the window until the last user message is inside.

    With a fixed window, one turn of verbose tool output can push the user
    message out of view. Position-based freshness then falls back to a content
    fingerprint, and the fingerprint cannot distinguish "the closing answer"
    from "the remark written before a tool call" -- so the preamble gets
    reported and the answer disappears.

    Widening is done only when the default proves too small, four-fold at a
    time, because a bigger default would slow every hook.
    """
    window = TAIL_WINDOW
    records = _tail_records(transcript_path, window)
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return records

    while _last_user_turn_index(records) < 0 and window < size and window < TAIL_WINDOW_MAX:
        window = min(window * 4, TAIL_WINDOW_MAX)
        records = _tail_records(transcript_path, window)
    return records


#: Longest report posted inline. Anything beyond this goes out as a file.
#: The bot splits at 1900 characters, so 6000 is about four messages -- past
#: that a thread stops being something you can scroll back through.
REPORT_INLINE_LIMIT = 6000


def _open_fence(text: str) -> str:
    """The fence needed to close an unterminated code block, or ``""``.

    Counting ``` occurrences and testing parity does not work: fences of four or
    more backticks (used to wrap a block containing ```) and inline code both
    break it. This follows CommonMark instead -- only line-leading fences count,
    and a closing fence must be bare and at least as long as the opener.
    """
    marker = ""
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped.startswith("```"):
            continue
        run = len(stripped) - len(stripped.lstrip("`"))
        if not marker:
            marker = "`" * run
        elif run >= len(marker) and not stripped[run:].strip():
            marker = ""
    return marker


def _await_new_assistant_text(transcript_path: str, session_id: str) -> tuple:
    """Fetch the text to report at ``Stop``, waiting for it if necessary.

    ``Stop`` can fire before Claude Code has flushed the final assistant message.
    Reading the tail naively then yields the *previous* turn's answer: the user
    sees a repeat, and this turn's answer is lost. Nothing errors; it just looks
    like the assistant stopped replying.

    Freshness is judged by **position**: this turn's message must sit after the
    last real user message, with no tool activity following it.

    A content fingerprint is also required. Position alone lets the same text be
    re-sent when ``Stop`` fires twice (for instance after a subagent finishes),
    because the previously reported message still satisfies every positional
    test.

    When the user message falls outside the window, only the fingerprint is
    available. That path is a last resort -- :func:`_tail_records_covering_turn`
    exists to keep us out of it.
    """
    prev = str(q.read_state(session_id).get("last_report_sig") or "")
    records, text = [], ""
    for i in range(_STOP_RETRY_COUNT):
        records = _tail_records_covering_turn(transcript_path)
        idx, text = _tail_assistant_entry(records)
        sig = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest() if text else ""
        boundary = _last_user_turn_index(records)
        if boundary >= 0:
            fresh = (
                idx > boundary
                and not _has_tool_activity_after(records, idx)
                and sig != prev
            )
        else:
            fresh = bool(sig) and sig != prev
        if sig and fresh:
            q.write_state(session_id, last_report_sig=sig)
            return records, text
        if i < _STOP_RETRY_COUNT - 1:
            time.sleep(_STOP_RETRY_WAIT)

    # Only the previously reported text is available: say nothing. It already
    # reached Discord, and a duplicate is worse than silence.
    if text and hashlib.sha1(text.encode("utf-8", "replace")).hexdigest() == prev:
        return records, ""
    # Nothing new appeared in time. **Record the fingerprint anyway** -- leaving
    # state pointing at text we never reported would skew the next turn.
    if text:
        q.write_state(
            session_id,
            last_report_sig=hashlib.sha1(text.encode("utf-8", "replace")).hexdigest(),
        )
    return records, text


def _split_report(text: str) -> tuple:
    """Split a report into an inline body plus attachment descriptors.

    Truncating with ``text[:n]`` leaves the reader with a severed sentence and
    no indication that more existed. Past the limit the full text is stashed and
    the body says so explicitly.
    """
    if len(text) <= REPORT_INLINE_LIMIT:
        return text, []

    head = text[:REPORT_INLINE_LIMIT].rstrip()
    fence = _open_fence(head)
    if fence:
        head += "\n" + fence

    holder = q.stash(text, "report.md")
    if not holder:
        # Even without a stash, do not post the whole thing: at 1900 characters
        # per message a 200 KB report becomes dozens of them.
        return head + "\n\n(truncated here; the full text could not be saved)", []
    return head + f"\n\n(truncated here; the full text is attached as {holder['name']})", [holder]


def _task_subject(data: dict) -> str:
    """Pull the task name out of a ``TaskCreated`` / ``TaskCompleted`` payload.

    The real key is ``task_subject``. Several plausible alternatives are tried
    so that a future rename degrades to a different key rather than to an empty
    progress line.
    """
    for key in ("task_subject", "subject", "title"):
        v = data.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    task = data.get("task")
    if isinstance(task, dict):
        for key in ("subject", "title", "name"):
            v = task.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return ""


# ---------------------------------------------------------------- tool lines

#: Tool name -> (icon, label) for the live progress line. Unknown tools get a
#: gear; MCP tools (``mcp__server__name``) are unpacked below.
_TOOL_LOOK = {
    "Bash": ("🛠️", "bash"),
    "BashOutput": ("🛠️", "bash"),
    "Read": ("📄", "read"),
    "Write": ("✏️", "write"),
    "Edit": ("✏️", "edit"),
    "NotebookEdit": ("✏️", "edit"),
    "Glob": ("🔎", "find"),
    "Grep": ("🔎", "search"),
    "WebSearch": ("🌐", "search"),
    "WebFetch": ("🌐", "fetch"),
    "Agent": ("🧩", "agent"),
    "Task": ("🧩", "agent"),
    "Skill": ("🧩", "skill"),
}

#: Where "what did it touch" lives, per tool, in priority order.
#:
#: ``description`` deliberately precedes ``prompt``: a subagent prompt is
#: thousands of characters of instructions, and its first 120 would say nothing.
_TOOL_ARG_KEYS = (
    "command", "file_path", "pattern", "query", "url", "path",
    "notebook_path", "description", "prompt", "skill",
)

#: Longest progress line. Longer ones wrap on a phone and the display falls apart.
_TOOL_LINE_MAX = 120

#: Shapes that commonly carry secrets. Progress lines land on a phone screen, so
#: these get masked before the command is shown. **This is not exhaustive** --
#: the 120-character cut is a second, cruder line of defence.
_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(
        r"(?i)\b([a-z0-9_\-]*(?:token|secret|passwd|password|api[_\-]?key|access[_\-]?key)"
        r"[a-z0-9_\-]*)\s*[=:]\s*\S+"
    ),
    re.compile(r"(?i)(--?(?:p|password|token|secret)\b)\s+\S+"),
    re.compile(r"\b(?:sk|rk)-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@]+):[^/\s@]+@"),
)


def mask_secrets(s: str) -> str:
    """Redact anything that looks like a credential."""
    out = s
    out = _SECRET_PATTERNS[0].sub(lambda m: f"{m.group(1)} ***", out)
    out = _SECRET_PATTERNS[1].sub(lambda m: f"{m.group(1)}=***", out)
    out = _SECRET_PATTERNS[2].sub(lambda m: f"{m.group(1)} ***", out)
    for pat in _SECRET_PATTERNS[3:-1]:
        out = pat.sub("***", out)
    out = _SECRET_PATTERNS[-1].sub(lambda m: f"{m.group(1)}:***@", out)
    return out


#: Characters Discord would read as inline markup. Backslash is included in the
#: same translate call -- chained replaces would double-escape what they add.
_MD_ESCAPE = str.maketrans({c: "\\" + c for c in "\\`*_~|"})


def _agent_of(data: dict) -> dict:
    """Identify the subagent this hook fired inside, if any.

    ``agent_id`` (unique per child) and ``agent_type`` are present **only**
    within a subagent, so their absence means the parent ran the tool.

    The bot treats a blank ``agent_id`` as the parent, so empty or
    whitespace-only values must be dropped here; otherwise a child's lines would
    crowd out the parent's shared five.
    """
    out = {}
    for key in ("agent_id", "agent_type"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    return out


def _tool_line(name: str, tool_input: dict) -> str:
    """Render one tool invocation as a single progress line, or ``""``."""
    # Never raise on a malformed payload: the caller swallows exceptions, so a
    # crash here would just make the line vanish with no way to trace it.
    if not isinstance(name, str) or not name:
        return ""
    icon, label = _TOOL_LOOK.get(name, ("", ""))
    if not icon:
        if name.startswith("mcp__"):
            parts = name.split("__")
            icon, label = "🔌", parts[-1] if len(parts) > 1 else name
        else:
            icon, label = "⚙️", name

    arg = ""
    if isinstance(tool_input, dict):
        for key in _TOOL_ARG_KEYS:
            v = tool_input.get(key)
            if isinstance(v, str) and v.strip():
                arg = v.strip()
                break

    # For file tools, show the basename. The full path is long and the only
    # question being answered is "which file".
    if arg and name in ("Read", "Write", "Edit", "NotebookEdit"):
        arg = arg.replace("\\", "/").rsplit("/", 1)[-1]

    arg = " ".join(arg.split())
    # Mask before cutting; the other order can leave the head of a secret behind.
    arg = mask_secrets(arg)
    if len(arg) > _TOOL_LINE_MAX:
        arg = arg[: _TOOL_LINE_MAX - 1].rstrip() + "…"
    # Escape last, so the added backslashes do not shift the length budget.
    arg = arg.translate(_MD_ESCAPE)

    line = f"{icon} {label}"
    if arg:
        line += f": {arg}"
    return f"-# {line}"


def _title_from(text: str, limit: int = 60) -> str:
    # A whitespace-only string is truthy but ``splitlines()`` returns []. An
    # IndexError here would be swallowed and the whole event would go missing.
    lines = (text or "").strip().splitlines()
    line = lines[0].lstrip("#").strip() if lines else ""
    return line[:limit] if line else ""


# ---------------------------------------------------------------- persona


def _persona_context() -> str:
    """Additional context injected at ``SessionStart``, or ``""``.

    This is how the project handles voice: rather than rewriting reports through
    another model -- which costs an API call per message, drops list items, and
    ships your work to a third party -- the prompt is handed to Claude Code
    itself, once, at the start of the session.
    """
    name = str(load_config().get("persona", {}).get("prompt_file") or "").strip()
    if not name:
        return ""
    path = pathlib.Path(name) if os.path.isabs(name) else (HOME / name)
    try:
        body = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return body if body.strip() else ""


def _inject_context(text: str) -> None:
    """Emit additional context as the ``SessionStart`` hook result.

    stdout is read only for ``SessionStart`` and ``UserPromptSubmit``. Writing
    on any other event violates the hook contract.
    """
    if not text:
        return
    sys.stdout.write(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": text,
                }
            },
            ensure_ascii=False,
        )
    )
    sys.stdout.flush()


# ---------------------------------------------------------------- dispatch


def handle(event: str, data: dict) -> None:
    session_id = data.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or "unknown"
    cwd = data.get("cwd") or ""

    # Set by the bot when it launches a session. Its presence is what
    # distinguishes a Discord-driven session from one started by hand.
    thread_id = env_thread_id()

    common = {"session_id": session_id, "cwd": cwd, "event": event, "thread_id": thread_id}

    if event == "SessionStart":
        q.write_state(
            session_id, cwd=cwd, tasks_total=0, tasks_done=0, title="", thread_id=thread_id
        )
        # Threads are reused across jobs. A title set by hand during the last
        # job would otherwise pin the thread's name forever.
        if thread_id:
            q.write_state(f"thread-{thread_id}", title="")
        q.emit(
            "session_start",
            source=data.get("source") or "startup",
            project=os.path.basename(cwd.rstrip("/\\")) or cwd,
            **common,
        )
        # Only sessions the bot started get the persona. A terminal session's
        # output never reaches Discord, so there is nothing to shape.
        if thread_id:
            _inject_context(_persona_context())

    elif event == "UserPromptSubmit":
        prompt = (data.get("prompt") or "").strip()
        state = q.read_state(session_id)
        if not state.get("title"):
            title = _title_from(prompt)
            if title:
                q.write_state(session_id, title=title)
                q.emit("thread_title", title=title, **common)
        # A new turn begins: clear the previous turn's failure mark, or a session
        # that failed once would stay red forever.
        q.write_state(session_id, turn_failed=False)
        q.emit("user_prompt", text=prompt[:1500], **common)

    elif event == "Stop":
        records, raw = _await_new_assistant_text(data.get("transcript_path", ""), session_id)
        text, attachments = _split_report(raw)
        # Two independent signals, OR-ed. ``PostToolUseFailure`` marks state the
        # moment it happens, which catches failures older than the transcript
        # window; the transcript scan still works when that hook is not wired up.
        marked = bool(q.read_state(session_id).get("turn_failed"))
        q.emit(
            "report",
            kind="stop",
            text=text,
            attachments=attachments,
            failed=marked or _turn_had_tool_error(records),
            **common,
        )

    elif event == "StopFailure":
        q.emit(
            "report",
            kind="error",
            text=t("report.api_error", reason=data.get("error_type", "unknown")),
            **common,
        )

    elif event == "Notification":
        kind = data.get("notification_type") or data.get("matcher") or "notification"
        q.emit("report", kind=kind, text=(data.get("message") or "").strip(), **common)

    elif event == "TaskCreated":
        state = q.read_state(session_id)
        total = int(state.get("tasks_total") or 0) + 1
        done = int(state.get("tasks_done") or 0)
        subject = _task_subject(data)
        q.write_state(session_id, tasks_total=total, current=subject)
        q.emit("progress", done=done, total=total, subject=subject, **common)
        _emit_progress_title(session_id, done, total, subject, common)

    elif event == "TaskCompleted":
        state = q.read_state(session_id)
        total = int(state.get("tasks_total") or 0)
        done = int(state.get("tasks_done") or 0) + 1
        subject = _task_subject(data)
        q.write_state(session_id, tasks_done=done)
        q.emit("progress", done=done, total=total, subject=subject, done_flag=True, **common)
        _emit_progress_title(session_id, done, total, subject, common)

    elif event == "PostToolUse":
        if thread_id:
            line = _tool_line(data.get("tool_name") or "", data.get("tool_input") or {})
            if line:
                # Merge into one dict before expanding. Two ``**`` expansions
                # would raise TypeError the day ``common`` gains an agent key,
                # and the exception would be swallowed.
                q.emit("tool", line=line, **{**common, **_agent_of(data)})

    elif event == "PostToolUseFailure":
        # **``PostToolUse`` only fires on success**, so without this a failed
        # tool would never appear in the progress display at all.
        agent = _agent_of(data)
        if not agent.get("agent_id"):
            # A child's failure is not the parent turn's failure.
            q.write_state(session_id, turn_failed=True)
        if thread_id:
            line = _tool_line(data.get("tool_name") or "", data.get("tool_input") or {})
            if line:
                reason = data.get("error_type") or ""
                if data.get("is_timeout"):
                    reason = "timeout"
                elif data.get("is_interrupt"):
                    reason = "interrupted"
                mark = "⚠️ failed" + (f" ({reason})" if reason else "")
                line = (
                    line.replace("-# ", "-# " + mark + " ", 1)
                    if line.startswith("-# ")
                    else mark + " " + line
                )
                q.emit("tool", line=line, **{**common, **agent})

    elif event == "SubagentStart":
        # Show the child's line the moment it starts, not when it first calls a
        # tool -- that gap can be tens of seconds of apparent silence.
        if thread_id:
            agent = _agent_of(data)
            if agent.get("agent_id"):
                q.emit("agent_start", **{**common, **agent})

    elif event == "SubagentStop":
        # Without this, a finished child's line lingers until its TTL expires,
        # and a child that simply stayed quiet gets dropped while still alive.
        #
        # **Do nothing while ``stop_hook_active``.** Stop-family hooks can block
        # a turn through their output, and chained blocking makes the CLI bail.
        if thread_id and not data.get("stop_hook_active"):
            agent = _agent_of(data)
            if agent.get("agent_id"):
                q.emit("agent_end", **{**common, **agent})

    elif event == "PreCompact":
        # From the user's side this is where the conversation loses its memory.
        # Saying nothing makes it look like sudden amnesia.
        if thread_id:
            how = t("report.compact_manual") if data.get("trigger") == "manual" else t("report.compact_auto")
            q.emit("tell", message=t("report.compact_started", how=how), **common)

    elif event == "PostCompact":
        if thread_id:
            summary = (data.get("compact_summary") or "").strip()
            head = summary[:400] + ("…" if len(summary) > 400 else "")
            msg = t("report.compact_done")
            if head:
                msg += "\n>>> " + head
            q.emit("tell", message=msg, **common)

    elif event == "PermissionDenied":
        # The classifier stopped a tool without asking. Distinct from an approval
        # card: nobody needs to act, so this is a quiet progress line.
        if thread_id:
            line = _tool_line(data.get("tool_name") or "", data.get("tool_input") or {})
            if line:
                why = mask_secrets(str(data.get("reason") or "")).strip()
                why = why.translate(_MD_ESCAPE)[:80]
                mark = "🚫 auto-denied" + (f" ({why})" if why else "")
                line = (
                    line.replace("-# ", "-# " + mark + " ", 1)
                    if line.startswith("-# ")
                    else mark + " " + line
                )
                q.emit("tool", line=line, **{**common, **_agent_of(data)})

    elif event == "CwdChanged":
        new_cwd = data.get("new_cwd")
        if isinstance(new_cwd, str) and new_cwd.strip():
            q.write_state(session_id, cwd=new_cwd.strip())

    elif event == "SessionEnd":
        # **A nested ``claude`` invocation also emits ``SessionEnd``.** One-shot
        # commands such as ``claude mcp list`` never emit ``SessionStart``, so
        # they have no state file -- but they do inherit the thread id from the
        # environment. Forwarding that would tell the bot the thread's work is
        # over, and it would kill the tmux session out from under the real one.
        #
        # No state file means this process did not start the session, so it has
        # no standing to close it.
        if not q.state_path(session_id).exists():
            return

        state = q.read_state(session_id)
        q.emit(
            "session_end",
            reason=data.get("reason") or "other",
            tasks_done=state.get("tasks_done") or 0,
            tasks_total=state.get("tasks_total") or 0,
            **common,
        )


def _emit_progress_title(session_id: str, done: int, total: int, subject: str, common: dict) -> None:
    """Ask for a thread name carrying the task counter.

    Whether the rename actually happens is the bot's call -- Discord allows two
    per ten minutes. This only states the preferred name.
    """
    # Precedence: a name set by hand > one derived from the first prompt > the
    # task name. Ignoring the manual name would reset the thread to the first
    # prompt as soon as a task moved.
    thread_id = common.get("thread_id") or ""
    manual = q.read_state(f"thread-{thread_id}").get("title") if thread_id else ""
    state = q.read_state(session_id)
    base = str(manual or state.get("title") or subject or "working")
    label = f"[{done}/{total}] {base}" if total else base
    q.emit("thread_title", title=label[:100], soft=True, **common)


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    event = argv[0] if argv else ""
    try:
        raw = sys.stdin.read()
    except Exception:
        raw = ""
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    try:
        handle(event or data.get("hook_event_name") or "", data)
    except Exception:
        # Swallowing is correct -- raising would mark the hook failed and stop
        # the work. **But swallowing silently is untraceable**, so leave a note.
        try:
            import traceback

            log = HOME / "hook-errors.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} event={event!r}\n")
                traceback.print_exc(file=fh)
        except Exception:
            pass
    return 0
