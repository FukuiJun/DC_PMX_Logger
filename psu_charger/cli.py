"""電源の動作確認用コマンドライン（M1）。技術担当向け。

例:
  python -m psu_charger.cli ports                 COM ポートの一覧
  python -m psu_charger.cli idn                   config.ini の設定で接続し *IDN? を表示
  python -m psu_charger.cli read                  電圧・電流・CV/CC を 1 回読む
  python -m psu_charger.cli set 3.75 0.5 3.9      CV 電圧・CC 電流・OVP を設定して読み戻す
  python -m psu_charger.cli on / off              出力 ON / OFF（cli は接続時に出力を OFF にしない）
  python -m psu_charger.cli monitor 10            1 秒ごとに 10 回読む（Ctrl+C で止めると出力 OFF）
  python -m psu_charger.cli raw "MEAS:VOLT?"      コマンドをそのまま送る（? で終われば応答を表示）
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from .config import ConfigError, load_config
from .device.psu import ConnectError, open_power_supply
from .device.transport import CommError
from .paths import default_app_dir


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="psu_charger.cli", description="電源の動作確認")
    ap.add_argument("--app-dir", type=Path, default=None, help="config.ini のあるフォルダ")
    ap.add_argument("-v", "--verbose", action="store_true", help="送受信をすべて表示")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ports")
    sub.add_parser("idn")
    sub.add_parser("read")
    sub.add_parser("on")
    sub.add_parser("off")
    p = sub.add_parser("set")
    p.add_argument("cv", type=float)
    p.add_argument("cc", type=float)
    p.add_argument("ovp", type=float)
    p = sub.add_parser("monitor")
    p.add_argument("count", type=int, nargs="?", default=10)
    p = sub.add_parser("raw")
    p.add_argument("command")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    if a.cmd == "ports":
        from serial.tools import list_ports
        for info in list_ports.comports():
            print(f"{info.device}\t{info.description}\t{info.hwid}")
        return 0

    app_dir = (a.app_dir or default_app_dir()).resolve()
    try:
        cfg = load_config(app_dir / "config.ini", app_dir)
        t = time.monotonic()
        psu = open_power_supply(cfg, output_off=False)  # on → monitor を別々に実行できるように
        print(f"接続: {psu.description}（{time.monotonic() - t:.1f} 秒）")
        print(f"IDN : {psu.idn}")
    except (ConfigError, ConnectError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1

    try:
        if a.cmd == "read":
            m = psu.measure()
            print(f"{m.voltage:.4f} V  {m.current:.4f} A  {m.mode}")
        elif a.cmd == "on":
            psu.output(True)
            print("出力 ON")
        elif a.cmd == "off":
            psu.output(False)
            print("出力 OFF")
        elif a.cmd == "set":
            psu.configure(a.cv, a.cc, a.ovp)
            problems = psu.verify_settings(a.cv, a.cc, a.ovp)
            print("設定 OK" if not problems else "設定の食い違い: " + " / ".join(problems))
        elif a.cmd == "monitor":
            t0 = time.monotonic()
            try:
                for k in range(1, a.count + 1):
                    time.sleep(max(0.0, t0 + k - time.monotonic()))
                    m = psu.measure()
                    print(f"{time.monotonic() - t0:7.2f} s  {m.voltage:.4f} V  {m.current:.4f} A  {m.mode}")
            except KeyboardInterrupt:
                psu.output_off_safely()
                print("中断（出力 OFF）")
        elif a.cmd == "raw":
            if a.command.strip().endswith("?"):
                print(psu.transport.query(a.command))
            else:
                psu.transport.write(a.command)
                print("送信しました")
    except CommError as e:
        print(f"通信エラー: {e}", file=sys.stderr)
        return 1
    finally:
        psu.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
