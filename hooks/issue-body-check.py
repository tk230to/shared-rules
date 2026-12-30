"""gh issue edit / create の前に点検する（PreToolUse）。
本文か件名を変えるのに、点検の印（# issue-reviewed）が無ければ止める。本文の文字数と日付つき見出しは警告だけ。
本文を書き換えるときは、読んだ時点の本文（<本文ファイル>.base）といまの本文を比べ、違えば止める（楽観的ロック）。
複数のセッションが同じ issue を書き換え、古い本文で上書きして切り戻るのを防ぐ（2026-12-18 依頼者指示）。
見るのは実行される命令だけ。ファイルに書く文・コメントの文・検索語・コミットの説明の中の例文では止めない（#26）。
抜け：知らない命令（python・bash など）が混じるコマンドと PowerShell は全体を見るので、例文でも止まる。
クラウド（gh issue が 403）では、issue を gh api で読み、決まった形の gh api での本文の更新を、同じ突き合わせを通して許す（#28）。
"""
import difflib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gh_rest

REST = False  # gh issue が使えず、gh api で読んだか
MAX_CHARS = 30000
HINT = "issue を書き換えていないのに止まったときは、例文がコマンドに入っている。その文を Write でファイルに書くか、python・bash などの命令と分けて実行する。"
MAX_DATED_HEADINGS = 3


def emit(msgs) -> None:
    text = "gh の点検（警告。止めない）: " + "／".join(msgs) + "。"
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


def deny(reason: str) -> int:
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


def read_text(path: str) -> str:
    """BOM 付き UTF-8・UTF-16 も読む（PowerShell 5.1 の `>` は BOM を付けるため）。"""
    raw = open(path, "rb").read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def norm(s: str) -> str:
    s = s.replace("\ufeff", "")
    if REST:
        s = gh_rest.strip_footer(s.replace("\r\n", "\n"))
    return "\n".join(line.rstrip() for line in s.replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip()


def resolve(path: str) -> str:
    tmp = os.environ.get("TEMP", "")
    for k in ("$env:TEMP", "${env:TEMP}", "%TEMP%", "$TEMP", "${TEMP}"):
        path = path.replace(k, tmp)
    path = os.path.expanduser(path)
    m = re.match(r"^/([a-zA-Z])/(.*)$", path)  # Git Bash の /c/... を C:/... に
    if m:
        path = f"{m.group(1).upper()}:/{m.group(2)}"
    return path


NOTES = []
SNAP_ROOT = os.path.join(os.path.expanduser("~"), ".claude", "issue-snapshots")


def gh_issue(num: str, repo, cwd: str):
    """いまの本文と URL を返す（取れなければ例外）。"""
    global REST
    if REST:
        return gh_rest.issue(num, repo, cwd)
    args = ["gh", "issue", "view", num, "--json", "body,url"]
    if repo:
        args += ["--repo", repo]
    r = subprocess.run(args, cwd=cwd or None, capture_output=True, timeout=20)
    if gh_rest.blocked(r):
        REST = True
        return gh_rest.issue(num, repo, cwd)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[:300])
    d = json.loads(r.stdout.decode("utf-8"))
    return d.get("body") or "", d.get("url") or ""


def snap_path(session: str, url: str) -> str:
    """セッションごと・issue ごとの「最初に読んだ時点の本文」。url 例: https://github.com/o/r/issues/12"""
    m = re.search(r"github\.com/([^/]+)/([^/]+)/issues/(\d+)", url)
    key = f"{m.group(1)}_{m.group(2)}_{m.group(3)}" if m else re.sub(r"\W", "_", url)
    return os.path.join(SNAP_ROOT, re.sub(r"[^\w.-]", "_", session or "nosession"), key + ".md")


