"""作業者画面（7章、F-01〜F-09）。"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QFont
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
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

log = logging.getLogger(__name__)

CONNECT_ERROR_TEXT = "電源に接続できません。電源の電源とケーブルを確認してください"

GREEN = "#1b8a3a"
RED = "#c62828"
GRAY = "#666666"
ORANGE = "#b36b00"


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


def _font(pt: int, bold: bool = False) -> QFont:
    f = QFont()
    f.setPointSize(pt)
    f.setBold(bold)
    return f


def format_elapsed(sec: float) -> str:
    s = int(round(sec))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


class ValueDisplay(QFrame):
    """数値表示 1 つ（見出し＋大きな数値＋単位）。"""

    def __init__(self, title: str, unit: str) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        t = QLabel(title)
        t.setFont(_font(14))
        self.value = QLabel("---")
        self.value.setFont(_font(40, True))   # 7章: 数値表示は 36pt 以上
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        u = QLabel(unit)
        u.setFont(_font(18))
        row = QHBoxLayout()
        row.addWidget(self.value, 1)
        row.addWidget(u)
        lay.addWidget(t)
        lay.addLayout(row)

    def set(self, text: str) -> None:
        self.value.setText(text)


class IdLineEdit(QLineEdit):
    """ロット番号・製造番号の入力欄。日本語入力（IME）を無効にして半角だけ入るようにする。"""

    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        self.setInputMethodHints(Qt.InputMethodHint.ImhLatinOnly | Qt.InputMethodHint.ImhNoPredictiveText)
        self.setFont(_font(26))
        self.setMinimumWidth(320)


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
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.stack.addWidget(self._build_main_page())
        self.stack.addWidget(self._build_result_page())

    def _build_main_page(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setSpacing(8)

        # --- 接続状態
        box = QGroupBox("電源")
        box.setFont(_font(12))
        h = QHBoxLayout(box)
        self.conn_label = QLabel("接続中…")
        self.conn_label.setFont(_font(18, True))
        self.idn_label = QLabel("")
        self.idn_label.setFont(_font(12))
        self.idn_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.reconnect_btn = QPushButton("再接続")
        self.reconnect_btn.setFont(_font(16))
        self.reconnect_btn.clicked.connect(self.connect_power_supply)
        self.reconnect_btn.setVisible(False)
        v = QVBoxLayout()
        v.addWidget(self.conn_label)
        v.addWidget(self.idn_label)
        h.addLayout(v, 1)
        h.addWidget(self.reconnect_btn)
        root.addWidget(box)

        # --- レシピ
        box = QGroupBox("レシピ")
        box.setFont(_font(12))
        g = QGridLayout(box)
        self.recipe_combo = QComboBox()
        self.recipe_combo.setFont(_font(22))
        self.recipe_combo.setMinimumWidth(360)
        self.recipe_combo.currentIndexChanged.connect(self._on_recipe_changed)
        self.recipe_detail = QLabel("")
        self.recipe_detail.setFont(_font(14))
        self.recipe_detail.setWordWrap(True)
        self.recipe_warn = QLabel("")
        self.recipe_warn.setFont(_font(12))
        self.recipe_warn.setWordWrap(True)
        self.recipe_warn.setStyleSheet(f"color: {ORANGE};")
        self.recipe_warn.setVisible(False)
        g.addWidget(self.recipe_combo, 0, 0)
        g.addWidget(self.recipe_detail, 0, 1)
        g.addWidget(self.recipe_warn, 1, 0, 1, 2)
        g.setColumnStretch(1, 1)
        root.addWidget(box)

        # --- ロット番号・製造番号
        box = QGroupBox("ロット番号・製造番号")
        box.setFont(_font(12))
        h = QHBoxLayout(box)
        lot_l = QLabel("ロット番号")
        lot_l.setFont(_font(18))
        self.lot_edit = IdLineEdit()
        self.lot_edit.setText(str(self.state.get("lot", "")))
        self.lot_edit.textChanged.connect(self._on_id_changed)
        self.lot_edit.editingFinished.connect(self._save_state)
        ser_l = QLabel("製造番号")
        ser_l.setFont(_font(18))
        self.serial_edit = IdLineEdit()
        self.serial_edit.textChanged.connect(self._on_id_changed)
        # バーコードリーダーは最後に Enter を送る。全選択しておけば読み直しで上書きされる（Q-12: 自動スタートはしない）
        self.serial_edit.returnPressed.connect(self.serial_edit.selectAll)
        self.lot_edit.returnPressed.connect(self.serial_edit.setFocus)
        h.addWidget(lot_l)
        h.addWidget(self.lot_edit, 1)
        h.addSpacing(24)
        h.addWidget(ser_l)
        h.addWidget(self.serial_edit, 1)
        root.addWidget(box)

        # --- 数値表示
        h = QHBoxLayout()
        self.v_disp = ValueDisplay("電圧", "V")
        self.i_disp = ValueDisplay("電流", "A")
        self.q_disp = ValueDisplay("充電容量", "mAh")
        self.t_disp = ValueDisplay("経過時間", "")
        self.m_disp = ValueDisplay("モード", "")
        for w in (self.v_disp, self.i_disp, self.q_disp, self.t_disp, self.m_disp):
            h.addWidget(w, 1 if w is not self.m_disp else 0)
        root.addLayout(h)

        # --- グラフ（電圧: 左軸、電流: 右軸）
        root.addWidget(self._build_plot(), 1)

        # --- スタート / 停止
        h = QHBoxLayout()
        self.hint_label = QLabel("")
        self.hint_label.setFont(_font(16, True))
        self.hint_label.setStyleSheet(f"color: {RED};")
        self.hint_label.setWordWrap(True)
        self.start_btn = QPushButton("スタート")
        self.start_btn.setFont(_font(28, True))
        self.start_btn.setMinimumSize(240, 80)
        self.start_btn.setStyleSheet(
            f"QPushButton:enabled {{ background: {GREEN}; color: white; }}"
            "QPushButton:disabled { background: #cccccc; color: #888888; }")
        self.start_btn.clicked.connect(self.on_start_clicked)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setFont(_font(28, True))
        self.stop_btn.setMinimumSize(240, 80)
        self.stop_btn.setStyleSheet(
            f"QPushButton:enabled {{ background: {RED}; color: white; }}"
            "QPushButton:disabled { background: #cccccc; color: #888888; }")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.on_stop_clicked)
        h.addWidget(self.hint_label, 1)
        h.addWidget(self.start_btn)
        h.addWidget(self.stop_btn)
        root.addLayout(h)
        return page

    def _build_plot(self) -> QWidget:
        pg.setConfigOptions(antialias=True, background="w", foreground="k")
        self.plot = pg.PlotWidget()
        self.plot.setMinimumHeight(180)
        p1 = self.plot.getPlotItem()
        p1.showGrid(x=True, y=True, alpha=0.3)
        p1.setLabel("bottom", "経過時間", units="s")
        p1.setLabel("left", "電圧", units="V", color="#1f5fbf")
        p1.showAxis("right")
        p1.setLabel("right", "電流", units="A", color="#d9480f")
        self.vb2 = pg.ViewBox()
        p1.scene().addItem(self.vb2)
        p1.getAxis("right").linkToView(self.vb2)
        self.vb2.setXLink(p1)
        self.v_curve = p1.plot(pen=pg.mkPen("#1f5fbf", width=2), name="電圧")
        self.i_curve = pg.PlotCurveItem(pen=pg.mkPen("#d9480f", width=2), name="電流")
        self.vb2.addItem(self.i_curve)

        def sync() -> None:
            self.vb2.setGeometry(p1.vb.sceneBoundingRect())
            self.vb2.linkedViewChanged(p1.vb, self.vb2.XAxis)

        p1.vb.sigResized.connect(sync)
        self._xs: list[float] = []
        self._vs: list[float] = []
        self._is: list[float] = []
        return self.plot

    def _build_result_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("resultBg")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.result_page = page
        lay = QVBoxLayout(page)
        lay.setContentsMargins(40, 30, 40, 30)
        self.res_big = QLabel("")
        self.res_big.setFont(_font(160, True))
        self.res_big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.res_reason = QLabel("")
        self.res_reason.setFont(_font(40, True))
        self.res_reason.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.res_reason.setWordWrap(True)
        self.res_ids = QLabel("")
        self.res_ids.setFont(_font(28))
        self.res_ids.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.res_info = QLabel("")
        self.res_info.setFont(_font(22))
        self.res_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.res_info.setWordWrap(True)
        self.res_warn = QLabel("")
        self.res_warn.setFont(_font(18, True))
        self.res_warn.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.res_warn.setWordWrap(True)
        self.res_warn.setStyleSheet("background: #fff3c4; color: #5a3d00; padding: 8px;")
        self.confirm_btn = QPushButton("確認")
        self.confirm_btn.setFont(_font(32, True))
        self.confirm_btn.setMinimumSize(320, 100)
        self.confirm_btn.clicked.connect(self.on_confirm_clicked)
        lay.addStretch(1)
        for w in (self.res_big, self.res_reason, self.res_ids, self.res_info, self.res_warn):
            lay.addWidget(w)
        lay.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.confirm_btn)
        row.addStretch(1)
        lay.addLayout(row)
        return page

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
            self.recipe_warn.setStyleSheet(f"color: {RED}; font-weight: bold;")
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
        if r is None:
            self.recipe_detail.setText("")
            return
        self.recipe_detail.setText(
            f"CV 電圧 {r.cv_voltage_V:.3f} V　CC 電流 {r.cc_current_A:.3f} A　終了電流 {r.term_current_A:.3f} A　"
            f"OVP {r.ovp_V:.3f} V\n"
            f"タイマー上限 {r.timer_limit_min:g} 分　充電容量上限 {r.capacity_limit_mAh:g} mAh　"
            f"開始電圧 {r.start_voltage_min_V:.3f}〜{r.start_voltage_max_V:.3f} V　"
            f"（レシピファイル版 {self.book.file_version}）")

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
            edit.setStyleSheet(f"border: 3px solid {RED};" if bad else "")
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

    # ================================================================ 接続（F-01）
    def _set_conn_status(self, text: str, color: str, idn: str = "") -> None:
        self.conn_label.setText(text)
        self.conn_label.setStyleSheet(f"color: {color};")
        self.idn_label.setText(idn)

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
    def _show_result(self, sr: SessionResult) -> None:
        r = sr.result
        color = GREEN if r.ok else RED
        self.result_page.setStyleSheet(f"QWidget#resultBg {{ background: {color}; }}")
        for w in (self.res_big, self.res_reason, self.res_ids, self.res_info):
            w.setStyleSheet("color: white; background: transparent;")
        self.res_big.setText("OK" if r.ok else "NG")
        self.res_reason.setText("" if r.ok else r.reason)
        self.res_reason.setVisible(not r.ok)
        lot, serial = self.lot_edit.text().strip(), self.serial_edit.text().strip()
        self.res_ids.setText(f"ロット番号 {lot}　　製造番号 {serial}")
        self.res_info.setText(f"充電時間 {format_elapsed(r.duration_s)}　　充電容量 {r.capacity_mAh:.1f} mAh"
                              + (f"\n{r.detail}" if (r.detail and not r.ok) else ""))
        self.res_warn.setText("\n".join(sr.warnings))
        self.res_warn.setVisible(bool(sr.warnings))
        self.stack.setCurrentIndex(1)
        self.confirm_btn.setFocus()
        if r.ok:
            buzzer.beep_ok()
        else:
            buzzer.beep_ng()

    def on_confirm_clicked(self) -> None:
        """F-07: 待機画面に戻り、製造番号の欄を空にしてカーソルを移す。"""
        self.stack.setCurrentIndex(0)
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
