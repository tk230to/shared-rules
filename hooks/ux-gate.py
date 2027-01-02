"""画面などを直したのに、直した後の ux-check が「判定：通す」でないままマージするのを止める（PreToolUse。gh pr merge と、gh api でのマージ）。

見るのはマージの前だけ。会話全体で、最後に画面を直した後の ux-check を見る。
2回目も差し戻しのときは、残った指摘を見た依頼者が、そのマージを明示して承認した後にだけ、Claude が命令の末尾に印（# ux-approved）を付ける。
印は Claude の自己申告で、承認があったことの証明ではない。依頼者の返事から承認を推し量る処理は置かない（関係の無い返事で通るため。2027-01-02 GPT のレビュー）。
残す理由：公開の直前に、正しい項目に誤った警告が出る不具合を見つけた実績がある（2026-12-31 の集計、#38）。
返答と質問では、点検役を呼んだかを見ない（2027-01-02、#38 群4）。
抜け：画面かどうかはファイルの場所で見分ける。GitHub の道具（MCP）や画面でのマージは見ない。hook の不具合では止めない。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shell_cmds import executed

SKILL = "ux-check"
APPROVED = re.compile(r"\s#\s*ux-approved\s*\Z")  # 命令の末尾だけ。文の中に書いただけでは通さない
MERGE = re.compile(r"(^|[;&|\n]\s*)gh (pr merge\b|api\b(?=[^\n]*pulls/[^/\s]+/merge\b)(?=[^\n]*(-X|--method)[ =]?PUT\b))")

# 利用者が見るもの・事業の文書
UI_PATH = re.compile(
    r"\.(tsx|jsx|vue|svelte|html|css|scss)\b"
    r"|[/\\](components|app|pages|lp|views|screens|routes|renderer|const|constants|locales?|i18n|messages|strings|templates)[/\\][^\s\"']*\.(ts|js|py|json)\b"
    r"|docs[/\\](product|sales|marketing)[/\\]",
    re.I,
)
IGNORE_PATH = re.compile(r"scratchpad|[/\\]\.claude[/\\]|zz-preview|[/\\]gates[/\\]", re.I)
TEST_PATH = re.compile(r"\.(test|spec)\.\w+$", re.I)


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


def scan(entries):
    """(最後に画面などを直した位置, 最後に ux-check を呼んだ位置, その結果の文)."""
    edit_at = check_at = -1
    check_id, result = None, ""
    n = 0
    for o in entries:
        for b in blocks(o):
            n += 1
            t = b.get("type")
            if t == "tool_use":
                name, inp = b.get("name", ""), b.get("input") or {}
                if name in ("Write", "Edit", "NotebookEdit"):
                    p = str(inp.get("file_path", ""))
                    if UI_PATH.search(p) and not IGNORE_PATH.search(p):
                        edit_at = n
                elif name in ("Bash", "PowerShell"):
                    # コミットは中身を変えないので数えない（点検した版をそのままコミットしても止めない）。
                    # 直したと数えるのは、画面のファイルへの書き出しか、画面のパスを渡してスクリプトを走らせたとき。
                    # テスト・lint・型の確認は読むだけなので数えない
                    if is_ui_edit(strip_text(str(inp.get("command", "")))):
                        edit_at = n
                elif name == "Skill" and str(inp.get("skill", "")).split(":")[-1] == SKILL:
                    check_at, check_id, result = n, b.get("id"), ""
            elif t == "tool_result" and check_id and b.get("tool_use_id") == check_id:
                c = b.get("content")
                result += c if isinstance(c, str) else " ".join(str(x.get("text", "")) for x in c or [] if isinstance(x, dict))
            elif t == "text" and check_id and o["type"] == "user" and "判定：" in b.get("text", ""):
                result += b.get("text", "")  # 裏で走った skill の結果は、後から発言の形で届く
    return edit_at, check_at, result


def passed(result):
    marks = re.findall(r"判定\s*[：:]\s*(通す|差し戻す)", result)
    return bool(marks) and marks[-1] == "通す"


REASON = (
    "画面などを直しているのに、直した後の ux-check が「判定：通す」でないのでマージできない。"
    "Skill ツールで skill「ux-check」を呼ぶ（args：対象の画面・差分の場所、誰がどんな困りごとを解消するために使うか、関係する文書や記録）。"
    "差し戻しなら直し、args に「再点検」、前回結果（×と根拠・未確認点）、修正後の実物、変更箇所を渡して1回だけ呼び直す。"
    "2回目も差し戻しなら、残った指摘と直す案を依頼者に見せ、そのままマージしてよいかを聞く。依頼者が、残った指摘を見たうえで、いまの版のこのマージを明示して承認したときだけ、命令の末尾に `# ux-approved` を付けて再実行する。ほかの話への返事や、指摘を見せる前の返事は承認に数えない。承認の後に画面を直したら、直した物を見せて承認を取り直す。"
)


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    tool, cmd = data.get("tool_name"), str((data.get("tool_input") or {}).get("command", ""))
    if data.get("hook_event_name") != "PreToolUse" or tool not in ("Bash", "PowerShell"):
        return
    # 実行される命令だけを見る（書いただけの例文では止めない。#29）
    if not MERGE.search(cmd if tool == "PowerShell" else "\n".join(executed(re.sub(r"\\\n", " ", cmd)))):
        return
    if APPROVED.search(cmd):
        return
    edit_at, check_at, result = scan(load(data["transcript_path"]))
    if edit_at >= 0 and not (check_at > edit_at and passed(result)):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": REASON}}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("ux-gate: %s" % e, file=sys.stderr)
