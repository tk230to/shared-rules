"""gh issue edit / create の前に点検する（PreToolUse）。
本文か件名を変えるのに、点検の印（# issue-reviewed）が無ければ止める。本文の文字数と日付つき見出しは警告だけ。
"""
import json
import re
import sys

MAX_CHARS = 30000
MAX_DATED_HEADINGS = 3


def emit(msgs) -> None:
    text = "gh の点検（警告。止めない）: " + "／".join(msgs) + "。"
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


def main() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        cmd = data.get("tool_input", {}).get("command", "")
    except Exception:
        return 0
    pre = []  # 作成前の重複・日本語の --search は issue-dup-guard.py が判定する
    changes_content = re.search(r"gh\s+issue\s+create\b", cmd) or (
        re.search(r"gh\s+issue\s+edit\b", cmd) and re.search(r"--(body|body-file|title)\b|\s-[bFt]\s", cmd)
    )
    if changes_content and "# issue-reviewed" not in cmd:
        reason = (
            "issue の作成・本文/件名の更新の前に、skill issue-review の項目（テンプレートの章立て・決定事項と理由・"
            "古い情報を残さない・経緯はやり取りだけ・止まっているもの・件名の分類 ほか）を当て、結果をチャットに表で書くこと。"
            "直した後、コマンドの末尾に `# issue-reviewed` を付けて再実行する。"
        )
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
        return 0
    if not re.search(r"gh\s+issue\s+(edit|create)\b", cmd):
        if pre:
            emit(pre)
        return 0
    m = re.search(r"--body-file\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))", cmd)
    if not m:
        emit(pre) if pre else None
        return 0
    path = m.group(1) or m.group(2) or m.group(3)
    if path == "-":
        emit(pre) if pre else None
        return 0
    path = path.replace("$TEMP", __import__("os").environ.get("TEMP", ""))
    try:
        body = open(path, encoding="utf-8").read()
    except Exception:
        if pre:
            emit(pre)
        return 0
    dated = re.findall(r"(?m)^#{1,4} .*20\d{2}[-/]\d{1,2}[-/]\d{1,2}", body)
    msgs = list(pre)
    if len(body) > MAX_CHARS:
        msgs.append(f"本文が {len(body)} 字ある（目安 {MAX_CHARS} 字）。完了した作業・測定・テスト結果は doc/ へ退避する")
    if len(dated) > MAX_DATED_HEADINGS:
        msgs.append(f"日付つきの見出しが {len(dated)} 個ある（目安 {MAX_DATED_HEADINGS} 個まで）。章を足さず、該当する章を直し、履歴は「経緯」に 1 行足す")
    if not msgs:
        return 0
    text = "issue 本文の点検（警告。止めない）: " + "／".join(msgs) + "。本文だけ読めば現状が分かる状態を保つ（CLAUDE.md「issue の切り方」）。"
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
