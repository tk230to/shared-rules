"""返答の下書きの状態の行が「あなたの回答待ち」なのに、その質問がまだ届いていなければ、出す前に知らせる。
届いたと数えるのは、依頼者の最後の発言より後の、答えなしで終わったダイアログと、回答待ちの文章だけ（止められた・失敗した呼び出しと、答え済みの質問は数えない）。
届いた質問があっても、下書きにそれと違う問いの文があれば知らせる。
出した後（Stop）は止めない。本文で届いた質問を聞き直すと、同じ質問が2回届くため（#40・PR #41）。下書きの点検（draft-check）だけが、環境変数 REPLY_DRAFT_CHECK を付けて呼ぶ。
この点検は承認を与えない。操作の前の承認と安全の hook は別にある。
抜け：問いの文は「？」「か。」で見分ける。問いの形をしていない新しい頼みごとは、届いた質問があると見分けられない。
公式：https://code.claude.com/docs/en/hooks（stop_hook_active が真のときは止めない）。hook の不具合では止めない。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import draft_seen  # noqa: E402

HOW = (
    "依頼者の返事が要る質問は、ダイアログで聞く決まり（送る文の案、本質的な課題の確認、チェック役の2回目の後に残った×の直し案は例外。本文に全文を書き、状態の行を「あなたのレビュー待ち」にする）。"
    "AskUserQuestion が使えるなら、この返答を出さずにダイアログで1回だけ聞く（質問文に「跡：」と書き、確かめた事実の要点を続ける）。"
    "使えないか、送信に失敗したなら、その質問の文は直さず、そのまま返答に出して1回だけ聞く（ほかに直す所があれば、そこだけ直す）。"
)
REASON = (
    "返答に「あなたの回答待ち」（または「返事待ち：」）と書いたが、依頼者に届いて答えを待っている質問が無い。"
    "①依頼者の返事が要らないなら、「あなたの回答待ち」「返事待ち：」を消し、状態の行を実態（待ちなし・先方の待ちなど）に直す。②返事が要るなら、次のとおりにする。" + HOW
)
NEW = (
    "返答に、届いた質問と字の違う問いの文がある（最初の1つ：「%s」。ほかの問いの文も同じように見直す）。"
    "①届いた質問と対象・条件・選択肢が同じなら（言い回しだけ違うものも含む）、問いの文を消し、■結論にどの質問の答えが要るかを1行で書き、次の行に「質問は前の返答のとおり」と書く。"
    "②依頼者への問いでないなら、言い切りの文に直す。③新しい質問なら、次のとおりにする。" + HOW
)
QUESTION = re.compile(r"[^。？?\n]*(?:[？?]|か。|か(?=\n|$))")


def asks(text):
    """問いの文（空白を除く。見出し・箇条書きの印・文末の記号は比べない）."""
    out = []
    for m in QUESTION.findall(text):
        q = re.sub(r"^(?:■[^：:\n]*[：:]?|[-*・#>]+|\d+[.)．])", "", draft_seen.norm(m)).strip("*").rstrip("？?。")
        if q:
            out.append(q)
    return out


def main() -> int:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    reply = data.get("last_assistant_message") or ""
    if not os.environ.get("REPLY_DRAFT_CHECK") or data.get("stop_hook_active") or not draft_seen.WAIT.search(reply):
        return 0
    dialogs, _, texts = draft_seen.sent_since_human(data["transcript_path"], reply)
    if dialogs or texts:
        sent = draft_seen.norm("\n".join(texts) + json.dumps(dialogs, ensure_ascii=False))
        fresh = [q for q in asks(reply) if q not in sent]
        reason = NEW % fresh[0][:40] if fresh else ""
    else:
        reason = REASON
    if reason:
        sys.stdout.buffer.write(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
