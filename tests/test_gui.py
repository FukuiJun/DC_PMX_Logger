"""作業者画面のテスト（offscreen）。AC-04, AC-05, AC-07 と、スタート〜結果〜確認の流れ。"""

from __future__ import annotations

import csv
import shutil
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from psu_charger.gui import main_window as mw  # noqa: E402
from psu_charger.gui.main_window import AppContext, MainWindow  # noqa: E402

from .conftest import VirtualClock, make_sim_psu  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def quiet_buzzer(monkeypatch):
    monkeypatch.setattr(mw.buzzer, "beep_ok", lambda: None)
    monkeypatch.setattr(mw.buzzer, "beep_ng", lambda: None)


@pytest.fixture
def app_dir(tmp_path):
    (tmp_path / "config.ini").write_text(
        (ROOT / "config.ini").read_text(encoding="utf-8").replace("interface = usb ", "interface = sim "),
        encoding="utf-8")
    shutil.copy(ROOT / "recipes.json", tmp_path / "recipes.json")
    return tmp_path


def pump(qapp, until, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def make_window(qapp, app_dir, clock=None, connect=True):
    kwargs = dict(clock=clock, waiter=clock, now=clock.now) if clock else {}
    w = MainWindow(AppContext(app_dir), auto_connect=False, session_kwargs=kwargs)
    w.asked: list[str] = []
    w.answer = False
    w.errors: list[str] = []

    def ask(title, text):
        w.asked.append(text)
        return w.answer

    w.ask_yes_no = ask
    w.show_error = lambda title, text: w.errors.append(text)
    if connect:
        psu, sim = make_sim_psu(clock or VirtualClock(), capacity_mAh=200)
        w.set_power_supply(psu)
        w.sim = sim
    return w


def close_window(qapp, w):
    w.answer = True
    w.close()
    pump(qapp, lambda: w.session is None, 15)


def test_start_enabled_only_when_inputs_valid(qapp, app_dir):
    """AC-05: 空欄・使えない文字ではスタートを押せない。"""
    w = make_window(qapp, app_dir)
    w.lot_edit.setText("")
    w.serial_edit.setText("000123")
    assert not w.start_btn.isEnabled() and "ロット番号" in w.hint_label.text()
    w.lot_edit.setText("L2612A")
    w.serial_edit.setText("")
    assert not w.start_btn.isEnabled() and "製造番号" in w.hint_label.text()
    w.serial_edit.setText("0001 23")
    assert not w.start_btn.isEnabled()
    w.serial_edit.setText("０００１２３")
    assert not w.start_btn.isEnabled()
    w.serial_edit.setText("000123")
    assert w.start_btn.isEnabled() and w.hint_label.text() == ""
    close_window(qapp, w)


def test_not_connected_cannot_start(qapp, app_dir):
    """AC-02 の画面側: 電源に接続できなければスタートを押せず、再接続ボタンが出る。"""
    w = make_window(qapp, app_dir, connect=False)
    w._on_connect_failed("応答なし")
    w.lot_edit.setText("L1")
    w.serial_edit.setText("1")
    assert not w.start_btn.isEnabled()
    assert w.reconnect_btn.isVisibleTo(w)
    assert w.conn_label.text() == mw.CONNECT_ERROR_TEXT
    close_window(qapp, w)


@pytest.mark.parametrize("content", [None, "{broken"])
def test_recipes_missing_or_broken_cannot_start(qapp, app_dir, content):
    """AC-04"""
    p = app_dir / "recipes.json"
    if content is None:
        p.unlink()
    else:
        p.write_text(content, encoding="utf-8")
    w = make_window(qapp, app_dir)
    w.lot_edit.setText("L1")
    w.serial_edit.setText("1")
    assert not w.start_btn.isEnabled()
    assert w.recipe_combo.count() == 0
    assert w.recipe_warn.isVisibleTo(w) and "recipes.json" in w.recipe_warn.text()
    close_window(qapp, w)


def test_log_dir_not_writable_cannot_start(qapp, app_dir):
    """9章: ログ保存先に書けない（フォルダがない）ときはスタート前に検出。"""
    cfg = app_dir / "config.ini"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("log_dir = log ", f"log_dir = {app_dir / 'nothing'} "),
                   encoding="utf-8")
    w = make_window(qapp, app_dir)
    w.lot_edit.setText("L1")
    w.serial_edit.setText("1")
    assert not w.start_btn.isEnabled() and "ログ保存先" in w.hint_label.text()
    close_window(qapp, w)


