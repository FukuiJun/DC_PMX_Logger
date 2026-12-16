"""電源の操作（設定・出力 ON/OFF・測定）と接続（F-01）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ..config import AppConfig, DeviceConfig
from .models import PsuModel, get_model
from .transport import CommError, SerialTransport, SocketTransport, Transport

log = logging.getLogger(__name__)

# 設定を読み戻したときに一致とみなす差
READBACK_TOL_V = 0.005
READBACK_TOL_A = 0.005


class ConnectError(Exception):
    """電源に接続できなかった（作業者向けのメッセージを持つ）。"""


@dataclass(frozen=True)
class Measurement:
    voltage: float
    current: float
    mode: str


class PowerSupply:
    def __init__(self, transport: Transport, model: PsuModel) -> None:
        self.transport = transport
        self.model = model
        self.idn = ""

    @property
    def description(self) -> str:
        return self.transport.description

    def _query_float(self, cmd: str) -> float:
        resp = self.transport.query(cmd)
        try:
            return self.model.parse_float(resp)
        except (ValueError, IndexError) as e:
            raise CommError(f"応答を数値として読めません: {cmd} -> {resp!r}") from e

    def identify(self) -> str:
        self.idn = self.transport.query(self.model.idn())
        return self.idn

    def initialize(self) -> None:
        for cmd in self.model.init_commands():
            self.transport.write(cmd)

    def configure(self, cv_V: float, cc_A: float, ovp_V: float) -> None:
        m = self.model
        # OVP を先に CV より上へ設定しておく（順番によっては設定時に保護が働くため）
        self.transport.write(m.set_ovp(ovp_V))
        self.transport.write(m.set_voltage(cv_V))
        self.transport.write(m.set_current(cc_A))

    def verify_settings(self, cv_V: float, cc_A: float, ovp_V: float) -> list[str]:
        """設定値を読み戻して確かめる。食い違いがあれば説明の一覧を返す。"""
        if not self.model.supports_readback:
            return []
        m = self.model
        problems = []
        for label, cmd, want, tol, unit in (
            ("CV 電圧", m.query_voltage_setting(), cv_V, READBACK_TOL_V, "V"),
            ("CC 電流", m.query_current_setting(), cc_A, READBACK_TOL_A, "A"),
            ("OVP", m.query_ovp_setting(), ovp_V, READBACK_TOL_V, "V"),
        ):
            got = self._query_float(cmd)
            if abs(got - want) > tol:
                problems.append(f"{label} 設定 {want:.3f} {unit} に対し電源の値 {got:.3f} {unit}")
        return problems

    def output(self, on: bool) -> None:
        self.transport.write(self.model.output(on))

    def output_off_safely(self, retries: int = 3) -> bool:
        """出力 OFF を最大 retries 回試す。送れたら True。"""
        for i in range(retries):
            try:
                self.output(False)
                return True
            except CommError as e:
                log.warning("出力 OFF 失敗（%d/%d）: %s", i + 1, retries, e)
        log.error("出力 OFF を送れませんでした")
        return False

    def measure(self) -> Measurement:
        m = self.model
        v = self._query_float(m.measure_voltage())
        i = self._query_float(m.measure_current())
        resp = self.transport.query(m.query_mode())
        try:
            mode = m.parse_mode(resp)
        except (ValueError, IndexError) as e:
            raise CommError(f"状態の応答を読めません: {resp!r}") from e
        return Measurement(v, i, mode)

    def close(self) -> None:
        self.transport.close()


# ---------------------------------------------------------------- 接続

def _idn_ok(idn: str, idn_match: str) -> bool:
    if not idn:
        return False
    if not idn_match:
        return True
    return idn_match.lower() in idn.lower()


def _skip_port(info) -> bool:
    """Bluetooth の仮想 COM は開くだけで長時間待たされることがあるので候補から外す。"""
    text = f"{info.description} {info.hwid}".upper()
    return "BLUETOOTH" in text or "BTHENUM" in text


def candidate_ports() -> list[str]:
    from serial.tools import list_ports

    ports = [p for p in list_ports.comports() if not _skip_port(p)]
    # USB 機器（VID を持つもの）を先に試す
    ports.sort(key=lambda p: (p.vid is None, p.device))
    return [p.device for p in ports]


def _open_serial(port: str, d: DeviceConfig, model: PsuModel) -> SerialTransport:
    return SerialTransport(port, baudrate=d.baudrate, bytesize=d.bytesize, parity=d.parity,
                           stopbits=d.stopbits, timeout_s=d.timeout_s,
                           write_term=model.write_terminator, read_term=model.read_terminator)


def _try_identify(psu: PowerSupply) -> str | None:
    """*IDN? を最大 2 回送る（ポートを開いた直後の取りこぼし対策）。"""
    for _ in range(2):
        try:
            return psu.identify()
        except CommError as e:
            log.info("%s: *IDN? 応答なし: %s", psu.description, e)
    return None


def find_serial_port(d: DeviceConfig, model: PsuModel) -> PowerSupply:
    """COM ポートを順に開いて *IDN? を送り、idn_match を含む応答のポートを返す（5.1）。"""
    ports = candidate_ports()
    log.info("COM ポートを探します: %s", ports or "（なし）")
    for port in ports:
        try:
            t = _open_serial(port, d, model)
        except CommError as e:
            log.info("%s", e)
            continue
        psu = PowerSupply(t, model)
        idn = _try_identify(psu)
        if idn and _idn_ok(idn, d.idn_match):
            log.info("%s で電源を見つけました: %s", port, idn)
            return psu
        log.info("%s: 対象外（応答: %r）", port, idn)
        psu.close()
    raise ConnectError("電源の COM ポートが見つかりません")


def open_power_supply(cfg: AppConfig, *, output_off: bool = True) -> PowerSupply:
    """config.ini に従って電源に接続し、*IDN? を確かめ、出力を OFF にして返す。

    output_off=False は動作確認用コマンドライン（cli.py）のためだけのもの。
    """
    d = cfg.device
    try:
        model = get_model(d.model)
    except ValueError as e:
        raise ConnectError(str(e)) from e

    if d.interface == "usb" and d.port.lower() == "auto":
        if not d.idn_match:
            raise ConnectError("config.ini の idn_match が空です（port=auto では必須）")
        psu = find_serial_port(d, model)
    else:
        try:
            if d.interface == "usb":
                t: Transport = _open_serial(d.port, d, model)
            elif d.interface == "lan":
                t = SocketTransport(d.lan_ip, d.lan_port, timeout_s=d.timeout_s,
                                    write_term=model.write_terminator, read_term=model.read_terminator)
            else:  # sim
                from .simulator import make_sim_transport
                t = make_sim_transport(cfg.sim)
        except CommError as e:
            raise ConnectError(str(e)) from e
        psu = PowerSupply(t, model)
        idn = _try_identify(psu)
        if not idn:
            psu.close()
            raise ConnectError(f"{t.description} から *IDN? の応答がありません")
        if d.interface != "sim" and not _idn_ok(idn, d.idn_match):
            psu.close()
            raise ConnectError(f"{t.description} の機器は対象の電源ではありません（応答: {idn}）")

    try:
        psu.initialize()
        if output_off:
            psu.output(False)  # 前回の状態にかかわらず、接続したら出力を OFF にしておく
    except CommError as e:
        psu.close()
        raise ConnectError(f"接続後の初期化に失敗しました: {e}") from e
    return psu
