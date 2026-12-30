"""轻量热更新检查、镜像回退下载、SHA256 校验与安全解包暂存（仅用标准库，零额外依赖）。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

from .version import (
    APP_VERSION,
    MANIFEST_RAW_URL,
    RELEASES_PAGE,
    SHELL_VERSION,
    is_newer_version,
)

# 实测可用的国内 GitHub 加速镜像前缀 + GitHub 官方直连兜底
MIRROR_PREFIXES = (
    ("gh-proxy.org", "https://gh-proxy.org/"),
    ("ghproxy.net", "https://ghproxy.net/"),
    ("hk.gh-proxy.com", "https://hk.gh-proxy.com/"),
    ("github直连", ""),
)

MAX_MANIFEST_BYTES = 256 * 1024
MAX_HOTFIX_BYTES = 15 * 1024 * 1024
MAX_HOTFIX_FILES = 500
MAX_HOTFIX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
_USER_AGENT = f"StrongholdProtocolAssistant/{APP_VERSION}"


def can_hot_update(root: Path) -> bool:
    """仅打包版且采用外置 runtime/ 结构时启用原位代码热更新（源码仓库提示 git pull 或前往 Releases）。"""
    return bool(getattr(sys, "frozen", False) and (Path(root) / "runtime" / "main.py").is_file())


def mirror_urls(raw_url: str, mirrors=MIRROR_PREFIXES) -> list[tuple[str, str]]:
    out = []
    for label, prefix in mirrors:
        if prefix:
            out.append((label, prefix + raw_url))
        else:
            out.append((label, raw_url))
    return out


def _http_get_bytes(url: str, *, timeout: float, max_bytes: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        if status != 200:
            raise OSError(f"HTTP {status}")
        chunks = []
        total = 0
        while True:
            buf = resp.read(65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError("下载体积超出安全上限")
            chunks.append(buf)
        return b"".join(chunks)


def fetch_manifest(
    raw_url: str = MANIFEST_RAW_URL,
    *,
    mirrors=MIRROR_PREFIXES,
    timeout: float = 4.5,
    fetcher=None,
) -> tuple[dict, str]:
    """按国内镜像→直连顺序拉取并校验 update_manifest.json，返回 (manifest_dict, mirror_label)。"""
    get_fn = fetcher or _http_get_bytes
    last_err = None
    for label, url in mirror_urls(raw_url, mirrors):
        try:
            raw = get_fn(url, timeout=timeout, max_bytes=MAX_MANIFEST_BYTES)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or not str(data.get("version", "")).strip():
                raise ValueError("更新清单格式无效")
            return data, label
        except Exception as exc:
            last_err = f"{label}: {exc}"
            continue
    raise RuntimeError(f"暂无法连接更新服务器（{last_err or '网络超时'}）")


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """严格防止 Zip Slip 路径穿越地解压热更新包，并核验核心入口文件存在。"""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if not infos:
            raise ValueError("热更新压缩包为空")
        if len(infos) > MAX_HOTFIX_FILES:
            raise ValueError(f"热更新包内文件数超出安全上限（{len(infos)} > {MAX_HOTFIX_FILES}），已中止")
        declared_total = sum(max(0, int(info.file_size)) for info in infos)
        if declared_total > MAX_HOTFIX_UNCOMPRESSED_BYTES:
            raise ValueError("热更新包解压后体积超出安全上限，已中止")
        written_total = 0
        for info in infos:
            norm_name = info.filename.replace("\\", "/")
            if norm_name.startswith("/") or ":" in norm_name:
                raise ValueError(f"检测到非法压缩包路径：{info.filename}")
            parts = PurePosixPath(norm_name).parts
            if any(p in ("..", "") for p in parts):
                raise ValueError(f"检测到越界压缩包路径：{info.filename}")
            target = (dest_dir / Path(*parts)).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise ValueError(f"压缩包路径逃逸目标目录：{info.filename}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        written_total += len(chunk)
                        if written_total > MAX_HOTFIX_UNCOMPRESSED_BYTES:
                            raise ValueError("热更新包解压体积超出安全上限，已中止")
                        dst.write(chunk)

    if not (dest_dir / "main.py").is_file() or not (dest_dir / "app" / "version.py").is_file():
        raise ValueError("热更新包缺少核心入口文件（main.py 或 app/version.py），已中止")


def download_and_stage_hotfix(
    root: Path,
    manifest: dict,
    *,
    mirrors=MIRROR_PREFIXES,
    timeout: float = 15.0,
    fetcher=None,
    allow_nonfrozen: bool = False,
) -> dict:
    """下载、SHA256 核验并安全暂存热更新至 local/pending_runtime（不覆盖正在运行的旧代码）。"""
    root = Path(root)
    if not allow_nonfrozen and not can_hot_update(root):
        raise RuntimeError("当前为源码运行模式，请前往 GitHub Releases 下载新版或执行 git pull。")

    target_ver = str(manifest.get("version") or "").strip()
    min_shell = int(manifest.get("min_shell_version") or 1)
    if min_shell > SHELL_VERSION:
        raise RuntimeError("该版本包含底层运行库升级，需前往 Releases 下载新版安装程序覆盖安装。")

    hotfix_url = str(manifest.get("hotfix_url") or "").strip()
    expected_sha = str(manifest.get("hotfix_sha256") or "").strip().lower()
    if not hotfix_url or len(expected_sha) != 64:
        raise RuntimeError("更新清单缺少有效的热更新包地址或 SHA256 校验值。")

    get_fn = fetcher or _http_get_bytes
    last_err = None
    zip_bytes = None
    used_mirror = ""
    for label, url in mirror_urls(hotfix_url, mirrors):
        try:
            data = get_fn(url, timeout=timeout, max_bytes=MAX_HOTFIX_BYTES)
            actual_sha = hashlib.sha256(data).hexdigest().lower()
            if actual_sha != expected_sha:
                raise ValueError(f"SHA256 校验不通过（期望 {expected_sha[:10]}…，实际 {actual_sha[:10]}…）")
            zip_bytes = data
            used_mirror = label
            break
        except Exception as exc:
            last_err = f"{label}: {exc}"
            continue

    if zip_bytes is None:
        raise RuntimeError(f"热更新包下载或校验失败（{last_err or '网络中断'}）")

    tmp_dir = root / "local" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    zip_path = tmp_dir / f"hotfix_{target_ver}.zip"
    staging_dir = root / "local" / "pending_runtime_staging"
    pending_dir = root / "local" / "pending_runtime"
    meta_file = root / "local" / "pending_meta.json"

    meta_payload = json.dumps(
        {
            "from_version": APP_VERSION,
            "to_version": target_ver,
            "sha256": expected_sha,
            "mirror": used_mirror,
            "staged_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        ensure_ascii=False,
        indent=2,
    )
    moved_pending = False
    try:
        zip_path.write_bytes(zip_bytes)
        _safe_extract_zip(zip_path, staging_dir)
        # 在移动 staging_dir -> pending_dir 之前先删压缩包、写入完整提交标记与元数据：
        # 任何一步写盘失败都不会产生已提交的 pending_runtime，从根源杜绝报错后下次仍被安装（P1-15）！
        zip_path.unlink(missing_ok=True)
        (staging_dir / ".hotfix_committed").write_text(meta_payload, encoding="utf-8")
        meta_file.write_text(meta_payload, encoding="utf-8")
        if pending_dir.exists():
            shutil.rmtree(pending_dir)
        # 必须走同分区原子 os.rename（绝不使用会静默降级为残缺 copytree 的 shutil.move，P1-15）！
        os.rename(str(staging_dir), str(pending_dir))
        moved_pending = True
    except Exception:
        if moved_pending and pending_dir.exists():
            shutil.rmtree(pending_dir, ignore_errors=True)
        meta_file.unlink(missing_ok=True)
        raise
    finally:
        zip_path.unlink(missing_ok=True)
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    return {
        "ok": True,
        "ready_to_restart": True,
        "version": target_ver,
        "mirror": used_mirror,
        "size": len(zip_bytes),
    }


class UpdateManager:
    """线程安全的后台版本检测与一键热更新控制器。"""

    def __init__(self, root: Path, *, offline: bool = False, manifest_url: str = MANIFEST_RAW_URL,
                 fetcher=None, allow_nonfrozen: bool = False):
        self.root = Path(root)
        self.offline = bool(offline)
        self.manifest_url = manifest_url
        self._fetcher = fetcher
        self._allow_nonfrozen = bool(allow_nonfrozen)
        self._lock = threading.Lock()
        self._apply_lock = threading.Lock()
        self._manifest: dict | None = None
        self._status = {
            "state": "idle",
            "current_version": APP_VERSION,
            "shell_version": SHELL_VERSION,
            "can_hot_update": self._allow_nonfrozen or can_hot_update(self.root),
            "latest_version": "",
            "has_update": False,
            "needs_full_installer": False,
            "changelog": [],
            "hotfix_size": 0,
            "installer_url": RELEASES_PAGE,
            "releases_url": RELEASES_PAGE,
            "mirror_used": "",
            "message": "",
            "checked_at": 0.0,
        }

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._status)

    def check_sync(self) -> dict:
        if self.offline:
            with self._lock:
                self._status.update(state="idle", message="离线预览模式不联网检测更新。")
                return dict(self._status)
        with self._lock:
            if self._status["state"] == "downloading":
                return dict(self._status)
            self._status.update(state="checking", message="正在检查新版本…")
        try:
            manifest, mirror = fetch_manifest(self.manifest_url, fetcher=self._fetcher)
            latest = str(manifest.get("version") or "").strip()
            has_upd = is_newer_version(latest, APP_VERSION)
            min_shell = int(manifest.get("min_shell_version") or 1)
            needs_full = min_shell > SHELL_VERSION
            notes = manifest.get("changelog") or []
            if isinstance(notes, str):
                notes = [notes]
            with self._lock:
                self._manifest = manifest
                self._status.update(
                    state="available" if has_upd else "up_to_date",
                    latest_version=latest,
                    has_update=has_upd,
                    needs_full_installer=needs_full,
                    changelog=[str(x) for x in notes[:8]],
                    hotfix_size=int(manifest.get("hotfix_size") or 0),
                    installer_url=str(manifest.get("installer_url") or RELEASES_PAGE),
                    releases_url=RELEASES_PAGE,
                    mirror_used=mirror,
                    message=(
                        f"发现新版本 v{latest}（{mirror}）"
                        if has_upd
                        else f"当前已是最新版 v{APP_VERSION}"
                    ),
                    checked_at=time.time(),
                )
                return dict(self._status)
        except Exception as exc:
            with self._lock:
                self._status.update(
                    state="error",
                    message=str(exc),
                    checked_at=time.time(),
                )
                return dict(self._status)

    def check_async(self, *, delay: float = 0.0) -> None:
        if self.offline:
            return
        with self._lock:
            if self._status["state"] in ("checking", "downloading"):
                return

        def _worker():
            if delay > 0:
                time.sleep(delay)
            self.check_sync()

        threading.Thread(target=_worker, daemon=True, name="update-check").start()

    def apply_sync(self, on_ready=None) -> dict:
        if not self._apply_lock.acquire(blocking=False):
            raise RuntimeError("热更新正在进行中，请稍候。")
        try:
            with self._lock:
                manifest = dict(self._manifest) if self._manifest else None
            if manifest is None:
                st = self.check_sync()
                if not st.get("has_update"):
                    return st
                with self._lock:
                    manifest = dict(self._manifest) if self._manifest else None
            if not manifest:
                raise RuntimeError("未能获取更新清单，请稍后重试。")
            with self._lock:
                self._status.update(state="downloading", message=f"正在下载热更新 v{manifest.get('version', '')}…")
            try:
                res = download_and_stage_hotfix(
                    self.root,
                    manifest,
                    fetcher=self._fetcher,
                    allow_nonfrozen=self._allow_nonfrozen,
                )
                with self._lock:
                    self._status.update(
                        state="ready",
                        mirror_used=res["mirror"],
                        message=f"v{res['version']} 校验通过，正在原地重启生效…",
                    )
                    snap = dict(self._status)
                if callable(on_ready):
                    on_ready()
                return snap
            except Exception as exc:
                with self._lock:
                    self._status.update(state="error", message=str(exc))
                raise
        finally:
            self._apply_lock.release()
