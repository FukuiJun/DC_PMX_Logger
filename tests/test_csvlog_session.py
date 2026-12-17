"""CSV 保存（F-08、9章 Excel で開かれている場合）・重複チェック（AC-07 の判定部分）・1 回分の充電。"""

from __future__ import annotations

import builtins
import csv
from datetime import datetime
from pathlib import Path

import pytest

from psu_charger import csvlog
from psu_charger.charger import Sample
from psu_charger.csvlog import (
    SUMMARY_COLUMNS, TIMESERIES_COLUMNS, TimeSeriesCsv, append_summary, check_writable_dir, find_ok_serial,
)
from psu_charger.session import ChargeSession

from .conftest import make_recipe, make_sim_psu

NOW = datetime(2026, 12, 16, 10, 15, 3)


class Locker:
    """指定したファイルを「Excel で開かれている」状態にする（open が PermissionError になる）。"""

    def __init__(self, monkeypatch) -> None:
        self.locked: set[str] = set()
        real_open = builtins.open

        def fake_open(file, mode="r", *a, **kw):
            if str(file) in self.locked and any(c in mode for c in "wax"):
                raise PermissionError(13, "Permission denied (locked by Excel)", str(file))
            return real_open(file, mode, *a, **kw)

        monkeypatch.setattr(builtins, "open", fake_open)

    def lock(self, p: Path) -> None:
        self.locked.add(str(p))

    def unlock(self, p: Path) -> None:
        self.locked.discard(str(p))


def sample(k: int) -> Sample:
    return Sample(NOW, float(k), 3.5 + k / 1000, 0.5, k * 0.5 / 3.6, "CC")


def read_rows(p: Path) -> list[list[str]]:
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                     # UTF-8 BOM
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")   # 改行は CRLF のみ
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def test_timeseries_format(tmp_path):
    p = tmp_path / "000123_20261216_101258.csv"
    w = TimeSeriesCsv(p, [("ロット番号", "L2612A"), ("電源 IDN", "MAKER,MODEL,SN1,1.0")])
    for k in range(1, 4):
        w.add(sample(k))
    assert w.close().unsaved_path is None
    rows = read_rows(p)
    assert rows[0] == ["項目", "値"]
    assert rows[1] == ["ロット番号", "L2612A"]
    assert rows[2] == ["電源 IDN", "MAKER,MODEL,SN1,1.0"]   # カンマを含んでも 1 列
    assert rows[3] == []
    assert rows[4] == TIMESERIES_COLUMNS
    assert rows[5] == ["2026-12-16 10:15:03", "1", "3.5010", "0.5000", "0.14", "CC"]
    assert len(rows) == 8


def test_timeseries_locked_then_unlocked_keeps_all_rows(tmp_path, monkeypatch):
    """AC-15: 開いている間の行はメモリに保持し、閉じた後にまとめて書く。"""
    lk = Locker(monkeypatch)
    p = tmp_path / "s.csv"
    w = TimeSeriesCsv(p, [("製造番号", "1")])
    w.add(sample(1))
    lk.lock(p)
    for k in range(2, 6):
        w.add(sample(k))
    assert w.pending_rows == 4
    lk.unlock(p)
    w.add(sample(6))
    assert w.pending_rows == 0
    assert w.close().unsaved_path is None
    rows = read_rows(p)
    assert rows[3] == TIMESERIES_COLUMNS
    assert [r[1] for r in rows[4:]] == ["1", "2", "3", "4", "5", "6"]


def test_timeseries_still_locked_at_end_saves_unsaved_file(tmp_path, monkeypatch):
    lk = Locker(monkeypatch)
    p = tmp_path / "000123_20261216_101258.csv"
    w = TimeSeriesCsv(p, [("製造番号", "000123")], now=lambda: NOW)
    w.add(sample(1))
    lk.lock(p)
    w.add(sample(2))
    w.add(sample(3))
    res = w.close()
    assert res.unsaved_path == tmp_path / "000123_20261216_101258_未保存分_20261216_101503.csv"
    assert "別名" in res.message
    alt = read_rows(res.unsaved_path)
    assert alt[0] == ["項目", "値"] and alt[3] == TIMESERIES_COLUMNS
    assert [r[1] for r in alt[4:]] == ["2", "3"]
    assert [r[1] for r in read_rows(p)[4:]] == ["1"]


