"""config.ini の読み込み。"""

from __future__ import annotations

import configparser
from dataclasses import dataclass, field
from pathlib import Path

INTERFACES = ("usb", "lan", "sim")


class ConfigError(Exception):
    """config.ini が読めない、または値が不正。"""


@dataclass
class DeviceConfig:
    interface: str = "usb"          # usb / lan / sim
    model: str = "generic_scpi"     # device/models.py の MODELS のキー
    port: str = "auto"              # auto または COM3 など
    idn_match: str = ""
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"               # N / E / O
    stopbits: float = 1
    lan_ip: str = "192.168.0.100"
    lan_port: int = 5025
    timeout_s: float = 0.5          # 1 回の問い合わせの応答待ち時間


@dataclass
class SimConfig:
    """interface = sim のときの模擬電池。"""
    capacity_mAh: float = 60.0
    initial_soc: float = 0.10
    r_ohm: float = 0.15
    battery_connected: bool = True


@dataclass
class AppConfig:
    path: Path
    device: DeviceConfig = field(default_factory=DeviceConfig)
    sim: SimConfig = field(default_factory=SimConfig)
    log_dir: Path = Path("log")
    log_dir_is_default: bool = True   # 相対パス（アプリのフォルダ内）なら自動で作る


def _parser() -> configparser.ConfigParser:
    return configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)


def load_config(path: Path, app_dir: Path) -> AppConfig:
    """config.ini を読む。ファイルがない・値が不正なら ConfigError。"""
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"config.ini がありません: {path}")
    cp = _parser()
    try:
        # メモ帳で保存すると BOM が付くことがあるため utf-8-sig で読む
        with open(path, encoding="utf-8-sig") as f:
            cp.read_file(f)
    except (OSError, UnicodeDecodeError, configparser.Error) as e:
        raise ConfigError(f"config.ini を読めません: {e}") from e

    cfg = AppConfig(path=path)
    d = cfg.device
    try:
        if cp.has_section("device"):
            s = cp["device"]
            d.interface = s.get("interface", d.interface).strip().lower()
            d.model = s.get("model", d.model).strip()
            d.port = s.get("port", d.port).strip()
            d.idn_match = s.get("idn_match", d.idn_match).strip()
            d.baudrate = s.getint("baudrate", d.baudrate)
            d.bytesize = s.getint("bytesize", d.bytesize)
            d.parity = s.get("parity", d.parity).strip().upper()
            d.stopbits = s.getfloat("stopbits", d.stopbits)
            d.lan_ip = s.get("lan_ip", d.lan_ip).strip()
            d.lan_port = s.getint("lan_port", d.lan_port)
            d.timeout_s = s.getfloat("timeout_s", d.timeout_s)
        if cp.has_section("simulator"):
            s = cp["simulator"]
            sim = cfg.sim
            sim.capacity_mAh = s.getfloat("capacity_mAh", sim.capacity_mAh)
            sim.initial_soc = s.getfloat("initial_soc", sim.initial_soc)
            sim.r_ohm = s.getfloat("r_ohm", sim.r_ohm)
            sim.battery_connected = s.getboolean("battery_connected", sim.battery_connected)
        log_dir = cp.get("app", "log_dir", fallback="log").strip() or "log"
    except ValueError as e:
        raise ConfigError(f"config.ini の値が不正です: {e}") from e

    if d.interface not in INTERFACES:
        raise ConfigError(f"config.ini の interface は {' / '.join(INTERFACES)} のどれかにしてください（現在: {d.interface}）")
    if d.parity not in ("N", "E", "O"):
        raise ConfigError(f"config.ini の parity は N / E / O のどれかにしてください（現在: {d.parity}）")
    if d.timeout_s <= 0:
        raise ConfigError("config.ini の timeout_s は 0 より大きくしてください")

    p = Path(log_dir)
    cfg.log_dir_is_default = not p.is_absolute()
    cfg.log_dir = p if p.is_absolute() else (Path(app_dir) / p)
    return cfg
