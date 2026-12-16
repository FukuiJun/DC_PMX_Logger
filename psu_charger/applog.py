"""動作ログ app.log（UTF-8 / CRLF、追記）。"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"


class CrlfFileHandler(logging.FileHandler):
    """OS にかかわらず改行を CRLF にする。"""

    terminator = "\r\n"

    def _open(self):
        return open(self.baseFilename, self.mode, encoding="utf-8", newline="")


_handler: logging.Handler | None = None


def setup_logging(log_dir: Path | None, level: int = logging.INFO) -> str | None:
    """app.log への出力を設定する。書けなければメッセージを返す（画面のみで続行）。"""
    global _handler
    root = logging.getLogger()
    root.setLevel(level)
    # exe（ウィンドウアプリ）では sys.stderr が None なのでコンソール出力は付けない
    if sys.stderr is not None and not any(
            isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
            for h in root.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter(FORMAT))
        root.addHandler(sh)
    if _handler is not None:
        root.removeHandler(_handler)
        _handler.close()
        _handler = None
    if log_dir is None:
        return None
    try:
        h = CrlfFileHandler(Path(log_dir) / "app.log", encoding="utf-8")
    except OSError as e:
        return f"app.log を開けません: {e}"
    h.setFormatter(logging.Formatter(FORMAT))
    root.addHandler(h)
    _handler = h
    return None