def test_summary_append_and_header_once(tmp_path):
    row = ["a"] * len(SUMMARY_COLUMNS)
    append_summary(tmp_path, "L1", row)
    append_summary(tmp_path, "L1", row)
    rows = read_rows(tmp_path / "summary_L1.csv")
    assert rows == [SUMMARY_COLUMNS, row, row]


def test_summary_locked_saves_unsaved_file(tmp_path, monkeypatch):
    lk = Locker(monkeypatch)
    append_summary(tmp_path, "L1", ["x"] * len(SUMMARY_COLUMNS))
    lk.lock(tmp_path / "summary_L1.csv")
    res = append_summary(tmp_path, "L1", ["y"] * len(SUMMARY_COLUMNS), now=lambda: NOW, retry_wait_s=0)
    assert res.unsaved_path is not None and res.unsaved_path.name == "summary_L1_未保存分_20261216_101503.csv"
    assert read_rows(res.unsaved_path) == [SUMMARY_COLUMNS, ["y"] * len(SUMMARY_COLUMNS)]


def _summary(tmp_path, lot, serial, result, name=None):
    row = dict.fromkeys(SUMMARY_COLUMNS, "")
    row.update({"ロット番号": lot, "製造番号": serial, "結果": result})
    if name:
        p = tmp_path / name
        p.write_bytes(("﻿" + csvlog.csv_lines([SUMMARY_COLUMNS, list(row.values())])).encode("utf-8"))
    else:
        append_summary(tmp_path, lot, list(row.values()))


def test_find_ok_serial(tmp_path):
    _summary(tmp_path, "L1", "000001", "OK")
    _summary(tmp_path, "L1", "000002", "NG")
    _summary(tmp_path, "L1", "000002", "NG")
    _summary(tmp_path, "L1", "000003", "OK", name="summary_L1_未保存分_20261216_101503.csv")
    _summary(tmp_path, "L12", "000004", "OK")   # 別ロット（名前の前方一致）は見ない
    assert find_ok_serial(tmp_path, "L1", "000001") == (True, [])
    assert find_ok_serial(tmp_path, "L1", "000002") == (False, [])   # NG だけなら確認なし
    assert find_ok_serial(tmp_path, "L1", "000003") == (True, [])    # 別名保存分も見る
    assert find_ok_serial(tmp_path, "L1", "000004") == (False, [])
    assert find_ok_serial(tmp_path / "none", "L9", "1") == (False, [])


def test_check_writable_dir(tmp_path):
    assert check_writable_dir(tmp_path, create=False) is None
    assert "ありません" in check_writable_dir(tmp_path / "missing", create=False)
    assert check_writable_dir(tmp_path / "new" / "log", create=True) is None
    f = tmp_path / "file"
    f.write_text("x")
    assert check_writable_dir(f / "sub", create=True) is not None


def test_session_writes_timeseries_and_summary(tmp_path, clock):
    psu, sim = make_sim_psu(clock, capacity_mAh=200)
    s = ChargeSession(psu, make_recipe(), file_version="2026-12-16-01", lot="L2612A", serial="000123",
                      log_dir=tmp_path, now=clock.now, clock=clock, waiter=clock)
    res = s.run()
    assert res.result.ok and not res.warnings
    lot_dir = tmp_path / "L2612A"
    assert res.timeseries_path == lot_dir / "000123_20261216_100000.csv"
    ts = read_rows(res.timeseries_path)
    head = dict(r for r in ts[:7] if len(r) == 2)
    assert head["製造番号"] == "000123" and head["レシピファイル版"] == "2026-12-16-01"
    assert head["アプリ版"] == "1.0.0" and head["電源 IDN"] == sim.idn and head["レシピ名"] == "ModelX_SOC30"
    data = ts[8:]
    assert int(data[-1][1]) == pytest.approx(res.result.duration_s, abs=1)

    sm = read_rows(lot_dir / "summary_L2612A.csv")
    assert sm[0] == SUMMARY_COLUMNS
    row = dict(zip(SUMMARY_COLUMNS, sm[1]))
    assert row["結果"] == "OK" and row["終了理由"] == "終了電流到達"
    assert row["ロット番号"] == "L2612A" and row["製造番号"] == "000123"
    assert row["電源 IDN"] == sim.idn and row["PC 名"] and row["アプリ版"] == "1.0.0"
    assert float(row["充電容量"]) == pytest.approx(float(data[-1][4]), abs=0.01)
    assert find_ok_serial(lot_dir, "L2612A", "000123")[0]
