"""依頼者へ質問（AskUserQuestion）を出す直前に、ゲートの証跡が無ければ止める（PreToolUse・deny）。
毎回例外なく行うことは、文の決まりでなく hook にする。

止める条件（どれか1つ）:
1. 証跡のファイル ~/.claude/gates/<session_id>.md が無い
2. 必須の見出し（対象・クリティカルシンキング・前提を疑う・ベストプラクティス・相手目線・重複・既存）が無いか空
3. ベストプラクティスの節に出典の URL も「該当なし」も無い
4. 証跡が、前に質問を出した時より古い
5. 質問文に「跡：」が無い
6. （推奨）の選択肢の説明に「理由：」が無い
7. このターンの本文に「結論」「理由」「案」「【ゲート】」のどれかが無い（本文が記録に1つも無いときは止めない。
   記録は遅れて書かれることがあるので、足りないときは約4秒まで読み直してから止める）
8. 前の質問のあとにプロンプトのファイルに触った（~/.claude/gates/<session_id>.prompt-edit を、リポジトリの hook が書く）
   のに、証跡に「精査」の節が無いか、範囲・重複・理由の語が無い
抜け：語があるかだけを見る。中身の正しさは見ない。
置き場所は ~/.claude/gates（リポジトリの hook と共有するので、プラグインの中には置かない）。
"""
import json
import os
import re
import sys
import time

GATES = os.path.join(os.path.expanduser("~"), ".claude", "gates")
REQUIRED = ["対象", "クリティカルシンキング", "前提を疑う", "ベストプラクティス", "相手目線", "重複・既存"]

REMINDER = (
    "依頼者に質問を出す直前（証跡は確認済み）。論理的に答えが導き出せる問いなら聞かずに決めて進める。"
    "ダイアログは改行が出ず、preview はスマホで見えず、リンクも開けない。質問文は1行の問いと「跡：」の要点。選択肢の説明は1行で、選ぶと何が変わるかを数字で書く。"
    "（推奨）の説明には「理由：」で、事実→だから→この案、を論理的に書く。"
)

TEMPLATE = (
    "~/.claude/gates/{sid}.md を次の形で書いてから（または書き直してから）聞き直す。中身は判断の材料のページにも載せる。\n"
    "## 対象\n（この質問に先立つ作業・決めること）\n"
    "## クリティカルシンキング\n（本当に要るか／AIを呼ばず確かめられることは全部確かめたか／主張・数字・前提を原本で裏取りしたか（ファイル:行・ログ・出力の引用）／前と同じ種類の誤りを繰り返していないか）\n"
    "## 前提を疑う\n（issue の記述・過去の決定・既存の作り・自分の直前の結論が、今回の範囲で成り立つか）\n"
    "## ベストプラクティス\n（タスク・検討に当たる分野を挙げ、道具の公式だけで済ませない。決めごとごとに：定石の原文の引用と URL → どう沿わせたか。沿っていない所は理由）\n"
    "## 相手目線\n（受け手は誰か。その立場で直した点：前提なしで分かるか・追加で調べずに決められるか・負担）\n"
    "## 重複・既存\n（探した範囲と結果：issue・過去の決定と不採用案・文書・コード）\n"
)


def sections(text: str) -> dict:
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^#{1,3}\s+(.+?)\s*$", line)
        if m:
            cur = m.group(1)
            out.setdefault(cur, [])
            continue
        if cur is not None and line.strip():
            out[cur].append(line)
    return out


BODY_WORDS = ["結論", "理由", "案", "【ゲート】"]
PE_WORDS = ["範囲", "重複", "理由"]
READ_RETRIES = 8  # 記録の遅れを待つ回数（合計 約4秒。hook の timeout は10秒）
READ_WAIT = 0.5


def turn_text(path):
    """最後の本物の発言（依頼者・他セッション・通知. origin.kind がある user）から後の、Claude の本文を連ねる.
    読めないときは None（hook の不具合で質問を塞がない）."""
    if not path or not os.path.exists(path):
        return None
    try:
        entries = []
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if o.get("type") in ("user", "assistant"):
                    entries.append(o)
        start = 0
        for i in range(len(entries) - 1, -1, -1):
            if entries[i]["type"] == "user" and (entries[i].get("origin") or {}).get("kind"):
                start = i
                break
        out = []
        for o in entries[start:]:
            if o["type"] != "assistant":
                continue
            c = (o.get("message") or {}).get("content")
            for b in c if isinstance(c, list) else []:
                if isinstance(b, dict) and b.get("type") == "text":
                    out.append(b.get("text", ""))
        if not out:
            return None
        return "\n".join(out)
    except Exception:  # noqa: BLE001
        return None


def log(sid: str, msg: str) -> None:
    """判定を残す（止まった理由を後から追えるようにする）. 失敗しても止めない."""
    try:
        with open(os.path.join(GATES, sid + ".ask-log"), "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg + "\n")
    except Exception:  # noqa: BLE001
        pass


def deny(reason: str) -> int:
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                  "permissionDecisionReason": reason}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


