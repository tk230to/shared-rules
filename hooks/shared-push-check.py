"""共有リポジトリ（claude-common）の main へ push する前に点検する（PreToolUse）。
共通の決まり・skill・hook を、確かめる前に main へ入れた（#101 の反省）。
main への push に点検の印（# shared-reviewed）が無ければ止める。ブランチへの push・他リポジトリの push・push でない操作は止めない。
印は、①ブランチで直した ②直した後の実ファイルで試験を通した ③この push を依頼者が承認した、の後にだけ付ける。
印は Claude の自己申告で、承認や試験があったことの証明ではない。
リポジトリは、git -C の行き先、直前の cd の行き先、cwd の順で決める（コマンドの文字列に名前があるだけでは判定しない）。
hook の不具合では止めない。公式：https://code.claude.com/docs/en/hooks
"""
import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shell_cmds import without_heredocs

MAIN = ("main", "master")


def segments(cmd):
    """引用符の外の ; & | 改行でコマンドを区切る（引用符の中身は残す。cd や -C の行き先が引用符つきでも読めるように）。"""
    out, cur, q, i = [], "", "", 0
    while i < len(cmd):
        c = cmd[i]
        if q:
            cur += c
            if c == q:
                q = ""
        elif c in "\"'":
            q = c
            cur += c
        elif c in ";&|\n":
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += c
        i += 1
    if cur.strip():
        out.append(cur.strip())
    return out


def current_branch(repo):
    try:
        r = subprocess.run(["git", "-C", repo or ".", "branch", "--show-current"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def check(cmd, cwd):
    where = cwd
    for seg in segments(cmd):
        try:
            tok = [t.strip("\"'") for t in shlex.split(seg, posix=False)]
        except ValueError:
            tok = [t.strip("\"'") for t in seg.split()]
        if tok and tok[0] == "cd" and len(tok) > 1:
            where = tok[1]
            continue
        if not tok or tok[0] != "git":
            continue
        repo, i, sub = where, 1, None
        while i < len(tok):  # git のオプション（-C 行き先 / -c 設定 / --xxx）を飛ばして、サブコマンドを見つける
            t = tok[i]
            if t == "-C" and i + 1 < len(tok):
                repo = tok[i + 1]
                i += 2
            elif t == "-c" and i + 1 < len(tok):
                i += 2
            elif t.startswith("-"):
                i += 1
            else:
                sub = t
                break
        if sub != "push" or "claude-common" not in repo.replace("\\", "/"):
            continue
        args = [a for a in tok[i + 1:] if not a.startswith("-")]
        refs = args[1:]
        if refs:
            targets = [re.sub(r"^\+", "", r).split(":")[-1].split("/")[-1] for r in refs]
            if all(t not in MAIN and t != "HEAD" for t in targets):
                continue
            if all(t != "HEAD" or current_branch(repo) not in MAIN + ("",) for t in targets) and all(t not in MAIN for t in targets):
                continue
            return True
        if current_branch(repo) in MAIN + ("",):
            return True
    return False


def main() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        cmd = data.get("tool_input", {}).get("command", "")
        cwd = data.get("cwd", "") or ""
        if data.get("tool_name") != "PowerShell":
            cmd = without_heredocs(cmd)  # ファイルに書く文の中の例文では止めない（#29）
        if "# shared-reviewed" in cmd or not check(cmd, cwd):
            return 0
    except Exception:
        return 0
    reason = (
        "共有リポジトリ（claude-common）の main へは、依頼者の承認を得た PR のマージで入れる（直接の push は、クラウドのプラグインに届かないことがある）。"
        "依頼者がこの直接の push そのものを承認していて、直した後の実ファイルで試験を通したときだけ、コマンドの末尾に `# shared-reviewed` を付けて再実行する。"
    )
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
