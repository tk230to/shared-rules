"""返答を依頼者に出す前に、下書き（*.reply.md）で返答の点検をする。

背景（2026-12-31 依頼者指摘「差し戻しのタイミングが悪いんじゃない？」）：Stop は返答し終えた後に動くので、止めるたびに返答がもう1通増えた。
- PostToolUse(Write)：下書きを書いた直後に、Stop の点検（コマンドのもの）を下書きに対して動かし、直す所をまとめて返す。
  照合役（agent）2本は hooks.json の PostToolUse から、同じ下書きに対して動く
- Stop：下書きを通していない返答だけを止める（下書きが無い／最後の下書きが点検で止まったまま／出した文が下書きと違う）
役割：前提の点検は、出す前の下書きで行う（共通の決まり8節。判断か変更のある返答は長さによらず、事実だけの返答も200字以上なら書く）。Stop は出た返答を消せないので、点検を通っていない判断・変更だけを拾う最後の網にする。
対象外：短くて判断も変更も無い返答、裏の作業を待つ返答。下書きを3回書いても通らなければ止めない。
下書きが無くても、勧め・判断の言葉も変更も無い返答は、長さによらず Stop で止めない（出た後に止めると、同じ答えがもう1通出るだけのため。#35）。Stop のほかの点検は、出した返答にそのまま動く。
抜け：判断を言葉で見分けるので、決まった語（gate-trace の JUDGE と、ここの ADVICE）を使わない勧めは、下書きを書かずに出すと照合役を通らない。
Stop で止めるのは1回の発言につき2回まで。hook の不具合では止めない。
公式：https://code.claude.com/docs/en/hooks
"""
import difflib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import draft_seen  # noqa: E402

STATE = os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")
GATES = ("ask-wait-gate", "gate-trace", "ux-gate", "ask-check-gate", "prompt-check-gate", "essence-gate", "conclusion-gate")
DRAFT = re.compile(r"\.reply\.md$", re.I)
SHORT = 200  # これより短く、判断も変更も無い返答は下書き無しでよい
# 勧め・判断・指示の言い方（gate-trace の JUDGE に無いもの。下書きの要否だけに使う）
# 「このまま使って構いません」は、最初の返答に写す同期の知らせ（sync.py）の文なので数えない
ADVICE = re.compile(
    r"最適|最善|ベストです|安全です|べき|(ほう|方)が(よ|良|い)い|(の|と)が(よ|良)い|(案|形|方式|方針)に(し|決め)ま(す|した)"
    r"|問題(は)?(ありません|ない)|(?<!このまま使って)(構いません|かまいません)|(?<!確かめて)(?<!教えて)(?<!知らせて)ください|しましょう"
    r"|原因は|が原因|順(番)?(で|に)進め|必要(が|は)(あ|な)")
FOUND = "返答の下書きに直す所がある（まだ依頼者には出ていない）。"
SAME = 0.97  # 写し間違いの1〜2語は同じ文とみなす
TRIES = 3

HOW = (
    "前の返答かダイアログで届けて答えを待っている質問は、中身が同じなら全文を書かず、■結論の次の行に「質問は前の返答のとおり」と書く（同じ質問が2回届くのを防ぐため）。中身が変わった質問は、新しい質問として聞く（ダイアログが使えるならダイアログだけ、使えないなら本文に全文）。"
    "次に出す返答（共通の決まり8節の、返答を出した後に差し戻されたときの短い形）を、先に Write ツールで作業用フォルダ（スクラッチパッド。無ければ一時フォルダ）の「<好きな名前>.reply.md」に書く。"
    "書いた直後に点検が動く。指摘が来たら同じファイルを Write で全文書き直し、指摘が無くなったら、その文をそのまま返答に出す。3回書いても指摘が残るときは、3回目の文をそのまま出す。"
)


def trace():
    spec = importlib.util.spec_from_file_location("gate_trace", os.path.join(HERE, "gate-trace.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_gate(name, payload, state):
    # 回数の上限は Stop 用なので、下書きでは毎回まっさらな置き場で数える
    env = {k: v for k, v in os.environ.items() if not re.search(r"(GATE|CHECK|TRACE)_STATE$", k)}
    env["CLAUDE_PLUGIN_DATA"] = state
    env["REPLY_DRAFT_CHECK"] = "1"
    r = subprocess.run([sys.executable, "-I", os.path.join(HERE, name + ".py")], input=payload, capture_output=True, env=env, timeout=40)
    try:
        out = json.loads(r.stdout.decode("utf-8"))
    except ValueError:
        return ""
    return out.get("reason", "") if out.get("decision") == "block" else ""


def on_draft(data):
    inp = data.get("tool_input") or {}
    if not DRAFT.search(str(inp.get("file_path", ""))):
        return
    payload = dict(data, hook_event_name="Stop", last_assistant_message=str(inp.get("content", "")), stop_hook_active=False)
    for k in ("tool_name", "tool_input", "tool_response", "background_tasks"):
        payload.pop(k, None)
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(len(GATES)) as pool:
        hits = {g: x for g, x in zip(GATES, pool.map(lambda g: run_gate(g, raw, os.path.join(tmp, g)), GATES)) if x}
    draft_seen.save(data.get("session_id"), data.get("tool_use_id"), str(inp.get("content", "")), hits)
    found = list(hits.values())
    if found:
        say({"decision": "block", "reason": FOUND + "下の指摘を直し、同じファイルを Write ツールで全文書き直す（Edit では点検が動かない）。直すことを知らせる文は、依頼者に出さない。\n" + "\n".join("- " + x for x in found)})


def say(obj):
    sys.stdout.buffer.write(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def drafts(path):
    """最後の本物の発言より後に書いた下書き [(呼び出しの id, 中身)] と、点検で止まった呼び出しの {id: [指摘の記録]}."""
    found, stopped, uuid = [], {}, None
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "user" and (o.get("origin") or {}).get("kind"):
                found, stopped, uuid = [], {}, o.get("uuid")
            elif o.get("type") == "assistant":
                c = (o.get("message") or {}).get("content")
                for b in c if isinstance(c, list) else []:
                    inp = b.get("input") or {}
                    if b.get("type") == "tool_use" and b.get("name") == "Write" and DRAFT.search(str(inp.get("file_path", ""))):
                        found.append((b.get("id"), str(inp.get("content", ""))))
            elif o.get("type") == "attachment":
                a = o.get("attachment") or {}
                if a.get("type") == "hook_blocking_error" and a.get("hookEvent") == "PostToolUse":
                    stopped.setdefault(a.get("toolUseID"), []).append(json.dumps(a, ensure_ascii=False))
    return found, stopped, uuid


def same(a, b):
    a, b = re.sub(r"\s+", "", a), re.sub(r"\s+", "", b)
    return a == b or difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= SAME


def only_once(data, notes):
    """下書きの指摘が、返答の後に繰り返さない点検（draft_seen.once）のものだけか。照合役（agent）などの指摘が1つでもあれば偽."""
    hits = draft_seen.found_for(data)
    return bool(hits) and all(draft_seen.once(g, r) for g, r in hits.items()) and all(FOUND in n for n in notes)


def on_stop(data):
    reply = data.get("last_assistant_message") or ""
    if not reply.strip() or data.get("background_tasks"):
        return
    gt = trace()
    entries = gt.load(data["transcript_path"])
    judged = gt.JUDGE.search(reply) or ADVICE.search(reply) or gt.changed(entries[gt.turn_start(entries):])
    if len(reply) < SHORT and not judged:
        return
    found, stopped, uuid = drafts(data["transcript_path"])
    if not found:
        if not judged:
            return
        why = "返答の下書きを書かずに出した"
    elif not same(found[-1][1], reply):
        why = "出した返答が、最後の下書きと違う"
    elif found[-1][0] in stopped and len(found) < TRIES and not only_once(data, stopped[found[-1][0]]):
        why = "最後の下書きに、直していない指摘が残っている"
    else:
        return
    counter = os.path.join(STATE, "draft-check-" + re.sub(r"[^\w-]", "", "%s-%s" % (data.get("session_id"), uuid)))
    count = 0
    if os.path.exists(counter):
        with open(counter) as fh:
            count = int(fh.read() or 0)
    if count >= 2:
        return
    os.makedirs(STATE, exist_ok=True)
    with open(counter, "w") as fh:
        fh.write(str(count + 1))
    say({"decision": "block", "reason": why + "。" + HOW})


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if data.get("hook_event_name") == "PostToolUse":
        on_draft(data)
    else:
        on_stop(data)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("draft-check: %s" % e, file=sys.stderr)
