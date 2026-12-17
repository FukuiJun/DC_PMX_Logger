"""時系列 CSV・summary CSV の書き込みと、重複チェックの読み込み（F-03, F-08, 9章）。

どちらも UTF-8 BOM 付き・CRLF・カンマ区切り（Excel で文字化けしない）。
Excel で開かれていて書けないときは、書けなかった行をメモリに持っておき、次に書けたときにまとめて書く。
充電終了時にも書けなければ、同じフォルダに「_未保存分_YYYYMMDD_HHMMSS」を付けた別名で保存する。
"""

from __future__ import annotations

import csv
import io
import logging
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .charger import ChargeResult, Sample

log = logging.getLogger(__name__)

BOM = "﻿"
TIME_FMT = "%Y-%m-%d %H:%M:%S"
FILE_TS_FMT = "%Y%m%d_%H%M%S"
UNSAVED_TAG = "_未保存分_"

TIMESERIES_COLUMNS = ["時刻", "経過時間", "電圧", "電流", "充電容量", "モード"]
SUMMARY_COLUMNS = [
    "開始時刻", "終了時刻", "ロット番号", "製造番号", "レシピ名", "レシピファイル版", "結果", "終了理由",
    "充電時間", "充電容量", "開始時電圧", "終了時電圧", "終了時電流", "アプリ版", "電源 IDN", "PC 名",
]


def csv_lines(rows: Iterable[Iterable]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for row in rows:
        w.writerow(row)
    return buf.getvalue()


def _append(path: Path, text: str) -> None:
    """text を追記する。新しいファイルなら先頭に BOM を付ける。書けなければ OSError。"""
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "ab") as f:
        f.write(((BOM if new else "") + text).encode("utf-8"))


def _write_new(path: Path, text: str) -> None:
    with open(path, "xb") as f:
        f.write((BOM + text).encode("utf-8"))


def unsaved_path(path: Path, when: datetime) -> Path:
    return path.with_name(f"{path.stem}{UNSAVED_TAG}{when.strftime(FILE_TS_FMT)}{path.suffix}")


def fmt(v: float | None, digits: int) -> str:
    return "" if v is None else f"{v:.{digits}f}"


@dataclass
class CloseResult:
    path: Path
    unsaved_path: Path | None = None   # 別名で保存した場合
    lost: bool = False                 # 別名でも保存できなかった
    message: str = ""


class TimeSeriesCsv:
    """1 回分の時系列 CSV。add() を 1 秒ごとに呼ぶ。"""

    def __init__(self, path: Path, header_items: list[tuple[str, str]], now=datetime.now) -> None:
        self.path = Path(path)
        self.now = now
        self._head = csv_lines([("項目", "値"), *header_items]) + "\r\n" + csv_lines([TIMESERIES_COLUMNS])
        self._head_written = False
        self._pending: list[str] = []
        self._warned = False
        self.flush()

    @property
    def pending_rows(self) -> int:
        return len(self._pending)

    def add(self, s: Sample) -> None:
        self._pending.append(csv_lines([(
            s.time.strftime(TIME_FMT), int(round(s.elapsed_s)), fmt(s.voltage, 4), fmt(s.current, 4),
            fmt(s.capacity_mAh, 2), s.mode,
        )]))
        self.flush()

    def flush(self) -> bool:
        text = ("" if self._head_written else self._head) + "".join(self._pending)
        if not text:
            return True
        try:
            _append(self.path, text)
        except OSError as e:
            if not self._warned:
                log.warning("時系列 CSV に書けません（メモリに保持して再試行します）: %s", e)
                self._warned = True
            return False
        if self._warned:
            log.info("時系列 CSV に保持していた %d 行を書きました", len(self._pending))
            self._warned = False
        self._head_written = True
        self._pending.clear()
        return True

    def close(self) -> CloseResult:
        if self.flush():
            return CloseResult(self.path)
        alt = unsaved_path(self.path, self.now())
        text = self._head + "".join(self._pending)   # 別名ファイルはそれだけで読めるよう見出しから書く
        try:
            _write_new(alt, text)
        except OSError as e:
            log.error("時系列 CSV の未保存分を別名でも保存できません: %s", e)
            return CloseResult(self.path, lost=True,
                               message=f"時系列 CSV を保存できませんでした（{len(self._pending)} 行）: {self.path.name}")
        log.warning("時系列 CSV の未保存分 %d 行を別名で保存: %s", len(self._pending), alt)
        return CloseResult(self.path, unsaved_path=alt,
                           message=f"時系列 CSV が開かれていたため、未保存分を別名で保存しました: {alt.name}")


