"""返答を依頼者に出す前に、下書き（*.reply.md）で返答の点検をする。

背景（2026-12-31 依頼者指摘「差し戻しのタイミングが悪いんじゃない？」）：Stop は返答し終えた後に動くので、止めるたびに返答がもう1通増えた。
- PostToolUse(Write)：下書きを書いた直後に、Stop の点検（コマンドのもの）を下書きに対して動かし、直す所をまとめて返す。
  照合役（agent）2本は hooks.json の PostToolUse から、同じ下書きに対して動く
- Stop：下書きを通していない返答だけを止める（下書きが無い／最後の下書きが点検で止まったまま／出した文が下書きと違う）
対象外：短くて判断も変更も無い返答、裏の作業を待つ返答。下書きを3回書いても通らなければ止めない。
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
STATE = os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")
GATES = ("ask-wait-gate", "gate-trace", "ux-gate", "ask-check-gate", "prompt-check-gate", "essence-gate", "conclusion-gate")
DRAFT = re.compile(r"\.reply\.md$", re.I)
SHORT = 200  # これより短く、判断も変更も無い返答は下書き無しでよい
SAME = 0.97  # 写し間違いの1〜2語は同じ文とみなす
TRIES = 3

HOW = (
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
        found = [x for x in pool.map(lambda g: run_gate(g, raw, os.path.join(tmp, g)), GATES) if x]
    if found:
        say({"decision": "block", "reason": "返答の下書きに直す所がある（まだ依頼者には出ていない）。下の指摘を直し、同じファイルを Write ツールで全文書き直す（Edit では点検が動かない）。直すことを知らせる文は、依頼者に出さない。\n" + "\n".join("- " + x for x in found)})


def say(obj):
    sys.stdout.buffer.write(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def drafts(path):
    """最後の本物の発言より後に書いた下書き [(呼び出しの id, 中身)] と、点検で止まった呼び出しの id."""
    found, stopped, uuid = [], set(), None
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "user" and (o.get("origin") or {}).get("kind"):
                found, stopped, uuid = [], set(), o.get("uuid")
            elif o.get("type") == "assistant":
                c = (o.get("message") or {}).get("content")
                for b in c if isinstance(c, list) else []:
                    inp = b.get("input") or {}
                    if b.get("type") == "tool_use" and b.get("name") == "Write" and DRAFT.search(str(inp.get("file_path", ""))):
                        found.append((b.get("id"), str(inp.get("content", ""))))
            elif o.get("type") == "attachment":
                a = o.get("attachment") or {}
                if a.get("type") == "hook_blocking_error" and a.get("hookEvent") == "PostToolUse":
                    stopped.add(a.get("toolUseID"))
    return found, stopped, uuid


def same(a, b):
    a, b = re.sub(r"\s+", "", a), re.sub(r"\s+", "", b)
    return a == b or difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= SAME


def on_stop(data):
    reply = data.get("last_assistant_message") or ""
    if not reply.strip() or data.get("background_tasks"):
        return
    gt = trace()
    entries = gt.load(data["transcript_path"])
    if len(reply) < SHORT and not gt.JUDGE.search(reply) and not gt.changed(entries[gt.turn_start(entries):]):
        return
    found, stopped, uuid = drafts(data["transcript_path"])
    if not found:
        why = "返答の下書きを書かずに出した"
    elif not same(found[-1][1], reply):
        why = "出した返答が、最後の下書きと違う"
    elif found[-1][0] in stopped and len(found) < TRIES:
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
