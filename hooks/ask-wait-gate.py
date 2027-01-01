"""Stop 後に質問を再送させない。

質問方法の選択は回答前のルールに任せる。本文で質問が届いた後に
ダイアログで聞き直すと二重になるため、Stop では差し戻さない。
この hook は承認を付与しない。実行前の承認・安全性 hook は別に維持する。
"""
import sys


def main() -> int:
    return 0


if __name__ == "__main__":
    sys.exit(main())
