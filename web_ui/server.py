"""卫戍协议小助手现代桌面界面后端：严格绑定 127.0.0.1 + 会话令牌校验。"""
from copy import deepcopy
import base64
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
import time
import urllib.parse

from app.avatars import AvatarStore, HOT_GEAR, HOT_OPERATORS, make_gear_icon_store
from app.diagnostics import build_diag_bundle_zip, build_diag_summary
from app.estimator import ESTIMATE_PRESETS, estimate_strategy
from app.rules import DEFAULT_HOT_OPERATORS, settings
from app.service import DIAG, LOCAL, ROOT, catalog_bonds, catalog_item_meta, catalog_meta, prune_generated_files, stamp
from app.share import export_share_config, import_share_config
from app.strategies import STRATEGY_META, build_strategy_config, stacker_operators
from app.updater import UpdateManager
from app.version import APP_VERSION, SHELL_VERSION

_LOCAL_STATIC = Path(__file__).resolve().parent / "static"
if _LOCAL_STATIC.is_dir():
    STATIC_DIR = _LOCAL_STATIC
else:
    STATIC_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)) / "web_ui" / "static"


class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class WebState:
    """线程安全地聚合 Service 事件流，供前端轮询同步。"""

    def _idle_status(self):
        return f"待机中 · 可点「自动识别」或按 {self.config['start_hotkey']} 启动"

    def __init__(self, service, config, operators, items, *, avatar_store=None, gear_icon_store=None,
                 operator_meta=None, bonds=None, item_meta=None, boot_id=""):
        self.service = service
        self.boot_id = str(boot_id or "")
        self.offline = bool(getattr(service, "offline", False))
        self.config = settings(config)
        self.operators = list(operators)
        self.items = list(items)
        self.operator_meta = dict(operator_meta) if operator_meta is not None else catalog_meta()
        self.bonds = list(bonds) if bonds is not None else catalog_bonds()
        self.item_meta = dict(item_meta) if item_meta is not None else catalog_item_meta()
        self.avatars = avatar_store or AvatarStore(offline=self.offline)
        self.gear_icons = gear_icon_store or make_gear_icon_store(offline=self.offline)
        self.lock = threading.Lock()
        self.version = 1
        self.busy = False
        self.mode = ""
        self.status = "离线模式 · 可检测本地截图或运行模拟" if self.offline else self._idle_status()
        self.status_error = False
        self.cards = ["待识别"] * 6
        self.bench = ["待识别"] * 10
        self.equipment = [""] * 5
        self.readout = None
        self.scan_valid = False
        self.audit = None
        self.audit_seq = 0
        self.preflight = None
        self.preflight_seq = 0
        self.preview_path = ""
        self.preview_seq = 0
        self.auto_cleared_seq = 0
        self.auto_cleared_slots = []
        self.disabled_seq = 0
        self.disabled_ops = []
        self.bench_bg_slots = []
        self.calibration = {"manual": False, "bench_dx": 0, "gear_dx": 0}
        self.calib_path = None
        self.calib_seq = 0
        self.heal_count = 0
        self.diagnosis = None
        self.logs = []
        self._push_log(
            "已进入离线预览模式，游戏连接和全局快捷键已禁用。"
            if self.offline
            else f"界面就绪。{self.config['start_hotkey']} 开始/暂停，{self.config['stop_hotkey']} 立即停止。只看画面请点「自动识别」。"
        )
        if not self.offline:
            self.avatars.prefetch(self.config.get("hot_operators") or HOT_OPERATORS)
            self.gear_icons.prefetch(list(HOT_GEAR) + list(self.config.get("keep", ())))

    def _push_log(self, text):
        text = str(text or "").strip()
        if not text:
            return
        kind = "normal"
        if any(w in text for w in ("自动自愈", "自愈恢复", "已自动恢复为可用工作格", "已自动清除旧地图地板底样")):
            kind = "metric"
        elif any(w in text for w in ("暂停", "未", "失败", "风险", "停止", "冲突", "超", "不足")):
            kind = "error"
        elif any(w in text for w in ("耗时", "刷新", "实机", "模拟", "已记住", "免点直认", "已清除", "已清空", "存入", "装备仓", "自动双击升级", "一键策略", "达成目标", "信标", "远见", "拟态", "购入装备", "2 合 1", "合成精锐", "空位地板", "地板底样", "手动锁定", "校位", "恢复全自动")):
            kind = "metric"
        self.logs.append({
            "t": time.strftime("%H:%M:%S"),
            "text": text,
            "kind": kind,
        })
        if len(self.logs) > 400:
            del self.logs[:-400]

    def drain(self):
        with self.lock:
            events = []
            # 完整排空服务消息队列（避免积压 >80 条日志时截断最新完成快照，P1-09）
            while True:
                try:
                    batch = self.service.poll(limit=None)
                except TypeError:
                    batch = self.service.poll()
                if not batch:
                    break
                events.extend(batch)
                if len(batch) < 80:
                    break
            if not events:
                return
            for ev in events:
                self.version += 1
                if "busy" in ev:
                    self.busy = bool(ev["busy"])
                if ev.get("mode"):
                    self.mode = str(ev["mode"])
                    if self.mode in {"preview", "file", "choice", "refresh", "start", "audit"}:
                        self.scan_valid = False
                        self.cards = ["待识别"] * 6
                    if self.mode in {"start", "refresh"} and isinstance(self.readout, dict):
                        self.readout["ui_scale_suspected_100"] = False
                        self.readout["fail_reason"] = ""
                if "status" in ev:
                    st = str(ev["status"]).replace("\n", " ")
                    if ev.get("reason"):
                        st += "：" + str(ev["reason"]).replace("\n", " ")
                        self.status_error = True
                    else:
                        self.status_error = False
                    self.status = st
                if ev.get("log"):
                    self._push_log(ev["log"])
                if "preview_path" in ev:
                    self.preview_path = str(ev["preview_path"])
                    self.preview_seq += 1
                if "readout" in ev:
                    self.readout = dict(ev["readout"])
                    self.scan_valid = bool(self.readout.get("stable"))
                elif "cards" in ev:
                    self.scan_valid = False
                if "cards" in ev and len(ev["cards"]) == 6:
                    self.cards = [c or "" for c in ev["cards"]]
                if "bench" in ev and len(ev["bench"]) == 10:
                    self.bench = list(ev["bench"])
                if "equipment" in ev and len(ev["equipment"]) == 5:
                    self.equipment = list(ev["equipment"])
                for key in ("initial", "locks"):
                    if key in ev:
                        self.config[key] = {str(k): v for k, v in ev[key].items()}
                if "gear_holders" in ev:
                    self.config["gear_holders"] = {str(k): int(v) for k, v in ev["gear_holders"].items()}
                if "gear_holder_items" in ev:
                    self.config["gear_holder_items"] = {str(k): list(v) for k, v in ev["gear_holder_items"].items()}
                if "beacon_targets" in ev and isinstance(ev["beacon_targets"], list):
                    self.config["beacon_targets"] = [dict(r) for r in ev["beacon_targets"]]
                if "slots" in ev:
                    self.config["slots"] = sorted({int(i) for i in ev["slots"]})
                if ev.get("auto_cleared_slots"):
                    freed = [int(i) for i in ev["auto_cleared_slots"]]
                    self.config["slots"] = sorted(
                        (set(self.config["slots"]) | set(freed)) - set(map(int, self.config["locks"]))
                    )
                    self.auto_cleared_slots = freed
                    self.auto_cleared_seq += 1
                if ev.get("disable"):
                    target_name = ev["disable"]
                    for row in self.config["targets"]:
                        if row["name"] == target_name:
                            row["enabled"] = False
                    for row in self.config["earn_targets"]:
                        if row["name"] == target_name:
                            row["enabled"] = False
                    self.disabled_ops.append(str(target_name))
                    if len(self.disabled_ops) > 64:
                        del self.disabled_ops[:-64]
                    self.disabled_seq += 1
                if "audit" in ev:
                    self.audit = deepcopy(ev["audit"])
                    self.audit_seq += 1
                if "preflight" in ev:
                    self.preflight = deepcopy(ev["preflight"])
                    self.preflight_seq += 1
                if "bench_bg_slots" in ev:
                    self.bench_bg_slots = [int(x) for x in ev["bench_bg_slots"]]
                if "calibration" in ev and isinstance(ev["calibration"], dict):
                    self.calibration = {
                        "manual": bool(ev["calibration"].get("manual")),
                        "bench_dx": int(ev["calibration"].get("bench_dx") or 0),
                        "gear_dx": int(ev["calibration"].get("gear_dx") or 0),
                        "shop_cal": deepcopy(ev["calibration"].get("shop_cal")),
                    }
                    if "shop_cal" in ev["calibration"]:
                        self.config["shop_cal"] = deepcopy(ev["calibration"].get("shop_cal"))
                if "heal_count" in ev:
                    self.heal_count = int(ev["heal_count"] or 0)
                if "diagnosis" in ev:
                    self.diagnosis = deepcopy(ev["diagnosis"]) if isinstance(ev["diagnosis"], dict) else None

    def snapshot(self, *, include_catalog=False):
        self.drain()
        with self.lock:
            payload = {
                "boot_id": self.boot_id,
                "offline": self.offline,
                "version": self.version,
                "busy": self.busy,
                "mode": self.mode,
                "status": self.status,
                "status_error": self.status_error,
                "config": deepcopy(self.config),
                "cards": list(self.cards),
                "bench": list(self.bench),
                "equipment": list(self.equipment),
                "readout": deepcopy(self.readout),
                "scan_valid": self.scan_valid,
                "audit": deepcopy(self.audit),
                "audit_seq": self.audit_seq,
                "preflight": deepcopy(self.preflight),
                "preflight_seq": self.preflight_seq,
                "has_preview": bool(self.preview_path and Path(self.preview_path).is_file()),
                "preview_seq": self.preview_seq,
                "auto_cleared_seq": self.auto_cleared_seq,
                "auto_cleared_slots": list(self.auto_cleared_slots),
                "disabled_seq": self.disabled_seq,
                "disabled_ops": list(self.disabled_ops),
                "bench_bg_slots": list(self.bench_bg_slots),
                "calibration": dict(self.calibration),
                "heal_count": self.heal_count,
                "diagnosis": deepcopy(self.diagnosis),
                "logs": list(self.logs[-160:]),
                "cached_avatars": self.avatars.cached_count(),
                "cached_gear_icons": self.gear_icons.cached_count(),
            }
            if include_catalog:
                payload["operators"] = self.operators
                payload["items"] = self.items
                payload["operator_meta"] = self.operator_meta
                payload["bonds"] = self.bonds
                payload["item_meta"] = self.item_meta
                payload["hot_gear"] = [n for n in HOT_GEAR if n in self.items]
                payload["strategies"] = list(STRATEGY_META)
                payload["stackers"] = stacker_operators(self.operator_meta)
                payload["estimate_presets"] = list(ESTIMATE_PRESETS)
                payload["default_hot_operators"] = [n for n in DEFAULT_HOT_OPERATORS if n in self.operators]
                payload["hot_operators"] = [n for n in self.config.get("hot_operators", ()) if n in self.operators]
            return payload

    def update_config(self, raw_cfg, *, draft=False):
        cfg = settings(raw_cfg)
        with self.lock:
            # 盘点、试读和图片上传不保存配置，不能把草稿键冒充为生效键。
            if draft:
                for key in ("start_hotkey", "stop_hotkey"):
                    cfg[key] = self.config[key]
            idle = self.status == self._idle_status()
            old = self.config["start_hotkey"]
            if old != cfg["start_hotkey"] and self.diagnosis and self.diagnosis.get("suggestion"):
                self.diagnosis["suggestion"] = self.diagnosis["suggestion"].replace(
                    f"按 {old}", f"按 {cfg['start_hotkey']}"
                )
            self.config = deepcopy(cfg)
            if idle:
                self.status = self._idle_status()
            self.version += 1
        return cfg


