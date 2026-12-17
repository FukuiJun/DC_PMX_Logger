"""電源との接続（F-01）。LAN は模擬電源の TCP サーバ、USB の自動検出は COM ポートを差し替えて確かめる。"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from psu_charger.config import AppConfig, ConfigError, DeviceConfig, load_config
from psu_charger.device import psu as psu_mod
from psu_charger.device.psu import ConnectError, open_power_supply
from psu_charger.device.simulator import SimBattery, SimPowerSupply, serve
from psu_charger.device.transport import CommError, Transport


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def tcp_sim():
    port = free_port()
    sim = SimPowerSupply(SimBattery(capacity_mAh=60, soc=0.1, r_ohm=0.15))
    threading.Thread(target=serve, args=("127.0.0.1", port, sim), daemon=True).start()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    return port, sim


def lan_cfg(port, idn_match="PSU-SIM") -> AppConfig:
    return AppConfig(path=Path("x"), device=DeviceConfig(interface="lan", lan_ip="127.0.0.1", lan_port=port,
                                                        idn_match=idn_match, timeout_s=0.5))


def test_lan_connect_and_measure(tcp_sim):
    port, sim = tcp_sim
    psu = open_power_supply(lan_cfg(port))
    try:
        assert "PSU-SIM" in psu.idn
        psu.configure(3.75, 0.5, 3.9)
        assert psu.verify_settings(3.75, 0.5, 3.9) == []
        psu.output(True)
        time.sleep(0.05)
        m = psu.measure()
        assert m.mode == "CC" and m.current == pytest.approx(0.5)
        psu.output(False)
        assert psu.measure().mode == "-"
    finally:
        psu.close()


def test_lan_wrong_device(tcp_sim):
    port, _ = tcp_sim
    with pytest.raises(ConnectError, match="対象の電源ではありません"):
        open_power_supply(lan_cfg(port, idn_match="OTHER-MAKER"))


def test_lan_no_server():
    with pytest.raises(ConnectError):
        open_power_supply(lan_cfg(free_port()))


def test_lan_no_response_is_comm_error(tcp_sim):
    port, sim = tcp_sim
    psu = open_power_supply(lan_cfg(port))
    try:
        sim.faults.no_response = True
        t = time.monotonic()
        with pytest.raises(CommError):
            psu.measure()
        assert time.monotonic() - t < 1.0
        sim.faults.no_response = False
        assert psu.measure() is not None   # 回復後は普通に読める
    finally:
        psu.close()


class FakeSerial(Transport):
    def __init__(self, port: str, answer: str | None) -> None:
        super().__init__()
        self.description = port
        self.answer = answer
        self.closed = False
        self.sent: list[str] = []

    def _send(self, cmd):
        self.sent.append(cmd)

    def _recv_line(self):
        if self.answer is None:
            raise CommError("応答なし")
        return self.answer

    def close(self):
        self.closed = True


def test_usb_auto_detect(monkeypatch):
    """port=auto: COM ポートを順に開いて *IDN? を送り、idn_match を含むポートを使う。"""
    answers = {"COM1": None, "COM3": "OTHER,DEVICE,1,1", "COM5": "MAKER,PSU-123,SN9,2.0", "COM7": "MAKER,PSU-123,X,1"}
    opened: dict[str, FakeSerial] = {}

    def fake_open(port, d, model):
        if port == "COM9":
            raise CommError("使用中")
        opened[port] = FakeSerial(port, answers[port])
        return opened[port]

    monkeypatch.setattr(psu_mod, "_open_serial", fake_open)
    monkeypatch.setattr(psu_mod, "candidate_ports", lambda: ["COM9", "COM1", "COM3", "COM5", "COM7"])
    cfg = AppConfig(path=Path("x"), device=DeviceConfig(interface="usb", port="auto", idn_match="psu-123"))
    psu = open_power_supply(cfg)
    assert psu.description == "COM5" and psu.idn == "MAKER,PSU-123,SN9,2.0"
    assert opened["COM1"].closed and opened["COM3"].closed and not opened["COM5"].closed
    assert "COM7" not in opened                       # 見つかったら残りは開かない
    assert opened["COM5"].sent[-1] == "OUTP OFF"      # 接続したら出力 OFF


def test_usb_auto_not_found(monkeypatch):
    monkeypatch.setattr(psu_mod, "_open_serial", lambda p, d, m: FakeSerial(p, None))
    monkeypatch.setattr(psu_mod, "candidate_ports", lambda: ["COM1"])
    cfg = AppConfig(path=Path("x"), device=DeviceConfig(interface="usb", port="auto", idn_match="PSU"))
    with pytest.raises(ConnectError):
        open_power_supply(cfg)


def test_usb_auto_requires_idn_match():
    cfg = AppConfig(path=Path("x"), device=DeviceConfig(interface="usb", port="auto", idn_match=""))
    with pytest.raises(ConnectError, match="idn_match"):
        open_power_supply(cfg)


def test_bluetooth_ports_are_skipped():
    bt = SimpleNamespace(description="Bluetooth リンク経由の標準シリアル (COM4)", hwid="BTHENUM\\{0000}")
    usb = SimpleNamespace(description="USB Serial Device (COM5)", hwid="USB VID:PID=0B3E:1029")
    assert psu_mod._skip_port(bt) and not psu_mod._skip_port(usb)


def test_sample_config_is_valid(tmp_path):
    root = Path(__file__).resolve().parent.parent
    cfg = load_config(root / "config.ini", tmp_path)
    assert cfg.device.interface == "usb" and cfg.device.port == "auto" and cfg.device.lan_port == 5025
    assert cfg.log_dir == tmp_path / "log" and cfg.log_dir_is_default


def test_config_errors(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "none.ini", tmp_path)
    p = tmp_path / "config.ini"
    p.write_text("[device]\ninterface = rs232\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="interface"):
        load_config(p, tmp_path)
    p.write_text("[device]\nlan_port = abc\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p, tmp_path)
