"""由启动小助手.bat 运行。以管理员身份启动至多一次，不转发外部参数。"""
import ctypes
import json
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = Path(sys.executable)
RESTART_EXIT_CODE = 75


def _admin():
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    check = shell.IsUserAnAdmin
    check.argtypes, check.restype = [], wintypes.BOOL
    return bool(check())


def _elevate():
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    run = shell.ShellExecuteW
    run.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                    wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    run.restype = ctypes.c_ssize_t
    args = subprocess.list2cmdline(["-I", "-B", "-X", "utf8",
                                    str(Path(__file__).resolve()), "--elevated"])
    return run(None, "runas", str(PYTHON), args, str(ROOT), 1)


def _run_single():
    """只在同一登录会话内互斥，避免多个助手同时接收 F8。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes, create.restype = [ctypes.c_void_p, wintypes.BOOL,
                                       wintypes.LPCWSTR], wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes, close.restype = [wintypes.HANDLE], wintypes.BOOL
    ctypes.set_last_error(0)
    guard = create(None, False, r"Local\GarrisonAssistant_PC_09d7413ae28b")
    code = ctypes.get_last_error()
    if not guard:
        raise OSError(code, "无法确认是否已有助手在运行")
    try:
        if code == 183:  # ERROR_ALREADY_EXISTS
            print("小助手已打开。为防止多次按键，请使用已打开的窗口。")
            return 1
        temp = ROOT / "local" / "tmp"
        temp.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, TMP=str(temp), TEMP=str(temp), GARRISON_MANAGED_BY_BOOTSTRAP="1")
        restart_file = temp / "restart_state.json"
        restart_file.unlink(missing_ok=True)
        extra = []
        while True:
            rc = subprocess.call([str(PYTHON), "-E", "-s", "-B", "-X", "utf8", "main.py", *extra],
                                 cwd=str(ROOT), env=env)
            if rc != RESTART_EXIT_CODE or not restart_file.is_file():
                return rc
            try:
                info = json.loads(restart_file.read_text(encoding="utf-8"))
                restart_file.unlink(missing_ok=True)
                extra = ["--port", str(int(info["port"])), "--watch-pid", str(int(info.get("pid", 0)))]
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                extra = []
    finally:
        close(guard)


def main(elevated=False):
    if not (ROOT / "main.py").is_file():
        print("未找到主程序 main.py，请检查是否已完整解压。")
        return 1
    if _admin():
        return _run_single()
    if elevated:
        print("仍未获得管理员权限，已停止，避免重复弹窗。")
        return 1
    result = _elevate()
    if result <= 32:
        print(f"授权被取消或 Windows 无法启动程序（返回值 {result}），已停止。")
        return 1
    return 0


if __name__ == "__main__":
    elevated = "--elevated" in sys.argv[1:]
    try:
        code = main(elevated)
    except OSError as exc:
        print(f"小助手启动失败，{exc}")
        code = 1
    if code and elevated and sys.stdin.isatty():
        input("按回车关闭此窗口。")
    raise SystemExit(code)
