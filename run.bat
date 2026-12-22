@echo off
rem Cuktech Widget launcher (no console window)
cd /d "%~dp0"
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0app.py" %*