def write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def take_snapshot(cmd: str, cwd: str, session: str) -> None:
    """`gh issue view N` を走らせる前に、そのセッションがまだ読んでいなければ、いまの本文を控える（PreToolUse）。
    控えは、そのセッションが自分で書き換えに成功するまで動かさない。後から読み直しても、比べる元は最初に読んだ本文のまま。"""
    for num in re.findall(r"gh\s+issue\s+view\s+(?:\S*/issues/)?#?(\d+)", cmd):
        repo = re.search(r"(?:--repo|-R)[\s=]+(\S+)", cmd)
        try:
            live, url = gh_issue(num, repo.group(1) if repo else None, cwd)
        except Exception:
            continue
        sp = snap_path(session, url)
        if not os.path.exists(sp):
            write_text(sp, live)


def take_snapshot_api(parts, cwd: str, session: str) -> None:
    """クラウドで、gh api で本文を読む前に控える。gh issue が使える環境では何もしない。"""
    for c in parts:
        if re.search(r"(?:-X|--method)[\s=]*(?:PATCH|POST|PUT|DELETE)", c, re.I):
            continue
        for repo, num in gh_rest.READ.findall(c):
            try:
                live, url = gh_issue(num, repo, cwd)
            except Exception:
                continue
            if not REST:
                return
            sp = snap_path(session, url)
            if not os.path.exists(sp):
                write_text(sp, live)


def target(cmd: str):
    """書き換える issue の (番号, リポジトリ)。無ければ None。"""
    up = gh_rest.update(cmd)
    if up:
        return up[1], up[0]
    num = re.search(r"gh\s+issue\s+edit\s+(?:\S*/issues/)?#?(\d+)", cmd)
    repo = re.search(r"(?:--repo|-R)[\s=]+(\S+)", cmd)
    return (num.group(1), repo.group(1) if repo else None) if num else None


def after_edit(cmd: str, path: str, cwd: str, session: str) -> None:
    """書き換えが反映されたら、控えをいまの本文に進める（PostToolUse）。反映されていなければ動かさない。
    クラウドでは、反映を確かめられなかったことを知らせる。"""
    t = target(cmd)
    if not t:
        return
    same = False
    try:
        live, url = gh_issue(t[0], t[1], cwd)
        same = norm(live) == norm(read_text(path))
        if same:
            write_text(snap_path(session, url), live)
            if os.path.exists(path + ".base"):
                write_text(path + ".base", live)
    except Exception:
        pass
    if REST and not same:
        text = f"issue #{t[0]} を読み直したが、書いた本文と同じと確かめられなかった。`gh api repos/{t[1]}/issues/{t[0]} --jq .body` で読み、反映されたかを確かめる。"
        out = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


def merge3(mine: str, base: str, theirs: str):
    """git merge-file で 3 方向に合わせる。(合わせた本文, 衝突の有無) を返す。"""
    import tempfile
    d = tempfile.mkdtemp(prefix="issue-merge-")
    files = []
    for name, text in (("mine", mine), ("base", base), ("theirs", theirs)):
        p = os.path.join(d, name + ".md")
        write_text(p, norm(text) + "\n")
        files.append(p)
    r = subprocess.run(["git", "merge-file", "-p", "-L", "自分の直し", "-L", "読んだ時点", "-L", "他のセッション", *files],
                       capture_output=True, timeout=20)
    return r.stdout.decode("utf-8", "replace"), r.returncode != 0


