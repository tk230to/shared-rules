"""依頼者がまだ話しかけていないのに、もう届いた同じ質問（AskUserQuestion）をもう一度出すのを止める（PreToolUse・deny。#40）。

届いた質問は、答えなしのダイアログ・答え済みのダイアログ・文章で聞いたもの。条件・選択肢・説明が1つでも違えば、新しい質問として通す。
作業環境の再起動で同じ呼び出しが掛け直されたときは、まだ結果が無いので通る。
通すのは質問を出すことだけで、質問への答えや操作の承認にはならない。
証跡の欄や決まった語（「跡：」「理由：」など）は見ない。欄を埋めたことは、考えたことの証拠にならないため（2027-01-01、#38）。
公式：https://code.claude.com/docs/en/hooks。hook の不具合では止めない。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import draft_seen  # noqa: E402

AGAIN = (
    "条件も選択肢も同じ質問が、%s同じ質問が何度も届くのを防ぐため、依頼者が次に話しかけるまで、ダイアログでも文章でも、言い回しを変えても出し直さない。"
    "対象・条件・選択肢が変わった質問は、新しい質問として聞いてよい。"
    "答えに関わらない作業を終えたら、■結論にどの質問の答えが要るかを1行で書き、状態の行を「あなたの回答待ち」にして終える。答えが来るまで、その質問に関わる操作は始めない。"
)
REASONS = {
    "none": AGAIN % "答えなしで終わっている。",
    "text": AGAIN % "文章でもう届いている。",
    "done": "条件も選択肢も同じ質問に、もう答えがある。会話の記録の答えに従って進める。答えが足りないなら足りない点だけを、対象・条件・選択肢が変わったなら変わった中身を書いて、新しい質問として聞く。",
}


def meaning_of(questions) -> list:
    """依頼者が答えを決めるのに読む中身の全部：問い・条件・案・跡と、選択肢の名前・説明・見本、複数選択か（空白と選択肢の並びは比べない）."""
    out = []
    for q in questions if isinstance(questions, list) else []:
        if isinstance(q, dict):
            out.append((draft_seen.norm(q.get("question")), bool(q.get("multiSelect")),
                        sorted(tuple(draft_seen.norm(o.get(k)) for k in ("label", "description", "preview"))
                               for o in q.get("options") or [] if isinstance(o, dict))))
    return out


def in_text(questions, texts) -> bool:
    """回答待ちの文章1通が、この質問とまったく同じ中身か。質問の中身が全部あり、それを除くと見出しと記号しか残らないときだけ同じとする.
    文章の側にだけ条件・説明・案がある場合も、違う質問とみなして通す."""
    parts = sorted((x for q, _, options in meaning_of(questions) for x in [q] + [y for o in options for y in o] if x), key=len, reverse=True)
    for t in texts:
        rest = draft_seen.norm(re.sub(r"■状態：[^\n]*|■(?:結論|理由|詳細)[：:]?", "", t))
        found = bool(parts)
        for x in parts:
            found = found and x in rest
            rest = rest.replace(x, "\0", 1)  # 前後の文がつながって、別の語に見えるのを防ぐ
        if found and not re.search(r"\w", rest):
            return True
    return False


def asked_before(path, questions) -> str:
    """依頼者の最後の発言より後に出した同じ質問。"none"＝答えなし、"done"＝答えあり、"text"＝文章で届いた、""＝無い. 読めなければ止めない.
    中身が1つでも違えば別の質問とする（前の答えを、変わった条件の承認に使わせないため）."""
    try:
        none, done, texts = draft_seen.sent_since_human(path)
        want = meaning_of(questions)
        if want and want in map(meaning_of, done):
            return "done"
        if want and want in map(meaning_of, none):
            return "none"
        return "text" if in_text(questions, texts) else ""
    except Exception:  # noqa: BLE001
        return ""


def main() -> int:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    before = asked_before(data.get("transcript_path"), (data.get("tool_input") or {}).get("questions"))
    if before:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": REASONS[before]}}
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        sys.exit(0)
