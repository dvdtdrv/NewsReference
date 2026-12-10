@echo off
rem Double-click once: makes the bot's private signing key in bot_key_PRIVATE.txt (see make_bot_key.py).
cd /d "%~dp0"
set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"
set PYTHONIOENCODING=utf-8
"%PY%" make_bot_key.py %*
echo.
pause
