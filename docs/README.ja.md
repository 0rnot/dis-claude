# dis-claude

**Claude Code をスマホから動かす。** Discord のフォーラムスレッド 1 本が Claude Code
セッション 1 本。報告は勝手に届き、承認は 2 タップで済み、しかも中身は端末から
`tmux attach` できる本物の `claude` プロセスです。

[![License: MIT](https://img.shields.io/badge/License-MIT-informational.svg)](../LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![discord.py](https://img.shields.io/badge/discord.py-2.4%2B-5865F2.svg)](https://github.com/Rapptz/discord.py)

**English** · [README.md](../README.md)  |  **中文** · [README.zh-CN.md](README.zh-CN.md)  |  **한국어** · [README.ko.md](README.ko.md)

---

## 既存の Claude Code × Discord 連携との違い

この手のツールは既にいくつもあり、出来のいいものも複数あります。最初に見つけた
ものではなく、合うものを選べるように、まずここを読んでください。

比較対象になるのは
[raylin01/DisCode](https://github.com/raylin01/DisCode)、
[DoBuDevel/discord-agent-bridge](https://github.com/DoBuDevel/discord-agent-bridge)、
[chadingTV/claudecode-discord](https://github.com/chadingTV/claudecode-discord)、
[ecmulli/claudecord](https://github.com/ecmulli/claudecord)、
[fredchu/discord-claude-code-bot](https://github.com/fredchu/discord-claude-code-bot)、
[thcapp/claude-discord-bridge](https://github.com/thcapp/claude-discord-bridge)、
[ebibibi/claude-code-discord-bridge](https://github.com/ebibibi/claude-code-discord-bridge)、
[JessyTsui/Claude-Code-Remote](https://github.com/JessyTsui/Claude-Code-Remote)
あたりです。

### 本質的な違いは 3 つ

**1. 報告を Claude Code の hooks から取る。しかも全部。**

出力の取り方は、既存のものだと大きく 3 通りです。`tmux capture-pane` の
ポーリング（discord-agent-bridge は 30 秒ごとに画面を撮って差分を取る）、
Agent SDK でサブプロセスを回して流す（claudecode-discord）、hooks を数個だけ使う
（DisCode は `PreToolUse` / `SessionStart` / `SessionEnd`）。

このプロジェクトはライフサイクル全体を購読します。

`SessionStart` · `UserPromptSubmit` · `Stop` · `StopFailure` · `Notification` ·
`TaskCreated` · `TaskCompleted` · `PostToolUse` · `PostToolUseFailure` ·
`SubagentStart` · `SubagentStop` · `PreCompact` · `PostCompact` ·
`PermissionDenied` · `CwdChanged` · `SessionEnd` · `PermissionRequest`

だから「随時報告してください」とプロンプトに書く必要がありません。報告はモデルが
選んでやることではなくなるので、忘れることも、逆にやりすぎることもない。画面の
ポーリングではタスクの区切りも、どのサブエージェントが何をしているかも見えません。
こちらは見えます。

**2. 本物の CLI セッション。作り直したものではない。**

Claude Code は自分で叩くときとまったく同じ形で `tmux` の中で動きます。つまり、

* `tmux attach -t dis_<スレッドID>` で、作業中のセッションにそのまま入って続けられる
* 対話 UI も Discord から動かせる。`/cc-cmd model` のあと `/cc-key Down Enter`
* bot が再起動しても落ちても、セッションは生き続ける。復帰時に
  `tmux list-sessions` から対応表を作り直す

Agent SDK 方式のブリッジが動かすのは「ある Claude」であって「あなたの Claude Code
セッション」ではありません。それはそれで筋の通った設計ですが、別物です。選ぶ前に
知っておく価値があります。

**3. 承認は CLI 本来の許可プロンプトに答える。**

**許可**を押すと、端末に出ている本物の許可プロンプトに `Enter` が送られます。
**拒否**なら `Escape`。Claude Code の権限機構がそのまま生きたままで、
`--dangerously-skip-permissions` にも、bot 側の許可リストにも逃げていません。

その上に判定層を置いています。全部聞かれると承認が形骸化するからです。

| 状況 | 結果 |
| --- | --- |
| 破壊的でない | 黙って許可 |
| 破壊的だが保護対象外 | 許可（リポジトリ内の `rm -rf ./build` など） |
| 破壊的 **かつ** 保護対象を向いている | **確認する**（コマンド全文つき） |
| `rm -rf /`、`rm -rf $VAR/`、`mkfs`、`/dev/sda` への書き込み… | **必ず確認する** |

迷ったときは必ず「確認する」側に倒れます。設定が読めない、コマンドを解釈できない、
例外が出た。どれも許可にはなりません。

### そのほかの違い

* **Claude のほうから聞ける。** MCP ツール `ask_user` は答えが返るまでブロックし、
  選択肢をボタンとして出します。多くのブリッジは一方向です。
* **進捗は 1 通を編集し続ける。** タスクの番号、直近のツール実行、走っている
  サブエージェント 1 体につき 1 行。新規投稿の壁にはなりません。
* **秘密は伏せてから送る。** bearer トークン、`--password`、`sk-` / `ghp_` /
  `xox` / `AKIA` の形、URL に埋まった認証情報。
* **切り詰めない。** 長い承認や報告は添付ファイルとして丸ごと出します。半分だけの
  差分は承認できません。
* **hooks は標準ライブラリしか import せず、必ず exit 0。** bot が落ちていても
  キューが書けなくても、Claude Code は気づきません。
* **各部品の間にネットワークが無い。** hooks と bot はアトミック書き込みの
  ファイルキューでつながっています。bot を再起動しても何も失われず、hooks は
  ブロックしません。
* **UI が多言語。** 英語と日本語が同梱。言語を足すのは
  [`i18n.py`](../src/disclaude/i18n.py) の dict 1 つぶんです。
* **Python 製。** 見つかった他のブリッジは全部 TypeScript / Node でした。

### 向こうが優れている点

全面的に勝っていると書くより、こちらのほうが役に立つはずです。

* **1 台の Discord から複数マシン** — DisCode と claudecode-discord はきちんと
  対応しています。こちらは bot 1 本につきマシン 1 台です。
* **コンテナ隔離** — discord-agent-bridge は Docker の中でエージェントを回せます。
* **Discord 以外の経路** — Claude-Code-Remote はメールと Telegram にも出せます。
* **Windows** — こちらは `tmux` が要るので、Linux / macOS / WSL 向けです。

---

## 見た目

```
#claude-code (フォーラムチャンネル)
│
├─ 🟢 [3/5] login.py のトークン期限切れを直す      ← 名前とタグは勝手に変わる
│   │
│   │  あなた › 1 時間経つと 401 になるので見てほしい
│   │
│   │  🤖 `[1/5]` 着手: 期限切れを再現する
│   │     -# 🔎 search: refresh_token
│   │     -# 📄 read: auth.py
│   │     -# 👤 agent 1 🛠️ bash: pytest tests/test_auth.py -x
│   │
│   │  ┌────────────────────────────────────────┐
│   │  │ **承認待ち** `Bash` — rm -r / -f         │  ← 赤いカード。必ず鳴る
│   │  │ ```bash                                 │
│   │  │ rm -rf ~/.config/myapp/cache            │
│   │  │ ```                                     │
│   │  │  [ 許可 ]  [ 拒否 ]                      │
│   │  └────────────────────────────────────────┘
│   │
│   │  🤖 直りました。`refresh_token` を `exp` ではなく `iat` と比べていたので、
│   │     1 時間より古いトークンが全部弾かれていました。auth.py:88。
│   │     テストは通っています。
│
└─ ✅ [完了] キューの配信経路を点検する
```

---

## 使い始める

Claude Code が既に動いているなら 5 分です。

### 1. インストール

```bash
pip install git+https://github.com/0rnot/dis-claude
```

（PyPI への公開は準備中です。それまではリポジトリから入れてください。）

ほかに `tmux`（`apt install tmux` / `brew install tmux`）と、当然ながら `PATH` の
通った `claude` が要ります。

### 2. Discord bot を作る

1. [Discord Developer Portal](https://discord.com/developers/applications) →
   **New Application** → **Bot** → **Reset Token**。トークンを控える。
2. **Bot** の画面で **Message Content Intent** を有効にする。
3. **OAuth2 → URL Generator**: スコープは `bot` と `applications.commands`。
   権限は *View Channels* / *Send Messages* / *Send Messages in Threads* /
   *Create Public Threads* / *Manage Threads* / *Embed Links* / *Attach Files* /
   *Add Reactions* / *Read Message History* / *Manage Messages*。
4. サーバーに招待する。
5. 専用の**フォーラム**チャンネルを作り、右クリック →「チャンネル ID をコピー」
   （Discord の詳細設定で開発者モードを有効にしておくこと）。

### 3. 繋ぐ

```bash
dis-claude init
```

`~/.dis-claude/config.json` を書き、`~/.claude/settings.json` に hooks を
**マージ**し（先にバックアップを取り、既にある設定には触りません）、
`claude mcp add` で MCP サーバーを登録します。

そのあと ID 2 つを書いて、トークンを環境変数に入れます。

```bash
$EDITOR ~/.dis-claude/config.json   # forum_channel_id, owner_user_id
export DISCORD_TOKEN='...'
```

### 4. 確認して起動

```bash
dis-claude doctor
dis-claude bot
```

### 5. 使う

フォーラムチャンネルにスレッドを立てて、メッセージを送るだけです。その 1 通目が
セッションを起動し、そのまま最初の指示になります。以降はそのセッションに届きます。

作業ディレクトリを指定したいときは、**スレッド名**の先頭に `cwd:` を付けます。

```
cwd:/home/you/projects/api   トークン期限切れの調査
```

---

## 操作

| やりたいこと | 操作 |
| --- | --- |
| セッションを起動 | フォーラムにスレッドを立てて発言 |
| 指示を出す | スレッドにメッセージを送る |
| 長い文章を送る | `/cc-long`（ダイアログが開く。改行が保たれる） |
| 質問に答える | ボタン、返信、または長押し →「これに答える」 |
| **操作を承認する** | **許可** / **拒否** をタップ |
| ファイルを渡す | 添付する。Claude にはパスが渡る |
| スラッシュコマンド | `/cc-cmd compact`（先頭の `/` は不要） |
| **端末の画面を見る** | `/cc-screen` |
| **対話 UI を操作する** | `/cc-key Down Down Enter` |
| 変更を確認する | `/cc-diff` |
| 中断する | `/cc-stop`、または長押し →「中断」 |
| セッションを終了 | `/cc-end` |
| 一覧を見る | `/cc-status` |

リアクションで結果が分かります。⌨️ は送信成功、✅ は回答受付。

---

## 仕組み

```
   Discord                  ファイルキュー                自分のマシン
  ┌────────┐            ┌────────────────────┐          ┌───────────────┐
  │スレッド │◄──────────►│ queue/outbox  ───► │◄────────►│ Claude Code   │
  │        │            │ queue/inbox   ◄─── │  hooks   │  （tmux 内）   │
  │ボタン   │            │ queue/files        │   MCP    │               │
  └────────┘            └────────────────────┘          └───────────────┘
       ▲                          ▲                             ▲
       │                          │                             │
   dis-claude bot          アトミック書き込み            tmux send-keys
   (discord.py)          （ネットワーク無し）           paste-buffer -p
```

ファイルだけでつながる 3 つのプロセスです。

* **`dis-claude bot`** — 常駐。outbox を配信し、Discord を描き、入力を tmux へ流す
* **`dis-claude hook <Event>`** — Claude Code がイベントごとに起動。標準ライブラリ
  だけを使い、必ず exit 0
* **`dis-claude mcp`** — Claude Code が起動。`ask_user` / `tell_user` /
  `set_thread_title` を提供

書き込みは一意な一時ファイル名に書いてから `os.replace` するので、読み手が
書きかけを掴むことはありません。ポートは 1 つも開きません。

### 分かるまでに時間がかかった要点

自明ではないので書き残します。fork するなら、ここを知らないと同じ順序で踏みます。

* **スレッド名の変更は 10 分に 2 回まで。** 無視すると 429 が返り、以降の変更が
  *全部*落ちます。330 秒のデバウンスを入れ、状態はレート制限の無いフォーラムタグで
  出しています。
* **複数行の入力には bracketed paste が要る。** `tmux paste-buffer -p` のあと、
  少し待ってから `Enter`。`-p` が無いと 1 行目だけ送信されて残りが宙に浮きます。
  待たないと、長い貼り付けが読み終わる前に送信されます。
* **`tmux new-session` には `-d` が必須。** 無いと今いる端末にアタッチしようと
  しますが、systemd から起動すると端末が無いので
  `open terminal failed: not a terminal` で即死します。
* **スレッド ID は `export` ではなく `env VAR=...` で渡す。** tmux サーバーが既に
  動いていると、新しいセッションは*サーバー起動時*の環境を継ぐので、export した
  変数は届きません。
* **入れ子の `claude` も `SessionEnd` を撃つ。** セッションの中で
  `claude mcp list` を叩くと、同じスレッド ID を継いだまま発火します。真に受けると
  本体が動いている tmux セッションを殺すので、束縛されていない `SessionEnd` は
  捨てます。
* **二度押しの防止は「覚えておく」方式では作れない。** 記憶は溢れ、溢れた古い
  カードは「まだ答えていないもの」に見えます。判定は「今このスレッドがその質問の
  返事を待っているか」。1 スレッドに 1 つで、答えても期限切れでも消えます。
* **`Stop` は最後の発話が書かれる前に走ることがある。** 素直に末尾を読むと*前の
  ターン*の返答を報告し、今回のぶんを黙って失います。位置と本文の指紋の両方で
  判定し、ターンが収まるまで読む窓を広げます。
* **定期タスクは例外が 1 回抜けると二度と走らない。** しかも無言。全部包んであります。

---

## 設定

`~/.dis-claude/config.json` です。全項目は
[docs/configuration.md](configuration.md) にあります。よく触るのはこのあたり。

```jsonc
{
  "language": "ja",                  // "en" も可
  "discord": {
    "forum_channel_id": "...",
    "owner_user_id": "..."           // 空にすると、チャンネルを見られる人は誰でも動かせる
  },
  "launcher": {
    "default_cwd": "~/projects",
    "claude_command": "claude"
  },
  "permission": {
    "auto_allow": true,              // false で全部確認する
    "protected_paths": ["~/.ssh", "~/.gnupg", "~/.claude"],
    "deny_tools": []                 // 例: ["Bash"] でシェルは遠隔承認できなくなる
  },
  "thread": {
    "tags": { "working": "", "waiting": "", "done": "", "error": "" }
  }
}
```

フォーラムタグは任意です。チャンネルにタグを 4 つ作って ID を貼ると、一覧画面で
セッションの状態が色で分かります。

---

## セキュリティ

ここは読んでください。スマホにシェルを置く話です。

* **`owner_user_id` を必ず設定する。** 空だと、チャンネルを見られる人は誰でも
  あなたのマシンで Claude Code を動かせます。
* **プライベートサーバーのプライベートチャンネルで。** 公開 bot 向けではありません。
* **タップは打鍵より軽い。** これは両刃です。スマホでの承認は端末での承認より
  摩擦が小さいぶん、読まずに押しやすくなります。だから承認カードには要約ではなく
  **コマンド全文**が載っています。押す前に読んでください。
* **秘密の伏せ字は best-effort。** よくある形は拾いますが、保証ではありません。
  本番の資格情報をここに通す理由にはなりません。
* **`deny_tools` が最終防壁です。** `["Bash"]` と書けば、他が何であれシェルは
  Discord から承認できません。
* **添付は bot のホームディレクトリ内しか読みません。** キューのメッセージから
  任意のファイルを吸い出す経路はありません。

---

## うまく動かないとき

**Discord に何も出ない。** `ls ~/.dis-claude/queue/outbox` を見ます。
溜まっていれば bot が配信していません。空で何も届いていないなら hooks が発火して
いないので `dis-claude doctor`。

**hooks が発火しない。** `hooks.<イベント>` は**マッチャ群の配列**です。オブジェクトの
まま書くと黙って無視されます。`dis-claude init` をやり直してください。

**hooks の挙動がおかしい。** hooks は意図的に例外を握り潰しますが、痕跡は残します。
`~/.dis-claude/hook-errors.log`。

**起動はするが指示が届かない。** `tmux ls` に `dis_<スレッドID>` が見えるはずです。
無ければ起動に失敗しています。`/cc-end` してから送り直してください。

**スレッド名が更新されなくなった。** レート制限です。10 分ほどで自然に戻ります。

**`ask_user` が返ってこない。** `queue/outbox` に `ask` が出ているか見ます。
出ていなければ、bot ではなく MCP サーバー側で詰まっています。

---

## 貢献

Issue も Pull Request も歓迎します（[CONTRIBUTING.md](../CONTRIBUTING.md)）。
**翻訳は特に歓迎で、10 分ほどで終わります。**
[`src/disclaude/i18n.py`](../src/disclaude/i18n.py) の `EN` を丸ごとコピーして値を
訳し、`CATALOGS` に足すだけです。抜けたキーは英語に落ちるので、途中まででも
すぐ役に立ちます。

## ライセンス

MIT。[LICENSE](../LICENSE) を見てください。
