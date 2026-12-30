"""gh issue create と、日本語の gh issue list --search を、実行前に判定する（PreToolUse）。

- gh issue create：既存の issue を全件取り、件名の文字 2-gram（IDF で重み付け）で似ているものがあれば、候補を返して実行させない。
  別の案件なら、コマンドの末尾に `# dup-checked: <理由>` を付けて再実行する。
  基準 THRESHOLD=0.5 は、150件に11通りの件名を当てて決めた（拾いすぎ寄り）。見直すときは同じやり方で測り直す。
- 日本語の --search：取りこぼすことがあるので、全件を手元で探して結果を返す。
- クラウド（gh issue が 403）では、gh api での作成も同じに判定する（#28）。
判定できないときは邪魔しない。
"""
import json
import math
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gh_rest
from shell_cmds import commands

THRESHOLD = 0.5  # 新しい件名の 2-gram（IDF で重み付け）のうち、既存の件名＋本文冒頭に含まれる割合
HEAD = 1500  # 本文の冒頭（要望・目的）だけを見る
STOP = set("ーのをにがはとでもへ・、。（）()[]［］/／|｜:：「」 ")


def deny(reason: str) -> None:
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


def norm(t: str) -> str:
    t = re.sub(r"\[[^\]]*\]|【[^】]*】", "", t)  # [設計/実装] などの種別
    return "".join(c for c in t.lower() if c not in STOP and not c.isspace())


def grams(t: str) -> set:
    t = norm(t)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def arg(cmd: str, *names: str) -> str:
    for n in names:
        m = re.search(n + r"""\s+(?:"([^"]*)"|'([^']*)'|(\S+))""", cmd)
        if m:
            return m.group(1) or m.group(2) or m.group(3) or ""
    return ""


def all_issues(cmd: str, repo: str = "", cwd: str = "", rest_only: bool = False) -> list:
    """rest_only は、gh issue が使える環境では空を返す（PC での gh api の動きを変えないため）。"""
    repo = repo or arg(cmd, "--repo", "-R")
    c = ["gh", "issue", "list", "--state", "all", "--limit", "5000", "--json", "number,title,state,body"]
    if repo:
        c += ["--repo", repo]
    r = subprocess.run(c, capture_output=True, timeout=40)
    if gh_rest.blocked(r):
        return gh_rest.issues(repo, cwd)
    if rest_only:
        return []
    return json.loads(r.stdout.decode("utf-8"))


def main() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        cmd, cwd = data.get("tool_input", {}).get("command", ""), data.get("cwd", "")
    except Exception:
        return 0
    marked = "# dup-checked:" in cmd
    # 実行される命令だけを1つずつ見る（例文では止めない。#29）。PowerShell は全体を見る
    pairs = [(cmd, cmd)] if data.get("tool_name") == "PowerShell" else commands(cmd)
    for seen, plain in pairs:
        if guard(seen, plain, cwd, marked):
            return 0
    return 0


def guard(seen: str, cmd: str, cwd: str, marked: bool) -> bool:
    """1つの命令を見る。seen は判定に使う文字列、cmd は件名や検索語を取り出す元の文字列。止めたら True。"""
    head = r"(?:^|[;&|\n(`]\s*)"  # 文字列の中ではなく、コマンドとしての gh だけを見る
    at = re.search(head + r"gh\s+api\b", seen)
    api = gh_rest.creates(seen[at.start():]) if at else None
    if api or re.search(head + r"gh\s+issue\s+create\b", seen):
        if marked:
            return False
        title = arg(cmd, "--title", "-t")
        if api:
            m = re.search(r"""(?:-f|-F|--field|--raw-field)[\s=]+(?:title="([^"]*)"|title='([^']*)'|"title=([^"]*)"|'title=([^']*)'|title=(\S+))""", cmd)
            title = next((x for x in m.groups() if x), "") if m else ""
        g = grams(title)
        if len(g) < 2:
            return False
        try:
            issues = all_issues(cmd, api or "", cwd, bool(api))
        except Exception:
            return False  # 判定できないときは邪魔しない
        # よく出る 2-gram（「エラ」「hu」など）ほど軽く数える（IDF）。どの issue にも出る語で一致させないため
        hays = [norm(i["title"] + (i.get("body") or "")[:HEAD]) for i in issues]
        n = len(hays) or 1
        w = {x: math.log((n + 1) / (1 + sum(1 for h in hays if x in h))) for x in g}
        total = sum(w.values()) or 1
        hits = []
        for i, hay in zip(issues, hays):
            score = sum(w[x] for x in g if x in hay) / total
            if score >= THRESHOLD:
                hits.append((score, i))
        if not hits:
            return False
        hits.sort(key=lambda x: -x[0])
        lines = [f"#{i['number']}（{i['state']}）{i['title']}  一致 {s:.0%}" for s, i in hits[:5]]
        deny("既存の issue に同じ案件の可能性があるものがある。新しく作らず、該当する issue の本文（チェックリスト）に寄せる。"
             "候補: " + " ／ ".join(lines) + "。候補を読んで別の案件と判断したときだけ、コマンドの末尾に `# dup-checked: <別案件の理由>` を付けて再実行する。")
        return True
    m = re.search(head + r"gh\s+issue\s+list\b", seen)
    if m and "--search" in seen:
        q = arg(cmd, "--search", "-S")
        if not re.search(r"[^\x00-\x7f]", q):
            return False
        try:
            issues = all_issues(cmd, "", cwd)
        except Exception:
            return False
        words = [w for w in re.split(r"\s+(?:OR\s+)?|\s*\|\s*", q) if w and w != "OR"]
        found = [i for i in issues if any(w.lower() in (i["title"] + (i.get("body") or "")).lower() for w in words)]
        lines = [f"#{i['number']}（{i['state']}）{i['title']}" for i in found[:30]]
        deny(f"日本語の gh --search は取りこぼすことがあるため、hook が全 {len(issues)} 件を手元で「{' / '.join(words)}」で探した。"
             f"該当 {len(found)} 件: " + (" ／ ".join(lines) if lines else "なし") + "。この結果を検索結果として使う。")
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