def lock_check(cmd: str, path: str, cwd: str, session: str = "") -> bool:
    """止めたら True を返す。
    比べる元は、このセッションが最初に読んだ本文（控え）。無ければ <本文ファイル>.base。
    他のセッションの変更があれば 3 方向で合わせ、衝突が無ければ本文ファイルに書き戻して通す。衝突すれば止める。"""
    t = target(cmd)
    if not t:
        return False
    num, repo = t
    try:
        live, url = gh_issue(num, repo, cwd)
    except Exception as e:
        deny(f"issue #{num} のいまの本文を取れなかったので、書き換えを止めた（{e}）。取れる状態で再実行する。")
        return True
    sp = snap_path(session, url)
    if os.path.exists(sp):
        base = read_text(sp)
        mine = read_text(path)
        # 前回このセッションが書いた本文が、いまの本文と同じなら、それを比べる元にする
        # （PostToolUse が動かなかった・gh が時間切れになったときも、自分の書き換えを他人の変更と取り違えないため）
        pend = sp + ".pending"
        if norm(live) != norm(base) and os.path.exists(pend):
            p = read_text(pend)
            if norm(live) == norm(p):
                base = live
                write_text(sp, live)
            else:
                # 前回の自分の書き換えが反映され、その後で他のセッションが書いた場合。
                # 自分の書き換え（控え→前回書いた本文）がいまの本文に入っていれば、前回書いた本文を比べる元にする
                bset, pset, lset = set(norm(base).split("\n")), set(norm(p).split("\n")), set(norm(live).split("\n"))
                own_added = [l for l in pset - bset if l.strip()]
                own_removed = [l for l in bset - pset if l.strip()]
                if own_added or own_removed:
                    if all(l in lset for l in own_added) and not any(l in lset for l in own_removed):
                        base = p
                        write_text(sp, p)
        if norm(live) == norm(base):
            write_text(pend, mine)
            return False
        merged, conflict = merge3(mine, base, live)
        if not conflict:
            write_text(path, merged)
            write_text(pend, merged)
            NOTES.append(f"issue #{num} は、読んだ後に他のセッションが書き換えていた。その変更を本文ファイルに自動で取り込んで書く（3 方向のマージ。衝突なし）")
            return False
        # 衝突に見えても、いまの本文で足された行がすべて自分の本文にあり、消された行が自分の本文に無ければ、
        # 他の変更はすでに取り込まれている（自分の前回の書き換えの上に直した場合など）。そのまま通す
        bl, ll, ml = norm(base).split("\n"), norm(live).split("\n"), set(norm(mine).split("\n"))
        added = [l for l in ll if l not in set(bl) and l.strip()]
        removed = [l for l in bl if l not in set(ll) and l.strip()]
        if all(l in ml for l in added) and not any(l in ml for l in removed):
            write_text(sp, live)
            write_text(pend, mine)
            return False
        diff = "\n".join(difflib.unified_diff(norm(base).split("\n"), norm(live).split("\n"), "読んだ時点", "いま", n=0, lineterm=""))
        if len(diff) > 4000:
            diff = diff[:4000] + "\n…（以下略）"
        deny(
            f"issue #{num} の本文が、読んだ後に他のセッションに書き換えられ、自分の直しと同じ行がぶつかった。このまま書くと、その変更が消える。"
            f"下の差分（読んだ時点 → いま）を `{path}` に取り込んでから再実行する。比べる元は最初に読んだ本文のままなので、読み直しても止まる。取り込めば通る。\n{diff}"
        )
        return True
    base_path = path + ".base"
    how = f"`gh issue view {num}{' --repo ' + repo if repo else ''} --json body -q .body > \"{base_path}\"`"
    how += "（PowerShell では `cmd /c \"…\"` で包む。PowerShell 5.1 の `>` は日本語を化けさせ、UTF-16 で書くため）"
    if REST:
        how = f"`gh api repos/{gh_rest.repo_of(repo, cwd)}/issues/{num} --jq .body > \"{base_path}\"`"
    if not os.path.exists(base_path):
        deny(
            f"issue #{num} の本文を書き換える前に、読んだ時点の本文を `{base_path}` に保存すること（{how}）。"
            "本文を取ったときに保存し、そこから直す。直した後にいま保存するなら、`.base` と本文ファイルを比べ、自分が直していないのに違う所を本文ファイルに取り込む。書く直前に、いまの本文と比べて、他のセッションの変更を消していないかを確かめるため"
            "（複数セッションで切り戻るのを防ぐ。skill issue-review の手順1）。"
        )
        return True
    base = read_text(base_path)
    pending_path = base_path + ".pending"
    if norm(live) != norm(base) and os.path.exists(pending_path) and norm(live) == norm(read_text(pending_path)):
        # 前回通した書き換えが反映されている。それを比較の元にする
        base = read_text(pending_path)
        with open(base_path, "w", encoding="utf-8", newline="\n") as dst:
            dst.write(base)
    if norm(live) != norm(base):
        if open(base_path, "rb").read()[:2] in (b"\xff\xfe", b"\xfe\xff"):
            deny(
                f"`{base_path}` が UTF-16 で保存されていて、中身が化けている見込み（PowerShell 5.1 の `>` で保存したため）。"
                f"他のセッションの更新とは限らないが、読んだ時点の本文は失われている。`.base` だけを取り直して再実行しない（他のセッションの変更を消すおそれがある）。"
                f"いまの本文を {how} で取り直し、その本文に自分の直しを当て直して `{path}` を作り直してから再実行する。"
            )
            return True
        diff = "\n".join(difflib.unified_diff(norm(base).split("\n"), norm(live).split("\n"), "読んだ時点", "いま", n=0, lineterm=""))
        if len(diff) > 4000:
            diff = diff[:4000] + "\n…（以下略。全体は、いまの本文を取り直して見る）"
        deny(
            f"issue #{num} の本文が、読んだ後に変わっている（他のセッションの更新の可能性）。このまま書くと、その変更が消える。"
            f"下の差分を `{path}` に取り込み、{how} で保存し直してから再実行する。\n{diff}"
        )
        return True
    # 通すときは、書く本文を「反映待ち」として残す。次の比較で、いまの本文と一致すれば反映済みとみなす
    # （書き換えが断られた・失敗したときに、自分の直しを他人の変更と取り違えないため）
    try:
        with open(pending_path, "w", encoding="utf-8", newline="\n") as dst:
            dst.write(read_text(path))
    except Exception:
        pass
    return False


