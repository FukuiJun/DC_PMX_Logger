"""ロット番号・製造番号の入力チェック（F-03）。"""

from __future__ import annotations

import re

# Q-09 暫定: 1〜20 文字の半角英数字と - _
MAX_LEN = 20
_ALLOWED = re.compile(r"[A-Za-z0-9_-]+")


def check_id(value: str, label: str) -> str | None:
    """問題がなければ None、あれば作業者向けのメッセージを返す。"""
    if value == "":
        return f"{label}を入力してください"
    if len(value) > MAX_LEN:
        return f"{label}は {MAX_LEN} 文字以内にしてください"
    if not _ALLOWED.fullmatch(value):
        return f"{label}に使えない文字があります（半角英数字と - _ のみ）"
    return None


def check_lot(value: str) -> str | None:
    return check_id(value, "ロット番号")


def check_serial(value: str) -> str | None:
    return check_id(value, "製造番号")
