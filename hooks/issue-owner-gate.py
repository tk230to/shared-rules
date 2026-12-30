"""依頼に issue 番号があるとき、同じリポジトリで開いている他のセッションがその issue を作業中なら知らせる（UserPromptSubmit）。

作業中の印（直近48時間）：gh issue edit N ／ #N を含む git commit・gh pr create ／ N を含む worktree の追加 ／ 会話名に #N。
セッションの最初の依頼は1回だけ止める（同じ文をもう一度送れば通る）。2回目以降は、止めずに知らせる。
見えないもの：クラウドや別の PC のセッション、閉じたセッション。hook の不具合では止めない。
公式：https://code.claude.com/docs/en/hooks#userpromptsubmit
"""
import datetime
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shell_cmds import executed

HOME = os.path.join(os.path.expanduser("~"), ".claude")
STATE = os.environ.get("ISSUE_GATE_STATE") or os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes

    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259


def norm(path):
    return os.path.normcase(os.path.normpath(path or ""))


def other_sessions(my_id, cwd):
    for f in glob.glob(os.path.join(HOME, "sessions", "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            continue
        if s.get("sessionId") != my_id and norm(s.get("cwd")) == norm(cwd) and alive(s.get("pid", 0)):
            yield s


def work_marks(session_id, numbers):
    """この会話の記録にある「作業した印」を issue 番号ごとに返す."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=48)).isoformat()
    found = {}
    title = ""
    for path in glob.glob(os.path.join(HOME, "projects", "*", session_id + ".jsonl")):
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if '"aiTitle"' in line:
                    try:
                        title = json.loads(line).get("aiTitle") or title
                    except ValueError:
                        pass
                if not any(n in line for n in numbers):
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                for n in numbers:
                    ref = r"#%s(?!\d)" % n
                    name = "%s %s" % (o.get("customTitle", ""), o.get("agentName", ""))
                    if re.search(ref, name):
                        found.setdefault(n, set()).add("会話名")
                    if o.get("type") != "assistant" or str(o.get("timestamp", "")) < since:
                        continue
                    for b in (o.get("message") or {}).get("content") or []:
                        if not isinstance(b, dict) or b.get("name") not in ("Bash", "PowerShell"):
                            continue
                        cmd = str((b.get("input") or {}).get("command", ""))
                        # 書いただけの例文は印に数えない（#29）
                        parts = [cmd] if b.get("name") == "PowerShell" else executed(cmd)
                        if any(re.search(r"gh issue edit\s+%s(?!\d)" % n, c) for c in parts):
                            found.setdefault(n, set()).add("issue の書き換え")
                        if any(re.search(r"(git commit|gh pr create)", c) for c in parts) and re.search(ref, cmd):
                            found.setdefault(n, set()).add("commit・PR")
                        if re.search(r"worktree add\s+\S*(?<!\d)%s(?!\d)" % n, cmd):
                            found.setdefault(n, set()).add("worktree")
    return title, found


def is_first_prompt(transcript_path):
    try:
        with open(transcript_path, encoding="utf-8", errors="ignore") as fh:
            return not any('"type":"assistant"' in line for line in fh)
    except (OSError, TypeError):
        return True


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    prompt = data.get("prompt", "")
    # 他のセッションからの伝言や通知は、依頼ではないので見ない
    if prompt.lstrip().startswith(("<", "[", "Another Claude session")):
        return
    numbers = sorted(set(re.findall(r"(?:#|issue\s*)(\d{1,5})(?!\d)", prompt, re.I)))
    if not numbers:
        return
    hits = []
    for s in other_sessions(data.get("session_id"), data.get("cwd")):
        title, found = work_marks(s.get("sessionId", ""), numbers)
        for n, marks in found.items():
            label = "%s／%s" % (s.get("name"), title) if title else s.get("name")
            hits.append("#%s は「%s」が48時間以内に作業（%s）" % (n, label, "・".join(sorted(marks))))
    if not hits:
        return
    text = "。".join(hits)  # 開いているセッションだけ
    marker = os.path.join(STATE, "issue-gate-%s" % re.sub(r"[^\w-]", "", str(data.get("session_id"))))
    if is_first_prompt(data.get("transcript_path")) and not os.path.exists(marker):
        os.makedirs(STATE, exist_ok=True)
        open(marker, "w").close()
        reason = "%s。そのセッションで続けるか、分担を確かめてください。このまま始めるなら同じ文をもう一度送ってください。\n送った文：%s" % (text, prompt)
        print(json.dumps({"decision": "block", "reason": reason}))
        return
    context = "同じ issue を他の開いているセッションが作業している：%s。着手・新しいセッションの勧めの前に、SendMessage で状況と分担を確かめる。" % text
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("issue-owner-gate: %s" % e, file=sys.stderr)
