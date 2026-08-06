# Configuration reference

Everything lives in `~/.dis-claude/config.json`, created by
`dis-claude init`. Set `DISCLAUDE_HOME` to move that directory; the bot, the hooks
and the MCP server all resolve it the same way, so they must all see the same
value.

Keys starting with `_` are ignored, which is where comments go.

## `language`

`"en"` (default) or `"ja"`. Controls only text shown in Discord — log lines stay
English so they are useful in an issue report. Adding a language is one dict in
[`src/disclaude/i18n.py`](../src/disclaude/i18n.py); missing keys fall back to
English.

## `discord`

| Key | Default | Meaning |
| --- | --- | --- |
| `forum_channel_id` | `""` | The forum channel that hosts session threads. Required. |
| `owner_user_id` | `""` | The only user allowed to drive sessions. **Set this.** Empty means anyone who can see the channel. |
| `token` | `""` | Bot token. Prefer the `DISCORD_TOKEN` environment variable; this exists for people who would rather not use one. |

## `thread`

| Key | Default | Meaning |
| --- | --- | --- |
| `auto_title` | `true` | Derive a thread name from the first message and keep a `[done/total]` counter on it. |
| `rename_min_interval_sec` | `330` | Debounce for renames. **Do not go below 330.** Discord allows two per ten minutes; exceed it and every later rename is dropped, not just the excess one. |
| `tags.working` | `""` | Forum tag id shown while working. |
| `tags.waiting` | `""` | Shown while waiting for you. |
| `tags.done` | `""` | Shown when the session ends. |
| `tags.error` | `""` | Shown on an error, or a turn in which a tool failed. |

Tags are optional; leave them blank and only the thread name changes. Exactly one
tag is applied at a time — accumulating them produces states like "working and
done", which nobody can read.

To find a tag id: create the tags in your forum channel, then with Developer Mode
on, right-click the tag in the channel's tag list.

## `report`

| Key | Default | Meaning |
| --- | --- | --- |
| `post_user_prompt` | `false` | Echo your own instruction back into the thread. Mostly noise, since you just wrote it; useful if you also type at the terminal. |
| `post_progress` | `true` | The live progress message (task counter, tool lines, subagent lines). |

## `launcher`

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Whether a new thread may start a session. |
| `default_cwd` | `"~"` | Working directory when the thread name has no `cwd:` prefix. |
| `claude_command` | `"claude"` | The CLI to launch. Change it for a wrapper or a pinned version. |
| `thread_for_manual_sessions` | `false` | Create a thread for sessions you start by hand in a terminal. Off by default, so working locally does not spawn threads. |

A thread named `cwd:/home/you/api  fix the token bug` runs in
`/home/you/api`. The path ends at the first space.

## `permission`

| Key | Default | Meaning |
| --- | --- | --- |
| `auto_allow` | `true` | Allow anything not destructive-and-protected. `false` confirms everything. |
| `remote_approval` | `true` | Post an approval card to Discord. With this off, confirmations only appear at the terminal. |
| `notify_on_allow` | `false` | Also post when auto-allowing. Useful once, while you verify the wiring; noisy afterwards. |
| `deny_tools` | `[]` | Tools that may never be approved remotely. Exact match; a trailing `*` matches a prefix. |
| `protected_paths` | `["~/.ssh", "~/.gnupg", "~/.claude"]` | Destructive commands aimed here require confirmation. |
| `system_paths` | `["/etc", "/usr", "/boot", "~/.ssh", "~/.gnupg"]` | Plain writes here require confirmation. |

Choose `protected_paths` by asking "could I rebuild this?" — not "is it
important?". Build outputs and scratch directories do not belong here; putting
them in produces constant prompts, and constant prompts are how approval stops
being read.

The bridge's own home is always protected, and `deny_tools` is checked before
anything else. Catastrophic command shapes always prompt regardless of path:

```
rm -rf /            filesystem root
rm -rf $VAR/        deletes / when the variable is empty
rm -rf ~            entire home directory
mkfs                format
> /dev/sda          direct block device write
dd of=/dev/sda      same
:(){ :|:& };:       fork bomb
```

`deny_tools` examples:

```jsonc
"deny_tools": ["Bash"]          // shell must be approved at the terminal
"deny_tools": ["mcp__gmail__*"] // never send mail from a phone tap
```

## `persona`

| Key | Default | Meaning |
| --- | --- | --- |
| `prompt_file` | `""` | A file injected as additional context at `SessionStart`. |

If set, the file's contents are handed to Claude Code once per session, so its
Discord-facing prose follows whatever style you describe. The path is relative to
the bridge home unless absolute.

This is deliberately *not* a rewriting step. Passing every report through a
second model costs an API call each time, drops items from lists, and sends your
work to a third party. Asking once, up front, has none of those problems.

If you use it, say explicitly what the style does **not** apply to — commit
messages, code, file contents, tool arguments — or it leaks into all of them.

## `queue`

| Key | Default | Meaning |
| --- | --- | --- |
| `poll_interval_ms` | `400` | Reserved; the bot currently polls at a fixed 400 ms. |
| `archive_after_days` | `7` | How long processed messages are kept before deletion. |

## Environment variables

| Variable | Meaning |
| --- | --- |
| `DISCORD_TOKEN` | Bot token. Takes precedence over `discord.token`. |
| `DISCLAUDE_HOME` | Bridge home. Default `~/.dis-claude`. |
| `DISCLAUDE_THREAD_ID` | Set by the bot on the session it launches. Hooks and the MCP server read it to know where to post. **You do not set this.** |

## Running the bot as a service

```ini
# ~/.config/systemd/user/dis-claude.service
[Unit]
Description=dis-claude
After=network-online.target

[Service]
Type=simple
Environment=DISCORD_TOKEN=...
ExecStart=%h/.local/bin/dis-claude bot
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now disclaude
journalctl --user -u dis-claude -f
```

Sessions live in their own tmux server, not in the unit's process tree, so
restarting the service does not disturb running work — and on the way back up the
bot re-discovers them from `tmux list-sessions`.
