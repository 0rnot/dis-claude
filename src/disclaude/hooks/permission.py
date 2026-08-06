"""The ``PermissionRequest`` hook: decide, and tell Discord when you cannot.

**Policy: allow by default; stop only when a destructive action points at
somewhere you cannot rebuild.**

Confirming everything is what breaks approval. Once a person taps "allow"
twenty times a day they stop reading, and the twenty-first -- the one that
mattered -- gets the same reflex. Asking rarely is what keeps each request
meaningful. That is a deliberate trade, and ``permission.auto_allow: false``
restores the ask-for-everything behaviour if you disagree.

Three outcomes:

1. not destructive                     -> allow, silently
2. destructive, unprotected target     -> allow (``rm -rf ./build`` in a repo)
3. destructive **and** protected       -> ask. The terminal shows its normal
   prompt; Discord gets a card whose buttons answer that prompt over tmux.

Catastrophic shapes (``rm -rf /``, ``rm -rf $VAR/``, ``mkfs``) always ask,
whatever path they name.

**Fail-safe rules, in order of importance:**

* Uncertainty means *ask*. A missing config, an exception, an unparseable
  command -- none of them produce an allow. Allow is returned only when
  something is affirmatively judged safe.
* The hook decides on its own and **never waits for Discord**. If the bot is
  down, work continues at the terminal exactly as it would without this project.
* Silence is never consent. A card that nobody presses stays unanswered.
"""

from __future__ import annotations

import json
import os
import re
import sys

from .. import queue as q
from ..config import load as load_config
from ..i18n import t
from ..paths import HOME
from ..paths import thread_id as env_thread_id

# ---------------------------------------------------------------- targets


def _default_protected() -> list[str]:
    """Default protected paths. **Never hard-code absolute machine paths.**

    An absolute path from the author's machine matches nothing on yours, and a
    protection that matches nothing fails *open* -- silently, with no error.
    Home-relative paths travel; so does the bridge's own home directory.
    """
    out = ["~/.ssh", "~/.gnupg", "~/.claude"]
    try:
        out.insert(0, str(HOME))
    except Exception:
        pass
    return out


DEFAULT_PROTECTED = _default_protected()

#: Narrower than ``protected_paths``: plain writes here are worth confirming.
DEFAULT_SYSTEM = ["/etc", "/usr", "/boot", "~/.ssh", "~/.gnupg"]

# ---------------------------------------------------------------- detection

#: Destructive shapes. A hit sends us on to ask *where* it points.
DESTRUCTIVE = (
    (re.compile(r"\brm\b[^|;&]*?\s-[a-zA-Z]*[rf]"), "rm -r / -f"),
    (re.compile(r"\bshred\b"), "shred"),
    (re.compile(r"\bdd\b[^|;&]*?\bof="), "dd of="),
    (re.compile(r"\bmkfs(\.\w+)?\b"), "mkfs"),
    (re.compile(r"\b(shutdown|reboot|poweroff|halt)\b"), "system shutdown"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "git reset --hard"),
    (re.compile(r"\bgit\s+clean\b[^|;&]*?\s-[a-zA-Z]*[fdx]"), "git clean -fd"),
    (re.compile(r"\bgit\s+push\b[^|;&]*?--force(?!-with-lease)"), "git push --force"),
    (re.compile(r"\bgit\s+branch\b[^|;&]*?\s-D\b"), "git branch -D"),
    (re.compile(r"\bchmod\b[^|;&]*?\s-[a-zA-Z]*R"), "chmod -R"),
    (re.compile(r"\bchown\b[^|;&]*?\s-[a-zA-Z]*R"), "chown -R"),
    (re.compile(r"\btruncate\b[^|;&]*?-s\s*0"), "truncate -s 0"),
    (re.compile(r"\bmv\b[^|;&]*?\s/dev/null\b"), "mv to /dev/null"),
    (re.compile(r"\b(DROP\s+(TABLE|DATABASE)|TRUNCATE\s+TABLE)\b", re.I), "SQL DROP"),
    (re.compile(r"\bDELETE\s+FROM\b(?![^;]*\bWHERE\b)", re.I), "DELETE without WHERE"),
)

#: Always ask, whatever the path. These are the accident, not a risk of one.
CATASTROPHIC = (
    (
        re.compile(r"\brm\b[^|;&]*?\s-[a-zA-Z]*[rf][a-zA-Z]*\s+(-{1,2}\S+\s+)*/\s*(?:$|[;&|])"),
        "rm -rf / (filesystem root)",
    ),
    (
        re.compile(r"\brm\b[^|;&]*?\s+[\"']?\$\{?\w+\}?/"),
        "rm -rf $VAR/ (deletes / when the variable is empty)",
    ),
    (
        re.compile(r"\brm\b[^|;&]*?\s-[a-zA-Z]*[rf][a-zA-Z]*\s+~/?\s*(?:$|[;&|])"),
        "rm -rf ~ (entire home directory)",
    ),
    # Catches both ``> /dev/sda`` and ``dd of=/dev/sda``. Writing to a block
    # device is unrecoverable regardless of whether the path is "protected".
    (
        re.compile(r"(?:>\s*|\bof=)/dev/(sd|nvme|hd|vd|mmcblk)\w"),
        "direct write to a block device",
    ),
    (re.compile(r":\(\)\s*\{[^}]*\|[^}]*&[^}]*\}\s*;?\s*:"), "fork bomb"),
    (re.compile(r"\bmkfs(\.\w+)?\b"), "mkfs (format)"),
)


