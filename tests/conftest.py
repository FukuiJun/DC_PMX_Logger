"""テスト共通: 仮想時計と模擬電源。"""

from __future__ import annotations

import os
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from psu_charger.device.models import GenericScpi  # noqa: E402
from psu_charger.device.psu import PowerSupply  # noqa: E402
from psu_charger.device.simulator import SimBattery, SimPowerSupply, SimTransport  # noqa: E402
from psu_charger.recipes import Recipe  # noqa: E402


class VirtualClock:
    """仮想時間。wait() で時間を進める。jitter を指定すると待ち時間がゆらぐ。"""

    def __init__(self, jitter: float = 0.0, seed: int = 1) -> None:
        self.t = 1000.0
        self.base = datetime(2026, 12, 16, 10, 0, 0)
        self.jitter = jitter
        self.rng = random.Random(seed)
        self.stopped = False
        self.hooks: list = []   # (時刻, 関数) 指定時刻を過ぎたら呼ぶ

    def __call__(self) -> float:
        return self.t

    def now(self) -> datetime:
        return self.base + timedelta(seconds=self.t - 1000.0)

    # Waiter プロトコル
    def wait(self, timeout: float) -> bool:
        if timeout > 0:
            self.t += timeout + (self.rng.uniform(-self.jitter, self.jitter) if self.jitter else 0.0)
        for item in list(self.hooks):
            at, fn = item
            if self.t - 1000.0 >= at:
                self.hooks.remove(item)
                fn()
        return self.stopped

    def set(self) -> None:
        self.stopped = True


@pytest.fixture
def clock():
    return VirtualClock()


def make_recipe(**kw) -> Recipe:
    base = dict(name="ModelX_SOC30", cv_voltage_V=3.750, cc_current_A=0.500, term_current_A=0.025,
                timer_limit_min=120, capacity_limit_mAh=600, start_voltage_min_V=3.000,
                start_voltage_max_V=3.700, ovp_V=3.900)
    base.update(kw)
    return Recipe(**base)


def make_sim_psu(clock, **battery_kw) -> tuple[PowerSupply, SimPowerSupply]:
    bk = dict(capacity_mAh=2000.0, soc=0.10, r_ohm=0.10)
    bk.update(battery_kw)
    sim = SimPowerSupply(battery=SimBattery(**bk), clock=clock)
    psu = PowerSupply(SimTransport(sim), GenericScpi())
    psu.idn = psu.identify()
    return psu, sim
