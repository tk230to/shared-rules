"""共通の決まり（rules/common.md）を、セッションの始めに文脈へ差し込む（SessionStart）。
プラグインの CLAUDE.md は読まれないので、全体用 CLAUDE.md から @ で読めない環境（クラウドなど）の代わりにする。
全体用 CLAUDE.md が既に common.md を @ で読んでいる PC では、二重になるので何もしない。
読めない・失敗したときは何も出さない（セッションを止めない）。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RULES = os.path.join(os.path.dirname(HERE), "rules", "common.md")
HOME = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def already_imported():
    try:
        with open(os.path.join(HOME, "CLAUDE.md"), encoding="utf-8", errors="ignore") as fh:
            return any(l.lstrip().startswith("@") and "rules/common.md" in l.replace("\\", "/") for l in fh)
    except OSError:
        return False


def main():
    if already_imported() or os.path.exists(os.path.join(HOME, "cloud-rules.py")):
        return 0
    try:
        with open(RULES, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return 0
    out = {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                  "additionalContext": "【共通の決まり（プラグイン common が差し込んだ。全体用 CLAUDE.md から読んでいない環境用）】\n" + text}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
