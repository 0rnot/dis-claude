"""User-facing strings, in the language chosen by ``config.json``.

Only text that reaches a human in Discord lives here. Log lines stay English:
they end up in issue reports, and a translated traceback helps nobody.

Adding a language means adding one dict below. Missing keys fall back to
English rather than showing the raw key, so a partial translation is useful
immediately -- which is the point of keeping the catalog flat and small.
"""

from __future__ import annotations

from .config import load

EN: dict[str, str] = {
    # --- session lifecycle -------------------------------------------------
    "session.launch_failed": (
        "Could not confirm the session started. A terminal may be open, but it is not "
        "attached to this thread. Run `/cc-end` to clean up, then send a message again."
    ),
    "session.launch_error": "Could not start the session: {error}",
    "session.launcher_disabled": (
        "The launcher is disabled. Check `launcher.enabled` in config.json."
    ),
    "session.none_here": "No session in this thread. Send a message to start one.",
    "session.ended": "Session ended.",
    "session.no_session_to_end": "There is no session in this thread.",
    "session.opened": "Starting work in:\n```\n{cwd}\n```",
    "session.title_done_prefix": "[done] ",
    # --- reports -----------------------------------------------------------
    "report.error_header": "**Error.**\n",
    "report.waiting_header": "**Waiting for your input.**\n",
    "report.compact_started": (
        "Compacting the context ({how}). Older parts of the conversation "
        "become a summary."
    ),
    "report.compact_manual": "manual",
    "report.compact_auto": "automatic",
    "report.compact_done": "Compaction finished.",
    "report.api_error": "Interrupted by an API error: {reason}",
    # --- questions and approvals ------------------------------------------
    "ask.header": "### Question\n",
    "ask.permission_header": "**Approval needed** ",
    "ask.already_answered": "That question has already been answered.",
    "ask.expired": "_This question expired._",
    "ask.answer_prefix": "**Your answer:** ",
    "ask.allow": "Allow",
    "ask.deny": "Deny",
    "ask.not_delivered": "Could not reach the terminal. Please answer there directly.",
    "ask.use_buttons": "Use the buttons on the card to approve. Text replies do not work here.",
    # --- input -------------------------------------------------------------
    "input.send_failed": "Could not deliver the input. {reason}",
    "input.no_tmux": "The tmux session for this thread appears to be gone.",
    "input.sent": "Sent.\n>>> {body}",
    "input.empty": "That was empty.",
    "input.attachments_header": "\n\nAttached files:",
    "input.attachment_failed": "\n(attachment {name} could not be saved)",
    # --- slash commands ----------------------------------------------------
    "cmd.owner_only": "This bot is reserved for its owner.",
    "cmd.status_header": "**Claude Code status**\n",
    "cmd.status_none": "No sessions are running.",
    "cmd.status_waiting": "waiting for you",
    "cmd.status_working": "working",
    "cmd.status_no_input": " (no input channel)",
    "cmd.empty_command": "The command name is empty.",
    "cmd.empty_keys": "No keys given. Example: `Down Down Enter`",
    "cmd.send_failed": "Could not send. The session is not running.",
    "cmd.sent_command": "Sent `/{name}`.",
    "cmd.sent_keys": "Sent `{keys}`.",
    "cmd.interrupted": "Interrupt sent.",
    "cmd.no_screen": "Could not read the terminal screen.",
    "cmd.no_cwd": "Could not determine the working directory.",
    "cmd.diff_empty": "No uncommitted changes.",
    "cmd.diff_failed": "`git diff` failed.",
    # --- modal -------------------------------------------------------------
    "modal.long_title": "Message to Claude Code",
    "modal.answer_title": "Answer the question",
    "modal.input_label": "Message",
    "modal.answer_label": "Answer",
    "modal.input_placeholder": "Multiple lines are fine. This becomes Claude Code's input.",
    "modal.answer_placeholder": "Sent as the answer to that question.",
    "modal.files_label": "Files (optional)",
    "modal.files_hint": "Images or logs. Claude receives the path, not the contents.",
    # --- context menu ------------------------------------------------------
    "ctx.answer": "Answer this",
    "ctx.interrupt": "Interrupt",
}

