"""启动界面，或显式运行不接触游戏的离线工具。"""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
from queue import Queue, Empty
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
os.chdir(ROOT)
temp = ROOT / "local" / "tmp"
temp.mkdir(exist_ok=True, parents=True)
os.environ["TEMP"] = os.environ["TMP"] = str(temp)

from app.service import (Service, load_config, catalog, catalog_item_meta, catalog_meta, save_json,
                         DIAG, stamp, load_picture, preview_text)

RESTART_EXIT_CODE = 75


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return True
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_proc = kernel.OpenProcess
        open_proc.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_proc.restype = wintypes.HANDLE
        get_code = kernel.GetExitCodeProcess
        get_code.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        get_code.restype = wintypes.BOOL
        close_handle = kernel.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        handle = open_proc(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD(0)
            if not get_code(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            close_handle(handle)
    except OSError:
        return True


def _load_startup_config(check):
    if check:
        from app.rules import settings
        return settings()
    return load_config()


def desktop_modern(offline, *, web_only=False, port=0, watch_pid=0):
    from web_ui import WebAppServer, launch_desktop_window
    import platform_win

    check = os.environ.get("GARRISON_OFFLINE_CHECK") == "1"
    if check and not offline:
        raise RuntimeError("启动检查只允许离线模式")
    if not offline:
        platform_win.enable_dpi()

    cfg = _load_startup_config(check)
    service = Service(cfg, offline=offline)
    server = WebAppServer(service, cfg, catalog("operators"), catalog("items"),
                          port=port, operator_meta=catalog_meta(), item_meta=catalog_item_meta())
    url = server.start()
    closed = threading.Event()
    restarting = False
    active_pid = int(watch_pid or 0)

    def toggle():
        if service._busy:
            service.stop()
        else:
            server.trigger_hotkey_start(service.generation)

    def stop():
        service.stop()

    try:
        if check:
            with urllib.request.urlopen(url + "api/bootstrap", timeout=5) as resp:
                if resp.status != 200:
                    raise RuntimeError("现代界面引导接口异常")
            with urllib.request.urlopen(url + "api/avatar?name=%E8%AF%97%E6%80%80%E9%9B%85&fetch=0", timeout=5) as resp:
                if resp.status != 200:
                    raise RuntimeError("离线头像兜底接口异常")
            print("OFFLINE_UI_OK")
            return

        if not offline:
            threading.Thread(target=platform_win.hotkeys, args=(closed, toggle, stop), daemon=True).start()
        else:
            service.post(status="离线模式", log="已禁用游戏连接和真实快捷键。")

        print(f"卫戍协议小助手已启动：{url}", flush=True)
        proc = None
        if not web_only and active_pid <= 0:
            proc = launch_desktop_window(url)
            if proc is not None:
                active_pid = proc.pid

        try:
            while not closed.is_set():
                if server.restart_event.is_set():
                    restarting = True
                    time.sleep(0.18)
                    break
                if proc is not None and proc.poll() is not None:
                    break
                if proc is None and active_pid > 0 and not _pid_alive(active_pid):
                    break
                time.sleep(0.15)
        except KeyboardInterrupt:
            pass
    finally:
        closed.set()
        service.stop()
        port_used = server.port
        server.close()

    if restarting:
        restart_file = temp / "restart_state.json"
        restart_file.write_text(
            json.dumps({"port": port_used, "pid": active_pid}, ensure_ascii=False),
            encoding="utf-8",
        )
        raise SystemExit(RESTART_EXIT_CODE)


def desktop_legacy(offline):
    import tkinter as tk
    from tkinter import messagebox
    import platform_win
    from ui import App

    check = os.environ.get("GARRISON_OFFLINE_CHECK") == "1"
    if check and not offline:
        raise RuntimeError("启动检查只允许离线模式")
    if not offline:
        platform_win.enable_dpi()
    root = tk.Tk()
    if check:
        root.withdraw()
    try:
        cfg = _load_startup_config(check)
    except Exception as e:
        messagebox.showerror("设置无法读取", f"为保护锁格，已停止启动。请核对 local/config.json。\n{e}", parent=root)
        root.destroy()
        return
    service = Service(cfg, offline=offline)
    app = App(root, service, cfg, catalog("operators"), catalog("items"))
    closed = threading.Event()
    signals = Queue()

    def toggle():
        if service._busy:
            service.stop()
        else:
            signals.put((service.fail_safe, service.generation))

    def stop():
        service.stop()
        while not signals.empty():
            try:
                signals.get_nowait()
            except Empty:
                break

    def process():
        try:
            event, generation = signals.get_nowait()
            if event is service.fail_safe and not closed.is_set() and not service._busy:
                app.command("start", generation=generation)
        except Empty:
            pass
        finally:
            if not closed.is_set():
                root.after(25, process)

    def close():
        closed.set()
        stop()
        if service.worker and service.worker.is_alive():
            root.after(40, close)
            return
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    if not offline:
        threading.Thread(target=platform_win.hotkeys, args=(closed, toggle, stop), daemon=True).start()
    else:
        service.post(status="离线模式", log="已禁用游戏连接和真实快捷键。")
    process()
    if check:
        if not service.offline or str(app.start_button["state"]) != "disabled":
            raise RuntimeError("离线保护未启用")
        root.after(80, close)
    try:
        root.mainloop()
        if check:
            print("OFFLINE_UI_OK")
    finally:
        closed.set()
        service.stop()


desktop = desktop_legacy


def _frozen_is_admin() -> bool:
    try:
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        check = shell.IsUserAnAdmin
        check.argtypes, check.restype = [], wintypes.BOOL
        return bool(check())
    except OSError:
        return False


def _frozen_elevate_once(argv_tail: list[str]) -> int:
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    run = shell.ShellExecuteW
    run.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                    wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    run.restype = ctypes.c_ssize_t
    args_str = subprocess.list2cmdline(["--elevated", *argv_tail])
    return int(run(None, "runas", sys.executable, args_str, str(ROOT), 1))


def _supervise_modern(args):
    """非 bootstrap 直接启动时内置轻守护，确保点击「重启」后子进程不被终端作业组提前收掉。"""
    env = dict(os.environ, GARRISON_SUPERVISED="1")
    restart_file = temp / "restart_state.json"
    restart_file.unlink(missing_ok=True)
    if getattr(sys, "frozen", False):
        base = [sys.executable, "--elevated"]
    else:
        base = [sys.executable, "-E", "-s", "-B", "-X", "utf8", "main.py"]
    if args.offline:
        base.append("--offline")
    if args.web_only:
        base.append("--web-only")
    extra = []
    if args.port:
        extra.extend(["--port", str(args.port)])
    if args.watch_pid:
        extra.extend(["--watch-pid", str(args.watch_pid)])
    while True:
        rc = subprocess.call(base + extra, cwd=str(ROOT), env=env)
        if rc != RESTART_EXIT_CODE or not restart_file.is_file():
            raise SystemExit(rc)
        try:
            info = json.loads(restart_file.read_text(encoding="utf-8"))
            restart_file.unlink(missing_ok=True)
            extra = ["--port", str(int(info["port"])), "--watch-pid", str(int(info.get("pid", 0)))]
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            extra = []


def main():
    parser = argparse.ArgumentParser(description="卫戍协议小助手")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="禁用真实输入和游戏连接")
    group.add_argument("--simulate", action="store_true", help="虚拟时钟模拟 60 秒")
    group.add_argument("--realtime-sim", action="store_true", help="真实计时、模拟商店，约 60 秒")
    group.add_argument("--inspect", nargs="+", help="只读分析本地图片，不保存图片")
    parser.add_argument("--legacy-ui", action="store_true", help="使用旧版 Tkinter 界面")
    parser.add_argument("--web-only", action="store_true", help="仅启动本地 Web 服务，不自动弹窗口")
    parser.add_argument("--port", type=int, default=0, help="指定本地服务端口（默认随机空闲端口）")
    parser.add_argument("--watch-pid", type=int, default=0, help="内部参数：热重启后继续绑定原窗口进程")
    parser.add_argument("--elevated", action="store_true", help="内部参数：已完成提权")
    args = parser.parse_args()
    # Frozen EXE live mode: auto-request Windows Admin once so key/mouse control works in-game!
    if (getattr(sys, "frozen", False) and not args.offline and not args.simulate
            and not args.realtime_sim and not args.inspect
            and os.environ.get("GARRISON_OFFLINE_CHECK") != "1"
            and os.environ.get("GARRISON_SUPERVISED") != "1"):
        if not _frozen_is_admin():
            if args.elevated:
                print("未获得管理员权限，已退出（离线体验请使用「离线预览」快捷方式）。")
                raise SystemExit(1)
            rc = _frozen_elevate_once([a for a in sys.argv[1:] if a != "--elevated"])
            raise SystemExit(0 if rc > 32 else 1)
    if args.simulate or args.realtime_sim:
        from app.simulator import simulate
        from app.metrics import readable
        report = simulate(realtime=args.realtime_sim)
        result = DIAG / ("simulation_" + stamp() + ".json")
        save_json(result, report)
        print(readable(report), report["simulator"])
        print(report["windows"], report["reason"], report["problems"])
        print(result)
        return
    if args.inspect:
        from vision import Vision
        v = Vision(None)
        for path in args.inspect:
            scene = v.scan(load_picture(path), balance=True)
            print(Path(path).name, preview_text(scene), scene.bench, scene.gear)
        return
    if args.legacy_ui:
        desktop_legacy(args.offline)
    else:
        check = os.environ.get("GARRISON_OFFLINE_CHECK") == "1"
        supervised = (os.environ.get("GARRISON_MANAGED_BY_BOOTSTRAP") == "1"
                      or os.environ.get("GARRISON_SUPERVISED") == "1")
        if not check and not supervised:
            _supervise_modern(args)
        else:
            desktop_modern(args.offline, web_only=args.web_only, port=args.port, watch_pid=args.watch_pid)


if __name__ == "__main__":
    main()
