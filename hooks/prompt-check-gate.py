"""AI に渡す文（プロンプト・skill・決まり）を作ったら、1文ずつの点検（skill prompt-check）を通すまで、依頼者にレビューを頼めないようにする。

2026-12-20 依頼者「1文ずつベストプラクティスチェックしないと私にレビュー依頼出せないようにして。毎回チェックされなくて困ってる」。
2か所で見る。
- PreToolUse(AskUserQuestion)：依頼者に聞く前
- Stop：依頼者にレビュー・確認を頼んだ返答。返答は表示された後なので、差し戻して点検させることしかできない
止めるのは次のどちらか。
  a. このセッションで書いた AI 向けの文のファイルに、書いた後の点検が通っていないものがあり、依頼がそれに関係する
     （ファイル名かプロンプトの話が出る。Stop は、依頼者の最後の発言より後に書いた場合も）
  b. 依頼がプロンプト・指示文の下書きの話で、直近2回の依頼者の発言より後に通った点検が無い
通ったと数えるのは、skill prompt-check の呼び出しの結果で、args か「点検したファイル」の行にそのファイル（親フォルダ名まで）があるものだけ。
抜け：サブエージェントが書いたファイル、git apply・cp・mv で差し替えたファイル、AI 向けと分からない名前で一覧にも無いファイル、
/clear より前に書いたファイル、英語だけの指示文、対象の語もファイル名も出さない依頼。
依頼者が /common:prompt-check と打った点検や、サブエージェントに読ませた点検は数えない（skill の呼び出しだけを数える）。
同じ発言の中で同じ対象を2回点検し、最後が「再点検」なら、判定によらず止めない（チェック役は2回まで＝共通の決まり7節。残った×は依頼者に見せて決めてもらう）。
止めるのは1回の発言につき Stop・PreToolUse それぞれ3回まで。hook の不具合では止めない。
公式：https://code.claude.com/docs/en/hooks
"""
import json
import os
import re
import subprocess
import sys