# 渡された文を実行しない命令。これと gh だけのコマンドに限り、書かれているだけの文を判定から外す（#26）
SAFE = set("cat tee echo printf grep egrep fgrep rg ls cd pwd head tail wc mkdir touch true sleep date jq cut sort uniq diff test [ :".split())
SAFE_GIT = {"commit", "push", "fetch", "log", "grep", "diff", "show", "status", "add", "branch", "rev-parse"}
CONTROL = {"if", "then", "elif", "else", "do", "while", "until", "!", "{", "}", "fi", "done", "time"}
ASSIGN = re.compile(r"[A-Za-z_]\w*=")
TEXT_FLAGS = {"-b", "--body", "-t", "--title", "-q", "--jq"}
FIELD_FLAGS = {"-f", "-F", "--field", "--raw-field"}


def split_shell(cmd: str):
    """引用符の外の区切り（; & | 改行 かっこ `）で分け、語の並びの一覧を返す。
    引用符が閉じていない、または二重引用符の中の $( ) にさらに引用符があって終わりを言い切れなければ None。"""
    segs, words, cur, q, i = [], [], "", "", 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and q != "'":
            cur += cmd[i:i + 2]
            i += 2
            continue
        if q == '"' and (c == "`" or cmd[i:i + 2] == "$("):
            # 次の " までに $( ) や ` ` が閉じていなければ、その " は中の命令のもの
            end = cmd.find('"', i)
            inner = cmd[i:end]
            if end < 0 or re.search(r"['\\#]", inner) or inner.count("(") != inner.count(")") or inner.count("`") % 2:
                return None
            cur += inner
            i = end
            continue
        if q:
            cur += c
            if c == q:
                q = ""
        elif c in "\"'":
            q = c
            cur += c
        elif c == "#" and not cur:  # 注釈は行の終わりまで飛ばす
            while i < len(cmd) and cmd[i] != "\n":
                i += 1
            continue
        elif c in " \t\r":
            if cur:
                words.append(cur)
            cur = ""
        elif c in ";|\n()`" or (c == "&" and cmd[i - 1:i] not in ("<", ">") and cmd[i + 1:i + 2] != ">"):
            if cur:
                words.append(cur)
            if words:
                segs.append(words)
            words, cur = [], ""
        else:
            cur += c
        i += 1
    if q:
        return None
    if cur:
        words.append(cur)
    return segs + [words] if words else segs


