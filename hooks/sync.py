"""起動時に共通の clone を取り込み、ずれの原因を本人に知らせる（SessionStart）。

知らせるもの：clone の外から読まれていて更新されない／取り込みの失敗と理由／更新が入った（次のセッションか
/reload-plugins で効く）／直したのに commit・push していない／受け渡しファイル（環境変数 CLAUDE_COMMON_INBOX）の未取り込み。
何も無ければ何も出さない。起動は止めない。
"""
import json
import os
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCK_STALE = 120  # 秒。fetch と merge の時間切れ（15 秒ずつ）より十分長く


def git(*args, timeout=5):
    # GIT_OPTIONAL_LOCKS=0：見るだけの git status が index.lock を取り、別のセッションの取り込みを失敗させるのを防ぐ（12本同時で 10/672 → 0/612）
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    if "GIT_SSH_COMMAND" not in env:
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=10"
    r = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, timeout=timeout, env=env)
    return r.returncode, r.stdout.decode("utf-8", "replace").strip(), r.stderr.decode("utf-8", "replace").strip()


def cloud_message():
    """クラウドの同期コピーの版と経過（manifest.json）を日本時間で示し、待つか確かめるかを出し分ける。"""
    from datetime import datetime, timedelta, timezone
    ver, hours = "", None
    try:
        with open(os.path.join(os.path.dirname(ROOT), "manifest.json"), encoding="utf-8") as fh:
            for p in json.load(fh).get("plugins", []):
                if p.get("name") == os.path.basename(ROOT):
                    at = datetime.fromisoformat(str(p.get("updatedAt", "")).replace("Z", "+00:00"))
                    hours = (datetime.now(timezone.utc) - at).total_seconds() / 3600
                    jst = at.astimezone(timezone(timedelta(hours=9)))
                    ver = "版%s、更新 日本時間 %s、%d時間前" % (p.get("version", "?"), jst.strftime("%Y-%m-%d %H:%M"), int(hours))
    except (OSError, ValueError, TypeError):
        pass
    check = "claude.ai/plugins で同期がオンか確かめてください"
    if hours is None:
        return "共通の決まりはクラウドの同期コピーですが、更新時刻が取れませんでした。最新か分かりません。" + check
    head = "共通の決まりはクラウドの同期コピー（%s）です。この時刻より後の直しは、入っていないかもしれません。" % ver
    if hours >= 3:
        return head + "直した覚えがなければ、このまま使って構いません。直したのに効かないときは、" + check
    return head + "同期は20分以上かかることがあります。直した直後なら、しばらくあとに始めたセッションで届きます。数時間たっても届かなければ、" + check


def check_repo():
    if not os.path.exists(os.path.join(ROOT, ".git")):
        if "/plugins/synced/" in ROOT.replace("\\", "/"):
            return [cloud_message()]
        return ["共通の決まりが clone の外（%s）から読まれていて、更新されません。Claude Code を新しくして入れ直してください" % ROOT]
    out = []
    before = git("rev-parse", "HEAD")[1]
    # 同時に起動した複数のセッションが同じ clone で pull すると、FETCH_HEAD に複数の行が入り
    # 「Cannot fast-forward to multiple branches」で失敗する（2026-12-22、7〜8 セッション同時起動）。
    # ロックで 1 つずつにし、取れなければ取り込みは先に始めたセッションに任せる。
    # 取り込みは fetch と merge に分け、FETCH_HEAD ではなく追跡ブランチ（@{u}）から進める。
    lock = os.path.join(ROOT, ".git", "claude-sync.lock")
    try:
        if time.time() - os.path.getmtime(lock) > LOCK_STALE:
            os.remove(lock)  # 前のセッションが落ちて残ったロック
    except OSError:
        pass
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError:
        fd = None
    if fd is not None:
        os.close(fd)
        try:
            code, _, err = git("fetch", "-q", timeout=15)
            if not code:
                code, _, err = git("merge", "--ff-only", "-q", "@{u}", timeout=15)
            if code:
                out.append("共通の決まりの取り込みに失敗：%s" % (err.splitlines()[-1] if err else "理由不明"))
            elif git("rev-parse", "HEAD")[1] != before:
                out.append("共通の決まりが更新されました。新しいセッションか /reload-plugins で効きます")
        except subprocess.TimeoutExpired:
            out.append("共通の決まりの取り込みが15秒で終わりませんでした")
        finally:
            try:
                os.remove(lock)
            except OSError:
                pass
    if git("status", "--porcelain")[1]:
        out.append("共通の決まりに未コミットの直しがあります（他の PC に届いていません）")
    ahead = git("rev-list", "--count", "@{u}..HEAD")[1]
    if ahead not in ("", "0"):
        out.append("共通の決まりに未 push のコミットが%s件あります（他の PC に届いていません）" % ahead)
    return out


def check_inbox():
    path = os.environ.get("CLAUDE_COMMON_INBOX")
    if not path:
        return []
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        n = sum(1 for line in fh if line.startswith("- "))
    return ["受け渡しファイルに、共通へ戻す候補が%d件あります（%s）" % (n, path)] if n else []


def main():
    messages = []
    for check in (check_repo, check_inbox):
        try:
            messages += check()
        except Exception as e:  # noqa: BLE001
            messages.append("共通の決まりの確認に失敗：%s" % e)
    if messages:
        text = "／".join(messages)
        # ensure_ascii の既定のまま出す（標準出力の文字コードに左右されない）
        print(json.dumps({"systemMessage": text,
                          "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text + "。最初の返答で依頼者にこの内容を知らせる"}}))


if __name__ == "__main__":
    main()
