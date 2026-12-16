"""アプリのフォルダ（exe・config.ini・recipes.json が置かれる場所）を決める。"""

from __future__ import annotations

import sys
from pathlib import Path


def default_app_dir() -> Path:
    """exe 化されていれば exe のあるフォルダ、ソース実行ならリポジトリのルート。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent
