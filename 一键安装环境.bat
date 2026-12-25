@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
echo ========================================================
echo   卫戍协议小助手 - 一键创建本地 Python 虚拟环境 (.venv)
echo ========================================================
where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到系统 Python，请先前往 python.org 安装 Python 3.10~3.12 并勾选 Add Python to PATH。
    pause
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    echo [1/2] 正在创建独立虚拟环境 .venv ...
    python -m venv .venv || (pause & exit /b 1)
)
echo [2/2] 正在安装依赖包 (rapidocr / opencv / pillow / onnxruntime) ...
".venv\Scripts\python.exe" -m pip install -U pip -i https://pypi.tuna.tsinghua.edu.cn/simple
".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo [提示] 镜像源安装失败，尝试默认 PyPI 安装...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (pause & exit /b 1)
)
echo.
echo [完成] 环境安装成功！现在可以双击「离线预览.bat」先体验界面，或双击「启动小助手.bat」实机使用。
pause
exit /b 0
