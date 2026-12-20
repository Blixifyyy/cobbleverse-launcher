@echo off
REM Builds dist\CobbleverseLauncher.exe  (run on Windows with Python 3.10+ installed)
cd /d "%~dp0"
python -m venv .venv || goto :err
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || goto :err

set ICON=
if exist icon.ico set ICON=--icon icon.ico --add-data "icon.ico;."

pyinstaller --noconfirm --onefile --windowed --name CobbleverseLauncher ^
  --add-data "config.json;." %ICON% ^
  --collect-data minecraft_launcher_lib ^
  launcher.py || goto :err

copy /y config.json dist\config.json >nul
echo.
echo Done! Send your friend the files in the "dist" folder:
echo   CobbleverseLauncher.exe  and  config.json
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
