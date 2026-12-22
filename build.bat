@echo off
rem 重新打包单文件 exe 到 dist\CuktechWidget.exe（需要 .venv 里装好 pyinstaller）
cd /d "%~dp0"
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name CuktechWidget --icon assets\icon.ico ^
  --add-data "web;web" --add-data "assets;assets" ^
  --hidden-import webview.platforms.winforms ^
  --hidden-import webview.platforms.edgechromium ^
  --hidden-import pystray._win32 ^
  --collect-submodules webview --log-level WARN app.py
if errorlevel 1 (
  echo 打包失败
  exit /b 1
)
echo 完成：dist\CuktechWidget.exe
