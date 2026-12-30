"""コマンドの文字から、実行される命令だけを取り出す（#26・#29）。命令の文字を見て止める hook から import して使う。
ファイルに書く文・コメントの文・検索語・コミットの説明の中の例文を、実行される命令と取り違えないため。
言い切れないとき（知らない命令が混じる・引用符が入り組む）は、全体をそのまま返す。見逃すより、止めるほうに倒す。
PowerShell は引用の決まりが違うので、ここを通さず全体を見る。
"""
import re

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
        tail = line[m.end():] if m else ""  # かっこが次の行へ続くなら、どこまでが中身かを言い切れない
        sub = pre.rfind('"$(')
        odd = pre.count("'") % 2 or (pre[:sub] + pre[sub + 1:] if sub >= 0 else pre).count('"') % 2
        if not m or last.get(m.group(2), -1) < i or odd or re.search(r"[#\\]", pre) or line.endswith("\\") or tail.count("(") > tail.count(")"):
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


def git_text(words: list) -> str:
    """git の語の並びから、サブコマンドまでを返す（コミットの説明などを伏せる）。"""
    return " ".join(words[:4] if words[1:2] == ["-C"] else words[:2])


def inner_known(word: str) -> bool:
    """語の中の $( ) や ` ` で走る命令が、すべて知っている命令か。引用符を見ずに粗く分けるので、迷えば False になる。"""
    inner = re.split(r"\$\(|`", word, maxsplit=1)[1]
    return all(known(x.replace('"', " ").split()) for x in re.split(r"\$\(|[`()|;&\n]", re.sub(r"\d?>&\d", " ", inner)))


def split_known(cmd: str):
    """ヒアドキュメントの中身を外し、命令ごとの語の並びにする。知らない命令が混じる・引用符を言い切れないときは None。"""
    text = drop_heredocs(cmd)
    segs = None if "((" in text else split_shell(text)  # (( )) の中は引用符の決まりが違う
    if segs is None or not all(known(w) for w in segs):
        return None
    # 外した中身が台本なら、"$( )" の中でも後から走らせられる（"$(cat > x.sh <<EOF … ; bash x.sh)"）
    if text != cmd and not all(inner_known(x) for words in segs for x in words if runs_inside(x)):
        return None
    return segs


def without_heredocs(cmd: str) -> str:
    """ファイルなどに書くだけのヒアドキュメントの中身を外した全体。
    知らない命令が1つでも混じれば（書いた台本を後で走らせる bash x.sh など）、外さずに返す。"""
    return cmd if split_known(cmd) is None else drop_heredocs(cmd)


def commands(cmd: str) -> list:
    """実行される命令を (判定に使う文字列, 元の文字列) で返す。判定に使うほうは、書かれているだけの文を伏せてある。
    言い切れないとき（知らない命令・閉じない引用符）は全体をそのまま返す。"""
    segs = split_known(cmd)
    if segs is None:
        return [(cmd, cmd)]
    out = []
    for words in segs:
        w = strip_head(words)
        if w and w[0] == "gh":
            out.append((gh_text(w), " ".join(w)))
            words = words[:len(words) - len(w)]
        elif w and w[0] == "git":
            out.append((git_text(w), " ".join(w)))
        out.extend((x, x) for x in words if runs_inside(x))
    return out


def executed(cmd: str) -> list:
    """判定に使う文字列だけを、命令ごとに返す。"""
    return [seen for seen, _ in commands(cmd)]