def _norm(text: str) -> str:
    """Normalise path spelling for comparison (``C:\\Foo`` and ``/mnt/c/foo``)."""
    tx = (text or "").replace("\\", "/").lower()
    return re.sub(r"\b([a-z]):/", lambda m: f"/mnt/{m.group(1)}/", tx)


def _expand(paths) -> list[tuple[str, str]]:
    """Return ``(normalised, as-written)`` pairs.

    Matching uses the lowercased form, but **the user is shown the original**.
    Displaying the normalised form would print paths that do not exist.
    """
    out = []
    for p in paths or []:
        if not isinstance(p, str) or not p.strip():
            continue
        raw = p.strip()
        norm = _norm(os.path.expandvars(os.path.expanduser(raw))).rstrip("/")
        if norm:
            out.append((norm, raw))
    return out


def _norm_text(text: str) -> str:
    """Normalise a command string, **expanding ``~`` first**.

    Protected paths are expanded to absolutes by :func:`_expand`, so a command
    still spelled with ``~`` would never match one. That gap made ``rm -rf
    ~/.ssh`` register as unprotected.
    """
    home = os.path.expanduser("~")
    expanded = re.sub(r"(?<![\w/~])~/", home + "/", text or "")
    return _norm(expanded)


def mentions(text: str, protected: list[tuple[str, str]]) -> str | None:
    """Whether a protected path appears in the command. Returns it as written."""
    low = _norm_text(text)
    for norm, raw in protected:
        if norm in low:
            return raw
    return None


def resides_in(path: str, protected: list[tuple[str, str]]) -> str | None:
    """Whether ``path`` itself sits under a protected path. Also used for cwd."""
    if not path:
        return None
    ap = _norm(os.path.abspath(os.path.expanduser(path))).rstrip("/")
    for norm, raw in protected:
        if ap == norm or ap.startswith(norm + "/"):
            return raw
    return None


# ---------------------------------------------------------------- rendering


def summarize(tool_name: str, tool_input: dict) -> tuple[str, list]:
    """Render the request so a person can actually judge it.

    **Built regardless of the decision.** Anything sent to Discord must show
    what is being approved. Preamble can go; the command and the path cannot.

    **Long content is attached rather than cut.** Fifteen lines of a diff is not
    enough to approve a write.
    """
    attachments = []

    def attach(content: str, name: str) -> None:
        got = q.stash(content, name)
        if got:
            attachments.append(got)

    if tool_name == "Bash":
        cmd = tool_input.get("command", "") or "(no command)"
        desc = (tool_input.get("description") or "").strip()
        shown = cmd
        if len(cmd) > q.STASH_THRESHOLD:
            attach(cmd, "command.sh")
            shown = cmd[: q.STASH_THRESHOLD] + "\n... (full text attached)"
        body = f"```bash\n{shown}\n```"
        return ((desc + "\n" + body) if desc else body), attachments

    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        fp = tool_input.get("file_path") or "(unknown path)"
        out = [f"```\n{fp}\n```"]
        body = tool_input.get("content") or tool_input.get("new_string") or ""
        if isinstance(body, str) and body.strip():
            lines = body.splitlines()
            if len(lines) > 15 or len(body) > q.STASH_THRESHOLD:
                attach(body, _attach_name(fp))
                head = "\n".join(lines[:15])[: q.STASH_THRESHOLD]
                out.append(
                    f"```\n{head}\n...\n```\n"
                    f"{len(lines)} lines in total; the full text is attached."
                )
            else:
                out.append(f"```\n{body}\n```")
        return "\n".join(out), attachments

    dumped = json.dumps(tool_input, ensure_ascii=False, indent=2)
    if len(dumped) > q.STASH_THRESHOLD:
        attach(dumped, "tool_input.json")
        dumped = dumped[: q.STASH_THRESHOLD] + "\n... (full text attached)"
    return f"```json\n{dumped}\n```", attachments


def _attach_name(file_path: str) -> str:
    base = os.path.basename((file_path or "").replace("\\", "/")).strip()
    return base or "content.txt"


_warned = False


