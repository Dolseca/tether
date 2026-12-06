@echo off
title Tether
cd /d "%~dp0pc"
python server.py --open
pause
