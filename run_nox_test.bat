@echo off
rem Isolated NOX test profile - separate config/logs, can run beside the MEmu bot.
set LASTZBOT_APP_DIR=C:\bot\nox_test
set LASTZBOT_INSTANCE=_NOX
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d C:\bot
python gui.py