class WebAppServer:
    """本地单机 HTTP 服务，对外只监听 127.0.0.1。"""

    def __init__(self, service, config, operators, items, *, host="127.0.0.1", port=0,
                 avatar_store=None, gear_icon_store=None, operator_meta=None, bonds=None, item_meta=None,
                 updater=None, is_admin=True):
        self.token = secrets.token_hex(16)
        self.boot_id = secrets.token_hex(6)
        self.state = WebState(service, config, operators, items,
                              avatar_store=avatar_store, gear_icon_store=gear_icon_store,
                              operator_meta=operator_meta, bonds=bonds, item_meta=item_meta,
                              boot_id=self.boot_id)
        self.updater = updater if updater is not None else UpdateManager(ROOT, offline=self.state.offline)
        self.is_admin = bool(is_admin)
        self._cmd_lock = threading.Lock()
        self.restart_event = threading.Event()
        self.client_seen = False
        self.last_heartbeat = 0.0
        self.quit_requested_at = None
        self.host = host
        handler = self._make_handler()
        last_err = None
        tries = 25 if int(port) else 1
        for _ in range(tries):
            try:
                self.server = _ReusableHTTPServer((host, int(port)), handler)
                break
            except OSError as exc:
                last_err = exc
                time.sleep(0.1)
        else:
            raise last_err
        self.port = self.server.server_address[1]
        self.url = f"http://{self.host}:{self.port}/"
        self._thread = None

    def _touch_client(self):
        self.client_seen = True
        self.last_heartbeat = time.monotonic()
        self.quit_requested_at = None

    def _make_handler(self):
        app_server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                # 保持控制台安静，不在终端刷屏
                return

            def _send(self, status, body: bytes, content_type: str, cache="no-cache"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status, data):
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self._send(status, body, "application/json; charset=utf-8")

            def _valid_host(self):
                host = self.headers.get("Host", "")
                return host in {f"127.0.0.1:{app_server.port}", f"localhost:{app_server.port}"}

            def _valid_post_auth(self):
                if not self._valid_host():
                    return False
                return self.headers.get("X-Session-Token") == app_server.token

            def _is_service_busy(self):
                if app_server.state.busy:
                    return True
                fn = getattr(app_server.state.service, "is_busy", None)
                return bool(callable(fn) and fn())

            def _read_json(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0 or length > 20 * 1024 * 1024:
                    raise ValueError("请求数据大小无效。")
                raw = self.rfile.read(length)
                return json.loads(raw.decode("utf-8"))

            def do_GET(self):
                if not self._valid_host():
                    self._send(HTTPStatus.FORBIDDEN, b"Forbidden", "text/plain; charset=utf-8")
                    return
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)

                if path == "/api/ping":
                    self._send_json(HTTPStatus.OK, {
                        "ok": True,
                        "boot_id": app_server.boot_id,
                        "app_version": APP_VERSION,
                    })
                    return

                if path == "/":
                    app_server._touch_client()
                    html_file = STATIC_DIR / "index.html"
                    html = html_file.read_text(encoding="utf-8")
                    html = html.replace("__GARRISON_SESSION_TOKEN__", app_server.token)
                    self._send(HTTPStatus.OK, html.encode("utf-8"), "text/html; charset=utf-8")
                    return

                if path == "/favicon.ico":
                    icon = (
                        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">'
                        b'<polygon points="18,2 33,9 33,24 18,34 3,24 3,9" fill="#e0f3f6" stroke="#007a8c" stroke-width="2.4"/>'
                        b'<polygon points="18,8 27,13 27,22 18,28 9,22 9,13" fill="#007a8c"/>'
                        b'<polygon points="18,13 22,16 22,20 18,23 14,20 14,16" fill="#ffffff"/>'
                        b'</svg>'
                    )
                    self._send(HTTPStatus.OK, icon, "image/svg+xml", cache="public, max-age=86400")
                    return

                if path.startswith("/static/"):
                    name = path[len("/static/"):]
                    if "/" in name or "\\" in name or ".." in name:
                        self._send(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")
                        return
                    target = STATIC_DIR / name
                    if not target.is_file():
                        self._send(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")
                        return
                    ctype = {
                        ".css": "text/css; charset=utf-8",
                        ".js": "application/javascript; charset=utf-8",
                        ".svg": "image/svg+xml",
                        ".png": "image/png",
                    }.get(target.suffix.lower(), "application/octet-stream")
                    self._send(HTTPStatus.OK, target.read_bytes(), ctype)
                    return

                if path == "/api/bootstrap":
                    app_server._touch_client()
                    boot = app_server.state.snapshot(include_catalog=True)
                    boot["boot_id"] = app_server.boot_id
                    boot["app_version"] = APP_VERSION
                    boot["shell_version"] = SHELL_VERSION
                    boot["is_admin"] = app_server.is_admin
                    boot["update"] = app_server.updater.snapshot()
                    self._send_json(HTTPStatus.OK, boot)
                    return

                if path == "/api/state":
                    app_server._touch_client()
                    snap = app_server.state.snapshot(include_catalog=False)
                    snap["boot_id"] = app_server.boot_id
                    snap["app_version"] = APP_VERSION
                    snap["is_admin"] = app_server.is_admin
                    snap["update"] = app_server.updater.snapshot()
                    self._send_json(HTTPStatus.OK, snap)
                    return

                if path == "/api/update/status":
                    app_server._touch_client()
                    self._send_json(HTTPStatus.OK, {"ok": True, "update": app_server.updater.snapshot()})
                    return

                if path == "/api/avatar":
                    name = (query.get("name") or [""])[0]
                    fetch_flag = (query.get("fetch") or ["1"])[0] != "0"
                    data, ctype = app_server.state.avatars.get(name, allow_fetch=fetch_flag)
                    cache = "public, max-age=86400" if ctype == "image/png" else "no-cache"
                    self._send(HTTPStatus.OK, data, ctype, cache=cache)
                    return

                if path == "/api/gear_icon":
                    name = (query.get("name") or [""])[0]
                    fetch_flag = (query.get("fetch") or ["1"])[0] != "0"
                    data, ctype = app_server.state.gear_icons.get(name, allow_fetch=fetch_flag)
                    cache = "public, max-age=86400" if ctype == "image/png" else "no-cache"
                    self._send(HTTPStatus.OK, data, ctype, cache=cache)
                    return

                if path == "/api/preview":
                    with app_server.state.lock:
                        p = Path(app_server.state.preview_path) if app_server.state.preview_path else None
                    if not p or not p.is_file():
                        self._send(HTTPStatus.NOT_FOUND, b"No preview", "text/plain; charset=utf-8")
                        return
                    self._send(HTTPStatus.OK, p.read_bytes(), "image/png")
                    return

                if path == "/api/calibrate_image":
                    with app_server.state.lock:
                        p = Path(app_server.state.calib_path) if app_server.state.calib_path else None
                    if not p or not p.is_file():
                        self._send(HTTPStatus.NOT_FOUND, b"No calibration frame", "text/plain; charset=utf-8")
                        return
                    self._send(HTTPStatus.OK, p.read_bytes(), "image/png")
                    return

                self._send(HTTPStatus.NOT_FOUND, b"Not Found", "text/plain; charset=utf-8")

            def _stop_key(self):
                return app_server.state.config["stop_hotkey"]

            def do_POST(self):
                # 进入请求处理第一时间锁定停止编号（早于读取请求体与等待锁），堵死读体期间按 F9 仍重启的窗口（P0-05）！
                req_gen = getattr(app_server.state.service, "generation", 0)
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)

                if path == "/api/quit":
                    if not self._valid_host():
                        self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "会话校验失败"})
                        return
                    q_tok = (query.get("token") or [""])[0]
                    if self.headers.get("X-Session-Token") != app_server.token and q_tok != app_server.token:
                        self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "会话校验失败"})
                        return
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if 0 < length <= 4096:
                        try:
                            self.rfile.read(length)
                        except OSError:
                            pass
                    if not app_server.restart_event.is_set():
                        app_server.quit_requested_at = time.monotonic()
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return

                if not self._valid_post_auth():
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "会话校验失败"})
                    return
                app_server._touch_client()

                if path == "/api/update/check":
                    try:
                        # 消耗可选请求体
                        length = int(self.headers.get("Content-Length", "0") or 0)
                        if 0 < length <= 4096:
                            self.rfile.read(length)
                        info = app_server.updater.check_sync()
                        self._send_json(HTTPStatus.OK, {"ok": True, "update": info})
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/update/apply":
                    try:
                        length = int(self.headers.get("Content-Length", "0") or 0)
                        if 0 < length <= 4096:
                            self.rfile.read(length)
                        if self._is_service_busy():
                            raise ValueError(f"当前任务正在运行，请先按 {self._stop_key()} 停止后再执行热更新。")
                        app_server.state.service.command("stop")
                        info = app_server.updater.apply_sync(on_ready=app_server.restart_event.set)
                        self._send_json(HTTPStatus.OK, {
                            "ok": True,
                            "restarting": bool(info.get("state") == "ready"),
                            "boot_id": app_server.boot_id,
                            "update": info,
                        })
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                try:
                    data = self._read_json()
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/config":
                    with app_server._cmd_lock:
                        if self._is_service_busy():
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": f"任务正在运行，请先按 {self._stop_key()} 停止后再修改配置。"})
                            return
                        try:
                            raw_cfg = data.get("config", data)
                            save_sync_fn = getattr(app_server.state.service, "save_sync", None)
                            if callable(save_sync_fn):
                                cfg = save_sync_fn(raw_cfg)
                                app_server.state.update_config(cfg)
                            else:
                                cfg = app_server.state.update_config(raw_cfg)
                                app_server.state.service.command("save", cfg)
                            self._send_json(HTTPStatus.OK, {"ok": True, "state": app_server.state.snapshot()})
                        except RuntimeError as exc:
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
                        except OSError as exc:
                            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"配置写入磁盘失败：{exc}"})
                        except Exception as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/estimate":
                    try:
                        res = estimate_strategy(
                            strategy_id=str(data.get("strategy_id") or "custom"),
                            operator_meta=app_server.state.operator_meta,
                            stackers=data.get("stackers"),
                            shop_level=int(data.get("shop_level") or 6),
                            start_vision=data.get("start_vision"),
                            start_money=data.get("start_money"),
                            current_bond_stacks=int(data.get("current_bond_stacks") or 0),
                            target_stacks=int(data.get("target_stacks") or 999),
                            ban_yan=data.get("ban_yan"),
                            upgrade_cost=int(data.get("upgrade_cost") or 12),
                            upgrade_buffer=int(data.get("upgrade_buffer") or 18),
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, "estimate": res})
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/command":
                    mode = str(data.get("mode", "")).strip()
                    if mode == "stop":
                        app_server.state.service.command("stop")
                        self._send_json(HTTPStatus.OK, {"ok": True, "state": app_server.state.snapshot()})
                        return
                    if mode == "prefetch_avatars":
                        names = data.get("names") or app_server.state.config.get("hot_operators") or HOT_OPERATORS
                        app_server.state.avatars.prefetch(names)
                        self._send_json(HTTPStatus.OK, {"ok": True, "state": app_server.state.snapshot()})
                        return
                    if mode == "prefetch_gear_icons":
                        names = data.get("names") or app_server.state.items
                        app_server.state.gear_icons.prefetch(names)
                        self._send_json(HTTPStatus.OK, {"ok": True, "state": app_server.state.snapshot()})
                        return
                    with app_server._cmd_lock:
                        if mode != "restart" and self._is_service_busy():
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": f"任务正在运行，请先按 {self._stop_key()} 停止后再执行操作。"})
                            return
                        if mode == "restart":
                            try:
                                raw_cfg = data.get("config")
                                if raw_cfg is not None:
                                    cfg = app_server.state.update_config(raw_cfg)
                                    app_server.state.service.command("save", cfg)
                            except Exception:
                                pass
                            app_server.state.service.command("stop")
                            app_server.restart_event.set()
                            self._send_json(HTTPStatus.OK, {
                                "ok": True,
                                "restarting": True,
                                "boot_id": app_server.boot_id,
                            })
                            return
                        if mode == "apply_strategy":
                            try:
                                strategy_id = str(data.get("strategy_id") or "").strip()
                                raw_cfg = data.get("config")
                                base_cfg = raw_cfg if raw_cfg is not None else app_server.state.config
                                launch = bool(data.get("launch"))
                                if launch and app_server.state.offline:
                                    raise ValueError("离线模式不会连接游戏，请使用「仅载入配置」。")
                                new_cfg = build_strategy_config(
                                    base_cfg,
                                    strategy_id,
                                    app_server.state.operator_meta,
                                    stackers=data.get("stackers"),
                                    upgrade_buffer=data.get("upgrade_buffer", 18),
                                    stop_elites=data.get("stop_elites", 0),
                                    auto_upgrade_6=data.get("auto_upgrade_6"),
                                    bond_caps=data.get("bond_caps"),
                                )
                                if launch:
                                    if req_gen != getattr(app_server.state.service, "generation", req_gen):
                                        self._send_json(HTTPStatus.CONFLICT, {
                                            "ok": False, "cancelled": True, "error": f"已收到 {self._stop_key()} 急停，一键策略启动请求已取消。",
                                        })
                                        return
                                    # 先合并服务当前持有的精锐锁格（含磁盘持久锁），再核验可用空位 ≥ 3（P2-02）
                                    merged_locks = dict(new_cfg["locks"])
                                    merged_locks.update(getattr(app_server.state.service, "_paused_locks", {}) or {})
                                    try:
                                        from app.service import LOCAL as _SVC_LOCAL, load_config as _load_cfg
                                        if (_SVC_LOCAL / "config.json").exists():
                                            merged_locks.update(_load_cfg().get("locks") or {})
                                    except Exception:
                                        pass
                                    locked = {int(k) for k in merged_locks}
                                    usable = [s for s in new_cfg["slots"] if s not in locked]
                                    if len(usable) < 3:
                                        raise ValueError("合并当前精锐锁格后可用工作空位不足 3 格，请先在整备席勾选至少 3 个允许操作的空位再启动一键策略。")
                                save_sync_fn = getattr(app_server.state.service, "save_sync", None)
                                if callable(save_sync_fn):
                                    cfg = save_sync_fn(new_cfg)
                                    app_server.state.update_config(cfg)
                                else:
                                    cfg = app_server.state.update_config(new_cfg)
                                    app_server.state.service.command("save", cfg, generation=req_gen)
                                if launch:
                                    if req_gen != getattr(app_server.state.service, "generation", req_gen):
                                        self._send_json(HTTPStatus.CONFLICT, {
                                            "ok": False, "cancelled": True, "error": f"已收到 {self._stop_key()} 急停，一键策略启动请求已取消。",
                                        })
                                        return
                                    start_kw = {"generation": req_gen}
                                    if callable(save_sync_fn):
                                        start_kw["skip_save"] = True
                                        start_kw["raise_on_error"] = True
                                    cmd_res = app_server.state.service.command("start", cfg, **start_kw)
                                    if cmd_res == "cancelled" or req_gen != getattr(app_server.state.service, "generation", req_gen):
                                        self._send_json(HTTPStatus.CONFLICT, {
                                            "ok": False, "cancelled": True, "error": f"已收到 {self._stop_key()} 急停，一键策略启动请求已取消。",
                                        })
                                        return
                                self._send_json(HTTPStatus.OK, {
                                    "ok": True,
                                    "config": cfg,
                                    "state": app_server.state.snapshot(),
                                })
                            except RuntimeError as exc:
                                self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
                            except OSError as exc:
                                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"配置写入磁盘失败：{exc}"})
                            except Exception as exc:
                                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                            return
                        try:
                            needs_gen = mode in {"start", "refresh", "benchmark", "preview", "choice", "audit", "preflight", "learn_floor"}
                            if needs_gen and req_gen != getattr(app_server.state.service, "generation", req_gen):
                                self._send_json(HTTPStatus.CONFLICT, {
                                    "ok": False, "cancelled": True, "error": f"已收到 {self._stop_key()} 急停，本次启动请求已取消。",
                                })
                                return
                            raw_cfg = data.get("config")
                            save_sync_fn = getattr(app_server.state.service, "save_sync", None)
                            did_sync_save = False
                            if mode in {"save", "start", "refresh"} and raw_cfg is not None and callable(save_sync_fn):
                                cfg = save_sync_fn(raw_cfg)
                                did_sync_save = True
                                if needs_gen and req_gen != getattr(app_server.state.service, "generation", req_gen):
                                    app_server.state.update_config(cfg)
                                    self._send_json(HTTPStatus.CONFLICT, {
                                        "ok": False, "cancelled": True, "error": f"已收到 {self._stop_key()} 急停，本次启动请求已取消。",
                                    })
                                    return
                                app_server.state.update_config(cfg)
                            elif mode in {"unlock", "clear_state"}:
                                cfg = settings(raw_cfg) if raw_cfg is not None else app_server.state.config
                            else:
                                cfg = app_server.state.update_config(raw_cfg, draft=True) if raw_cfg is not None else app_server.state.config
                            kw = {}
                            if "slots" in data:
                                kw["slots"] = [int(x) for x in data["slots"]]
                            if "message" in data:
                                kw["message"] = str(data["message"])
                            if "path" in data:
                                kw["path"] = str(data["path"])
                            if "strategy_id" in data:
                                kw["strategy_id"] = str(data["strategy_id"])
                            if needs_gen:
                                kw["generation"] = req_gen
                            if callable(save_sync_fn):
                                kw["raise_on_error"] = True
                                if did_sync_save:
                                    kw["skip_save"] = True
                            if mode != "save" or not did_sync_save:
                                cmd_res = app_server.state.service.command(mode, cfg, **kw)
                                if needs_gen and (cmd_res == "cancelled" or req_gen != getattr(app_server.state.service, "generation", req_gen)):
                                    self._send_json(HTTPStatus.CONFLICT, {
                                        "ok": False, "cancelled": True, "error": f"已收到 {self._stop_key()} 急停，本次启动请求已取消。",
                                    })
                                    return
                                if mode in {"unlock", "clear_state"} and raw_cfg is not None:
                                    app_server.state.update_config(getattr(app_server.state.service, "cfg", cfg))
                            self._send_json(HTTPStatus.OK, {"ok": True, "state": app_server.state.snapshot()})
                        except RuntimeError as exc:
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
                        except OSError as exc:
                            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"配置写入磁盘失败：{exc}"})
                        except Exception as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/calibrate/grab":
                    with app_server._cmd_lock:
                        if self._is_service_busy():
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": f"任务运行期间禁止校位或试读，请先按 {self._stop_key()} 停止。"})
                            return
                        try:
                            with app_server.state.lock:
                                fallback = app_server.state.preview_path
                            info = app_server.state.service.grab_calibration_frame(fallback_path=fallback)
                            with app_server.state.lock:
                                app_server.state.calib_path = info["path"]
                                app_server.state.calib_seq += 1
                                seq = app_server.state.calib_seq
                                app_server.state.calibration = dict(info["calibration"])
                            self._send_json(HTTPStatus.OK, {
                                "ok": True,
                                "seq": seq,
                                "source": info["source"],
                                "width": info["width"],
                                "height": info["height"],
                                "viewport": info.get("viewport"),
                                "aspect_hint": info.get("aspect_hint", ""),
                                "skin": info.get("skin", "light"),
                                "bench_dy": info.get("bench_dy", 0),
                                "auto": info["auto"],
                                "bench_slot_dx": info.get("bench_slot_dx", [0] * 10),
                                "default_shop": info.get("default_shop"),
                                "calibration": info["calibration"],
                            })
                        except Exception as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/calibrate/test":
                    with app_server._cmd_lock:
                        if self._is_service_busy():
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": f"任务运行期间禁止校位或试读，请先按 {self._stop_key()} 停止。"})
                            return
                        try:
                            with app_server.state.lock:
                                cpath = app_server.state.calib_path
                            test_kw = dict(
                                path=cpath,
                                shop_cal=data.get("shop_cal"),
                                bench_dx=data.get("bench_dx"),
                                gear_dx=data.get("gear_dx"),
                            )
                            if "bench_slot_dx" in data:
                                test_kw["bench_slot_dx"] = data.get("bench_slot_dx")
                            res = app_server.state.service.test_calibration_frame(**test_kw)
                            self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                        except Exception as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/calibrate/apply":
                    with app_server._cmd_lock:
                        if self._is_service_busy():
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": f"任务运行期间禁止校位或试读，请先按 {self._stop_key()} 停止。"})
                            return
                        try:
                            if data.get("reset"):
                                st = app_server.state.service.clear_calibration()
                            else:
                                if "shop_cal" in data:
                                    app_server.state.service.set_shop_calibration(data.get("shop_cal"))
                                if "bench_slot_dx" in data and hasattr(app_server.state.service, "set_bench_slot_offsets"):
                                    app_server.state.service.set_bench_slot_offsets(data.get("bench_slot_dx"))
                                if data.get("apply_bench", True):
                                    st = app_server.state.service.set_calibration(
                                        data.get("bench_dx", 0),
                                        data.get("gear_dx"),
                                    )
                                else:
                                    st = app_server.state.service.calibration_state()
                            with app_server.state.lock:
                                app_server.state.calibration = deepcopy(st)
                                app_server.state.config["shop_cal"] = deepcopy(st.get("shop_cal"))
                                if isinstance(app_server.state.readout, dict):
                                    app_server.state.readout["ui_scale_suspected_100"] = False
                                    app_server.state.readout["fail_reason"] = ""
                                if data.get("reset"):
                                    app_server.state.config["bench_slot_dx"] = [0] * 10
                                elif "bench_slot_dx" in data and hasattr(app_server.state.service, "cfg"):
                                    app_server.state.config["bench_slot_dx"] = list(
                                        app_server.state.service.cfg.get("bench_slot_dx") or [0] * 10
                                    )
                                app_server.state.version += 1
                            self._send_json(HTTPStatus.OK, {
                                "ok": True,
                                "calibration": st,
                                "state": app_server.state.snapshot(),
                            })
                        except Exception as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/inspect_upload":
                    try:
                        b64 = str(data.get("data_url", ""))
                        if "," in b64:
                            b64 = b64.split(",", 1)[1]
                        raw_bytes = base64.b64decode(b64)
                        if len(raw_bytes) < 64 or len(raw_bytes) > 16 * 1024 * 1024:
                            raise ValueError("图片大小异常。")
                        tmp_dir = LOCAL / "tmp"
                        tmp_dir.mkdir(parents=True, exist_ok=True)
                        dest = tmp_dir / f"upload_{stamp()}.png"
                        dest.write_bytes(raw_bytes)
                        prune_generated_files(tmp_dir, "upload_2*.png", keep=20)
                        with app_server.state.lock:
                            app_server.state.preview_path = str(dest)
                            app_server.state.preview_seq += 1
                        raw_cfg = data.get("config")
                        cfg = app_server.state.update_config(raw_cfg, draft=True) if raw_cfg is not None else app_server.state.config
                        app_server.state.service.command("file", cfg, path=str(dest))
                        self._send_json(HTTPStatus.OK, {"ok": True, "state": app_server.state.snapshot()})
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/diag/summary":
                    try:
                        snap = app_server.state.snapshot()
                        vdiag_fn = getattr(app_server.state.service, "last_vision_diag", None)
                        vdiag = vdiag_fn() if callable(vdiag_fn) else {}
                        summary_txt, diag_state = build_diag_summary(
                            snap, app_version=APP_VERSION, service_diag=vdiag
                        )
                        self._send_json(HTTPStatus.OK, {
                            "ok": True,
                            "summary": summary_txt,
                            "diag": diag_state,
                        })
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/diag/bundle":
                    try:
                        snap = app_server.state.snapshot()
                        with app_server.state.lock:
                            prev_path = app_server.state.preview_path
                        vdiag_fn = getattr(app_server.state.service, "last_vision_diag", None)
                        vdiag = vdiag_fn() if callable(vdiag_fn) else {}
                        diag_dir = getattr(app_server.state.service, "diag_dir", DIAG)
                        fname, zbytes = build_diag_bundle_zip(
                            snap,
                            app_version=APP_VERSION,
                            diag_dir=diag_dir,
                            preview_path=prev_path,
                            allowed_preview_roots=(diag_dir, LOCAL / "tmp"),
                            service_diag=vdiag,
                        )
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(zbytes)))
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                        self.send_header("X-Diag-Filename", fname)
                        self.end_headers()
                        self.wfile.write(zbytes)
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/config/export_share":
                    try:
                        app_server.state.drain()
                        with app_server.state.lock:
                            cur_cfg = deepcopy(app_server.state.config)
                        share_obj = export_share_config(cur_cfg, app_version=APP_VERSION)
                        self._send_json(HTTPStatus.OK, {
                            "ok": True,
                            "share": share_obj,
                            "text": json.dumps(share_obj, ensure_ascii=False, indent=2),
                        })
                    except Exception as exc:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/config/import_share":
                    with app_server._cmd_lock:
                        app_server.state.drain()
                        if self._is_service_busy():
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": f"任务正在运行，请先按 {self._stop_key()} 停止后再导入策略配置。"})
                            return
                        try:
                            raw_payload = data.get("text") if "text" in data else data.get("share", data)
                            with app_server.state.lock:
                                cur_cfg = deepcopy(app_server.state.config)
                                ops = list(app_server.state.operators)
                                items = list(app_server.state.items)
                            merged, report = import_share_config(
                                cur_cfg, raw_payload, valid_operators=ops, valid_items=items
                            )
                            save_sync_fn = getattr(app_server.state.service, "save_sync", None)
                            if callable(save_sync_fn):
                                cfg = save_sync_fn(merged)
                                app_server.state.update_config(cfg)
                            else:
                                cfg = app_server.state.update_config(merged)
                                app_server.state.service.command("save", cfg)
                            self._send_json(HTTPStatus.OK, {
                                "ok": True,
                                "report": report,
                                "state": app_server.state.snapshot(),
                            })
                        except RuntimeError as exc:
                            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": str(exc)})
                        except OSError as exc:
                            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"配置写入磁盘失败：{exc}"})
                        except Exception as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "未知接口"})

        return Handler

    def start(self):
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.15}, daemon=True)
        self._thread.start()
        return self.url

    def trigger_hotkey_start(self, generation, key_pair=None):
        # 与网页保存共用命令锁，并完整排空消息队列，杜绝保存 KEEP 期间按 F8 读到旧配置覆盖存盘（P1-09）！
        with self._cmd_lock:
            self.state.drain()
            if generation != getattr(self.state.service, "generation", generation):
                return
            if key_pair is not None and key_pair != self.state.service.hotkey_vks():
                return  # 保存期间换了键，旧按键排队的启动请求已失效
            with self.state.lock:
                cfg = deepcopy(self.state.config)
            self.state.service.command("start", cfg, generation=generation)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.state.avatars.close()
        self.state.gear_icons.close()
