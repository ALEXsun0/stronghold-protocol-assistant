"""输入只在这一条执行路径上出现。任何没有核实的交易都不会被重放。"""
import inspect
import time
from dataclasses import replace
from .metrics import Metrics
from .rules import (Ledger, Pause, SELL, KEEP, STACK, COIN_GEAR, BEACON_GEAR, MIMIC_GEAR,
                    GEAR_BAR_CAP, format_elite, positions, equipment_excess, needs_balance, settings)

_GIFT_SOURCES = {"三选一", "赠送", "自动补入", "赠送清位"}
_UNKNOWN_GIFT = "未识别赠送干员"

_TIMINGS = {
    "fast": dict(
        tick=0.008,
        reuse_window=0.045,
        d_cooldown=0.29,
        post_settle_d=0.0,
        key_ms=22,
        choice_wait=0.24,
        sale_pre_wait=0.025,
        sale_post_detail=0.015,
        coin_wait=0.08,
        store_wait=0.10,
        gear_x_wait=0.10,
        beacon_wait=0.14,
        mimic_wait=0.14,
        restore_wait=0.14,
    ),
    "steady": dict(
        tick=0.016,
        reuse_window=0.007,
        d_cooldown=0.37,
        post_settle_d=0.045,
        key_ms=32,
        choice_wait=0.18,
        sale_pre_wait=0.05,
        sale_post_detail=0.03,
        coin_wait=0.25,
        store_wait=0.25,
        gear_x_wait=0.25,
        beacon_wait=0.28,
        mimic_wait=0.25,
        restore_wait=0.22,
    ),
}


class _DetailChanged(Pause):
    """星级复核时发生换人。卖出须停，信标可以安全放弃。"""


class _GearPrecheck(Pause):
    """尚未销毁或移动装备，允许在仍有空位时跳过本轮整理。"""


