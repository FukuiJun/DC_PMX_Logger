"""充電シーケンスの自動テスト（AC-09, AC-10, AC-11 ほか）。模擬電源・仮想時間で動かす。"""

from __future__ import annotations

import pytest

from psu_charger import charger as C
from psu_charger.charger import ChargeEngine

from .conftest import VirtualClock, make_recipe, make_sim_psu


def run(clock, psu, recipe, samples=None):
    eng = ChargeEngine(psu, recipe, clock=clock, now=clock.now, waiter=clock,
                       on_sample=(samples.append if samples is not None else None))
    return eng.run()


def test_normal_end_ok_and_output_off(clock):
    """AC-09: 電流が終了電流以下になってから 5〜6 秒で出力 OFF・OK。"""
    psu, sim = make_sim_psu(clock)
    recipe = make_recipe()
    samples = []
    res = run(clock, psu, recipe, samples)

    assert res.ok and res.reason == C.REASON_OK
    assert sim.output is False
    assert res.output_off_sent
    # 電流が終了電流を下回った時刻（直前の測定と最初に下回った測定の間）から終了までの時間
    first_below = next(i for i, s in enumerate(samples)
                       if s.mode == "CV" and s.current <= recipe.term_current_A)
    t_above = samples[first_below - 1].elapsed_s
    t_below = samples[first_below].elapsed_s
    end = samples[-1].elapsed_s
    assert 5.0 - 0.01 <= end - t_below <= 5.0 + 0.01
    assert end - t_above <= 6.0 + 0.01
    # CC → CV の順に推移し、電圧は CV 電圧 +0.05 V を超えない
    assert samples[0].mode == "CC"
    assert max(s.voltage for s in samples) <= recipe.cv_voltage_V + 1e-6
    # 開始時電圧は出力 ON から 2 秒後の値
    assert res.start_voltage == pytest.approx(samples[1].voltage)
    assert res.end_current <= recipe.term_current_A
    # 1 秒周期
    gaps = [b.elapsed_s - a.elapsed_s for a, b in zip(samples, samples[1:])]
    assert all(abs(g - 1.0) < 1e-6 for g in gaps)


def test_term_counter_resets_when_current_rises(clock):
    """終了電流以下が途切れたら数え直す。"""
    psu, sim = make_sim_psu(clock)
    recipe = make_recipe()
    bumped = {"done": False}

    def on_sample(s):
        # 最初に終了電流以下になってから 3 秒後に一瞬電流を戻す（電池の電圧を下げる）
        if not bumped["done"] and s.mode == "CV" and s.current <= recipe.term_current_A:
            bumped.setdefault("t", s.elapsed_s)
            if s.elapsed_s - bumped["t"] >= 3:
                sim.battery.soc -= 0.002
                bumped["done"] = True
                bumped["bump_at"] = s.elapsed_s

    eng = ChargeEngine(psu, recipe, clock=clock, now=clock.now, waiter=clock, on_sample=on_sample)
    res = eng.run()
    assert res.ok
    assert res.duration_s - bumped["t"] > 6


@pytest.mark.parametrize("jitter", [0.0, 0.15])
def test_capacity_integration_accuracy(jitter):
    """AC-11: 0.500 A 一定で 3600 秒 → 500 mAh ±0.5%（測定間隔がゆらいでも実測間隔で積算する）。"""
    clock = VirtualClock(jitter=jitter)
    psu, sim = make_sim_psu(clock, capacity_mAh=1e9, soc=0.15)
    sim.faults.current_override_A = 0.500
    recipe = make_recipe(timer_limit_min=60, capacity_limit_mAh=1e6)
    res = run(clock, psu, recipe)
    assert res.reason == C.REASON_TIMER
    expected = 0.5 * res.duration_s / 3.6
    assert res.capacity_mAh == pytest.approx(expected, rel=1e-6)
    assert res.capacity_mAh == pytest.approx(500.0, rel=0.005)


def test_timer_exceeded(clock):
    psu, sim = make_sim_psu(clock)
    res = run(clock, psu, make_recipe(timer_limit_min=1))
    assert not res.ok and res.reason == C.REASON_TIMER
    assert 60 <= res.duration_s < 61
    assert sim.output is False


def test_capacity_exceeded(clock):
    psu, sim = make_sim_psu(clock)
    res = run(clock, psu, make_recipe(capacity_limit_mAh=10))
    assert not res.ok and res.reason == C.REASON_CAPACITY
    assert res.capacity_mAh >= 10
    assert sim.output is False


def test_overvoltage(clock):
    psu, sim = make_sim_psu(clock)
    clock.hooks.append((20, lambda: setattr(sim.faults, "voltage_offset_V", 0.3)))
    res = run(clock, psu, make_recipe())
    assert not res.ok and res.reason == C.REASON_OVERVOLTAGE
    assert 20 <= res.duration_s <= 21.01
    assert sim.output is False


