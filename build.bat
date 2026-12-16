@echo off
rem PSU-Charger の exe を作る（Windows で実行）。結果は dist\PSU-Charger\ フォルダ。
cd /d %~dp0
if not exist .venv (
    py -3.11 -m venv .venv || python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pytest -q || (echo テストが失敗しました & exit /b 1)
pyinstaller --noconfirm --clean psu_charger.spec || exit /b 1
echo.
echo 完成: dist\PSU-Charger\  （このフォルダごと現場の PC にコピーする）
