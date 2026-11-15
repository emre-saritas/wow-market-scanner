@echo off
rem Double-click launcher: runs a fresh scan with the default settings; extra arguments are passed through.
chcp 65001 >nul
rem wide window so the table fits
mode con: cols=200 lines=60
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
uv run python -m wow_market scan %*
if errorlevel 1 echo. & echo Scan failed (exit code %errorlevel%).
echo.
pause
