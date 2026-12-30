"""事業・UI/UX を考える・直すのに、利用者の困りごとに照らすチェック（skill ux-check）を通していなければ止める。

3か所で見る。対象は依頼者の最後の発言より後。マージの前の確認だけは会話全体。
- Stop：画面などのファイルを直した、または返答に事業・UI/UX の勧めや判断があるのに、ux-check を呼んでいない／
  返答に「【利用者】」の行が無い
- PreToolUse(AskUserQuestion)：事業・UI/UX の質問なのに ux-check を呼んでいない
- PreToolUse(Bash|PowerShell)：gh pr merge で、画面などを直しているのに、直した後の ux-check が「判定：通す」でない
抜け：事業・UI/UX かどうかは語とファイルの場所で見分ける（言い換えは Stop の照合役が中身で見る）。
送る文は、ask-check のまとめ点検（結果に「まとめて点検：」の行）を ux-check の代わりと数える（#5）。
Stop で止めるのは1回の発言につき2回まで（2回で通らなければ依頼者のレビューに回す。#5）。hook の不具合では止めない。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shell_cmds import executed

SKILL = "ux-check"
STATE = os.environ.get("UX_GATE_STATE") or os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".claude", "hooks"), "state")

# 利用者が見るもの・事業の文書
UI_PATH = re.compile(
    r"\.(tsx|jsx|vue|svelte|html|css|scss)\b"
    r"|[/\\](components|app|pages|lp|views|screens|routes|renderer|const|constants|locales?|i18n|messages|strings|templates)[/\\][^\s\"']*\.(ts|js|py|json)\b"
    r"|docs[/\\](product|sales|marketing)[/\\]",
    re.I,
)
IGNORE_PATH = re.compile(r"scratchpad|[/\\]\.claude[/\\]|zz-preview|[/\\]gates[/\\]", re.I)
CONFIRMED = re.compile(r"^確認済み[：:].*利用者")
TEST_PATH = re.compile(r"\.(test|spec)\.\w+$", re.I)
MERGED = "まとめて点検"  # ask-check が送る文を読み手・困りごとまでまとめて見た印
JUDGE = re.compile(r"推奨|勧め|おすすめ|提案|べきです|のがよい|ほうがよい|方がよい|と考えます|決めたこと|案[A-CＡ-Ｃ]")
DOMAIN = re.compile(r"画面|UI|UX|お客|顧客|事業|料金|価格|値段|LP|文面|投稿|導線|営業|施策")  # 一般語（利用者・プラン・機能・一覧など）は外す。言い換えは Stop の照合役が中身で見る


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


def strip_text(cmd):
    """コマンドから、ヒアドキュメント・here-string・-m のメッセージなどの文の部分を外す（中の語をコマンドと見ないため）。"""
    cmd = re.sub(r"""<<-?\s*['"]?(\w+)['"]?.*?^\s*\1\s*$""", " ", cmd, flags=re.S | re.M)
    cmd = re.sub(r"""@['"].*?^['"]@""", " ", cmd, flags=re.S | re.M)
    return re.sub(r"""(-m|--message|--body|--title)\s+("[^"]*"|'[^']*')""", " ", cmd)


def ui_paths(text):
    return [m.group(0) for m in re.finditer(r"[^\s\"'<>|;&()]+", text)
            if UI_PATH.search(m.group(0)) and not IGNORE_PATH.search(m.group(0)) and not TEST_PATH.search(m.group(0))]


