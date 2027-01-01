"""脱敏排障摘要与离线排障包导出。严格不读取或泄露账号、令牌、本机用户名与绝对路径。"""
from __future__ import annotations

from datetime import datetime
import io
import json
from pathlib import Path
import platform
import re
import zipfile

_WIN_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/](?:[^\\/\r\n:\"'<>|;,)}\]；。，！？]+[\\/])*[^\s\\/\r\n:\"'<>|;,)}\]；。，！？]+"
)
_WIN_BARE_USER_RE = re.compile(
    r"(?i)[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/][^\\/\r\n:\"'<>|;,)}\]；。，！？]+"
)
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|;,)}\]；。，！？]+")
_TOKEN_RE = re.compile(
    r"(?i)(['\"]?(?:X-Session-Token|Authorization|access_token|api_token|auth_token|session_token|token|secret|password|cookie)['\"]?\s*[:=]\s*)"
    r"(['\"]?)(?:(?:Bearer|Basic)\s+)?[^\s\"',;}\]]+\2"
)
_USER_SEG_RE = re.compile(r"(?i)(/Users/|/home/)[^/\s\"'<>|；。，！？]+")
_SENSITIVE_KEY_PARTS = ("token", "authorization", "cookie", "password", "secret")

_MAX_RUN_JSON_BYTES = 512 * 1024
_MAX_PREVIEW_PNG_BYTES = 4 * 1024 * 1024
_MAX_LOG_LINES = 200


def scrub_text(text) -> str:
    """清除日志或报错中的本机用户名、绝对路径和会话令牌，仅保留安全文件名与故障信息。"""
    s = str(text or "")
    if not s:
        return ""
    s = _TOKEN_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}<已脱敏>{m.group(2)}", s)

    def _mask_win(match):
        raw = match.group(0).rstrip(".,;:!?。，；：")
        tail = match.group(0)[len(raw):]
        parts = [p for p in re.split(r"[\\/]+", raw) if p]
        if len(parts) >= 2 and parts[-2].lower() in {"users", "home", "documents and settings"}:
            return f"<本地路径>/<用户>{tail}"
        leaf = parts[-1] if len(parts) >= 2 else "path"
        return f"<本地路径>/{leaf}{tail}"

    s = _WIN_PATH_RE.sub(_mask_win, s)
    s = _WIN_BARE_USER_RE.sub("<本地路径>/<用户>", s)
    s = _UNC_PATH_RE.sub("<网络路径>", s)
    s = _USER_SEG_RE.sub(r"\1<用户>", s)
    return s


def _scrub_value(val, *, depth=0):
    if depth > 8:
        return "<截断>"
    if isinstance(val, str):
        return scrub_text(val)
    if isinstance(val, dict):
        out = {}
        for k, v in val.items():
            ks = str(k)
            kl = ks.lower()
            if any(part in kl for part in _SENSITIVE_KEY_PARTS):
                out[ks] = "<已脱敏>"
            else:
                out[ks] = _scrub_value(v, depth=depth + 1)
        return out
    if isinstance(val, (list, tuple)):
        return [_scrub_value(x, depth=depth + 1) for x in val[:400]]
    return val


def sanitize_config(cfg) -> dict:
    """仅保留排障所需的白名单配置摘要，不暴露本地绝对路径或敏感信息。"""
    c = cfg if isinstance(cfg, dict) else {}
    sc = c.get("shop_cal")
    sc_summary = None
    if isinstance(sc, dict) and sc.get("w") and sc.get("h"):
        sc_summary = {
            "w": int(sc.get("w") or 0),
            "h": int(sc.get("h") or 0),
            "has_refresh_anchor": sc.get("rx") is not None and sc.get("ry") is not None,
            "has_free_offset": bool(sc.get("free_dx") or sc.get("free_dy")),
        }
    bdx = c.get("bench_slot_dx")
    has_bdx = isinstance(bdx, (list, tuple)) and any(int(x or 0) != 0 for x in bdx)
    targets = [
        {"name": str(r.get("name", "")), "action": str(r.get("action", ""))}
        for r in (c.get("targets") or [])
        if isinstance(r, dict) and r.get("enabled")
    ]
    earn_targets = [
        {"name": str(r.get("name", "")), "action": str(r.get("action", ""))}
        for r in (c.get("earn_targets") or [])
        if isinstance(r, dict) and r.get("enabled")
    ]
    return {
        "strategy": str(c.get("strategy") or ""),
        "earn_mode": str(c.get("earn_mode") or "off"),
        "speed_mode": str(c.get("speed_mode") or "fast"),
        "refresh_mode": str(c.get("refresh_mode") or "click"),
        "refresh_key": str(c.get("refresh_key") or "D"),
        "sell_key": str(c.get("sell_key") or "X"),
        "start_hotkey": str(c.get("start_hotkey") or "F8"),
        "stop_hotkey": str(c.get("stop_hotkey") or "F9"),
        "turbo": bool(c.get("turbo", True)),
        "balance": bool(c.get("balance", False)),
        "low": int(c.get("low") or 0),
        "high": int(c.get("high") or 0),
        "limit": int(c.get("limit") or 0),
        "skip_free_check": bool(c.get("skip_free_check", False)),
        "use_coin_gear": bool(c.get("use_coin_gear", True)),
        "use_mimic_gear": bool(c.get("use_mimic_gear", True)),
        "clear_gear": bool(c.get("clear_gear", False)),
        "auto_upgrade_6": bool(c.get("auto_upgrade_6", False)),
        "bond_caps": dict(c.get("bond_caps") or {}),
        "slots": list(c.get("slots") or []),
        "locks_count": len(c.get("locks") or {}),
        "initial_count": len(c.get("initial") or {}),
        "gear_holders_count": len(c.get("gear_holders") or {}),
        "keep_count": sum(int(v or 0) for v in (c.get("keep") or {}).values()),
        "targets_enabled": targets,
        "earn_targets_enabled": earn_targets,
        "shop_cal": sc_summary,
        "bench_slot_dx_active": has_bdx,
    }


