"""アプリの起動。"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .. import APP_NAME, __version__
from ..applog import setup_logging
from ..config import ConfigError, load_config
from ..paths import default_app_dir

log = logging.getLogger(__name__)


def _early_log_dir(app_dir: Path) -> Path | None:
    """app.log の置き場所（config.ini の log_dir。読めなければアプリのフォルダの log）。"""
    try:
        cfg = load_config(app_dir / "config.ini", app_dir)
        d, create = cfg.log_dir, cfg.log_dir_is_default
    except ConfigError:
        d, create = app_dir / "log", True
    try:
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d if d.is_dir() else None
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog=APP_NAME)
    ap.add_argument("--app-dir", type=Path, default=None,
                    help="config.ini・recipes.json を置いたフォルダ（既定: exe のあるフォルダ）")
    ap.add_argument("--windowed", action="store_true", help="最大化せずに起動する")
    args = ap.parse_args(argv)
    app_dir = (args.app_dir or default_app_dir()).resolve()

    err = setup_logging(_early_log_dir(app_dir))
    log.info("==== %s %s 起動（%s）====", APP_NAME, __version__, app_dir)
    if err:
        log.error("%s", err)

    def excepthook(exc_type, exc, tb):
        log.critical("想定外のエラー", exc_info=(exc_type, exc, tb))

    sys.excepthook = excepthook

    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from . import theme
    from .main_window import AppContext, MainWindow

    app = QApplication(sys.argv[:1])
    theme.load_fonts()
    f = QFont()
    f.setPointSize(12)
    app.setFont(f)
    win = MainWindow(AppContext(app_dir))
    try:
        if args.windowed:
            win.resize(1280, 900)
            win.show()
        else:
            win.showMaximized()
        return app.exec()
    finally:
        # どの経路で終わっても出力 OFF（8章 信頼性）
        win.shutdown_power_supply()
        log.info("==== 終了 ====")


if __name__ == "__main__":
    sys.exit(main())