def is_ui_edit(cmd):
    """画面のファイルを書き換えうるコマンドか。"""
    # 書き出す先が画面のファイル
    for m in re.finditer(r"(?:Out-File|Set-Content|Add-Content)\s+(?:-\w+\s+)*([^\s;|&]+)|>>?\s*([^\s;|&]+)", cmd):
        if ui_paths(m.group(1) or m.group(2) or ""):
            return True
    if not ui_paths(cmd):
        return False
    if re.search(r"\.write\(|sed -i|--write\b|--fix\b", cmd):
        return True
    # 複写・移動・git での戻し・当て（コミットを数えない代わりに、ここで拾う）
    for part in re.split(r"&&|\|\||[;\n]", cmd):
        if re.search(r"(^|[\s(|])(cp|mv|tee|Copy-Item|Move-Item|cpi|mi)\s"
                     r"|\bgit\s+(-C\s+\S+\s+)?(checkout|restore|apply|stash\s+pop|stash\s+apply|cherry-pick|merge|rebase|reset|pull)\b",
                     part) and ui_paths(part):
            return True
    # 画面のパスを渡したスクリプト（テスト・lint・型の確認は読むだけ）
    for part in re.split(r"&&|\|\||[;|\n]", cmd):
        if (re.search(r"(^|[\s(])(python3?|py|node|npx|perl|ruby)\s", part) and ui_paths(part)
                and not re.search(r"\b(vitest|jest|eslint|tsc|vue-tsc|playwright|prettier --check)\b", part)):
            return True
    return False


def blocks(o):
    c = (o.get("message") or {}).get("content")
    if isinstance(c, list):
        return [b for b in c if isinstance(b, dict)]
    return [{"type": "text", "text": str(c or "")}]


def since_human(entries):
    for i in range(len(entries) - 1, -1, -1):
        if entries[i]["type"] == "user" and (entries[i].get("origin") or {}).get("kind") == "human":
            return entries[i:], entries[i].get("uuid")
    return entries, None


def scan(span):
    """(最後に画面などを直した位置, 最後に ux-check を呼んだ位置, その結果の文)."""
    edit_at = check_at = ask_at = -1
    check_id, result, ask_id, ask_result = None, "", None, ""
    n = 0
    for o in span:
        for b in blocks(o):
            n += 1
            t = b.get("type")
            if t == "tool_use":
                name, inp = b.get("name", ""), b.get("input") or {}
                if name == "Skill" and str(inp.get("skill", "")).split(":")[-1] == "ask-check":
                    ask_at, ask_id, ask_result = n, b.get("id"), ""
                if name in ("Write", "Edit", "NotebookEdit"):
                    p = str(inp.get("file_path", ""))
                    if UI_PATH.search(p) and not IGNORE_PATH.search(p):
                        edit_at = n
                elif name in ("Bash", "PowerShell"):
                    cmd = strip_text(str(inp.get("command", "")))
                    # コミットは中身を変えないので数えない（点検した版をそのままコミットしても止めない）。
                    # 直したと数えるのは、画面のファイルへの書き出しか、画面のパスを渡してスクリプトを走らせたとき。
                    # テスト・lint・型の確認は読むだけなので数えない
                    if is_ui_edit(cmd):
                        edit_at = n
                elif name == "Skill" and str(inp.get("skill", "")).split(":")[-1] == SKILL:
                    check_at, check_id, result = n, b.get("id"), ""
            elif t == "tool_result" and b.get("tool_use_id") in (check_id, ask_id):
                c = b.get("content")
                c = c if isinstance(c, str) else " ".join(str(x.get("text", "")) for x in c or [] if isinstance(x, dict))
                if b.get("tool_use_id") == check_id:
                    result += c
                else:
                    ask_result += c
            elif t == "text" and o["type"] == "user" and "判定：" in b.get("text", ""):
                # 裏で走った skill の結果は、後から発言の形で届く（後に呼んだ方の結果とみなす）
                if ask_id and ask_at > check_at:
                    ask_result += b.get("text", "")
                elif check_id:
                    result += b.get("text", "")
    if ask_at > check_at and MERGED in ask_result:
        return edit_at, ask_at, ask_result
    return edit_at, check_at, result


def checks(span, after=-1):
    """直した位置より後に check を呼んだ回数（記録で数える。返答の文面は見ない。直す前の呼び出しは数えない）。"""
    n = hits = 0
    for o in span:
        for b in blocks(o):
            n += 1
            if (n > after and b.get("type") == "tool_use" and b.get("name") == "Skill"
                    and str((b.get("input") or {}).get("skill", "")).split(":")[-1] == SKILL):
                hits += 1
    return hits


def passed(result):
    marks = re.findall(r"判定\s*[：:]\s*(通す|差し戻す)", result)
    return bool(marks) and marks[-1] == "通す"