def build_diag_summary(snapshot, *, app_version="", service_diag=None) -> tuple[str, dict]:
    """生成适合直接贴到评论区的简明排障摘要，以及完整脱敏结构化状态。"""
    snap = snapshot if isinstance(snapshot, dict) else {}
    cfg_safe = sanitize_config(snap.get("config"))
    readout = _scrub_value(snap.get("readout") or {})
    cal = _scrub_value(snap.get("calibration") or {})
    diagnosis = _scrub_value(snap.get("diagnosis"))
    vdiag = _scrub_value(service_diag if isinstance(service_diag, dict) else {})
    raw_logs = snap.get("logs") or []
    logs_clean = []
    for row in raw_logs[-_MAX_LOG_LINES:]:
        if isinstance(row, dict):
            logs_clean.append({
                "t": str(row.get("t") or ""),
                "kind": str(row.get("kind") or "normal"),
                "text": scrub_text(row.get("text") or ""),
            })
        else:
            logs_clean.append({"t": "", "kind": "normal", "text": scrub_text(row)})

    ver = str(app_version or snap.get("app_version") or "unknown")
    os_label = f"{platform.system()}-{platform.machine() or platform.architecture()[0]}"
    mode_label = "离线预览" if snap.get("offline") else "实机"
    csz = readout.get("client_size") or vdiag.get("client_size")
    size_txt = f"{csz[0]}x{csz[1]}" if isinstance(csz, (list, tuple)) and len(csz) == 2 else "未抓图"
    ratio = vdiag.get("ratio")
    ratio_txt = f" ({ratio})" if ratio else ""
    skin_txt = str(vdiag.get("skin") or "未知")
    cal_on = bool(cfg_safe.get("shop_cal") or cal.get("manual"))
    cal_txt = "已开" if cal_on else "自动"

    btn_txt = "无"
    if vdiag.get("buttons_enabled"):
        btn_txt = "彩键"
    elif vdiag.get("buttons_gray"):
        btn_txt = "灰键(三选一)"
    elif vdiag.get("buttons_shop_disabled"):
        btn_txt = "仅冻结彩(0金)"

    kind_txt = str(readout.get("kind") or "未识别")
    stable_txt = "稳定" if readout.get("stable") else "未稳"
    free_txt = "是" if readout.get("free") else "否"
    money_val = readout.get("money")
    money_txt = str(money_val) if money_val is not None else "-"
    has_live_vdiag = bool(vdiag)
    scale_warn = (
        bool(vdiag.get("ui_scale_suspected_100"))
        if has_live_vdiag and "ui_scale_suspected_100" in vdiag
        else bool(readout.get("ui_scale_suspected_100"))
    )

    fail_reason = scrub_text(
        (vdiag.get("fail_reason") if has_live_vdiag and "fail_reason" in vdiag else readout.get("fail_reason"))
        or ""
    )
    diag_reason = scrub_text((diagnosis or {}).get("reason") or "") if isinstance(diagnosis, dict) else ""
    status_txt = scrub_text(snap.get("status") or "")

    target_names = "、".join(t["name"] for t in cfg_safe["targets_enabled"][:6]) or "未勾选"
    lines = [
        "【卫戍小助手排障摘要】",
        f"版本：v{ver} ｜ 环境：{os_label} ｜ 模式：{mode_label}",
        f"画面：{size_txt}{ratio_txt} ｜ 皮肤：{skin_txt} ｜ 校位：{cal_txt}",
        f"识别：{kind_txt}/{stable_txt} ｜ 按钮：{btn_txt} ｜ FREE：{free_txt} ｜ 金币：{money_txt}",
        (
            f"配置：策略={cfg_safe['strategy'] or '自由'} ｜ 目标={target_names} ｜ "
            f"速度={cfg_safe['speed_mode']} ｜ 刷新={cfg_safe['refresh_mode']}({cfg_safe['refresh_key']}/{cfg_safe['sell_key']}) ｜ "
            f"热键={cfg_safe['start_hotkey']}/{cfg_safe['stop_hotkey']}"
        ),
    ]
    if scale_warn:
        lines.append("缩放预警：检测到游戏 UI 缩放疑似为 100%（建议调回 90% 或重新商店校位）")
    if fail_reason:
        lines.append(f"识别诊断：{fail_reason}")
    if diag_reason:
        lines.append(f"停机原因：{diag_reason}")
    elif status_txt:
        lines.append(f"当前状态：{status_txt}")
    recent_tail = [f"{r['t']} {r['text']}".strip() for r in logs_clean[-5:] if r.get("text")]
    if recent_tail:
        lines.append("最近日志：")
        for row in recent_tail:
            lines.append(f"  - {row}")

    diag_state = {
        "schema": "garrison-diag-v1",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "app_version": ver,
        "platform": os_label,
        "offline": bool(snap.get("offline")),
        "status": status_txt,
        "status_error": bool(snap.get("status_error")),
        "heal_count": int(snap.get("heal_count") or 0),
        "ui_scale_suspected_100": scale_warn,
        "readout": readout,
        "vision_diag": vdiag,
        "calibration": cal,
        "diagnosis": diagnosis,
        "config": cfg_safe,
        "logs": logs_clean,
    }
    return "\n".join(lines), diag_state


