"""直し・外に出す操作・勧めがある返答に、ゲートを通した跡が無ければ止める（Stop）。
すべての返答で、最後の文が「■結論：」で始まらなければ止める。

見るのは形だけ：4行があるか、定石の URL をこの会話で取りに行った記録があるか。中身の正しさは照合役が見る。
取りに行った記録があっても、読んだか・200 で返ったかまでは見ない。
抜け：コマンドは文字列で見分けるので、curl などの語を含むコマンドに書いた URL は、取得していなくても通る。
対象：1回の発言から返答までに、ファイルの作成と編集（作業用フォルダを除く）、commit・push・PR・issue の書き換え・
terraform apply、Artifact の公開、他セッションへの送信があるか、返答に勧め・判断の言葉があるとき。
止めるのは1回の発言につき3回まで。失敗したときは止めない。
公式：https://code.claude.com/docs/en/hooks
"""
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import draft_seen  # noqa: E402
from shell_cmds import executed

STATE = os.environ.get("GATE_TRACE_STATE") or os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")
FETCH = re.compile(r"(?<![\w-])(curl|wget|Invoke-WebRequest|Invoke-RestMethod|iwr)(?![\w-])")
LABELS = ("裏取り・前提・問い直し", "定石", "相手目線", "重複・既存")
JUDGE = re.compile(r"推奨|勧め|おすすめ|提案します|べきです|のがよい|ほうがよい|方がよい|と考えます|決めたこと|大丈夫です|必要はありません")
CHANGE_TOOLS = re.compile(r"^(Write|Edit|NotebookEdit|SendMessage)$|artifact.*__(publish_version|publish_files|edit_version)$", re.I)
CHANGE_CMD = re.compile(r"git (commit|push)|gh pr (create|merge)|gh issue (create|edit)|terraform apply")
URL = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")

FORMAT = (
    "返答は必ず1行目を「■結論」で始める（やったこと・判断・勧めを1〜2文。依頼者はそこから読む）。"
    "直しや勧めがあるときは、次の形のゲートを書く（各行は15字以上で、実際にしたことを書く。していないなら、してから書く）。"
    "置き場は、返答の状態の行の前、または依頼者に見せないなら ~/.claude/gates/<session_id>.gate.md（このターンの中で書く）に書く（返答にはゲートも確認の行も書かない。ファイルを書いた記録で判定する）。\n"
    "【ゲート】\n"
    "- 裏取り・前提・問い直し：何を読む・動かして確かめたか（未確認は「未確認」）／疑った前提／「本当にそれで良いか」を1回問うた結果\n"
    "- 定石：そのタスク・検討の分野の定石を幅広く（使う道具の公式だけで済ませない）。分野の名前、この会話で開いた出典の URL、沿わせ方。無ければ「該当なし」と理由\n"
    "- 相手目線：誰が受け取り、その立場で何を直したか（前提なしで分かるか・追加で調べずに決められるか・負担）\n"
    "- 重複・既存：作る・勧める前に探した範囲と結果（issue・過去の決定と不採用案・文書・コード）"
)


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


def turn_start(entries):
    """最後の本物の発言（依頼者・他セッション・通知。hook の差し戻しは origin が無い）の位置."""
    for i in range(len(entries) - 1, -1, -1):
        if entries[i]["type"] == "user" and (entries[i].get("origin") or {}).get("kind"):
            return i
    return 0


def changed(span):
    for o in span:
        if o["type"] != "assistant":
            continue
        for b in blocks(o):
            if b.get("type") != "tool_use":
                continue
            name, inp = b.get("name", ""), b.get("input") or {}
            if name in ("Bash", "PowerShell"):
                cmd = str(inp.get("command", ""))
                # 書いただけの例文は数えない（#29）
                if CHANGE_CMD.search(cmd) and (name == "PowerShell" or any(CHANGE_CMD.search(c) for c in executed(cmd))):
                    return True
            if CHANGE_TOOLS.search(name) and not re.search(r"scratchpad|\.reply\.md$", str(inp.get("file_path", ""))):
                return True
    return False


def normalize(url):
    """末尾の句読点・#以降・末尾の / と .md の違いだけを同じとみなす."""
    u = url.rstrip(".,);&|'\"").split("#")[0].rstrip("/")
    return u[:-3] if u.endswith(".md") else u