def topic(text):
    text = text.split("【ゲート】")[0]
    # 「確認済み：ゲート・利用者確認 通した」の行は、確認を通した印なので語の判定に使わない
    text = "\n".join(x for x in text.splitlines() if not CONFIRMED.match(x.strip()))
    return bool(JUDGE.search(text) and DOMAIN.search(text))


HOW = (
    "Skill ツールで skill「ux-check」を呼ぶ（args：対象の案・画面・差分の場所、誰がどんな困りごとを解消するために使うか、関係する文書や記録）。"
    "差し戻しなら、args に「再点検」、前回結果（×と根拠・未確認点）、修正後の実物、変更箇所を渡して1回だけ呼び直す。2回目も差し戻しなら残った指摘を依頼者のレビューに回す。結果を受けてから出す。返答に確認済みの行は書かない（通った記録は ux-check の結果に残る）。依頼者が中身を見たいと言ったときだけ「【利用者】誰の・どんな困りごと／解消できるか／判定」を書く。"
)


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    event = data.get("hook_event_name")
    tool, inp = data.get("tool_name"), data.get("tool_input") or {}
    if event == "PreToolUse":
        if tool in ("Bash", "PowerShell"):
            # 実行される命令だけを見る（書いただけの例文では止めない。#29）
            cmd = str(inp.get("command", ""))
            if not re.search(r"(^|[;&|\n]\s*)gh pr merge\b", cmd if tool == "PowerShell" else "\n".join(executed(cmd))):
                return
        elif tool != "AskUserQuestion":
            return
    entries = load(data["transcript_path"])
    span, key = since_human(entries)
    # マージは会話全体を見る（前の発言で直した画面を、次の発言でマージしても止める）
    edit_at, check_at, result = scan(entries if event == "PreToolUse" and tool != "AskUserQuestion" else span)
    if event == "PreToolUse":
        if tool == "AskUserQuestion":
            text = json.dumps(inp, ensure_ascii=False)
            if DOMAIN.search(text) and check_at < 0:
                deny("事業・UI/UX の質問の前に、利用者ニーズとユースケースのチェックが要る。" + HOW)
        elif edit_at >= 0 and not (check_at > edit_at and passed(result)):
            deny("画面などを直しているのに、直した後の ux-check が「判定：通す」でないのでマージできない。"
                 "差し戻しなら直してから呼び直す。" + HOW)
        return
    reply = data.get("last_assistant_message") or ""
    if not (edit_at >= 0 or topic(reply)):
        return
    if data.get("background_tasks"):
        return  # 裏の作業（チェック自体を含む）の途中経過は止めない
    bad = []
    if check_at < 0:
        bad.append("ux-check を呼んでいない")
    elif edit_at > check_at:
        bad.append("直した後に ux-check を呼び直していない")
    handed = check_at > edit_at and not passed(result) and checks(span, edit_at) >= 2  # 2回呼んで通らず：依頼者のレビューに回す
    if handed:
        return
    line = next((x for x in reply.splitlines() if "【利用者】" in x), "")
    if line and "困" not in line:  # 確認の行は要らない（記録で判定）。【利用者】の行を書くなら困りごとを書く
        bad.append("「【利用者】」の行に、どんな困りごとかが無い")
    if not bad:
        return
    counter = os.path.join(STATE, "ux-gate-" + re.sub(r"[^\w-]", "", "%s-%s" % (data.get("session_id"), key)))
    count = 0
    if os.path.exists(counter):
        with open(counter) as fh:
            count = int(fh.read() or 0)
    if count >= 2:
        print(json.dumps({"systemMessage": "利用者のチェックが2回通らないまま返答が出ました（残りは依頼者のレビューへ）：" + "、".join(bad)}))
        return
    os.makedirs(STATE, exist_ok=True)
    with open(counter, "w") as fh:
        fh.write(str(count + 1))
    print(json.dumps({"decision": "block", "reason": "利用者ニーズとユースケースのチェックが足りない：%s。%s" % ("、".join(bad), HOW)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("ux-gate: %s" % e, file=sys.stderr)