def _is_within(path: Path, roots) -> bool:
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return False
    for root in roots:
        if not root:
            continue
        try:
            resolved.relative_to(Path(root).resolve())
            return True
        except (OSError, ValueError):
            continue
    return False


def _latest_file(folder: Path | None, pattern: str) -> Path | None:
    if not folder or not folder.is_dir():
        return None
    try:
        files = [p for p in folder.glob(pattern) if p.is_file()]
        if not files:
            return None
        return max(files, key=lambda p: p.stat().st_mtime)
    except OSError:
        return None


def build_diag_bundle_zip(
    snapshot,
    *,
    app_version="",
    diag_dir: Path | None = None,
    preview_path: str | Path | None = None,
    allowed_preview_roots=(),
    service_diag=None,
) -> tuple[str, bytes]:
    """在内存中打包脱敏排障 zip（摘要 + 状态 JSON + 最近运行报告 + 最近识别框图）。"""
    summary_txt, diag_state = build_diag_summary(
        snapshot, app_version=app_version, service_diag=service_diag
    )
    buf = io.BytesIO()
    included = ["diag_summary.txt", "diag_state.json"]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diag_summary.txt", summary_txt.encode("utf-8"))

        # 最近运行 JSON（脱敏且限大小）
        latest_run = _latest_file(Path(diag_dir) if diag_dir else None, "run_*.json")
        if latest_run is not None:
            try:
                if latest_run.stat().st_size <= _MAX_RUN_JSON_BYTES:
                    raw_run = json.loads(latest_run.read_text(encoding="utf-8"))
                    zf.writestr(
                        "latest_run.json",
                        json.dumps(_scrub_value(raw_run), ensure_ascii=False, indent=2).encode("utf-8"),
                    )
                    included.append("latest_run.json")
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                pass

        # 最近识别框图 PNG（严格校验在允许目录内，防止任意文件读取）
        roots = [r for r in allowed_preview_roots if r]
        if diag_dir:
            roots.append(diag_dir)
        cand_png = None
        if preview_path:
            p = Path(preview_path)
            if p.suffix.lower() == ".png" and _is_within(p, roots):
                cand_png = p
        if cand_png is None and diag_dir:
            p2 = _latest_file(Path(diag_dir), "preview_*.png")
            if p2 is not None and _is_within(p2, roots):
                cand_png = p2
        if cand_png is not None:
            try:
                if cand_png.stat().st_size <= _MAX_PREVIEW_PNG_BYTES:
                    raw_png = cand_png.read_bytes()
                    if raw_png.startswith(b"\x89PNG\r\n\x1a\n") and len(raw_png) <= _MAX_PREVIEW_PNG_BYTES:
                        zf.writestr("latest_preview.png", raw_png)
                        included.append("latest_preview.png")
            except OSError:
                pass

        diag_state["bundle_files"] = included
        zf.writestr(
            "diag_state.json",
            json.dumps(diag_state, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    filename = f"garrison_diag_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    return filename, buf.getvalue()
