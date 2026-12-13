"""毎回の短い確認を差し込む（UserPromptSubmit）。質問の証跡の置き場も知らせ、最初の質問が止まらないようにする。"""
import io
import json
import os
import re
import sys


def main():
    try:
        sid = json.loads(sys.stdin.buffer.read().decode("utf-8")).get("session_id") or "unknown"
    except Exception:  # noqa: BLE001
        sid = "unknown"
    sid = re.sub(r"[^A-Za-z0-9_-]", "_", str(sid))
    text = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "reminder.txt"), encoding="utf-8").read()
    text = text.rstrip("\n") + (
        "\n- AskUserQuestion の前は、証跡 ~/.claude/gates/%s.md を書く（見出し：対象／クリティカルシンキング／前提を疑う／"
        "ベストプラクティス（URL か「該当なし」と理由）／相手目線／重複・既存。質問のたびに書き直す）\n" % sid)
    sys.stdout.buffer.write(text.encode("utf-8"))


if __name__ == "__main__":
    main()
