"""返答を依頼者に出す前に、下書き（*.reply.md）で返答の点検をする。

出した後（Stop）には、何も点検しない。出た返答は消せず、止めるたびに同じ報告がもう1通届くため（2026-12-31・2027-01-01 依頼者「相変わらず結論が何度も出る」、#38）。
- PostToolUse(Write)：下書きを書いた直後に、各点検（コマンドのもの）を下書きに対して動かし、直す所をまとめて返す。照合役（agent）2本は hooks.json から、同じ下書きに対して動く
抜け：下書きを書かずに出した返答と、下書きの指摘を無視して出した返答は、点検されない。下書きを書くのは共通の決まり8節による。承認の無い操作は、返答ではなく操作の前（PreToolUse）で止まる。
hook の不具合では止めない。
公式：https://code.claude.com/docs/en/hooks
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))

GATES = ("ask-wait-gate", "gate-trace", "ux-gate", "ask-check-gate", "prompt-check-gate", "essence-gate", "conclusion-gate")
DRAFT = re.compile(r"\.reply\.md$", re.I)
FOUND = "返答の下書きに直す所がある（まだ依頼者には出ていない）。"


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
        found = [x for x in pool.map(lambda g: run_gate(g, raw, os.path.join(tmp, g)), GATES) if x]
    if found:
        say({"decision": "block", "reason": FOUND + "下の指摘を直し、同じファイルを Write ツールで全文書き直す（Edit では点検が動かない）。直すことを知らせる文は、依頼者に出さない。\n" + "\n".join("- " + x for x in found)})


def say(obj):
    sys.stdout.buffer.write(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def main():
    on_draft(json.loads(sys.stdin.buffer.read().decode("utf-8")))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("draft-check: %s" % e, file=sys.stderr)
