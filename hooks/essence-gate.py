"""issue に合意の行を新しく書くとき、「」の中の言葉が、この会話の依頼者の発言にあるかを照らす（PreToolUse）。

言っていない合意が記録に残ると、その後の承認がすべて狂うため。gh issue edit / create と、gh api での本文の書き込みを見る。
点検役を呼んだかは見ない（2027-01-02、#38 群4）。合意が無い issue のコードの編集と PR の作成も止めない（2026-12-31、#38）。
合意を待つかは共通の決まり「任せる範囲」で決め、main へのマージは承認を得る。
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

AGREED = re.compile(
    r"^\s*(?:[-*>]\s*)?合意：\s*20\d\d-\d\d-\d\d|本質[^\n（]{0,10}（20\d\d-\d\d-\d\d[^）\n]{0,12}(?<!未)合意）", re.M)
FIX_FIRST = re.compile(r"^\s*(?:[-*>]\s*)?先に直す：\s*\S", re.M)
TOPIC = re.compile(r"本質(的な|の)課題")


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
        # 指定したリポジトリの本文を読む。指定が無ければ、今いるフォルダのリポジトリ
        r = subprocess.run(["gh", "issue", "view", number, *(["--repo", repo] if repo else []), "--json", "body", "-q", ".body"],
                           cwd=cwd if cwd and os.path.isdir(cwd) else None, capture_output=True, timeout=20)
        if gh_rest.blocked(r):
            return gh_rest.issue(number, repo, cwd)[0]
        return r.stdout.decode("utf-8", "ignore") if r.returncode == 0 else None
    except Exception:
        return None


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
    repo = re.search(r"(?:repos|github\.com)/([\w.-]+/[\w.-]+)/issues/|(?:--repo|-R)[\s=]+[\"']?([\w./-]+)", cmd)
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
    tool = data.get("tool_name", "")
    cwd = data.get("cwd", "")
    entries = load(data.get("transcript_path", ""))

    if tool in ("Bash", "PowerShell"):
        cmd = str((data.get("tool_input") or {}).get("command", ""))
        parts = [cmd] if tool == "PowerShell" else executed(cmd)
        if any(re.search(r"gh\s+issue\s+(edit|create)\b|gh\s+api\b[^\n]*issues\b[^\n]*body", c) for c in parts):
            line = forged(cmd, cwd, entries)
            if line:
                deny("合意の行の「」の中の言葉が、この会話の依頼者の発言に無い（%s）。依頼者がこの会話で合意していれば、その発言をそのまま「」に入れる。まだなら「未合意」のままにして、依頼者に確かめる。" % line[:80])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
