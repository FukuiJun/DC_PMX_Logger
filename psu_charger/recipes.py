"""recipes.json の読み込みと検査（F-02）。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

CV_MIN_V = 2.5
CV_MAX_V = 4.4

# (キー, 画面表示名, 単位)
NUMERIC_FIELDS = (
    ("cv_voltage_V", "CV 電圧", "V"),
    ("cc_current_A", "CC 電流", "A"),
    ("term_current_A", "終了電流", "A"),
    ("timer_limit_min", "タイマー上限", "min"),
    ("capacity_limit_mAh", "充電容量上限", "mAh"),
    ("start_voltage_min_V", "開始電圧下限", "V"),
    ("start_voltage_max_V", "開始電圧上限", "V"),
    ("ovp_V", "OVP", "V"),
)


class RecipeFileError(Exception):
    """recipes.json がない・JSON として読めない・形式が違う。スタート不可。"""


@dataclass(frozen=True)
class Recipe:
    name: str
    cv_voltage_V: float
    cc_current_A: float
    term_current_A: float
    timer_limit_min: float
    capacity_limit_mAh: float
    start_voltage_min_V: float
    start_voltage_max_V: float
    ovp_V: float


@dataclass
class RecipeBook:
    file_version: str
    recipes: list[Recipe] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)   # 一覧から外したレシピとその理由

    def names(self) -> list[str]:
        return [r.name for r in self.recipes]

    def get(self, name: str) -> Recipe | None:
        return next((r for r in self.recipes if r.name == name), None)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_recipe(raw) -> tuple[Recipe | None, list[str]]:
    """1 件のレシピを検査する。問題がなければ (Recipe, [])、あれば (None, [問題…])。"""
    if not isinstance(raw, dict):
        return None, ["レシピがオブジェクト（{...}）ではありません"]
    errors: list[str] = []
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("name がない、または空です")

    vals: dict[str, float] = {}
    for key, label, _unit in NUMERIC_FIELDS:
        if key not in raw:
            errors.append(f"{key}（{label}）がありません")
        elif not _is_number(raw[key]):
            errors.append(f"{key}（{label}）が数値ではありません: {raw[key]!r}")
        else:
            vals[key] = float(raw[key])
    if errors:
        return None, errors

    cv = vals["cv_voltage_V"]
    cc = vals["cc_current_A"]
    term = vals["term_current_A"]
    vmin = vals["start_voltage_min_V"]
    vmax = vals["start_voltage_max_V"]
    # 仕様 F-02 の検査
    if not (CV_MIN_V <= cv <= CV_MAX_V):
        errors.append(f"cv_voltage_V（CV 電圧）は {CV_MIN_V}〜{CV_MAX_V} V にしてください: {cv}")
    if not cc > term:
        errors.append(f"cc_current_A（CC 電流 {cc}）は term_current_A（終了電流 {term}）より大きくしてください")
    if not vmax < cv:
        errors.append(f"start_voltage_max_V（開始電圧上限 {vmax}）は cv_voltage_V（CV 電圧 {cv}）より小さくしてください")
    if not vals["ovp_V"] > cv:
        errors.append(f"ovp_V（OVP {vals['ovp_V']}）は cv_voltage_V（CV 電圧 {cv}）より大きくしてください")
    # 仕様に明記はないが、0 以下や上下限の逆転は明らかな設定ミスなのではじく
    for key in ("term_current_A", "timer_limit_min", "capacity_limit_mAh"):
        if vals[key] <= 0:
            errors.append(f"{key} は 0 より大きくしてください: {vals[key]}")
    if not vmin < vmax:
        errors.append(f"start_voltage_min_V（開始電圧下限 {vmin}）は start_voltage_max_V（上限 {vmax}）より小さくしてください")
    if errors:
        return None, errors
    return Recipe(name=name.strip(), **vals), []


def parse_recipes(data) -> RecipeBook:
    if not isinstance(data, dict):
        raise RecipeFileError("recipes.json の形式が違います（先頭が {...} ではありません）")
    fv = data.get("file_version")
    if not isinstance(fv, str) or not fv.strip():
        raise RecipeFileError("recipes.json に file_version（レシピファイル版）がありません")
    items = data.get("recipes")
    if not isinstance(items, list):
        raise RecipeFileError("recipes.json に recipes（レシピの一覧）がありません")

    book = RecipeBook(file_version=fv.strip())
    for i, raw in enumerate(items, start=1):
        recipe, errors = validate_recipe(raw)
        label = raw.get("name") if isinstance(raw, dict) and isinstance(raw.get("name"), str) else f"{i} 件目"
        if recipe is None:
            book.warnings.append(f"レシピ「{label}」を除外しました: " + " / ".join(errors))
        elif book.get(recipe.name) is not None:
            book.warnings.append(f"レシピ「{label}」を除外しました: 同じ名前のレシピがすでにあります")
        else:
            book.recipes.append(recipe)
    return book


def load_recipes(path: Path) -> RecipeBook:
    """recipes.json を読み検査する。ファイル自体が使えなければ RecipeFileError。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError as e:
        raise RecipeFileError(f"recipes.json がありません: {path}") from e
    except (OSError, UnicodeDecodeError) as e:
        raise RecipeFileError(f"recipes.json を読めません: {e}") from e
    except json.JSONDecodeError as e:
        raise RecipeFileError(f"recipes.json が JSON として読めません（{e.lineno} 行目 {e.colno} 文字目）: {e.msg}") from e
    return parse_recipes(data)
