"""Configuration loading, with defaults that are safe when the file is missing.

Every consumer reads through :func:`load`, which merges the user's
``config.json`` over :data:`DEFAULTS`. A missing or malformed file must not
crash a hook, so failures degrade to defaults and the bridge simply stays quiet.
"""

from __future__ import annotations

import json
import os
from typing import Any

from .paths import CONFIG_FILE

DEFAULTS: dict[str, Any] = {
    "language": "en",
    "discord": {
        # Forum channel that hosts one thread per Claude Code session.
        "forum_channel_id": "",
        # Only this user may drive sessions. Leave empty to allow anyone who can
        # see the channel -- which is almost never what you want.
        "owner_user_id": "",
        # Prefer the DISCORD_TOKEN environment variable over putting it here.
        "token": "",
    },
    "thread": {
        "auto_title": True,
        # Discord allows two thread renames per ten minutes. 330 seconds keeps
        # us under the limit with room to spare. Do not lower this.
        "rename_min_interval_sec": 330,
        # Forum tag ids for session state. Leave blank to disable tagging.
        "tags": {"working": "", "waiting": "", "done": "", "error": ""},
    },
    "report": {
        "post_user_prompt": False,
        "post_progress": True,
    },
    "launcher": {
        "enabled": True,
        "default_cwd": "~",
        "claude_command": "claude",
        # Show sessions started by hand in the terminal as Discord threads too.
        "thread_for_manual_sessions": False,
    },
    "permission": {
        # Auto-allow anything that is not destructive *and* aimed at a protected
        # path. Confirming every action trains people to tap "approve" without
        # reading; asking rarely keeps each request meaningful.
        "auto_allow": True,
        # Post a card to Discord when a confirmation is needed.
        "remote_approval": True,
        # Also post when auto-allowing. Useful once, when verifying the hook
        # wiring; noisy afterwards.
        "notify_on_allow": False,
        # Tools that may never be approved from Discord. Empty means all may.
        "deny_tools": [],
        # Places worth stopping for. Pick things you cannot recreate.
        "protected_paths": ["~/.ssh", "~/.gnupg", "~/.claude"],
        # Narrower: confirm plain writes here, not just destructive commands.
        "system_paths": ["/etc", "/usr", "/boot", "~/.ssh", "~/.gnupg"],
    },
    "persona": {
        # Optional file injected as additional context at SessionStart, so Claude
        # writes its Discord-facing prose in a voice you choose. Empty disables.
        "prompt_file": "",
    },
    "queue": {
        "poll_interval_ms": 400,
        "archive_after_days": 7,
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in (over or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load() -> dict[str, Any]:
    """Return the effective configuration. Never raises."""
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULTS))
    if not isinstance(raw, dict):
        return json.loads(json.dumps(DEFAULTS))
    # Keys beginning with "_" are comments; config.json has no other place for
    # them and users lean on them heavily.
    return _merge(DEFAULTS, {k: v for k, v in raw.items() if not k.startswith("_")})


def token(cfg: dict | None = None) -> str:
    """Bot token, environment first."""
    env = os.environ.get("DISCORD_TOKEN") or os.environ.get("DISCLAUDE_TOKEN")
    if env and env.strip():
        return env.strip()
    cfg = cfg if cfg is not None else load()
    return str(cfg.get("discord", {}).get("token") or "").strip()
