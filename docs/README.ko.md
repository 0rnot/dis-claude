# dis-claude

**Claude Code를 휴대폰에서 돌린다.** Discord 포럼 스레드 하나가 Claude Code 세션
하나입니다. 보고는 알아서 도착하고, 승인은 두 번 탭이면 끝나며, 그러면서도 실제로
돌고 있는 건 터미널에서 `tmux attach`로 붙을 수 있는 진짜 `claude` 프로세스입니다.

[![License: MIT](https://img.shields.io/badge/License-MIT-informational.svg)](../LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![discord.py](https://img.shields.io/badge/discord.py-2.4%2B-5865F2.svg)](https://github.com/Rapptz/discord.py)

**English** · [README.md](../README.md)  |  **日本語** · [README.ja.md](README.ja.md)  |  **中文** · [README.zh-CN.md](README.zh-CN.md)

---

## 기존 Claude Code × Discord 브리지와 무엇이 다른가

이런 도구는 이미 여럿 있고, 그중 몇 개는 아주 잘 만들어져 있습니다. 검색에서 처음
나온 것이 아니라 자기에게 맞는 것을 고를 수 있도록, 이 절부터 읽어 주세요.

비교 대상이 될 만한 프로젝트는
[raylin01/DisCode](https://github.com/raylin01/DisCode),
[DoBuDevel/discord-agent-bridge](https://github.com/DoBuDevel/discord-agent-bridge),
[chadingTV/claudecode-discord](https://github.com/chadingTV/claudecode-discord),
[ecmulli/claudecord](https://github.com/ecmulli/claudecord),
[fredchu/discord-claude-code-bot](https://github.com/fredchu/discord-claude-code-bot),
[thcapp/claude-discord-bridge](https://github.com/thcapp/claude-discord-bridge),
[ebibibi/claude-code-discord-bridge](https://github.com/ebibibi/claude-code-discord-bridge),
[JessyTsui/Claude-Code-Remote](https://github.com/JessyTsui/Claude-Code-Remote)
등입니다.

### 본질적인 차이 세 가지

**1. 보고를 Claude Code의 hook 라이프사이클에서 가져온다. 그것도 전부.**

기존 구현이 출력을 가져오는 방식은 크게 세 가지입니다. `tmux capture-pane` 폴링
(discord-agent-bridge는 30초마다 화면을 찍어 차분을 냅니다), Agent SDK로 하위
프로세스를 돌려 스트리밍(claudecode-discord), 또는 hook을 몇 개만 연결(DisCode는
`PreToolUse`, `SessionStart`, `SessionEnd`).

이 프로젝트는 라이프사이클 전체를 구독합니다.

`SessionStart` · `UserPromptSubmit` · `Stop` · `StopFailure` · `Notification` ·
`TaskCreated` · `TaskCompleted` · `PostToolUse` · `PostToolUseFailure` ·
`SubagentStart` · `SubagentStop` · `PreCompact` · `PostCompact` ·
`PermissionDenied` · `CwdChanged` · `SessionEnd` · `PermissionRequest`

그래서 시스템 프롬프트에 "수시로 보고해 주세요"라고 쓸 필요가 없습니다. 보고는
모델이 할지 말지 정하는 일이 아니게 되므로, 잊어버리는 일도 과하게 하는 일도
없습니다. 화면 폴링으로는 작업 경계도, 어느 서브에이전트가 무엇을 하는지도 보이지
않습니다. 이쪽은 보입니다.

**2. 다시 만든 것이 아니라, 당신의 CLI 세션 그 자체다.**

Claude Code는 직접 실행할 때와 똑같은 형태로 `tmux` 안에서 돕니다. 따라서,

* `tmux attach -t dis_<스레드ID>`로 작업 중인 세션에 그대로 들어가 계속 칠 수 있습니다.
* 대화형 TUI도 Discord에서 조작할 수 있습니다. `/cc-cmd model` 후 `/cc-key Down Enter`.
* bot이 재시작하거나 죽어도 세션은 살아 있습니다. 복귀할 때 `tmux list-sessions`로
  대응 관계를 다시 만듭니다.

Agent SDK 기반 브리지가 돌리는 것은 "어떤 Claude"이지 "당신의 Claude Code 세션"이
아닙니다. 그것도 나름의 장점이 있는 설계이지만 다른 물건이며, 고르기 전에 알아둘
가치가 있습니다.

**3. 승인은 CLI 본래의 권한 프롬프트에 답한다.**

**허용**을 누르면 터미널에 떠 있는 진짜 권한 프롬프트로 `Enter`가 전달됩니다.
**거부**는 `Escape`입니다. Claude Code의 권한 시스템이 그대로 살아 있고 여전히
최종 결정권을 가집니다. `--dangerously-skip-permissions`도, bot 쪽 허용 목록으로
대체하는 것도 하지 않았습니다.

그 위에 판정 계층이 있습니다. 전부 물어보는 것이야말로 승인을 무력화하는 길이기
때문입니다.

| 상황 | 결과 |
| --- | --- |
| 파괴적이지 않음 | 조용히 허용 |
| 파괴적이지만 보호 경로 밖 | 허용 (저장소 안의 `rm -rf ./build`) |
| 파괴적 **이면서** 보호 경로를 향함 | **확인**, 명령 전문과 함께 |
| `rm -rf /`, `rm -rf $VAR/`, `mkfs`, `/dev/sda` 쓰기… | **항상 확인** |

애매하면 언제나 "확인" 쪽으로 기웁니다. 설정을 못 읽거나, 명령을 해석하지 못하거나,
예외가 나면 — 어느 쪽도 허용이 되지 않습니다.

### 그 밖의 차이

* **Claude가 당신에게 물어볼 수 있다.** MCP 도구 `ask_user`는 답이 올 때까지
  블로킹하며 선택지를 버튼으로 렌더링합니다. 대부분의 브리지는 단방향입니다.
* **진행 상황은 메시지 하나를 계속 편집**합니다. 작업 카운터, 최근 도구 호출 몇 개,
  그리고 돌고 있는 서브에이전트마다 한 줄. 새 메시지로 도배되지 않습니다.
* **비밀은 가린 뒤에 보냅니다.** bearer 토큰, `--password`, `sk-`/`ghp_`/`xox`/`AKIA`
  형태, URL에 박힌 자격 증명.
* **절대 잘라내지 않습니다.** 긴 승인과 보고는 첨부 파일로 통째로 보냅니다. 반쪽짜리
  diff는 승인할 수 있는 것이 아닙니다.
* **hook은 표준 라이브러리만 import하고 항상 exit 0.** bot이 죽어 있어도 큐를 쓸 수
  없어도 Claude Code는 눈치채지 못합니다.
* **구성 요소 사이에 네트워크가 없습니다.** hook과 bot은 원자적 쓰기를 쓰는 파일
  큐로 이야기합니다. bot을 재시작해도 잃는 것이 없고, hook은 블로킹하지 않습니다.
* **다국어 UI** — 영어와 일본어가 기본 포함이며, 언어 추가는
  [`i18n.py`](../src/disclaude/i18n.py)의 dict 하나면 됩니다.
* **Python으로 작성.** 찾아본 다른 브리지는 전부 TypeScript / Node였습니다.

### 저쪽이 더 나은 점

전부 이겼다고 쓰는 것보다 이게 더 도움이 될 겁니다.

* **서버 하나로 여러 머신** — DisCode와 claudecode-discord는 제대로 지원합니다.
  이쪽은 bot 하나당 머신 하나입니다.
* **컨테이너 격리** — discord-agent-bridge는 Docker 안에서 에이전트를 돌릴 수 있습니다.
* **Discord 이외의 경로** — Claude-Code-Remote는 이메일과 Telegram도 지원합니다.
* **Windows** — 이쪽은 `tmux`가 필요하므로 Linux, macOS, WSL 대상입니다.

---

## 실제 모습

```
#claude-code (포럼 채널)
│
├─ 🟢 [3/5] login.py의 토큰 만료 문제 수정         ← 이름과 태그는 알아서 바뀝니다
│   │
│   │  나 › 한 시간 지나면 계속 401이 나요, 봐 주세요
│   │
│   │  🤖 `[1/5]` 시작: 만료 재현
│   │     -# 🔎 search: refresh_token
│   │     -# 📄 read: auth.py
│   │     -# 👤 agent 1 🛠️ bash: pytest tests/test_auth.py -x
│   │
│   │  ┌────────────────────────────────────────┐
│   │  │ **승인 필요** `Bash` — rm -r / -f         │  ← 빨간 카드, 반드시 울립니다
│   │  │ ```bash                                 │
│   │  │ rm -rf ~/.config/myapp/cache            │
│   │  │ ```                                     │
│   │  │  [ 허용 ]  [ 거부 ]                      │
│   │  └────────────────────────────────────────┘
│   │
│   │  🤖 고쳤습니다. `refresh_token`을 `exp`가 아니라 `iat`와 비교하고 있어서
│   │     한 시간보다 오래된 토큰이 전부 걸러졌습니다. auth.py:88.
│   │     테스트 통과했습니다.
│
└─ ✅ [완료] 큐 전달 경로 점검
```

---

## 빠른 시작

Claude Code가 이미 돌아간다면 5분이면 됩니다.

### 1. 설치

```bash
pip install git+https://github.com/0rnot/dis-claude
```

(PyPI 배포는 준비 중입니다. 그때까지는 저장소에서 설치해 주세요.)

그 외에 `tmux`(`apt install tmux` / `brew install tmux`), 그리고 당연히 `PATH`에 있는
`claude`가 필요합니다.

### 2. Discord bot 만들기

1. [Discord Developer Portal](https://discord.com/developers/applications) →
   **New Application** → **Bot** → **Reset Token**. 토큰을 보관하세요.
2. **Bot** 화면에서 **Message Content Intent**를 켭니다.
3. **OAuth2 → URL Generator**: 스코프는 `bot`과 `applications.commands`.
   권한은 *View Channels*, *Send Messages*, *Send Messages in Threads*,
   *Create Public Threads*, *Manage Threads*, *Embed Links*, *Attach Files*,
   *Add Reactions*, *Read Message History*, *Manage Messages*.
4. 서버에 초대합니다.
5. 전용 **포럼** 채널을 만들고 우클릭 → 채널 ID 복사(Discord 고급 설정에서 개발자
   모드를 켜 두어야 합니다).

### 3. 연결

```bash
dis-claude init
```

`~/.dis-claude/config.json`을 쓰고, `~/.claude/settings.json`에 hook 항목을
**병합**하며(먼저 백업하고, 기존 설정은 건드리지 않습니다), `claude mcp add`로 MCP
서버를 등록합니다.

그다음 ID 두 개를 채우고 토큰을 환경 변수로 넣습니다.

```bash
$EDITOR ~/.dis-claude/config.json   # forum_channel_id, owner_user_id
export DISCORD_TOKEN='...'
```

### 4. 확인하고 실행

```bash
dis-claude doctor
dis-claude bot
```

### 5. 사용

포럼 채널에 스레드를 만들고 메시지를 보내면 됩니다. 그 첫 메시지가 세션을 띄우고,
그대로 첫 지시가 됩니다. 이후 메시지는 그 세션으로 들어갑니다.

작업 디렉터리를 지정하려면 **스레드 이름** 앞에 `cwd:`를 붙입니다.

```
cwd:/home/you/projects/api   토큰 만료 조사
```

---

## 조작

| 하고 싶은 것 | 방법 |
| --- | --- |
| 세션 시작 | 포럼에 스레드를 만들고 메시지 전송 |
| 지시하기 | 스레드에 메시지 전송 |
| 긴 내용 보내기 | `/cc-long` (대화 상자가 열리고, 줄바꿈이 유지됩니다) |
| 질문에 답하기 | 버튼, 답장, 또는 길게 누르기 →「Answer this」 |
| **작업 승인** | **허용** / **거부** 탭 |
| 파일 전달 | 첨부하면 Claude에는 경로가 전달됩니다 |
| 슬래시 명령 실행 | `/cc-cmd compact` (앞의 `/`는 불필요) |
| **터미널 화면 보기** | `/cc-screen` |
| **TUI 조작** | `/cc-key Down Down Enter` |
| 변경 확인 | `/cc-diff` |
| 중단 | `/cc-stop`, 또는 길게 누르기 →「Interrupt」 |
| 세션 종료 | `/cc-end` |
| 목록 보기 | `/cc-status` |

리액션으로 결과를 알 수 있습니다. ⌨️ 전달 완료, ✅ 답변 접수.

---

## 동작 방식

```
   Discord                    파일 큐                     내 머신
  ┌────────┐            ┌────────────────────┐          ┌───────────────┐
  │ 스레드  │◄──────────►│ queue/outbox  ───► │◄────────►│ Claude Code   │
  │        │            │ queue/inbox   ◄─── │  hooks   │  (tmux 안)     │
  │  버튼   │            │ queue/files        │   MCP    │               │
  └────────┘            └────────────────────┘          └───────────────┘
       ▲                          ▲                             ▲
       │                          │                             │
   dis-claude bot             원자적 쓰기                 tmux send-keys
   (discord.py)            (네트워크 전혀 없음)          paste-buffer -p
```

파일로만 만나는 세 개의 프로세스입니다.

* **`dis-claude bot`** — 상주. outbox를 전달하고, Discord를 그리고, 입력을 tmux로
  밀어 넣습니다.
* **`dis-claude hook <Event>`** — Claude Code가 이벤트마다 띄웁니다. 표준 라이브러리만
  쓰고 항상 exit 0.
* **`dis-claude mcp`** — Claude Code가 띄웁니다. `ask_user`, `tell_user`,
  `set_thread_title`을 제공합니다.

쓰기는 고유한 임시 이름에 쓴 뒤 `os.replace`로 자리에 놓기 때문에, 읽는 쪽이 쓰다 만
파일을 잡는 일이 없습니다. 포트는 하나도 열지 않습니다.

### 제대로 만들기까지 시간이 걸린 부분

자명하지 않아서 남깁니다. 이 프로젝트를 fork한다면, 모르면 같은 순서로 밟게 됩니다.

* **스레드 이름 변경은 10분에 2회 제한.** 무시하면 429가 돌아오고, 그 뒤의 변경이
  *전부* 버려집니다. 330초 디바운스를 두고, 상태는 레이트 리밋이 없는 포럼 태그로
  표시합니다.
* **여러 줄 입력에는 bracketed paste가 필요합니다.** `tmux paste-buffer -p` 후 잠깐
  쉬고 `Enter`. `-p`가 없으면 첫 줄만 전송되고 나머지가 붕 뜨며, 쉬지 않으면 긴
  붙여넣기가 다 읽히기 전에 전송됩니다.
* **`tmux new-session`에는 `-d`가 필수.** 없으면 현재 터미널에 붙으려 하는데,
  systemd 아래에는 터미널이 없어서 `open terminal failed: not a terminal`로 즉사합니다.
* **스레드 ID는 `export`가 아니라 `env VAR=...`로 전달.** tmux *서버*가 이미 돌고
  있으면 새 세션은 *서버가 시작될 때*의 환경을 물려받으므로 export한 변수는 도달하지
  않습니다.
* **중첩된 `claude`도 `SessionEnd`를 냅니다.** 세션 안에서 `claude mcp list`를 치면
  같은 스레드 ID를 물려받은 채로 발화합니다. 곧이곧대로 처리하면 진짜 세션이 사는
  tmux를 죽이므로, 바인딩되지 않은 `SessionEnd`는 버립니다.
* **중복 클릭 방지를 "답한 것을 기억"으로 만들면 안 됩니다.** 기억은 넘치고, 밀려난
  항목 때문에 며칠 전 카드가 아직 답하지 않은 것처럼 보입니다. 판정 기준은 "이
  스레드가 아직 그 질문의 답을 기다리는가"입니다. 스레드당 하나이며 답해도 만료돼도
  사라집니다.
* **`Stop`은 마지막 메시지가 기록되기 전에 발화할 수 있습니다.** 그대로 끝을 읽으면
  *이전 턴*의 답을 보고하고 이번 것을 조용히 잃습니다. transcript 안의 위치와 본문
  지문을 함께 보고, 턴이 실제로 들어갈 때까지 읽는 창을 넓힙니다.
* **주기 작업은 예외가 한 번 새면 두 번 다시 돌지 않습니다.** 게다가 조용히. 전부
  감싸 두었습니다.

---

## 설정

`~/.dis-claude/config.json`입니다. 전체 항목은
[docs/configuration.md](configuration.md)에 있고, 자주 만지는 부분은 이 정도입니다.

```jsonc
{
  "language": "en",                  // "ja"도 가능
  "discord": {
    "forum_channel_id": "...",
    "owner_user_id": "..."           // 비워 두면 채널을 볼 수 있는 사람은 누구나 조작 가능
  },
  "launcher": {
    "default_cwd": "~/projects",
    "claude_command": "claude"
  },
  "permission": {
    "auto_allow": true,              // false = 전부 확인
    "protected_paths": ["~/.ssh", "~/.gnupg", "~/.claude"],
    "deny_tools": []                 // 예: ["Bash"]로 셸은 원격 승인 불가
  },
  "thread": {
    "tags": { "working": "", "waiting": "", "done": "", "error": "" }
  }
}
```

포럼 태그는 선택입니다. 채널에 태그 네 개를 만들고 ID를 넣으면, 채널 목록에서 세션
상태가 한눈에 보입니다.

---

## 보안

이 절은 꼭 읽어 주세요. 휴대폰에 셸을 두는 이야기입니다.

* **`owner_user_id`를 반드시 설정하세요.** 없으면 채널을 볼 수 있는 누구나 당신의
  머신에서 Claude Code를 돌릴 수 있습니다.
* **비공개 서버의 비공개 채널에서.** 공개 bot용이 아닙니다.
* **탭은 타이핑보다 가볍고**, 이는 양날입니다. 휴대폰에서의 승인은 터미널에서의
  승인보다 마찰이 적은 만큼, 읽지 않고 누르기 쉬워집니다. 그래서 승인 카드에는
  요약이 아니라 **명령 전문**이 실립니다. 누르기 전에 읽으세요.
* **비밀 마스킹은 최선 노력입니다.** 흔한 형태는 잡지만 보장은 아니며, 운영 자격
  증명을 여기로 흘려보낼 이유가 되지 않습니다.
* **`deny_tools`가 최종 방벽입니다.** `["Bash"]`라고 쓰면 다른 무엇과 관계없이 셸은
  Discord에서 승인할 수 없습니다.
* **bot은 자기 홈 디렉터리 안의 첨부 경로만 읽습니다.** 큐 메시지가 임의 파일을
  가리킬 수는 없습니다.

---

## 잘 안 될 때

**Discord에 아무것도 안 나옵니다.** `ls ~/.dis-claude/queue/outbox`를 보세요.
쌓여 있으면 bot이 전달하지 않는 것이고, 비어 있는데 아무것도 오지 않았다면 hook이
발화하지 않는 것이니 `dis-claude doctor`.

**hook이 발화하지 않습니다.** `hooks.<이벤트>`는 매처 그룹의 **배열**이어야 합니다.
객체로 쓰면 조용히 무시됩니다. `dis-claude init`을 다시 실행하세요.

**hook 동작이 이상합니다.** hook은 의도적으로 예외를 삼키지만 흔적은 남깁니다.
`~/.dis-claude/hook-errors.log`.

**세션은 뜨는데 메시지가 안 들어갑니다.** `tmux ls`에 `dis_<스레드ID>`가 보여야
합니다. 없다면 실행에 실패한 것이니 `/cc-end` 후 다시 보내세요.

**스레드 이름이 갱신되지 않습니다.** 레이트 리밋에 걸린 것이며, 10분쯤이면 저절로
회복됩니다.

**`ask_user`가 돌아오지 않습니다.** `queue/outbox`에 `ask` 항목이 있는지 보세요.
없다면 막힌 쪽은 bot이 아니라 MCP 서버입니다.

---

## 기여

Issue와 Pull Request 모두 환영합니다([CONTRIBUTING.md](../CONTRIBUTING.md)).
**번역은 특히 환영이며 10분이면 끝납니다.**
[`src/disclaude/i18n.py`](../src/disclaude/i18n.py)의 `EN` dict를 통째로 복사해 값을
번역하고 `CATALOGS`에 추가하면 됩니다. 빠진 키는 영어로 폴백하므로, 절반만 해도
바로 쓸모가 있습니다.

## 라이선스

MIT. [LICENSE](../LICENSE)를 보세요.
