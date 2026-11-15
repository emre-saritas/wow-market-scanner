@echo off
rem Data build for Fletch: MarketLadder with fresh Blackwater history (Task Scheduler "MarketLadder history publish").
cd /d "%~dp0.."
echo ==== %date% %time% >> publish.log
uv run python scripts\publish_addon.py >> publish.log 2>&1
