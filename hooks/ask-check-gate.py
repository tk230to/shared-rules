"""相手や依頼者に質問・依頼を出す前に、チェック役（skill ask-check）を通していなければ止める。

2か所で見る。対象は依頼者の最後の発言より後。
- PreToolUse(AskUserQuestion)：ask-check を呼んでいない、または最後の結果が「判定：通す」でない
- Stop：相手に出す問い・依頼を書いた（送信文・返信文・依頼文・工程表のファイル、Claude Docs の確認事項）のに、
  書いた後の ask-check が「判定：通す」でない
抜け：これ以外の場所・名前で書く、チャットやメールへ直接送る、は見分けられない。
Stop で止めるのは1回の発言につき2回まで（2回で通らなければ依頼者のレビューに回す。#5）。hook の不具合では止めない。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shell_cmds import without_heredocs

SKILL = "ask-check"
STATE = os.environ.get("ASK_CHECK_STATE") or os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")

# 先方に出す問い・依頼が入るファイル
ASK_PATH = re.compile(r"(送信文|返信文|返答文|依頼文|工程表)[^/\\]*\.(txt|md|js|pptx|docx)$", re.I)
# Claude Docs への書き込みのうち、確認事項・お願いを含むもの
ASK_WORDS = re.compile(r"回答希望日|ご確認いただきたい|確認事項|お知らせください|いただけますか|お送りください|お願いしたい|？")
DOCS_TOOL = re.compile(r"Claude_Docs__(update|batch|create)$")
BASH_WRITE = re.compile(r"(?<![0-9&])>>?(?!&)|sed\s+-i|\btee\b|Set-Content|Out-File|Add-Content|\.write\(|\bcp\b|\bmv\b|Copy-Item|Move-Item")


def load(path):
    out = []
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") in ("user", "assistant"):
                out.append(o)
    return out


def blocks(o):
    c = (o.get("message") or {}).get("content")
    if isinstance(c, list):
        return [b for b in c if isinstance(b, dict)]
    return [{"type": "text", "text": str(c or "")}]


def since_human(entries):
    for i in range(len(entries) - 1, -1, -1):
        if entries[i]["type"] == "user" and (entries[i].get("origin") or {}).get("kind") == "human":
            return entries[i:], entries[i].get("uuid")
    return entries, None


def writes_ask(name, inp):
    if name in ("Write", "Edit"):
        return bool(ASK_PATH.search(str(inp.get("file_path", ""))))
    if DOCS_TOOL.search(name or ""):
        return bool(ASK_WORDS.search(json.dumps(inp, ensure_ascii=False)))
    if name in ("Bash", "PowerShell"):
        # シェルで送信文・工程表を書き換えたもの（auto mode では Bash での書き換えを勧めるため）
        cmd = str(inp.get("command", ""))
        if name == "Bash":
            cmd = without_heredocs(cmd)  # 別のファイルに書く文の中の名前は数えない（#29）
        hits = [m.group(0) for m in re.finditer(r"[^\s\"'<>|;&]+", cmd) if ASK_PATH.search(m.group(0))]
        return bool(hits) and bool(BASH_WRITE.search(cmd))
    return False


def scan(span):
    """(最後に問い・依頼を書いた位置, 最後に ask-check を呼んだ位置, その結果の文)."""
    edit_at = check_at = -1
    check_id, result = None, ""
    n = 0
    for o in span:
        for b in blocks(o):
            n += 1
            t = b.get("type")
            if t == "tool_use":
                name, inp = b.get("name", ""), b.get("input") or {}
                if writes_ask(name, inp):
                    edit_at = n
                elif name == "Skill" and str(inp.get("skill", "")).split(":")[-1] == SKILL:
                    check_at, check_id, result = n, b.get("id"), ""
            elif t == "tool_result" and check_id and b.get("tool_use_id") == check_id:
                c = b.get("content")
                result += c if isinstance(c, str) else " ".join(str(x.get("text", "")) for x in c or [] if isinstance(x, dict))
            elif t == "text" and check_id and o["type"] == "user" and "判定：" in b.get("text", ""):
                result += b.get("text", "")  # 裏で走った skill の結果は、後から発言の形で届く
    return edit_at, check_at, result


def checks(span, after=-1):
    """直した位置より後に check を呼んだ回数（記録で数える。返答の文面は見ない。直す前の呼び出しは数えない）。"""
    n = hits = 0
    for o in span:
        for b in blocks(o):
            n += 1
            if (n > after and b.get("type") == "tool_use" and b.get("name") == "Skill"
                    and str((b.get("input") or {}).get("skill", "")).split(":")[-1] == SKILL):
                hits += 1
    return hits


def passed(result):
    marks = re.findall(r"判定\s*[：:]\s*(通す|差し戻す)", result)
    return bool(marks) and marks[-1] == "通す"


HOW = (
    "Skill ツールで skill「ask-check」を呼ぶ（args：出す問い・依頼の全文、誰が誰に出すか、"
    "関係する記録＝issue・文書・受け取った質問の原文の場所）。差し戻しなら、外す・直すをしてから args に「再点検」、前回結果（×と根拠・未確認点）、修正後の全文、変更箇所を書いて1回だけ呼び直す。"
    "2回目も差し戻しなら、3回目は呼ばず、残った指摘と直す案を返答に書いて依頼者のレビューに回す（確認の回数や結果は書かない。判定はこの会話の記録で数える）。"
)


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    event = data.get("hook_event_name")
    if event == "PreToolUse" and data.get("tool_name") != "AskUserQuestion":
        return
    span, key = since_human(load(data["transcript_path"]))
    edit_at, check_at, result = scan(span)
    if event == "PreToolUse":
        if check_at < 0:
            deny("依頼者に質問する前に、質問のチェック（要るか・導けないか・聞く相手・決定済み・こちらの作業・受け取った質問・1件ずつ）が要る。" + HOW)
        elif not passed(result) and checks(span, edit_at) < 2:  # 2回で通らなければ、依頼者に聞いてよい（残りを決めてもらう）
            deny("最後の ask-check が「判定：通す」でない。" + HOW)
        return
    if edit_at < 0:
        return
    if data.get("background_tasks") and check_at > edit_at:
        return  # チェック自体が裏で走っている途中は止めない
    if check_at > edit_at and passed(result):
        return
    if check_at > edit_at and checks(span, edit_at) >= 2:
        return  # 2回呼んで通らなかった：残りを依頼者のレビューに回す（記録で判定。返答に印の行は要らない）
    why = "ask-check を呼んでいない" if check_at < 0 else (
        "問い・依頼を書いた後に ask-check を呼び直していない" if check_at < edit_at else "最後の ask-check が「判定：通す」でない")
    counter = os.path.join(STATE, "ask-check-gate-" + re.sub(r"[^\w-]", "", "%s-%s" % (data.get("session_id"), key)))
    count = 0
    if os.path.exists(counter):
        with open(counter) as fh:
            count = int(fh.read() or 0)
    if count >= 2:
        print(json.dumps({"systemMessage": "質問・依頼のチェックが2回通らないまま返答が出ました（残りは依頼者のレビューへ）：" + why}))
        return
    os.makedirs(STATE, exist_ok=True)
    with open(counter, "w") as fh:
        fh.write(str(count + 1))
    print(json.dumps({"decision": "block", "reason": "相手に出す問い・依頼を書いたのに、質問のチェックが足りない：%s。%s" % (why, HOW)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("ask-check-gate: %s" % e, file=sys.stderr)