def runs_inside(word: str) -> bool:
    """単一引用符の外に $( ) か ` ` があり、中の命令が実行される語か。"""
    def plain(m):
        t = m.group(0)
        return re.sub(r"(?s)\\.", "", t) if t[0] == '"' else ""
    word = re.sub(r"""\\.|"(?:\\.|[^"\\])*"|'[^']*'""", plain, word, flags=re.S)
    return "$(" in word or "`" in word


def strip_head(words: list) -> list:
    """先頭の制御の語と、変数の代入（FOO=1）を外す。"""
    i = 0
    while i < len(words) and (words[i] in CONTROL or ASSIGN.match(words[i])):
        i += 1
    return words[i:]


def known(words: list) -> bool:
    """渡された文を実行しないと分かっている命令か（gh を含む）。"""
    w = strip_head(words)
    if w and w[0] == "git":
        rest = w[3:] if w[1:2] == ["-C"] else w[1:]
        return rest[:1] != [] and rest[0] in SAFE_GIT
    return not w or w[0] in SAFE or w[0] == "gh"


def drop_heredocs(cmd: str) -> str:
    """ファイルや gh に渡すだけのヒアドキュメントの中身を外す。中で命令が走るもの、読む側が分からないものは残す。"""
    lines, out, i = cmd.split("\n"), [], 0
    last = {ln.strip(" \t"): n for n, ln in enumerate(lines)}  # 終わりの印が後ろに無いものを、探さずに見分ける
    while i < len(lines):
        line = lines[i]
        i += 1
        m = re.search(r"""(?<!<)<<-?[ \t]*(['"]?)(\w+)\1""", line)
        # 注釈や引用符の中の << と、次の行へ続く行は、ヒアドキュメントと言い切れないので外さない
        pre = line[:m.start()] if m else ""
        sub = pre.rfind('"$(')
        odd = pre.count("'") % 2 or (pre[:sub] + pre[sub + 1:] if sub >= 0 else pre).count('"') % 2
        if not m or last.get(m.group(2), -1) < i or odd or re.search(r"[#\\]", pre) or line.endswith("\\"):
            out.append(line)
            continue
        end = i
        while lines[end].strip(" \t") != m.group(2):
            end += 1
        body = lines[i:end + 1]
        runs = not m.group(1) and re.search(r"\$\(|`", "\n".join(body))
        # 行の中の命令を、引用符を見ずに粗く分ける。1つでも分からなければ残す
        parts = [x.replace('"', " ").split() for x in re.split(r"\$\(|[`()|;&]", re.sub(r"\d?>&\d", " ", line))]
        if runs or not all(known(x) for x in parts):
            out += [line] + body
        else:
            out.append(line[:m.start()] + " " + line[m.end():])
        i = end + 1
    return "\n".join(out)


def gh_text(words: list) -> str:
    """gh の語の並びから、本文・件名・抽出式の値（書かれているだけの文）を伏せる。"""
    out, prev, api = [], "", words[1:2] == ["api"]
    for w in words:
        if not runs_inside(w):
            if prev in TEXT_FLAGS:
                w = "_"
            elif api and prev in FIELD_FLAGS:
                w = re.sub(r"(?s)^['\"]?(\w+)=.*", r"\1=_", w)
            else:
                w = re.sub(r"(?s)^(--(?:body|title|jq))=.*", r"\1=_", w)
        out.append(w)
        prev = w
    return " ".join(out)


