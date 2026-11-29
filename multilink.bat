@echo off
chcp 65001 >nul
title multilink
cd /d "%~dp0"
python -u multilink.py --system-proxy %*
pause
