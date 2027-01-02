"""工作线程与界面之间只传消息。配置、工具结果和诊断留在项目内。"""
from __future__ import annotations
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from queue import Queue, Empty
from uuid import uuid4

from contracts import HOTKEY_VKS
from .rules import Pause, settings
from .controller import Controller
from .metrics import readable
from .scanner import audit_board
from .strategies import evaluate_preflight

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
    BUNDLE = Path(getattr(sys, "_MEIPASS", ROOT))
else:
    ROOT = Path(__file__).resolve().parents[1]
    BUNDLE = ROOT
LOCAL = ROOT / "local"
DIAG = ROOT / "diagnostics"
_LOCAL_DATA = Path(__file__).resolve().parents[1] / "data" / "seasons" / "current"
DATA = _LOCAL_DATA if _LOCAL_DATA.is_dir() else (BUNDLE / "data" / "seasons" / "current")


def catalog(which):
    return json.loads((DATA/(which+".json")).read_text(encoding="utf-8"))


def catalog_meta():
    path = DATA / "operator_meta.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def catalog_bonds():
    path = DATA / "bonds.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def catalog_item_meta():
    path = DATA / "item_meta.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def prune_generated_files(folder: Path, pattern: str, *, keep: int = 40):
    """按修改时间仅保留最新 keep 份程序自动生成的诊断/日志/临时文件，防止长时使用无限膨胀占满磁盘。"""
    try:
        folder = Path(folder)
        if not folder.is_dir() or keep < 1:
            return 0
        files = sorted((p for p in folder.glob(pattern) if p.is_file()), key=lambda p: p.stat().st_mtime)
        excess = files[:-keep]
        removed = 0
        for p in excess:
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
        return removed
    except OSError:
        return 0


def stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")+"_"+uuid4().hex[:5]


def save_json(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+"."+uuid4().hex+".tmp")
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
    os.replace(temp,path)


def load_config():
    path=LOCAL/"config.json"
    if not path.exists():
        return settings()
    raw = json.loads(path.read_text(encoding="utf-8"))
    try:
        return settings(raw)
    except ValueError as exc:
        # 兼容旧版配置：若旧版保存的 bench_slot_dx 触发新版防重叠校验，仅清零冲突单格微调，完整保留锁格与其余配置（新 P1-B）！
        if isinstance(raw, dict) and raw.get("bench_slot_dx") and "备战格单格微调" in str(exc):
            patched = dict(raw)
            patched["bench_slot_dx"] = [0] * 10
            return settings(patched)
        raise


def load_picture(path):
    import cv2 as cv
    import numpy as np
    p=Path(path)
    if p.suffix.lower() not in (".png",".jpg",".jpeg",".webp",".bmp"):
        raise ValueError("请选择本地游戏截图。")
    image=cv.imdecode(np.fromfile(str(p),dtype=np.uint8),cv.IMREAD_COLOR)
    if image is None:
        raise ValueError("无法打开这张截图。")
    return image


def write_image(path,image):
    import cv2 as cv
    path.parent.mkdir(parents=True,exist_ok=True)
    ok,buf=cv.imencode(".png",image)
    if not ok:
        raise OSError("无法保存游戏诊断图。")
    buf.tofile(str(path))


def preview_text(scene):
    mode={"shop":"普通商店","choice":"免费三选一","unknown":"未确定"}.get(scene.kind,"未确定")
    free="有 FREE 标记" if scene.free>=.9 else "未确认 FREE"
    return (f"{mode}，{free}，{'按钮可用' if scene.enabled else '按钮不可用'}。"
            + "　".join(f"{i} {n or '—'}" for i,n in enumerate(scene.cards,1))
            + "。空位 "+("、".join(str(i) for i,v in enumerate(scene.bench,1) if v==0) or "未找到"))


