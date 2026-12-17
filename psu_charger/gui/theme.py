"""画面のテーマ（色・フォント・スタイルシート）を 1 か所にまとめる。

デザインは使用する直流安定化電源 KIKUSUI PMX18-5A の前面パネルに合わせている:
  - 明るいグレーの本体、黒い帯の銘板
  - 黒い表示窓に緑の 7 セグメント LED 数字（V / A）、点灯する CV / CC ランプ
  - 緑の OUTPUT ボタン（→［スタート］）、赤い ＋ 端子（→［停止］）
  - パネル上の小さな英字ラベル（VOLTAGE、CURRENT、LAN など）
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- 色
BODY = "#E4E4DF"          # 本体（明るいグレー）
PANEL = "#F1F1ED"         # 本体の上の区画
PANEL_LINE = "#B8B9B3"    # 区画の枠
BAND = "#1C1E20"          # 上部の黒い帯（銘板）
BAND_TEXT = "#F2F2F2"
BAND_SUB = "#9EA3A7"

TEXT = "#26292C"          # 本体上の文字
TEXT_SUB = "#6A6E72"
LABEL = "#4A4E52"         # 英字の小ラベル

DISPLAY = "#0E1011"       # 表示窓（黒）
DISPLAY_LINE = "#2A2E31"
LED = "#4DF57A"           # 7 セグメントの緑
LED_DIM = "#112617"       # 消灯した LED・セグメント（点灯と見間違えない暗さ）
LED_LABEL = "#7FA88A"     # 表示窓の中の小ラベル
AMBER = "#FFB21E"         # 表示窓の補助表示（電流グラフ・充電容量）

OUTPUT_GREEN = "#2FA84F"  # OUTPUT ボタンの緑 →［スタート］
OUTPUT_GREEN_DARK = "#23843D"
TERMINAL_RED = "#D2302C"  # ＋ 端子の赤 →［停止］
TERMINAL_RED_DARK = "#A8221F"
ALARM = "#E5482F"         # ALARM 表示・エラー文字
KEY = "#D3D4CF"           # 押せないボタン（グレーのキー）
KEY_TEXT = "#8C9094"

OK = "#24A148"
NG_LED = "#FF4B3E"        # 結果 NG の表示窓の文字（赤い LED）
NG = "#D0302B"
WARN_BG = "#FFF1C7"
WARN_TEXT = "#5C4300"

# ---------------------------------------------------------------- フォント
FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"
SEG7 = "DSEG7 Classic"      # 数字用（SIL Open Font License、fonts/OFL.txt）
_FALLBACK_MONO = "Consolas"
_loaded: set[str] = set()


def load_fonts() -> None:
    """同梱の 7 セグメントフォントを読み込む。読めなければ等幅フォントで代用する。"""
    for name in ("DSEG7Classic-Bold.ttf",):
        path = FONT_DIR / name
        fid = QFontDatabase.addApplicationFont(str(path))
        if fid < 0:
            log.warning("フォントを読み込めません（代わりの等幅フォントで表示します）: %s", path)
            continue
        _loaded.update(QFontDatabase.applicationFontFamilies(fid))


def font(pt: int, bold: bool = False) -> QFont:
    f = QFont()
    f.setPointSize(pt)
    f.setBold(bold)
    return f


def seg_font(pt: int, family: str = SEG7) -> QFont:
    f = QFont(family if family in _loaded else _FALLBACK_MONO)
    f.setPointSize(pt)
    f.setBold(True)
    return f


def label_font(pt: int = 10) -> QFont:
    """パネルの英字ラベル（字間を広げた太字）。"""
    f = font(pt, True)
    f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 112)
    return f


def qcolor(hex_: str) -> QColor:
    return QColor(hex_)


# ---------------------------------------------------------------- スタイルシート
STYLE = f"""
QMainWindow, QWidget#mainPage {{ background: {BODY}; }}
QWidget {{ color: {TEXT}; }}

QFrame#band {{ background: {BAND}; border: none; }}
QFrame#band QLabel {{ color: {BAND_TEXT}; background: transparent; }}
QLabel#bandSub {{ color: {BAND_SUB}; }}

QFrame#section {{
    background: {PANEL}; border: 1px solid {PANEL_LINE}; border-radius: 8px;
}}
QFrame#section QLabel {{ background: transparent; }}
QLabel#sectionTitle {{ color: {LABEL}; }}
QLabel#sub {{ color: {TEXT_SUB}; }}

QFrame#display {{
    background: {DISPLAY}; border: 3px solid {DISPLAY_LINE}; border-radius: 10px;
}}
QFrame#display QLabel {{ background: transparent; }}

QComboBox, QLineEdit {{
    background: white; color: {TEXT}; border: 1px solid {PANEL_LINE}; border-radius: 6px;
    padding: 4px 10px; min-height: 44px;
}}
QLineEdit:read-only {{ background: {BODY}; color: {TEXT_SUB}; }}
QComboBox:disabled {{ background: {BODY}; color: {TEXT_SUB}; }}
QLineEdit:focus, QComboBox:focus {{ border: 2px solid {OUTPUT_GREEN}; }}
QLineEdit[invalid="true"] {{ border: 3px solid {ALARM}; }}
QComboBox QAbstractItemView {{ background: white; color: {TEXT}; selection-background-color: {OUTPUT_GREEN}; }}

QPushButton {{
    background: {PANEL}; color: {TEXT}; border: 1px solid {PANEL_LINE}; border-radius: 8px;
    padding: 6px 16px;
}}
QPushButton:hover {{ background: white; }}

QPushButton#startBtn {{
    background: {OUTPUT_GREEN}; color: white; border: 2px solid {OUTPUT_GREEN_DARK}; border-radius: 12px;
}}
QPushButton#startBtn:hover {{ background: #36BA59; }}
QPushButton#stopBtn {{
    background: {TERMINAL_RED}; color: white; border: 2px solid {TERMINAL_RED_DARK}; border-radius: 12px;
}}
QPushButton#stopBtn:hover {{ background: #E23A35; }}
QPushButton#startBtn:disabled, QPushButton#stopBtn:disabled {{
    background: {KEY}; color: {KEY_TEXT}; border: 2px solid {PANEL_LINE};
}}

QPushButton#confirmBtn {{
    background: {BAND}; color: {BAND_TEXT}; border: 2px solid #000000; border-radius: 12px;
}}
QPushButton#confirmBtn:hover {{ background: #34383B; }}
QLabel#hint {{ color: {ALARM}; }}
QLabel#warnBox {{ background: {WARN_BG}; color: {WARN_TEXT}; border-radius: 6px; padding: 8px; }}
"""
