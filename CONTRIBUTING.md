# Contributing

Thanks for looking. Issues and pull requests are both welcome.

## Translations are the easiest useful contribution

About ten minutes:

1. Copy the `EN` dict in [`src/disclaude/i18n.py`](src/disclaude/i18n.py).
2. Translate the values, leaving the keys and any `{placeholders}` alone.
3. Add it to `CATALOGS` under its language code.

Missing keys fall back to English, so a partial translation is worth submitting.
A translated `docs/README.<lang>.md` is very welcome too, but not required.

## Development

```bash
git clone https://github.com/0rnot/dis-claude
cd dis-claude
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
ruff check .
```

Point `DISCLAUDE_HOME` somewhere disposable while you work, so you are not
editing the config you actually use:

```bash
export DISCLAUDE_HOME=/tmp/dis-claude-dev
dis-claude init --config-only
```

## Things worth knowing before you change something

Most of the odd-looking code is odd for a reason, and the reasons are in comments
next to it. The ones that bite hardest:

* **Hooks must always exit 0** and must write nothing to stdout except where the
  protocol expects it (`SessionStart`, `UserPromptSubmit`, `PermissionRequest`).
  Breaking this breaks the user's Claude Code, not just this bridge.
* **Hooks may only import the standard library** and this package's
  dependency-free modules. They run on every tool call; an import of `discord.py`
  there would slow each one and would make them fail whenever the bot's
  virtualenv is broken.
* **Never lower `rename_min_interval_sec` below 330.** Discord allows two thread
  renames per ten minutes, and exceeding it drops every subsequent rename.
* **Every periodic task must swallow everything it can raise.** One that lets an
  exception escape stops running for good, silently.
* **Permission decisions fail towards asking.** Never add a code path that
  returns `allow` on an error, a missing config, or an unparseable command.

## Pull requests

* One change per PR.
* Explain what breaks without it. If it fixes something subtle, say how you
  reproduced it — that sentence is usually more valuable than the diff.
* `ruff check .` should pass.
* Comments explain *why*, not *what*. The code already says what.

## Reporting a bug

Please include:

* `dis-claude doctor` output,
* the contents of `~/.dis-claude/hook-errors.log` if there are any,
* whether `queue/outbox` is empty or piling up,
* Python version, discord.py version, OS.

That set usually identifies which of the three processes is at fault, which is
most of the work.
