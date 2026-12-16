"""1 回の充電（充電シーケンス＋時系列 CSV＋summary CSV）をまとめる。"""

from __future__ import annotations

import logging
import os
import platform
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import __version__
from .charger import ChargeEngine, ChargeResult, Sample
from .csvlog import FILE_TS_FMT, TimeSeriesCsv, append_summary, summary_row
from .device.psu import PowerSupply
from .recipes import Recipe

log = logging.getLogger(__name__)


def pc_name() -> str:
    return os.environ.get("COMPUTERNAME") or platform.node() or "unknown"


@dataclass
class SessionResult:
    result: ChargeResult
    timeseries_path: Path | None
    summary_path: Path | None
    warnings: list[str] = field(default_factory=list)


class ChargeSession:
    def __init__(self, psu: PowerSupply, recipe: Recipe, *, file_version: str, lot: str, serial: str,
                 log_dir: Path, on_sample: Callable[[Sample], None] | None = None,
                 now: Callable[[], datetime] = datetime.now, **engine_kwargs) -> None:
        self.psu = psu
        self.recipe = recipe
        self.file_version = file_version
        self.lot = lot
        self.serial = serial
        self.lot_dir = Path(log_dir) / lot
        self.on_sample = on_sample
        self.now = now
        self.start_time = now()
        self.engine = ChargeEngine(psu, recipe, now=now, start_time=self.start_time,
                                   on_sample=self._sample, **engine_kwargs)
        self._csv: TimeSeriesCsv | None = None

    def request_stop(self) -> None:
        self.engine.request_stop()

    def _sample(self, s: Sample) -> None:
        if self._csv is not None:
            self._csv.add(s)
        if self.on_sample is not None:
            self.on_sample(s)

    def run(self) -> SessionResult:
        warnings: list[str] = []
        ts_path: Path | None = None
        log.info("ロット %s / 製造番号 %s / レシピ %s（%s）", self.lot, self.serial, self.recipe.name, self.file_version)
        try:
            self.lot_dir.mkdir(parents=True, exist_ok=True)
            ts_path = self.lot_dir / f"{self.serial}_{self.start_time.strftime(FILE_TS_FMT)}.csv"
            self._csv = TimeSeriesCsv(ts_path, [
                ("ロット番号", self.lot), ("製造番号", self.serial), ("レシピ名", self.recipe.name),
                ("レシピファイル版", self.file_version), ("アプリ版", __version__), ("電源 IDN", self.psu.idn),
            ], now=self.now)
        except OSError as e:
            # 開始前にログ保存先は確認済みなので通常は起きない。充電は止めず、警告を出す
            log.error("時系列 CSV を用意できません: %s", e)
            warnings.append(f"時系列 CSV を作れませんでした: {e}")
            self._csv = None

        result = self.engine.run()

        if self._csv is not None:
            c = self._csv.close()
            if c.message:
                warnings.append(c.message)
        row = summary_row(result, lot=self.lot, serial=self.serial, recipe_name=self.recipe.name,
                          file_version=self.file_version, app_version=__version__, idn=self.psu.idn,
                          pc_name=pc_name())
        s = append_summary(self.lot_dir, self.lot, row, now=self.now)
        if s.message:
            warnings.append(s.message)
        if not result.output_off_sent:
            warnings.append("電源の出力 OFF を確認できませんでした。電源の出力を手動で OFF にしてから電池を外してください")
        return SessionResult(result, ts_path, s.path, warnings)
