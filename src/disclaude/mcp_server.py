"""MCP server exposing the tools Claude must call deliberately.

Reporting is handled by hooks, so it is not here. What remains is the small set
of things Claude has to *choose* to do:

``ask_user``          ask a question and block until it is answered
``tell_user``         say something in passing, without waiting
``set_thread_title``  rename the Discord thread

JSON-RPC over stdio is implemented directly on the standard library. No
dependencies, no virtualenv: ``python3 -m disclaude.mcp_server`` works with a
system interpreter, which matters because this process is spawned by Claude
Code and must not be able to fail on a packaging problem.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading

from . import queue as q
from .paths import thread_id as env_thread_id

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "dis-claude", "version": "0.1.0"}

#: Default wait for an answer. Long, because the person may be asleep.
DEFAULT_TIMEOUT = 1800.0
MAX_TIMEOUT = 21600.0


TOOLS = [
    {
        "name": "ask_user",
        "description": (
            "Ask the user a question in Discord and wait for their answer.\n\n"
            "**Only call this when you cannot proceed without an answer.**\n"
            "  - several options exist and you cannot pick between them\n"
            "  - the requirement is ambiguous and guessing would cost real rework\n"
            "  - you need approval before something destructive\n\n"
            "**Do not call it for:**\n"
            "  - progress updates. Hooks post those automatically\n"
            "  - announcing what you are about to do. Use tell_user\n"
            "  - anything you could find out yourself. Go and look first\n\n"
            "This blocks until an answer arrives, so reserve it for questions "
            "worth waiting on."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "The question. State the facts and the options concretely.",
                },
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Choices. Supplying these renders buttons in Discord, so the "
                        "user can answer with one tap. Always pass them when the "
                        "question has discrete answers."
                    ),
                },
                "context": {
                    "type": "string",
                    "description": "Background needed to decide: a diff, a full error, findings.",
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": f"Maximum wait. Default {int(DEFAULT_TIMEOUT)} seconds.",
                },
            },
            "required": ["question"],
        },
    },
    {
        "name": "tell_user",
        "description": (
            "Say something to the user and carry on without waiting.\n\n"
            "Turn completion, task start and finish, and idle prompts are already "
            "posted by hooks; you do not need to repeat them.\n\n"
            "Use this for what hooks cannot see:\n"
            "  - remarks written before a tool call. Only your final message of a "
            "turn reaches Discord, so a preamble in your reply is invisible\n"
            "  - just before something slow (a build, a long test run)\n"
            "  - just before an action that will raise an approval prompt\n"
            "  - a fact discovered mid-task that is worth knowing now\n"
            "  - a change of approach, and why\n\n"
            "Keep it to two or three per turn. This is not a commentary track."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "What to say. Briefly."},
            },
            "required": ["message"],
        },
    },
    {
        "name": "set_thread_title",
        "description": (
            "Rename the Discord thread this session is running in.\n\n"
            "Hooks keep the title's task counter up to date on their own, so call "
            "this once you know what the work actually is -- the automatic name is "
            "just the first line of the user's opening message.\n\n"
            "Discord permits two thread renames per ten minutes, so the bot "
            "debounces. Calling this repeatedly in quick succession has no effect."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": (
                        "New thread name, 100 characters or fewer. Name the subject "
                        "and the verb, not just the area."
                    ),
                },
            },
            "required": ["title"],
        },
    },
]


def _text(s: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": s}], "isError": is_error}


# ------------------------------------------------- recovering mangled arguments
#
# When a model writes a tool call with slightly wrong syntax, the values meant
# for separate arguments arrive embedded in a neighbouring string. The visible
# result is a card with zero buttons and stray closing tags in the body.
#
# Asking the caller to be careful does not fix this. Recover it on receipt.

#: ``<parameter name="X">...</parameter>`` embedded in prose. The namespace
#: prefix may or may not be present, and the closing tag is often missing, so
#: treat the value as ending at the next opening tag, ``</invoke>``, or the end.
_LEAKED_PARAM_RE = re.compile(
    r"<(?:[\w-]+:)?parameter\s+name=\"(?P<name>[^\"]+)\"\s*>"
    r"(?P<value>.*?)"
    r"(?P<end></(?:[\w-]+:)?parameter>"
    r"|(?=<(?:[\w-]+:)?parameter\s)|(?=</(?:[\w-]+:)?invoke>)|\Z)",
    re.DOTALL,
)


def _split_trailing_json(value: str) -> tuple:
    """Take only the leading JSON value when the closing tag is absent.

    Without this, a missing ``</parameter>`` swallows the rest of the body --
    the options are recovered but the message itself disappears.
    """
    raw = value.lstrip()
    if raw[:1] not in ("[", "{"):
        return value, ""
    try:
        _, end = json.JSONDecoder().raw_decode(raw)
    except ValueError:
        return value, ""
    return raw[:end], raw[end:]


#: Bare tags left behind afterwards. Argument names written as closing tags
#: (``</question>``) are a common variant of the same mistake.
_STRAY_TAG_RE = re.compile(
    r"</?(?:[\w-]+:)?"
    r"(?:invoke|parameter|function_calls|question|context|options|answer|message)"
    r"(?:\s[^>]*)?/?>"
)


def _rescue_leaked_markup(fields: dict) -> tuple[dict, dict, list]:
    """Pull embedded tool-call syntax back out and drop the debris.

    Returns ``(cleaned fields, recovered values, names that needed fixing)``.
    """
    extracted: dict = {}
    notes: list = []

    for key, text in list(fields.items()):
        if not isinstance(text, str) or "<" not in text:
            continue

        def _swallow(m, key=key):
            name = m.group("name")
            value = m.group("value")
            rest = ""
            if not m.group("end"):
                value, rest = _split_trailing_json(value)
            value = value.strip()
            # A field nested inside itself is just noise; keep the prose.
            if value and name != key and name not in extracted:
                extracted[name] = value
            return rest

        cleaned = _LEAKED_PARAM_RE.sub(_swallow, text)
        cleaned = _STRAY_TAG_RE.sub("", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        if cleaned != text:
            fields[key] = cleaned
            notes.append(key)

    notes.extend(sorted(extracted))
    return fields, extracted, notes


def _coerce_options(value) -> list:
    """Normalise ``options`` into a list of strings.

    An array is correct, but a stringified array or a newline-separated list
    turns up often enough to absorb here. Getting this wrong means the bot sees
    a non-array and renders no buttons at all.

    Count and label length are enforced by the bot (Discord allows five buttons
    per row, 80 characters per label), so they are not checked here.
    """
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    elif isinstance(value, str):
        raw = value.strip()
        items = []
        if raw.startswith("[") and raw.endswith("]"):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                items = [str(v) for v in parsed]
        if not items:
            items = raw.splitlines()
    else:
        return []

    out = []
    for item in items:
        label = item.strip().strip(",").strip()
        if len(label) >= 2 and label[0] == label[-1] and label[0] in "\"'":
            label = label[1:-1]
        label = label.lstrip("-*・ 　").strip()
        if label:
            out.append(label)
    return out


def tool_ask_user(args: dict) -> dict:
    fields, extracted, notes = _rescue_leaked_markup(
        {"question": args.get("question") or "", "context": args.get("context") or ""}
    )

    question = fields["question"].strip() or (extracted.get("question") or "").strip()
    if not question:
        return _text("question is empty.", is_error=True)

    context = fields["context"].strip() or (extracted.get("context") or "").strip()
    options = _coerce_options(args.get("options") or extracted.get("options"))

    if notes:
        print(
            f"[dis-claude] ask_user received malformed markup in: {', '.join(notes)}",
            file=sys.stderr,
        )

    timeout = float(args.get("timeout_seconds") or DEFAULT_TIMEOUT)
    timeout = max(5.0, min(timeout, MAX_TIMEOUT))

    msg_id = q.emit(
        "ask",
        question=question,
        options=options,
        context=context,
        # The bot uses this to expire the card. A card that outlives the caller
        # would collect an answer nobody reads.
        timeout_seconds=int(timeout),
        **_route(),
    )

    warning = ""
    if notes:
        warning = (
            f"NOTE: the arguments were malformed ({', '.join(notes)}). The values were "
            "recovered from the prose, but embedding `options` inside the `question` "
            "string produces no buttons. Pass it as its own argument next time.\n\n"
        )

    reply = q.wait_for_reply(msg_id, timeout=timeout)
    if reply is None:
        return _text(
            warning
            + f"No answer within {int(timeout)} seconds.\n"
            "Decide for yourself and continue, or stop and wait if you genuinely "
            "cannot. Do not immediately re-ask the same question."
        )

    answer = (reply.get("text") or "").strip()
    action = reply.get("action")
    if action in ("approve", "deny"):
        return _text(warning + (f"[{action}] {answer}" if answer else f"[{action}]"))
    return _text(warning + (answer or "(empty answer)"))


def tool_tell_user(args: dict) -> dict:
    fields, _extracted, notes = _rescue_leaked_markup({"message": args.get("message") or ""})
    message = fields["message"].strip()
    if not message:
        return _text("message is empty.", is_error=True)
    q.emit("tell", message=message, **_route())
    if notes:
        return _text("Sent. (malformed markup in the arguments was stripped)")
    return _text("Sent.")


def tool_set_thread_title(args: dict) -> dict:
    title = (args.get("title") or "").strip()
    if not title:
        return _text("title is empty.", is_error=True)
    title = title[:100]
    q.emit("thread_title", title=title, **_route())

    # Remember the chosen name. Without this, the next task transition rebuilds
    # the title from the first user message and the manual name is lost.
    #
    # Keyed by thread id because ``CLAUDE_SESSION_ID`` is not always present in
    # an MCP server's environment, whereas the thread id always is.
    tid = env_thread_id()
    if tid:
        q.write_state(f"thread-{tid}", title=title)

    session_id = _session_id()
    if session_id and session_id != "unknown":
        q.write_state(session_id, title=title)

    return _text(f"Requested thread rename: {title}")


HANDLERS = {
    "ask_user": tool_ask_user,
    "tell_user": tool_tell_user,
    "set_thread_title": tool_set_thread_title,
}


def _session_id() -> str:
    return os.environ.get("CLAUDE_SESSION_ID") or "unknown"


def _route() -> dict:
    """Addressing for every message this server emits.

    ``thread_id`` is the decisive field. The MCP server is a child of Claude
    Code and inherits it; ``CLAUDE_SESSION_ID`` may be absent, in which case the
    session would resolve to "unknown" and the message would go nowhere.
    """
    return {"session_id": _session_id(), "thread_id": env_thread_id()}


# ---------------------------------------------------------------- JSON-RPC

#: Serialises writes to stdout. ``tools/call`` runs concurrently, and without
#: this two responses would interleave on one line and break the protocol.
_STDOUT_LOCK = threading.Lock()


def _respond(msg_id, result=None, error=None) -> None:
    payload = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def handle(request: dict) -> None:
    method = request.get("method")
    msg_id = request.get("id")
    params = request.get("params") or {}

    if msg_id is None:  # notification
        return

    if method == "initialize":
        _respond(
            msg_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        )
    elif method == "tools/list":
        _respond(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        name = params.get("name")
        handler = HANDLERS.get(name)
        if handler is None:
            _respond(msg_id, error={"code": -32601, "message": f"unknown tool: {name}"})
            return

        # **Run in a thread.** ``ask_user`` blocks for up to six hours. Calling it
        # inline would stop this server reading stdin, so a second question would
        # queue behind the first and never even reach Discord -- and cancelling
        # the call client-side would not unblock it either.
        #
        # JSON-RPC correlates by id, so out-of-order responses are fine.
        def run() -> None:
            try:
                _respond(msg_id, handler(params.get("arguments") or {}))
            except Exception as exc:  # a failing tool must not kill the server
                _respond(msg_id, _text(f"tool execution failed: {exc}", is_error=True))

        threading.Thread(target=run, daemon=True, name=f"tool-{name}").start()
    elif method == "ping":
        _respond(msg_id, {})
    else:
        _respond(msg_id, error={"code": -32601, "message": f"unknown method: {method}"})


def main(argv: list[str] | None = None) -> int:
    q.ensure_dirs()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        try:
            handle(request)
        except Exception:
            continue  # never break the stdio loop
    return 0


if __name__ == "__main__":
    sys.exit(main())
