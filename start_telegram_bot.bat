@echo off
title Real Estate Lead Engine - Telegram Bot
cd /d "%~dp0"
echo ========================================================
echo  Real Estate Lead Engine - Telegram Mobile Controller
echo ========================================================
echo.
echo Starting Telegram Bot listener...
echo You can now send city names from your mobile Telegram app!
echo.
.\.venv\Scripts\python.exe -u -m src.telegram_bot
pause
