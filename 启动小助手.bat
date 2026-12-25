@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "PYTHON="
if defined GARRISON_PYTHON if exist "%GARRISON_PYTHON%" set "PYTHON=%GARRISON_PYTHON%"
if not defined PYTHON if exist "%~dp0.venv\Scripts\python.exe" set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not defined PYTHON for /f "delims=" %%P in ('where python 2^>nul') do if not defined PYTHON set "PYTHON=%%P"
if not defined PYTHON (
    echo 未找到 Python 运行环境，请先双击「一键安装环境.bat」或安装 Python 3.10+。
    pause
    exit /b 1
)
"%PYTHON%" -I -B -X utf8 "platform_win\bootstrap.py"
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
