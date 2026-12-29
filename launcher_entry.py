"""打包版 EXE 轻量入口壳：负责外置 runtime/ 热更原子切换、启动崩溃自动回滚、提权与热重启守护。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

RESTART_EXIT_CODE = 75
_MUTEX_NAME = r"Local\GarrisonAssistant_PC_09d7413ae28b"


def _root_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _runtime_dir(root: Path) -> Path:
    rt = root / "runtime"
    if (rt / "main.py").is_file():
        return rt
    return root


def _append_updater_log(root: Path, text: str) -> None:
    try:
        log_dir = root / "local" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "updater.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now().isoformat(timespec='seconds')} {text}\n")
    except OSError:
        pass


def apply_pending_runtime(root: Path) -> bool:
    """在任何 runtime 模块被导入前，将已完整提交的待生效热更新包原子切换进 runtime/。"""
    pending = root / "local" / "pending_runtime"
    meta_file = root / "local" / "pending_meta.json"
    commit_marker = pending / ".hotfix_committed"
    # 必须同时具备完整核心入口（main.py + app/version.py）以及可解析的有效 JSON 提交标记，严防残缺目录或损坏元数据被接管（P1-15）！
    if (
        not (pending / "main.py").is_file()
        or not (pending / "app" / "version.py").is_file()
        or not commit_marker.is_file()
    ):
        return False
    try:
        meta = json.loads(commit_marker.read_text(encoding="utf-8"))
        to_ver = meta.get("to_version") if isinstance(meta, dict) else None
        if not isinstance(to_ver, str) or not to_ver.strip():
            return False
    except (OSError, json.JSONDecodeError):
        return False
    runtime = root / "runtime"
    backup = root / "local" / "backup_runtime"
    trial = root / "local" / "tmp" / "hotfix_trial.json"
    trial.parent.mkdir(parents=True, exist_ok=True)
    backed_up = False
    try:
        if not runtime.exists() and (backup / "main.py").is_file():
            # 若上次热更新在备份旧 runtime 后、新版本接管前异常中断，绝不删除唯一旧版备份，先将其恢复为 runtime。
            os.rename(str(backup), str(runtime))
        if backup.exists():
            shutil.rmtree(backup)
        if runtime.exists():
            os.rename(str(runtime), str(backup))
            backed_up = True
        # 在新 runtime 接管前先行落盘试运行标记（P1-14）：即使 os.rename(pending, runtime) 后瞬间断电，下次启动也能自动回滚旧版！
        trial.write_text(
            json.dumps(
                {
                    "applied_at": datetime.now().isoformat(timespec="seconds"),
                    "from_version": meta.get("from_version", ""),
                    "to_version": meta.get("to_version", ""),
                    "phase": "swapping",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.rename(str(pending), str(runtime))
        (runtime / ".hotfix_committed").unlink(missing_ok=True)
        meta_file.unlink(missing_ok=True)
        _append_updater_log(root, f"已切换热更新 runtime -> {meta.get('to_version', 'unknown')}")
        return True
    except Exception as exc:
        _append_updater_log(root, f"切换热更新失败，正在恢复旧版：{exc}")
        if backed_up:
            try:
                if not backup.exists():
                    _append_updater_log(root, "严重错误：旧版备份目录缺失且新版本未完成校验，拒绝启动。")
                    raise RuntimeError(f"热更新切换失败且旧版备份缺失，已拒绝启动：{exc}") from exc
                if runtime.exists():
                    failed_dir = root / "local" / "failed_runtime"
                    if failed_dir.exists():
                        shutil.rmtree(failed_dir, ignore_errors=True)
                    os.rename(str(runtime), str(failed_dir))
                os.rename(str(backup), str(runtime))
                trial.unlink(missing_ok=True)
                if not (runtime / "main.py").is_file():
                    raise RuntimeError(f"热更新回滚后 runtime/main.py 缺失，已拒绝启动：{exc}") from exc
            except OSError as rex:
                _append_updater_log(root, f"严重错误：回滚旧版失败，拒绝启动残缺目录：{rex}")
                raise RuntimeError(f"热更新切换与回滚均失败，已拒绝启动：{rex}") from exc
        return False


def rollback_runtime(root: Path, reason: str = "") -> bool:
    """热更新后的新代码若在启动就绪前崩溃，自动回滚至 local/backup_runtime/。"""
    backup = root / "local" / "backup_runtime"
    runtime = root / "runtime"
    trial = root / "local" / "tmp" / "hotfix_trial.json"
    if not (backup / "main.py").is_file():
        trial.unlink(missing_ok=True)
        return False
    try:
        failed_dir = root / "local" / "failed_runtime"
        if failed_dir.exists():
            shutil.rmtree(failed_dir, ignore_errors=True)
        if runtime.exists():
            shutil.move(str(runtime), str(failed_dir))
        shutil.move(str(backup), str(runtime))
        trial.unlink(missing_ok=True)
        _append_updater_log(root, f"新热更新启动异常，已自动回滚旧版：{reason}")
        return True
    except Exception as exc:
        _append_updater_log(root, f"回滚失败：{exc}")
        return False


def _is_admin() -> bool:
    try:
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        check = shell.IsUserAnAdmin
        check.argtypes, check.restype = [], wintypes.BOOL
        return bool(check())
    except OSError:
        return False


def _elevate_once(root: Path, argv_tail: list[str]) -> int:
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    run = shell.ShellExecuteW
    run.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    run.restype = ctypes.c_ssize_t
    args_str = subprocess.list2cmdline(["--elevated", *argv_tail])
    return int(run(None, "runas", sys.executable, args_str, str(root), 1))


def _acquire_single_instance_mutex(root: Path):
    """实机打包版单实例互斥锁：防止双开导致两个热键/输入守护同时抢占 F8/F9。"""
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateMutexW
        create.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        create.restype = wintypes.HANDLE
        close = kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        guard = create(None, False, _MUTEX_NAME)
        code = ctypes.get_last_error()
        if not guard:
            _append_updater_log(root, f"创建单实例互斥锁失败（Win32 错误 {code}），保守中止以防双开。")
            return None, None, False
        if code == 183:  # ERROR_ALREADY_EXISTS
            close(guard)
            _append_updater_log(root, "检测到已有一个卫戍小助手实例正在运行，已阻止重复启动。")
            return None, None, False
        return guard, close, True
    except OSError as exc:
        _append_updater_log(root, f"单实例互斥锁检测异常：{exc}，保守中止以防双开。")
        return None, None, False


def _supervise_frozen(root: Path, argv: list[str]) -> int:
    """外层轻守护进程：不导入 runtime 代码，只负责热更切换、崩溃回滚与热重启。"""
    is_offline = "--offline" in argv
    guard = close_guard = None
    if not is_offline:
        guard, close_guard, acquired = _acquire_single_instance_mutex(root)
        if not acquired:
            return 1
    try:
        return _supervise_frozen_loop(root, argv)
    finally:
        if guard and close_guard:
            try:
                close_guard(guard)
            except OSError:
                pass


def _supervise_frozen_loop(root: Path, argv: list[str]) -> int:
    temp = root / "local" / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    restart_file = temp / "restart_state.json"
    trial_file = temp / "hotfix_trial.json"
    restart_file.unlink(missing_ok=True)

    # 若上次热更新在完成启动前崩溃残留了 trial 标记，先自动回滚！
    if trial_file.is_file():
        rollback_runtime(root, "检测到上次热更新未正常启动")

    env = dict(os.environ, GARRISON_SUPERVISED="1", TEMP=str(temp), TMP=str(temp))
    clean_argv = [a for a in argv if a not in ("--elevated",)]
    extra: list[str] = []
    rolled_back_once = False

    while True:
        try:
            apply_pending_runtime(root)
        except RuntimeError as exc:
            _append_updater_log(root, f"守护进程中止启动：{exc}")
            return 1
        cmd = [sys.executable, "--elevated", *clean_argv, *extra]
        rc = subprocess.call(cmd, cwd=str(root), env=env)
        if rc == RESTART_EXIT_CODE and restart_file.is_file():
            try:
                info = json.loads(restart_file.read_text(encoding="utf-8"))
                restart_file.unlink(missing_ok=True)
                extra = []
                if info.get("port"):
                    extra.extend(["--port", str(int(info["port"]))])
                if info.get("pid"):
                    extra.extend(["--watch-pid", str(int(info["pid"]))])
                # 清理原 argv 中可能带入的旧 --port / --watch-pid，避免重复传参
                filtered = []
                skip_next = False
                for tok in clean_argv:
                    if skip_next:
                        skip_next = False
                        continue
                    if tok in ("--port", "--watch-pid"):
                        skip_next = True
                        continue
                    filtered.append(tok)
                clean_argv = filtered
                continue
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                extra = []
                continue
        if rc != 0 and trial_file.is_file() and not rolled_back_once:
            if rollback_runtime(root, f"子进程异常退出 rc={rc}"):
                rolled_back_once = True
                extra = []
                continue
        return rc


def main() -> None:
    root = _root_dir()
    argv = sys.argv[1:]
    if getattr(sys, "frozen", False):
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
    os.chdir(root)

    is_offline = "--offline" in argv
    is_tool = any(flag in argv for flag in ("--simulate", "--realtime-sim", "--inspect"))
    is_check = os.environ.get("GARRISON_OFFLINE_CHECK") == "1"
    is_supervised = (
        os.environ.get("GARRISON_SUPERVISED") == "1"
        or os.environ.get("GARRISON_MANAGED_BY_BOOTSTRAP") == "1"
    )
    is_elevated_flag = "--elevated" in argv

    # 打包版实机模式：提权一次（仅在外层守护执行，子进程直接运行）
    if getattr(sys, "frozen", False) and not is_offline and not is_tool and not is_check and not is_supervised:
        if not _is_admin():
            if is_elevated_flag:
                raise SystemExit(1)
            rc = _elevate_once(root, [a for a in argv if a != "--elevated"])
            raise SystemExit(0 if rc > 32 else 1)
        raise SystemExit(_supervise_frozen(root, argv))

    # 离线界面非检查模式也走外层轻守护，保证「重启 / 热更新」可用
    if getattr(sys, "frozen", False) and is_offline and not is_check and not is_supervised:
        raise SystemExit(_supervise_frozen(root, argv))

    # 工具或直接运行模式：同样在导入前应用可能存在的待切换热更
    try:
        apply_pending_runtime(root)
    except RuntimeError as exc:
        _append_updater_log(root, f"启动中止：{exc}")
        raise SystemExit(1)
    rt = _runtime_dir(root)
    rt_str = str(rt)
    if rt_str not in sys.path:
        sys.path.insert(0, rt_str)

    try:
        import main as app_main
        app_main.main()
    except SystemExit:
        raise
    except Exception as exc:
        import traceback
        trial_file = root / "local" / "tmp" / "hotfix_trial.json"
        tb = traceback.format_exc()
        _append_updater_log(root, f"启动异常：{type(exc).__name__}: {exc}\n{tb}")
        if trial_file.is_file():
            rollback_runtime(root, f"{type(exc).__name__}: {exc}")
            # 用 SystemExit(1) 干净退出，绝不在 --noconsole EXE 中弹出阻塞式未捕获异常框
            raise SystemExit(1)
        if getattr(sys, "frozen", False):
            raise SystemExit(1)
        raise


if __name__ == "__main__":
    main()
