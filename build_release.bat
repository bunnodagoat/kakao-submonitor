@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo [1/4] Generating icon...
python -c "from pathlib import Path; from tray_icon import ensure_app_icon; ensure_app_icon(Path('app_icon.ico'))"
if errorlevel 1 exit /b 1

echo [2/4] Building PyInstaller onedir bundle...
pyinstaller --clean --noconfirm build_release.spec
if errorlevel 1 exit /b 1

echo [3/4] Copying documentation...
copy /Y README.md dist\KakaoSubMonitor\README.md >nul
copy /Y LICENSE dist\KakaoSubMonitor\LICENSE >nul

echo [4/4] Creating portable ZIP...
if not exist release mkdir release
powershell -NoProfile -Command "Compress-Archive -Path 'dist\KakaoSubMonitor\*' -DestinationPath 'release\KakaoSubMonitor-v1.0.0-win64-portable.zip' -Force"
if errorlevel 1 exit /b 1

echo Done: release\KakaoSubMonitor-v1.0.0-win64-portable.zip
endlocal
