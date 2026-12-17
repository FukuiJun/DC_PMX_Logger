"""模擬電源（実機なしでのテスト用）。

generic_scpi と同じコマンドに応答し、電池の電圧が充電容量に応じて上がる簡単なモデルを持つ。
  電池: 開放電圧 OCV(SOC) ＋ 内部抵抗 R
  電源: OCV + I_set·R ≦ V_set なら CC、そうでなければ CV（I = (V_set − OCV) / R）

使い方:
  - config.ini で interface = sim にすると、アプリの中で直接動く
  - `python -m psu_charger.device.simulator --port 5025` で TCP サーバとして動かすと、
    interface = lan / lan_ip = 127.0.0.1 で LAN 経路を試せる
"""

from __future__ import annotations

import argparse
import bisect
import logging
import socketserver
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .models import GenericScpi
from .transport import CommError, Transport

log = logging.getLogger(__name__)

# SOC → 開放電圧 [V]（一般的なリチウムイオン電池をおおまかにまねたもの）
DEFAULT_OCV_TABLE = (
    (0.00, 3.00), (0.05, 3.30), (0.10, 3.45), (0.20, 3.60), (0.30, 3.75),
    (0.50, 3.85), (0.70, 3.95), (0.90, 4.10), (1.00, 4.20),
)

SIM_IDN = "SIMULATED,PSU-SIM,SN0001,1.0"


class NoResponse(Exception):
    """模擬的な無応答。"""


@dataclass
class SimBattery:
    capacity_mAh: float = 2000.0
    soc: float = 0.10
    r_ohm: float = 0.10
    connected: bool = True
    ocv_table: tuple = DEFAULT_OCV_TABLE

    def ocv(self) -> float:
        xs = [p[0] for p in self.ocv_table]
        s = min(max(self.soc, xs[0]), xs[-1])
        k = max(1, min(bisect.bisect_left(xs, s), len(xs) - 1))
        (x0, y0), (x1, y1) = self.ocv_table[k - 1], self.ocv_table[k]
        return y0 + (y1 - y0) * (s - x0) / (x1 - x0)


@dataclass
class SimFaults:
    """テストで異常を起こすためのスイッチ。"""
    no_response: bool = False        # 全コマンドに応答しない（ケーブル抜け相当）
    voltage_offset_V: float = 0.0    # 測定電圧に足す値（電圧異常の再現）
    current_override_A: float | None = None   # 測定電流を固定（容量計算の確認用）


@dataclass
class SimPowerSupply:
    battery: SimBattery = field(default_factory=SimBattery)
    clock: Callable[[], float] = time.monotonic
    idn: str = SIM_IDN
    max_step_s: float = 0.05
    faults: SimFaults = field(default_factory=SimFaults)

    def __post_init__(self) -> None:
        self.vset = 0.0
        self.iset = 0.0
        self.ovp = 99.0
        self.output = False
        self.tripped = False
        self.charged_mAh = 0.0
        self._t = self.clock()
        self._lock = threading.Lock()
        self.log: list[str] = []

    # --- 物理モデル ---
    def operating_point(self) -> tuple[float, float, str]:
        b = self.battery
        if not self.output or self.tripped:
            return (b.ocv() if b.connected else 0.0), 0.0, "-"
        if not b.connected:
            return self.vset, 0.0, "CV"
        ocv = b.ocv()
        if self.faults.current_override_A is not None:
            return ocv, self.faults.current_override_A, "CC"
        v_cc = ocv + self.iset * b.r_ohm
        if v_cc <= self.vset:
            return v_cc, self.iset, "CC"
        i = (self.vset - ocv) / b.r_ohm
        if i <= 0:  # 電池のほうが高い（電源は吸い込めない）
            return ocv, 0.0, "CV"
        return self.vset, i, "CV"

    def _advance(self) -> None:
        now = self.clock()
        dt_total = now - self._t
        self._t = now
        while dt_total > 1e-12:
            dt = min(dt_total, self.max_step_s)
            dt_total -= dt
            v, i, _ = self.operating_point()
            if self.output and not self.tripped and v > self.ovp:
                self.tripped = True
                log.info("SIM: OVP が働きました (%.3f V > %.3f V)", v, self.ovp)
                continue
            if i > 0:
                dq = i * dt / 3.6
                self.charged_mAh += dq
                if self.battery.connected and self.faults.current_override_A is None:
                    self.battery.soc += dq / self.battery.capacity_mAh

    # --- SCPI ---
    def handle(self, line: str) -> str | None:
        """1 行のコマンドを処理し、問い合わせなら応答を返す。"""
        with self._lock:
            if self.faults.no_response:
                raise NoResponse()
            self._advance()
            self.log.append(line)
            cmd = line.strip()
            head, _, arg = cmd.partition(" ")
            head = head.upper()
            m = GenericScpi
            if head == "*IDN?":
                return self.idn
            if head in ("*CLS", "*RST"):
                if head == "*RST":
                    self.vset, self.iset, self.output, self.tripped = 0.0, 0.0, False, False
                return None
            if head in ("VOLT", "VOLTAGE"):
                self.vset = float(arg)
                return None
            if head in ("CURR", "CURRENT"):
                self.iset = float(arg)
                return None
            if head in ("VOLT:PROT", "VOLTAGE:PROTECTION"):
                self.ovp = float(arg)
                return None
            if head in ("OUTP", "OUTPUT"):
                on = arg.strip().upper() in ("ON", "1")
                if on and not self.output:
                    self.tripped = False
                self.output = on
                return None
            if head == "VOLT?":
                return f"{self.vset:.4f}"
            if head == "CURR?":
                return f"{self.iset:.4f}"
            if head == "VOLT:PROT?":
                return f"{self.ovp:.4f}"
            if head == "OUTP?":
                return "1" if self.output and not self.tripped else "0"
            v, i, mode = self.operating_point()
            if head == "MEAS:VOLT?":
                return f"{v + self.faults.voltage_offset_V:.4f}"
            if head == "MEAS:CURR?":
                return f"{i:.4f}"
            if head == "STAT:OPER:COND?":
                return str(m.CV_BIT if mode == "CV" else m.CC_BIT if mode == "CC" else 0)
            log.warning("SIM: 未対応のコマンド %r", line)
            return None


