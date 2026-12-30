"""issue の対策を作る前に、本質的な課題を依頼者と合わせる。

2026-12-20 依頼者「対策を考える前に、本質的な課題を捉えられているか、ゲートでチェックする仕組みにして欲しいし、私のレビューを通すようにして欲しい」。
3か所で見る。issue の番号は会話名の #N（PR は、会話名に無ければコマンドの #N）。
- コードのファイルを書く前・gh pr create（クラウドでは gh api での PR の作成も）の前：issue の本文に合意の行が無ければ止める
- gh issue edit / create：合意の行を新しく書くときは、「」の中の言葉がこの会話の依頼者の発言にあること
- 依頼者に本質的な課題の確認を頼むとき（Stop・AskUserQuestion）：skill essence-check を通していなければ止める
抜け：会話名に #N が無いセッション、シェルやスクリプトで書くコード、サブエージェントの会話名、issue が読めないとき（クラウドでは gh api で読む。#28）、
`{owner}/{repo}` のまま書いた gh api や、issue の書き込みと同じ行にある gh api での PR の作成。
見るのは実行される命令だけ（shell_cmds.py）。知らない命令が混じるコマンドと PowerShell は全体を見るので、例文でも止まる（#29）。
hook の不具合では止めない。公式：https://code.claude.com/docs/en/hooks
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gh_rest
from shell_cmds import executed

SKILL = "essence-check"
STATE = os.environ.get("ESSENCE_STATE") or os.path.join(
    os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")

AGREED = re.compile(
    r"^\s*(?:[-*>]\s*)?合意：\s*20\d\d-\d\d-\d\d|本質[^\n（]{0,10}（20\d\d-\d\d-\d\d[^）\n]{0,12}(?<!未)合意）", re.M)
FIX_FIRST = re.compile(r"^\s*(?:[-*>]\s*)?先に直す：\s*\S", re.M)
CODE = re.compile(r"\.(java|kt|ts|tsx|js|jsx|mjs|py|swift|go|rb|php|sql|tf|yml|yaml|sh|ps1|gradle|html|css|vue)$", re.I)
NOT_CODE = re.compile(r"(^|/)(\.claude|scratchpad|docs|memory|gates|node_modules)/", re.I)
TOPIC = re.compile(r"本質(的な|の)課題")
REQUEST = re.compile(
    r"レビュー(待ち|して|を(お願い|依頼)|お願い|ください)|(確認|承認|合意)(待ち|(して|を)?(ください|お願い))"
    r"|これで(よい|良い|いい|よろしい|合って)|合っていますか")

HOW = ("次の順で進める。\n"
       "1. issue の本文の「本質的な課題」の章に「直接的な課題 → その奥 → 本質（〜べきなのに、できない）」を書く\n"
       "2. skill essence-check を通して依頼者に見せる\n"
       "3. 合意をもらったら、本文に「合意：YYYY-MM-DD 氏名「依頼者の言葉の原文」」の行を書く\n"
       "本番の不具合や締切で先に直すと依頼者が言ったときは、本文に「先に直す：理由「依頼者の言葉の原文」」の行を書けば進める。")

def load(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def title(entries):
    found = {}
    for o in entries:
        for k in ("customTitle", "agentName", "aiTitle"):
            if o.get(k):
                found[k] = str(o[k])
    return found.get("customTitle") or found.get("agentName") or found.get("aiTitle") or ""


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(str(b.get("text", "")) for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def human_texts(entries, after_topic=True):
    """本質的な課題の話が出た後の依頼者の言葉：発言、作業中の追いの発言、ダイアログの回答。
    ダイアログは回答の側だけ（質問文は Claude が書いたもの）。別セッションの伝言は入れない。"""
    asks, out, shown = set(), [], not after_topic
    for o in entries:
        msg = o.get("message") or {}
        att = o.get("attachment") or {}
        if o.get("type") == "assistant" and TOPIC.search(json.dumps(msg.get("content"), ensure_ascii=False)):
            shown = True
        if not shown:
            continue
        if o.get("type") == "user" and (o.get("origin") or {}).get("kind") == "human":
            out.append(text_of(msg.get("content")))
        elif att.get("type") == "queued_command" and (att.get("origin") or {}).get("kind") == "human":
            out.append(str(att.get("prompt", "")))
        elif isinstance(msg.get("content"), list):
            for b in msg["content"]:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion":
                    asks.add(b.get("id"))
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in asks:
                    answers = (o.get("toolUseResult") or {}).get("answers") or {}
                    out.extend(str(v) for v in answers.values())
    return out


def issue_body(number, cwd, repo=None):
    fake = os.environ.get("ESSENCE_ISSUE_DIR")
    try:
        if fake:
            with open(os.path.join(fake, number + ".md"), encoding="utf-8") as fh:
                return fh.read()
        r = subprocess.run(["gh", "issue", "view", number, "--json", "body", "-q", ".body"],
                           cwd=cwd if cwd and os.path.isdir(cwd) else None, capture_output=True, timeout=20)
        if gh_rest.blocked(r):
            return gh_rest.issue(number, repo, cwd)[0]
        return r.stdout.decode("utf-8", "ignore") if r.returncode == 0 else None
    except Exception:
        return None


def agreed(number, cwd, session, repo=None):
    """合意（または先に直す理由）が本文にあるか。読めないときは None。一度確かめた番号は覚える。"""
    mark = os.path.join(STATE, "essence-%s-%s" % (re.sub(r"\W", "", session), number))
    if os.path.exists(mark):
        return True
    body = issue_body(number, cwd, repo)
    if body is None:
        return None
    ok = bool(AGREED.search(body) or FIX_FIRST.search(body))
    if ok:
        os.makedirs(STATE, exist_ok=True)
        open(mark, "w").close()
    return ok


def checked(entries):
    """essence-check を通したか。2回呼んで通らなければ、依頼者のレビューに回してよい。"""
    ids, calls = set(), 0
    for o in entries:
        content = (o.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == "Skill" and str((b.get("input") or {}).get("skill", "")).endswith(SKILL):
                ids.add(b.get("id"))
                calls += 1
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in ids:
                c = b.get("content")
                if "判定：通す" in (c if isinstance(c, str) else text_of(c)):
                    return True
    return calls >= 2


def body_of_command(cmd, cwd):
    field = re.search(r"(?:-f|-F|--field|--raw-field)\s+(?:\"body=(.*?)\"|'body=(.*?)'|body=\"(.*?)\"|body='(.*?)'|body=(\S+))", cmd, re.S)
    if field:
        value = next(v for v in field.groups() if v is not None)
        if not value.startswith("@"):
            return value
        cmd = "--body-file \"%s\"" % value[1:]
    m = re.search(r"(?:--body-file|\s-F)\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))", cmd)
    if not m:
        inline = re.search(r"(?:--body|\s-b)[\s=]+(['\"])(.*?)\1", cmd, re.S)
        return inline.group(2) if inline else cmd
    path = (m.group(1) or m.group(2) or m.group(3)).replace("$TEMP", os.environ.get("TEMP", ""))
    try:
        with open(path if os.path.isabs(path) else os.path.join(cwd or ".", path), encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return cmd


def forged(cmd, cwd, entries):
    """依頼者の言葉が無いのに書こうとしている合意の行を返す。"""
    body = body_of_command(cmd, cwd)
    new = [ln for ln in body.splitlines() if AGREED.search(ln) or FIX_FIRST.search(ln)]
    if not new:
        return None
    m = re.search(r"gh\s+issue\s+edit\s+(\d+)|issues/(\d+)", cmd)
    repo = re.search(r"repos/([\w.-]+/[\w.-]+)/issues/|(?:--repo|-R)[\s=]+(\S+)", cmd)
    old = (issue_body(m.group(1) or m.group(2), cwd, repo and (repo.group(1) or repo.group(2))) or "") if m else ""
    # 「合意」は本質を見せた後の言葉だけ。「先に直す」は、急ぎの指示が先に来るので、会話の全部の言葉と照らす
    said = re.sub(r"\s", "", "\n".join(human_texts(entries)))
    said_any = re.sub(r"\s", "", "\n".join(human_texts(entries, after_topic=False)))
    for ln in new:
        if ln.strip() in old:
            continue
        q = re.search(r"「(.+)」", ln)
        if not q or re.sub(r"\s", "", q.group(1)) not in (said_any if FIX_FIRST.search(ln) else said):
            return ln.strip()
    return None


def deny(reason):
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    event = data.get("hook_event_name")
    tool = data.get("tool_name", "")
    inp = data.get("tool_input") or {}
    cwd = data.get("cwd", "")
    session = str(data.get("session_id", ""))
    entries = load(data.get("transcript_path", ""))
    repo = None
    in_title = re.search(r"#(\d+)", title(entries))
    number = in_title.group(1) if in_title else None

    if event == "Stop" or tool == "AskUserQuestion":
        reply = data.get("last_assistant_message", "") if event == "Stop" else json.dumps(inp, ensure_ascii=False)
        if data.get("stop_hook_active") or not number or not TOPIC.search(reply):
            return
        if event == "Stop" and not REQUEST.search(reply):
            return
        if checked(entries) or agreed(number, cwd, session) is not False:
            return
        reason = "本質的な課題を依頼者に確かめる前の点検（essence-check）がまだです。呼んで「判定：通す」にしてください。2回呼んでも通らなければ、残った指摘を添えて依頼者に見せてよい。"
        if event == "Stop":
            sys.stdout.buffer.write(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False).encode("utf-8"))
        else:
            deny(reason)
        return

    if tool in ("Bash", "PowerShell"):
        cmd = str(inp.get("command", ""))
        parts = [cmd] if tool == "PowerShell" else executed(cmd)
        if any(re.search(r"gh\s+issue\s+(edit|create)\b|gh\s+api\b[^\n]*issues\b[^\n]*body", c) for c in parts):
            line = forged(cmd, cwd, entries)
            if line:
                deny("合意の行の「」の中の言葉が、この会話の依頼者の発言に無い（%s）。依頼者がこの会話で合意していれば、その発言をそのまま「」に入れる。まだなら「未合意」のままにして、依頼者に確かめる。" % line[:80])
            return
        if not any(re.search(r"gh\s+pr\s+create\b", c) for c in parts):
            repo = next((x for x in (gh_rest.creates(c, "pulls") for c in parts) if x), None)
            if not repo or not gh_rest.is_blocked(repo, cwd):
                return
        if not number:
            m = re.search(r"#(\d+)", cmd)
            number = m.group(1) if m else None
        where = cwd
    elif tool in ("Write", "Edit", "NotebookEdit"):
        path = str(inp.get("file_path") or inp.get("notebook_path") or "").replace("\\", "/")
        if not CODE.search(path) or NOT_CODE.search(path):
            return
        where = os.path.dirname(path)
        while where and not os.path.isdir(where) and os.path.dirname(where) != where:
            where = os.path.dirname(where)
    else:
        return

    if number and agreed(number, where, session, repo) is False:
        deny("#%s は本質的な課題の合意が本文に無い。対策を作る前に、依頼者と合わせること。" % number + HOW)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