def _warn_missing(protected) -> None:
    """Report protected paths that do not exist, once.

    **A protected path that matches nothing fails silently.** This is the only
    place that can catch "you think you are protected and you are not" after a
    machine move.
    """
    global _warned
    if _warned:
        return
    _warned = True
    missing = [
        raw
        for _, raw in protected
        if not os.path.exists(os.path.expandvars(os.path.expanduser(raw)))
    ]
    if missing:
        print(
            "[dis-claude] protected paths do not exist: "
            + " / ".join(missing)
            + " -- check permission.protected_paths in config.json",
            file=sys.stderr,
        )


def decide(tool_name: str, tool_input: dict, cwd: str, cfg: dict) -> tuple[str, str]:
    """Return ``(decision, reason)`` where decision is ``"allow"`` or ``"ask"``.

    When in doubt, ask. Allow is only for cases we can affirmatively call safe.
    """
    protected = _expand(cfg.get("protected_paths", DEFAULT_PROTECTED))
    system = _expand(cfg.get("system_paths", DEFAULT_SYSTEM))
    _warn_missing(protected)

    if tool_name == "Bash":
        cmd = tool_input.get("command", "")
        if not isinstance(cmd, str) or not cmd.strip():
            return "ask", "the command could not be read"

        fatal = [label for rx, label in CATASTROPHIC if rx.search(cmd)]
        if fatal:
            return "ask", " / ".join(fatal)

        hits = [label for rx, label in DESTRUCTIVE if rx.search(cmd)]
        if not hits:
            return "allow", "not a destructive operation"

        # Destructive. Where does it point? Check both the paths written in the
        # command and the directory it runs in (``cd`` then ``rm -rf ./x``).
        where = mentions(cmd, protected) or resides_in(cwd, protected)
        if where:
            return "ask", "{} -> {}".format(" / ".join(hits), where)
        if not protected:
            # Config misread and the protection list came out empty.
            # **Do not allow.**
            return "ask", "{} (the protected-path list is empty)".format(" / ".join(hits))
        return "allow", "{}, but outside every protected path".format(" / ".join(hits))

    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        fp = tool_input.get("file_path") or ""
        where = resides_in(fp, system) or mentions(fp, system)
        if where:
            return "ask", f"write into a system location -> {where}"
        return "allow", "ordinary file edit"

    # Read / Grep / WebFetch / MCP and friends: read-dominated, let them through.
    return "allow", "%s is auto-allowed" % (tool_name or "(unknown)")


def _emit_decision(behavior: str) -> None:
    """Return the decision. **The shape is ``hookSpecificOutput.decision.behavior``.**

    Writing ``permissionDecision`` instead gets ignored without complaint: the
    CLI still shows its prompt while this hook believes it answered, so it skips
    the Discord notification -- and someone away from their terminal is stuck
    with no way to respond. Emit only fields the protocol actually defines.
    """
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": behavior},
        }
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    sys.exit(0)


def main(argv: list[str] | None = None) -> int:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0

    cfg = load_config().get("permission", {})

    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    cwd = data.get("cwd") or ""

    # Last line of defence: tools that may never be approved remotely.
    #
    # Matched exactly. A substring match would make ``"Edit"`` also catch
    # ``MultiEdit`` and ``NotebookEdit``, so the config would not mean what it
    # says. Use a trailing ``*`` to match a family on purpose.
    for blocked in cfg.get("deny_tools", []):
        if not isinstance(blocked, str) or not blocked:
            continue
        if blocked.endswith("*"):
            if tool_name.startswith(blocked[:-1]):
                _emit_decision("deny")
        elif tool_name == blocked:
            _emit_decision("deny")

    decision, reason = decide(tool_name, tool_input, cwd, cfg)

    def notify(question: str) -> None:
        if not cfg.get("remote_approval", True):
            return
        context, attachments = summarize(tool_name, tool_input)
        q.emit(
            "permission",
            tool=tool_name,
            question=question,
            context=context,
            attachments=attachments,
            options=[t("ask.allow"), t("ask.deny")],
            session_id=data.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or "unknown",
            thread_id=env_thread_id(),
            cwd=cwd,
        )

    # **Invariant: if we did not auto-allow, we notify.**
    #
    # "Thought it answered, so skipped the notification" is the one state that
    # strands a user: a prompt sitting in a terminal they are not looking at,
    # and nothing in Discord.
    if decision == "allow" and cfg.get("auto_allow", True):
        # Verification aid. While you are still confirming that the allow
        # actually takes effect, turn this on: if the reply shape were wrong the
        # CLI would prompt anyway, but the card is there to answer it.
        if cfg.get("notify_on_allow", False):
            notify(f"(auto-allowed) `{tool_name}` -- {reason}")
        _emit_decision("allow")

    # Confirmation needed. Return no decision, so the terminal prompts normally;
    # push a card to Discord, and let its buttons answer that prompt over tmux.
    notify(f"`{tool_name}` -- **{reason}**")
    return 0
