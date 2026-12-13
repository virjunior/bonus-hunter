@echo off
chcp 65001 >nul
title Bonus Hunter
cd /d "%~dp0"
python hunter.py
echo.
pause
