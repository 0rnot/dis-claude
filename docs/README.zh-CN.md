# dis-claude

**用手机跑 Claude Code。** 一个 Discord 论坛帖子对应一个 Claude Code 会话——报告自动
送达，批准两下点完，而且跑的仍然是你能在终端里 `tmux attach` 上去的那个真实
`claude` 进程。

[![License: MIT](https://img.shields.io/badge/License-MIT-informational.svg)](../LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![discord.py](https://img.shields.io/badge/discord.py-2.4%2B-5865F2.svg)](https://github.com/Rapptz/discord.py)

**English** · [README.md](../README.md)  |  **日本語** · [README.ja.md](README.ja.md)  |  **한국어** · [README.ko.md](README.ko.md)

---

## 与其他 Claude Code × Discord 桥接项目的区别

这类工具已经不少，其中好几个做得很好。请先读这一节，这样你挑到的是合适的那个，
而不是最先搜到的那个。

值得对比的项目包括
[raylin01/DisCode](https://github.com/raylin01/DisCode)、
[DoBuDevel/discord-agent-bridge](https://github.com/DoBuDevel/discord-agent-bridge)、
[chadingTV/claudecode-discord](https://github.com/chadingTV/claudecode-discord)、
[ecmulli/claudecord](https://github.com/ecmulli/claudecord)、
[fredchu/discord-claude-code-bot](https://github.com/fredchu/discord-claude-code-bot)、
[thcapp/claude-discord-bridge](https://github.com/thcapp/claude-discord-bridge)、
[ebibibi/claude-code-discord-bridge](https://github.com/ebibibi/claude-code-discord-bridge)
以及 [JessyTsui/Claude-Code-Remote](https://github.com/JessyTsui/Claude-Code-Remote)。

### 三个实质性差异

**1. 报告来自 Claude Code 的 hook 生命周期——而且是全部。**

现有项目取输出主要有三种方式：轮询 `tmux capture-pane`（discord-agent-bridge 每 30
秒抓一次屏幕做差分）、用 Agent SDK 驱动子进程做流式输出（claudecode-discord）、
或者只接几个 hook（DisCode 用 `PreToolUse`、`SessionStart`、`SessionEnd`）。

本项目订阅整个生命周期：

`SessionStart` · `UserPromptSubmit` · `Stop` · `StopFailure` · `Notification` ·
`TaskCreated` · `TaskCompleted` · `PostToolUse` · `PostToolUseFailure` ·
`SubagentStart` · `SubagentStop` · `PreCompact` · `PostCompact` ·
`PermissionDenied` · `CwdChanged` · `SessionEnd` · `PermissionRequest`

所以你不需要在系统提示里写"请随时汇报"。汇报不再是模型自己决定要不要做的事，
因此既不会忘，也不会汇报过头。屏幕轮询看不到任务边界，也看不出哪个子智能体在干
什么；这套能看到。

**2. 这就是你的 CLI 会话本身，不是它的复刻。**

Claude Code 完全按照你自己启动的方式跑在 `tmux` 里。因此：

* `tmux attach -t dis_<帖子ID>`，会话跑到一半也能直接接上继续敲。
* 交互式 TUI 也能从 Discord 操作——`/cc-cmd model`，然后 `/cc-key Down Enter`。
* bot 重启甚至崩溃，会话照样活着。恢复时从 `tmux list-sessions` 重建对应关系。

基于 Agent SDK 的桥接跑的是"某个 Claude"，而不是"你的 Claude Code 会话"。那也是
成立的设计，只是不是同一件事——在选之前值得知道。

**3. 批准回答的是 CLI 自己的权限提示。**

按下 **允许**，bot 会向终端里那个真实的权限提示发送 `Enter`；**拒绝** 则发送
`Escape`。Claude Code 的权限机制始终在位、始终说了算——既没有
`--dangerously-skip-permissions`，也没有用 bot 端的白名单去顶替它。

在这之上还有一层策略，因为"什么都问"正是批准失效的原因：

| 情况 | 结果 |
| --- | --- |
| 非破坏性 | 静默放行 |
| 破坏性，但不在受保护路径内 | 放行（仓库里的 `rm -rf ./build`） |
| 破坏性 **且** 指向受保护路径 | **询问**，附完整命令 |
| `rm -rf /`、`rm -rf $VAR/`、`mkfs`、写 `/dev/sda`…… | **一律询问** |

拿不准时一律倒向"询问"。配置读不到、命令解析不了、抛了异常——任何一种都不会
变成放行。

### 其他差异

* **Claude 可以反过来问你。** MCP 工具 `ask_user` 会阻塞直到你回答，并把选项渲染成
  按钮。多数桥接是单向的。
* **进度只用一条消息不断编辑**——任务计数、最近几次工具调用，以及每个运行中的
  子智能体一行。不会刷屏。
* **敏感信息先脱敏再发到手机**：bearer token、`--password`、`sk-`/`ghp_`/`xox`/`AKIA`
  形态，以及 URL 里的凭据。
* **绝不截断。** 长批准和长报告以附件形式完整送出。半份 diff 是没法批准的。
* **hook 只 import 标准库，并且永远 exit 0。** bot 挂了、队列写不进去，Claude Code
  都察觉不到。
* **各组件之间没有网络。** hook 和 bot 通过原子写入的文件队列通信，bot 重启不丢
  消息，hook 也从不阻塞。
* **界面多语言**——内置英文和日文，加一种语言只需在
  [`i18n.py`](../src/disclaude/i18n.py) 里加一个 dict。
* **用 Python 写的。** 我找到的其他桥接全是 TypeScript / Node。

### 对方更强的地方

把这些讲清楚，比宣称全面领先对你更有用。

* **一个服务器管多台机器**——DisCode 和 claudecode-discord 都做得很正规。本项目是
  一个 bot 对一台机器。
* **容器隔离**——discord-agent-bridge 能把智能体跑在 Docker 里。
* **Discord 之外的通道**——Claude-Code-Remote 还支持邮件和 Telegram。
* **Windows**——本项目需要 `tmux`，所以面向 Linux、macOS 或 WSL。

---

## 实际效果

```
#claude-code (论坛频道)
│
├─ 🟢 [3/5] 修复 login.py 的 token 过期问题        ← 标题和标签会自己更新
│   │
│   │  你 › 会话过一小时就一直 401，帮我看看
│   │
│   │  🤖 `[1/5]` 开始: 复现过期问题
│   │     -# 🔎 search: refresh_token
│   │     -# 📄 read: auth.py
│   │     -# 👤 agent 1 🛠️ bash: pytest tests/test_auth.py -x
│   │
│   │  ┌────────────────────────────────────────┐
│   │  │ **需要批准** `Bash` — rm -r / -f         │  ← 红色卡片，一定会响
│   │  │ ```bash                                 │
│   │  │ rm -rf ~/.config/myapp/cache            │
│   │  │ ```                                     │
│   │  │  [ 允许 ]  [ 拒绝 ]                      │
│   │  └────────────────────────────────────────┘
│   │
│   │  🤖 修好了。`refresh_token` 拿去和 `iat` 而不是 `exp` 比较，
│   │     所以超过一小时的 token 全被判失败。auth.py:88。测试已通过。
│
└─ ✅ [完成] 检查队列分发路径
```

---

## 快速开始

如果 Claude Code 已经能用，大约五分钟。

### 1. 安装

```bash
pip install git+https://github.com/0rnot/dis-claude
```

（PyPI 发布正在准备中，在此之前请从仓库安装。）

另外需要 `tmux`（`apt install tmux` / `brew install tmux`），以及 `PATH` 里的
`claude`。

### 2. 建一个 Discord bot

1. [Discord Developer Portal](https://discord.com/developers/applications) →
   **New Application** → **Bot** → **Reset Token**，保存 token。
2. 在 **Bot** 页面启用 **Message Content Intent**。
3. **OAuth2 → URL Generator**：scope 选 `bot` 和 `applications.commands`；
   权限选 *View Channels*、*Send Messages*、*Send Messages in Threads*、
   *Create Public Threads*、*Manage Threads*、*Embed Links*、*Attach Files*、
   *Add Reactions*、*Read Message History*、*Manage Messages*。
4. 邀请进你的服务器。
5. 建一个**论坛**频道，右键 → 复制频道 ID（需要先在 Discord 高级设置里打开开发者
   模式）。

### 3. 接线

```bash
dis-claude init
```

它会写入 `~/.dis-claude/config.json`，把 hook 条目**合并**进
`~/.claude/settings.json`（先备份，且不动已有配置），并用 `claude mcp add` 注册
MCP 服务器。

然后填两个 ID，导出 token：

```bash
$EDITOR ~/.dis-claude/config.json   # forum_channel_id, owner_user_id
export DISCORD_TOKEN='...'
```

### 4. 检查并运行

```bash
dis-claude doctor
dis-claude bot
```

### 5. 开始用

在论坛频道发一个帖子并发消息。第一条消息会启动会话，并成为它的第一条指令。之后的
消息都会进入这个会话。

要指定工作目录，就在**帖子标题**开头写 `cwd:`：

```
cwd:/home/you/projects/api   token 过期问题排查
```

---

## 操作

| 想做什么 | 怎么做 |
| --- | --- |
| 启动会话 | 在论坛发帖并发消息 |
| 下达指令 | 在帖子里发消息 |
| 发很长的内容 | `/cc-long`（弹出对话框，换行会保留） |
| 回答问题 | 点按钮、直接回复，或长按 →「Answer this」 |
| **批准操作** | 点 **允许** / **拒绝** |
| 传文件 | 直接上传附件，Claude 收到的是路径 |
| 执行斜杠命令 | `/cc-cmd compact`（不用带开头的 `/`） |
| **看终端画面** | `/cc-screen` |
| **操作 TUI** | `/cc-key Down Down Enter` |
| 查看改动 | `/cc-diff` |
| 中断 | `/cc-stop`，或长按 →「Interrupt」 |
| 结束会话 | `/cc-end` |
| 列出会话 | `/cc-status` |

表情反应表示结果：⌨️ 已送达，✅ 回答已接收。

---

## 工作原理

```
   Discord                    文件队列                    你的机器
  ┌────────┐            ┌────────────────────┐          ┌───────────────┐
  │  帖子   │◄──────────►│ queue/outbox  ───► │◄────────►│ Claude Code   │
  │        │            │ queue/inbox   ◄─── │  hooks   │  （在 tmux 里）│
  │  按钮   │            │ queue/files        │   MCP    │               │
  └────────┘            └────────────────────┘          └───────────────┘
       ▲                          ▲                             ▲
       │                          │                             │
   dis-claude bot              原子写入                   tmux send-keys
   (discord.py)             （完全无网络）               paste-buffer -p
```

三个只通过文件交流的进程：

* **`dis-claude bot`**——常驻。分发 outbox、渲染 Discord、把输入推进 tmux。
* **`dis-claude hook <Event>`**——由 Claude Code 按事件拉起。只用标准库，永远 exit 0。
* **`dis-claude mcp`**——由 Claude Code 拉起。提供 `ask_user`、`tell_user`、
  `set_thread_title`。

写入都是先写到唯一的临时文件名，再 `os.replace` 就位，读方永远看不到半截文件。
不监听任何端口。

### 花了些功夫才搞对的细节

写下来是因为它们并不显然。如果你 fork 这个项目，不然就会按同样的顺序再踩一遍。

* **帖子改名限制为每十分钟两次。** 无视它会拿到 429，之后*所有*改名都被丢弃。
  这里做了 330 秒防抖，状态改用不受限速的论坛标签来表示。
* **多行输入需要 bracketed paste。** `tmux paste-buffer -p`，短暂停顿后再按
  `Enter`。没有 `-p`，消息第一行就被提交、其余留在原地；不停顿，长粘贴会在读完
  之前被提交。
* **`tmux new-session` 必须带 `-d`。** 否则 tmux 会尝试挂到当前终端上，而在
  systemd 下根本没有终端，会直接死在 `open terminal failed: not a terminal`。
* **帖子 ID 必须用 `env VAR=...` 传，不能 `export`。** tmux *服务器*已在运行时，
  新会话继承的是*服务器启动时*的环境，export 的变量根本到不了。
* **嵌套的 `claude` 也会发 `SessionEnd`。** 会话里执行 `claude mcp list` 就会触发，
  并继承同一个帖子 ID。当真处理会杀掉真实会话所在的 tmux，所以未绑定的
  `SessionEnd` 一律丢弃。
* **防重复点击不能靠"记住已回答"。** 集合会溢出，被淘汰的条目会让几天前的卡片看
  起来还没被回答。判定标准是"这个帖子是否仍在等这条提问的回答"——每个帖子只有一
  条，回答或过期都会清掉。
* **`Stop` 可能在最后一条消息写入之前触发。** 直接读尾部会汇报*上一轮*的回答，并
  静默丢掉这一轮。这里用 transcript 中的位置加内容指纹共同判定，并把读取窗口撑到
  真正装得下这一轮为止。
* **周期任务一旦抛出异常就永远不再运行，而且悄无声息。** 所有循环都做了包裹。

---

## 配置

`~/.dis-claude/config.json`。完整说明见
[docs/configuration.md](configuration.md)，最常改的部分：

```jsonc
{
  "language": "en",                  // 也可以是 "ja"
  "discord": {
    "forum_channel_id": "...",
    "owner_user_id": "..."           // 留空的话，能看到频道的人都能操作
  },
  "launcher": {
    "default_cwd": "~/projects",
    "claude_command": "claude"
  },
  "permission": {
    "auto_allow": true,              // false = 什么都要确认
    "protected_paths": ["~/.ssh", "~/.gnupg", "~/.claude"],
    "deny_tools": []                 // 例如 ["Bash"]，让 shell 永远无法远程批准
  },
  "thread": {
    "tags": { "working": "", "waiting": "", "done": "", "error": "" }
  }
}
```

论坛标签是可选的。在频道里建四个标签、把 ID 填进去，频道列表上就能一眼看出会话
状态。

---

## 安全

这一节请务必读。你是在把一个 shell 放到手机上。

* **一定要设 `owner_user_id`。** 不设的话，能看到频道的任何人都能在你的机器上跑
  Claude Code。
* **放在私有服务器的私有频道里。** 这不是公开 bot。
* **点击比打字省事**，这是双刃剑：在手机上批准比在终端上批准的心理成本低，也就更
  容易不看就点。正因如此，批准卡片给的是**完整命令**而不是摘要。点之前先读。
* **敏感信息脱敏是尽力而为。** 它能覆盖常见形态，但不是保证，也不构成把生产凭据
  往这里过的理由。
* **`deny_tools` 是硬性兜底。** 写 `["Bash"]`，shell 命令就永远无法从 Discord 批准。
* **bot 只读取自己主目录内的附件路径。** 队列消息无法指向任意文件。

---

## 排查

**Discord 上什么都没有。** 看 `ls ~/.dis-claude/queue/outbox`：如果文件在
堆积，说明 bot 没在分发；如果是空的而且什么都没到，说明 hook 没触发，跑
`dis-claude doctor`。

**hook 不触发。** `hooks.<Event>` 必须是匹配器组的**数组**。写成对象会被静默忽略。
重新跑 `dis-claude init`。

**hook 行为不对。** hook 会有意吞掉自己的异常，但会留痕：
`~/.dis-claude/hook-errors.log`。

**会话起来了但消息进不去。** `tmux ls` 里应该有 `dis_<帖子ID>`。没有就是启动失败，
`/cc-end` 后重新发一次。

**帖子标题不更新了。** 撞上限速了，大约十分钟内会自行恢复。

**`ask_user` 一直不返回。** 看 `queue/outbox` 里有没有 `ask` 条目。没有的话卡住的
是 MCP 服务器，不是 bot。

---

## 参与贡献

欢迎提 Issue 和 Pull Request，见 [CONTRIBUTING.md](../CONTRIBUTING.md)。
**尤其欢迎翻译，大约十分钟就能做完**：把
[`src/disclaude/i18n.py`](../src/disclaude/i18n.py) 里的 `EN` 字典复制一份，翻译其中
的值，再加进 `CATALOGS`。缺失的 key 会回退到英文，所以译一半也立刻能用。

## 许可证

MIT，见 [LICENSE](../LICENSE)。
