# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 設定: フォルダ 1 つ（PSU-Charger.exe ＋ config.ini ＋ recipes.json）を作る。
#   pyinstaller --noconfirm psu_charger.spec
# 出力先: dist/PSU-Charger/

import shutil
from pathlib import Path

APP = "PSU-Charger"
ROOT = Path(SPECPATH)

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    # 7 セグメント表示のフォント（SIL Open Font License。OFL.txt も同梱）
    datas=[(str(ROOT / "psu_charger" / "fonts"), "psu_charger/fonts")],
    hiddenimports=["serial.tools.list_ports"],
    hookspath=[],
    runtime_hooks=[],
    # 使わない GUI ライブラリを含めない（pyqtgraph が他の Qt バインディングを探しに行くのを防ぐ）
    excludes=["tkinter", "PyQt5", "PyQt6", "PySide2", "matplotlib", "scipy", "pandas", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP,
    debug=False,
    strip=False,
    upx=False,
    console=False,          # ウィンドウアプリ（コンソールを出さない）
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=APP)

# exe と同じフォルダに設定ファイルのサンプルを置く（技術担当が書き換える）
dist = Path(DISTPATH) / APP
for name in ("config.ini", "recipes.json", "README.md"):
    shutil.copy2(ROOT / name, dist / name)
