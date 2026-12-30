@echo off
cd /d "%~dp0" || exit /b 1
python scripts\menu_bridge.py install-all
if errorlevel 1 (pause & exit /b 1)
powershell.exe -NoProfile -File scripts\menu-auto.ps1
if errorlevel 1 (pause & exit /b 1)
echo FL Rust Wrapper installed.
pause
