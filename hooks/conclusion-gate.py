"""返答の「■結論」に、依頼者に要らない経過（点検・型チェック・ビルドの通過、差し戻しの経過）を書いていれば止める。

背景（2026-12-14 依頼者指摘、2 回再発）：「画面を見せて」と頼まれたのに、結論が「ux-check が通った」になり、画面もリンクも出なかった。
結論は、依頼者が頼んだこと・聞いたことへの答え（見せてと言われたら見せる物）と、次に判断・行動するのに要ることだけを書く。
抜け：言い換えは見ない（語で見る）。止めるのは 1 回の発言につき 2 回まで。hook の不具合では止めない。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import draft_seen  # noqa: E402

STATE = os.environ.get("CONCLUSION_GATE_STATE") or os.path.join(
    os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")
BANNED = re.compile(
    r"ux-check|check-gate|logic-check|reader-check|ask-check|issue-review|document-checklist"
    r"|型チェック|vue-tsc|tsc\b|ビルド(が)?(通|成功)|テスト(が|は)?[^\n。]{0,8}(通|成功|件)"
    r"|差し戻|判定|ゲート|(点検|チェック)(が|は|を)?[^\n。]{0,6}(通|済)"
)


def conclusion(text):
    lines = text.splitlines()
    out, on = [], False
    for ln in lines:
        s = ln.strip()
        if s.startswith("■結論"):
            on = True
            continue
        if on and s.startswith("■"):
            break
        if on:
            out.append(ln)
    return "\n".join(out)


def human_key(path):
    key = None
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "user" and (o.get("origin") or {}).get("kind") == "human":
                key = o.get("uuid")
    return key


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if data.get("background_tasks"):
        return
    reply = data.get("last_assistant_message") or ""
    hit = BANNED.search(conclusion(reply))
    if not hit:
        return
    reason = (
        "「■結論」に、依頼者に要らない経過（「%s」）が書かれている。結論は、依頼者が頼んだこと・聞いたことへの答え"
        "（見せてと言われたら、見せる物そのもの。最新を撮り直し、相対パスのリンクで示す）と、次に判断・行動するのに要ることだけにする。"
        "点検・型チェック・ビルドの通過、差し戻しの経過は詳細に 1 行まで。書き直して出し直す。" % hit.group(0))
    if draft_seen.already(data, "conclusion-gate", reason):
        return
    key = human_key(data["transcript_path"])
    counter = os.path.join(STATE, "conclusion-gate-" + re.sub(r"[^\w-]", "", "%s-%s" % (data.get("session_id"), key)))
    count = 0
    if os.path.exists(counter):
        with open(counter) as fh:
            count = int(fh.read() or 0)
    if count >= 2:
        return
    os.makedirs(STATE, exist_ok=True)
    with open(counter, "w") as fh:
        fh.write(str(count + 1))
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("conclusion-gate: %s" % e, file=sys.stderr)
