"""The file queue that joins Claude Code to the Discord bot.

Two sides, no network:

* Claude Code hooks and the MCP server *write* to ``queue/outbox``.
* The bot drains the outbox and *writes replies* to ``queue/inbox``.

Files are always written to a unique temporary name and then ``os.replace``-d
into position, so a reader never observes a half-written file.

This module imports nothing outside the standard library, on purpose. It is
loaded by hooks, which run on every tool call; an import of ``discord.py`` here
would add tens of milliseconds to each one, and would make the hooks fail
whenever the bot's virtualenv is broken.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

from .paths import ARCHIVE, FILES, INBOX, OUTBOX, STATE, ensure_dirs


def _tmp_for(path: Path) -> Path:
    """A temporary name for writing ``path``. **Unique per call.**

    A fixed ``<path>.tmp`` breaks when two processes write the same destination
    at once: one ``os.replace``-s the temp file the other is still writing, and
    the loser raises ``FileNotFoundError``, losing its update entirely.
    """
    return path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")


def _atomic_write(path: Path, payload: dict) -> None:
    tmp = _tmp_for(path)
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        # A temp file that never got replaced would accumulate in the queue.
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


#: Above this many characters, content is attached as a file instead of inlined.
#: A Discord message caps at 2000 characters and the bot splits at 1900.
STASH_THRESHOLD = 1200

#: Cap for a single attachment. Discord's free tier allows 10 MB; stay well under.
STASH_MAX_BYTES = 4 * 1024 * 1024


def stash(content: str, name: str) -> dict | None:
    """Write long text to ``queue/files`` and return an attachment descriptor.

    **Use this instead of truncating.** Cutting an approval request to fit a
    code block leaves the reader unable to tell what they are approving.

    Returns ``None`` if the file could not be written; callers must carry on
    with the inline body alone.
    """
    if not isinstance(content, str) or not content:
        return None
    blob = content.encode("utf-8")
    if len(blob) > STASH_MAX_BYTES:
        # Slicing bytes can split a multi-byte character, leaving invalid UTF-8
        # at the end of the file. Decode leniently and re-encode.
        blob = blob[:STASH_MAX_BYTES].decode("utf-8", "ignore").encode("utf-8")
    return stash_bytes(blob, name or "content.txt", limit=None)


def stash_bytes(blob: bytes, name: str, limit: int | None = STASH_MAX_BYTES) -> dict | None:
    """Park arbitrary bytes (screenshots, logs) as an attachment.

    The returned path is **relative to the home directory**. The bot resolves it
    against its own home and refuses anything that escapes -- a queue message
    must never be able to exfiltrate an arbitrary file.
    """
    if not isinstance(blob, (bytes, bytearray)) or not blob:
        return None
    if limit is not None and len(blob) > limit:
        return None
    safe = "".join(c for c in (name or "") if c.isalnum() or c in "-_.") or "content.bin"
    fname = f"{int(time.time() * 1000):015d}-{uuid.uuid4().hex[:8]}-{safe}"
    try:
        ensure_dirs()
        path = FILES / fname
        tmp = _tmp_for(path)
        try:
            tmp.write_bytes(blob)
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
    except OSError:
        return None
    return {"name": safe, "rel": f"queue/files/{fname}", "bytes": len(blob)}


def emit(msg_type: str, **fields) -> str:
    """Place one message in the outbox. Returns its id.

    **Never raises.** If the bridge is down, Claude Code must keep working.
    """
    msg_id = uuid.uuid4().hex
    payload = {"id": msg_id, "ts": time.time(), "type": msg_type, **fields}
    try:
        ensure_dirs()
        # Timestamp-prefixed names let the bot process messages in order.
        name = f"{int(payload['ts'] * 1000):015d}-{msg_id}.json"
        _atomic_write(OUTBOX / name, payload)
    except OSError:
        return msg_id
    return msg_id


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _archive(path: Path) -> None:
    try:
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        os.replace(path, ARCHIVE / path.name)
    except OSError:
        pass


def drain_replies(msg_id: str) -> int:
    """Archive every leftover reply addressed to ``msg_id``.

    A question card stays visible after it is answered, so a user can press it
    again. ``wait_for_reply`` returns on the first reply, and the rest would sit
    in the inbox forever. The answer is already in hand, so drop them.
    """
    moved = 0
    try:
        candidates = sorted(INBOX.glob("*.json"))
    except OSError:
        return 0
    for path in candidates:
        data = _read_json(path)
        if data and data.get("reply_to") == msg_id:
            _archive(path)
            moved += 1
    return moved


def wait_for_reply(msg_id: str, timeout: float, poll: float = 0.4) -> dict | None:
    """Block until a reply to ``msg_id`` appears, or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            candidates = sorted(INBOX.glob("*.json"))
        except OSError:
            candidates = []
        for path in candidates:
            data = _read_json(path)
            if not data or data.get("reply_to") != msg_id:
                continue
            _archive(path)
            drain_replies(msg_id)
            return data
        time.sleep(poll)
    return None


def write_reply(reply_to: str, text: str, action: str = "answer") -> None:
    """Bot side: answer a pending ``ask``."""
    payload = {"reply_to": reply_to, "text": text, "action": action, "ts": time.time()}
    try:
        ensure_dirs()
        name = f"{int(time.time() * 1000):015d}-{uuid.uuid4().hex[:8]}.json"
        _atomic_write(INBOX / name, payload)
    except OSError:
        pass


def state_path(session_id: str) -> Path:
    safe = "".join(c for c in (session_id or "default") if c.isalnum() or c in "-_")
    return STATE / f"{safe or 'default'}.json"


def read_state(session_id: str) -> dict:
    return _read_json(state_path(session_id)) or {}


#: How long to wait for the state lock before giving up and writing anyway.
STATE_LOCK_WAIT = 2.0

#: How long a lock left behind by a dead process survives before it is broken.
STATE_LOCK_STALE = 15.0


@contextlib.contextmanager
def _file_lock(path: Path):
    """Exclusive lock on ``path``. Yields True if acquired, False if given up on.

    Implemented with ``O_CREAT | O_EXCL`` rather than ``fcntl``: advisory locks
    are unreliable on network and translated filesystems (SMB, WSL's drvfs),
    where this bridge is frequently used.

    **Callers proceed either way.** Raising here would drop a user-facing
    report, which is worse than a rare lost state update.
    """
    lock = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + STATE_LOCK_WAIT
    fd = None
    while fd is None:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > STATE_LOCK_STALE:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                yield False
                return
            time.sleep(0.02)
        except OSError:
            yield False
            return
    try:
        yield True
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            lock.unlink()
        except OSError:
            pass


def write_state(session_id: str, **fields) -> dict:
    """Read-modify-write session state under a lock.

    ``TaskCreated``, ``TaskCompleted`` and ``set_thread_title`` can all fire for
    the same session at nearly the same moment. Without the lock one of them
    overwrites the other's counter or title from a stale read.
    """
    ensure_dirs()
    path = state_path(session_id)
    with _file_lock(path) as locked:
        data = read_state(session_id)
        data.update(fields)
        try:
            _atomic_write(path, data)
        except OSError as exc:
            # Swallowing this silently makes progress counters and thread titles
            # drift for no visible reason. stdout is reserved by the hook
            # protocol, so complain on stderr.
            print(f"[dis-claude] cannot write state ({path.name}): {exc}", file=sys.stderr)
        if not locked:
            print(f"[dis-claude] wrote state without the lock ({path.name})", file=sys.stderr)
    return data
