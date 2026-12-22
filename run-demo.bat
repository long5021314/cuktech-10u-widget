@echo off
rem Demo mode (fake data, no Bluetooth)
cd /d "%~dp0"
start "" "%~dp0.venv\Scripts\python.exe" "%~dp0app.py" --demo %*