class Service:
    def __init__(self,config, *, offline=False):
        self.cfg=settings(config)
        self.offline=offline
        self.messages=Queue()
        self.fail_safe=threading.Event()
        self.guard=threading.RLock()
        self._interrupt=threading.Lock()
        self.generation=0
        self._hotkey_error = ""
        self.worker=None
        self.window=None
        self._paused_locks=self.cfg['locks'].copy()
        self._temp_protected_slots=set()
        self._carry_pending={}
        self._saved=None
        self._vision=None
        self._busy=False
        self._filelog=[]
        self._filelog_lock=threading.Lock()
        self.ops=catalog("operators")
        self.items=catalog("items")
        self.operator_meta=catalog_meta()
        self.bonds=catalog_bonds()
        self.item_meta=catalog_item_meta()
        self._sync_shop_cal(self.cfg)

    @staticmethod
    def _sync_shop_cal(cfg):
        try:
            from vision.geometry import set_bench_slot_offsets, set_shop_calibration
            set_shop_calibration((cfg or {}).get("shop_cal"))
            set_bench_slot_offsets((cfg or {}).get("bench_slot_dx"))
        except Exception:
            pass

    def post(self,**message):
        if "log" in message:
            with self._filelog_lock:
                self._filelog.append((datetime.now().isoformat(timespec="milliseconds"),message["log"]))
                if len(self._filelog) > 4000:
                    del self._filelog[:-4000]
        self.messages.put(message)

    def poll(self, limit=80):
        items=[]
        try:
            if limit is None:
                while True:
                    items.append(self.messages.get_nowait())
            else:
                for _ in range(int(limit)):
                    items.append(self.messages.get_nowait())
        except Empty:
            pass
        return items

    def hotkey_vks(self):
        # save/unlock 写盘成功后才整体替换 cfg。急停线程不等磁盘锁。
        cfg = self.cfg
        return HOTKEY_VKS[cfg["start_hotkey"]], HOTKEY_VKS[cfg["stop_hotkey"]]

    def listen_hotkeys(self, closed, toggle, stop):
        if self.offline:
            return
        import platform_win

        def emergency():
            stop()
            self.post(log=f"已按 {self.cfg['stop_hotkey']} 停止。")

        try:
            platform_win.hotkeys(closed, toggle, emergency, key_provider=self.hotkey_vks)
        except Exception as exc:
            self._hotkey_error = f"快捷键监听失败，已禁止实机操作。请重启助手后再试。{exc}"
            self.stop()
            self.post(status="快捷键不可用", log=self._hotkey_error, reason=self._hotkey_error)

    def _grab_game(self, cancel):
        import platform_win
        _, halt = self.hotkey_vks()
        if halt == HOTKEY_VKS["F9"]:
            return platform_win.grab_game_window(cancel)
        return platform_win.grab_game_window(cancel, stop_vk=halt)

    def stop(self):
        with self._interrupt:
            self.generation+=1
            self.fail_safe.set()
        w=self.window
        if w:
            try:
                w.release_all()
            except Exception as exc:
                self.post(log=str(exc))

    def save(self,config):
        cfg=settings(config)
        path=LOCAL/"config.json"
        if path.exists():
            persisted=load_config()["locks"]
            for k,v in persisted.items():
                if self._paused_locks.get(k,v)!=v:
                    raise ValueError(f"{k} 号格锁定记录发生冲突，已暂停。")
                self._paused_locks[k]=v
        cfg["locks"].update(self._paused_locks)
        cfg=settings(cfg)
        if self._saved!=cfg:
            if path.exists():
                old=path.read_bytes()
                dest=LOCAL/"backups"/("config-"+stamp()+".json.bak")
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes(old)
            save_json(path,cfg)
            self._saved=settings(cfg)
        self.cfg=cfg
        self._sync_shop_cal(cfg)

    def unlock(self,slots,config=None):
        """仅在用户弹窗明确确认后，解除已变空或换人的旧精锐锁格。"""
        drop={str(int(s)) for s in slots}
        cfg=settings(config if config is not None else self.cfg)
        path=LOCAL/"config.json"
        if path.exists():
            persisted=load_config()["locks"]
            for k,v in persisted.items():
                if k not in drop:
                    self._paused_locks[k]=v
        for k in drop:
            self._paused_locks.pop(k,None)
            cfg["locks"].pop(k,None)
        cfg["locks"].update(self._paused_locks)
        cfg=settings(cfg)
        if path.exists():
            old=path.read_bytes()
            dest=LOCAL/"backups"/("config-"+stamp()+".json.bak")
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(old)
        save_json(path,cfg)
        self._saved=settings(cfg)
        self.cfg=cfg

    def is_busy(self):
        with self.guard:
            return bool(self._busy)

    def save_sync(self, config):
        """同步保存配置到磁盘并把写入/校验异常直接抛给调用方，避免前端误报保存成功。"""
        with self.guard:
            if self._busy:
                raise RuntimeError(f"任务正在运行，请先按 {self.cfg['stop_hotkey']} 停止后再修改配置。")
            self.save(config)
            self._temp_protected_slots -= set(self.cfg["slots"])
            self.post(log="已保存到本机。")
            return settings(self.cfg)

    def command(self,mode,config=None,**kw):
        if mode=="stop":
            self.stop()
            return "stopped"
        generation=kw.pop("generation",self.generation)
        skip_save=bool(kw.pop("skip_save",False))
        raise_on_error=bool(kw.pop("raise_on_error",False))
        with self.guard:
            if generation!=self.generation:
                return "cancelled"
            if self._busy:
                if mode=="start":
                    self.stop()
                else:
                    self.post(log="当前任务还在运行，请先停止。")
                return "busy"
            try:
                if self._hotkey_error and mode in {"start", "refresh", "audit", "benchmark"}:
                    raise ValueError(self._hotkey_error)
                if self.offline and mode not in {"save","file","template","simulate","unlock","clear_state"}:
                    raise ValueError("离线模式不会连接游戏。")
                if mode=="unlock":
                    slots=kw.get("slots",())
                    self.unlock(slots,config)
                    joined="、".join(str(s) for s in sorted((int(x) for x in slots)))
                    if joined:
                        self.post(log=f"已按确认解除 {joined} 号格旧精锐锁格。")
                    return "ok"
                if mode=="clear_state":
                    slots=kw.get("slots",())
                    self.unlock(slots,config)
                    self._temp_protected_slots.clear()
                    self._carry_pending.clear()
                    if self._vision is not None and hasattr(self._vision, "clear_bench_bg"):
                        self._vision.clear_bench_bg(keep_manual=False)
                    self.post(initial=self.cfg["initial"],locks=self.cfg["locks"],
                              gear_holders=self.cfg["gear_holders"],
                              gear_holder_items=self.cfg["gear_holder_items"],
                              slots=self.cfg["slots"],
                              bench_bg_slots=[],
                              calibration=self.calibration_state(),
                              heal_count=0,
                              diagnosis=None,
                              log=kw.get("message") or "已清除旧状态、地板底样与手动校位并保存到本机。")
                    return "ok"
                if mode in ("save","start","refresh"):
                    with self._interrupt:
                        if generation!=self.generation:
                            self.post(status="已取消",log="已收到停止，丢弃待执行任务。")
                            return "cancelled"
                    if not skip_save:
                        self.save(config if config is not None else self.cfg)
                    if mode == "save":
                        self._temp_protected_slots -= set(self.cfg["slots"])
                if mode=="save":
                    self.post(log="已保存到本机。")
                    return "ok"
                cfg=settings(config if config is not None else self.cfg)
                # 试读和盘点可带未保存的网页草稿，急停始终跟随实际监听键。
                for key in ("start_hotkey", "stop_hotkey"):
                    cfg[key] = self.cfg[key]
                cfg["locks"].update(self._paused_locks)
                cfg=settings(cfg)
                if mode=="start":
                    if cfg["earn_mode"]=="focus":
                        active_rows=cfg["earn_targets"]
                    elif cfg["earn_mode"]=="mix":
                        active_rows=cfg["targets"]+cfg["earn_targets"]
                    else:
                        active_rows=cfg["targets"]
                    has_beacon = cfg.get("beacon_enabled") and any(
                        r.get("enabled") and (int(r.get("quota", 0)) == 0 or int(r.get("sent", 0)) < int(r.get("quota", 0)))
                        for r in cfg.get("beacon_targets", ())
                    )
                    has_buy_gear = cfg.get("buy_gear_enabled") and bool(cfg.get("buy_keep"))
                    if (not cfg["slots"] and not self._temp_protected_slots) or (not any(r["enabled"] for r in active_rows) and not has_beacon and not has_buy_gear):
                        raise ValueError("请先启用目标干员（或联机信标发货 / 自动买装备目标），并勾选允许操作的格号。")
                    if len(cfg["slots"])==2 and not self._temp_protected_slots and any(r['action']!='直接秒卖' and r['enabled'] for r in active_rows):
                        self.post(log="只选两格时无法从零凑三只，建议至少勾选三格。")
            except (OSError,ValueError,TypeError,KeyError) as exc:
                self.post(status="请检查配置",log=str(exc),reason=str(exc))
                if raise_on_error:
                    raise
                return "error"
            with self._interrupt:
                if generation!=self.generation:
                    self.post(status="已取消",log="已收到停止，丢弃待执行任务。")
                    return "cancelled"
                self._busy=True
                self.fail_safe=threading.Event()
                waiting={"start":"正在准备自动买卖，请切回游戏。","file":"正在识别本地图片…",
                         "preview":"正在直接读取游戏画面…","choice":"正在直接识别免费三选一…",
                         "learn_floor":"正在只读学习当前地图空位地板底样…",
                         "preflight":"正在预检游戏本数、金币和可见盟约…",
                         "audit":"准备一键盘点备战区和装备，请切回游戏（只看详情不买卖）。",
                         "benchmark":"只读测速准备中，请切回游戏。"}
                self.post(busy=True,status=waiting.get(mode,"准备中"),mode=mode)
                self.worker=threading.Thread(target=self._work,args=(mode,cfg,kw),daemon=False)
                self.worker.start()
            return "ok"

    def calibration_state(self):
        v = self._vision
        st = v.dx_state() if (v is not None and hasattr(v, "dx_state")) else {"manual": False, "bench_dx": 0, "gear_dx": 0}
        st["shop_cal"] = self.cfg.get("shop_cal")
        return st

    def last_vision_diag(self):
        v = self._vision
        diag = getattr(v, "last_diag", None) if v is not None else None
        return dict(diag) if isinstance(diag, dict) else {}

    def set_calibration(self, bench_dx, gear_dx=None):
        import vision
        with self.guard:
            if self._vision is None:
                self._vision = vision.Vision(LOCAL / "cache")
            st = self._vision.set_manual_dx(bench_dx, gear_dx)
            st["shop_cal"] = self.cfg.get("shop_cal")
            bg = self._vision.bench_bg_slots() if hasattr(self._vision, "bench_bg_slots") else []
            self.post(
                calibration=st,
                bench_bg_slots=bg,
                log=f"已手动锁定本局校位（备战偏移 {st['bench_dx']:+d}，装备偏移 {st['gear_dx']:+d}），后续盘点、买牌与拖拽将严格按锁定位执行。",
            )
            return st

    def set_shop_calibration(self, shop_cal):
        with self.guard:
            cfg = settings(self.cfg)
            cfg["shop_cal"] = shop_cal
            self.save(cfg)
            if self._vision is not None and hasattr(self._vision, "templates"):
                self._vision.templates.known.clear()
                self._vision.templates.data.clear()
            st = self.calibration_state()
            msg = (
                f"已锁定并保存商店绿框手动校位（{shop_cal['w']}×{shop_cal['h']}），重启后仍自动生效。"
                if shop_cal
                else "已清除商店手动校位，恢复按游戏画面自动定位。"
            )
            self.post(calibration=st, log=msg)
            return st

    def set_bench_slot_offsets(self, offsets):
        with self.guard:
            cfg = settings(self.cfg)
            cfg["bench_slot_dx"] = offsets if isinstance(offsets, (list, tuple)) else [0] * 10
            self.save(cfg)
            st = self.calibration_state()
            non_zero = [f"{i + 1}号({v:+d})" for i, v in enumerate(self.cfg["bench_slot_dx"]) if v]
            msg = (
                f"已保存备战单格微调（{'、'.join(non_zero)}），重启后自动生效。"
                if non_zero
                else "已清零所有备战单格微调。"
            )
            self.post(calibration=st, log=msg)
            return st

    def clear_calibration(self):
        with self.guard:
            if self._vision is not None and hasattr(self._vision, "clear_manual_dx"):
                self._vision.clear_manual_dx()
            cfg = settings(self.cfg)
            changed_cfg = False
            if cfg.get("shop_cal") is not None:
                cfg["shop_cal"] = None
                changed_cfg = True
                if self._vision is not None and hasattr(self._vision, "templates"):
                    self._vision.templates.known.clear()
                    self._vision.templates.data.clear()
            if any(cfg.get("bench_slot_dx") or ()):
                cfg["bench_slot_dx"] = [0] * 10
                changed_cfg = True
            if changed_cfg:
                self.save(cfg)
            st = self.calibration_state()
            self.post(
                calibration=st,
                bench_bg_slots=[],
                log="已解除手动锁位、商店校位与单格微调，恢复全自动跨地图对齐与定位。",
            )
            return st

    def grab_calibration_frame(self, fallback_path=None):
        """只读抓取一张用于可视化校位的截图（不抢前台、不发输入），返回真实分辨率、默认商店/按钮坐标与当前自动偏移。"""
        from vision.features import inspect_frame
        from vision.geometry import (CARD, REFRESH_BUTTON, aspect_hint, bench_y_offset,
                                     detect_active_viewport, detect_bench_dx, detect_gear_dx,
                                     normalize)
        if not self.offline:
            img = self._grab_game(threading.Event())
            source = "live"
        elif fallback_path and Path(fallback_path).is_file():
            img = load_picture(fallback_path)
            source = "file"
        else:
            raise ValueError("离线模式下请先上传一张本地游戏截图，再打开校位弹窗。")
        h, w = img.shape[:2]
        self._sync_shop_cal(self.cfg)
        skin = "light"
        bdy = 0
        try:
            vp = detect_active_viewport(img, (w, h))
            bdy = int(bench_y_offset((w, h)))
            frame = normalize(img)
            auto_bdx = int(detect_bench_dx(frame, dy=bdy))
            auto_gdx = int(detect_gear_dx(frame, auto_bdx))
            sig, _, _, _ = inspect_frame(frame, bench_dx=auto_bdx, gear_dx=auto_gdx, bench_dy=bdy)
            skin = str(getattr(sig, "skin", "light") or "light")
        except ValueError:
            vp = (0, 0, w, h)
            auto_bdx, auto_gdx = 0, 0
        ox_def, oy_def, aw_def, ah_def = vp
        base_name_y = 958.0 if skin == "dark" else 948.0
        def_x1 = round(ox_def + CARD[0] * aw_def / 1680.0, 1)
        def_x6 = round(ox_def + CARD[5] * aw_def / 1680.0, 1)
        def_y = round(oy_def + base_name_y * ah_def / 1004.0, 1)
        def_rx = round(ox_def + REFRESH_BUTTON[0] * aw_def / 1680.0, 1)
        def_ry = round(oy_def + REFRESH_BUTTON[1] * ah_def / 1004.0, 1)
        dest = LOCAL / "tmp" / "calib_frame.png"
        write_image(dest, img)
        return {
            "path": str(dest),
            "source": source,
            "width": int(w),
            "height": int(h),
            "viewport": [int(v) for v in vp],
            "aspect_hint": aspect_hint((w, h)),
            "skin": skin,
            "bench_dy": bdy,
            "auto": {"bench_dx": auto_bdx, "gear_dx": auto_gdx},
            "bench_slot_dx": list(self.cfg.get("bench_slot_dx") or [0] * 10),
            "default_shop": {
                "w": int(w), "h": int(h),
                "x1": def_x1, "y1": def_y,
                "x6": def_x6, "y6": def_y,
                "rx": def_rx, "ry": def_ry,
                "base_name_y": base_name_y,
            },
            "calibration": self.calibration_state(),
        }

    def test_calibration_frame(self, path=None, *, shop_cal=None, bench_dx=None, gear_dx=None, bench_slot_dx=None):
        """在内存中用草稿校位参数对当前校位截图做一次只读试读（不修改配置、不点击游戏），当场反馈按钮/FREE/金币/6张卡名与备战结果。"""
        import vision
        from vision.geometry import (get_bench_slot_offsets, get_shop_calibration,
                                     set_bench_slot_offsets, set_shop_calibration)
        target = Path(path) if path else (LOCAL / "tmp" / "calib_frame.png")
        if not target.is_file():
            raise ValueError("尚未抓取校位截图，请先点「重新抓图」。")
        img = load_picture(target)
        prev_cal = get_shop_calibration()
        prev_bslot = get_bench_slot_offsets()
        try:
            set_shop_calibration(shop_cal)
            if bench_slot_dx is not None:
                set_bench_slot_offsets(bench_slot_dx)
            v = vision.Vision(None)
            if bench_dx is not None:
                v.set_manual_dx(bench_dx, gear_dx)
            sc = v.scan(img, balance=True)
            diag = dict(getattr(v, "last_diag", None) or {})
            return {
                "buttons_ok": bool(diag.get("buttons_enabled") or diag.get("buttons_gray") or diag.get("buttons_shop_disabled")),
                "buttons_enabled": bool(diag.get("buttons_enabled")),
                "free_ok": bool(diag.get("free_raw") or sc.free >= 0.90),
                "money": sc.money,
                "cards": list(sc.cards),
                "prices": list(sc.prices),
                "active": list(diag.get("active") or []),
                "at_base": list(diag.get("at_base") or []),
                "aligned": bool(sc.aligned),
                "kind": sc.kind,
                "skin": str(diag.get("skin") or "light"),
                "bench_empty": [i for i, x in enumerate(sc.bench, 1) if x == 0],
                "bench_occ": [i for i, x in enumerate(sc.bench, 1) if x == 1],
                "bench_unsure": [i for i, x in enumerate(sc.bench, 1) if x == -1],
                "fail_reason": str(diag.get("fail_reason") or ""),
            }
        finally:
            set_shop_calibration(prev_cal)
            set_bench_slot_offsets(prev_bslot)

    def _scan_watch(self, img, *, balance=True, watch_slots=None):
        import inspect
        fn = self._vision.scan
        try:
            sig = inspect.signature(fn)
            has_watch = "watch_slots" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            has_watch = False
        if has_watch:
            return fn(img, balance=balance, watch_slots=watch_slots)
        return fn(img, balance=balance)

    def _view(self,img,scene,geom,cfg,*,native=False,calibration=None):
        states=[{0:"空位",1:"有人",-1:"待核对"}.get(i,"待核对") for i in scene.bench]
        for key,name in cfg["locks"].items():
            i=int(key)-1
            states[i]="锁 "+name if scene.bench[i]==1 else "锁格待核对"
        equipment=[{0:"",1:"待核对",-1:"待识别"}[v] for v in scene.gear]
        work_slots = set(cfg.get("slots") or ())
        work_uncertain = any(scene.bench[i - 1] == -1 for i in work_slots) if work_slots else (-1 in scene.bench)
        vdiag = dict(getattr(self._vision, "last_diag", None) or {})
        h_img, w_img = (img.shape[:2] if img is not None and hasattr(img, "shape") else (0, 0))
        aspect_note = geom.aspect_hint((w_img, h_img)) if (w_img and h_img and hasattr(geom, "aspect_hint")) else ""
        scan=dict(source="游戏截图" if native else "本地图片",kind=scene.kind,
                  stable=bool(scene.aligned and scene.kind in {"shop","choice"}),
                  free=scene.free>=.90 and scene.enabled, money=scene.money,
                  empty=[str(i) for i,v in enumerate(scene.bench,1) if v==0],
                  gear=[str(i) for i,v in enumerate(scene.gear,1) if v==1],
                  uncertain=-1 in scene.gear or work_uncertain,
                  client_size=[int(w_img), int(h_img)] if w_img and h_img else None,
                  viewport=vdiag.get("viewport"),
                  aspect_hint=aspect_note,
                  ui_scale_suspected_100=bool(vdiag.get("ui_scale_suspected_100")),
                  fail_reason=str(vdiag.get("fail_reason") or ""))
        cal = calibration if calibration is not None else self.calibration_state()
        msg=dict(cards=list(scene.cards),bench=states,equipment=equipment,log=preview_text(scene),
                 readout=scan,calibration=cal)
        if native:
            import cv2 as cv
            marked=img.copy()
            size = img.shape[1::-1]
            dx=int(getattr(self._vision,"bench_dx",0) or 0)
            gdx_raw=getattr(self._vision,"gear_dx",None)
            gdx=dx if gdx_raw is None else int(gdx_raw)
            # 1) 标出有效 16:9 视口边框（16:10 / 21:9 屏幕一目了然）
            if hasattr(geom, "active_viewport"):
                try:
                    vx, vy, vw, vh = geom.active_viewport(size)
                    if vx > 0 or vy > 0:
                        cv.rectangle(marked, (vx, vy), (vx + vw - 1, vy + vh - 1), (240, 210, 40), 2)
                except ValueError:
                    pass
            # 2) 标出 6 个商店卡名识别框 + 冻结/刷新按钮框 + FREE 框 + 金币余额框 + 点击刷新靶点
            if hasattr(geom, "native"):
                from vision.geometry import CARD as _CARD_XS
                sig_base = getattr(scene.signature, "at_base", None)
                ny_band = vdiag.get("name_y_band")
                ny1, ny2 = (int(ny_band[0]), int(ny_band[1])) if isinstance(ny_band, (list, tuple)) and len(ny_band) == 2 else (933, 965)
                for idx, cx in enumerate(_CARD_XS):
                    p1 = geom.native(size, cx - 50, ny1)
                    p2 = geom.native(size, cx + 72, ny2)
                    card_ok = bool(scene.cards[idx]) and (sig_base is None or sig_base[idx])
                    col = (80, 225, 90) if card_ok else (60, 75, 245)
                    cv.rectangle(marked, p1, p2, col, 2)
                    cv.putText(marked, f"S{idx + 1}", (p1[0] + 3, max(18, p1[1] - 5)),
                               cv.FONT_HERSHEY_SIMPLEX, 0.55, col, 2)
                money_col = (240, 120, 255) if scene.money is not None else (60, 75, 245)
                right_fn = getattr(geom, "native_right", geom.native)
                fdx, fdy = geom.free_offset(size) if hasattr(geom, "free_offset") else (0.0, 0.0)
                for lbl, rect_c, col in (
                    ("FREEZE", (1350, 663, 1455, 696), (255, 190, 60)),
                    ("REFRESH", (1530, 663, 1635, 696), (50, 220, 255)),
                    ("FREE/x1", (1518 + fdx, 620 + fdy, 1642 + fdx, 664 + fdy), (90, 240, 120)),
                    ("GOLD", (1558, 746, 1612, 780), money_col),
                ):
                    r1 = right_fn(size, rect_c[0], rect_c[1])
                    r2 = right_fn(size, rect_c[2], rect_c[3])
                    cv.rectangle(marked, r1, r2, col, 2)
                    cv.putText(marked, lbl, (r1[0], max(16, r1[1] - 4)),
                               cv.FONT_HERSHEY_SIMPLEX, 0.45, col, 1)
                if hasattr(geom, "refresh_button"):
                    rx, ry = geom.refresh_button(size)
                    cv.drawMarker(marked, (rx, ry), (0, 255, 255), cv.MARKER_CROSS, 16, 2)
            # 3) 标出 10 格备战席与 5 格装备区中心点
            for i,value in enumerate(scene.bench):
                pos=geom.point(size,"bench",i,dx=dx) if dx else geom.point(size,"bench",i)
                color=(100,220,50) if i+1 in cfg["slots"] and str(i+1) not in cfg["locks"] else (80,185,240)
                cv.circle(marked,pos,19,(44,44,44),-1)
                cv.putText(marked,str(i+1),(pos[0]-13,pos[1]+7),cv.FONT_HERSHEY_SIMPLEX,.65,color,2)
            for j in range(5):
                gpos=geom.point(size,"gear",j,dx=gdx) if gdx else geom.point(size,"gear",j)
                cv.circle(marked,gpos,15,(44,44,44),-1)
                cv.putText(marked,f"G{j+1}",(gpos[0]-12,gpos[1]+6),cv.FONT_HERSHEY_SIMPLEX,.5,(70,210,255),2)
            # 4) 左上角分辨率与识别诊断标牌（独立显示按钮/FREE/金币/皮肤，不被未读卡名清零误导）
            btn_flag = int(bool(vdiag.get("buttons_enabled") or vdiag.get("buttons_gray") or vdiag.get("buttons_shop_disabled")))
            free_flag = int(bool(vdiag.get("free_raw") or scene.free >= 0.9))
            mon_s = str(scene.money) if scene.money is not None else "-"
            skin_s = str(vdiag.get("skin") or "light")
            hud = f"{w_img}x{h_img} ({w_img/h_img:.2f}) | {skin_s} btn={btn_flag} free={free_flag} gold={mon_s} aligned={int(scene.aligned)} | dx={dx}/{gdx}"
            cv.rectangle(marked, (8, 8), (min(w_img - 8, 840), 38), (24, 28, 34), -1)
            cv.putText(marked, hud, (16, 29), cv.FONT_HERSHEY_SIMPLEX, 0.56, (235, 245, 255), 1, cv.LINE_AA)
            path=DIAG/("preview_"+stamp()+".png")
            write_image(path,marked)
            prune_generated_files(DIAG, "preview_2*.png", keep=40)
            msg.update(preview_path=str(path))
        self.post(**msg)

    def _tool(self, mode,cfg,kw):
        if mode=="simulate":
            from .simulator import simulate
            r=simulate(cancelled=self.fail_safe)
            path=DIAG/("simulation_"+stamp()+".json")
            save_json(path,r)
            self.post(log="模拟商店使用虚拟时钟，不能代表本机性能。"+readable(r))
            for sec,counts in r['windows'].items():
                self.post(log=f"模拟前 {sec} 秒，刷新 {counts['valid_refresh']}，完成 {counts['completed']} 轮。")
            self.post(log=f"模拟报告已保存到 {path.name}")
            return True
        if mode in {"file","template"}:
            import vision
            img=load_picture(kw['path'])
            if mode=="file":
                self._sync_shop_cal(cfg)
                v=vision.Vision(None)
                s=v.scan(img,balance=True)
                self._view(img,s,vision,cfg,calibration=v.dx_state())
                if s.kind in ("shop","choice") and s.aligned:
                    return "已识别本地图片，点卡名可填入搜索框。"
                return "图片未识别完整，请用完整的商店截图。"
            else:
                x,y,r,b=map(int,kw['rect'])
                if not (0<=x<r<=img.shape[1] and 0<=y<b<=img.shape[0]):
                    raise ValueError("截图选择范围不正确。")
                if not kw.get('name','').strip():
                    raise ValueError("请指定名称。")
                if self._vision is None:
                    self._vision=vision.Vision(LOCAL/"cache")
                self._vision.remember(kw["name"].strip(),img[y:b,x:r])
                self.post(log="已保存本机识别小图，不会装入开源包。")
            return True
        return False

    def _work(self,mode,cfg,kw):
        ctl=None
        reason=""
        report=None
        tag=stamp()
        final="已停止"
        requested=settings(cfg)
        try:
            tool_result=self._tool(mode,cfg,kw)
            if tool_result:
                final=tool_result if isinstance(tool_result,str) else "离线工具已结束"
                return
            if mode not in {"preview","benchmark","choice","start","refresh","audit","preflight","learn_floor"}:
                raise ValueError("无法识别所选操作。")
            self._sync_shop_cal(cfg)
            import platform_win
            import vision
            from vision.recognition import reader
            reader()
            if self._vision is None:
                self._vision=vision.Vision(LOCAL/"cache")
            if mode=="start":
                self._vision.warmup()
            if mode in ("start", "preview", "audit", "preflight") and not getattr(self._vision, "manual_dx", False):
                if hasattr(self._vision, "_dx_synced"):
                    self._vision._dx_synced = False
            if mode=="preflight":
                img=self._grab_game(self.fail_safe)
                watch = set(cfg.get("slots") or ()) or None
                s=self._scan_watch(img,balance=True,watch_slots=watch)
                shop_level,upgrade_cost=self._vision.shop_tier(img)
                bond_names=[b["name"] for b in self.bonds if isinstance(b,dict) and b.get("name")]
                syns=self._vision.synergies(img,bond_names)
                work_uncertain = any(s.bench[i - 1] == -1 for i in watch) if watch else (-1 in s.bench)
                readout=dict(
                    source="游戏截图",kind=s.kind,
                    stable=bool(s.aligned and s.kind in {"shop","choice"}),
                    free=s.free>=.90 and s.enabled,money=s.money,
                    shop_level=shop_level,upgrade_cost=upgrade_cost,synergies=syns,
                    empty=[str(i) for i,v in enumerate(s.bench,1) if v==0],
                    gear=[str(i) for i,v in enumerate(s.gear,1) if v==1],
                    uncertain=-1 in s.gear or work_uncertain,
                    aspect_hint=vision.aspect_hint(img.shape[1::-1]) if hasattr(vision, "aspect_hint") else "",
                )
                strat_id=str(kw.get("strategy_id") or "")
                checks=evaluate_preflight(strat_id,readout,cfg,self.operator_meta) if strat_id else []
                self.post(readout=readout,preflight={"strategy_id":strat_id,"readout":readout,"checks":checks})
                final="已完成一键策略前置预检。"
                return
            if mode=="learn_floor":
                empty_targets=[
                    slot for slot in cfg["slots"]
                    if str(slot) not in cfg["initial"]
                    and str(slot) not in cfg["locks"]
                    and str(slot) not in cfg["gear_holders"]
                ]
                if not empty_targets:
                    raise ValueError("请先在整备席勾选至少 1 个空位（未登记/未锁格），再点「学空地板」。")
                img=self._grab_game(self.fail_safe)
                self._vision.clear_bench_bg()
                learned=self._vision.learn_bench_empty(img,empty_targets)
                s=self._vision.scan(img,balance=True)
                self._view(img,s,vision,cfg,native=True)
                joined="、".join(str(x) for x in learned)
                self.post(bench_bg_slots=self._vision.bench_bg_slots(),
                          log=f"已学习当前地图 {joined} 号空位地板底样（共 {len(learned)} 格），后续刷卡将按空地板差分识别待部署区。")
                final=f"已学习 {len(learned)} 个空位地板底样，新地图背景适配完成。"
                return
            if mode in ("preview","choice"):
                img=self._grab_game(self.fail_safe)
                watch = set(cfg.get("slots") or ()) or None
                s=self._scan_watch(img,balance=True,watch_slots=watch)
                has_bg = bool(getattr(self._vision, "bench_bg", None)) and hasattr(self._vision, "clear_bench_bg")
                if mode=="preview" and has_bg:
                    # 若换了新地图导致旧底样全部失效，而静态算法可见 >=3 个明显空位，自动清空旧底样重学。
                    learned_idx=list(self._vision.bench_bg)
                    if learned_idx and all(s.bench[idx]!=0 for idx in learned_idx):
                        saved_bg=dict(self._vision.bench_bg)
                        self._vision.clear_bench_bg()
                        s_raw=self._vision.scan(img,balance=True)
                        if s_raw.bench.count(0)>=3:
                            s=s_raw
                            self.post(bench_bg_slots=[],log="检测到地图背景已切换，已自动清除旧地图地板底样。")
                        else:
                            self._vision.bench_bg.update(saved_bg)
                cards_settled = (
                    (any(s.signature.active) and all(s.signature.at_base))
                    if (hasattr(s.signature, "active") and hasattr(s.signature, "at_base"))
                    else bool(s.aligned)
                )
                if mode=="preview" and s.kind in {"shop","choice"} and s.aligned and -1 not in s.bench:
                    empty_locks=[k for k in sorted(cfg["locks"],key=int) if s.bench[int(k)-1]==0]
                    empty_init=[k for k in sorted(cfg["initial"],key=int) if s.bench[int(k)-1]==0]
                    empty_holders=[k for k in sorted(cfg["gear_holders"],key=int) if s.bench[int(k)-1]==0]
                    empty_temp=[slot for slot in sorted(self._temp_protected_slots)
                                if 1 <= slot <= len(s.bench) and s.bench[slot-1]==0
                                and str(slot) not in cfg["locks"] and str(slot) not in cfg["gear_holders"]
                                and slot not in cfg["slots"]]
                    if empty_locks or empty_init or empty_holders or empty_temp:
                        freed=sorted({int(k) for k in empty_locks+empty_init+empty_holders} | set(empty_temp))
                        for k in empty_locks:
                            cfg["locks"].pop(k,None)
                        for k in empty_init:
                            cfg["initial"].pop(k,None)
                        for k in empty_holders:
                            cfg["gear_holders"].pop(k,None)
                            cfg["gear_holder_items"].pop(k,None)
                        for slot in empty_temp:
                            self._temp_protected_slots.discard(slot)
                        cfg["slots"]=sorted(set(cfg["slots"])|set(freed))
                        self.unlock([int(k) for k in empty_locks],cfg)
                        cfg=self.cfg
                        joined="、".join(str(i) for i in freed)
                        self.post(initial=cfg["initial"],locks=cfg["locks"],
                                  gear_holders=cfg["gear_holders"],
                                  gear_holder_items=cfg["gear_holder_items"],
                                  slots=cfg["slots"],
                                  auto_cleared_slots=freed,
                                  log=f"只读识别确认 {joined} 号格已变空，已自动清除旧记录/临时保护并恢复为可用工作格。")
                self._view(img,s,vision,cfg,native=True)
                if mode=="choice":
                    self.post(log="已确认三个零费选项。" if s.kind=="choice" else "当前没有确认三选一。")
                if s.kind=="unknown" or not cards_settled:
                    vdiag = getattr(self._vision, "last_diag", None) or {}
                    detail_why = str(vdiag.get("fail_reason") or "").strip()
                    if detail_why:
                        self.post(log="识别诊断：" + detail_why)
                        final = "没读清商店：" + detail_why
                    else:
                        final="没读清商店，请确认游戏里商店已展开且停稳后再识别。"
                elif -1 in s.bench:
                    work_set = set(cfg.get("slots") or ())
                    unsure_work = [str(i) for i,v in enumerate(s.bench,1) if v==-1 and (not work_set or i in work_set)]
                    unsure_prot = [str(i) for i,v in enumerate(s.bench,1) if v==-1 and work_set and i not in work_set]
                    if unsure_work:
                        final=f"商店已识别，但工作格 {'、'.join(unsure_work)} 号待核对（可点「校位」核对坐标或移开鼠标重试）。"
                    else:
                        final=f"已读取游戏商店和工作格（未勾选的 {'、'.join(unsure_prot)} 号保护格暂未看清，挂机时会自动放行不卡停）。"
                elif mode=="choice":
                    final="已直接读取免费三选一。" if s.kind=="choice" else "当前没有确认三选一。"
                else:
                    final="已直接读取游戏商店和格位，没有进行买卖。"
                return
            for count in (2,1):
                action={"benchmark":"只读测速","audit":"盘点备战区和装备"}.get(mode,"检查游戏")
                self.post(status=f"请切回游戏，{count} 秒后{action}。",log=f"请切回游戏，{count} 秒。{cfg['stop_hotkey']} 立即停止。")
                if self.fail_safe.wait(1):
                    raise Pause("倒计时已取消。")
            self.window=platform_win.GameWindow(
                self.fail_safe,
                fast_input=(cfg.get("speed_mode", "fast") == "fast"),
                refresh_key=cfg.get("refresh_key", "D"),
                sell_key=cfg.get("sell_key", "X"),
                start_vk=HOTKEY_VKS[cfg["start_hotkey"]],
                stop_vk=HOTKEY_VKS[cfg["stop_hotkey"]],
            )
            w=self.window
            w.check()
            if mode=="audit":
                res=audit_board(w,self._vision,vision.geometry,operators=self.ops,items=self.items,notify=self.post)
                self._view(res["image"],res["scene"],vision,cfg,native=True)
                self.post(equipment=list(res["gear"]),audit={"bench":res["bench"],"gear":res["gear"]})
                occ=[e for e in res["bench"] if e["state"]=="occupied"]
                elites=[e for e in occ if e["tier"]=="elite"]
                unsure=[e for e in res["bench"] if e["state"]=="unknown" or e["tier"]=="unsure"]
                empties=[str(e["slot"]) for e in res["bench"] if e["state"]=="empty"]
                bench_desc=[
                    f"{e['slot']}号{e['name'] or '未读清'}"
                    + ("(精锐)" if e["tier"]=="elite" else "(疑似精锐)" if e["tier"]=="unsure" else "")
                    for e in res["bench"] if e["state"]!="empty"
                ]
                gear_desc=[f"{i}号{n}" for i,n in enumerate(res["gear"],1) if n]
                self.post(log=f"盘点完成：备战区 {len(occ)} 人（{'、'.join(bench_desc) or '无'}），空位 {len(empties)} 格（{'、'.join(empties) or '无'}），装备 {len(gear_desc)} 件（{'、'.join(gear_desc) or '无'}）。")
                final="一键盘点完成（部分格未读清已标黄，请核对）。" if unsure or "待核对" in res["gear"] else "一键盘点完成，已同步干员与装备。"
                return
            if mode=="benchmark":
                result=platform_win.benchmark(w,roi=vision.band(w.size()))
                result["animation"]=platform_win.benchmark(w,roi=vision.probe.band(w.size()))
                save_json(DIAG/("capture_"+tag+".json"),result)
                self.post(log=f"只读截图测速，全图 {result['full_ms']:.2f} 毫秒，窄带 {result['roi_ms']:.2f} 毫秒，上滑名条 {result['animation']['roi_ms']:.2f} 毫秒，平均像素差 {result['mean_abs_diff']:.3f}。")
                final="截图测速结束"
                return
            if mode=="start":
                has_bg = bool(getattr(self._vision, "bench_bg", None)) and hasattr(self._vision, "clear_bench_bg")
                if has_bg and hasattr(w, "grab") and hasattr(self._vision, "scan"):
                    try:
                        img0 = w.grab()
                        s0 = self._vision.scan(img0, fast=True)
                        learned_idx = list(self._vision.bench_bg)
                        if learned_idx and all(s0.bench[idx] != 0 for idx in learned_idx):
                            saved_bg = dict(self._vision.bench_bg)
                            self._vision.clear_bench_bg(keep_manual=True)
                            s_raw = self._vision.scan(img0, fast=True)
                            if s_raw.bench.count(0) >= 3:
                                self.post(bench_bg_slots=[], calibration=self.calibration_state(),
                                          log="开跑自检：检测到已切换新地图，已自动清除旧地图地板底样并重新对齐。")
                            else:
                                self._vision.bench_bg.update(saved_bg)
                    except Exception:
                        pass
            self.post(status="运行中" if mode=="start" else "仅刷新一次", heal_count=0, diagnosis=None)
            ctl=Controller(w,self._vision,vision,cfg,self.post,operators=self.ops,items=self.items,
                           operator_meta=self.operator_meta,item_meta=self.item_meta,
                           temp_protected=set(self._temp_protected_slots),
                           carry_pending=dict(self._carry_pending))
            ctl.run(mode)
            final="自动买卖已结束" if mode=="start" else "单次刷新结束"
        except Exception as exc:
            reason=str(exc) or type(exc).__name__
            final="已暂停"
            self.post(log=reason)
        finally:
            if ctl:
                report=ctl.stats.report(reason)
            w=self.window
            self.window=None
            if w:
                try:
                    w.close()
                except Exception as exc:
                    self.post(log="释放设备时出现异常，"+str(exc))
            try:
                if ctl:
                    snap=ctl.book.snapshot()
                    cleared_locks=getattr(ctl,"_auto_cleared_locks",None)
                    if isinstance(cleared_locks,(set,list,tuple)) and cleared_locks:
                        self.unlock(sorted({int(x) for x in cleared_locks}),cfg)
                        cfg=settings(self.cfg)
                    self._paused_locks.update(snap['locks'])
                    cfg.update(snap)
                    if getattr(ctl,"_reconciled_slots",False) is True and isinstance(ctl.book.allowed,set):
                        cfg["slots"]=sorted(ctl.book.allowed)
                        snap=dict(snap,slots=cfg["slots"])
                    temp_added=getattr(ctl,"_temp_protected",None)
                    if isinstance(temp_added,set) and temp_added:
                        self._temp_protected_slots.update(int(x) for x in temp_added)
                    temp_restored=getattr(ctl,"_restored_temp_slots",None)
                    if isinstance(temp_restored,set) and temp_restored:
                        self._temp_protected_slots.difference_update(int(x) for x in temp_restored)
                    self._temp_protected_slots.difference_update(set(cfg["slots"]))
                    unconfirmed_sale = getattr(ctl, "_pending_sale", None)
                    unconfirmed_slot = int(unconfirmed_sale[0]) if isinstance(unconfirmed_sale, (list, tuple)) and unconfirmed_sale else None
                    pend = getattr(ctl.book, "pending", None)
                    if isinstance(pend, dict):
                        self._carry_pending = {
                            int(k): tuple(v) for k, v in pend.items()
                            if isinstance(v, (list, tuple)) and len(v) == 2 and int(k) != unconfirmed_slot
                        }
                    else:
                        self._carry_pending = {}
                    if unconfirmed_slot is not None:
                        # 已发送 X 但在确认结果前急停的格位绝不写入 _carry_pending，且转为临时保护格防重启二次误卖（P0-01）！
                        self._temp_protected_slots.add(unconfirmed_slot)
                    done_reserved = set(getattr(ctl.book, "reserved", ())) | set(getattr(ctl, "_completed_reserved", ()))
                    done_disabled = done_reserved | set(getattr(ctl, "_capped_disabled_ops", ()))
                    for row in cfg["targets"]:
                        if row['name'] in done_disabled or (cfg.get("earn_mode")!="focus" and row['name'] not in ctl.book.actions):
                            row['enabled']=False
                    for row in cfg["earn_targets"]:
                        if row['name'] in done_disabled:
                            row['enabled']=False
                    self.save(cfg)
                    heal_cnt = getattr(ctl, "_heal_count", 0)
                    heal_cnt = int(heal_cnt) if isinstance(heal_cnt, int) else 0
                    diag_info = getattr(ctl, "final_diagnosis", None)
                    if not isinstance(diag_info, dict):
                        diag_info = None
                    if reason and diag_info is None and hasattr(ctl, "diagnosis_snapshot"):
                        try:
                            snap_d = ctl.diagnosis_snapshot(reason, fatal=True)
                            if isinstance(snap_d, dict):
                                diag_info = snap_d
                        except Exception:
                            diag_info = None
                    self.post(**snap, heal_count=heal_cnt, diagnosis=diag_info, calibration=self.calibration_state())
                    report.update(snapshot=snap,needs_review=ctl.review or bool(ctl.book.pending or ctl.deferred_gifts),
                                  deferred_gifts=sorted(ctl.deferred_gifts), capture_band=ctl.band, size=ctl.size,
                                  roi_fallbacks=getattr(w,"roi_fallbacks",0),
                                  diagnosis=diag_info,
                                  pending_sales=ctl.book.pending, settings=requested, end_settings=cfg)
                    self.post(log=readable(report))
                    if report["needs_review"]:
                        self.post(log=f"最后一笔未完全核实。请先核对当前人员和格号，再按 {cfg['start_hotkey']}。不会自动重放。")
                    save_json(DIAG/("run_"+tag+".json"),report)
                    prune_generated_files(DIAG, "run_2*.json", keep=40)
                    if reason and ctl.last_image is not None:
                        write_image(DIAG/("last_"+tag+".png"),ctl.last_image)
                        prune_generated_files(DIAG, "last_2*.png", keep=40)
                        if ctl.before is not None:
                            write_image(DIAG/("before_"+tag+".png"),ctl.before)
                            prune_generated_files(DIAG, "before_2*.png", keep=40)
                with self._filelog_lock:
                    flushed = list(self._filelog)
                    self._filelog.clear()
                if flushed:
                    d=LOCAL/"logs"
                    d.mkdir(parents=True,exist_ok=True)
                    with (d/(tag+".log")).open("x",encoding="utf8") as out:
                        for ts,msg in flushed:
                            print(ts,msg,file=out)
                    prune_generated_files(d, "2*.log", keep=40)
            except Exception as exc:
                self.post(log="本次记录保存不完整，请核对磁盘空间和锁格。"+str(exc))
            with self.guard:
                self._busy=False
                self.post(status=final,busy=False,reason=reason)