def test_lot_and_recipe_are_remembered(qapp, app_dir):
    """AC-06 の自動確認分: 再起動してもロット番号と選んだレシピが残る。"""
    w = make_window(qapp, app_dir)
    w.lot_edit.setText("L777")
    close_window(qapp, w)
    w2 = make_window(qapp, app_dir)
    assert w2.lot_edit.text() == "L777"
    assert w2.recipe_combo.currentText() == "ModelX_SOC30"
    assert w2.serial_edit.text() == ""
    close_window(qapp, w2)


def run_charge(qapp, w, serial):
    w.serial_edit.setText(serial)
    w.on_start_clicked()
    if w.session is None:
        return False
    assert pump(qapp, lambda: w.session is None, 20)
    return True


def test_full_flow_and_duplicate_check(qapp, app_dir):
    """スタート → OK 表示 → 確認で製造番号が空に。AC-07: OK 済みは確認、NG だけなら確認なし。"""
    clock = VirtualClock()
    w = make_window(qapp, app_dir, clock)
    w.lot_edit.setText("L2612A")

    assert run_charge(qapp, w, "000123")
    # 画面は切り替えず、表示窓の右側に判定を出す。確認までは次を始められない
    assert w.showing_result and w.confirm_btn.isVisibleTo(w) and not w.start_btn.isVisibleTo(w)
    assert w.res_big.text() == "OK"
    assert w.serial_edit.isReadOnly() and w.start_block_reason() is not None
    assert w.v_disp.value.text() != w.v_disp.placeholder     # 最後の値は残る
    assert w.sim.output is False
    w.on_confirm_clicked()
    assert not w.showing_result and w.res_big.text() == "--" and w.serial_edit.text() == ""
    assert w.start_btn.isVisibleTo(w) and not w.confirm_btn.isVisibleTo(w)
    assert w.serial_edit.hasFocus() or not w.isActiveWindow()

    # 同じ製造番号: 確認が出て、「いいえ」なら始まらない
    w.answer = False
    assert not run_charge(qapp, w, "000123")
    assert len(w.asked) == 1 and "充電済み（OK）" in w.asked[0]
    # 「はい」なら充電する（電池は新しいものに交換した想定）
    w.answer = True
    w.sim.battery.soc = 0.10
    assert run_charge(qapp, w, "000123")
    assert w.res_big.text() == "OK"
    w.on_confirm_clicked()

    # NG だけの製造番号は確認なし
    w.sim.battery.connected = False
    assert run_charge(qapp, w, "000555")
    assert w.res_big.text() == "NG" and w.res_reason.text() == "開始電圧範囲外"
    w.on_confirm_clicked()
    w.asked.clear()
    assert run_charge(qapp, w, "000555")
    assert w.asked == []
    w.on_confirm_clicked()

    with open(app_dir / "log" / "L2612A" / "summary_L2612A.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [(r["製造番号"], r["結果"]) for r in rows] == [
        ("000123", "OK"), ("000123", "OK"), ("000555", "NG"), ("000555", "NG")]
    close_window(qapp, w)


