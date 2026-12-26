@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo   ============================================================
echo     AI Girlfriend · 一键安装运行环境与本地开源模型
echo   ============================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 (
    echo.
    echo   [提示] 安装未完全成功，请查看上方报错信息后重试（支持断点续传）。
    pause
    exit /b 1
)
echo.
pause
