"""レシピの読み込み・検査（AC-03, AC-04）と、ロット番号・製造番号の入力チェック（AC-05）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from psu_charger.inputs import check_lot, check_serial
from psu_charger.recipes import RecipeFileError, load_recipes

GOOD = {
    "name": "ModelX_SOC30", "cv_voltage_V": 3.750, "cc_current_A": 0.500, "term_current_A": 0.025,
    "timer_limit_min": 120, "capacity_limit_mAh": 600, "start_voltage_min_V": 3.000,
    "start_voltage_max_V": 3.700, "ovp_V": 3.900,
}


def write(tmp_path: Path, data) -> Path:
    p = tmp_path / "recipes.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def test_sample_recipes_file_is_valid():
    book = load_recipes(Path(__file__).resolve().parent.parent / "recipes.json")
    assert book.names() == ["ModelX_SOC30"]
    assert book.file_version == "2026-12-16-01"
    assert not book.warnings


@pytest.mark.parametrize("change, word", [
    ({"cc_current_A": 0.025}, "cc_current_A"),            # CC 電流 ≦ 終了電流
    ({"cv_voltage_V": 4.5, "ovp_V": 4.6}, "cv_voltage_V"),  # CV 電圧 2.5〜4.4 V の外
    ({"cv_voltage_V": 2.4}, "cv_voltage_V"),
    ({"start_voltage_max_V": 3.750}, "start_voltage_max_V"),  # 開始電圧上限 ≧ CV 電圧
    ({"ovp_V": 3.750}, "ovp_V"),                          # OVP ≦ CV 電圧
    ({"ovp_V": "3.9"}, "ovp_V"),                          # 数値でない
    ({"timer_limit_min": True}, "timer_limit_min"),       # bool は数値扱いしない
    ({"term_current_A": 0}, "term_current_A"),
    ({"start_voltage_min_V": 3.7}, "start_voltage_min_V"),
])
def test_bad_recipe_is_excluded_with_warning(tmp_path, change, word):
    """AC-03: 不正なレシピだけ一覧に出ず、どの項目が悪いか警告が出る。"""
    bad = dict(GOOD, name="BAD", **change)
    book = load_recipes(write(tmp_path, {"file_version": "v1", "recipes": [GOOD, bad]}))
    assert book.names() == ["ModelX_SOC30"]
    assert len(book.warnings) == 1
    assert "BAD" in book.warnings[0] and word in book.warnings[0]


def test_missing_field(tmp_path):
    bad = {k: v for k, v in GOOD.items() if k != "term_current_A"}
    bad["name"] = "NoTerm"
    book = load_recipes(write(tmp_path, {"file_version": "v1", "recipes": [bad]}))
    assert book.names() == []
    assert "term_current_A" in book.warnings[0]


def test_duplicate_name_excluded(tmp_path):
    book = load_recipes(write(tmp_path, {"file_version": "v1", "recipes": [GOOD, dict(GOOD)]}))
    assert book.names() == ["ModelX_SOC30"]
    assert "同じ名前" in book.warnings[0]


@pytest.mark.parametrize("content", [
    None,                                   # ファイルがない
    "{ this is not json",                   # JSON として読めない
    "[]",                                   # 形式が違う
    json.dumps({"recipes": [GOOD]}),        # file_version がない
    json.dumps({"file_version": "v1"}),     # recipes がない
])
def test_file_level_errors(tmp_path, content):
    """AC-04: ファイルがない・壊れている。"""
    p = tmp_path / "recipes.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    with pytest.raises(RecipeFileError):
        load_recipes(p)


def test_utf8_bom_is_accepted(tmp_path):
    p = tmp_path / "recipes.json"
    p.write_text(json.dumps({"file_version": "v1", "recipes": [GOOD]}), encoding="utf-8-sig")
    assert load_recipes(p).names() == ["ModelX_SOC30"]


@pytest.mark.parametrize("value, ok", [
    ("L2612A", True), ("000123", True), ("A-1_b", True), ("x" * 20, True),
    ("", False), ("x" * 21, False), ("L 26", False), ("Ｌ２６", False), ("a/b", False), ("ロット", False),
    ("a.b", False),
])
def test_id_check(value, ok):
    assert (check_lot(value) is None) is ok
    assert (check_serial(value) is None) is ok