def test_inputs_locked_while_charging_and_stop(qapp, app_dir):
    """7章: 充電中は変更不可。F-09: ［停止］で NG / 手動停止。"""
    w = MainWindow(AppContext(app_dir), auto_connect=False)
    w.ask_yes_no = lambda *a: True
    psu, sim = make_sim_psu(time.monotonic, capacity_mAh=200)   # 実時間
    w.set_power_supply(psu)
    w.lot_edit.setText("L1")
    w.serial_edit.setText("S1")
    w.on_start_clicked()
    assert w.session is not None
    assert not w.recipe_combo.isEnabled() and w.lot_edit.isReadOnly() and w.serial_edit.isReadOnly()
    assert not w.start_btn.isEnabled() and w.stop_btn.isEnabled()
    pump(qapp, lambda: w.v_disp.value.text() != w.v_disp.placeholder, 5)
    assert sim.output is True
    w.on_stop_clicked()
    assert pump(qapp, lambda: w.session is None, 5)
    assert sim.output is False
    assert w.res_big.text() == "NG" and w.res_reason.text() == "手動停止"
    w.on_confirm_clicked()
    assert not w.lot_edit.isReadOnly() and w.recipe_combo.isEnabled()
    w.close()


def test_close_while_charging(qapp, app_dir):
    """9章: 充電中に閉じる → 確認 → 出力 OFF してから終了、NG / 手動停止を記録。"""
    w = MainWindow(AppContext(app_dir), auto_connect=False)
    answers = []
    w.ask_yes_no = lambda title, text: (answers.append(text), answers_value[0])[1]
    answers_value = [False]
    psu, sim = make_sim_psu(time.monotonic, capacity_mAh=200)
    w.set_power_supply(psu)
    w.show()
    w.lot_edit.setText("L1")
    w.serial_edit.setText("S2")
    w.on_start_clicked()
    pump(qapp, lambda: sim.output, 3)

    w.close()                      # 「いいえ」→ 閉じない・充電継続
    assert w.isVisible() and w.session is not None and sim.output
    answers_value[0] = True
    w.close()                      # 「はい」→ 停止して閉じる
    assert pump(qapp, lambda: not w.isVisible(), 5)
    assert sim.output is False
    assert w.psu is None
    rows = (app_dir / "log" / "L1" / "summary_L1.csv").read_text(encoding="utf-8-sig").splitlines()
    assert "手動停止" in rows[-1]


def test_segment_font_is_bundled_and_loads(qapp):
    """7 セグメント表示のフォントを同梱し、読み込める（ライセンスファイルも同梱）。"""
    from psu_charger.gui import theme
    assert (theme.FONT_DIR / "OFL.txt").is_file()
    theme.load_fonts()
    assert theme.SEG7 in theme._loaded
    assert theme.seg_font(40).family() == theme.SEG7


def test_segment_digits_are_not_clipped(qapp, app_dir):
    """7 セグメントの数字（経過時間「0:00:00」など）が欄の幅に収まり、見切れない。"""
    from psu_charger.gui import theme
    from psu_charger.gui.main_window import _ghost
    theme.load_fonts()
    w = make_window(qapp, app_dir, VirtualClock())
    w.resize(1440, 940)
    w.show()
    w.t_disp.set("10:59:59")
    w.q_disp.set("1234.5")
    qapp.processEvents()
    for d in (w.v_disp, w.i_disp, w.q_disp, w.t_disp):
        seg = d.value
        need = max(seg._fm.horizontalAdvance(seg.text()), seg._fm.horizontalAdvance(_ghost(seg.text())))
        assert seg.width() >= need, (seg.text(), seg.width(), need)
    close_window(qapp, w)


def test_lamps_follow_state(qapp, app_dir):
    """電源のパネルと同じく、LAN・OUTPUT・CV/CC・ALARM のランプが状態に合わせて点く。"""
    clock = VirtualClock()
    w = make_window(qapp, app_dir, clock)
    assert w.lan_lamp.is_on() and not w.alarm_lamp.is_on() and not w.out_lamp.is_on()
    w._set_charging_ui(True)
    assert w.out_lamp.is_on()
    w._set_charging_ui(False)
    w.m_disp.set("CV")
    assert w.m_disp.cv.is_on() and not w.m_disp.cc.is_on()
    w.m_disp.set("CC")
    assert w.m_disp.cc.is_on() and not w.m_disp.cv.is_on()
    w._on_connect_failed("応答なし")
    assert w.alarm_lamp.is_on() and not w.lan_lamp.is_on()
    close_window(qapp, w)
