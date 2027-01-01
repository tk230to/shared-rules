"""毎回の短い確認を差し込む（UserPromptSubmit）。文は reminder.txt。"""
import os
import sys

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "reminder.txt"), encoding="utf-8") as fh:
    sys.stdout.buffer.write(fh.read().encode("utf-8"))
