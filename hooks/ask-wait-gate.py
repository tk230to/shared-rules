"""返答の状態の行が「あなたの回答待ち」なのに、同じターンで AskUserQuestion を呼んでいなければ止める（Stop）。
公式：https://code.claude.com/docs/en/hooks（stop_hook_active が真のときは止めない）。hook の不具合では止めない。
"""
import json
import re
import sys

WAIT = re.compile(r"■状態：[^\n]*(あなた|依頼者)の回答待ち|返事待ち：")

REASON = (
    "返答に「あなたの回答待ち」（または「返事待ち：」）と書いたが、このターンで AskUserQuestion を呼んでいない。"
    "依頼者の返事・判断・作業が要るものは、本文でなくダイアログで聞く決まり。"
    "AskUserQuestion で聞き直す（ゲートの跡は質問文の中に書く）。"
    "実際には返事が要らないなら、状態行から「あなたの回答待ち」を外し、実態（待ちなし・先方の待ちなど）が分かる文に直して出し直す。"
)


def last_turn(transcript_path):
    """最後に依頼者（または通知）が話しかけたあとの assistant の発言を集める."""
    entries = []
    with open(transcript_path, encoding="utf-8") as f:
        for line in f:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") in ("user", "assistant"):
                entries.append(o)
    span = []
    for o in reversed(entries):
        content = (o.get("message") or {}).get("content")
        if o["type"] == "user":
            is_tool_result = isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content
            )
            if not is_tool_result:
                break
            continue
        span.append(content if isinstance(content, list) else [{"type": "text", "text": str(content)}])
    span.reverse()
    return span


def main() -> int:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if data.get("stop_hook_active"):
        return 0
    span = last_turn(data["transcript_path"])
    asked = False
    last_text = ""
    for blocks in span:
        for b in blocks:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion":
                asked = True
            if b.get("type") == "text":
                last_text = b.get("text", "")
    last_text = data.get("last_assistant_message") or last_text  # 下書きの点検では、返答はまだ記録に無い
    if WAIT.search(last_text) and not asked:
        sys.stdout.buffer.write(json.dumps({"decision": "block", "reason": REASON}, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
