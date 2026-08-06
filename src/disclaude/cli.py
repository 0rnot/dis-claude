"""Command line entry point.

``dis-claude bot``     run the Discord bot (long-lived)
``dis-claude hook``    handle one Claude Code hook event (spawned per event)
``dis-claude mcp``     run the MCP server (spawned by Claude Code)
``dis-claude init``    write config, wire hooks into settings.json, register MCP
``dis-claude doctor``  check the installation and say what is wrong
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .paths import CONFIG_FILE, HOME, OUTBOX, ensure_dirs

SETTINGS = Path.home() / ".claude" / "settings.json"

#: Hook events routed to the report handler, in lifecycle order.
REPORT_EVENTS = [
    "SessionStart",
    "UserPromptSubmit",
    "Stop",
    "StopFailure",
    "Notification",
    "TaskCreated",
    "TaskCompleted",
    "PostToolUse",
    "PostToolUseFailure",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PostCompact",
    "PermissionDenied",
    "CwdChanged",
    "SessionEnd",
]

PERMISSION_EVENT = "PermissionRequest"

#: Substrings that mark a hook entry as ours, so `init` updates it in place
#: instead of appending a second copy on every run.
#:
#: Two of them because the command can take either shape: the installed script
#: (``dis-claude``) or the module fallback (``python -m disclaude``). Matching
#: only one would leave stale duplicates behind on the other kind of install.
MARKERS = ("dis-claude", "disclaude")


def _is_ours(command: str) -> bool:
    return any(m in command for m in MARKERS)


def _hook_command(kind: str, event: str = "") -> str:
    exe = (
        shutil.which("dis-claude")
        or shutil.which("disclaude")
        or f"{sys.executable} -m disclaude"
    )
    if kind == "hook":
        return f"{exe} hook {event}"
    return f"{exe} {kind}"


def _entry(command: str) -> dict:
    return {"matcher": "*", "hooks": [{"type": "command", "command": command}]}


def _install_hooks(settings: dict) -> int:
    """Merge our hook entries into ``settings``. Returns how many were written.

    **``hooks.<Event>`` is a list of matcher groups.** Writing an object there
    instead gets ignored without a word, which is a miserable thing to debug.
    """
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SystemExit("settings.json has a 'hooks' key that is not an object; fix it by hand")

    written = 0
    wanted = [(event, _hook_command("hook", event)) for event in REPORT_EVENTS]
    wanted.append((PERMISSION_EVENT, _hook_command("hook-permission")))

    for event, command in wanted:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            print(f"  ! skipping {event}: existing value is not a list")
            continue
        # Drop any previous entry of ours, then add the current one. Other
        # tools' entries in the same event are left untouched.
        for group in list(groups):
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                continue
            entries[:] = [
                h for h in entries if not _is_ours(str((h or {}).get("command", "")))
            ]
            if not entries:
                groups.remove(group)
        groups.append(_entry(command))
        written += 1
    return written


def cmd_init(args: argparse.Namespace) -> int:
    ensure_dirs()
    print(f"home: {HOME}")

    if CONFIG_FILE.exists() and not args.force:
        print(f"config already exists, leaving it alone: {CONFIG_FILE}")
    else:
        from .config import DEFAULTS

        cfg = json.loads(json.dumps(DEFAULTS))
        cfg["_comment"] = (
            "dis-claude configuration. Set discord.forum_channel_id and "
            "discord.owner_user_id, then put your bot token in the DISCORD_TOKEN "
            "environment variable."
        )
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {CONFIG_FILE}")

    if args.config_only:
        return 0

    # --- hooks ---------------------------------------------------------
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    settings = {}
    if SETTINGS.exists():
        try:
            settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        except ValueError:
            print(f"! {SETTINGS} is not valid JSON. Fix it before running init.")
            return 1
        backup = SETTINGS.with_suffix(f".json.bak-{int(time.time())}")
        shutil.copy2(SETTINGS, backup)
        print(f"backed up settings to {backup}")

    count = _install_hooks(settings)
    SETTINGS.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wired {count} hook event(s) into {SETTINGS}")

    # --- MCP server ----------------------------------------------------
    claude = shutil.which("claude")
    if claude:
        cmd = [claude, "mcp", "add", "dis-claude", "--", *_hook_command("mcp").split()]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            print("registered the MCP server (ask_user / tell_user / set_thread_title)")
        else:
            print(f"! could not register the MCP server: {proc.stderr.strip() or proc.stdout.strip()}")
            print(f"  run it yourself: {' '.join(cmd)}")
    else:
        print("! 'claude' was not found on PATH; register the MCP server yourself:")
        print(f"  claude mcp add dis-claude -- {_hook_command('mcp')}")

    print()
    print("Next:")
    print(f"  1. edit {CONFIG_FILE} (forum_channel_id, owner_user_id)")
    print("  2. export DISCORD_TOKEN=...")
    print("  3. dis-claude doctor")
    print("  4. dis-claude bot")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from .config import load, token

    problems: list[str] = []
    notes: list[str] = []

    cfg = load()
    notes.append(f"home                 {HOME}")
    notes.append(f"config               {CONFIG_FILE} {'(present)' if CONFIG_FILE.exists() else '(MISSING)'}")

    if not CONFIG_FILE.exists():
        problems.append("no config.json -- run `dis-claude init`")
    if not cfg["discord"]["forum_channel_id"]:
        problems.append("discord.forum_channel_id is empty")
    if not cfg["discord"]["owner_user_id"]:
        problems.append("discord.owner_user_id is empty -- anyone with channel access could drive it")
    if not token(cfg):
        problems.append("no bot token (set DISCORD_TOKEN)")

    if not OUTBOX.is_dir():
        problems.append(f"queue directory missing: {OUTBOX}")
    elif not os.access(OUTBOX, os.W_OK):
        problems.append(f"queue directory is not writable: {OUTBOX}")

    if shutil.which("tmux"):
        notes.append("tmux                 found")
    else:
        problems.append("tmux is not installed -- sessions cannot be launched")

    claude_cmd = cfg["launcher"]["claude_command"]
    if shutil.which(claude_cmd):
        notes.append(f"claude               found ({claude_cmd})")
    else:
        problems.append(f"{claude_cmd!r} is not on PATH")

    try:
        import discord  # noqa: F401

        notes.append("discord.py           installed")
    except ImportError:
        problems.append("discord.py is not installed -- `pip install dis-claude`")

    if SETTINGS.exists():
        try:
            settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        except ValueError:
            problems.append(f"{SETTINGS} is not valid JSON")
            settings = {}
        wired = 0
        for groups in (settings.get("hooks") or {}).values():
            if not isinstance(groups, list):
                continue
            for group in groups:
                for hook in (group or {}).get("hooks", []) if isinstance(group, dict) else []:
                    if _is_ours(str((hook or {}).get("command", ""))):
                        wired += 1
        notes.append(f"hooks wired          {wired}")
        if wired < len(REPORT_EVENTS):
            problems.append("not all hooks are wired -- run `dis-claude init`")
    else:
        problems.append(f"{SETTINGS} does not exist -- run `dis-claude init`")

    print("\n".join(notes))
    print()
    if problems:
        print(f"{len(problems)} problem(s):")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("all good.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dis-claude", description=__doc__)
    parser.add_argument("--version", action="version", version=f"dis-claude {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("bot", help="run the Discord bot")

    p_hook = sub.add_parser("hook", help="handle one Claude Code hook event")
    p_hook.add_argument("event", nargs="?", default="")

    sub.add_parser("hook-permission", help="handle a PermissionRequest hook event")
    sub.add_parser("mcp", help="run the MCP server on stdio")

    p_init = sub.add_parser("init", help="write config and wire everything up")
    p_init.add_argument("--force", action="store_true", help="overwrite an existing config.json")
    p_init.add_argument("--config-only", action="store_true", help="do not touch settings.json")

    sub.add_parser("doctor", help="check the installation")

    args = parser.parse_args(argv)

    if args.command == "bot":
        from .bot import run

        return run()
    if args.command == "hook":
        from .hooks.report import main as hook_main

        return hook_main([args.event])
    if args.command == "hook-permission":
        from .hooks.permission import main as perm_main

        return perm_main([])
    if args.command == "mcp":
        from .mcp_server import main as mcp_main

        return mcp_main([])
    if args.command == "init":
        return cmd_init(args)
    if args.command == "doctor":
        return cmd_doctor(args)

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