JA: dict[str, str] = {
    "session.launch_failed": (
        "起動を確認できませんでした。ターミナルは開いているかもしれませんが、"
        "このスレッドには繋がっていません。`/cc-end` で片付けてから、もう一度送ってください。"
    ),
    "session.launch_error": "起動できませんでした: {error}",
    "session.launcher_disabled": "ランチャーが無効です。config.json の launcher.enabled を確認してください。",
    "session.none_here": "このスレッドにセッションがありません。メッセージを送ると起動します。",
    "session.ended": "セッションを終了しました。",
    "session.no_session_to_end": "このスレッドにセッションはありません。",
    "session.opened": "作業を始めます。\n```\n{cwd}\n```",
    "session.title_done_prefix": "[完了] ",
    "report.error_header": "**エラーです。**\n",
    "report.waiting_header": "**入力を待っています。**\n",
    "report.compact_started": "文脈を圧縮します（{how}）。少し前の話は要約に置き換わります。",
    "report.compact_manual": "手動",
    "report.compact_auto": "自動",
    "report.compact_done": "圧縮が終わりました。",
    "report.api_error": "API エラーで中断しました: {reason}",
    "ask.header": "### 確認をお願いします\n",
    "ask.permission_header": "**承認待ち** ",
    "ask.already_answered": "その質問には答え済みです。",
    "ask.expired": "_この質問は期限切れです。_",
    "ask.answer_prefix": "**回答:** ",
    "ask.allow": "許可",
    "ask.deny": "拒否",
    "ask.not_delivered": "端末に届きませんでした。ターミナルで直接答えてください。",
    "ask.use_buttons": "承認はカードのボタンで答えてください。文章では返せません。",
    "input.send_failed": "入力を送れませんでした。{reason}",
    "input.no_tmux": "このスレッドの tmux セッションが見つかりません。",
    "input.sent": "送りました。\n>>> {body}",
    "input.empty": "空でした。",
    "input.attachments_header": "\n\n添付ファイル:",
    "input.attachment_failed": "\n(添付 {name} は保存に失敗しました)",
    "cmd.owner_only": "この bot は所有者専用です。",
    "cmd.status_header": "**Claude Code の状況**\n",
    "cmd.status_none": "動いているセッションはありません。",
    "cmd.status_waiting": "返事待ち",
    "cmd.status_working": "作業中",
    "cmd.status_no_input": "（入力経路なし）",
    "cmd.empty_command": "コマンド名が空です。",
    "cmd.empty_keys": "キーが空です。例: `Down Down Enter`",
    "cmd.send_failed": "送れませんでした。セッションが動いていません。",
    "cmd.sent_command": "`/{name}` を送りました。",
    "cmd.sent_keys": "`{keys}` を送りました。",
    "cmd.interrupted": "中断を送りました。",
    "cmd.no_screen": "端末の画面を取れませんでした。",
    "cmd.no_cwd": "作業ディレクトリを特定できませんでした。",
    "cmd.diff_empty": "コミットしていない変更はありません。",
    "cmd.diff_failed": "`git diff` に失敗しました。",
    "modal.long_title": "Claude Code への指示",
    "modal.answer_title": "質問への回答",
    "modal.input_label": "指示",
    "modal.answer_label": "回答",
    "modal.input_placeholder": "複数行で書けます。そのまま Claude Code の入力になります。",
    "modal.answer_placeholder": "この質問への回答として返します。",
    "modal.files_label": "ファイル（任意）",
    "modal.files_hint": "画像やログをそのまま渡せます。Claude にはパスだけが渡ります。",
    "ctx.answer": "これに答える",
    "ctx.interrupt": "中断",
}

CATALOGS: dict[str, dict[str, str]] = {"en": EN, "ja": JA}

_lang: str | None = None


def language() -> str:
    global _lang
    if _lang is None:
        _lang = str(load().get("language") or "en").lower()
        if _lang not in CATALOGS:
            _lang = "en"
    return _lang


def set_language(lang: str) -> None:
    """Override the configured language (used by tests and ``--lang``)."""
    global _lang
    _lang = lang if lang in CATALOGS else "en"


def t(key: str, **kwargs) -> str:
    """Look up ``key``, falling back to English, then to the key itself."""
    text = CATALOGS.get(language(), EN).get(key) or EN.get(key) or key
    if not kwargs:
        return text
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError):
        return text
