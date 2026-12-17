"""電源の機種に依存する部分（コマンド・応答の解釈・通信の区切り文字）。

機種を追加するときは、ここに PsuModel を継承したクラスを書いて MODELS に登録し、
config.ini の [device] model にそのキーを書く。ほかのファイルは変えなくてよい（8章 保守性）。
"""

from __future__ import annotations

MODE_CV = "CV"
MODE_CC = "CC"
MODE_OTHER = "-"   # 出力 OFF・保護動作中など、CV でも CC でもない


class PsuModel:
    """機種ごとのコマンドの組み立てと応答の解釈。"""

    name = "base"
    write_terminator = "\n"
    read_terminator = "\n"
    # 設定後に読み戻して確かめるか（設定ミス・取りこぼしの検出）
    supports_readback = True

    def idn(self) -> str:
        return "*IDN?"

    def init_commands(self) -> list[str]:
        """接続直後に送るコマンド（エラーキューの消去など）。"""
        return []

    def set_voltage(self, v: float) -> str:
        raise NotImplementedError

    def set_current(self, i: float) -> str:
        raise NotImplementedError

    def set_ovp(self, v: float) -> str:
        raise NotImplementedError

    def output(self, on: bool) -> str:
        raise NotImplementedError

    def query_voltage_setting(self) -> str:
        raise NotImplementedError

    def query_current_setting(self) -> str:
        raise NotImplementedError

    def query_ovp_setting(self) -> str:
        raise NotImplementedError

    def measure_voltage(self) -> str:
        raise NotImplementedError

    def measure_current(self) -> str:
        raise NotImplementedError

    def query_mode(self) -> str:
        raise NotImplementedError

    def parse_float(self, resp: str) -> float:
        return float(resp.strip().split(",")[0])

    def parse_mode(self, resp: str) -> str:
        raise NotImplementedError


class GenericScpi(PsuModel):
    """一般的な SCPI 電源。機種決定後（Q-01）にコマンドと状態ビットを実機で確認すること。

    CV/CC 状態は STATus:OPERation:CONDition? のビットで判定する。
    ビット位置は機種によって違うため、実機の取扱説明書に合わせて CV_BIT / CC_BIT を直す。
    """

    name = "generic_scpi"
    CV_BIT = 1 << 8
    CC_BIT = 1 << 10

    def init_commands(self) -> list[str]:
        return ["*CLS"]

    def set_voltage(self, v: float) -> str:
        return f"VOLT {v:.3f}"

    def set_current(self, i: float) -> str:
        return f"CURR {i:.3f}"

    def set_ovp(self, v: float) -> str:
        return f"VOLT:PROT {v:.3f}"

    def output(self, on: bool) -> str:
        return "OUTP ON" if on else "OUTP OFF"

    def query_voltage_setting(self) -> str:
        return "VOLT?"

    def query_current_setting(self) -> str:
        return "CURR?"

    def query_ovp_setting(self) -> str:
        return "VOLT:PROT?"

    def measure_voltage(self) -> str:
        return "MEAS:VOLT?"

    def measure_current(self) -> str:
        return "MEAS:CURR?"

    def query_mode(self) -> str:
        return "STAT:OPER:COND?"

    def parse_mode(self, resp: str) -> str:
        bits = int(float(resp.strip()))
        if bits & self.CV_BIT:
            return MODE_CV
        if bits & self.CC_BIT:
            return MODE_CC
        return MODE_OTHER


MODELS: dict[str, type[PsuModel]] = {
    GenericScpi.name: GenericScpi,
}


def get_model(name: str) -> PsuModel:
    try:
        return MODELS[name]()
    except KeyError:
        raise ValueError(f"未対応の機種です: {name}（対応: {', '.join(MODELS)}）") from None
