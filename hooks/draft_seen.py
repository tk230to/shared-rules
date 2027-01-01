"""出す前の下書きで受けた指摘を控え、同じ返答を出した後に同じ指摘で止めないようにする（#40）。質問が届いたかを会話の記録から読む所も、ここに置く。

出た返答は消せない。同じ指摘でもう一度止めると、同じ質問や報告がもう1通、依頼者に届くだけになる。
控えるのは下書きの点検（draft-check）が受けた指摘だけ。控えは、いまの発言の中で最後に書いた下書きの番号（Write の呼び出しの id）と
中身の両方が合うときだけ使う。次の発言の後の同じ文、別の下書き、違う返答、新しい指摘、別の会話は、いままでどおり止まる。
"""
import json
import os
import re

STATE = os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")
SHAPE = "返答が「■結論」で始まっていない"
# 返答の後に繰り返さない点検。見せ方の指摘だけにする。
# 中身の点検（AI 向けの文・合意・UI/UX・相手へ送る文・根拠の照合役）と、gate-trace のゲート・出典の不足は含めない
ONCE = ("ask-wait-gate", "gate-trace", "conclusion-gate")
DRAFT = re.compile(r"\.reply\.md$", re.I)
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


def last_draft(path):
    """いまの発言（依頼者・裏の作業の知らせ）より後に、最後に書いた下書きの Write の id. 無ければ空."""
    found = ""
    for o in read(path):
        if is_human(o) or (o.get("type") == "user" and (o.get("origin") or {}).get("kind")):
            found = ""
        for b in blocks(o):
            if b.get("type") == "tool_use" and b.get("name") == "Write" and DRAFT.search(str((b.get("input") or {}).get("file_path", ""))):
                found = b.get("id") or ""
    return found


def _path(sid):
    return os.path.join(STATE, "draft-found-" + re.sub(r"[^\w-]", "", str(sid)) + ".json")


def save(sid, write_id, reply, found):
    """found：{点検の名前: 指摘の文}。指摘が無くても書き、前の下書きの控えを残さない."""
    os.makedirs(STATE, exist_ok=True)
    with open(_path(sid), "w", encoding="utf-8") as fh:
        json.dump({"id": write_id or "", "reply": norm(reply), "found": found}, fh, ensure_ascii=False)


def found_for(data):
    """この返答と同じ下書きが受けた指摘。控えが無い・返答が違う・いまの発言で最後に書いた下書きのものでないなら、空."""
    try:
        with open(_path(data.get("session_id")), encoding="utf-8") as fh:
            o = json.load(fh)
        reply = norm(data.get("last_assistant_message"))
        if reply and o.get("reply") == reply and o.get("id") and o["id"] == last_draft(data["transcript_path"]):
            return o.get("found") or {}
    except (OSError, ValueError, KeyError):
        pass
    return {}


def once(gate, reason):
    """返答の後に繰り返さない指摘か。gate-trace は、書き出しの形だけが足りないときに限る（ゲートや出典の不足は中身の点検）."""
    return gate in ONCE and (gate != "gate-trace" or reason.startswith("返答の形が足りない：%s。" % SHAPE))


def already(data, gate, reason):
    """同じ返答の下書きで、同じ指摘を受けているか."""
    return once(gate, reason) and found_for(data).get(gate) == reason
