@echo off
REM Builds dist\CobbleverseLauncher.exe  (Windows, Python 3.10+). GitHub Actions does the same on each release tag.
cd /d "%~dp0"
python -m venv .venv || goto :err
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || goto :err
python tools\make_version_info.py || goto :err

set ICON=
if exist ui\icon.ico set ICON=--icon ui\icon.ico

pyinstaller --noconfirm --onefile --windowed --name CobbleverseLauncher ^
  --add-data "config.json;." --add-data "ui;ui" %ICON% --version-file file_version_info.txt ^
  --collect-all webview ^
  launcher.py || goto :err

copy /y config.json dist\config.json >nul
echo.
echo Done! Send your friend: dist\CobbleverseLauncher.exe and dist\config.json
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
