"""会話の記録から、質問が依頼者に届いたかを読む（#40）。ask-gate・ask-wait-gate・gate-trace が使う."""
import json
import re

SHAPE = "返答が「■結論」で始まっていない"
WAIT = re.compile(r"■状態：[^\n]*(あなた|依頼者)の回答待ち|返事待ち：")


def is_human(o):
    """依頼者の発言の記録か。作業の途中で話しかけた発言は、user でなく attachment（queued_command）で残る."""
    a = o.get("attachment") or {}
    who = o if o.get("type") == "user" else a if a.get("type") == "queued_command" else {}
    return (who.get("origin") or {}).get("kind") == "human"


def read(path):
    """会話の記録を1件ずつ返す（サブエージェントの記録は除く）."""
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict) and not o.get("isSidechain"):
                yield o


def blocks(o):
    c = (o.get("message") or {}).get("content")
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def result_kind(block):
    """質問のダイアログの結果。"none"＝届いたが答えなし、"done"＝答えあり、""＝止められた・失敗など（届いたとみなさない）."""
    text = json.dumps(block.get("content"), ensure_ascii=False)
    if block.get("is_error"):
        return ""
    if "did not answer the question" in text:
        return "none"
    return "done" if "questions have been answered" in text or "The user answered:" in text else ""


def sent_since_human(path, reply=None):
    """依頼者の最後の発言より後に届いた質問。(答えなしのダイアログの questions の一覧, 答え済みの一覧, 回答待ちの文章の一覧).
    reply を渡すと、記録の最後がその返答そのもののときは、まだ届いた文に数えない."""
    calls, none, done, texts, last = {}, [], [], [], None
    for o in read(path):
        if is_human(o):
            calls, none, done, texts = {}, [], [], []
        last = o
        for b in blocks(o):
            if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion":
                calls[b.get("id")] = (b.get("input") or {}).get("questions")
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                kind = result_kind(b)
                if kind:
                    (none if kind == "none" else done).append(calls[b["tool_use_id"]])
            elif o.get("type") == "assistant" and b.get("type") == "text" and WAIT.search(b.get("text", "")):
                texts.append((o, b["text"]))
    return none, done, [t for o, t in texts if not (o is last and t == reply)]


def norm(text):
    return re.sub(r"\s+", "", str(text or ""))
