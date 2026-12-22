@echo off
rem Run with console for debugging
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" "%~dp0app.py" %*
