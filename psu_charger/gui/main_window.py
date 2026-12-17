"""作業者画面（F-01〜F-09）。デザインは電源 PMX18-5A の前面パネルに合わせている（theme.py）。"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import APP_NAME, __version__, buzzer
from ..charger import REASON_COMM, Sample
from ..config import AppConfig, ConfigError, load_config
from ..csvlog import check_writable_dir, find_ok_serial
from ..device.psu import ConnectError, PowerSupply, open_power_supply
from ..inputs import check_lot, check_serial
from ..recipes import Recipe, RecipeBook, RecipeFileError, load_recipes
from ..session import ChargeSession, SessionResult
from ..state import load_state, save_state
from . import theme as T

log = logging.getLogger(__name__)

CONNECT_ERROR_TEXT = "電源に接続できません。電源の電源とケーブルを確認してください"

# 接続状態の文字色（上部の黒い帯の上で読める色）
GREEN = T.LED
RED = "#FF6B57"
GRAY = T.BAND_SUB


@dataclass
class AppContext:
    app_dir: Path

    @property
    def config_path(self) -> Path:
        return self.app_dir / "config.ini"

    @property
    def recipes_path(self) -> Path:
        return self.app_dir / "recipes.json"

    @property
    def state_path(self) -> Path:
        return self.app_dir / "state.json"


class _Bridge(QObject):
    """作業スレッドから画面へ値を渡す（Qt のシグナルはスレッドをまたいで安全）。"""
    sample = Signal(object)
    finished = Signal(object)
    connected = Signal(object)
    connect_failed = Signal(str)


_font = T.font


def format_elapsed(sec: float) -> str:
    s = int(round(sec))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _ghost(text: str) -> str:
    """7 セグメントの「消灯している部分」を描くための文字列（数字と - を 8 に）。"""
    return "".join("8" if (c.isdigit() or c == "-") else c for c in text)


class SegmentText(QWidget):
    """7 セグメント LED 風の数字。消灯セグメントをうっすら描いた上に点灯部分を描く。"""

    def __init__(self, pt: int, color: str = T.LED, family: str = T.SEG7, text: str = "",
                 align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignRight) -> None:
        super().__init__()
        self._align = align | Qt.AlignmentFlag.AlignVCenter
        self._font = T.seg_font(pt, family)
        self._color = QColor(color)
        self._dim = QColor(T.LED_DIM)
        self._text = text
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(self._font)
        self.setFixedHeight(fm.height() + 6)
        self._fm = fm
        self._min_w = 0
        self._fit(text or "8.888")

    def text(self) -> str:
        return self._text

    def _fit(self, text: str) -> None:
        """全桁が見切れずに入る幅を最小幅にする（桁が増えたら広げる）。"""
        w = max(self._fm.horizontalAdvance(text), self._fm.horizontalAdvance(_ghost(text))) + 8
        if w > self._min_w:
            self._min_w = w
            self.setMinimumWidth(w)
            self.updateGeometry()

    def setText(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self._fit(text)
            self.update()

    def setColor(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def minimumSizeHint(self):  # noqa: N802 - Qt の名前
        from PySide6.QtCore import QSize
        return QSize(self._min_w, self.height())

    def paintEvent(self, _ev) -> None:  # noqa: N802 - Qt の名前
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setFont(self._font)
        r = QRectF(self.rect()).adjusted(0, 0, -4, 0)
        align = self._align
        p.setPen(self._dim)
        p.drawText(r, align, _ghost(self._text))
        p.setPen(self._color)
        p.drawText(r, align, self._text)
        p.end()


class Lamp(QWidget):
    """パネルの表示ランプ（丸い LED と英字ラベル）。"""

    def __init__(self, label: str, on_color: str = T.LED, dark: bool = True) -> None:
        super().__init__()
        self._on = False
        self._on_color = QColor(on_color)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.dot = QLabel()
        self.dot.setFixedSize(14, 14)
        self.text = QLabel(label)
        self.text.setFont(T.label_font(11))
        self._label_color = T.LED_LABEL if dark else T.LABEL
        self._off_color = T.LED_DIM if dark else T.KEY
        lay.addWidget(self.dot)
        lay.addWidget(self.text)
        self.set_on(False)

    def set_on(self, on: bool, color: str | None = None) -> None:
        self._on = on
        c = (color or self._on_color.name()) if on else self._off_color
        self.dot.setStyleSheet(f"background: {c}; border-radius: 7px;")
        self.text.setStyleSheet(f"color: {(color or self._on_color.name()) if on else self._label_color};"
                                " background: transparent;")

    def is_on(self) -> bool:
        return self._on


class ValueDisplay(QWidget):
    """表示窓の中の数値 1 つ（小ラベル＋7 セグメントの数字＋単位）。"""

    def __init__(self, title: str, unit: str, pt: int, unit_pt: int = 22, placeholder: str = "-.---",
                 gap: int = 4) -> None:
        super().__init__()
        self.placeholder = placeholder
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(gap)          # 見出しと数字の間
        t = QLabel(title)
        t.setFont(T.label_font(11))
        t.setStyleSheet(f"color: {T.LED_LABEL};")
        self.value = SegmentText(pt, text=placeholder)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.value, 1)
        if unit:
            u = QLabel(unit)
            u.setFont(_font(unit_pt, True))
            u.setStyleSheet(f"color: {T.LED};")
            u.setAlignment(Qt.AlignmentFlag.AlignBottom)
            row.addWidget(u, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addWidget(t)
        lay.addLayout(row)

    def set(self, text: str) -> None:
        self.value.setText(self.placeholder if text == "---" else text)


class ModeLamps:
    """CV / CC ランプ（電源の表示と同じく、今のモードのランプが点く）。"""

    def __init__(self, cv: Lamp, cc: Lamp) -> None:
        self.cv, self.cc = cv, cc
        self._mode = ""

    def set(self, mode: str) -> None:
        self._mode = mode
        self.cv.set_on(mode == "CV")
        self.cc.set_on(mode == "CC")

    def text(self) -> str:
        return self._mode


class IdLineEdit(QLineEdit):
    """ロット番号・製造番号の入力欄。日本語入力（IME）を無効にして半角だけ入るようにする。"""

    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        self.setInputMethodHints(Qt.InputMethodHint.ImhLatinOnly | Qt.InputMethodHint.ImhNoPredictiveText)
        self.setFont(_font(24))
        self.setMinimumWidth(240)

    def set_invalid(self, bad: bool) -> None:
        self.setProperty("invalid", bad)
        self.style().unpolish(self)
        self.style().polish(self)


def section(title_en: str, title_ja: str) -> tuple[QFrame, QVBoxLayout]:
    """本体の区画（明るいパネル＋英字と日本語の見出し）。"""
    box = QFrame()
    box.setObjectName("section")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(16, 10, 16, 14)
    lay.setSpacing(8)
    head = QHBoxLayout()
    en = QLabel(title_en)
    en.setObjectName("sectionTitle")
    en.setFont(T.label_font(11))
    ja = QLabel(title_ja)
    ja.setObjectName("sub")
    ja.setFont(_font(11))
    head.addWidget(en)
    head.addWidget(ja)
    head.addStretch(1)
    lay.addLayout(head)
    return box, lay


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext, *, auto_connect: bool = True,
                 session_kwargs: dict | None = None) -> None:
        super().__init__()
        self.ctx = ctx
        self.session_kwargs = session_kwargs or {}
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.bridge = _Bridge()
        self.bridge.sample.connect(self._on_sample)
        self.bridge.finished.connect(self._on_finished)
        self.bridge.connected.connect(self._on_connected)
        self.bridge.connect_failed.connect(self._on_connect_failed)

        self.psu: PowerSupply | None = None
        self.connecting = False
        self.session: ChargeSession | None = None
        self.worker: threading.Thread | None = None
        self.closing = False
        self.last_result: SessionResult | None = None

        self.cfg: AppConfig | None = None
        self.config_error: str | None = None
        self.book: RecipeBook | None = None
        self.recipe_error: str | None = None
        self.log_dir_error: str | None = None
        self.state = load_state(ctx.state_path)

        self._build_ui()
        self._load_files()

        self.log_dir_timer = QTimer(self)
        self.log_dir_timer.setInterval(10_000)
        # 書けない状態から回復したらスタートできるように（正常時はスタート時にだけ確かめる）
        self.log_dir_timer.timeout.connect(lambda: self.log_dir_error and self._recheck_log_dir())
        self.log_dir_timer.start()

        self.update_start_enabled()
        self.serial_edit.setFocus()          # 7章: 起動時、カーソルは製造番号の欄
        if auto_connect:
            self.connect_power_supply()

    # ================================================================ 画面の組み立て
    def _build_ui(self) -> None:
        self.setStyleSheet(T.STYLE)
        self.showing_result = False
        self.setCentralWidget(self._build_main_page())

    def _build_band(self) -> QFrame:
        """上部の黒い帯（電源の銘板の帯に合わせる）。アプリ名と接続状態。"""
        band = QFrame()
        band.setObjectName("band")
        h = QHBoxLayout(band)
        h.setContentsMargins(20, 10, 20, 10)
        h.setSpacing(14)
        name = QLabel("PSU-CHARGER")
        name.setFont(T.label_font(20))
        sub = QLabel(f"REGULATED DC CHARGING  ·  SOC 30%  ·  v{__version__}")
        sub.setObjectName("bandSub")
        sub.setFont(T.label_font(10))
        h.addWidget(name)
        h.addWidget(sub)
        h.addStretch(1)
        self.lan_lamp = Lamp("LAN", on_color=T.LED)
        v = QVBoxLayout()
        v.setSpacing(0)
        self.conn_label = QLabel("接続中…")
        self.conn_label.setFont(_font(14, True))
        self.conn_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.idn_label = QLabel("")
        self.idn_label.setObjectName("bandSub")
        self.idn_label.setFont(_font(10))
        self.idn_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.idn_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.conn_label)
        v.addWidget(self.idn_label)
        self.reconnect_btn = QPushButton("再接続")
        self.reconnect_btn.setFont(_font(14, True))
        self.reconnect_btn.clicked.connect(self.connect_power_supply)
        self.reconnect_btn.setVisible(False)
        h.addLayout(v)
        h.addWidget(self.lan_lamp)
        h.addWidget(self.reconnect_btn)
        return band

    def _build_target(self) -> QFrame:
        """左の区画: レシピ、ロット番号、製造番号。"""
        box, lay = section("TARGET", "レシピ・ロット番号・製造番号")
        lab = QLabel("レシピ")
        lab.setObjectName("sub")
        lab.setFont(_font(14))
        self.recipe_combo = QComboBox()
        self.recipe_combo.setFont(_font(20))
        self.recipe_combo.currentIndexChanged.connect(self._on_recipe_changed)
        lay.addWidget(lab)
        lay.addWidget(self.recipe_combo)

        # レシピの中身は左の列の空きを使って大きめに出す（作業者が目で確かめやすいように）
        self.recipe_grid = QGridLayout()
        self.recipe_grid.setContentsMargins(4, 10, 4, 10)
        self.recipe_grid.setHorizontalSpacing(24)
        self.recipe_grid.setVerticalSpacing(6)
        self._recipe_cells: dict[str, QLabel] = {}
        items = [("CV 電圧", "cv"), ("CC 電流", "cc"), ("終了電流", "term"), ("開始電圧", "start"),
                 ("タイマー上限", "timer"), ("容量上限", "cap"), ("OVP", "ovp"), ("ファイル版", "ver")]
        for i, (label, key) in enumerate(items):
            k = QLabel(label)
            k.setObjectName("sub")
            k.setFont(_font(15))
            val = QLabel("-")
            val.setFont(_font(22, True))
            self._recipe_cells[key] = val
            self.recipe_grid.addWidget(k, i, 0)
            self.recipe_grid.addWidget(val, i, 1)
        self.recipe_grid.setColumnStretch(1, 1)
        lay.addLayout(self.recipe_grid)
        # 互換用（テキストでまとめて読めるように）
        self.recipe_detail = QLabel("")
        self.recipe_detail.setVisible(False)
        self.recipe_warn = QLabel("")
        self.recipe_warn.setFont(_font(11, True))
        self.recipe_warn.setStyleSheet(f"color: {T.WARN_TEXT}; background: {T.WARN_BG}; padding: 4px;")
        self.recipe_warn.setWordWrap(True)
        self.recipe_warn.setVisible(False)
        lay.addWidget(self.recipe_warn)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {T.PANEL_LINE};")
        lay.addWidget(line)

        lab = QLabel("ロット番号")
        lab.setObjectName("sub")
        lab.setFont(_font(14))
        self.lot_edit = IdLineEdit()
        self.lot_edit.setText(str(self.state.get("lot", "")))
        self.lot_edit.textChanged.connect(self._on_id_changed)
        self.lot_edit.editingFinished.connect(self._save_state)
        lay.addWidget(lab)
        lay.addWidget(self.lot_edit)
        lab = QLabel("製造番号")
        lab.setObjectName("sub")
        lab.setFont(_font(14))
        self.serial_edit = IdLineEdit()
        self.serial_edit.textChanged.connect(self._on_id_changed)
        # バーコードリーダーは最後に Enter を送る。全選択しておけば読み直しで上書きされる（Q-12: 自動スタートはしない）
        self.serial_edit.returnPressed.connect(self.serial_edit.selectAll)
        self.lot_edit.returnPressed.connect(self.serial_edit.setFocus)
        lay.addWidget(lab)
        lay.addWidget(self.serial_edit)
        lay.addStretch(1)
        return box

    def _build_display(self) -> QFrame:
        """右の表示窓（電源の黒い表示窓と緑の 7 セグメント表示に合わせる）。"""
        disp = QFrame()
        disp.setObjectName("display")
        g = QGridLayout(disp)
        g.setContentsMargins(26, 18, 26, 18)
        g.setHorizontalSpacing(28)
        g.setVerticalSpacing(10)
        self.v_disp = ValueDisplay("VOLTAGE  電圧", "V", 72, 32, gap=12)
        self.i_disp = ValueDisplay("CURRENT  電流", "A", 72, 32, gap=12)
        self.q_disp = ValueDisplay("CAPACITY  充電容量", "mAh", 36, 18, placeholder="---.-")
        self.t_disp = ValueDisplay("TIME  経過時間", "", 36, placeholder="-:--:--")
        cv, cc = Lamp("CV"), Lamp("CC")
        self.m_disp = ModeLamps(cv, cc)
        self.out_lamp = Lamp("OUTPUT")
        self.alarm_lamp = Lamp("ALARM", on_color=T.ALARM)
        mode_col = QVBoxLayout()
        mode_col.addStretch(1)
        mode_col.addWidget(cv)
        mode_col.addWidget(cc)
        mode_col.addStretch(1)
        g.addWidget(self.v_disp, 0, 0)
        g.addWidget(self.i_disp, 1, 0)
        self.i_disp.setContentsMargins(0, 14, 0, 0)    # 電圧の数字と「CURRENT」の間
        g.addLayout(mode_col, 0, 1, 2, 1)
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {T.DISPLAY_LINE};")
        g.addWidget(sep, 2, 0, 1, 2)
        low = QHBoxLayout()
        low.setSpacing(28)
        low.addWidget(self.q_disp, 1)
        low.addWidget(self.t_disp, 1)
        g.addLayout(low, 3, 0, 1, 2)
        lamps = QHBoxLayout()
        lamps.setSpacing(22)
        lamps.addWidget(self.out_lamp)
        lamps.addWidget(self.alarm_lamp)
        lamps.addStretch(1)
        g.addLayout(lamps, 4, 0, 1, 2)
        vsep = QFrame()
        vsep.setFrameShape(QFrame.Shape.VLine)
        vsep.setStyleSheet(f"color: {T.DISPLAY_LINE};")
        g.addWidget(vsep, 0, 2, 5, 1)
        g.addWidget(self._build_judge(), 0, 3, 5, 1)
        g.setColumnStretch(0, 1)
        self.display = disp
        return disp

    def _build_judge(self) -> QWidget:
        """表示窓の右側の判定欄（F-07）。画面は切り替えず、ここに OK / NG を出す。"""
        box = QWidget()
        box.setFixedWidth(250)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        t = QLabel("JUDGE  判定")
        t.setFont(T.label_font(11))
        t.setStyleSheet(f"color: {T.LED_LABEL};")
        lay.addWidget(t)
        lay.addStretch(1)
        # 判定は離れても読み違えないよう、7 セグメントではなく太字で大きく出す
        self.res_big = QLabel("")
        self.res_big.setFont(_font(96, True))
        self.res_big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.res_big)
        self.res_reason = QLabel("")
        self.res_reason.setFont(_font(20, True))
        self.res_reason.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.res_reason.setWordWrap(True)
        lay.addWidget(self.res_reason)
        self.res_info = QLabel("")
        self.res_info.setFont(_font(12))
        self.res_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.res_info.setWordWrap(True)
        self.res_info.setStyleSheet(f"color: {T.LED_LABEL};")
        lay.addWidget(self.res_info)
        lay.addStretch(1)
        self._clear_judge()
        return box

    def _build_main_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("mainPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_band())

        body = QHBoxLayout()
        body.setContentsMargins(18, 16, 18, 16)
        body.setSpacing(16)

        # 左の列: レシピ・ロット番号・製造番号、その下にスタート / 停止
        left = QVBoxLayout()
        left.setSpacing(12)
        left.addWidget(self._build_target(), 1)
        # スタート / 停止（電源の緑の OUTPUT ボタンと、赤い ＋ 端子の色）
        ops = QHBoxLayout()
        ops.setSpacing(16)
        self.hint_label = QLabel("")
        self.hint_label.setObjectName("hint")
        self.hint_label.setFont(_font(15, True))
        self.hint_label.setWordWrap(True)
        self.start_btn = QPushButton("スタート")
        self.start_btn.setObjectName("startBtn")
        self.start_btn.setFont(_font(26, True))
        self.start_btn.setMinimumSize(200, 78)
        self.start_btn.clicked.connect(self.on_start_clicked)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("stopBtn")
        self.stop_btn.setFont(_font(26, True))
        self.stop_btn.setMinimumSize(200, 78)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.on_stop_clicked)
        self.res_warn = QLabel("")
        self.res_warn.setObjectName("warnBox")
        self.res_warn.setFont(_font(14, True))
        self.res_warn.setWordWrap(True)
        self.res_warn.setVisible(False)
        self.confirm_btn = QPushButton("確認")
        self.confirm_btn.setObjectName("confirmBtn")
        self.confirm_btn.setFont(_font(26, True))
        self.confirm_btn.setMinimumHeight(78)
        self.confirm_btn.setVisible(False)
        self.confirm_btn.clicked.connect(self.on_confirm_clicked)
        left.addWidget(self.res_warn)
        left.addWidget(self.hint_label)
        ops = QHBoxLayout()
        ops.setSpacing(16)
        ops.addWidget(self.start_btn, 1)
        ops.addWidget(self.stop_btn, 1)
        ops.addWidget(self.confirm_btn, 1)
        left.addLayout(ops)

        # 右の列: 表示窓、その下にグラフ
        right = QVBoxLayout()
        right.setSpacing(16)
        right.addWidget(self._build_display())
        right.addWidget(self._build_trend(), 1)

        body.addLayout(left, 2)
        body.addLayout(right, 3)
        outer.addLayout(body, 1)
        return page

    def _build_trend(self) -> QFrame:
        """表示窓の下のグラフ（表示窓と同じ黒地）。"""
        box = QFrame()
        box.setObjectName("display")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(4)
        t = QLabel("TREND  電圧（緑・左軸）と電流（橙・右軸）")
        t.setFont(T.label_font(11))
        t.setStyleSheet(f"color: {T.LED_LABEL};")
        lay.addWidget(t)
        lay.addWidget(self._build_plot(), 1)
        return box

    def _build_plot(self) -> QWidget:
        pg.setConfigOptions(antialias=True, background=T.DISPLAY, foreground=T.LED_LABEL)
        self.plot = pg.PlotWidget()
        self.plot.setMinimumHeight(170)
        p1 = self.plot.getPlotItem()
        p1.showGrid(x=True, y=True, alpha=0.18)
        p1.setLabel("bottom", "経過時間", units="s")
        p1.setLabel("left", "電圧", units="V", color=T.LED)
        p1.showAxis("right")
        p1.setLabel("right", "電流", units="A", color=T.AMBER)
        self.vb2 = pg.ViewBox()
        p1.scene().addItem(self.vb2)
        p1.getAxis("right").linkToView(self.vb2)
        self.vb2.setXLink(p1)
        self.v_curve = p1.plot(pen=pg.mkPen(T.LED, width=2.5), name="電圧")
        self.i_curve = pg.PlotCurveItem(pen=pg.mkPen(T.AMBER, width=2), name="電流")
        self.vb2.addItem(self.i_curve)

        def sync() -> None:
            self.vb2.setGeometry(p1.vb.sceneBoundingRect())
            self.vb2.linkedViewChanged(p1.vb, self.vb2.XAxis)

        p1.vb.sigResized.connect(sync)
        self._xs: list[float] = []
        self._vs: list[float] = []
        self._is: list[float] = []
        return self.plot

    # ================================================================ ファイルの読み込み
    def _load_files(self) -> None:
        try:
            self.cfg = load_config(self.ctx.config_path, self.ctx.app_dir)
        except ConfigError as e:
            self.config_error = str(e)
            log.error("%s", e)
            self._set_conn_status(f"{e}（config.ini を直してアプリを再起動してください）", RED)
        self._recheck_log_dir()

        try:
            self.book = load_recipes(self.ctx.recipes_path)
        except RecipeFileError as e:
            self.recipe_error = str(e)
            log.error("%s", e)
            self.book = None
        self._fill_recipes()

    def _fill_recipes(self) -> None:
        self.recipe_combo.blockSignals(True)
        self.recipe_combo.clear()
        warn: list[str] = []
        if self.book is not None:
            self.recipe_combo.addItems(self.book.names())
            warn = list(self.book.warnings)
            for w in warn:
                log.warning("%s", w)
            last = self.state.get("recipe")
            idx = self.recipe_combo.findText(last) if isinstance(last, str) else -1
            self.recipe_combo.setCurrentIndex(idx if idx >= 0 else 0)
        if self.recipe_error:
            warn.insert(0, self.recipe_error)
            self.recipe_warn.setStyleSheet(f"color: {T.ALARM}; font-weight: bold;")
        self.recipe_warn.setText("\n".join(warn))
        self.recipe_warn.setVisible(bool(warn))
        self.recipe_combo.blockSignals(False)
        self._show_recipe()

    def current_recipe(self) -> Recipe | None:
        if self.book is None:
            return None
        return self.book.get(self.recipe_combo.currentText())

    def _show_recipe(self) -> None:
        r = self.current_recipe()
        cells = self._recipe_cells
        if r is None:
            self.recipe_detail.setText("")
            for c in cells.values():
                c.setText("-")
            return
        values = {
            "cv": f"{r.cv_voltage_V:.3f} V", "cc": f"{r.cc_current_A:.3f} A",
            "term": f"{r.term_current_A:.3f} A", "ovp": f"{r.ovp_V:.3f} V",
            "timer": f"{r.timer_limit_min:g} 分", "cap": f"{r.capacity_limit_mAh:g} mAh",
            "start": f"{r.start_voltage_min_V:.2f}〜{r.start_voltage_max_V:.2f} V", "ver": self.book.file_version,
        }
        for k, v in values.items():
            cells[k].setText(v)
        self.recipe_detail.setText("　".join(values.values()))

    # ================================================================ 状態の保存
    def _save_state(self) -> None:
        self.state["lot"] = self.lot_edit.text().strip()
        if self.recipe_combo.currentText():
            self.state["recipe"] = self.recipe_combo.currentText()
        save_state(self.ctx.state_path, self.state)

    def _on_recipe_changed(self, _idx: int) -> None:
        self._show_recipe()
        self._save_state()
        self.update_start_enabled()

    def _on_id_changed(self, _text: str) -> None:
        for edit, check in ((self.lot_edit, check_lot), (self.serial_edit, check_serial)):
            text = edit.text().strip()
            bad = text != "" and check(text) is not None
            edit.set_invalid(bad)
        self.update_start_enabled()

    def _recheck_log_dir(self) -> None:
        if self.session is not None:
            return
        if self.cfg is None:
            self.log_dir_error = None if self.config_error is None else "config.ini を読めないため保存先が決まりません"
        else:
            err = check_writable_dir(self.cfg.log_dir, create=self.cfg.log_dir_is_default)
            if err != self.log_dir_error:
                if err:
                    log.error("%s", err)
                elif self.log_dir_error:
                    log.info("ログ保存先に書けるようになりました: %s", self.cfg.log_dir)
            self.log_dir_error = err
        if hasattr(self, "start_btn"):
            self.update_start_enabled()

    # ================================================================ スタート可否
    def start_block_reason(self) -> str | None:
        """スタートを押せない理由（押せるなら None）。"""
        if self.session is not None:
            return "充電中です"
        if self.showing_result:
            return "電池を外してから［確認］を押してください"
        if self.config_error:
            return self.config_error
        if self.psu is None:
            return "接続中です…" if self.connecting else "電源に接続されていません"
        if self.recipe_error:
            return "レシピファイルを読み込めません"
        if self.current_recipe() is None:
            return "使えるレシピがありません"
        if self.log_dir_error:
            return self.log_dir_error
        return check_lot(self.lot_edit.text().strip()) or check_serial(self.serial_edit.text().strip())

    def update_start_enabled(self) -> None:
        reason = self.start_block_reason()
        charging = self.session is not None
        self.start_btn.setEnabled(reason is None)
        self.hint_label.setText("" if (reason is None or charging) else reason)
        self.hint_label.setStyleSheet(f"color: {T.TEXT};" if self.showing_result else "")

    # ================================================================ 接続（F-01）
    def _set_conn_status(self, text: str, color: str, idn: str = "") -> None:
        self.conn_label.setText(text)
        self.conn_label.setStyleSheet(f"color: {color};")
        self.idn_label.setText(idn)
        # 電源のパネルと同じく、つながっていれば LAN ランプ、異常なら ALARM ランプを点ける
        self.lan_lamp.set_on(color == GREEN)
        self.alarm_lamp.set_on(color == RED)

    def connect_power_supply(self) -> None:
        if self.config_error or self.connecting or self.session is not None:
            return
        if self.psu is not None:
            self.psu.close()
            self.psu = None
        self.connecting = True
        self.reconnect_btn.setVisible(False)
        self._set_conn_status("接続中…", GRAY)
        self.update_start_enabled()
        cfg = self.cfg

        def work() -> None:
            try:
                psu = open_power_supply(cfg)
            except ConnectError as e:
                self.bridge.connect_failed.emit(str(e))
            except Exception as e:  # pragma: no cover - 想定外
                log.exception("接続中の想定外のエラー")
                self.bridge.connect_failed.emit(str(e))
            else:
                self.bridge.connected.emit(psu)

        threading.Thread(target=work, name="connect", daemon=True).start()

    def set_power_supply(self, psu: PowerSupply) -> None:
        """接続済みの電源を設定する（テストからも使う）。"""
        self._on_connected(psu)

    def _on_connected(self, psu: PowerSupply) -> None:
        self.connecting = False
        if self.closing:
            psu.output_off_safely()
            psu.close()
            return
        self.psu = psu
        log.info("電源に接続: %s / %s", psu.description, psu.idn)
        self._set_conn_status(f"接続済み（{psu.description}）", GREEN, psu.idn)
        self.reconnect_btn.setVisible(False)
        self.update_start_enabled()

    def _on_connect_failed(self, msg: str) -> None:
        self.connecting = False
        log.error("電源に接続できません: %s", msg)
        self._set_conn_status(CONNECT_ERROR_TEXT, RED, msg)
        self.reconnect_btn.setVisible(True)
        self.update_start_enabled()

    def _mark_disconnected(self, detail: str) -> None:
        if self.psu is not None:
            self.psu.close()
            self.psu = None
        self._set_conn_status(CONNECT_ERROR_TEXT, RED, detail)
        self.reconnect_btn.setVisible(True)

    # ================================================================ 充電
    def ask_yes_no(self, title: str, text: str) -> bool:
        """確認ダイアログ（テストで差し替える）。既定は「いいえ」。"""
        r = QMessageBox.question(self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
        return r == QMessageBox.StandardButton.Yes

    def show_error(self, title: str, text: str) -> None:
        QMessageBox.critical(self, title, text)

    def on_start_clicked(self) -> None:
        self._recheck_log_dir()
        reason = self.start_block_reason()
        if reason is not None:
            self.show_error("スタートできません", reason)
            return
        recipe = self.current_recipe()
        lot = self.lot_edit.text().strip()
        serial = self.serial_edit.text().strip()
        assert recipe is not None and self.cfg is not None and self.psu is not None and self.book is not None

        # F-03 重複チェック
        found, errors = find_ok_serial(self.cfg.log_dir / lot, lot, serial)
        if errors:
            log.warning("summary CSV を読めません: %s", errors)
            if not self.ask_yes_no("確認", "summary CSV を読めないため、充電済みかどうか確認できません。\n"
                                          "充電を始めますか？\n\n" + "\n".join(errors)):
                return
        if found:
            log.info("充電済み（OK）の製造番号: %s / %s", lot, serial)
            if not self.ask_yes_no("確認", f"この製造番号は充電済み（OK）です。もう一度充電しますか？\n\n"
                                          f"ロット番号 {lot}\n製造番号 {serial}"):
                self.serial_edit.setFocus()
                self.serial_edit.selectAll()
                return

        self._save_state()
        self._clear_live()
        self.vb2.setYRange(0, recipe.cc_current_A * 1.1, padding=0)   # 電流軸は 0〜CC 電流
        self.session = ChargeSession(self.psu, recipe, file_version=self.book.file_version, lot=lot,
                                     serial=serial, log_dir=self.cfg.log_dir, on_sample=self.bridge.sample.emit,
                                     **self.session_kwargs)
        self._set_charging_ui(True)
        session = self.session

        def work() -> None:
            try:
                res = session.run()
            except Exception as e:  # pragma: no cover - session 内で処理済みのはず
                log.exception("充電処理で想定外のエラー")
                res = e
            self.bridge.finished.emit(res)

        self.worker = threading.Thread(target=work, name="charge", daemon=False)
        self.worker.start()

    def on_stop_clicked(self) -> None:
        """F-09: 確認なしで出力 OFF・手動停止。"""
        if self.session is not None:
            log.info("［停止］が押されました")
            self.session.request_stop()
            self.stop_btn.setEnabled(False)

    def _set_charging_ui(self, charging: bool) -> None:
        # 7章: 充電中はレシピ・ロット番号・製造番号を変更できない
        self.recipe_combo.setEnabled(not charging)
        self.lot_edit.setReadOnly(charging)
        self.serial_edit.setReadOnly(charging)
        self.reconnect_btn.setEnabled(not charging)
        self.stop_btn.setEnabled(charging)
        self.out_lamp.set_on(charging)
        if charging:
            self.stop_btn.setFocus()
        self.update_start_enabled()

    def _clear_live(self) -> None:
        self._xs.clear()
        self._vs.clear()
        self._is.clear()
        self.v_curve.setData([], [])
        self.i_curve.setData([], [])
        for d in (self.v_disp, self.i_disp, self.q_disp, self.t_disp, self.m_disp):
            d.set("---")

    def _on_sample(self, s: Sample) -> None:
        self.v_disp.set(f"{s.voltage:.3f}")
        self.i_disp.set(f"{s.current:.3f}")
        self.q_disp.set(f"{s.capacity_mAh:.1f}")
        self.t_disp.set(format_elapsed(s.elapsed_s))
        self.m_disp.set(s.mode)
        self._xs.append(s.elapsed_s)
        self._vs.append(s.voltage)
        self._is.append(s.current)
        self.v_curve.setData(self._xs, self._vs)
        self.i_curve.setData(self._xs, self._is)

    def _on_finished(self, res) -> None:
        if self.worker is not None:
            self.worker.join(timeout=5)
        self.worker = None
        self.session = None
        self._set_charging_ui(False)
        if isinstance(res, Exception):
            self.show_error("エラー", f"充電処理でエラーが起きました: {res}")
            return
        self.last_result = res
        if res.result.reason == REASON_COMM:
            self._mark_disconnected(res.result.detail)
        if self.closing:
            self.close()
            return
        self._show_result(res)

    # ================================================================ 結果（F-07）
    def _clear_judge(self) -> None:
        self.res_big.setText("--")
        self.res_big.setStyleSheet(f"color: {T.LED_DIM};")
        self.res_reason.setText("")
        self.res_info.setText("")

    def _show_result(self, sr: SessionResult) -> None:
        """結果は画面を切り替えず、表示窓の右側の判定欄に出す。"""
        r = sr.result
        self.showing_result = True
        self.m_disp.set("")          # 出力は OFF なので CV / CC ランプは消す
        self.res_big.setText("OK" if r.ok else "NG")
        self.res_big.setStyleSheet(f"color: {T.LED if r.ok else T.NG_LED};")
        self.res_reason.setText("" if r.ok else r.reason)
        self.res_reason.setStyleSheet(f"color: {T.NG_LED};")
        self.res_info.setText(r.detail if (r.detail and not r.ok) else "")
        self.display.setStyleSheet(f"QFrame#display {{ border: 6px solid {T.OK if r.ok else T.NG}; }}")
        self.res_warn.setText("\n".join(sr.warnings))
        self.res_warn.setVisible(bool(sr.warnings))
        # 結果を確認するまで入力はロックしたまま
        self.lot_edit.setReadOnly(True)
        self.serial_edit.setReadOnly(True)
        self.recipe_combo.setEnabled(False)
        self.start_btn.setVisible(False)
        self.stop_btn.setVisible(False)
        self.confirm_btn.setVisible(True)
        self.update_start_enabled()
        self.hint_label.setText("電源の出力は OFF です。電池を外してから［確認］を押してください。" if r.ok else
                                "この電池は出荷せず、NG 品として分けてください。")
        self.confirm_btn.setFocus()
        if r.ok:
            buzzer.beep_ok()
        else:
            buzzer.beep_ng()

    def on_confirm_clicked(self) -> None:
        """F-07: 待機状態に戻し、製造番号の欄を空にしてカーソルを移す。"""
        self.showing_result = False
        self._clear_judge()
        self.display.setStyleSheet("")
        self.res_warn.setVisible(False)
        self.confirm_btn.setVisible(False)
        self.start_btn.setVisible(True)
        self.stop_btn.setVisible(True)
        self.lot_edit.setReadOnly(False)
        self.serial_edit.setReadOnly(False)
        self.recipe_combo.setEnabled(True)
        self.serial_edit.clear()
        self.serial_edit.setFocus()
        self.update_start_enabled()

    # ================================================================ 終了（8章 信頼性）
    def shutdown_power_supply(self) -> None:
        if self.session is not None:   # 通常は起きない（閉じる前に充電を止めている）
            log.warning("充電中に終了します。充電を止めます")
            self.session.request_stop()
            if self.worker is not None:
                self.worker.join(timeout=10)
            self.session = None
        if self.psu is not None:
            self.psu.output_off_safely()
            self.psu.close()
            self.psu = None

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.session is not None:
            if self.closing:
                event.ignore()
                return
            if not self.ask_yes_no("終了の確認", "充電中です。充電を止めて（出力 OFF・NG／手動停止）終了しますか？"):
                event.ignore()
                return
            log.info("充電中にウィンドウを閉じました（手動停止）")
            self.closing = True
            self.session.request_stop()
            event.ignore()   # 充電の後始末（出力 OFF・CSV）が済んだら _on_finished から閉じ直す
            return
        self.closing = True
        self._save_state()
        self.shutdown_power_supply()
        log.info("アプリを終了します")
        event.accept()