class SimTransport(Transport):
    """アプリの中で模擬電源と直接やりとりする通信路。"""

    def __init__(self, sim: SimPowerSupply) -> None:
        super().__init__()
        self.sim = sim
        self.description = "SIM"
        self._pending: str | None = None

    def _send(self, cmd: str) -> None:
        try:
            self._pending = self.sim.handle(cmd)
        except NoResponse:
            self._pending = None
            raise CommError("SIM: 応答なし") from None

    def _recv_line(self) -> str:
        resp, self._pending = self._pending, None
        if resp is None:
            raise CommError("SIM: 応答なし")
        return resp


def make_sim(sim_cfg, clock: Callable[[], float] = time.monotonic) -> SimPowerSupply:
    battery = SimBattery(capacity_mAh=sim_cfg.capacity_mAh, soc=sim_cfg.initial_soc,
                         r_ohm=sim_cfg.r_ohm, connected=sim_cfg.battery_connected)
    return SimPowerSupply(battery=battery, clock=clock)


def make_sim_transport(sim_cfg) -> SimTransport:
    return SimTransport(make_sim(sim_cfg))


# ---------------------------------------------------------------- TCP サーバ

def serve(host: str, port: int, sim: SimPowerSupply) -> None:
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            log.info("SIM: 接続 %s", self.client_address)
            for raw in self.rfile:
                line = raw.decode("ascii", errors="replace").strip()
                if not line:
                    continue
                try:
                    resp = sim.handle(line)
                except NoResponse:
                    continue
                except ValueError:
                    log.warning("SIM: 引数が不正 %r", line)
                    continue
                if resp is not None:
                    self.wfile.write((resp + "\n").encode("ascii"))
            log.info("SIM: 切断 %s", self.client_address)

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with Server((host, port), Handler) as srv:
        print(f"模擬電源を {host}:{port} で待ち受けます（Ctrl+C で終了）")
        srv.serve_forever()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="PSU-Charger 用の模擬電源（TCP）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5025)
    ap.add_argument("--capacity", type=float, default=60.0, help="電池容量 mAh（小さいほど早く終わる）")
    ap.add_argument("--soc", type=float, default=0.10, help="初期 SOC（0〜1）")
    ap.add_argument("--r", type=float, default=0.15, help="内部抵抗 Ω")
    ap.add_argument("--no-battery", action="store_true", help="電池未接続を模擬")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    sim = SimPowerSupply(SimBattery(capacity_mAh=a.capacity, soc=a.soc, r_ohm=a.r, connected=not a.no_battery))
    try:
        serve(a.host, a.port, sim)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