def opened_urls(entries):
    """取りに行った記録の URL だけ：WebFetch、web-fetch の担当への依頼、curl などのコマンド。失敗した呼び出しは除く."""
    failed = {
        b.get("tool_use_id") for o in entries for b in blocks(o) if b.get("type") == "tool_result" and b.get("is_error")
    }
    found = set()
    for o in entries:
        if o["type"] != "assistant":
            continue
        for b in blocks(o):
            if b.get("type") != "tool_use" or b.get("id") in failed:
                continue
            name, inp = b.get("name", ""), b.get("input") or {}
            text = ""
            if name == "WebFetch":
                text = str(inp.get("url", ""))
            elif name == "Agent" and inp.get("subagent_type") == "web-fetch":
                text = str(inp.get("prompt", ""))
            elif name in ("Bash", "PowerShell") and FETCH.search(str(inp.get("command", ""))):
                text = str(inp.get("command", ""))
            found.update(normalize(u) for u in URL.findall(text))
    return found


def gate_file_text(data, entries, start):
    """返答に【ゲート】を書かない代わりの置き場。このターンの開始より後に書き直した ~/.claude/gates/<session>.gate.md.
    依頼者に見せないための逃げ道で、中身の形は返答に書くときと同じ（4行）."""
    sid = re.sub(r"[^\w-]", "", str(data.get("session_id") or ""))
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    path = os.path.join(base, "gates", sid + ".gate.md")
    try:
        mtime = os.path.getmtime(path)
        ts = (entries[start].get("timestamp") if entries else "") or ""
        begun = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() if ts else 0
        if mtime < begun:
            return ""
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    except (OSError, ValueError):
        return ""


def problems(reply, entries, filed=""):
    if "【ゲート】" in reply:
        gate = reply.split("【ゲート】", 1)[1]
    elif filed.strip():
        gate = filed.split("【ゲート】", 1)[-1]
    else:
        return ["【ゲート】の欄が無い（返答に書くか、ゲート用のファイルに書く）"]
    bad = []
    values = {}
    for label in LABELS:
        m = re.search(r"^[\s\-*・]*\**%s\**\s*[：:](.*)$" % label, gate, re.M)
        values[label] = m.group(1).strip() if m else ""
        if len(values[label]) < 15:
            bad.append("「%s」の行が無いか短い" % label)
    line = values["定石"]
    if line and "該当なし" not in line:
        urls = [u.rstrip(".,)") for u in URL.findall(line)]
        if not urls:
            bad.append("「定石」に出典の URL も「該当なし」も無い")
        else:
            known = opened_urls(entries)
            missing = [u for u in urls if normalize(u) not in known]
            if missing:
                bad.append("「定石」の URL をこの会話で開いた記録が無い（%s）" % " ".join(missing))
    return bad


def shape(reply):
    """返答の頭に「■結論：」があるか. 途中の経過の文と最後の返答が同じ見た目で並ぶので、始まりを見分けるため.
    出典：https://www.nngroup.com/articles/inverted-pyramid/（要点を先頭に・目印は中身を言い表す）.
    短い返答（状態の行だけ等）も対象. 見るのは last_assistant_message（その発言の最後の文）だけ."""
    if not reply.strip():
        return []
    return [] if reply.lstrip().startswith("■結論") else [draft_seen.SHAPE]


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    entries = load(data["transcript_path"])
    start = turn_start(entries)
    span = entries[start:]
    reply = data.get("last_assistant_message") or "".join(
        b.get("text", "") for o in span if o["type"] == "assistant" for b in blocks(o) if b.get("type") == "text"
    )
    bad = shape(reply)
    if changed(span) or JUDGE.search(reply):
        bad += problems(reply, entries, gate_file_text(data, entries, start))
    if not bad:
        return
    reason = "返答の形が足りない：%s。%s" % ("、".join(bad), FORMAT)
    if draft_seen.already(data, "gate-trace", reason):
        return
    key = "%s-%s" % (data.get("session_id"), entries[start].get("uuid") if entries else "")
    counter = os.path.join(STATE, "gate-trace-" + re.sub(r"[^\w-]", "", key))
    count = 0
    if os.path.exists(counter):
        with open(counter) as fh:
            count = int(fh.read() or 0)
    if count >= 3:
        print(json.dumps({"systemMessage": "ゲートの跡が3回直らないまま返答が出ました：" + "、".join(bad)}))
        return
    os.makedirs(STATE, exist_ok=True)
    with open(counter, "w") as fh:
        fh.write(str(count + 1))
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("gate-trace: %s" % e, file=sys.stderr)
