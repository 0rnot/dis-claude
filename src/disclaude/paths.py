"""Where state lives.

Everything the bridge writes at runtime sits under one directory, the *home*.
The bot, the hooks and the MCP server are three separate processes that only
ever meet through files in here, so they must all resolve the same path.

Resolution order:

1. ``$DISCLAUDE_HOME``
2. ``~/.dis-claude``

Note the deliberate absence of "next to the installed package". The package may
live inside a virtualenv, a pipx venv, or a system site-packages directory --
none of which are writable or stable. Hooks are spawned by Claude Code with a
minimal environment, so anything derived from the *current* interpreter's
location would silently differ between the bot and the hooks.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_HOME = "DISCLAUDE_HOME"

#: Environment variable carrying the Discord thread a session belongs to.
#: The bot sets it when launching a session; hooks and the MCP server inherit it.
ENV_THREAD_ID = "DISCLAUDE_THREAD_ID"


def home() -> Path:
    env = os.environ.get(ENV_HOME)
    if env and env.strip():
        return Path(env.strip()).expanduser()
    return Path.home() / ".dis-claude"


HOME = home()
CONFIG_FILE = HOME / "config.json"
QUEUE = HOME / "queue"
OUTBOX = QUEUE / "outbox"       # Claude Code -> bot
INBOX = QUEUE / "inbox"         # bot -> Claude Code
STATE = QUEUE / "state"         # per-session scratch state
ARCHIVE = QUEUE / "archive"     # processed messages
FILES = QUEUE / "files"         # outbound attachments
INBOUND = QUEUE / "inbound"     # files the user attached in Discord
LAUNCH = QUEUE / "launch"       # generated launch scripts and paste buffers

ALL_DIRS = (OUTBOX, INBOX, STATE, ARCHIVE, FILES, INBOUND, LAUNCH)


def ensure_dirs() -> None:
    for d in ALL_DIRS:
        d.mkdir(parents=True, exist_ok=True)


def thread_id() -> str:
    """The Discord thread this process belongs to, or ``""`` if launched manually."""
    return os.environ.get(ENV_THREAD_ID) or ""