def main() -> int:
    data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    sid = re.sub(r"[^A-Za-z0-9_-]", "_", str(data.get("session_id") or "unknown"))
    path = os.path.join(GATES, sid + ".md")
    last_path = os.path.join(GATES, sid + ".last-ask")
    how = TEMPLATE.format(sid=sid)

    if not os.path.exists(path):
        return deny("ゲートの証跡が無いので、質問を止めた。\n" + how)
    text = open(path, encoding="utf-8").read()
    secs = {}
    for name, lines in sections(text).items():
        for req in REQUIRED:
            if req in name:
                secs.setdefault(req, []).extend(lines)
    missing = [r for r in REQUIRED if not secs.get(r)]
    if missing:
        return deny("ゲートの証跡に、中身のある節が足りない：" + "・".join(missing) + "\n" + how)
    if not any(re.search(r"https?://|該当なし", l) for l in secs["ベストプラクティス"]):
        return deny("ゲートの証跡のベストプラクティスの節に、出典の URL も「該当なし」も無い（定石の原文と URL で沿わせ方を書く）。\n" + how)
    if os.path.exists(last_path):
        try:
            last = float(open(last_path, encoding="utf-8").read().strip() or "0")
        except ValueError:
            last = 0.0
        if os.path.getmtime(path) <= last:
            return deny("ゲートの証跡が、前の質問のときのまま（前の質問のあとに書き直していない）。"
                        "今回の質問に先立つ作業について通し直し、証跡とページを更新してから聞く。\n" + how)
    pe_path = os.path.join(GATES, sid + ".prompt-edit")
    if os.path.exists(pe_path):
        try:
            edited = float(open(pe_path, encoding="utf-8").read().strip() or "0")
        except ValueError:
            edited = 0.0
        last = 0.0
        if os.path.exists(last_path):
            try:
                last = float(open(last_path, encoding="utf-8").read().strip() or "0")
            except ValueError:
                last = 0.0
        if edited > last:
            review = [l for n, ls in sections(text).items() if "精査" in n for l in ls]
            lack_pe = [w for w in PE_WORDS if not any(w in l for l in review)]
            if not review or lack_pe:
                log(sid, "prompt-edit 精査なし lack=%s" % ",".join(lack_pe or ["節"]))
                return deny("プロンプトを直したあとの質問なのに、証跡に「## 精査」の節（" + "・".join(PE_WORDS) + " の判定）が無い。"
                            "変えた文を1文ずつ通し（理由・肯定形・範囲・"
                            "起きた失敗だけ・1文1要素・用語）、system・指示文・確かめの文と意味が重ならないかを確かめ、"
                            "結果を証跡の「## 精査」と issue に書いてから聞く（順番は ①精査→②レビュー→③AIを呼ばない確認→④測定）。")
    # 本文は、ダイアログが閉じた後で transcript に書き込まれる。ここでは読めないので、止めずに記録だけ残す（docstring の 7）
    body = turn_text(data.get("transcript_path"))
    lack = [w for w in BODY_WORDS if w not in body] if body is not None else []
    # 本文の記録は、質問の呼び出しより遅れて書かれることがある。語が足りないときは、止める前に読み直す
    for _ in range(READ_RETRIES if lack else 0):
        time.sleep(READ_WAIT)
        body = turn_text(data.get("transcript_path"))
        lack = [w for w in BODY_WORDS if w not in body] if body is not None else []
        if not lack:
            break
    # 質問の呼び出しと同じ発言に書いた本文は、記録に残らない（2026-12-19 確認：ツールを呼ぶ発言の本文ブロックは、その発言の間は
    # transcript に出ない）。本文が見えないことで質問を止めないよう、質問の中身（質問文・選択肢）にある語は数える。
    # 「結論」は最終返答の形（stop hook）、「【ゲート】」は上で確かめた証跡の節が持つので、ここでは本文に求めない
    if lack:
        dialog = json.dumps((data.get("tool_input") or {}).get("questions") or [], ensure_ascii=False)
        lack = [w for w in lack if w not in dialog and w not in ("結論", "【ゲート】")]
    log(sid, "tool_use=%s body=%s lack=%s" % (data.get("tool_use_id"), "読めない" if body is None else "%d字" % len(body),
                                             ",".join(lack) or "-"))
    if body is not None:
        if lack:
            return deny("ダイアログの前の本文か質問の中に、" + "・".join(lack) + " が無い（ツールを呼ぶ同じ発言の本文は記録に出ないので、質問文か選択肢の説明に書けば足りる）。本文に ①結論 ②理由（事実→だから→この案）"
                        "③具体案と比較（表）④【ゲート】の4行（裏取り・前提・問い直し／定石＋URL／相手目線／重複・既存）を書いてから聞く。")
    questions = [q for q in ((data.get("tool_input") or {}).get("questions") or []) if isinstance(q, dict)]
    for q in questions:
        if "跡：" not in str(q.get("question", "")):
            return deny("質問文に、ゲートの跡の要点（「跡：」に続けて、確かめた事実・数字と定石を1〜2文）が無い。"
                        "ダイアログからリンクは開けないので、判断に要る跡は質問文の中に書く。")
        for o in q.get("options") or []:
            if isinstance(o, dict) and "推奨" in str(o.get("label", "")) and "理由：" not in str(o.get("description", "")):
                return deny("（推奨）の選択肢の説明に、理由が無い。説明に「理由：」と書き、事実（数字）→ だから → この案、"
                            "の順で論理的に書く（他の案に比べて何が良いか）。")

    os.makedirs(GATES, exist_ok=True)
    with open(last_path, "w", encoding="utf-8") as f:
        f.write(str(time.time()))
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": REMINDER}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