SKILL = "prompt-check"
RECHECK = re.compile(r"\s*[「【]?再点検")  # 2回目の args の書き出し
LIMIT = 2  # 1つの対象への点検の上限（共通の決まり7節）
STATE = os.environ.get("PROMPT_CHECK_STATE") or os.path.join(
    os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")

# AI に渡す文が入るファイル（どのリポジトリでも）。作業の記録・メモ・点検の跡は除く
# 試験用の置き場は scratchpad と pc-sim-<番号>（作業用フォルダの CLAUDE.md は読み込まれないので、PC の模擬に使う）だけ。
# そこから本物の場所へ写す・移すときは、写す先のファイルとして prompt-check を通す（cp・mv は上の抜けのとおり、この hook では見えない）
AI_PATH = re.compile(
    r"(prompt|プロンプト|指示文)[^/]*\.(md|txt|py|ts|js|json|java)$"
    r"|(^|/)(SKILL|CLAUDE|AGENTS)\.md$"
    r"|(^|/)(agents|skills|prompts|commands)/.+\.(md|txt)$"
    r"|(^|/)rules/[^/]+\.md$"
    r"|(^|/)reminder\.txt$"
    r"|(^|/)hooks/hooks\.json$", re.I)
EXCLUDE = re.compile(r"(^|/)(gates|memory|scratchpad|node_modules|prompt-audit|scripts|tests|pc-sim-(?:\d+|\$\$))/|(^|/)MEMORY\.md$|(^|/)hooks/[^/]+\.py$|(^|/)prompt-files\.txt$", re.I)
JP = re.compile(r"[ぁ-んァ-ヶ一-龥]")
# シェルでの書き込み先（読むだけのコマンドにファイル名が出ても数えない）
SHELL_TARGET = re.compile(r"(?:(?<![0-9&=-])>>?|\btee(?:\s+-a)?|Set-Content|Out-File|Add-Content)\s*(?:-(?:Path|LiteralPath|FilePath)\s+)?[\"']?([^\s\"'<>|;&()]+)")
SED_I = re.compile(r"\bsed\s+-i[^;&|\n]*")
TOKEN = re.compile(r"[^\s\"'<>|;&()=,]+")
# 依頼者にレビュー・確認・承認を頼んでいる言い方
REQUEST = re.compile(
    r"レビュー(待ち|して|を(お願い|依頼)|お願い|ください|をください)|(確認|承認)(待ち|(して|を)?(ください|お願い))"
    r"|見て(ください|もらえ|いただけ)|これで(よい|良い|いい|よろしい)|(よい|良い|いい|よろしい)ですか|問題(が)?なければ|OK ?なら|直す所があれば")
# プロンプトの下書きの話（「プロンプトキャッシュ」のような別の話は入れない）
TOPIC = re.compile(r"プロンプト(?!キャッシュ)|指示文|system ?prompt|AI ?に渡す", re.I)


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


def listed_files(path, cwd, cache):
    """.claude/prompt-files.txt の include。書いたファイルの場所から上へ探し、無ければ origin/master の版を読む。"""
    start = os.path.dirname(os.path.abspath(path)) if os.path.isabs(path) else os.path.abspath(cwd or ".")
    if start in cache:
        return cache[start]
    d, text = start, ""
    while True:
        p = os.path.join(d, ".claude", "prompt-files.txt")
        if os.path.exists(p):
            with open(p, encoding="utf-8", errors="ignore") as fh:
                text = fh.read()
            break
        if os.path.exists(os.path.join(d, ".git")):
            r = subprocess.run(["git", "-C", d, "show", "origin/master:.claude/prompt-files.txt"],
                               capture_output=True, timeout=5)
            text = r.stdout.decode("utf-8", "ignore") if r.returncode == 0 else ""
            break
        up = os.path.dirname(d)
        if up == d:
            break
        d = up
    cache[start] = [ln.split()[1] for ln in text.splitlines() if ln.startswith("include ") and len(ln.split()) > 1]
    return cache[start]


def is_ai_file(path, cwd, cache):
    p = str(path).replace("\\", "/")
    if EXCLUDE.search(p):
        return False
    if AI_PATH.search(p):
        return True
    return any(p.endswith("/" + x) for x in listed_files(str(path), cwd, cache))


HEREDOC = re.compile(r"(<<-?\s*[\"']?(\w+)[\"']?[^\n]*)\n.*?^\s*\2\s*$", re.S | re.M)
# スクリプトでの書き込み先（読むだけのファイルは数えない）
Q = r"[rRfF]{0,2}[\"']([^\"'\n]+)[\"']"
LITERAL_WRITE = re.compile(r"open\(\s*" + Q + r"\s*,\s*[\"']w|Path\(\s*" + Q + r"\s*\)\.write_text|writeFileSync\(\s*" + Q)
ANY_WRITE = re.compile(r"open\([^\n]*?,\s*[\"']w[b+]?[\"']|\.write_text\(|writeFileSync\(")
VAR_WRITE = re.compile(r"open\(\s*(\w+)\s*,\s*[\"']w|\b(\w+)\.write_text\(|writeFileSync\(\s*(\w+)")
ASSIGN = re.compile(r"\b(\w+)\s*=\s*(?:pathlib\.)?(?:Path\(\s*)?" + Q)
QUOTED_PATH = re.compile(r"[\"']([^\"'\n]+\.\w+)[\"']")


SHELL_VAR = re.compile(r"(?:^|[\s;&(])(\w+)=[\"']?([^\s\"';&|()`]+)(?=[\s\"';&|)]|$)")


def expand(text, cmd):
    """同じコマンドの中で1回だけ決めた変数を当てはめる（$S/CLAUDE.md が試験用の置き場かを見分けるため）。2回決めた変数は、どちらか言い切れないので残す。"""
    cmd = HEREDOC.sub(r"\1", cmd)
    names = re.findall(r"\b(\w+)\+?=", cmd)
    known = {n: v for n, v in SHELL_VAR.findall(cmd) if names.count(n) == 1}
    for _ in range(3):  # 変数の中の変数まで
        text = re.sub(r"\$\{?([A-Za-z_]\w*)\}?", lambda m: known.get(m.group(1), m.group(0)), text)
    return text


def script_targets(cmd):
    paths = [x for m in LITERAL_WRITE.findall(cmd) for x in m if x]
    assigned = dict(ASSIGN.findall(cmd))
    known = len(paths)
    for m in VAR_WRITE.findall(cmd):
        var = next(x for x in m if x)
        if var in assigned:
            paths.append(assigned[var])
            known += 1
    # 行き先を決められない書き込み（join・式・関数の引数）があれば、引用符で書かれたパス全部を見る
    if len(ANY_WRITE.findall(cmd)) > known:
        paths += QUOTED_PATH.findall(cmd)
    return paths


def written_ai_files(name, inp, cwd, cache):
    """その道具の呼び出しが書いた、AI 向けの文のファイル。"""
    if name in ("Write", "Edit"):
        text = str(inp.get("content", "")) + str(inp.get("new_string", "")) + str(inp.get("old_string", ""))
        path = str(inp.get("file_path", ""))
        return [path] if JP.search(text) and is_ai_file(path, cwd, cache) else []
    if name in ("Bash", "PowerShell"):
        cmd = str(inp.get("command", ""))
        if not JP.search(cmd):
            return []
        paths = SHELL_TARGET.findall(HEREDOC.sub(r"\1", cmd))  # 書き込む中身の「>」は数えない
        for seg in SED_I.findall(cmd):
            paths += TOKEN.findall(seg)
        paths += script_targets(cmd)
        return [x for x in (expand(p, cmd) for p in paths) if is_ai_file(x, cwd, cache)]
    return []


def verdict(text):
    m = re.findall(r"判定\s*[：:]\s*(通す|差し戻す)", text.replace("*", ""))
    return m[-1] if m else ""


def base(path):
    return str(path).replace("\\", "/").rsplit("/", 1)[-1]


def key(path):
    """親フォルダ名まで（別のフォルダの同じ名前を、点検済みにしない）。"""
    return "/".join(str(path).replace("\\", "/").split("/")[-2:])


def used_up(checks):
    """同じ対象の点検を上限まで使ったか。文だけの下書きは対象の名前が無いので、最後が「再点検」であることで同じ対象とみなす。"""
    return len(checks) >= LIMIT and checks[-1][1]


def target(args, listed):
    """点検の対象として挙げた文。args の対象の1文（続く箇条書きを含む）と、結果の「点検したファイル」の行。照らす先として後ろに出た名前は入れない（#38 Lv.3）。"""
    m = re.search(r"対象\s*(?:（[^）]*）\s*)?(?:は|[：:])", args)
    text = args[m.end():] if m else re.sub(r"^\s*[「【]?再点検[^。：:\n]*[。：:]?", "", args)
    m = re.match(r"\s*[^。\n]*(?:\n\s*(?:[-・*]|\d+[.)])[^\n]*)*", text)
    return (m.group(0) + "\n" + listed).replace("\\", "/")


def file_used_up(checks):
    """このファイルを対象にした点検を、上限まで使ったか。「通す」が出るか、上限の後に新しい点検を始めたら、数え直す。
    通った後の書き込みは、残った×の直しではなく、新しい変更だから。上限の後の書き込みが、×の直しか新しい変更かは見分けられない。"""
    cycle = []
    for c in checks:
        if used_up(cycle) and not c[1]:
            cycle = []
        cycle = [] if c[2] else cycle + [c]
    return used_up(cycle)


def scan(entries, cwd):
    """(未点検のファイル {パス: 書いた位置}, 通った点検の位置, 依頼者の発言の位置の列, 最後の発言より後に済んだ点検 {呼び出しの id: (対象の文, 再点検か, 通ったか)})."""
    pending, humans, passes, calls, cache, done = {}, [], [], {}, {}, {}
    n = 0

    def result(call_id, text):
        at, args = calls[call_id]
        v = verdict(text)
        # 結果の全文は読まない（重複を探した範囲に名前が出ただけで通るため）
        listed = "\n".join(ln for ln in text.splitlines() if "点検したファイル" in ln)
        seen = target(args, listed)
        if v and (not humans or at > humans[-1]):  # 前の発言で始めた点検が遅れて届いても数えない
            done[call_id] = (seen, RECHECK.match(args) is not None, v == "通す")  # 結果が2通り届いても1回と数える
        if v == "通す":
            passes.append(at)
            for path, wrote in list(pending.items()):
                if wrote < at and key(path) in seen:
                    del pending[path]

    for o in entries:
        if o["type"] == "user" and (o.get("origin") or {}).get("kind") == "human":
            humans.append(n + 1)
            done.clear()
        for b in blocks(o):
            n += 1
            t = b.get("type")
            if t == "tool_use":
                name, inp = b.get("name", ""), b.get("input") or {}
                for path in written_ai_files(name, inp, cwd, cache):
                    pending[path] = n
                if name == "Skill" and str(inp.get("skill", "")).split(":")[-1] == SKILL:
                    calls[b.get("id")] = (n, str(inp.get("args", "")))
            elif t == "tool_result" and b.get("tool_use_id") in calls:
                c = b.get("content")
                result(b["tool_use_id"], c if isinstance(c, str) else
                       " ".join(str(x.get("text", "")) for x in c or [] if isinstance(x, dict)))
            elif t == "text" and o["type"] == "user" and "<task-notification>" in b.get("text", ""):
                # 裏で走った点検の結果は、呼んだ id の付いた知らせで届く（差し戻しの文などは数えない）
                for call_id in calls:
                    if call_id and "<tool-use-id>%s</tool-use-id>" % call_id in b["text"]:
                        result(call_id, b["text"])
    return pending, passes, humans, done


HOW = (
    "Skill ツールで skill「prompt-check」を呼ぶ（args：点検する文のファイルのパス（フォルダ名から）と行、または全文。その文を読む AI は誰で、何をさせるか）。"
    "表の×を直して呼び直し、最後の行が「通す」になってから依頼する。2回点検しても残った×は、直す案を添えて依頼者に決めてもらう。"
    "点検する AI 向けの文が無いのに止まった場合は、その旨を依頼者への返答に書く。"
)


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    event = data.get("hook_event_name")
    if event == "PreToolUse" and data.get("tool_name") != "AskUserQuestion":
        return
    entries = load(data["transcript_path"])
    if event == "PreToolUse":
        said = json.dumps(data.get("tool_input") or {}, ensure_ascii=False)
    else:
        said = data.get("last_assistant_message") or ""
        if not said:
            for o in reversed(entries):
                texts = [b.get("text", "") for b in blocks(o) if b.get("type") == "text"]
                if o["type"] == "assistant" and texts:
                    said = "\n".join(texts)
                    break
        if not REQUEST.search(said):
            return
    pending, passes, humans, done = scan(entries, data.get("cwd"))
    last = humans[-1] if humans else 0
    topic = bool(TOPIC.search(said))
    related = [p for p, at in pending.items()
               if base(p) in said or topic or (event == "Stop" and at > last)]
    related = [p for p in related if not file_used_up([c for c in done.values() if key(p) in c[0]])]
    since = humans[-2] if len(humans) > 1 else 0
    draft = not pending and topic and (event == "PreToolUse" or bool(REQUEST.search(said))) and not any(x > since for x in passes) and not used_up(list(done.values()))
    if not (related or draft):
        return
    why = ("%s を直したあと、1文ずつの点検が通っていない" % "、".join(sorted({key(p) for p in related})) if related
           else "依頼の文がプロンプトや指示文の下書きの話で、1文ずつの点検が通っていない")
    reason = why + "。" + HOW
    counter = os.path.join(STATE, "prompt-check-gate-" + re.sub(r"[^\w-]", "", "%s-%s-%s" % (data.get("session_id"), last, event)))
    count = 0
    if os.path.exists(counter):
        with open(counter) as fh:
            count = int(fh.read() or 0)
    if count >= 3:
        print(json.dumps({"systemMessage": "AI に渡す文の点検を通さないまま、依頼が出ます：" + why}))
        return
    os.makedirs(STATE, exist_ok=True)
    with open(counter, "w") as fh:
        fh.write(str(count + 1))
    if event == "PreToolUse":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
        return
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("prompt-check-gate: %s" % e, file=sys.stderr)
