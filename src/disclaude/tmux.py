"""Talking to the Claude Code process through tmux.

Every session runs inside ``tmux``, which is what makes the terminal reachable:
anything you can type at the CLI can be delivered from Discord, including
interactive TUI navigation and Ctrl-C. It is also why a session survives the bot
restarting -- and why you can ``tmux attach`` and keep working by hand.

All functions here are blocking subprocess calls; the bot runs them in a thread
executor so the gateway is never held up.
"""

from __future__ import annotations

import shlex
import subprocess

from .paths import LAUNCH

SESSION_PREFIX = "dis_"


def session_name(thread_id: str) -> str:
    return f"{SESSION_PREFIX}{thread_id}"


def _run(args: list[str], timeout: int = 30) -> tuple[int, str]:
    """Run a command, capturing combined output. Returns ``(returncode, output)``.

    Output is captured with a timeout because a wedged filesystem can otherwise
    hang the call forever.
    """
    try:
        proc = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as exc:
        return 127, str(exc)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def have_tmux() -> bool:
    return _run(["tmux", "-V"], timeout=10)[0] == 0


def list_sessions() -> list[str]:
    """Names of live tmux sessions belonging to this bridge.

    ``-F '#{session_name}'`` is avoided deliberately: when the command passes
    through a shell, everything after ``#`` is treated as a comment and tmux
    complains that ``-F`` has no argument. Parse the plain listing instead.
    """
    code, out = _run(["tmux", "list-sessions"], timeout=20)
    if code != 0:
        return []  # also the "no sessions at all" case
    names = []
    for line in out.splitlines():
        row = line.strip()
        colon = row.find(":")
        if colon <= 0:
            continue
        name = row[:colon].strip()
        if name.startswith(SESSION_PREFIX):
            names.append(name)
    return names


def kill(thread_id: str) -> None:
    _run(["tmux", "kill-session", "-t", session_name(thread_id)], timeout=15)


def send_keys(thread_id: str, keys: list[str]) -> tuple[bool, str]:
    """Send raw key names to the session. ``["Enter"]``, ``["C-c"]``, and so on."""
    if not keys:
        return False, "no keys given"
    code, out = _run(["tmux", "send-keys", "-t", session_name(thread_id), *keys], timeout=30)
    if code != 0:
        return False, out.strip() or f"tmux exited {code}"
    return True, ""


def send_line(thread_id: str, text: str) -> tuple[bool, str]:
    """Deliver a message as if typed, then press Enter.

    The text is pasted via a tmux buffer with ``paste-buffer -p`` -- bracketed
    paste. That is what tells the terminal "this is a paste", so newlines inside
    the body are newlines rather than twelve separate submissions. Without it, a
    multi-line message submits its first line and strands the rest.
    """
    name = session_name(thread_id)
    # A CR would be read as a submission. Normalise to LF.
    body = text.replace("\r\n", "\n").replace("\r", "\n")

    path = LAUNCH / f"{thread_id}.input.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    except OSError as exc:
        return False, f"could not stage the message: {exc}"

    code, out = _run(["tmux", "load-buffer", "-b", name, str(path)], timeout=30)
    if code != 0:
        return False, out.strip() or "load-buffer failed"

    # -d deletes the buffer after pasting; keeping them accumulates without end.
    code, out = _run(["tmux", "paste-buffer", "-d", "-p", "-b", name, "-t", name], timeout=30)
    if code != 0:
        return False, out.strip() or "paste-buffer failed"

    # Enter arriving before Claude Code has consumed the paste submits a partial
    # message. Give it a moment.
    import time

    time.sleep(0.3)
    return send_keys(thread_id, ["Enter"])


def capture_pane(thread_id: str, lines: int) -> str | None:
    """The last ``lines`` rows of the terminal, or ``None``.

    Slash commands such as ``/model`` and ``/compact`` open a TUI and produce no
    assistant message, so no ``Stop`` hook fires and nothing reaches Discord.
    Reading the screen is the only way to see what happened.
    """
    code, out = _run(
        ["tmux", "capture-pane", "-p", "-t", session_name(thread_id), "-S", f"-{max(1, lines)}"],
        timeout=15,
    )
    if code != 0:
        return None
    rows = out.split("\n")
    end = len(rows)
    while end > 0 and not rows[end - 1].strip():
        end -= 1
    return "\n".join(rows[:end])


def pane_cwd(thread_id: str) -> str | None:
    """Working directory of the session's active pane."""
    code, out = _run(
        ["tmux", "display-message", "-p", "-t", session_name(thread_id), "#{pane_current_path}"],
        timeout=15,
    )
    if code != 0:
        return None
    path = out.strip().splitlines()
    return path[0].strip() if path else None


def launch(thread_id: str, cwd: str, claude_command: str, first_prompt: str,
           env_name: str) -> tuple[bool, str]:
    """Start a Claude Code session for ``thread_id``.

    The launch script is written to a file rather than passed on a command line:
    quoting a multi-line prompt through a shell is a reliable source of subtle
    breakage, and some terminal launchers reinterpret ``;`` in their arguments.

    Two details are load-bearing:

    * ``-d`` on ``new-session``. Without it tmux tries to attach to the current
      terminal, and when the bot runs under systemd there is none -- it dies
      with ``open terminal failed: not a terminal`` and the only visible symptom
      is that the session never appears.
    * The thread id is passed with ``env VAR=...`` rather than ``export``. When
      a tmux *server* is already running, new sessions inherit the environment
      the server started with, not the client's, so an exported variable never
      arrives and the session cannot be matched to its thread.
    """
    name = session_name(thread_id)
    prompt_file = LAUNCH / f"{thread_id}.txt"
    script_file = LAUNCH / f"{thread_id}.sh"

    script = "\n".join(
        [
            "#!/bin/bash",
            "if ! command -v tmux >/dev/null; then",
            "  echo 'tmux is not installed'",
            "  exit 1",
            "fi",
            f"if ! command -v {claude_command} >/dev/null; then",
            f"  echo '{claude_command} was not found on PATH'",
            "  exit 1",
            "fi",
            f"cd {shlex.quote(cwd)} || cd ~",
            f"PROMPT=$(cat {shlex.quote(str(prompt_file))})",
            f"exec tmux new-session -d -A -s {shlex.quote(name)}"
            f" env {env_name}={shlex.quote(thread_id)}"
            f' {claude_command} "$PROMPT"',
            "",
        ]
    )

    try:
        prompt_file.parent.mkdir(parents=True, exist_ok=True)
        prompt_file.write_text(first_prompt, encoding="utf-8")
        script_file.write_text(script, encoding="utf-8")
        script_file.chmod(0o700)
    except OSError as exc:
        return False, str(exc)

    try:
        # ``-l`` gives a login shell, without which ``claude`` is often not on
        # PATH. Output is discarded: nothing here is worth reading later.
        subprocess.Popen(
            ["bash", "-l", str(script_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as exc:
        return False, str(exc)
    return True, ""
