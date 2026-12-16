"""充電シーケンスと終了・異常判定（F-04, F-05, F-09, 9章）。

画面や CSV には依存しない。時計と待ち方を差し替えられるので、模擬電源と組み合わせて
仮想時間で自動テストできる。
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Protocol

from .device.models import MODE_CV
from .device.psu import Measurement, PowerSupply
from .device.transport import CommError
from .recipes import Recipe

log = logging.getLogger(__name__)

PERIOD_S = 1.0               # 測定周期
START_CHECK_DELAY_S = 2.0    # F-05: 出力 ON から 2 秒後の電圧で開始前チェック
TERM_HOLD_S = 5.0            # 9章: CV で電流 ≦ 終了電流 が 5 秒続いたら正常終了
TIMING_TOL_S = 0.25         # 測定周期のゆらぎ（±0.2 秒）を見込んだ余裕
OVERVOLTAGE_MARGIN_V = 0.05  # Q-07: 電圧異常 = CV 電圧 + 0.05 V 超
COMM_FAIL_LIMIT = 3          # 9章: 3 回続けて応答なしで通信異常

# 終了理由（summary CSV にこの文言で書く）
REASON_OK = "終了電流到達"
REASON_TIMER = "タイマー超過"
REASON_CAPACITY = "容量超過"
REASON_OVERVOLTAGE = "電圧異常"
REASON_START_VOLTAGE = "開始電圧範囲外"
REASON_COMM = "通信異常"
REASON_MANUAL = "手動停止"
REASON_SETTING = "設定確認エラー"   # 仕様への追加: 設定値の読み戻しが食い違った
REASON_INTERNAL = "アプリ異常"      # 仕様への追加: 想定外の例外


@dataclass(frozen=True)
class Sample:
    time: datetime
    elapsed_s: float
    voltage: float
    current: float
    capacity_mAh: float
    mode: str


@dataclass
class ChargeResult:
    ok: bool
    reason: str
    start_time: datetime
    end_time: datetime
    duration_s: float
    capacity_mAh: float
    start_voltage: float | None
    end_voltage: float | None
    end_current: float | None
    output_off_sent: bool
    detail: str = ""


class Waiter(Protocol):
    def wait(self, timeout: float) -> bool:
        """timeout 秒待つ。停止を求められたら True を返す（すぐに戻ってよい）。"""

    def set(self) -> None:
        """停止を求める。"""


class ChargeEngine:
    def __init__(self, psu: PowerSupply, recipe: Recipe, *,
                 clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = datetime.now,
                 waiter: Waiter | None = None,
                 start_time: datetime | None = None,
                 on_sample: Callable[[Sample], None] | None = None) -> None:
        self.psu = psu
        self.recipe = recipe
        self.clock = clock
        self.now = now
        self.waiter: Waiter = waiter or threading.Event()
        self.start_time = start_time
        self.on_sample = on_sample

    def request_stop(self) -> None:
        """［停止］ボタン・ウィンドウを閉じるとき。どのスレッドから呼んでもよい。"""
        self.waiter.set()

    def run(self) -> ChargeResult:
        r = self.recipe
        start_dt = self.start_time or self.now()
        st = _RunState()
        reason, detail = REASON_INTERNAL, ""
        log.info("充電開始: レシピ %s (CV %.3f V, CC %.3f A, 終了 %.3f A, OVP %.3f V)",
                 r.name, r.cv_voltage_V, r.cc_current_A, r.term_current_A, r.ovp_V)
        try:
            reason, detail = self._run(st)
        except Exception as e:  # 想定外でも必ず出力 OFF してから結果を返す
            log.exception("充電中に想定外のエラー")
            reason, detail = REASON_INTERNAL, str(e)
        finally:
            off = self.psu.output_off_safely()   # F-04-6: 必ず出力 OFF してから結果を表示
        end_dt = self.now()
        duration = (st.t_last - st.t0) if st.t0 is not None else 0.0
        res = ChargeResult(
            ok=(reason == REASON_OK), reason=reason, start_time=start_dt, end_time=end_dt,
            duration_s=duration, capacity_mAh=st.capacity, start_voltage=st.start_voltage,
            end_voltage=st.last.voltage if st.last else None,
            end_current=st.last.current if st.last else None,
            output_off_sent=off, detail=detail,
        )
        log.info("充電終了: %s / %s (%.0f s, %.2f mAh)%s%s", "OK" if res.ok else "NG", reason,
                 duration, st.capacity, f" 詳細: {detail}" if detail else "",
                 "" if off else " ※出力 OFF を送れていません")
        return res

    # ------------------------------------------------------------
    def _run(self, st: "_RunState") -> tuple[str, str]:
        r = self.recipe
        if self.waiter.wait(0):
            return REASON_MANUAL, ""
        try:
            self.psu.output(False)
            self.psu.configure(r.cv_voltage_V, r.cc_current_A, r.ovp_V)
            problems = self.psu.verify_settings(r.cv_voltage_V, r.cc_current_A, r.ovp_V)
            if problems:
                return REASON_SETTING, " / ".join(problems)
            self.psu.output(True)
        except CommError as e:
            return REASON_COMM, str(e)
        st.t0 = st.t_last = self.clock()

        k = 0
        fails = 0
        term_since: float | None = None
        while True:
            k += 1
            target = st.t0 + k * PERIOD_S
            now = self.clock()
            if now > target + PERIOD_S:  # 大きく遅れたら次の周期に合わせ直す
                k = math.floor((now - st.t0) / PERIOD_S) + 1
                target = st.t0 + k * PERIOD_S
            if self.waiter.wait(max(0.0, target - self.clock())):
                return REASON_MANUAL, ""

            try:
                m: Measurement = self.psu.measure()
            except CommError as e:
                fails += 1
                term_since = None
                log.warning("測定失敗（%d 回連続）: %s", fails, e)
                if fails >= COMM_FAIL_LIMIT:
                    return REASON_COMM, str(e)
                continue
            fails = 0

            t = self.clock()
            # 充電容量 [mAh] = Σ 電流 [A] × 測定間隔の実測値 [s] ÷ 3.6
            st.capacity += m.current * (t - st.t_last) / 3.6
            st.t_last = t
            elapsed = t - st.t0
            sample = Sample(self.now(), elapsed, m.voltage, m.current, st.capacity, m.mode)
            st.last = sample
            if self.on_sample:
                try:
                    self.on_sample(sample)
                except Exception:
                    log.exception("測定値の通知でエラー（充電は続行）")

            # F-05: 開始前チェック。それまでは電圧異常を見ない（SOC の高い電池を
            # 「開始電圧範囲外」として正しく分類するため。OVP は電源側で効いている）
            if st.start_voltage is None:
                if elapsed < START_CHECK_DELAY_S - TIMING_TOL_S:
                    continue
                st.start_voltage = m.voltage
                if not (r.start_voltage_min_V <= m.voltage <= r.start_voltage_max_V):
                    return REASON_START_VOLTAGE, (
                        f"{m.voltage:.4f} V（範囲 {r.start_voltage_min_V:.3f}〜{r.start_voltage_max_V:.3f} V）")

            if m.voltage > r.cv_voltage_V + OVERVOLTAGE_MARGIN_V:
                return REASON_OVERVOLTAGE, f"{m.voltage:.4f} V"
            if st.capacity >= r.capacity_limit_mAh:
                return REASON_CAPACITY, f"{st.capacity:.2f} mAh"
            if elapsed >= r.timer_limit_min * 60:
                return REASON_TIMER, f"{elapsed:.0f} s"

            if m.mode == MODE_CV and m.current <= r.term_current_A:
                if term_since is None:
                    term_since = t
                if t - term_since >= TERM_HOLD_S - TIMING_TOL_S:
                    return REASON_OK, ""
            else:
                term_since = None


class _RunState:
    def __init__(self) -> None:
        self.t0: float | None = None
        self.t_last: float = 0.0
        self.capacity = 0.0
        self.start_voltage: float | None = None
        self.last: Sample | None = None
