import json, os, sys, datetime, urllib.request
B = os.environ.get("CLOUD_RULES_BASE", "https://raw.githubusercontent.com/tk230to/shared-rules/main/")
def get(p):
    return urllib.request.urlopen(B + p, timeout=8).read().decode("utf-8")
msg, ctx = [], ""
try:
    ctx = get("rules/common.md")
    d = json.loads(get("sync.json"))["synced"]
    age = (datetime.date.today() - datetime.date.fromisoformat(d)).days
    ctx = "【共通の決まり（版 %s。起動のたびに公開リポジトリから取得）】\n%s" % (d, ctx)
    if age >= 3:
        msg.append("共通の決まりの公開側が%d日更新されていません（自動の同期は #4 でやめました。claude-common のセッションで「同期して」と頼むと、Claude が手動の同期を実行します）" % age)
except Exception as e:
    msg.append("共通の決まりを取れませんでした（%s）。この会話は共通の決まりが載っていません" % type(e).__name__)
if msg:
    ctx = "最初の返答で依頼者に次を知らせる：" + "／".join(msg) + "\n" + ctx
out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}
out["systemMessage"] = "／".join(msg) if msg else "共通の決まり（版 %s）を取得しました" % d
sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