# ---------------------------------------------------------------- summary

def summary_path(lot_dir: Path, lot: str) -> Path:
    return Path(lot_dir) / f"summary_{lot}.csv"


def summary_row(result: ChargeResult, *, lot: str, serial: str, recipe_name: str, file_version: str,
                app_version: str, idn: str, pc_name: str) -> list[str]:
    return [
        result.start_time.strftime(TIME_FMT), result.end_time.strftime(TIME_FMT), lot, serial, recipe_name,
        file_version, "OK" if result.ok else "NG", result.reason, str(int(round(result.duration_s))),
        fmt(result.capacity_mAh, 2), fmt(result.start_voltage, 4), fmt(result.end_voltage, 4),
        fmt(result.end_current, 4), app_version, idn, pc_name,
    ]


def append_summary(lot_dir: Path, lot: str, row: list[str], *, now=datetime.now,
                   retries: int = 3, retry_wait_s: float = 0.3) -> CloseResult:
    """summary CSV に 1 行追記する。ファイルがなければ列名行から作る。"""
    path = summary_path(lot_dir, lot)
    last_err: OSError | None = None
    for i in range(retries):
        try:
            text = csv_lines([row])
            if not path.exists() or path.stat().st_size == 0:
                text = csv_lines([SUMMARY_COLUMNS]) + text
            _append(path, text)
            return CloseResult(path)
        except OSError as e:
            last_err = e
            if i < retries - 1:
                time.sleep(retry_wait_s)
    log.warning("summary CSV に書けません: %s", last_err)
    alt = unsaved_path(path, now())
    try:
        _write_new(alt, csv_lines([SUMMARY_COLUMNS, row]))
    except OSError as e:
        log.error("summary CSV の未保存分を別名でも保存できません: %s / 行: %s", e, row)
        return CloseResult(path, lost=True, message=f"summary CSV を保存できませんでした: {path.name}")
    log.warning("summary CSV の未保存分を別名で保存: %s", alt)
    return CloseResult(path, unsaved_path=alt,
                       message=f"summary CSV が開かれていたため、結果を別名で保存しました: {alt.name}")


def summary_files(lot_dir: Path, lot: str) -> list[Path]:
    """summary_<lot>.csv と、その未保存分（別名保存）のファイル。"""
    lot_dir = Path(lot_dir)
    main = summary_path(lot_dir, lot)
    files = [main] if main.exists() else []
    files += sorted(lot_dir.glob(f"summary_{lot}{UNSAVED_TAG}*.csv"))
    return files


def find_ok_serial(lot_dir: Path, lot: str, serial: str) -> tuple[bool, list[str]]:
    """同じロットで、この製造番号に結果 OK の行があるか。(見つかった, 読めなかったファイルの説明)"""
    errors: list[str] = []
    for p in summary_files(lot_dir, lot):
        try:
            with open(p, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    if row.get("製造番号") == serial and row.get("結果") == "OK":
                        return True, errors
        except (OSError, UnicodeDecodeError, csv.Error) as e:
            errors.append(f"{p.name}: {e}")
    return False, errors


# ---------------------------------------------------------------- 保存先の確認

def check_writable_dir(path: Path, create: bool) -> str | None:
    """フォルダに書けるか確かめる。書ければ None、書けなければ作業者向けのメッセージ。"""
    path = Path(path)
    if not path.is_dir():
        if not create:
            return f"ログ保存先のフォルダがありません: {path}"
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return f"ログ保存先のフォルダを作れません: {path}（{e}）"
    probe = path / f".write_test_{uuid.uuid4().hex}"
    try:
        with open(probe, "wb") as f:
            f.write(b"ok")
        os.remove(probe)
    except OSError as e:
        return f"ログ保存先に書き込めません: {path}（{e}）"
    return None