def test_overvoltage_just_below_margin_is_ok(clock):
    """CV 電圧 + 0.05 V ちょうどは異常にしない（＞ で判定）。"""
    psu, sim = make_sim_psu(clock)
    recipe = make_recipe()
    clock.hooks.append((20, lambda: setattr(sim.faults, "voltage_offset_V", 0.049)))
    res = run(clock, psu, recipe)
    assert res.reason != C.REASON_OVERVOLTAGE


def test_start_voltage_too_low(clock):
    """過放電電池（下限未満）。"""
    psu, sim = make_sim_psu(clock, soc=0.0)
    res = run(clock, psu, make_recipe(start_voltage_min_V=3.2))
    assert not res.ok and res.reason == C.REASON_START_VOLTAGE
    assert sim.output is False
    assert 2.0 <= res.duration_s < 2.5


def test_start_voltage_too_high_is_start_voltage_not_overvoltage(clock):
    """SOC 30% 超の電池は「開始電圧範囲外」（電圧異常ではない）。"""
    psu, sim = make_sim_psu(clock, soc=0.5)
    res = run(clock, psu, make_recipe())
    assert not res.ok and res.reason == C.REASON_START_VOLTAGE
    assert res.start_voltage > 3.7


def test_battery_not_connected(clock):
    """AC-12 相当: 電池未接続は電圧が CV 電圧に張り付き「開始電圧範囲外」。"""
    psu, sim = make_sim_psu(clock, connected=False)
    res = run(clock, psu, make_recipe())
    assert not res.ok and res.reason == C.REASON_START_VOLTAGE
    assert res.start_voltage == pytest.approx(3.75)


def test_comm_failure(clock):
    """3 回続けて応答なしで通信異常（AC-13 の判定ロジック）。"""
    psu, sim = make_sim_psu(clock)
    clock.hooks.append((10.5, lambda: setattr(sim.faults, "no_response", True)))
    res = run(clock, psu, make_recipe())
    assert not res.ok and res.reason == C.REASON_COMM
    assert res.duration_s == pytest.approx(10, abs=0.01)   # 最後に測れた時刻
    assert res.output_off_sent is False                     # 応答がないので OFF も送れない


def test_comm_glitch_recovers(clock):
    """2 回だけ応答がなくても充電は続く。"""
    psu, sim = make_sim_psu(clock)
    clock.hooks.append((10.5, lambda: setattr(sim.faults, "no_response", True)))
    clock.hooks.append((12.5, lambda: setattr(sim.faults, "no_response", False)))
    res = run(clock, psu, make_recipe(timer_limit_min=1))
    assert res.reason == C.REASON_TIMER


def test_manual_stop(clock):
    psu, sim = make_sim_psu(clock)
    clock.hooks.append((30.3, clock.set))
    res = run(clock, psu, make_recipe())
    assert not res.ok and res.reason == C.REASON_MANUAL
    assert sim.output is False
    assert 30 <= res.duration_s <= 31


def test_stop_before_start(clock):
    psu, sim = make_sim_psu(clock)
    clock.stopped = True
    res = run(clock, psu, make_recipe())
    assert res.reason == C.REASON_MANUAL
    assert sim.output is False
    assert not any(cmd.startswith("OUTP ON") for cmd in sim.log)


def test_settings_are_sent_and_verified(clock):
    psu, sim = make_sim_psu(clock)
    run(clock, psu, make_recipe(timer_limit_min=1))
    assert "VOLT 3.750" in sim.log and "CURR 0.500" in sim.log and "VOLT:PROT 3.900" in sim.log
    # 出力 ON より前に設定と読み戻しが済んでいる
    on = sim.log.index("OUTP ON")
    assert sim.log.index("VOLT 3.750") < on and sim.log.index("VOLT?") < on


def test_setting_mismatch_does_not_turn_on(clock):
    psu, sim = make_sim_psu(clock)
    orig = sim.handle

    def ignore_volt(line):
        if line.startswith("VOLT "):
            sim.log.append(line)
            return None
        return orig(line)

    sim.handle = ignore_volt
    res = run(clock, psu, make_recipe())
    assert res.reason == C.REASON_SETTING
    assert "OUTP ON" not in sim.log


def test_unexpected_exception_still_turns_output_off(clock):
    psu, sim = make_sim_psu(clock)
    orig = psu.measure
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        if calls["n"] == 5:
            raise RuntimeError("想定外")
        return orig()

    psu.measure = boom
    res = run(clock, psu, make_recipe())
    assert res.reason == C.REASON_INTERNAL
    assert sim.output is False