def executed(cmd: str) -> list:
    """実行される部分だけを、命令ごとの文字列で返す。言い切れないとき（知らない命令・閉じない引用符）は全体をそのまま返す。"""
    text = drop_heredocs(cmd)
    segs = None if "((" in text else split_shell(text)  # (( )) の中は引用符の決まりが違う
    if segs is None or not all(known(w) for w in segs):
        return [cmd]
    out = []
    for words in segs:
        w = strip_head(words)
        if w and w[0] == "gh":
            out.append(gh_text(w))
            words = words[:len(words) - len(w)]
        out.extend(x for x in words if runs_inside(x))
    return out


def main() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        cmd = data.get("tool_input", {}).get("command", "")
        cwd = data.get("cwd", "")
        session = data.get("session_id", "")
        event = data.get("hook_event_name", "PreToolUse")
    except Exception:
        return 0
    if event == "PostToolUse":
        up = gh_rest.update(cmd)
        if up:
            p = resolve(up[2])
            after_edit(cmd, p if os.path.isabs(p) or not cwd else os.path.join(cwd, p), cwd, session)
            return 0
        m = re.search(r"(?:--body-file|\s-F)[\s=]+(?:\"([^\"]+)\"|'([^']+)'|(\S+))", cmd)
        if re.search(r"gh\s+issue\s+edit\b", cmd) and m:
            p = resolve(m.group(1) or m.group(2) or m.group(3))
            if not os.path.isabs(p) and cwd:
                p = os.path.join(cwd, p)
            after_edit(cmd, p, cwd, session)
        return 0
    reviewed = "# issue-reviewed" in cmd
    # PowerShell は引用の決まりが違うので、全体を見る
    parts = [cmd] if data.get("tool_name") == "PowerShell" else executed(cmd)
    raw, cmd = cmd, "\n".join(parts)
    # gh api で issue の本文を直接書き換えると、比べる仕組みを通らない
    if any(re.search(r"gh\s+api\b", c) and re.search(r"issues/\d+(?!\d|/comments)", c) and
           re.search(r"(-X|--method)[\s=]*(PATCH|POST|PUT)", c, re.I) and
           re.search(r"(-f|-F|--field|--raw-field|--input)[\s=]*['\"]?body\b|--input", c) for c in parts):
        up = gh_rest.update(raw)
        repo = re.search(r"repos/([\w.-]+/[\w.-]+)/issues/", cmd)
        if not gh_rest.is_blocked(up[0] if up else repo and repo.group(1), cwd):
            return deny("issue の本文を `gh api` で書き換えない。`gh issue edit N --body-file <ファイル>` を使う（他のセッションの変更と突き合わせるため）。" + HINT)
        if not up:
            return deny("この環境では gh issue が使えないので、本文は次の形の1行だけで書き換える（他のセッションの変更と突き合わせるため。ほかの命令と混ぜない）："
                        "`gh api -X PATCH repos/<owner>/<repo>/issues/<番号> -F body=@<本文ファイルの絶対パス> --jq .html_url # issue-reviewed`。"
                        "印は skill issue-review の項目を当ててから付ける。作成やコメントで止まったときは、番号つきの issue を読む命令と分けて実行する。" + HINT)
        cmd = raw
    if re.search(r"gh\s+issue\s+view\b", cmd):
        take_snapshot(cmd, cwd, session)
    take_snapshot_api(parts, cwd, session)
    api_edit = gh_rest.update(cmd)
    made = next((x for x in map(gh_rest.creates, parts) if x), None)
    api_create = bool(made) and gh_rest.is_blocked(made, cwd)
    # 件名だけの変更（クラウド）。PC の gh issue edit --title と同じく印を求める
    named = next((m.group(1) for m in (re.search(r"gh\s+api\b.*repos/([\w.-]+/[\w.-]+)/issues/\d+(?![\w/])", c, re.S) for c in parts
                                       if re.search(r"(?:-X|--method)[\s=]*PATCH", c, re.I) and re.search(r"(?:-f|-F|field)[\s=]*['\"]?title\b", c)) if m), None)
    api_title = bool(named) and gh_rest.is_blocked(named, cwd)
    pre = []  # 作成前の重複・日本語の --search は issue-dup-guard.py が判定する
    changes_content = api_create or api_title or re.search(r"gh\s+issue\s+create\b", cmd) or (
        re.search(r"gh\s+issue\s+edit\b", cmd) and re.search(r"--(body|body-file|title)\b|\s-[bFt]\s", cmd)
    )
    if changes_content and not reviewed:
        reason = (
            "issue の作成・本文/件名の更新の前に、skill issue-review の項目（テンプレートの章立て・決定事項と理由・"
            "古い情報を残さない・経緯はやり取りだけ・止まっているもの・件名の分類 ほか）を当て、結果をチャットに表で書くこと。"
            "直した後、コマンドの末尾に `# issue-reviewed` を付けて再実行する。" + HINT
        )
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
        return 0
    if not api_edit and not api_create and not re.search(r"gh\s+issue\s+(edit|create)\b", cmd):
        if pre:
            emit(pre)
        return 0
    is_edit = bool(api_edit or re.search(r"gh\s+issue\s+edit\b", cmd))
    if is_edit and re.search(r"--body(?!-file)\b|\s-b\s", cmd):
        return deny("issue の本文を書き換えるときは `--body`／`-b` でなく `--body-file` を使う（読んだ時点の本文と比べて、他のセッションの変更を消さないため）。")
    m = re.search(r"(?:--body-file|\s-F)[\s=]+(?:\"([^\"]+)\"|'([^']+)'|(\S+))", cmd)
    if api_create:
        m = re.search(r"""-F[\s=]+(?:"body=@([^"]+)"|'body=@([^']+)'|body=@["']?([^\s"']+))""", raw)
    if not m and not api_edit:
        emit(pre) if pre else None
        return 0
    path = api_edit[2] if api_edit else m.group(1) or m.group(2) or m.group(3)
    if path == "-":
        if is_edit:
            return deny("issue の本文を標準入力（`--body-file -`）で書き換えない。ファイルに書いて `--body-file <ファイル>` で渡す（読んだ時点の本文と比べるため）。")
        emit(pre) if pre else None
        return 0
    path = resolve(path)
    if is_edit and not os.path.isabs(path) and cwd:
        path = os.path.join(cwd, path)
    try:
        body = read_text(path)
    except Exception:
        if is_edit:
            return deny(f"本文のファイル `{path}` を開けないので、書き換えを止めた。絶対パスで渡す。")
        if pre:
            emit(pre)
        return 0
    # 空の本文で書き換えない（gh issue view の失敗で空のファイルのまま edit が通り、本文が消えた。2026-12-22）
    if len(body.strip()) < 20:
        return deny(f"本文のファイル `{path}` が空（{len(body.strip())} 字）なので止めた。`gh issue view` が失敗していないかを確かめ、本文を取り直してから書く。")
    if is_edit and lock_check(cmd, path, cwd, session):
        return 0
    dated = re.findall(r"(?m)^#{1,4} .*20\d{2}[-/]\d{1,2}[-/]\d{1,2}", body)
    msgs = list(pre) + NOTES
    if len(body) > MAX_CHARS:
        msgs.append(f"本文が {len(body)} 字ある（目安 {MAX_CHARS} 字）。完了した作業・測定・テスト結果は doc/ へ退避する")
    if len(dated) > MAX_DATED_HEADINGS:
        msgs.append(f"日付つきの見出しが {len(dated)} 個ある（目安 {MAX_DATED_HEADINGS} 個まで）。章を足さず、該当する章を直し、履歴は「経緯」に 1 行足す")
    if not msgs:
        return 0
    text = "issue 本文の点検（警告。止めない）: " + "／".join(msgs) + "。本文だけ読めば現状が分かる状態を保つ（CLAUDE.md「issue の切り方」）。"
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