class Controller:
    def __init__(self, window, vision, geom, cfg, notify=None, clock=time.perf_counter,
                 sleep=time.sleep, mode="实机", operators=(), items=(), operator_meta=None,
                 item_meta=None, temp_protected=(), carry_pending=None):
        self.w, self.v, self.g = window, vision, geom
        self.mode = mode
        self.cfg = settings(cfg)
        self._speed = self.cfg.get("speed_mode", "fast")
        self._tm = _TIMINGS.get(self._speed, _TIMINGS["fast"])
        self.item_meta = dict(item_meta or {})
        self.book = Ledger(self.cfg, item_meta=self.item_meta)
        self.notify = notify or (lambda **x:None)
        self.clock, self.sleep = clock, sleep
        self.size = self.w.size()
        self.band = geom.band(self.size) if self.cfg["turbo"] else None
        self.probe=getattr(geom,"probe",None) if self.band else None
        self.names = set(operators) | set(self.book.actions) | set(self.book.active_beacon_targets())
        self.equip_names = set(items) | set(self.cfg["keep"]) | {COIN_GEAR, BEACON_GEAR, MIMIC_GEAR}
        self.operator_meta = dict(operator_meta or {})
        self.stats = Metrics(mode, clock)
        self.last_image = self.last_scene = self.before = None
        self.last_gear_scene = None
        self._pending_gear_removal = None
        self.gear_names = [""] * 5
        self.gear_elites = [False] * 5
        self._gear_dirty = False  # 普通买卖只检查新增格，装备操作才复查已知格。
        self.last_swire_slot = None
        self._warned_no_coin_target = False
        self.deferred_gifts=set()
        self.allow_empty=False
        self.last_grab_at=None
        self.last_d_at=None
        self.last_settled_at=None
        self.last_settled=None
        self.last_selection=None
        self.targets = self._active_scan_targets()
        self.active_trade = {}
        self.active_refresh = False
        self._saw_motion = False
        self._check_reserved_space = False
        self._upgraded_to_6 = not bool(self.cfg.get("auto_upgrade_6"))
        self._last_tier_check = -1e9
        self._known_upgrade_cost = None
        self._main_elites_sold = 0
        self._need_bond_check = False
        self._capped_bonds = set()
        self._caps_all_reached = False
        self._sell_bond_tick = 0
        has_vis_earner = self.book.earn_mode != "off" and any(n in self.book.earn_actions for n in ("黍", "逻各斯"))
        self._need_vision_check = bool(self.book.vision_warmup_active or has_vis_earner)
        self._next_warmup_check = 0
        self._vision_capped = False
        self.review = False
        self.retry = 0
        self._auto_cleared_locks = set()
        self._reconciled_slots = False
        self._need_post_choice_reconcile = False
        self._prior_temp_protected = {int(i) for i in (temp_protected or ()) if 1 <= int(i) <= 10}
        self._carry_pending = {int(k): tuple(v) for k, v in (carry_pending or {}).items()
                               if 1 <= int(k) <= 10 and isinstance(v, (list, tuple)) and len(v) == 2}
        self._strict_reward_slots = set()
        self._temp_protected = set()
        self._restored_temp_slots = set()
        self._last_detail_elite = None
        self._last_skip_hint_key = None
        self._stage = "启动自检"
        self._heal_count = 0
        self._heal_streak = 0
        self._max_heal_streak = 5
        self._skip_beacon = set()
        self._skip_gear = None
        self._made_progress = False
        self._heal_history = []
        self._pending_refresh_old = None
        self._pending_sale = None
        self._pending_buy = None
        self._gear_verify_retry = 0
        self._gear_live_retry = 0
        self._completed_reserved = set()
        self._capped_disabled_ops = set()
        keep_rows = (
            list(self.cfg.get("earn_targets", ()))
            if self.cfg.get("earn_mode") == "focus"
            else list(self.cfg.get("targets", ())) + (
                list(self.cfg.get("earn_targets", ()))
                if self.cfg.get("earn_mode") in ("mix", "auto")
                else []
            )
        )
        # 独立持久化本轮所有启用了「买战力留精锐(KEEP)」的干员，即使后续因远见999/盟约达标移出名单也绝不清尾误卖！
        self._keep_ops = {r["name"] for r in keep_rows if r.get("enabled") and r.get("action") == KEEP}
        self.final_diagnosis = None
        self._scan_skip_free = self._accepts_kw(getattr(vision, "scan", None), "skip_free_check")
        self._scan_watch = self._accepts_kw(getattr(vision, "scan", None), "watch_slots")
        self._empty_watch = self._accepts_kw(getattr(vision, "empty_shop", None), "watch_slots")

    @staticmethod
    def _accepts_kw(fn, name):
        if not callable(fn):
            return False
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        return name in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

    def _work_uncertain(self, s):
        """非工作格隔离：仅检查已勾选的工作格是否存在未认清（-1）。"""
        if not self.book.allowed:
            return -1 in s.bench
        return any(s.bench[i - 1] == -1 for i in self.book.allowed if 1 <= i <= len(s.bench))

    def _work_bench(self, s):
        """只提取已勾选工作格的占有状态，未勾选保护格的偶发特效抖动绝不触发误停。"""
        if not self.book.allowed:
            return s.bench
        return tuple(s.bench[i - 1] for i in sorted(self.book.allowed) if 1 <= i <= len(s.bench))

    def _should_manage_mimic(self):
        return bool(self.cfg.get("use_mimic_gear", True) and self.book.has_stack_targets())

    def _should_buy_gear(self):
        return bool(self.book.active_buy_gear())

    def _is_keep_operator(self, name):
        """判断干员是否处于任何保留精锐（KEEP）或已完成保留名单中，用于所有清尾/信标/卖出前统一防误卖拦截。"""
        return (
            name in self._keep_ops
            or KEEP in (
                self.book.actions.get(name),
                self.book.main_actions.get(name),
                self.book.earn_actions.get(name),
            )
            or name in self.book.reserved
            or name in self._completed_reserved
        )

    def _place_discovered(self, slot, name, source, *, hold_beacon=True):
        """按实景星级把新发现/赠送/补入干员安全入账：精锐直接锁格、未知星级转临时保护，绝不盲记为普通干员！"""
        has_el = callable(getattr(self.v, "detail_is_elite", None))
        if self._last_detail_elite is True:
            self.book.locked[slot] = name
            self.book.allowed.discard(slot)
            self._reconciled_slots = True
            self.log(f"{source}：检测到 {slot} 号格「{name}」为精锐，已自动锁格保护，不作普通登记。")
            return False
        if has_el and self._last_detail_elite is None:
            self.book.allowed.discard(slot)
            self._temp_protected.add(slot)
            self._reconciled_slots = True
            self.log(f"{source}：{slot} 号格「{name}」星级未确认，已保守转为临时保护格防误卖。")
            return False
        self.book.place(slot, name, source, hold_beacon=hold_beacon)
        return True

    def _active_scan_targets(self):
        names = list(self.book.actions)
        if self._should_manage_mimic() and MIMIC_GEAR not in names:
            names.append(MIMIC_GEAR)
        b_active = self.book.active_beacon_targets()
        if b_active:
            if BEACON_GEAR not in names:
                names.append(BEACON_GEAR)
            for n in b_active:
                if n not in names:
                    names.append(n)
        for n in sorted(self.book.active_buy_gear()):
            if n not in names:
                names.append(n)
        return tuple(names)

    def log(self, msg):
        self.stats.event("说明", text=msg)
        self.notify(log=msg)

    def grab(self, full=False, *, strip=None):
        # grab 本身会在截图前后校验前台和窗口位置。
        rect = strip if strip is not None else (None if full else self.band)
        t = self.clock()
        pic = self.w.grab(rect)
        # 读盟约、捡币等单独截图不能让上一次商店稳帧重新变成“刚截的”。
        self.last_settled = None
        self.last_grab_at=self.clock()
        self.stats.capture.append((self.last_grab_at-t)*1000)
        self.stats.sizes.append("上滑" if strip is not None else "全图" if rect is None else "商店")
        self.last_image = pic
        return pic

    def scan(self, image, fast=False, full=False, *, force_free=False):
        origin = (0,0) if full or self.band is None else self.band[:2]
        read_balance = (needs_balance(self.cfg) or self._should_manage_mimic() or self._should_buy_gear()) and not fast
        scan_kw = dict(origin=origin, size=self.size, targets=self.targets, fast=fast, balance=read_balance)
        if self._scan_watch:
            scan_kw["watch_slots"] = self.book.allowed
        if self._scan_skip_free and self.cfg.get("skip_free_check") and not force_free:
            scan_kw["skip_free_check"] = True
        started = self.clock()
        scene = self.v.scan(image, **scan_kw)
        self.stats.timings["fast_scan" if fast else "full_scan"].append((self.clock()-started)*1000)
        diag = getattr(self.v, "last_diag", None)
        if isinstance(diag, dict):
            if "free_ms" in diag:
                self.stats.timings["free_check"].append(diag["free_ms"])
            if diag.get("free_skipped"):
                self.stats.free_skipped += 1
        empty_ok = (
            self.v.empty_shop(scene, watch_slots=self.book.allowed)
            if self._empty_watch else self.v.empty_shop(scene)
        )
        if self.allow_empty and scene.enabled and not self._work_uncertain(scene) and empty_ok:
            scene=replace(scene,aligned=True)
        self.last_scene = scene
        self.w.check()
        return scene

    def read(self, fast=False, full=False):
        return self.scan(self.grab(full),fast,full)

    def show(self, scene):
        names=[]
        for i,seen in enumerate(scene.bench,1):
            if i in self.book.locked:
                name="锁 "+self.book.locked[i]
            elif i in self.book.pending:
                name="待卖 "+self.book.pending[i][0]
            else:
                name=self.book.held.get(i,{1:"有人",0:"空位",-1:"待核对"}.get(seen,"待核对"))
            names.append(name)
        equipment=[
            ("待识别" if v==-1 else "" if v==0
             else (format_elite(self.gear_names[i]) if self.gear_elites[i] and self.gear_names[i]
                   else self.gear_names[i] or "待核对"))
            for i,v in enumerate(scene.gear)
        ]
        self.notify(cards=list(scene.cards),bench=names,equipment=equipment,**self.book.snapshot())

    def wait(self, seconds):
        deadline=self.clock()+seconds
        while (left:=deadline-self.clock())>0:
            self.w.check()
            self.sleep(min(left,0.008))
        self.w.check()

    def tick(self, start, delay=None):
        if delay is None:
            delay = self._tm["tick"]
        left = delay-(self.clock()-start)
        if left>0:
            self.wait(left)

    @staticmethod
    def occupied(s):
        return getattr(s.signature,"active",tuple(bool(c) for c in s.cards))

    @staticmethod
    def normal(s):
        return s.kind=="shop" and s.enabled and s.aligned and "确认购买" not in s.cards

    @staticmethod
    def shop_settled(s):
        """商店已对齐落稳且无确认遮罩（允许余额耗尽导致刷新按钮变灰，仅用于买/卖后的落稳验收）。"""
        return s.kind=="shop" and s.aligned and "确认购买" not in s.cards

    def same(self, a, b):
        return (a.kind==b.kind and b.aligned and a.aligned and self._work_bench(a)==self._work_bench(b)
                and self.occupied(a)==self.occupied(b) and not self.v.changed(a,b)
                and self.v.motion(a,b)<1.0)

    def _full_refresh_landed(self, old, s):
        fn = getattr(self.v, "full_refresh_landed", None)
        return bool(callable(fn) and fn(old, s))

    def _choice_replaced(self, old, s):
        fn = getattr(self.v, "choice_replaced", None)
        if callable(fn):
            return bool(fn(old, s))
        return s.kind == "choice" and s.aligned and s.cards != old.cards

    def _free_ok(self, s):
        return bool(s.enabled and (s.free >= 0.90 or self.cfg.get("skip_free_check")))

    def _diagnose_startup_settle_fail(self, last_s):
        """old is None（非刷卡阶段）落稳失败时给出精确诊断，不再笼统误报「没能确认本轮换卡并停稳」。"""
        vdiag = dict(getattr(self.v, "last_diag", None) or {})
        fail_reason = str(vdiag.get("fail_reason") or "").strip()
        if fail_reason:
            return f"启动时未认清商店：{fail_reason}"
        if last_s is not None:
            if last_s.kind == "unknown":
                return "启动时未检测到已展开的游戏商店（请确认①游戏内 UI 缩放为 90%；②商店已展开且无桌宠浮窗遮挡；③非 16:9 请点「商店校位」）。"
            if self._work_uncertain(last_s):
                bad = [str(i) for i in sorted(self.book.allowed) if 1 <= i <= len(last_s.bench) and last_s.bench[i - 1] == -1]
                joined = "、".join(bad) if bad else "部分"
                return f"启动时工作格（第 {joined} 号格）未看清，请点「校位」微调对应备战格或移开鼠标。"
            sig = getattr(last_s, "signature", None)
            if sig is not None and hasattr(sig, "at_base") and not all(sig.at_base):
                bad_c = [str(i + 1) for i, ok in enumerate(sig.at_base) if not ok]
                return f"启动时第 {'、'.join(bad_c)} 槽卡片位置偏高/偏低未判定停稳，请点「商店校位」微调卡名上下。"
            if last_s.aligned:
                return f"商店画面持续闪烁/抖动未能停稳（可切换「稳健」档，或确认游戏无遮挡后再按 {self.cfg['start_hotkey']}）。"
        return "没能确认本轮换卡并停稳，已暂停。不会补按 D 或重复购买。"

    def settle(self, old=None, expect=None, timeout=1.6, *, quick_sale=False, no_motion_timeout=None, confirm_stuck_timeout=None):
        # 先看到当前轮退场或滑动，再允许判断两张不同时间采样的稳帧；
        # 若因联机延迟或截图节奏恰好漏捕极短（~83ms）的上滑窗，则要求新卡全部落稳且持续 >=45ms（避开单帧 16ms 预刷闪现）后安全确认。
        start_t=self.clock()
        end=start_t+timeout
        no_motion_end=(start_t+no_motion_timeout) if (old is not None and no_motion_timeout is not None) else None
        previous=None
        last_s=None
        saw_motion=old is None
        self._saw_motion=saw_motion
        seen_change=old is None
        predicted=False
        rising=old is None
        landed_since=None
        confirm_since=None
        unaligned_fast_hits=0
        last_full_probe_at=-1e9
        min_refresh_cards = max(4, sum(self.occupied(old))) if old is not None else 6
        # 上滑之前只截名条。若低位不清，回到常规范围继续观察，同样需要上滑或持续落稳证据。
        probe_end=start_t+.145
        while self.clock()<end:
            t=self.clock()
            if no_motion_end is not None and not saw_motion and landed_since is None and t>=no_motion_end:
                break
            if not rising and self.probe and t<probe_end:
                try:
                    img=self.grab(strip=self.probe.band(self.size))
                except ValueError:
                    self.probe = None
                    continue
                if self.probe.rising(img,old):
                    rising=saw_motion=True
                    self._saw_motion=True
                    self.stats.event("发现新卡上滑",region="名条")
                else:
                    self.tick(t)
                continue
            img=self.grab()
            s=self.scan(img,fast=True)
            # 1~3 本开局或三合一弹窗动画期间，fast=True 可能暂时漏判升级槽或 0 费标；未落稳时每隔 0.45s 补做 1 次完整识别解锁！
            if old is None and not s.aligned:
                unaligned_fast_hits += 1
                if unaligned_fast_hits >= 2 and (t - last_full_probe_at) >= 0.45:
                    last_full_probe_at = t
                    s_probe = self.scan(img, fast=False)
                    if s_probe.aligned:
                        s = s_probe
            else:
                unaligned_fast_hits = 0
            last_s = s
            if confirm_stuck_timeout is not None:
                if "确认购买" in s.cards:
                    if confirm_since is None:
                        confirm_since = t
                    elif t - confirm_since >= confirm_stuck_timeout:
                        raise Pause("游戏仍显示确认购买，未补点或卖出。")
                else:
                    confirm_since = None
            if old is not None:
                changed=self.v.changed(old,s)
                # 闪现一帧新卡也要禁止补按，但不能当作换卡完成。
                if changed:
                    self._saw_motion = True
                if not s.aligned and (changed or self.v.motion(old,s)>=1):
                    saw_motion=True
                    self._saw_motion=True
                if saw_motion and changed:
                    seen_change=True
                    if not rising and self.v.rising(s):
                        rising=True
                        landed_since=None
                        self.stats.event("发现新卡上滑")
                if saw_motion and not predicted and any(c and c in self.book.actions for c in s.cards):
                    self.stats.event("预识别", names=[c for c in s.cards if c in self.book.actions])
                    predicted=True
                enough_cards = sum(self.occupied(s)) >= min_refresh_cards
                if not rising:
                    if (s.aligned and self.normal(s) and enough_cards and changed
                            and self._full_refresh_landed(old, s)):
                        if previous is not None and self.same(previous, s) and landed_since is not None:
                            if t - landed_since >= 0.045:
                                rising = saw_motion = seen_change = True
                                self._saw_motion = True
                                self.stats.event("发现新卡落稳", fallback="landed")
                            else:
                                previous = s
                                self.tick(t)
                                continue
                        else:
                            landed_since = t
                            previous = s
                            self.tick(t)
                            continue
                    else:
                        landed_since = None
                if s.aligned and (not changed or not rising or not enough_cards or not self.normal(s)):
                    previous=None
                    self.tick(t)
                    continue
            if (saw_motion and seen_change and s.kind in ("shop","choice") and s.aligned
                and previous is not None and self.same(previous,s) and
                (expect is None or expect(s))):
                # 用刚落稳的同一张图完成正式识别，绝不使用预判结果直接输入。
                result=s if quick_sale and self.normal(s) else self.scan(img)
                if (result.kind==s.kind and result.aligned and
                    (expect is None or expect(result))):
                    self.last_settled=result
                    self.last_settled_at=self.clock()
                    return result
            previous=s
            self.tick(t)
        if old is None and expect is None and self._stage == "启动自检":
            raise Pause(self._diagnose_startup_settle_fail(last_s))
        raise Pause("没能确认本轮换卡并停稳，已暂停。不会补按 D 或重复购买。")

    def _wait_bench_clear(self, fresh, timeout=.35, *, require_free=True):
        # 刚买完干员落地瞬间的传送光晕可能持续 0.1~0.25s 导致备战格短暂 -1；短等光晕散去防误停。
        def _waiting(sc):
            return (sc.kind=="shop" and sc.enabled and self._work_uncertain(sc)
                    and (not require_free or self._free_ok(sc)))
        if not _waiting(fresh):
            return fresh
        end=self.clock()+timeout
        while self.clock()<end:
            t=self.clock()
            self.tick(t,.03)
            fresh=self.read(fast=True)
            if not _waiting(fresh):
                break
        return fresh

    def _stabilize_before_action(self, s, check_fn, *, attempts=3, require_free=False):
        """动手前遇 1 帧微抖、动画尾巴或 FREE 偶发闪烁时自动等稳复核（绝不发错键），最多重试 attempts 次。"""
        orig = s
        live = self._wait_bench_clear(self.read(fast=True), require_free=require_free)
        for idx in range(attempts):
            if self.same(s, live) and check_fn(orig, live):
                return s, live
            if idx + 1 >= attempts:
                break
            if require_free and live.kind == "shop" and live.enabled and not self._free_ok(live):
                self.wait(0.10)
                live = self._wait_bench_clear(self.read(fast=True), require_free=True)
                if self.same(s, live) and check_fn(orig, live):
                    return s, live
                if not self._free_ok(live):
                    break
            if "确认购买" in live.cards:
                break
            try:
                s = self.settle(timeout=0.9)
            except Pause as exc:
                if self._is_fatal_pause(exc):
                    raise
                break
            live = self._wait_bench_clear(self.read(fast=True), require_free=require_free)
        return s, None

    def _use_click_refresh(self):
        return (
            self.cfg.get("refresh_mode", "click") == "click"
            and hasattr(self.g, "refresh_button")
            and (self.mode == "实机" or getattr(self.w, "supports_click_refresh", False))
        )

    def _refresh_key(self):
        return str(self.cfg.get("refresh_key") or "D").strip().upper()

    def _sell_key(self):
        return str(self.cfg.get("sell_key") or "X").strip().upper()

    def _trigger_refresh(self, hold_ms=None):
        if self._use_click_refresh():
            self.w.click(*self.g.refresh_button(self.size), count=1)
            if hasattr(self.w, "park"):
                self.w.park()
        else:
            self.w.key(self._refresh_key(), hold_ms if hold_ms is not None else self._tm["key_ms"])

    def refresh(self, s):
        if self.active_refresh:
            raise Pause("上一轮刷新尚未结束。")
        if self.cfg["limit"] and self.stats.attempts>=self.cfg["limit"]:
            raise Pause("已达到本次刷新上限。")
        click_mode = self._use_click_refresh()
        act_label = "点击刷新按钮" if click_mode else "发送 D"
        if not (self.normal(s) and self._free_ok(s)):
            raise Pause(f"未确认免费刷新或按钮已变灰，没有{act_label}。")
        # 刚刚完成二帧核验且未经过其他耗时操作时，直接使用最新一帧的 FREE。
        reuse=(s is self.last_settled and s is self.last_scene and self.last_grab_at is not None
               and self.clock()-self.last_grab_at < self._tm["reuse_window"] and self.stats.pending_d is None)
        def _refresh_ok(orig, cur):
            return (self.normal(cur) and self._free_ok(cur)
                    and self._work_bench(cur)==self._work_bench(orig)
                    and self.occupied(cur)==self.occupied(orig)
                    and not self.v.changed(orig, cur))
        # 冷却期间只在等待后复核，等待前的截图不能用于点击。
        if self.mode=="实机":
            need=0.0
            if self.last_d_at is not None:
                need=max(need,self._tm["d_cooldown"]-(self.clock()-self.last_d_at))
            if self.last_settled_at is not None and self._tm["post_settle_d"]>0:
                need=max(need,self._tm["post_settle_d"]-(self.clock()-self.last_settled_at))
            if need>0:
                self.wait(need)
                reuse = False
        if reuse:
            fresh = s
        else:
            s, fresh = self._stabilize_before_action(s, _refresh_ok, attempts=3, require_free=True)
            if fresh is None:
                raise Pause(f"刷新前画面或 FREE 标记已变，没有{act_label}。")
        self.active_refresh=True
        self._pending_refresh_old=fresh
        self.allow_empty=False
        self.last_settled=None
        try:
            self._trigger_refresh()
        except Exception:
            self.stats.event("刷新输入中断")
            raise
        self.last_d_at=self.clock()
        self.stats.send_d()
        self.wait(.060)
        try:
            result=self.settle(
                old=fresh,
                timeout=1.3 if self.mode=="实机" else 1.6,
                no_motion_timeout=(0.45 if self._speed=="fast" else 0.55) if self.mode=="实机" else None,
            )
        except Pause as exc:
            if self._is_fatal_pause(exc):
                raise
            # 实机偶发游戏吞掉刷新输入：仅当零运动、FREE 仍在且卡面与备战区一字未变时安全补刷一次。
            if self.mode!="实机" or self._saw_motion:
                raise
            # 异常补刷必须现场读到 FREE，不能拿“跳过”当免费证据。
            now = self.scan(self.grab(), force_free=True)
            if not (self.normal(now) and now.free >= 0.90 and self.same(fresh, now)):
                raise
            self.log(
                "本次点击刷新未触发换卡且 FREE 仍在，安全补点一次刷新按钮。"
                if click_mode
                else "本次 D 未触发换卡且 FREE 仍在，安全补按一次 D。"
            )
            self._trigger_refresh(45)
            self.last_d_at=self.clock()
            self.stats.last_d=None
            self.stats.pending_d=self.stats.event("D释放")
            self.wait(.060)
            result=self.settle(old=now)
        min_cards = max(4, sum(self.occupied(fresh)))
        if not self.normal(result) or sum(self.occupied(result)) < min_cards or self._work_bench(fresh)!=self._work_bench(result):
            raise Pause("刷新结果异常，已停止。")
        self.stats.settled()
        self.active_refresh=False
        self._pending_refresh_old=None
        self._skip_beacon.clear()
        self._skip_gear = None
        self._made_progress=True
        return result

    def verify_card(self, s, i):
        self._verify_reason = ""
        started = self.clock()
        try:
            return self._check_live_card(s, i)
        finally:
            self.stats.timings["buy_check"].append((self.clock()-started)*1000)

    def _check_live_card(self, s, i):
        def reject(reason, *, flicker=False):
            if flicker and self.mode == "实机":
                self.wait(.12)
            self._verify_reason = reason
            self.stats.event("买前取消", slot=i+1, name=s.cards[i], reason=reason)
            return False

        img=self.grab(True)
        live=self.scan(img,fast=True,full=True)
        if s.kind=="choice":
            # 免费选卡过场等待后，入场强光会明显褪去；直接核对当下 live 稳定帧 + 原生单槽 OCR + 窄带同帧，避免无谓重扫丢 1.1s。
            if (live.kind!="choice" or not live.aligned or live.enabled!=s.enabled
                or self._work_bench(live)!=self._work_bench(s) or self.occupied(live)!=self.occupied(s)
                or "确认购买" in live.cards):
                return reject("免费招募画面或备战区已变化")
        elif not self.same(s,live) or live.enabled!=s.enabled or "确认购买" in live.cards:
            return reject("购买前商店或备战区已变化")
        elif self.v.price_changed(s,live,i):
            return reject("购买前卡价区已变化", flicker=True)
        elif needs_balance(self.cfg) and self.v.money_changed(s,live):
            return reject("购买前余额区已变化", flicker=True)
        if s.kind == "shop":
            if not live.enabled:
                raise Pause("卡价或商店按钮未能核实。")
            if s.prices[i] is None:
                # 与 rules.Ledger.candidates 对齐：余额清晰 ≥15 金（远超最高 6 金干员价）时安全放行，
                # 低余额下对当前新鲜画面再做一次单槽卡价补读，避免漏读卡价死卡不买。
                high_gold_safe = needs_balance(self.cfg) and s.money is not None and s.money >= 15
                if not high_gold_safe:
                    read_price_fn = getattr(self.v, "read_price", None)
                    p_retry = read_price_fn(img, i) if callable(read_price_fn) else None
                    if p_retry is None or (needs_balance(self.cfg) and s.money is not None and s.money < p_retry):
                        raise Pause("卡价或商店按钮未能核实。")
        if s.kind=="choice" and (s.prices[i]!=0 or i<3):
            raise Pause("不是可选的零费招募卡。")
        started = self.clock()
        seen = self.v.read_slot(img,i)
        self.stats.timings["slot_name"].append((self.clock()-started)*1000)
        if seen != s.cards[i]:
            return reject(f"单槽全名读到「{seen or '空白'}」")
        # OCR 花费的这段时间内也可能换卡，再以窄带确认同一帧内容。
        check=self.read(fast=True)
        if not self.same(live,check) or check.enabled!=live.enabled or "确认购买" in check.cards:
            return reject("读名期间商店或备战区已变化")
        if s.kind=="shop" and self.v.price_changed(live,check,i):
            return reject("读名期间卡价区已变化", flicker=True)
        if s.kind=="shop" and needs_balance(self.cfg) and self.v.money_changed(live,check):
            return reject("读名期间余额区已变化", flicker=True)
        self.before=img
        return True

    def _restore_shop(self, timeout=1.4, *, allow_choice=False, allow_disabled=False):
        if not hasattr(self.v, "shop_collapsed") or not hasattr(self.g, "shop_toggle"):
            return None
        pic = self.grab(True)
        if not self.v.shop_collapsed(pic):
            # 商店并未收起（右下角按钮为「收起」）：绝不能点击 shop_toggle，否则会把已展开的商店或三选一反向点收起！
            if self.v.detail(pic):
                self._dismiss_confirm()
                if self.mode == "实机":
                    self.wait(0.10)
            return None
        ready_ok = self.shop_settled if allow_disabled else self.normal
        def _restored_ok(a):
            if allow_choice and a.kind == "choice" and a.aligned and "确认购买" not in a.cards:
                return True
            return ready_ok(a) and not self._work_uncertain(a) and -1 not in a.gear
        for attempt in range(2):
            self.w.click(*self.g.shop_toggle(self.size))
            if hasattr(self.w, "park"):
                self.w.park()
            self.last_selection = None
            if self.mode == "实机":
                self.wait(self._tm["restore_wait"])
            step_to = min(0.65, timeout) if attempt == 0 else max(0.75, timeout - 0.65)
            try:
                return self.settle(expect=_restored_ok, timeout=step_to)
            except Pause as exc:
                if self._is_fatal_pause(exc):
                    raise
                if attempt == 0 and self.v.shop_collapsed(self.grab(True)):
                    continue
                raise

    def _pt(self, kind, slot):
        dx = int(getattr(self.v, "bench_dx", 0) or 0)
        if kind == "gear":
            gdx = getattr(self.v, "gear_dx", None)
            use_dx = dx if gdx is None else int(gdx)
            if use_dx:
                return self.g.point(self.size, kind, slot, dx=use_dx)
            return self.g.point(self.size, kind, slot)
        if dx and kind in ("bench", "bench_drag"):
            return self.g.point(self.size, kind, slot, dx=dx)
        return self.g.point(self.size, kind, slot)

    def _check_sale_name(self, seen, slot):
        if self._is_keep_operator(seen):
            raise Pause(f"{slot} 号格读到留精锐主力「{seen}」，已拦截防误卖！", fatal=True)
        if seen in self.equip_names:
            raise Pause(f"{slot} 号格出现装备详情，未按 X，防误卖。")

    def _reset_bench_panel(self, s, slot):
        """只在重新核实商店和工作格未变后，才允许再次点格。"""
        self._dismiss_confirm()
        self.last_selection = None
        if self.mode == "实机":
            self.wait(.10)
        if hasattr(self.g, "shop_toggle") and self.v.shop_collapsed(self.grab(True)):
            self._restore_shop(allow_disabled=True)
        pic = self.grab(True)
        live = self.scan(pic, fast=True, full=True)
        if (not self.shop_settled(live) or not self.same(s, live) or live.bench[slot-1] != 1
                or self.v.detail(pic) or (hasattr(self.g, "shop_toggle") and self.v.shop_collapsed(pic))):
            raise Pause(f"{slot} 号格旧详情未清或画面已变，未按 X，防误卖。")
        self.book.permit(slot)

    def _detail_elite_checked(self, pic, name, *, direct_slot=None):
        """等级未明才补帧。常规复核须同名，直卖逐帧检查面板与保留名单。"""
        result = self.v.detail_is_elite(pic)
        for _ in range(2):
            if result is not None:
                break
            self.wait(.04)
            pic = self.grab(True)
            if hasattr(self.v, "shop_collapsed") and not self.v.shop_collapsed(pic):
                raise Pause(f"复核「{name}」星级时面板关闭，未按 X，防误卖或误发。")
            seen = self.v.detail(pic)
            if direct_slot is not None:
                self._check_sale_name(seen, direct_slot)
            elif seen != name:
                raise _DetailChanged(f"复核「{name}」星级时详情已变化，已暂停防误卖或误发！", fatal=True)
            result = self.v.detail_is_elite(pic)
        return result

    def discover(self, kind, slot, allowed, s, *, allow_disabled=False, allow_unread=False):
        self._last_detail_elite = None
        has_collapse = callable(getattr(self.v, "shop_collapsed", None))
        bench_panel = kind == "bench" and has_collapse
        allow_unread = allow_unread and bench_panel and callable(getattr(self.v, "detail_is_elite", None))
        if kind=="bench":
            self.book.permit(slot)
        ready_ok = self.shop_settled if allow_disabled else self.normal
        if not ready_ok(s):
            raise Pause("弹窗期间无法安全查看格内详情，已暂停。")
        pic=self.grab(True)
        check=self.scan(pic,fast=True,full=True)
        for _ in range(2):
            if ready_ok(check) and self.same(s,check) and check.gear==s.gear:
                break
            gear_ok = (check.gear==s.gear or -1 in check.gear
                       or (kind=="gear" and 1<=slot<=len(check.gear) and check.gear[slot-1]==1))
            if (check.kind=="shop" and (allow_disabled or check.enabled) and gear_ok
                    and (self._work_uncertain(check) or self._work_bench(check)==self._work_bench(s))):
                s=self.settle(expect=lambda a:ready_ok(a) and not self._work_uncertain(a) and -1 not in a.gear)
                pic=self.grab(True)
                check=self.scan(pic,fast=True,full=True)
            else:
                break
        if not ready_ok(check) or not self.same(s,check) or check.gear!=s.gear:
            raise Pause("点开详情前格位已变化，已暂停。")
        old_name=self.v.detail(pic)
        if bench_panel and (old_name or (hasattr(self.g, "shop_toggle") and self.v.shop_collapsed(pic))):
            self._reset_bench_panel(s, slot)
            old_name = ""
        # 上一格详情仍开着时，先关闭并看清两次空白，避免同名装备沿用旧格的文字。
        last=self.last_selection
        if last and old_name and old_name==last[2]:
            prev_kind,prev_slot,_=last
            if prev_kind=="bench":
                self.book.permit(prev_slot)
            self.w.click(*self._pt(prev_kind, prev_slot - 1))
            until=self.clock()+.6
            blank=0
            while self.clock()<until:
                t=self.clock()
                pic=self.grab(True)
                check=self.scan(pic,fast=True,full=True)
                if not ready_ok(check) or not self.same(s,check) or s.gear!=check.gear:
                    raise Pause("关闭详情时发生变化，未卖出。")
                blank=blank+1 if not self.v.detail(pic) else 0
                if blank>=2:
                    old_name=""
                    break
                self.tick(t,.033)
            if old_name:
                raise Pause("上一格的详情没有关闭，暂停核对，未按 X。")
            self.last_selection=None
        pos=self._pt(kind, slot - 1)
        attempts = [pos, pos] if bench_panel else [pos]
        if kind=="gear" and hasattr(self.v,"shop_collapsed") and isinstance(pos[0],int):
            attempts.append((pos[0],max(1,pos[1]-round(42*self.size[1]/1004))))
        # 一次点查的全部补帧和重试共用保护证据，不能用后续空白抹掉曾读到的主力。
        protected_seen = None
        for attempt_idx, click_pos in enumerate(attempts):
            if attempt_idx and bench_panel:
                self._reset_bench_panel(s, slot)
            elif attempt_idx>0:
                restored=self._restore_shop(allow_disabled=allow_disabled)
                if restored is not None:
                    s=restored
                    old_name=""
            self.w.click(*click_pos)
            end=self.clock()+.85
            prior=""
            hit_operator=False
            open_count = 0
            while self.clock()<end:
                t=self.clock()
                img=self.grab(True)
                collapsed=self.v.shop_collapsed(img) if has_collapse else False
                if not has_collapse:
                    check=self.scan(img,fast=True,full=True)
                    if not ready_ok(check) or self._work_bench(s)!=self._work_bench(check) or s.gear!=check.gear:
                        raise Pause("查看详情时格位改变，未执行卖出。")
                name=self.v.detail(img)
                if allow_unread:
                    open_count = open_count + 1 if collapsed else 0
                    if collapsed and name in self.equip_names:
                        raise Pause(f"{slot} 号格出现装备详情，未按 X，防误卖。")
                    if collapsed and self._is_keep_operator(name):
                        protected_seen = name
                if name and name!=old_name and name==prior and (not has_collapse or collapsed):
                    if name in allowed:
                        if protected_seen and not self._is_keep_operator(name):
                            self._check_sale_name(protected_seen, slot)
                        self.last_selection=(kind,slot,name)
                        if kind == "bench" and callable(getattr(self.v, "detail_is_elite", None)):
                            self._last_detail_elite = self._detail_elite_checked(img, name)
                        else:
                            self._last_detail_elite = None
                        self.w.check()
                        return name
                    if kind=="gear" and name in self.names and attempt_idx+1<len(attempts):
                        hit_operator=True
                        break
                prior=name if (not has_collapse or collapsed) else ""
                self.tick(t,.033)
            if protected_seen:
                self._check_sale_name(protected_seen, slot)
            if allow_unread and open_count >= 2:
                # 只有新赠送或已有普通待卖记录的格位可以走匿名清位。
                pic = self.grab(True)
                if self.v.shop_collapsed(pic):
                    seen = self.v.detail(pic)
                    self._check_sale_name(seen, slot)
                    self._last_detail_elite = self._detail_elite_checked(pic, seen, direct_slot=slot)
                    self.w.check()
                    return ""
            if not hit_operator and not bench_panel:
                break
        raise Pause(f"第 {slot} 格详情没读清，未按 X。")

    def gifts(self, scene, slots):
        for slot in sorted(slots,reverse=True):
            self.book.permit(slot)
            name = self.discover("bench", slot, self.names, scene, allow_unread=True)
            if not name and self._last_detail_elite is False:
                self.book.place(slot, _UNKNOWN_GIFT, "赠送清位")
                self.log(f"赠送的 {slot} 号操作格已确认非精锐，名字未读清，排队卖出清位。")
                placed = False
            else:
                placed = self._place_discovered(slot, name or _UNKNOWN_GIFT, "赠送")
            if placed:
                if name=="诗怀雅":
                    self.last_swire_slot=slot
                self.log(f"获赠 {name}，落在干员 {slot} 号格。")
            restored=self._restore_shop()
            if restored is not None:
                scene=restored
            elif not placed and self.last_selection == ("bench", slot, name):
                self.w.click(*self._pt("bench", slot - 1))
                self.last_selection = None
            if not placed and self.last_selection == ("bench", slot, name):
                self.last_selection = None
        self.book.assert_valid(scene)
        return scene

    def buy(self, s, i):
        name=s.cards[i]
        choice=s.kind=="choice"
        if not choice and not self.normal(s):
            raise Pause("当前商店不允许购买。")
        dest=self.book.landing(s)
        fusion=self.book.count(name)==2
        if name in self.equip_names:
            raise Pause("商店中的装备不作为干员购买。")
        if not name or name=="确认购买":
            raise Pause("购买前没有看清卡片。")
        if choice:
            # 精锐合成弹出的免费三选一存在短暂过场输入锁，落地后略等再复核并双击，避免点击被吞。
            self.wait(self._tm["choice_wait"])
        if not self.verify_card(s,i):
            self.retry+=1
            self.log(f"买前第 {i+1} 槽「{name}」复核失败，{self._verify_reason}，取消点击并重扫。")
            if self.retry>=3:
                raise Pause("连续三次买前复核失败，未购买。")
            return self.settle()
        self.retry=0
        self.w.check()
        if choice:
            source = "三选一"
        elif name in self.book.actions:
            source = self.book.actions[name]
        elif name in self.book.active_beacon_targets():
            source = "信标发货"
        else:
            raise Pause(f"目标「{name}」不在当前生效名单中，未购买。")
        if fusion and self.book.actions.get(name) not in (STACK,KEEP):
            raise Pause("已有两只同名干员，请先指定精锐动作，避免误卖。")
        self.review=True
        tx=self.stats.attempt(name,source)
        self._pending_buy=(s, i, name, source, dest, tx) if (not choice and not fusion) else None
        # 免费三选一与普通商店一样，首次点击会弹出“确认购买”，必须双击完成招募。
        self.w.click(*self.g.point(self.size,"card",i),count=2)
        self.stats.clicked(tx)
        if hasattr(self.w,"park"):
            self.w.park()
        self.last_selection=None
        self.allow_empty=choice or sum(self.occupied(s))==1
        buy_started = self.clock()
        # 凑三连时先留足 1.15s 等待游戏播完合精锐动画并弹出免费三选一，避免在弹窗出现前过早判定「未弹出免费招募」；
        # 同时将三连/三选一的落稳超时分别放宽至 4.5s / 3.5s（流畅机仍毫秒即返，仅防止慢机/联机高延迟超时误停）。
        fusion_shop_grace = 1.15 if self.mode == "实机" else 0.0
        def arrived(a):
            if self._work_uncertain(a) or not self.v.changed(s,a):
                return False
            if fusion:
                if a.kind=="choice" and self._work_bench(a)!=self._work_bench(s) and "确认购买" not in a.cards:
                    return True
                if self.clock() - buy_started < fusion_shop_grace:
                    return False
                expected=list(self.occupied(s))
                expected[i]=False
                return (self.shop_settled(a) and self._work_bench(a)!=self._work_bench(s)
                        and self.occupied(a)==tuple(expected) and self.v.slot_changed(s,a,i))
            if a.kind=="choice":
                if "确认购买" in a.cards:
                    return False
                if choice:
                    return self._choice_replaced(s, a)
                return True
            if not self.shop_settled(a) or self._work_bench(a)==self._work_bench(s):
                return False
            if choice:
                return True
            expected=list(self.occupied(s))
            expected[i]=False
            return self.occupied(a)==tuple(expected) and self.v.slot_changed(s,a,i)
        buy_timeout = 4.5 if fusion else (3.5 if choice else 2.6)
        after=self.settle(
            expect=arrived,
            timeout=buy_timeout,
            quick_sale=source==SELL and not fusion,
            confirm_stuck_timeout=0.55 if self.mode=="实机" else 0.35,
        )
        self._pending_buy = None
        if "确认购买" in after.cards:
            raise Pause("游戏仍显示确认购买，未补点或卖出。")
        if not fusion and after.kind=="choice":
            if choice and self._work_bench(after)==self._work_bench(s):
                self.log(f"招募 {name} 触发场上精锐合成，继续处理连锁免费招募。")
                self.review=False
                self._made_progress=True
                self.show(after)
                return after
            raise Pause(f"买入 {name} 后意外触发精锐合成（场上或备战区存在未登记的 {name}），已安全暂停！请核对并重新一键盘点后再继续。")
        prior=positions(s.bench)
        now=positions(after.bench)
        added={k for k in (now - prior) if s.bench[k - 1] == 0}
        if fusion and after.kind=="shop":
            # 联机高延迟或慢机场景下，三连免费招募弹窗可能晚到 0.2~1.5s；判异常前短轮询新鲜全图，弹窗到位即无缝续跑！
            if self.mode == "实机":
                late_end = self.clock() + min(1.5, max(0.35, buy_timeout - (self.clock() - buy_started)))
                last_late = None
                while self.clock() < late_end:
                    t_late = self.clock()
                    late = self.scan(self.grab(True), full=True)
                    last_late = late
                    if late.kind == "choice" and late.aligned and "确认购买" not in late.cards and not self._work_uncertain(late):
                        after = late
                        now = positions(after.bench)
                        added = {k for k in (now - prior) if s.bench[k - 1] == 0}
                        last_late = None
                        break
                    self.tick(t_late, 0.08)
                if last_late is not None:
                    if not (last_late.kind == "shop" and last_late.aligned and not self._work_uncertain(last_late)):
                        raise Pause(f"买入 {name} 预期触发三连但轮询结束时画面未稳，已安全暂停核对。", fatal=True)
                    after = last_late
                    now = positions(after.bench)
                    added = {k for k in (now - prior) if s.bench[k - 1] == 0}
        if fusion and after.kind=="shop":
            # 预期凑三连但未弹出三选一且卡片正常落位：说明原登记的 2 格中至少有 1 格已是精锐（或非该干员），当场点查纠偏续跑！
            lost = ((prior - now) & self.book.allowed) | {k for k in (prior - now) if after.bench[k - 1] == 0}
            if lost or len(added) != 1:
                raise Pause(f"买入 {name} 预期触发三连但未弹出免费招募，且落点异常，已安全暂停核对。", fatal=True)
            new_slot = next(iter(added))
            self.book.permit(new_slot)
            existing_same = [k for k, v in sorted(self.book.held.items()) if v == name]
            reconciled = False
            for k in existing_same:
                if after.bench[k - 1] != 1:
                    self.book.held.pop(k, None)
                    reconciled = True
                    continue
                try:
                    seen_k = self.discover("bench", k, self.names, after)
                    is_el_k = self._last_detail_elite
                    restored_k = self._restore_shop()
                    if restored_k is not None:
                        after = restored_k
                    elif self.last_selection and self.last_selection[0] == "bench" and self.last_selection[1] == k:
                        self.w.click(*self._pt("bench", k - 1))
                        self.last_selection = None
                except Pause:
                    continue
                if is_el_k is True:
                    self.book.held.pop(k, None)
                    self.book.locked[k] = seen_k
                    self.book.allowed.discard(k)
                    self._reconciled_slots = True
                    reconciled = True
                    self._record_heal(
                        "买入干员", f"买入 {name} 未触发三连",
                        f"查实 {k} 号格已是精锐「{seen_k}」，已自动锁格保护并将新买普通「{name}」登记到 {new_slot} 号格",
                        ok=True,
                    )
                elif seen_k != name:
                    self.book.held.pop(k, None)
                    if is_el_k is False and self.book.can_register_normal(seen_k, after, self.gear_names):
                        self.book.held[k] = seen_k
                        action = "已按普通干员补登记"
                    else:
                        self.book.allowed.discard(k)
                        self._temp_protected.add(k)
                        action = "已转为临时保护格"
                    self._reconciled_slots = True
                    reconciled = True
                    self._record_heal(
                        "买入干员", f"买入 {name} 未触发三连",
                        f"查实 {k} 号格实际为「{seen_k}」，{action}并将新买「{name}」登记到 {new_slot} 号格",
                        ok=True,
                    )
            if not reconciled:
                raise Pause(f"买入 {name} 预期触发三连但未弹出免费招募，已安全暂停核对。", fatal=True)
            self.book.place(new_slot, name, source, hold_beacon=self.book.can_hold_beacon_op(after, self.gear_names))
            if name == "诗怀雅":
                self.last_swire_slot = new_slot
            if name in ("黍", "逻各斯") and name in self.book.earn_actions:
                self._need_vision_check = True
            tx["landed"] = self.stats.event("落地或合成", name=name, slot=new_slot)
            self.review = False
            self._made_progress = True
            self.show(after)
            return after
        if fusion:
            slot=self.book.merge(s,after,name,dest)
            if name=="诗怀雅":
                self.last_swire_slot=slot
            if self.book.actions[name]==KEEP:
                self.notify(disable=name,**self.book.snapshot())
            others=added-{slot}
            self.log(f"{name} 已合成精锐，位于 {slot} 号格，先处理免费招募。")
        else:
            lost = ((prior - now) & self.book.allowed) | {k for k in (prior - now) if after.bench[k - 1] == 0}
            if lost or not added:
                raise Pause("购买后原有干员发生异常变化。")
            slot=dest
            gray_reward = choice and self.shop_settled(after) and not after.enabled
            if dest not in added:
                # 招募或意外落点只在必要时点开详情。
                if len(added)!=1:
                    raise Pause("未能核对实际落点，请检查待部署区。")
                slot=next(iter(added))
                self.book.permit(slot)
                # 免费招募落点不符时仍须点查。余额耗尽只会禁用刷新，不影响同名复核。
                if self.discover("bench", slot, self.names, after, allow_disabled=gray_reward) != name:
                    raise Pause("出现了非预期干员，未按 X。")
                if gray_reward and self._last_detail_elite is not False:
                    raise Pause("招募落点异常且未确认普通干员，已拦截防误卖！", fatal=True)
                restored=self._restore_shop(allow_disabled=gray_reward)
                if restored is not None:
                    if self._work_bench(restored) != self._work_bench(after):
                        raise Pause("核对招募落点期间工作格已变化，未按 X。", fatal=True)
                    after=restored
            self.book.place(slot,name,source,hold_beacon=self.book.can_hold_beacon_op(after, self.gear_names))
            if gray_reward and slot != dest and slot in self.book.pending:
                self._strict_reward_slots.add(slot)
            if name=="诗怀雅":
                self.last_swire_slot=slot
            if name in ("黍", "逻各斯") and name in self.book.earn_actions:
                self._need_vision_check = True
            others=added-{slot}
            if source==SELL:
                self.active_trade[slot]=tx
            self.log(f"{'招募' if choice else '买入'} {name}，干员 {slot} 号格。")
        tx['landed']=self.stats.event("落地或合成",name=name,slot=slot)
        if others and after.kind=="shop":
            # 刚落地瞬间长武器挥动或传送特效（如歌蕾蒂娅）可能短时掠过邻格造成“假新增”，短等 0.22s 复核防误点空位。
            self.wait(.22)
            recheck=self.settle(expect=lambda a:self.shop_settled(a) and not self._work_uncertain(a))
            real_pos=positions(recheck.bench)
            others={extra for extra in others if extra in real_pos}
            after=recheck
        for extra in others:
            self.book.permit(extra)
        self.deferred_gifts.update(others)
        if after.kind=="shop":
            if not self.deferred_gifts <= positions(after.bench):
                raise Pause("赠送干员在招募期间换位，暂停核对。")
            if self.deferred_gifts:
                after=self.gifts(after,self.deferred_gifts)
                self.deferred_gifts.clear()
        self.review=False
        self._made_progress=True
        if source!=SELL:
            self.show(after)
        return after

    def _permit_sale(self, slot):
        self.book.permit(slot)
        if slot in self.book.holders or slot in self._temp_protected or slot in self.book.held:
            raise Pause(f"{slot} 号格有装备仓、保护或持有记录，已拦截防误卖！", fatal=True)

    def _sale_detail(self, s, slot, name, source):
        """先确认选中目标格，再区分同名常规卖出和有星级证据的操作格清位。"""
        panel = getattr(self.v, "shop_collapsed", None)
        has_elite = callable(getattr(self.v, "detail_is_elite", None))
        elite_sale = source == "待卖精锐"
        # 灰键下单独复核过的奖励即便卖出时刷新已恢复，也不能降级成匿名清位。
        strict_name = elite_sale or (source == "三选一" and slot in self._strict_reward_slots)
        short = any(name != other and name in other for other in self.names)
        reuse = self.last_selection == ("bench", slot, name)
        for attempt in range(2 if panel else 1):
            if attempt:
                self.log(f"{slot} 号格详情未稳定打开，收起后重新点选一次。")
                self._reset_bench_panel(s, slot)
                reuse = False
            elif panel:
                pre = self.grab(True)
                self.before = pre
                if reuse and not panel(pre):
                    reuse = False
                if not reuse and (self.v.detail(pre) or
                                  (hasattr(self.g, "shop_toggle") and panel(pre))):
                    self._reset_bench_panel(s, slot)
            if not reuse:
                self._permit_sale(slot)
                self.w.click(*self._pt("bench", slot - 1))
                self.wait(self._tm["sale_pre_wait"])

            # 无面板检测的离线环境仍严格拦截异名，不能启用直卖。
            matched = False
            if not panel:
                seen = self.v.detail(self.grab(True))
                self._check_sale_name(seen, slot)
                if seen and seen != name:
                    raise Pause(f"{slot} 号格详情为「{seen}」，预期「{name}」，已拦截防误卖！", fatal=True)
                matched = True
            else:
                end = self.clock() + .85
                open_since = same_since = None
                count = 0
                while self.clock() < end:
                    t = self.clock()
                    pic = self.grab(True)
                    opened = panel(pic)
                    seen = self.v.detail(pic) if opened else ""
                    self.stats.event("卖出验名", slot=slot, name=name, seen=seen, opened=opened)
                    if not opened:
                        open_since = same_since = None
                        count = 0
                    else:
                        self._check_sale_name(seen, slot)
                        if open_since is None:
                            open_since = t
                        count += 1
                        if seen != name:
                            same_since = None
                        elif same_since is None:
                            same_since = t
                        elif not short or t - same_since >= .20:
                            matched = True
                            break
                        # 0.25s 是普通卡的清位等待。严格验名时，姓名还在滑入就用足原有时间。
                        if (count >= 2 and t - open_since >= .25 and same_since is None
                                and not (strict_name and (not seen or seen in name))):
                            break
                    self.tick(t, .020 if self._speed == "fast" else .025)
                if count < 2 or (reuse and not matched):
                    continue
                if not matched and (not has_elite or strict_name):
                    raise Pause(f"{slot} 号格未连续确认「{name}」或缺少星级核验，已拦截防误卖！", fatal=True)

            if matched:
                self.wait(self._tm["sale_post_detail"])
            pic = self.grab(True)
            if panel and not panel(pic):
                continue
            seen = self.v.detail(pic)
            self.stats.event("卖出终检", slot=slot, name=name, seen=seen)
            self._check_sale_name(seen, slot)
            direct = bool(panel and (not matched or seen != name))
            if direct and reuse:
                continue
            if ((not panel and seen and seen != name)
                    or (direct and (strict_name or not has_elite))):
                raise Pause(f"{slot} 号格详情与「{name}」不符，已拦截防误卖！", fatal=True)
            if has_elite:
                cur_el = self._detail_elite_checked(pic, name, direct_slot=slot if direct else None)
                if cur_el is None:
                    # 外围提示仅可加强拦截，不能替代明确的等级证据。
                    hint = ""
                    if panel and callable(getattr(self.v, "elite_hints", None)):
                        hints = self._bench_hints(self.before)
                        if hints and len(hints) >= slot and hints[slot-1] == "elite":
                            hint = "且有精锐提示"
                    raise Pause(f"{slot} 号格星级未确认{hint}，已拦截防误卖！", fatal=True)
                if cur_el is not elite_sale:
                    why = "未确认待卖精锐" if elite_sale else "检测到意外精锐"
                    raise Pause(f"{slot} 号格{why}，已拦截防误卖！", fatal=True)
            if direct:
                self.log(f"{slot} 号操作格详情字未完全匹配（实见「{seen or '空白'}」，预期「{name}」），"
                         "已确认非精锐且未读到留精锐主力，直接卖出清位。")
            return direct
        raise Pause(f"{slot} 号格详情面板未稳定打开，未按 X，防误卖。")

    def sale(self,s,slot):
        self._permit_sale(slot)
        self.book.assert_valid(s)
        name,source=self.book.pending[slot]
        if self._is_keep_operator(name):
            raise Pause(f"「{name}」已设为买战力留精锐，已拦截卖出 {slot} 号格防误卖！", fatal=True)
        # 卖出备战格干员不点击任何商店卡，只需确认商店已展开稳帧、工作格未变且待卖格仍在场（允许花完最后一笔钱后刷新键暂灰）；
        # 绝不把三选一关闭后商店卡面渐显（occupied 补全）误判为待卖格异常而卡停。
        s, live = self._stabilize_before_action(
            s,
            lambda orig, cur: (self.shop_settled(cur) and self._work_bench(cur)==self._work_bench(orig)
                               and cur.bench[slot-1]==1),
            attempts=3,
        )
        if live is None:
            raise Pause("卖出前场景或待卖位置发生变化，已暂停。")
        self.before = self.last_image
        direct = self._sale_detail(s, slot, name, source)
        self._permit_sale(slot)
        self.w.check()
        self.review = True
        # 必须在调用 w.key(X) 之前先行登记 _pending_sale，防止 X 刚按下/松开但 w.key 返回前按 F9 绕过跨轮冻结（P0-01）！
        self._pending_sale=(slot, name, source)
        self.w.key(self._sell_key(),self._tm["key_ms"])
        stamp=self.stats.event("X释放",slot=slot,name=name)
        if hasattr(self.w,"park"):
            self.w.park()
        self.last_selection=None
        if slot in self.active_trade:
            self.active_trade[slot]["x"]=stamp
        previous=positions(s.bench) & self.book.allowed
        full_board=not any(v==0 for v in s.bench)
        # 若空位被暂存干员瞬间补上，不再按 X，改为打开该格核对。
        until=self.clock()+.72
        after=self.settle(expect=lambda a:self.shop_settled(a) and self.occupied(a)==self.occupied(s)
                          and not self._work_uncertain(a) and (a.bench[slot-1]==0 or
                          (s.pending is True and a.pending is False) or self.clock()>=until), timeout=1.8)
        now=positions(after.bench) & self.book.allowed
        # 满仓时不能用两帧空位断定没有暂存，额外观察可能延迟落地的赠品。
        if slot not in now and (s.pending is True or full_board):
            end=self.clock()+.42
            while self.clock()<end:
                t=self.clock()
                fresh=self.read(fast=True)
                if self._work_bench(fresh)!=self._work_bench(after) or not self.shop_settled(fresh):
                    after=self.settle()
                    if not self.shop_settled(after):
                        raise Pause("暂存补入后商店状态变化，暂停。")
                    now=positions(after.bench) & self.book.allowed
                    break
                self.tick(t)
        if (previous-now)-{slot}:
            raise Pause("其他干员格发生变化，卖出结果待核对。")
        newcomer=None
        if slot in now:
            # 直卖时原姓名不可靠，不能靠异名推断 X 已生效并再次排卖。
            if not direct:
                newcomer = self.discover("bench", slot, self.names, after)
            if direct or newcomer == name:
                self.book.pending.pop(slot, None)
                self.active_trade.pop(slot, None)
                self._pending_sale = None
                self.book.allowed.discard(slot)
                self._temp_protected.add(slot)
                self._reconciled_slots = True
                reason = "直卖后同格仍有人" if direct else "同格仍是同名干员"
                raise Pause(f"{reason}，无法确认前一笔，不再按 X。", fatal=True)
        del self.book.pending[slot]
        self._strict_reward_slots.discard(slot)
        tx=self.active_trade.pop(slot,None)
        stamp=self.stats.event("确认卖出",slot=slot,name=name)
        if tx is not None:
            tx["sold"]=stamp
        self.log(f"已卖出 {name}，原在 {slot} 号格。")
        self._record_sale_progress(name, source)
        # 确认卖出并完成计次后立即清除待确认卖出交易，绝不允许后续捡币等阶段异常触发分支 3 重复计次！
        self._pending_sale = None
        if newcomer:
            if self._place_discovered(slot, newcomer, "自动补入"):
                if newcomer=="诗怀雅":
                    self.last_swire_slot=slot
            restored=self._restore_shop()
            if restored is not None:
                after=restored
        if now-previous:
            after=self.gifts(after,now-previous)
        if s.pending and not newcomer and not now-previous and after.pending:
            raise Pause("有暂存干员等待自动补入，暂不继续买卖。")
        if self.cfg["collect"] and self.collect(after):
            after=self.settle()
        self.review=False
        self._pending_sale=None
        self._made_progress=True
        if tx is not None:
            tx["done"]=self.stats.event("倒转完成",name=name)
        self.show(after)
        return after

    def collect(self,scene):
        pic=self.grab(True)
        found=self.v.coin_points(pic)
        if not found and not self.cfg["skip_coins"]:
            raise Pause("未确认地面金币，请核对金币模板或设置。")
        w,h=self.size
        for x,y in found:
            if not (0<x<w and 0<y<.70*h):
                raise Pause("金币位置越界，取消拖动。")
            self.w.drag(int(x),int(y),round(w*.625),round(h*.575))
            self.stats.coin_count+=1
            return True
        return False

    def _should_manage_coins(self, s):
        if not self.cfg["use_coin_gear"]:
            return False
        if COIN_GEAR in self.gear_names or COIN_GEAR in s.equipment:
            return True
        if "诗怀雅" in self.book.actions or self.last_swire_slot is not None:
            return True
        if "诗怀雅" in self.book.held.values() or any(v[0] == "诗怀雅" for v in self.book.pending.values()):
            return True
        return False

    def _coin_target(self, s):
        present = positions(s.bench)
        pending = {k: v[0] for k, v in self.book.pending.items()
                   if k in present and k in self.book.allowed and k not in self.book.locked}
        held = {k: v for k, v in self.book.held.items()
                if k in present and k in self.book.allowed and k not in self.book.locked}
        controlled = {**held, **pending}
        if self.last_swire_slot in controlled and controlled[self.last_swire_slot] == "诗怀雅":
            return self.last_swire_slot
        for pool in (pending, held):
            swire = [k for k, v in pool.items() if v == "诗怀雅"]
            if swire:
                return max(swire)
        for pool in (pending, held):
            if pool:
                return max(pool)
        return None

    def _drag_gear_to_bench(self, s, gear_idx, target_slot, *, pause_msg, wait_key, expect_factory,
                            timeout=2.2, allow_depleted=False):
        """统一执行拖装备到备战干员前的微抖复核、拖动、归位鼠标与落稳确认。"""
        def same_item(orig, cur):
            # 学到图标后，原先空白的识别结果会变成刚核实的名称。
            seen = cur.equipment[gear_idx]
            if seen in self.equip_names:
                return seen == self.gear_names[gear_idx]
            return not self.v.gear_changed(orig, cur, gear_idx)

        s, live = self._stabilize_before_action(
            s,
            lambda orig, cur: ((self.normal(cur) or (allow_depleted and self.shop_settled(cur)
                                                     and not cur.pending))
                               and cur.gear[gear_idx] == 1 and cur.gear == orig.gear
                               and same_item(orig, cur)
                               and self._work_bench(cur) == self._work_bench(orig)
                               and cur.bench[target_slot - 1] == 1),
            attempts=3,
        )
        if live is None:
            raise Pause(pause_msg)
        self.review = True
        src = self._pt("gear", gear_idx)
        dst = self._pt("bench_drag", target_slot - 1)
        self.w.drag(*src, *dst)
        if hasattr(self.w, "park"):
            self.w.park()
        self.last_selection = None
        if self.mode == "实机":
            self.wait(self._tm[wait_key])
        result = self.settle(expect=expect_factory(s), timeout=timeout)
        return s, result

    def _gear_removal_map(self, before, result, slot):
        """只接受原格清空，或左侧连续装备各向右补一格。"""
        if before.gear[slot] != 1 or -1 in before.gear or -1 in result.gear:
            return None
        remaining = [i for i, used in enumerate(before.gear) if used == 1 and i != slot]
        occupied = [i for i, used in enumerate(result.gear) if used == 1]
        if len(remaining) != len(occupied):
            return None
        mapping = list(zip(remaining, occupied))
        for i, j in mapping:
            if i != j and (j != i + 1 or j > slot or not before.gear[j]):
                return None
            known = self.gear_names[i] or before.equipment[i]
            if known and result.equipment[j] in self.equip_names and result.equipment[j] != known:
                return None
        return mapping

    def _gear_removed(self, before, result, slot):
        """消耗装备后同步空格和顺序右移，名称与精锐标记一起移动。"""
        mapping = self._gear_removal_map(before, result, slot)
        if result.kind == "choice" and mapping is None:
            # 招募弹窗可能挡住装备。保留其余格的精锐标记，回到商店再核对右移。
            self._pending_gear_removal = (before, slot)
            self.gear_names[slot] = ""
            self.gear_elites[slot] = False
        elif mapping is not None:
            names, elites = self.gear_names[:], self.gear_elites[:]
            self.gear_names[:] = [""] * 5
            self.gear_elites[:] = [False] * 5
            for i, j in mapping:
                self.gear_names[j], self.gear_elites[j] = names[i], elites[i]
        else:
            # 同格补位或数量异常时不猜平移，按操作前后差异复核。
            if any(elite for i, elite in enumerate(self.gear_elites) if i != slot):
                raise Pause("装备移动后无法核实精锐装备位置，已暂停防误操作。", fatal=True)
            for i in range(5):
                if i == slot or not result.gear[i] or self.v.gear_changed(before, result, i):
                    self.gear_names[i] = ""
                    self.gear_elites[i] = False
        self.last_gear_scene = result
        self._gear_dirty = True

    def _use_coin_gear(self, s, i, target_slot, *, need_restore=True):
        if need_restore:
            restored = self._restore_shop()
            if restored is not None:
                s = restored
        s, result = self._drag_gear_to_bench(
            s, i, target_slot,
            pause_msg="使用盟约之币前画面有变，已暂停。",
            wait_key="coin_wait",
            expect_factory=lambda s_live: lambda a: (
                self.normal(a) and self._work_bench(a) == self._work_bench(s_live) and -1 not in a.gear
                and (self._gear_removal_map(s_live, a, i) is not None
                     or (a.gear == s_live.gear and (self.v.gear_changed(s_live, a, i)
                                                    or self.v.money_changed(s_live, a))))
            ),
            timeout=2.2,
        )
        self.log(f"已将装备 {i+1} 号格的{COIN_GEAR}拖给 {target_slot} 号格干员使用。")
        self.stats.event("使用金币装备", slot=i+1, target=target_slot, name=COIN_GEAR)
        self.review = False
        self._gear_removed(s, result, i)
        self._made_progress = True
        self.show(result)
        return result

    def _should_store_gear(self, s):
        if self.book.next_gear_holder(s) is None:
            return False
        return any(
            self.book.should_store_gear_item(name, is_elite=True)
            or self.book.should_store_gear_item(name, is_elite=False)
            for name in self.cfg["keep"]
        )

    def _store_gear(self, s, i, name, holder_slot, *, need_restore=True):
        is_elite = bool(self.gear_elites[i])
        label = format_elite(name) if is_elite else name
        if need_restore:
            restored = self._restore_shop()
            if restored is not None:
                s = restored
        def _store_expect(s_live):
            bounce_at = self.clock() + (0.70 if self._speed == "fast" and self.mode == "实机"
                                        else 0.85 if self.mode == "实机" else 0.12)
            return lambda a: (
                self.normal(a) and self._work_bench(a) == self._work_bench(s_live) and -1 not in a.gear
                and (self._gear_removal_map(s_live, a, i) is not None
                     or (a.gear == s_live.gear and (self.v.gear_changed(s_live, a, i)
                                                    or self.clock() >= bounce_at)))
            )
        try:
            s, result = self._drag_gear_to_bench(
                s, i, holder_slot,
                pause_msg=f"将 {label} 存入装备仓前画面有变，已暂停。",
                wait_key="store_wait",
                expect_factory=_store_expect,
                timeout=1.1 if self.mode == "实机" else 2.2,
            )
        except Pause as exc:
            if self._is_fatal_pause(exc):
                raise
            # 实机机制：把第 3 件装备拖给已满 2/2 的装备仓干员时，游戏不会把装备弹回，而是收起商店弹出「销毁并替换」弹窗！
            # 此时绝不点红色替换键，直接点右下角「展开」安全取消弹窗、把该仓标满 2/2 并立刻改试下一个装备仓！
            if (self.review and hasattr(self.v, "shop_collapsed") and hasattr(self.g, "shop_toggle")
                    and self.v.shop_collapsed(self.grab(True))):
                restored = self._restore_shop()
                if restored is not None and self.normal(restored):
                    self.review = False
                    self.book.mark_holder_full(holder_slot)
                    self.log(f"装备仓 {holder_slot} 号格已满（游戏弹出替换窗，已安全取消未替换），已自动标记 2/2 并改试下一格。")
                    self.stats.event("装备仓已满", slot=i+1, target=holder_slot, name=label, via="replace_modal")
                    self.last_gear_scene = restored
                    self._gear_dirty = False
                    self._made_progress = True
                    self.show(restored)
                    return restored
            raise
        moved = (self._gear_removal_map(s, result, i) is not None or self.v.gear_changed(s, result, i))
        self.review = False
        if moved:
            count = self.book.record_stored_gear(holder_slot, name, is_elite=is_elite)
            self.log(f"已将装备 {i+1} 号格的 {label} 存入 {holder_slot} 号格装备仓（{count}/2）。")
            self.stats.event("存入装备", slot=i+1, target=holder_slot, name=label, count=count)
            self._gear_removed(s, result, i)
            self._made_progress = True
        else:
            self.book.mark_holder_full(holder_slot)
            self.log(f"装备仓 {holder_slot} 号格已满（未能收下 {label}），已自动标记 2/2 并改试下一格。")
            self.stats.event("装备仓已满", slot=i+1, target=holder_slot, name=label)
            self.last_gear_scene = result
            self._gear_dirty = False
            self._made_progress = True
        self.show(result)
        return result

    def _resume_shop(self, s):
        restored = self._restore_shop()
        self.last_selection = None
        if restored is not None:
            return restored
        self.w.check()
        if hasattr(self.v, "shop_collapsed"):
            pic = self.grab(True)
            if self.v.shop_collapsed(pic) or self.v.detail(pic):
                raise Pause("尚未恢复商店，等待重新核实。")
            return self.scan(pic, full=True)
        return s

    def _inspect_gear(self, slot, s):
        try:
            return self.discover("gear", slot, self.equip_names, s)
        except Pause as exc:
            if self._is_fatal_pause(exc):
                raise
            raise _GearPrecheck(str(exc)) from exc

    def equipment(self, s):
        # 同一商店不反复点开失败的装备栏。刷新或格位变化后再盘点。
        if self._skip_gear == s.gear:
            return s
        self._skip_gear = None
        try:
            return self._equipment(s)
        except _GearPrecheck as exc:
            if (self.review or self._is_fatal_pause(exc) or self._pending_gear_removal
                    or not self.normal(s) or 0 not in s.gear):
                raise
            clean = self._resume_shop(s)
            if not self.normal(clean) or 0 not in clean.gear:
                raise
            self._skip_gear = clean.gear
            self._gear_dirty = True
            self.log(f"{exc} 装备栏仍有空位，跳过本次整理，继续主刷卡。")
            return clean

    def _equipment(self, s):
        manage_coins = self._should_manage_coins(s)
        store_gear = self._should_store_gear(s)
        manage_beacon = bool(self.book.active_beacon_targets())
        manage_mimic = self._should_manage_mimic()
        manage_buy_gear = self._should_buy_gear()
        if not self._pending_gear_removal and not self.cfg["clear_gear"] and not manage_coins and not store_gear and not manage_beacon and not manage_mimic and not manage_buy_gear:
            return s
        if not self.normal(s):
            raise _GearPrecheck("装备格没看清，未卖出装备。")
        if -1 in s.gear:
            # 买诗怀雅或合精锐瞬间，盟约之币合成动画可能短时遮挡角标，短等落稳。
            wait_end = self.clock() + .65
            while self.clock() < wait_end:
                t = self.clock()
                fresh = self.read(fast=True)
                if self.normal(fresh) and -1 not in fresh.gear:
                    s = self.read(fast=False)
                    break
                self.tick(t, .03)
            if not self.normal(s) or -1 in s.gear:
                raise _GearPrecheck("装备格没看清，未卖出装备。")
        if self._pending_gear_removal:
            before, slot = self._pending_gear_removal
            self._gear_removed(before, s, slot)
            self._pending_gear_removal = None
        old = self.last_gear_scene
        for i in range(5):
            if not s.gear[i]:
                self.gear_names[i] = ""
                self.gear_elites[i] = False
            elif s.equipment[i] in self.equip_names:
                if self.gear_names[i] != s.equipment[i]:
                    self.gear_elites[i] = False
                self.gear_names[i] = s.equipment[i]
        skip_names = tuple(x for x in (
            COIN_GEAR if self.cfg["use_coin_gear"] else "",
            BEACON_GEAR if self.book.beacon_enabled else "",
            MIMIC_GEAR if manage_mimic else "",
        ) if x)
        # 1) 快路径：装备从右到左填满，先从右往左处理已免点直认或已确认未变的盟约之币。
        if manage_coins:
            for i in range(4, -1, -1):
                if not s.gear[i]:
                    continue
                direct_coin = (s.equipment[i] == COIN_GEAR)
                known_coin = (self.gear_names[i] == COIN_GEAR and old is not None
                              and old.gear[i] == 1
                              and not (self._gear_dirty and self.v.gear_changed(old, s, i)))
                if direct_coin or known_coin:
                    target_slot = self._coin_target(s)
                    if target_slot is not None:
                        self._warned_no_coin_target = False
                        if direct_coin:
                            self.log(f"免点直认装备 {i+1} 号格为 {COIN_GEAR}，直接拖动使用。")
                        return self._use_coin_gear(s, i, target_slot, need_restore=False)
                    if not self._warned_no_coin_target:
                        self.log(f"备战区暂无可接收{COIN_GEAR}的可控干员，暂保留{COIN_GEAR}不销毁。")
                        self._warned_no_coin_target = True
        # 1.5) 快路径：已免点直认或已认清且未变化的想留装备，若未达保留总件数且装备仓仍有空槽则直接拖去存放。
        stored_counts = self.book.stored_gear_counts()
        if store_gear:
            for i in range(4, -1, -1):
                name = self.gear_names[i]
                if not (s.gear[i] and self.book.should_store_gear_item(name, is_elite=self.gear_elites[i])):
                    continue
                direct_keep = (s.equipment[i] == name)
                known_keep = (old is not None and old.gear[i] == 1
                              and not (self._gear_dirty and self.v.gear_changed(old, s, i)))
                if direct_keep or known_keep:
                    holder_slot = self.book.next_gear_holder(s)
                    if holder_slot is not None:
                        return self._store_gear(s, i, name, holder_slot, need_restore=False)
        changed = [i for i in range(4, -1, -1)
                   if s.gear[i] and s.equipment[i] not in self.equip_names
                   and (old is None or old.gear[i] != s.gear[i] or not self.gear_names[i]
                        or (self._gear_dirty and self.v.gear_changed(old, s, i)))]
        for i in changed:
            self.gear_names[i] = ""
            self.gear_elites[i] = False
        excess = (equipment_excess(self.gear_names, self.cfg["keep"], skip=skip_names,
                                   stored_counts=stored_counts, bar_limit=GEAR_BAR_CAP,
                                   elites=self.gear_elites)
                  if self.cfg["clear_gear"] else None)
        if not changed and not excess:
            self.last_gear_scene = s
            self._gear_dirty = False
            return s
        immediate_slot = None
        if changed:
            self.last_selection = None
            for i in changed:
                if self.last_selection is not None:
                    restored = self._restore_shop()
                    if restored is not None:
                        s = restored
                if s.equipment[i] in self.equip_names:
                    self.gear_names[i] = s.equipment[i]
                    continue
                name = self._inspect_gear(i + 1, s)
                self.gear_names[i] = name
                self.log(f"装备 {i+1} 号格为 {name}。")
                self.notify(equipment=list(self.gear_names))
                if name == BEACON_GEAR:
                    if hasattr(self.v, "learn_gear") and self.v.learn_gear(s, i, BEACON_GEAR):
                        self.log(f"已记住{BEACON_GEAR}图标，后续将免点直认。")
                elif name == MIMIC_GEAR:
                    if hasattr(self.v, "learn_gear") and self.v.learn_gear(s, i, MIMIC_GEAR):
                        self.log(f"已记住{MIMIC_GEAR}图标，后续将免点直认。")
                elif name == COIN_GEAR:
                    if hasattr(self.v, "learn_gear") and self.v.learn_gear(s, i, COIN_GEAR):
                        self.log(f"已记住{COIN_GEAR}图标，后续将免点直接拖动。")
                    if manage_coins:
                        target_slot = self._coin_target(s)
                        if target_slot is not None:
                            self._warned_no_coin_target = False
                            return self._use_coin_gear(s, i, target_slot, need_restore=True)
                        if not self._warned_no_coin_target:
                            self.log(f"备战区暂无可接收{COIN_GEAR}的可控干员，暂保留{COIN_GEAR}不销毁。")
                            self._warned_no_coin_target = True
                elif (self.book.should_store_gear_item(name, is_elite=self.gear_elites[i])
                      and self.book.next_gear_holder(s) is not None):
                    return self._store_gear(s, i, name, self.book.next_gear_holder(s), need_restore=True)
                elif self.cfg["clear_gear"] and name not in skip_names and not self.gear_elites[i]:
                    bar_non_skip = sum(1 for gn in self.gear_names if gn and gn not in skip_names)
                    if (stored_counts.get(name, 0) + self.gear_names.count(name) > self.cfg["keep"].get(name, 0)
                            or bar_non_skip > GEAR_BAR_CAP):
                        # 明确不保留、含装备仓已超总保留件数、或装备栏已满 4 件防卡死线，详情已打开，立刻就地按 X 销毁。
                        immediate_slot = i + 1
                        break
            else:
                self.last_gear_scene = s
                self._gear_dirty = False
                self.notify(equipment=[
                    format_elite(gn) if self.gear_elites[k] and gn else gn
                    for k, gn in enumerate(self.gear_names)
                ])
        slot = immediate_slot or (equipment_excess(self.gear_names, self.cfg["keep"], skip=skip_names,
                                                   stored_counts=stored_counts, bar_limit=GEAR_BAR_CAP,
                                                   elites=self.gear_elites)
                                  if self.cfg["clear_gear"] else None)
        if not slot:
            restored = self._restore_shop()
            return restored if restored is not None else s
        i = slot - 1
        name = self.gear_names[i]
        if self.last_selection != ("gear", slot, name):
            restored = self._restore_shop()
            if restored is not None:
                s = restored
            s, live = self._stabilize_before_action(
                s,
                lambda orig, cur: (self.normal(cur) and cur.gear == orig.gear
                                   and self._work_bench(cur) == self._work_bench(orig)),
                attempts=3,
            )
            if live is None:
                raise _GearPrecheck("装备栏正在变化，未操作。")
            selected = self._inspect_gear(slot, s)
            if selected != name:
                raise _GearPrecheck("装备复核名称不符，未卖出。")
        if hasattr(self.v, "shop_collapsed"):
            for delay in (0, .03):
                if delay:
                    self.wait(delay)
                pic = self.grab(True)
                if not self.v.shop_collapsed(pic) or self.v.detail(pic) != name:
                    raise _GearPrecheck("卖装备前详情已变化，未按 X。")
        else:
            check = self.read(fast=True)
            if (not self.normal(check) or not self.same(s, check) or check.gear != s.gear
                    or any(self.v.gear_changed(s, check, j) for j in range(5))):
                raise _GearPrecheck("卖装备前画面有变，未按 X。")
        self.review = True
        self.w.key(self._sell_key(), self._tm["key_ms"])
        if hasattr(self.w, "park"):
            self.w.park()
        self.last_selection = None
        if self.mode == "实机":
            self.wait(self._tm["gear_x_wait"])
        result = self.settle(
            expect=lambda a: (self.normal(a) and self._work_bench(a) == self._work_bench(s) and -1 not in a.gear
                              and (self._gear_removal_map(s, a, i) is not None
                                   or (a.gear == s.gear and self.v.gear_changed(s, a, i)))))
        self.log(f"装备 {name} 销毁 1 件，重新核对余量。")
        self.stats.event("卖出装备", slot=slot, name=name)
        self.review = False
        self._gear_removed(s, result, i)
        self._made_progress = True
        return result

    def _purchase_gear_card(self, s, slot, expected_name, *, mismatch_msg, expect_fn, check_money=False, timeout=2.2):
        """统一执行商店装备卡（常规装备 / 信标 / 拟态物质）的买前同帧核对、双击购买、归位鼠标与落稳等待。"""
        img = self.grab(True)
        live = self.scan(img, fast=True, full=True)
        if live.gear != s.gear or any(
                used == 1 and self.v.gear_changed(s, live, i) for i, used in enumerate(s.gear)):
            # 买前复核期间装备栏发生变化（如延迟落入同类装备），立即标记脏并回到主循环先盘点再重算上限（P1-07）！
            self._gear_dirty = True
            return None, self.read(fast=False)
        if not (self.normal(live) and self.same(s, live) and not self.v.price_changed(s, live, slot)
                and (not check_money or not self.v.money_changed(s, live)) and 0 in live.gear):
            if self.mode == "实机":
                self.wait(.12)
            self._gear_live_retry += 1
            if self._gear_live_retry >= 5:
                self._gear_live_retry = 0
                raise Pause(f"连续五次买前复核装备「{expected_name}」画面或价格不稳定，未购买。")
            return None, self.read(fast=False)
        self._gear_live_retry = 0
        if hasattr(self.v, "read_slot") and self.v.read_slot(img, slot) != expected_name:
            self._gear_verify_retry += 1
            self.log(mismatch_msg)
            if self._gear_verify_retry >= 3:
                self._gear_verify_retry = 0
                raise Pause(f"连续三次买前复核装备「{expected_name}」失败，未购买。")
            return None, self.read(fast=False)
        self._gear_verify_retry = 0
        self.review = True
        self.before = img
        self.w.click(*self.g.point(self.size, "card", slot), count=2)
        if hasattr(self.w, "park"):
            self.w.park()
        self.last_selection = None
        after = self.settle(
            expect=expect_fn,
            timeout=timeout,
            confirm_stuck_timeout=0.55 if self.mode == "实机" else 0.35,
        )
        return after, None

    def _buy_gear(self, s, slot):
        name = s.cards[slot]
        can_merge = self.book.gear_can_merge(name)
        in_bar_normals = [
            i for i in range(4, -1, -1)
            if s.gear[i] == 1 and self.gear_names[i] == name and not self.gear_elites[i]
        ]
        will_merge_bar = can_merge and bool(in_bar_normals)
        will_merge_holder = (
            can_merge and (not will_merge_bar) and (self.book.find_normal_holder_gear(name) is not None)
        )
        before_cnt = s.gear.count(1)

        def gear_arrived(a):
            if not (self.shop_settled(a) and self.v.slot_changed(s, a, slot) and -1 not in a.gear):
                return False
            if will_merge_bar:
                return (any(self.v.gear_changed(s, a, j) for j in range(5))
                        or a.gear != s.gear or self.v.money_changed(s, a))
            return (a.gear.count(1) >= before_cnt + 1
                    or (can_merge and any(self.v.gear_changed(s, a, j) for j in range(5))))

        after, fallback = self._purchase_gear_card(
            s, slot, name,
            mismatch_msg=f"买前装备「{name}」槽名或画面不符，取消点击并重扫。",
            expect_fn=gear_arrived,
            check_money=True,
        )
        if after is None:
            return fallback
        added_gear = [i for i in range(5) if s.gear[i] == 0 and after.gear[i] == 1]
        changed_gear = [i for i in range(5) if after.gear[i] == 1 and self.v.gear_changed(s, after, i)]
        if will_merge_bar:
            gi = next((i for i in in_bar_normals if after.gear[i] == 1), None)
            if gi is None:
                gi = added_gear[0] if len(added_gear) == 1 else (changed_gear[0] if changed_gear else None)
            for old_i in in_bar_normals:
                if after.gear[old_i] == 0:
                    self.gear_names[old_i] = ""
                    self.gear_elites[old_i] = False
            if gi is not None:
                self.gear_names[gi] = name
                self.gear_elites[gi] = True
                self.log(f"购入装备「{name}」并触发装备栏 2 合 1，装备 {gi+1} 号格已合成精锐！")
                self.stats.event("购入装备", slot=gi + 1, name=name, merged="bar")
            else:
                self.log(f"购入装备「{name}」并触发 2 合 1 合成精锐。")
                self.stats.event("购入装备", slot=0, name=name, merged="bar")
        elif will_merge_holder:
            freed_slot = self.book.consume_normal_holder_gear(name)
            gi = added_gear[0] if len(added_gear) == 1 else (changed_gear[0] if changed_gear else None)
            if gi is not None:
                self.gear_names[gi] = name
                self.gear_elites[gi] = True
                cnt_left = self.book.holders.get(freed_slot, 0) if freed_slot is not None else 0
                self.log(
                    f"购入装备「{name}」触发 2 合 1：已自动吸走 {freed_slot} 号装备仓普通件（余 {cnt_left}/2），"
                    f"装备 {gi+1} 号格生成精锐！"
                )
                self.stats.event("购入装备", slot=gi + 1, name=name, merged="holder", freed_holder=freed_slot)
            else:
                self.log(f"购入装备「{name}」触发 2 合 1，已同步扣减 {freed_slot} 号装备仓普通件。")
                self.stats.event("购入装备", slot=0, name=name, merged="holder", freed_holder=freed_slot)
        elif len(added_gear) == 1:
            gi = added_gear[0]
            self.gear_names[gi] = name
            self.gear_elites[gi] = False
            self.log(f"已购入装备「{name}」（装备 {gi+1} 号格）。")
            self.stats.event("购入装备", slot=gi + 1, name=name, merged="")
        elif can_merge and len(changed_gear) == 1:
            gi = changed_gear[0]
            self.gear_names[gi] = name
            self.gear_elites[gi] = True
            self.log(f"已购入装备「{name}」，检测到装备 {gi+1} 号格发生 2 合 1 合成精锐！")
            self.stats.event("购入装备", slot=gi + 1, name=name, merged="detected")
        else:
            self.log(f"已购入装备「{name}」。")
            self.stats.event("购入装备", slot=0, name=name, merged="")
        self.review = False
        self._gear_dirty = True
        self.last_gear_scene = after
        self._made_progress = True
        self.show(after)
        return after

    def _buy_beacon(self, s, slot):
        before_cnt = s.gear.count(1)
        after, fallback = self._purchase_gear_card(
            s, slot, BEACON_GEAR,
            mismatch_msg="买前信标槽名或画面不符，取消点击并重扫。",
            expect_fn=lambda a: (self.shop_settled(a) and self.v.slot_changed(s, a, slot)
                                 and -1 not in a.gear and a.gear.count(1) >= before_cnt + 1),
        )
        if after is None:
            return fallback
        added_gear = [i for i in range(5) if s.gear[i] == 0 and after.gear[i] == 1]
        if len(added_gear) == 1:
            gi = added_gear[0]
            self.gear_names[gi] = BEACON_GEAR
            self.gear_elites[gi] = False
            if hasattr(self.v, "learn_gear"):
                self.v.learn_gear(after, gi, BEACON_GEAR)
            cur_stock = sum(1 for k in range(5) if after.gear[k] == 1 and self.gear_names[k] == BEACON_GEAR)
            self.log(f"已购入 {BEACON_GEAR}（装备 {gi+1} 号格，当前库存 {cur_stock}/{self.book.beacon_max_stock}）。")
            self.stats.event("购入信标", slot=gi + 1, stock=cur_stock)
        else:
            self.log(f"已购入 {BEACON_GEAR}。")
            self.stats.event("购入信标", slot=0)
        self.review = False
        self._gear_dirty = True
        self.last_gear_scene = after
        self._made_progress = True
        self.show(after)
        return after

    def _buy_mimic(self, s, slot):
        before_cnt = s.gear.count(1)
        after, fallback = self._purchase_gear_card(
            s, slot, MIMIC_GEAR,
            check_money=True,
            mismatch_msg="买前拟态物质槽名或画面不符，取消点击并重扫。",
            expect_fn=lambda a: (self.shop_settled(a) and self.v.slot_changed(s, a, slot)
                                 and -1 not in a.gear and a.gear.count(1) >= before_cnt + 1),
        )
        if after is None:
            return fallback
        added_gear = [i for i in range(5) if s.gear[i] == 0 and after.gear[i] == 1]
        if len(added_gear) == 1:
            gi = added_gear[0]
            self.gear_names[gi] = MIMIC_GEAR
            self.gear_elites[gi] = False
            if hasattr(self.v, "learn_gear"):
                self.v.learn_gear(after, gi, MIMIC_GEAR)
            self.log(f"已购入 {MIMIC_GEAR}（装备 {gi+1} 号格，待助三连）。")
            self.stats.event("购入拟态物质", slot=gi + 1)
        else:
            self.log(f"已购入 {MIMIC_GEAR}。")
            self.stats.event("购入拟态物质", slot=0)
        self.review = False
        self._gear_dirty = True
        self.last_gear_scene = after
        self._made_progress = True
        self.show(after)
        # 恰好花光余额时刷新键可能变灰。只允许将刚核实落格的拟态拖给原对子。
        if (len(added_gear) == 1 and not after.enabled and after.money == 0
                and s.money is not None and s.money == s.prices[slot]
                and not after.pending and not self._work_uncertain(after)
                and self._work_bench(s) == self._work_bench(after)
                and after.equipment[gi] in ("", MIMIC_GEAR)):
            merged = self._use_mimic(after, depleted_slot=gi)
            if merged is not None:
                return merged
        return after

    def _use_mimic(self, s, *, depleted_slot=None):
        if not self._should_manage_mimic() or self.book.pending or self.deferred_gifts:
            return None
        if not self.normal(s) and not (depleted_slot is not None and s is self.last_gear_scene
                                       and s.money == 0 and self.shop_settled(s)):
            return None
        g_slots = [i for i in range(4, -1, -1) if s.gear[i] == 1 and self.gear_names[i] == MIMIC_GEAR]
        if not g_slots or (depleted_slot is not None and g_slots != [depleted_slot]):
            return None
        target_slot = self.book.mimic_target_slot(s, vision_capped=self._vision_capped)
        if target_slot is None:
            return None
        gi = g_slots[0]
        op_name = self.book.held[target_slot]
        prior = {k for k, v in self.book.held.items() if v == op_name}
        if len(prior) != 2 or self.book.actions.get(op_name) not in (STACK, KEEP):
            return None
        s, result = self._drag_gear_to_bench(
            s, gi, target_slot,
            pause_msg=f"向 {target_slot} 号格 {op_name} 装备{MIMIC_GEAR}前画面有变，已暂停。",
            wait_key="mimic_wait",
            allow_depleted=depleted_slot is not None,
            expect_factory=lambda s_live: lambda a: (
                a.kind == "choice" and a.aligned and "确认购买" not in a.cards
                and self._work_bench(a) != self._work_bench(s_live)
            ),
            timeout=4.5,
        )
        elite_slot = self.book.merge_mimic(s, result, op_name)
        if op_name == "诗怀雅":
            self.last_swire_slot = elite_slot
        if self.book.actions[op_name] == KEEP:
            self.notify(disable=op_name, **self.book.snapshot())
        others = {k for k in (positions(result.bench) - positions(s.bench)) if s.bench[k - 1] == 0} - {elite_slot}
        for extra in others:
            self.book.permit(extra)
        self.deferred_gifts.update(others)
        self._gear_removed(s, result, gi)
        self.review = False
        self._made_progress = True
        self.log(f"已将装备 {gi+1} 号格的{MIMIC_GEAR}拖给 {target_slot} 号格「{op_name}」，直接触发三合一精锐（位于 {elite_slot} 号格），准备处理免费三选一。")
        self.stats.event("拟态助三连", slot=elite_slot, target=target_slot, name=op_name)
        self.show(result)
        return result

    def _use_beacon(self, s):
        active = self.book.active_beacon_targets()
        if not active or not self.normal(s) or self.book.pending or self.deferred_gifts:
            return None
        g_slots = [i for i in range(4, -1, -1) if s.gear[i] == 1 and self.gear_names[i] == BEACON_GEAR]
        if not g_slots:
            return None
        b_slots = [
            slot for slot, op_name in sorted(self.book.held.items(), reverse=True)
            if op_name in active and not self._is_keep_operator(op_name)
            and slot not in self._skip_beacon and slot in self.book.allowed
            and slot not in self.book.locked and slot not in self.book.holders
            and slot not in self._temp_protected
        ]
        if not b_slots:
            return None
        gi = g_slots[0]
        target_slot = b_slots[0]
        op_name = self.book.held[target_slot]
        # 发货前实时点开核验目标格本人姓名、星级与 KEEP 状态，防止旧登记过时把保留干员或精锐误发给队友（P1-06）！
        if self.mode == "实机" or (isinstance(getattr(self.w, "taken", None), dict) and target_slot in self.w.taken):
            try:
                seen_op = self.discover("bench", target_slot, self.names, s)
            except Pause as exc:
                if self._is_fatal_pause(exc) and not isinstance(exc, _DetailChanged):
                    raise
                self._skip_beacon.add(target_slot)
                clean = self._resume_shop(s)
                self.log(f"{target_slot} 号格核验失败（{exc}），跳过本次信标发货，继续主刷卡。")
                return clean
            seen_el = self._last_detail_elite
            if not hasattr(self.v, "shop_collapsed") and self.last_selection == ("bench", target_slot, seen_op):
                self.w.click(*self._pt("bench", target_slot - 1))
            s = self._resume_shop(s)
            mismatch = seen_op != op_name or self._is_keep_operator(seen_op)
            unknown = callable(getattr(self.v, "detail_is_elite", None)) and seen_el is None
            if mismatch or seen_el is True or unknown:
                self._skip_beacon.add(target_slot)
                if seen_el is True or mismatch:
                    self.book.held.pop(target_slot, None)
                    if seen_el is True:
                        self.book.locked[target_slot] = seen_op
                        self.book.allowed.discard(target_slot)
                        self._reconciled_slots = True
                    elif not unknown and self.book.can_register_normal(seen_op, s, self.gear_names):
                        self.book.held[target_slot] = seen_op
                    else:
                        self.book.allowed.discard(target_slot)
                        self._temp_protected.add(target_slot)
                        self._reconciled_slots = True
                why = "已锁定精锐" if seen_el is True else "星级未确认" if unknown else "与登记不符或需保留"
                self.log(f"{target_slot} 号格「{seen_op}」{why}，跳过本次信标发货，继续主刷卡。")
                return s
        s, result = self._drag_gear_to_bench(
            s, gi, target_slot,
            pause_msg=f"向 {target_slot} 号格 {op_name} 装备{BEACON_GEAR}前画面有变，已暂停。",
            wait_key="beacon_wait",
            expect_factory=lambda s_live: lambda a: (
                (a.kind == "choice" and a.aligned and a.bench[target_slot - 1] == 0)
                or (self.normal(a) and a.bench[target_slot - 1] == 0
                    and self._gear_removal_map(s_live, a, gi) is not None)
            ),
            timeout=2.6,
        )
        self.book.held.pop(target_slot, None)
        sent, quota = self.book.record_beacon_sent(op_name)
        self.targets = self._active_scan_targets()
        self._gear_removed(s, result, gi)
        self.review = False
        self._made_progress = True
        q_txt = f"{sent}/{quota}" if quota else f"{sent}（不限）"
        self.log(f"已向 {target_slot} 号格「{op_name}」装备{BEACON_GEAR}发给队友（累计 {q_txt}），准备处理二选一。")
        self.stats.event("信标发货", slot=target_slot, name=op_name, sent=sent, quota=quota)
        self.show(result)
        return result

    def _check_vision_cap(self, s):
        if self.book.pending or self.deferred_gifts:
            return None
        warmup_goal = int(self.cfg.get("vision_warmup") or 0)
        vis_read = None
        has_vis_earner = self.book.earn_mode != "off" and any(n in self.book.earn_actions for n in ("黍", "逻各斯"))
        # 1) ban 炎 / 远见预热期（默认 150）：先专买逻各斯冲到 150 远见（-2金）再解锁买主目标
        if self.book.vision_warmup_active and warmup_goal > 0:
            # 快路径：若商店直接见到 2 金的逻各斯/黍，数学上必已满 150 远见（哪怕远见被顶部横滚挤出屏幕外也能解锁！）
            if warmup_goal <= 150 and s.kind == "shop":
                for idx, cname in enumerate(s.cards):
                    if cname in ("逻各斯", "黍") and s.prices[idx] is not None and s.prices[idx] <= 2:
                        self.book.vision_warmup_active = False
                        self.log(f"检测到商店「{cname}」已降价至 {s.prices[idx]} 金（确认达 150 远见），正式解锁主目标开始叠层！")
                        self.stats.event("远见预热达标", via="shop_price", op=cname, price=s.prices[idx])
                        break
            if (self.book.vision_warmup_active and hasattr(self.v, "synergies")
                    and (self._need_vision_check or self.stats.attempts >= self._next_warmup_check)):
                self._need_vision_check = False
                syns_w = self.v.synergies(self.grab(True), {"远见"})
                vis_read = syns_w.get("远见")
                # 未读到时下次刷新就重试，低读数每四次刷新复核，买卖触发仍立即检查。
                self._next_warmup_check = self.stats.attempts + (1 if vis_read is None else 4)
                if vis_read is not None and vis_read >= warmup_goal:
                    self.book.vision_warmup_active = False
                    self.log(f"检测到顶部【远见】已达 {vis_read} 层（≥{warmup_goal}），正式解锁主目标开始叠层！")
                    self.stats.event("远见预热达标", via="synergy", vision=vis_read)
                elif vis_read is not None:
                    self.log(f"远见预热中（当前 {vis_read}/{warmup_goal} 层）：暂只买已启用的远见运营干员，暂不买主目标。")
        if self._vision_capped:
            if (not self.book.earn_actions and self.book.earn_mode in ("mix", "auto")
                    and s.money is not None and s.money < self.cfg["low"]):
                self.log("【远见】已满 999 且无其他赚钱干员，当前余额已低于保命线，已自动安全停机防倒亏！")
                self.stats.event("策略达标停机", reason="远见封顶余额见底", money=s.money)
                return "STOP"
            return None
        if vis_read is None:
            if not self._need_vision_check:
                return None
            self._need_vision_check = False
            if not has_vis_earner or not hasattr(self.v, "synergies"):
                return None
            vis_read = self.v.synergies(self.grab(True), {"远见"}).get("远见")
        elif not has_vis_earner:
            return None
        if (vis_read or 0) < 999:
            return None
        self._vision_capped = True
        dropped = self.book.drop_vision_earners()
        self.targets = self._active_scan_targets()
        for slot, name in list(self.book.held.items()):
            if name in dropped and name not in self.book.actions and not self._is_keep_operator(name):
                self.book.held.pop(slot)
                self.book.pending[slot] = (name, "远见满清位")
        if self.book.earn_actions:
            remain = "、".join(self.book.earn_actions)
            self.log(f"检测到顶部【远见】已满 999 层，已自动将 {'、'.join(dropped)} 移出运营名单，改由 {remain} 单扛印钞！")
            self.stats.event("远见封顶切换", dropped=dropped, remain=list(self.book.earn_actions))
        else:
            self.log(f"检测到顶部【远见】已满 999 层，ban 炎模式下已自动停买 {'、'.join(dropped)} 防倒亏！")
            self.stats.event("远见封顶切换", dropped=dropped, remain=[])
            if s.money is not None and s.money < self.cfg["low"] and not self.book.pending:
                self.log("【远见】已满 999 且无其他赚钱干员，当前余额已低于保命线，已自动安全停机防倒亏！")
                self.stats.event("策略达标停机", reason="远见封顶余额见底", money=s.money)
                return "STOP"
        if self.book.pending:
            slot = next(iter(self.book.pending))
            return self.sale(s, slot)
        return None

    def _maybe_upgrade_to_6(self, s):
        if self._upgraded_to_6 or not self.cfg.get("auto_upgrade_6"):
            return None
        if not (self.normal(s) and s.money is not None and not self.book.pending
                and not self.deferred_gifts and all(v == 0 for v in s.gear)):
            return None
        if not (hasattr(self.v, "shop_tier") and hasattr(self.g, "upgrade_button")):
            return None
        now = self.clock()
        need_money = (self._known_upgrade_cost + self.cfg["upgrade_buffer"]
                      if self._known_upgrade_cost is not None
                      else self.cfg["upgrade_buffer"] + 4)
        if s.money < need_money and now - self._last_tier_check < 3.0:
            return None
        self._last_tier_check = now
        level, cost = self.v.shop_tier(self.grab(True))
        if level == 6:
            self._upgraded_to_6 = True
            self.log("检测到当前已是 6 本，直接执行 6 本叠层。")
            return None
        if level is not None and level < 5:
            raise Pause(f"当前商店为 {level} 本，本策略至少需要 5 本才能自动升级。")
        if level == 5 and cost is not None:
            self._known_upgrade_cost = cost
        if level != 5 or cost is None or s.money < cost + self.cfg["upgrade_buffer"]:
            return None
        # 不可逆花钱升 6 本前，短等二帧复核确为 5 本且费用未变。
        self.wait(.06)
        level2, cost2 = self.v.shop_tier(self.grab(True))
        if level2 != 5 or cost2 != cost:
            return None
        self.review = True
        self.w.click(*self.g.upgrade_button(self.size), count=2)
        if hasattr(self.w, "park"):
            self.w.park()
        self.last_selection = None
        if self.mode == "实机":
            self.wait(.35)
        end = self.clock() + 2.4
        after = None
        while self.clock() < end:
            t = self.clock()
            pic = self.grab(True)
            cur = self.scan(pic, fast=False, full=True)
            lvl_now, _ = self.v.shop_tier(pic)
            if self.normal(cur) and not self._work_uncertain(cur) and -1 not in cur.gear and lvl_now == 6:
                after = cur
                break
            self.tick(t, .05)
        self.review = False
        if after is None:
            raise Pause("已双击升级按钮，但未能确认升到 6 本，已暂停核对。")
        self._upgraded_to_6 = True
        self._made_progress = True
        self.log(f"金币已达 {s.money}（升级费 {cost} + 安全余量 {self.cfg['upgrade_buffer']}），已自动双击升级 6 本！")
        self.stats.event("自动升6本", cost=cost, money=s.money)
        self.show(after)
        return after

    def _record_sale_progress(self, name, source):
        """统一核算一次已确认卖出的策略进度（供正常卖出、延迟自愈分支 3 与自愈清账共用，避免漏计停机轮数/盟约检查）。"""
        if source == "待卖精锐" and name in self.book.main_actions:
            self._main_elites_sold += 1
            self._need_bond_check = True
        elif source == SELL and name in self.book.main_actions and (self.cfg.get("bond_caps") or self.cfg.get("stop_bond_999")):
            if (self.operator_meta.get(name) or {}).get("gain_bonds"):
                self._sell_bond_tick += 1
                if self._sell_bond_tick >= 2:
                    self._need_bond_check = True
                    self._sell_bond_tick = 0
        if source == "待卖精锐" and name in ("黍", "逻各斯") and name in self.book.earn_actions:
            self._need_vision_check = True
        if self.book.vision_warmup_active and name in ("黍", "逻各斯"):
            self._need_vision_check = True

    def _check_strategy_stop(self, s):
        if self.book.pending or self.deferred_gifts:
            return None
        stop_money = int(self.cfg.get("stop_money") or 0)
        if stop_money > 0 and s.money is not None and s.money >= stop_money:
            # 达标清尾仅卖出非「买战力留精锐(KEEP)」的周转持仓，绝不误卖玩家正在攒的主力留精锐对子！
            sellable_held = [
                sl for sl, nm in self.book.held.items()
                if not self._is_keep_operator(nm)
            ]
            if sellable_held:
                slot = max(sellable_held)
                name = self.book.held.pop(slot)
                self.book.pending[slot] = (name, "达标清尾")
                self.log(f"已达 {s.money} 金币，顺手卖出收尾格 {slot} 号 {name}。")
                return self.sale(s, slot)
            self.log(f"已达成目标金币 {s.money} / {stop_money}，一键策略自动完成停机！")
            self.stats.event("策略达标停机", money=s.money)
            return "STOP"
        stop_elites = int(self.cfg.get("stop_elites") or 0)
        if stop_elites > 0 and self._main_elites_sold >= stop_elites:
            self.log(f"已卖出目标叠层精锐 {self._main_elites_sold} 只，达到预设轮数自动停机！")
            self.stats.event("策略达标停机", elites=self._main_elites_sold)
            return "STOP"
        if self._caps_all_reached:
            summary = "、".join(f"{b}≥{self.cfg['bond_caps'][b]}" for b in sorted(self._capped_bonds) if b in self.cfg.get("bond_caps", {}))
            self.log(f"所有自定义盟约叠层目标均已达标（{summary}），自动完成停机！")
            self.stats.event("策略达标停机", bond_caps=dict(self.cfg.get("bond_caps") or {}), reached=sorted(self._capped_bonds))
            return "STOP"
        bond_caps = dict(self.cfg.get("bond_caps") or {})
        if (self.cfg.get("stop_bond_999") or bond_caps) and self._need_bond_check:
            self._need_bond_check = False
            if bond_caps:
                tracked = set(bond_caps)
            else:
                tracked = set()
                for name in self.book.main_actions:
                    info = self.operator_meta.get(name) or {}
                    tracked.update(info.get("gain_bonds") or ())
            if tracked and hasattr(self.v, "synergies"):
                syns = self.v.synergies(self.grab(True), tracked)
                if bond_caps:
                    newly_capped = []
                    for bname, cap_val in bond_caps.items():
                        val = syns.get(bname)
                        if val is not None and val >= cap_val and bname not in self._capped_bonds:
                            self._capped_bonds.add(bname)
                            newly_capped.append((bname, val, cap_val))
                    if newly_capped:
                        done_ops = []
                        for op_name in list(self.book.main_actions):
                            # 保护买战力留精锐(KEEP)：盟约达标仅停买叠层/秒卖干员，绝不拆卖留精锐对子！
                            if self.book.main_actions.get(op_name) == KEEP:
                                continue
                            op_bonds = [
                                b for b in ((self.operator_meta.get(op_name) or {}).get("gain_bonds") or ())
                                if b in bond_caps
                            ]
                            if op_bonds and all(b in self._capped_bonds for b in op_bonds):
                                done_ops.append((op_name, op_bonds))
                        if done_ops:
                            for op_name, op_bonds in done_ops:
                                self.book.main_actions.pop(op_name, None)
                                # 同步移出同名运营目标并记录跨轮持久化停买（P1-08）
                                self.book.earn_actions.pop(op_name, None)
                                self._capped_disabled_ops.add(op_name)
                                self.notify(disable=op_name)
                                b_txt = "、".join(f"{b}({bond_caps[b]})" for b in op_bonds)
                                self.log(f"检测到【{b_txt}】已达设定层数上限，已自动停买叠层干员「{op_name}」！")
                                self.stats.event("盟约达标停买", operator=op_name, bonds=op_bonds)
                            self.book._rebuild_actions()
                            self.targets = self._active_scan_targets()
                            for slot, hname in list(self.book.held.items()):
                                if hname not in self.book.actions and not self._is_keep_operator(hname):
                                    self.book.held.pop(slot)
                                    self.book.pending[slot] = (hname, "达标清尾")
                        all_caps_done = all(b in self._capped_bonds for b in bond_caps)
                        if all_caps_done or (done_ops and not self.book.main_actions):
                            self._caps_all_reached = True
                            if self.book.pending:
                                slot = next(iter(self.book.pending))
                                return self.sale(s, slot)
                            summary = "、".join(f"{b}≥{bond_caps[b]}" for b in sorted(self._capped_bonds))
                            self.log(f"所有自定义盟约叠层目标均已达标（{summary}），自动完成停机！")
                            self.stats.event("策略达标停机", bond_caps=bond_caps, reached=sorted(self._capped_bonds))
                            return "STOP"
                        if self.book.pending:
                            slot = next(iter(self.book.pending))
                            return self.sale(s, slot)
                else:
                    for bname, val in syns.items():
                        if val >= 999:
                            self.log(f"检测到顶部【{bname}】已达 {val} 层（≥999），一键策略自动完成停机！")
                            self.stats.event("策略达标停机", bond=bname, value=val)
                            return "STOP"
        return None

    _FATAL_MARKERS = (
        "急停", "停止", "失焦", "倒计时已取消", "已达到本次刷新上限", "请先退出确认购买",
        "请启用目标", "没有启用的", "勾选的工作格里都站着其他干员",
        "意外触发精锐合成", "出现预期外的精锐合成", "出现预期外的拟态物质精锐合成",
        "需要核对本次新增是否触发合成", "无法确认合成后精锐所在格", "无法确认拟态物质合成后精锐所在格",
        "第一张奖励是已完成的战力目标", "已有两只同名干员，请先指定精锐动作",
        "不在当前生效名单中", "商店中的装备不作为干员购买",
        "已保留精锐，可用空位不足", "当前可用空位不足", "仅余 1 个可用空位", "整备区已满",
        "已低于低线", "已达到高线停赚", "当前商店为", "锁定格与记录冲突",
        "装备仓干员与工作格冲突", "装备仓干员格", "已有登记落在未勾选的格子", "未勾选或已锁定",
        "未确认地面金币", "金币位置越界", "有暂存干员",
        "赠送干员在招募期间换位", "其他干员格发生变化", "同格仍是同名干员",
        "出现了非预期干员", "未能核对实际落点", "新增干员的来源或落点不清",
        "刷新结果异常", "已双击升级按钮，但未能确认升到 6 本",
        "未选中或弹窗卖出", "尺寸已变化", "窗口尺寸变化",
        "本轮验盘结束", "已买完停下", "已验证",
    )

    def _is_fatal_pause(self, exc):
        if not isinstance(exc, Pause) or getattr(exc, "fatal", False):
            return True
        msg = str(exc)
        # 兼容旧版仅报 F9 的急停；改用 F9 启动后，“再按 F9”只是普通恢复建议。
        if any(m in msg for m in self._FATAL_MARKERS):
            return True
        return "F9" in msg and self.cfg.get("stop_hotkey", "F9") == "F9"

    def _dismiss_confirm(self):
        """安全点右侧空白区取消「确认购买」遮罩或左侧详情面板（避开左侧详情面板、卡片、队友头像与按钮，绝不花钱）。"""
        if hasattr(self.w, "dismiss_confirm"):
            self.w.dismiss_confirm()
            return True
        sample = self.g.point(self.size, "card", 0)
        if not (isinstance(sample, tuple) and len(sample) == 2 and isinstance(sample[0], int)):
            return False
        w, h = self.size
        # 弹窗期间左侧 0..560 被干员预览详情面板覆盖，点左下角会被详情面板吞掉无效；
        # 严禁点右上角顶部区（避免 UI 缩放或偏移时误触右上角敌情/查看出怪监控屏导致卡死！），
        # 仅依次点下方绝对无按钮的安全空区：
        # 1) (1050, 715): 备战木板下方与商店卡顶之间的空白石沿；
        # 2) (760, 715):  备战木板中段下方与商店卡顶之间的空白石沿；
        # 3) (1580, 595): 刷新键上方非交互「剩余可放置角色」条区。
        board_fn = getattr(self.g, "native_board", getattr(self.g, "native", None))
        right_fn = getattr(self.g, "native_right", getattr(self.g, "native", None))
        candidates = ((1050, 715, board_fn), (760, 715, board_fn), (1580, 595, right_fn))
        for idx, (nx, ny, map_fn) in enumerate(candidates):
            if callable(map_fn):
                try:
                    raw_x, raw_y = map_fn(self.size, nx, ny)
                except Exception:
                    raw_x, raw_y = round(nx * w / 1680), round(ny * h / 1004)
            else:
                raw_x, raw_y = round(nx * w / 1680), round(ny * h / 1004)
            safe_x = max(4, min(w - 5, raw_x))
            safe_y = max(4, min(h - 5, raw_y))
            self.w.click(safe_x, safe_y, count=1)
            if hasattr(self.w, "park"):
                self.w.park()
            self.last_selection = None
            if idx + 1 >= len(candidates):
                break
            self.wait(0.14 if self.mode == "实机" else 0.02)
            pic = self.grab(True)
            cur = self.scan(pic, fast=True, full=True)
            if "确认购买" not in cur.cards and not self.v.detail(pic):
                break
        return True

    def _suggest_for_reason(self, reason, fatal=False):
        if "意外触发精锐合成" in reason or "精锐合成" in reason:
            return f"请先查看场上/备战区新合出的精锐，点「一键盘点同步」后再按 {self.cfg['start_hotkey']}。"
        if any(k in reason for k in ("整备区", "工作格", "记录不符", "空位", "装备仓干员格", "锁定")):
            return f"建议点「一键盘点同步」对齐备战区，或腾出至少 4 个空位后按 {self.cfg['start_hotkey']} 继续。"
        if any(k in reason for k in ("未确认免费刷新", "按钮已变灰")):
            return f"请确认游戏内刷新按钮仍带 FREE 免费标记后再按 {self.cfg['start_hotkey']}；若已满 328 奇迹但皮肤/缩放实在扫不出 FREE，可在「测试与日志 → 保护设置」开启「跳过 FREE 检测」。"
        if any(k in reason for k in ("确认购买", "换卡", "商店", "余额", "价格")):
            return f"请确认游戏停留在普通商店且网络稳定，点「自动识别」核对后按 {self.cfg['start_hotkey']} 继续。"
        if fatal:
            return f"触发安全红线已主动停机，确认游戏画面无误后按 {self.cfg['start_hotkey']} 继续。"
        return f"连续 {self._max_heal_streak} 次自动自愈未能恢复，建议先点「自动识别」看清盘面后再按 {self.cfg['start_hotkey']}。"

    def diagnosis_snapshot(self, final_reason="", fatal=False):
        return {
            "stage": self._stage,
            "reason": str(final_reason or ""),
            "fatal": bool(fatal),
            "heal_count": int(self._heal_count),
            "heal_streak": int(self._heal_streak),
            "max_heal_streak": int(self._max_heal_streak),
            "attempts": list(self._heal_history[-5:]),
            "suggestion": self._suggest_for_reason(str(final_reason or ""), fatal=fatal) if final_reason else "",
        }

    def _record_heal(self, stage, reason, action, ok=True):
        entry = {
            "t": self.stats.now(),
            "stage": stage,
            "reason": str(reason)[:80],
            "action": str(action),
            "ok": bool(ok),
        }
        self._heal_history.append(entry)
        if len(self._heal_history) > 20:
            del self._heal_history[:-20]
        if ok:
            self._heal_count += 1
            self._heal_streak = 0 if self._made_progress else self._heal_streak + 1
            self.stats.event("自愈恢复", stage=stage, reason=entry["reason"], action=entry["action"], count=self._heal_count)
            self.log(f"⚡ 自动自愈（第 {self._heal_count} 次）[{stage}]：{action}，继续运行。")
            self.notify(heal_count=self._heal_count, diagnosis=self.diagnosis_snapshot())

    def _self_heal(self, exc, prev_scene):
        """分级自愈引擎：红线立即硬停；瞬态抖动/卡弹窗/商店收起/工作格小偏差先冷静重扫对齐再续跑（连救最多 5 次）。"""
        reason = str(exc)
        stage = self._stage
        self._made_progress = False
        # 装备 X、拖动和升级一旦发出，结果存疑不能进入通用重试。
        if self._is_fatal_pause(exc) or (self.review and stage in (
                "整理装备", "使用拟态物质", "信标发货", "自动升6本")):
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=True)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc
        if self._heal_streak >= self._max_heal_streak:
            self._record_heal(stage, reason, f"连续 {self._max_heal_streak} 次自愈仍未恢复，安全停机", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=False)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc

        calm = 0.28 if self.mode == "实机" else 0.05

        # 分支 1：按 D 刷新后未停稳 -> 绝不补按 D！仅当冷静后确认 6 张新卡确实全部落稳（联机延迟迟到）才放行。
        if self.active_refresh:
            old_ref = self._pending_refresh_old
            if old_ref is not None and callable(getattr(self.v, "full_refresh_landed", None)):
                self.wait(calm)
                try:
                    min_cards = max(4, sum(self.occupied(old_ref)))
                    s1 = self.read(fast=True)
                    if self.normal(s1) and sum(self.occupied(s1)) >= min_cards and self._full_refresh_landed(old_ref, s1):
                        self.wait(0.05 if self.mode == "实机" else 0.02)
                        s2 = self.read(fast=False)
                        if (self.normal(s2) and sum(self.occupied(s2)) >= min_cards
                                and self.same(s1, s2) and self._full_refresh_landed(old_ref, s2)
                                and self._work_bench(old_ref) == self._work_bench(s2)):
                            self.stats.settled()
                            self.active_refresh = False
                            self._pending_refresh_old = None
                            self._skip_beacon.clear()
                            self._skip_gear = None
                            self.last_settled = s2
                            self.last_settled_at = self.clock()
                            self.show(s2)
                            self._made_progress = True
                            self._record_heal(stage, reason, "延迟后确认新卡已完整落稳（未补按 D）", ok=True)
                            return s2
                except Pause:
                    pass
            self._record_heal(stage, reason, "未能确认新卡完整落稳，拒绝盲目补按 D", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=True)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc

        # 分支 2：已发出买卡点击但未核实落地 -> 绝不盲目补点花钱！
        # 仅在以下两种严格只读核实场景下恢复：
        #   a) 画面仍停在「确认购买」（第二下被吞、未扣费）-> 安全点空白取消；
        #   b) 非三连常规买干员在冷静后全图确认：目标卡槽已空且预期落点格精确新增该干员（联机延迟迟到）-> 直接补记账本续跑，绝不重买。
        if self.review and stage in ("买入干员", "三选一招募", "购买拟态物质", "购买信标", "自动买装备"):
            self.wait(calm)
            try:
                cur = self.read(fast=True)
            except Pause:
                cur = None
            if cur is not None and "确认购买" in cur.cards and self._dismiss_confirm():
                self.wait(0.14 if self.mode == "实机" else 0.03)
                try:
                    clean = self.settle(
                        expect=lambda a: a.kind in ("shop", "choice") and "确认购买" not in a.cards,
                        timeout=1.2,
                    )
                    if prev_scene is None or self._work_bench(clean) == self._work_bench(prev_scene):
                        self._pending_buy = None
                        self.review = False
                        self.retry = 0
                        self.show(clean)
                        self._record_heal(stage, reason, "检测到卡在「确认购买」（未扣费），已自动点空白取消并恢复", ok=True)
                        return clean
                except Pause:
                    pass
            if stage == "买入干员" and self._pending_buy is not None:
                orig_s, orig_i, orig_name, orig_src, orig_dest, orig_tx = self._pending_buy
                try:
                    clean = self.scan(self.grab(True), full=True)
                except Pause:
                    clean = None
                if (clean is not None and self.shop_settled(clean)
                        and not self._work_uncertain(clean)
                        and self.v.slot_changed(orig_s, clean, orig_i)):
                    prior_p = positions(orig_s.bench)
                    now_p = positions(clean.bench)
                    lost_p = ((prior_p - now_p) & self.book.allowed) | {
                        k for k in (prior_p - now_p) if clean.bench[k - 1] == 0
                    }
                    added_p = {k for k in (now_p - prior_p) if orig_s.bench[k - 1] == 0}
                    expected_occ = list(self.occupied(orig_s))
                    expected_occ[orig_i] = False
                    if not lost_p and added_p == {orig_dest} and self.occupied(clean) == tuple(expected_occ):
                        # 绝不凭「卡槽变空 + 落点有人」盲信身份！必须点开落点格详情核实确为 orig_name 后才可补记账本。
                        verified_op = None
                        try:
                            verified_op = self.discover("bench", orig_dest, self.names, clean, allow_disabled=True)
                            restored_b2 = self._restore_shop(allow_disabled=True)
                            if restored_b2 is not None:
                                clean = restored_b2
                            elif self.last_selection == ("bench", orig_dest, verified_op):
                                self.w.click(*self._pt("bench", orig_dest - 1))
                                self.last_selection = None
                        except Pause:
                            verified_op = None
                        if verified_op == orig_name:
                            placed = self._place_discovered(
                                orig_dest, orig_name, orig_src,
                                hold_beacon=self.book.can_hold_beacon_op(clean, self.gear_names),
                            )
                            if placed:
                                if orig_name == "诗怀雅":
                                    self.last_swire_slot = orig_dest
                                if orig_name in ("黍", "逻各斯") and orig_name in self.book.earn_actions:
                                    self._need_vision_check = True
                                if orig_src == SELL:
                                    self.active_trade[orig_dest] = orig_tx
                            orig_tx["landed"] = self.stats.event("落地或合成", name=orig_name, slot=orig_dest)
                            self._pending_buy = None
                            self.review = False
                            self.retry = 0
                            self._made_progress = True
                            if orig_src != SELL or not placed:
                                self.show(clean)
                            self._record_heal(
                                stage, reason,
                                f"延迟复核并查实 {orig_dest} 号格确为「{orig_name}」（{'按星级保护' if not placed else '未重复花钱补点'}）",
                                ok=True,
                            )
                            return clean
            self._pending_buy = None
            self._record_heal(stage, reason, "买卡点击结果未核实，拒绝盲目补点花钱", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=True)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc

        # 分支 3：已按下 X 卖出但等待落稳超时 -> 核实该格究竟已卖空还是 X 被吞仍在场（严格核验星级，绝不二次误卖同名精锐！）。
        if self._pending_sale is not None:
            if len(self._pending_sale) == 3:
                slot, op_name, sale_src = self._pending_sale
            else:
                slot, op_name = self._pending_sale
                sale_src = (self.book.pending.get(slot) or (op_name, ""))[1]
            self.wait(calm)
            try:
                restored = self._restore_shop(allow_disabled=True)
                clean = restored if restored is not None else self.settle(
                    expect=lambda a: self.shop_settled(a) and not self._work_uncertain(a),
                    timeout=1.2,
                )
                if clean.bench[slot - 1] == 0:
                    popped = self.book.pending.pop(slot, None)
                    self._strict_reward_slots.discard(slot)
                    pop_src = popped[1] if popped else sale_src
                    tx = self.active_trade.pop(slot, None)
                    stamp = self.stats.event("确认卖出", slot=slot, name=op_name)
                    if tx is not None:
                        tx["sold"] = stamp
                        tx["done"] = self.stats.event("倒转完成", name=op_name)
                    self._record_sale_progress(op_name, pop_src)
                    self._pending_sale = None
                    self.review = False
                    self.show(clean)
                    self._made_progress = True
                    self._record_heal(stage, reason, f"复核确认 {slot} 号格「{op_name}」已离场卖出", ok=True)
                    return clean
                if clean.bench[slot - 1] == 1:
                    # 严格遵守不二次盲按 X 红线（P0-01）：已按过 X 后若该格仍有人，同名同星也无法证明是原干员而非卖出后同格补位！
                    # 同步冻结并清除 book.pending + 转临时保护格，杜绝重启后跨轮 _carry_pending 再次卖出！
                    self.book.pending.pop(slot, None)
                    self.active_trade.pop(slot, None)
                    self.book.allowed.discard(slot)
                    self._temp_protected.add(slot)
                    self._reconciled_slots = True
                    self._pending_sale = None
                    msg = f"同格仍是同名干员或卖出超时后仍在场（{slot} 号格「{op_name}」），无法确认前一笔，不再按 {self._sell_key()}！"
                    self._record_heal(stage, reason, msg, ok=False)
                    self.final_diagnosis = self.diagnosis_snapshot(msg, fatal=True)
                    self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
                    raise Pause(msg, fatal=True)
            except Pause as p_exc:
                if getattr(p_exc, "fatal", False):
                    raise
            self.book.pending.pop(slot, None)
            self.active_trade.pop(slot, None)
            self.book.allowed.discard(slot)
            self._temp_protected.add(slot)
            self._reconciled_slots = True
            self._pending_sale = None
            self._record_heal(stage, reason, f"{slot} 号格卖出结果或星级身份不明确，已冻结该格防跨轮误卖", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=True)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc

        # 分支 4：常规瞬态异常（弹窗未关、商店意外收起、卡面/光晕闪烁、FREE 1帧抖动、装备栏暂未看清、工作格小偏差等）
        self.wait(calm)
        actions_taken = []
        clean = None
        try:
            pic = self.grab(True)
            cur_fast = self.scan(pic, fast=True, full=True)
            if "确认购买" in cur_fast.cards and self._dismiss_confirm():
                actions_taken.append("取消确认购买")
                self.wait(0.14 if self.mode == "实机" else 0.03)
                pic = self.grab(True)
            if hasattr(self.v, "shop_collapsed") and self.v.shop_collapsed(pic):
                restored = self._restore_shop(allow_choice=True)
                if restored is not None:
                    actions_taken.append("重展商店")
            elif self.v.detail(pic):
                if self._dismiss_confirm():
                    actions_taken.append("关闭左侧详情")
                    self.wait(0.12 if self.mode == "实机" else 0.03)
            clean = self.settle(
                expect=lambda a: a.kind in ("shop", "choice") and "确认购买" not in a.cards,
                timeout=1.2,
            )
        except Pause:
            self._record_heal(stage, reason, "冷静重扫后仍未能恢复正常画面", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=False)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc

        if self.shop_settled(clean) and not clean.enabled and not self.book.pending:
            self._record_heal(stage, reason, "复核确认刷新按钮仍为灰色，停止本轮", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=True)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc
        if "未确认免费刷新" in reason and clean.kind == "shop" and not self._free_ok(clean):
            self._record_heal(stage, reason, "冷静复核后仍无 FREE 免费刷新，按红线停机", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=True)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc
        if "价格不清或余额不足" in reason and clean.kind == "shop":
            if any(n and n in self.book.actions and clean.prices[idx] is not None
                   and clean.money is not None and clean.money < clean.prices[idx]
                   for idx, n in enumerate(clean.cards)):
                self._record_heal(stage, reason, "复核确认当前余额确实买不起且不满足跳过条件，按红线停机", ok=False)
                self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=True)
                self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
                raise exc

        try:
            self.review = False
            self.last_selection = None
            self.retry = 0
            self._gear_dirty = True
            if self.normal(clean):
                clean = self._reconcile_startup(clean, is_heal=True)
                self.book.assert_valid(clean)
                actions_taken.append("同步工作格账本")
            self.show(clean)
            summary_act = " → ".join(actions_taken) if actions_taken else "冷静重扫落稳"
            self._record_heal(stage, reason, f"遇「{reason[:28]}」，已执行 {summary_act}", ok=True)
            return clean
        except Pause:
            self._record_heal(stage, reason, "冷静重扫后工作格账本仍无法对齐", ok=False)
            self.final_diagnosis = self.diagnosis_snapshot(reason, fatal=False)
            self.notify(heal_count=self._heal_count, diagnosis=self.final_diagnosis)
            raise exc

    def _bench_hints(self, full_image):
        try:
            return self.v.elite_hints(full_image)
        except (ValueError, IndexError, TypeError) as exc:
            self.log(f"无法读取备战格精锐提示，保留星级保护（{exc}）。")
            return None

    def _carry_actions(self, name):
        if self.cfg.get("earn_mode") == "focus":
            return (self.book.earn_actions.get(name),)
        if self.cfg.get("earn_mode") in ("mix", "auto"):
            return (self.book.actions.get(name), self.book.main_actions.get(name),
                    self.book.earn_actions.get(name))
        return (self.book.actions.get(name),)

    def _reconcile_startup(self, s, *, is_heal=False):
        """F8 开跑前 / 异常自愈时自动核对：恢复已腾空的临时保护格、清理已变空旧记录、仅点查勾选工作格里未登记的干员。"""
        changed = False
        tag_prefix = "自愈自检" if is_heal else "开跑自检"
        # 0) 跨回合/新局恢复：上一轮因站着非目标干员而被临时保护的格子，一旦腾空且未设精锐锁/装备仓，自动恢复为可用工作格！
        if not is_heal and self._prior_temp_protected:
            restored_slots = []
            for slot in sorted(self._prior_temp_protected):
                if (1 <= slot <= len(s.bench) and s.bench[slot - 1] == 0
                        and slot not in self.book.allowed
                        and slot not in self.book.locked
                        and slot not in self.book.holders):
                    self.book.allowed.add(slot)
                    self._restored_temp_slots.add(slot)
                    self._reconciled_slots = True
                    restored_slots.append(slot)
                    changed = True
            if restored_slots:
                joined = "、".join(str(x) for x in restored_slots)
                self.log(f"{tag_prefix}：上轮临时保护的 {joined} 号格已腾空，已自动恢复为可用工作格。")

        # 1) 清理已经明确变空（bench == 0）的陈旧记录（先清装备仓再清锁格，避免同格恢复工作格时冲突）
        if not is_heal:
            # 开跑就处于三选一时，空格可能马上补入新人，不能让新人继承旧待卖来源。
            for slot in list(self._carry_pending):
                if s.bench[slot - 1] == 0:
                    self._carry_pending.pop(slot)
        for slot in sorted(list(self.book.held)):
            if s.bench[slot - 1] == 0:
                old_name = self.book.held.pop(slot)
                self.log(f"{tag_prefix}：{slot} 号格已为空位，已自动清除旧登记「{old_name}」。")
                changed = True
        if is_heal:
            for slot in sorted(list(self.book.pending)):
                if s.bench[slot - 1] == 0:
                    # 此分支从未发送 X 键（发过 X 超时的走 _self_heal 分支 3）：仅清理陈旧登记，绝不凭空增加已卖出计数！
                    old_name = self.book.pending.pop(slot)[0]
                    self._strict_reward_slots.discard(slot)
                    self.active_trade.pop(slot, None)
                    self.log(f"{tag_prefix}：待卖 {slot} 号格「{old_name}」已离场，已同步清除待卖记录。")
                    changed = True
        if not is_heal:
            for slot in sorted(list(self.book.holders)):
                if s.bench[slot - 1] == 0:
                    self.book.holders.pop(slot, None)
                    self.book.holder_items.pop(slot, None)
                    self.log(f"{tag_prefix}：{slot} 号装备仓已为空位，已自动清理旧记录。")
                    changed = True
            for slot in sorted(list(self.book.locked)):
                if s.bench[slot - 1] == 0:
                    old_name = self.book.locked.pop(slot)
                    self._auto_cleared_locks.add(slot)
                    self.book.allowed.add(slot)
                    self._reconciled_slots = True
                    self.log(f"{tag_prefix}：{slot} 号锁格已为空位，已自动解除旧锁「{old_name}」并恢复为工作格。")
                    changed = True

        # 2) 普通商店下，自动点开识别勾选工作格里未登记的在场干员（目标自动补登记，非目标自动保护防误卖）
        # 刷新灰时仅核对上轮明确待卖的精锐或三选一奖励，不盘点其他格，更不能买卡或刷新。
        gray_carry = (not is_heal and self.shop_settled(s) and not s.enabled
                      and bool(self._carry_pending) and not self._work_uncertain(s)
                      and callable(getattr(self.v, "detail_is_elite", None))
                      and callable(getattr(self.v, "shop_collapsed", None)))
        ready_ok = self.shop_settled if gray_carry else self.normal
        if ready_ok(s):
            unregistered = [
                slot for slot in sorted(self.book.allowed)
                if s.bench[slot - 1] == 1
                and slot not in self.book.held
                and slot not in self.book.locked
                and slot not in self.book.pending
                and (not gray_carry or (slot in self._carry_pending
                     and self._carry_pending[slot][1] in ("三选一", "待卖精锐")
                     and not self._is_keep_operator(self._carry_pending[slot][0])))
            ]
            taken_map = getattr(self.w, "taken", None)
            to_peek = [
                slot for slot in unregistered
                if self.mode == "实机" or (isinstance(taken_map, dict) and slot in taken_map)
            ]
            if to_peek:
                hints = None
                if callable(getattr(self.v, "elite_hints", None)):
                    hints = self._bench_hints(self.grab(True))
                for slot in to_peek:
                    if not ready_ok(s) or s.bench[slot - 1] != 1:
                        break
                    if gray_carry:
                        self._permit_sale(slot)
                    carry = self._carry_pending.get(slot) if not is_heal else None
                    resume_normal = bool(carry and not self._is_keep_operator(carry[0]) and (
                        carry[1] in _GIFT_SOURCES or
                        (carry[1] == SELL and SELL in self._carry_actions(carry[0]))
                    ))
                    try:
                        name = self.discover("bench", slot, self.names, s, allow_unread=resume_normal,
                                             allow_disabled=gray_carry)
                    except Pause as exc:
                        if self._is_fatal_pause(exc):
                            raise
                        restored = self._restore_shop(allow_disabled=gray_carry)
                        if restored is not None:
                            s = restored
                        if self.last_selection and self.last_selection[0] == "bench" and self.last_selection[1] == slot:
                            self.last_selection = None
                        self.book.allowed.discard(slot)
                        self._temp_protected.add(slot)
                        self._reconciled_slots = True
                        self.log(f"{tag_prefix}：{slot} 号格未能读清干员名，已自动转为保护格防误卖。")
                        changed = True
                        continue
                    restored = self._restore_shop(allow_disabled=gray_carry)
                    if restored is not None:
                        if gray_carry and self._work_bench(restored) != self._work_bench(s):
                            raise Pause("续卖复核期间工作格已变化，未按 X。", fatal=True)
                        s = restored
                    elif self.last_selection and self.last_selection[0] == "bench" and self.last_selection[1] == slot:
                        self.w.click(*self._pt("bench", slot - 1))
                        self.last_selection = None
                    if self._last_detail_elite is True:
                        tier = "elite"
                    elif self._last_detail_elite is False:
                        tier = "normal"
                    elif callable(getattr(self.v, "detail_is_elite", None)):
                        # 识别出精二徽标但等级未读清（None）时严格保守：仅当外围金光提示明确为 elite 才按精锐锁格，否则标 unknown 绝不降级成 normal！
                        hint_t = hints[slot - 1] if hints and slot <= len(hints) else "unsure"
                        tier = "elite" if hint_t == "elite" else "unknown"
                    else:
                        tier = hints[slot - 1] if hints and slot <= len(hints) else "normal"
                    # 已知赠送来源允许异名普通卡清位，普通买入仍须匹配有效策略。
                    same_carry = bool(carry and name and carry[0] == name)
                    if not name:
                        name = carry[0] if resume_normal and not gray_carry else _UNKNOWN_GIFT
                    carry_ok = bool(carry and (not gray_carry or same_carry) and not self._is_keep_operator(name) and (
                        (resume_normal and tier == "normal"
                         and (carry[0] == name or carry[1] in _GIFT_SOURCES))
                        or (carry[1] == "待卖精锐" and self._last_detail_elite is True
                            and carry[0] == name and STACK in self._carry_actions(name))
                    ))
                    if carry_ok:
                        self._carry_pending.pop(slot, None)
                        self.book.pending[slot] = (name, carry[1])
                        if gray_carry and carry[1] == "三选一":
                            self._strict_reward_slots.add(slot)
                        self.log(f"{tag_prefix}：续接上轮未卖完的 {slot} 号格「{name}」（{carry[1]}），准备自动完成卖出。")
                    elif tier == "elite":
                        self.book.locked[slot] = name
                        self.book.allowed.discard(slot)
                        self._reconciled_slots = True
                        self.log(f"{tag_prefix}：识别到 {slot} 号格为精锐「{name}」，已自动锁格保护。")
                    elif tier == "unknown":
                        self.book.allowed.discard(slot)
                        self._temp_protected.add(slot)
                        self._reconciled_slots = True
                        self.log(f"{tag_prefix}：{slot} 号格「{name}」星级未完全确认，已保守转为临时保护格防误卖。")
                    elif self.book.can_register_normal(name, s, self.gear_names):
                        self.book.held[slot] = name
                        self.log(f"{tag_prefix}：识别到 {slot} 号格已有「{name}」，已自动补登记避免意外三连。")
                    else:
                        self.book.allowed.discard(slot)
                        self._temp_protected.add(slot)
                        self._reconciled_slots = True
                        self.log(f"{tag_prefix}：{slot} 号格站着非凑精锐干员「{name}」，已自动转为临时保护格（变空后下轮自动恢复工作格）。")
                    changed = True
        if changed:
            self.show(s)
        return s

    def _step(self, s):
        self._made_progress = False
        if s.kind == "choice":
            self._stage = "三选一招募"
            # 已完成的 KEEP 会从动作表移除（或刚合出仍在 reserved 中），不能因此被当作可直接卖的非目标奖励。
            excluded = {n for n in s.cards if n and self._is_keep_operator(n)
                        and (self.book.actions.get(n) != KEEP or n in self.book.reserved)}
            return self.buy(s, self.book.candidates(s, choice=True, gear_names=self.gear_names,
                                                    exclude_choice=excluded))
        if not self.normal(s):
            # 从三选一界面开跑时，可能一直没有可刷新的普通商店。先处理刚落地的奖励，再续核旧待卖。
            if (self._need_post_choice_reconcile and not self.book.pending and self._carry_pending
                    and self.shop_settled(s) and not self._work_uncertain(s)):
                s = self._reconcile_startup(s)
                self.book.assert_valid(s)
            # 刚用最后几金币买完待卖干员时刷新按钮可能暂灰（enabled=False），此时先放行卖出回款，再继续主循环。
            if self.shop_settled(s) and self.book.pending and not self._work_uncertain(s):
                self._stage = "卖出干员"
                slot = next(iter(self.book.pending))
                return self.sale(s, slot)
            self._stage = "检测商店"
            raise Pause("未检测到普通商店，已暂停。")
        if self._need_post_choice_reconcile:
            self._need_post_choice_reconcile = False
            s = self._reconcile_startup(s)
            if not self.book.allowed:
                raise Pause("勾选的工作格里都站着其他干员，已全部自动保护，请先清理或勾选空位后再跑。", fatal=True)
            self.book.assert_valid(s)
        if self.book.reserved:
            for name in self.book.reserved:
                self._completed_reserved.add(name)
                self.book.actions.pop(name, None)
                self.book.main_actions.pop(name, None)
                self.book.earn_actions.pop(name, None)
            self.book.reserved.clear()
            self.targets = self._active_scan_targets()
            self._check_reserved_space = True
        self._stage = "整理装备"
        cleaned = self.equipment(s)
        if cleaned is not s:
            return cleaned
        self._stage = "使用拟态物质"
        gear_ready = self._skip_gear is None
        mimic_res = self._use_mimic(s) if gear_ready else None
        if mimic_res is not None:
            return mimic_res
        self._stage = "信标发货"
        beacon_res = self._use_beacon(s) if gear_ready else None
        if beacon_res is not None:
            return beacon_res
        if self.book.pending:
            self._stage = "卖出干员"
            slot = next(iter(self.book.pending))
            return self.sale(s, slot)
        # 先判断是否已全部完成目标（直接自动停机），再检查继续运行所需空位（修复唯一 KEEP 用拟态合完只剩 1 格误报空位不足！）
        if not (self.book.actions or self.book.active_beacon_targets() or self.book.active_buy_gear()):
            if not self.deferred_gifts:
                self.log("所有设定目标均已完成，自动停机！")
                self.stats.event("策略达标停机", reason="全部目标完成")
                return "STOP"
        if self._check_reserved_space:
            self._check_reserved_space = False
            if len(self.book.open_slots(s)) <= 1:
                raise Pause("已保留精锐，可用空位不足，请清理。", fatal=True)
        if s.pending is True:
            raise Pause("有暂存干员尚未落地，请核对空位。", fatal=True)
        if (needs_balance(self.cfg) or self._should_buy_gear()) and s.money is None and self.normal(s):
            # 买卖瞬间金币栏会有加减钱金光闪过，短等闪光散去重读余额，不误停。
            end = self.clock() + .45
            while self.clock() < end:
                t = self.clock()
                fresh = self.read(fast=False)
                if fresh.money is not None or not self.normal(fresh):
                    s = fresh
                    break
                self.tick(t, .05)
        if (needs_balance(self.cfg) or self._should_buy_gear()) and s.money is None and self.normal(s):
            raise Pause("余额没有读清，资金保护已暂停。")
        self._stage = "策略停机检查"
        stop_res = self._check_strategy_stop(s)
        if stop_res == "STOP":
            return "STOP"
        if stop_res is not None:
            return stop_res
        vis_res = self._check_vision_cap(s)
        if vis_res == "STOP":
            return "STOP"
        if vis_res is not None:
            return vis_res
        self._stage = "自动升6本"
        upgraded = self._maybe_upgrade_to_6(s)
        if upgraded is not None:
            return upgraded
        self._stage = "购买拟态物质"
        m_act = self.book.mimic_shop_action(s, self.gear_names, vision_capped=self._vision_capped) if gear_ready else None
        if m_act is not None:
            # 若同店已刷出备战区对子的第 3 张同名卡，优先直接买卡三连，省下 4 金拟态物质
            direct_slot = None
            if self.book.actions and len(self.book.open_slots(s)) >= 1:
                try:
                    cand = self.book.candidates(s)
                    if cand is not None and self.book.count(s.cards[cand]) == 2:
                        direct_slot = cand
                except Pause:
                    direct_slot = None
            if direct_slot is not None:
                self._stage = "买入干员"
                return self.buy(s, direct_slot)
            return self._buy_mimic(s, m_act[1])
        self._stage = "信标选购"
        b_act = self.book.beacon_shop_action(s, self.gear_names) if gear_ready else None
        if b_act is not None:
            kind, bslot = b_act
            if kind == "buy_beacon":
                self._stage = "购买信标"
                return self._buy_beacon(s, bslot)
            self._stage = "买入干员"
            return self.buy(s, bslot)
        self._stage = "自动买装备"
        g_act = self.book.gear_shop_action(s, self.gear_names, self.gear_elites) if gear_ready else None
        if g_act is not None:
            return self._buy_gear(s, g_act[1])
        if self.book.actions and needs_balance(self.cfg) and self.normal(s):
            # 若有命中目标卡的价格偶发没读清，短等 60ms 重扫 1 次再判定，减少误停。
            if any(
                n and n in self.book.actions and s.prices[idx] is None
                for idx, n in enumerate(s.cards)
            ):
                self.wait(0.06)
                fresh = self.read(fast=False)
                if self.normal(fresh):
                    s = fresh
        if (needs_balance(self.cfg) or self._should_buy_gear()) and s.money is None and self.normal(s):
            raise Pause("余额没有读清，资金保护已暂停。")
        self._stage = "选卡决策"
        slot = self.book.candidates(s) if self.book.actions else None
        if slot is None:
            skipped = getattr(self.book, "last_skipped_unaffordable", ())
            if skipped:
                desc = "、".join(f"{n}({p}金)" for n, p in skipped)
                self.log(f"余额 {s.money} 金暂买不起 {desc}，跳过继续免费刷新。")
            else:
                hint = getattr(self.book, "last_skip_hint", None)
                if hint:
                    hkey, hmsg = hint
                    if hkey != self._last_skip_hint_key:
                        self._last_skip_hint_key = hkey
                        self.log(hmsg)
            self._stage = "刷新商店"
            nxt = self.refresh(s)
            self.show(nxt)
            return nxt
        self._last_skip_hint_key = None
        self._stage = "买入干员"
        return self.buy(s, slot)

    def run(self, mode="start", *, until=None):
        try:
            self._stage = "启动自检"
            if self.cfg.get("skip_free_check"):
                self.log("⚠️ 已开启「跳过 FREE 检测直接刷新」：只要刷新按钮未变灰就会继续刷新，请确认已满 328 奇迹。")
            if hasattr(self.w,"park"):
                self.w.park()
            if (self.band is not None and isinstance(self.size, tuple) and len(self.size) == 2
                    and self.size[1] > 0 and self.size[0] / self.size[1] < 1.72
                    and callable(getattr(self.g, "detect_active_viewport", None))):
                # 16:10 / 3:2 屏冷启动前先采一张全图探测上下黑边视口，确保首帧窄带截屏不偏位。
                try:
                    warm_img = self.grab(True)
                    if self.g.detect_active_viewport(warm_img, self.size) is not None:
                        self.band = self.g.band(self.size)
                except Exception:
                    pass
            if hasattr(self.v, "shop_collapsed") and hasattr(self.g, "shop_toggle"):
                try:
                    s = self.settle(timeout=0.55 if self.mode == "实机" else 0.45)
                except Pause:
                    full_img = self.grab(True)
                    if self.v.shop_collapsed(full_img):
                        self.log("开跑自检：检测到商店处于收起状态，正在自动点击展开。")
                        s = self._restore_shop(allow_choice=True)
                        if s is None:
                            s = self.settle()
                    elif self.band is not None:
                        # 若极速窄带截屏在异形屏/缩放下启动失败，先用全图验一次：全图能看清则自动切全图安全模式续跑！
                        full_probe = self.scan(full_img, fast=False, full=True)
                        if full_probe.aligned and full_probe.kind in ("shop", "choice"):
                            self.band = None
                            self.probe = None
                            self.log("开跑自检：检测到当前缩放/屏幕下局部窄带截屏偏移，已自动切回全图安全模式继续运行。")
                            s = self.settle()
                        else:
                            s = self.settle()
                    else:
                        s = self.settle()
            else:
                s = self.settle()
            self.show(s)
            if "确认购买" in s.cards:
                raise Pause("请先退出确认购买，未发送按键。", fatal=True)
            if mode=="refresh":
                self._stage = "刷新商店"
                self.show(self.refresh(s))
                return
            if not (self.book.actions or self.book.active_beacon_targets() or self.book.active_buy_gear()) or not (self.book.allowed or self._prior_temp_protected):
                raise Pause("请启用目标并勾选允许操作的格子。", fatal=True)
            s = self._reconcile_startup(s)
            self._need_post_choice_reconcile = not self.normal(s)
            if not self.book.allowed:
                raise Pause("勾选的工作格里都站着其他干员，已全部自动保护，请先清理或勾选空位后再跑。", fatal=True)
            self.book.assert_valid(s)
            while until is None or self.clock()<until:
                self.w.check()
                try:
                    nxt = self._step(s)
                    if nxt == "STOP":
                        return
                    s = nxt
                except Pause as exc:
                    s = self._self_heal(exc, s)
                if self._made_progress:
                    self._heal_streak = 0
                    self._gear_verify_retry = 0
                    self._gear_live_retry = 0
        finally:
            self.w.release_all()
