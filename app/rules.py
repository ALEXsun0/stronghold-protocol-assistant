"""决策与记账只接收识别结果，不直接调用键鼠。格子编号从 1 开始。"""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field

from contracts import HOTKEY_VKS

SELL, STACK, KEEP = "直接秒卖", "凑精锐后卖", "买战力留精锐"
ACTIONS = (SELL, STACK, KEEP)
COIN_GEAR = "盟约之币"
BEACON_GEAR = "信标"
MIMIC_GEAR = "拟态物质"
SPECIAL_SHOP_GEAR = (COIN_GEAR, BEACON_GEAR, MIMIC_GEAR)
ELITE_PREFIX = "精锐·"
HOLDER_CAP = 2
GEAR_BAR_CAP = 4
MAX_KEEP_TOTAL = 24


def strip_elite(label):
    text = str(label or "").strip()
    if text.startswith(ELITE_PREFIX):
        return text[len(ELITE_PREFIX):], True
    return text, False


def format_elite(name):
    base, _ = strip_elite(name)
    return f"{ELITE_PREFIX}{base}" if base else ""
EARN_MODES = ("off", "mix", "auto", "focus")
SPEED_MODES = ("fast", "steady")
REFRESH_MODES = ("click", "key")
DEFAULT_EARN_TARGETS = (
    {"name": "诗怀雅", "enabled": True, "action": STACK},
    {"name": "黍", "enabled": True, "action": STACK},
    {"name": "逻各斯", "enabled": True, "action": STACK},
)
DEFAULT_HOT_OPERATORS = (
    "诗怀雅", "黍", "逻各斯", "锏", "空弦", "阿米娅",
    "锡人", "山", "可露希尔", "老鲤", "荒芜拉普兰德", "历阵锐枪芬",
    "耀骑士临光", "遥", "帕拉斯", "缪尔赛思",
)
DEFAULT = dict(targets=[], earn_targets=list(deepcopy(DEFAULT_EARN_TARGETS)),
               hot_operators=list(DEFAULT_HOT_OPERATORS),
               earn_mode="off", speed_mode="fast", refresh_mode="click",
               refresh_key="D", sell_key="X", start_hotkey="F8", stop_hotkey="F9",
               use_coin_gear=True, use_mimic_gear=True,
               slots=[], initial={}, locks={}, gear_holders={}, gear_holder_items={},
               keep={}, clear_gear=False,
               buy_gear_enabled=False, buy_gear_min_money=20, buy_keep=[],
               balance=False, low=20, high=40, refill="", collect=False,
               skip_coins=False, skip_free_check=False, limit=200, turbo=True,
               strategy="", stop_money=0, stop_elites=0, stop_bond_999=False,
               bond_caps={}, shop_cal=None, bench_slot_dx=[0] * 10,
               auto_upgrade_6=False, upgrade_buffer=18, vision_warmup=0,
               beacon_enabled=False, beacon_targets=[], beacon_min_money=40,
               beacon_max_stock=2, beacon_hold_without=False)


class Pause(RuntimeError):
    """无法安全继续时，不自动重试输入。fatal=True 表示红线硬停，禁止中途自愈。"""

    def __init__(self, message="", *, fatal=False, stage="", detail=""):
        super().__init__(message)
        self.fatal = bool(fatal)
        self.stage = str(stage or "")
        self.detail = str(detail or "")


def needs_balance(cfg):
    return bool(cfg.get("balance") or cfg.get("earn_mode") in ("auto", "mix")
                or int(cfg.get("stop_money") or 0) > 0 or cfg.get("auto_upgrade_6")
                or cfg.get("beacon_enabled")
                or (cfg.get("buy_gear_enabled") and bool(cfg.get("buy_keep"))))


def live_keep_cap(cfg):
    """当前实际可安全容纳的装备上限 = 装备栏 4 件（预留 1 格周转）+ 备战区装备仓干员数 × 2。"""
    return GEAR_BAR_CAP + len(cfg.get("gear_holders") or {}) * HOLDER_CAP


def _validate_rows(rows, label):
    names = set()
    for row in rows:
        name = row["name"].strip()
        if not name or name in names or row["action"] not in ACTIONS:
            raise ValueError(f"请检查{label}全名、重复项和动作。")
        row["name"] = name
        names.add(name)
        if type(row["enabled"]) is not bool:
            raise ValueError(f"{label}启用状态无效。")


def settings(raw=None):
    cfg = deepcopy(DEFAULT)
    if raw:
        cfg.update(deepcopy({k:v for k,v in raw.items() if k in DEFAULT}))
    _validate_rows(cfg["targets"], "目标")
    _validate_rows(cfg["earn_targets"], "赚金币目标")
    if not isinstance(cfg["hot_operators"], list):
        raise ValueError("常用干员列表格式无效。")
    seen_hot = set()
    clean_hot = []
    for item in cfg["hot_operators"]:
        name = str(item).strip()
        if name and name not in seen_hot:
            seen_hot.add(name)
            clean_hot.append(name)
    cfg["hot_operators"] = clean_hot
    if cfg["earn_mode"] not in EARN_MODES:
        raise ValueError("赚金币模式设置无效。")
    if cfg.get("speed_mode", "fast") not in SPEED_MODES:
        raise ValueError("运行速度档位设置无效。")
    if cfg.get("refresh_mode", "click") not in REFRESH_MODES:
        raise ValueError("刷新方式设置无效。")
    for k, default_key in (("refresh_key", "D"), ("sell_key", "X")):
        val = str(cfg.get(k) or default_key).strip().upper()
        if len(val) != 1 or not ("A" <= val <= "Z"):
            raise ValueError("自定义刷新/售出快捷键必须是单个英文字母（A～Z）。")
        cfg[k] = val
    if cfg["refresh_key"] == cfg["sell_key"]:
        raise ValueError("自定义刷新键与售出键不能相同。")
    for key in ("start_hotkey", "stop_hotkey"):
        value = str(cfg[key]).strip().upper()
        cfg[key] = value if value in HOTKEY_VKS else DEFAULT[key]
    if cfg["start_hotkey"] == cfg["stop_hotkey"]:
        cfg["start_hotkey"], cfg["stop_hotkey"] = DEFAULT["start_hotkey"], DEFAULT["stop_hotkey"]
    raw_caps = cfg.get("bond_caps") or {}
    if not isinstance(raw_caps, dict):
        raise ValueError("自定义盟约层数上限格式无效。")
    clean_caps = {}
    for bname, bval in raw_caps.items():
        bn = str(bname).strip()
        if not bn or bval is None or bval == "":
            continue
        iv = int(bval)
        if iv == 0:
            continue
        if not 1 <= iv <= 999:
            raise ValueError(f"盟约「{bn}」的目标层数上限必须在 1～999 之间。")
        clean_caps[bn] = iv
    cfg["bond_caps"] = clean_caps
    raw_sc = cfg.get("shop_cal")
    if raw_sc is None or raw_sc == {}:
        cfg["shop_cal"] = None
    elif isinstance(raw_sc, dict):
        sw, sh = int(raw_sc.get("w") or 0), int(raw_sc.get("h") or 0)
        sx1, sy1 = float(raw_sc.get("x1") or 0), float(raw_sc.get("y1") or 0)
        sx6, sy6 = float(raw_sc.get("x6") or 0), float(raw_sc.get("y6") or 0)
        if sw < 320 or sh < 240 or (sx6 - sx1) < 100.0 or not (0 <= sx1 < sx6 <= sw) or not (0 <= sy1 <= sh and 0 <= sy6 <= sh):
            raise ValueError("商店手动校位坐标无效，请重新点选第 1 张与第 6 张卡名中心。")
        srx = float(raw_sc["rx"]) if raw_sc.get("rx") is not None else None
        sry = float(raw_sc["ry"]) if raw_sc.get("ry") is not None else None
        if srx is not None and not (0 <= srx <= sw):
            raise ValueError("刷新按钮校位 X 坐标越界。")
        if sry is not None and not (0 <= sry <= sh):
            raise ValueError("刷新按钮校位 Y 坐标越界。")
        cfg["shop_cal"] = {
            "w": sw, "h": sh,
            "x1": round(sx1, 1), "y1": round(sy1, 1),
            "x6": round(sx6, 1), "y6": round(sy6, 1),
            "rx": round(srx, 1) if srx is not None else None,
            "ry": round(sry, 1) if sry is not None else None,
        }
        if raw_sc.get("base_name_y") is not None:
            bny = float(raw_sc["base_name_y"])
            if 920.0 <= bny <= 980.0:
                cfg["shop_cal"]["base_name_y"] = round(bny, 1)
        for fk, lo, hi in (("free_dx", -140.0, 140.0), ("free_dy", -90.0, 90.0)):
            if raw_sc.get(fk) is not None:
                fv = float(raw_sc[fk])
                if abs(fv) >= 0.1:
                    cfg["shop_cal"][fk] = round(max(lo, min(hi, fv)), 1)
    else:
        raise ValueError("商店手动校位格式无效。")
    raw_bdx = cfg.get("bench_slot_dx")
    if not raw_bdx or not isinstance(raw_bdx, (list, tuple)):
        cfg["bench_slot_dx"] = [0] * 10
    else:
        clean_bdx = []
        for idx in range(10):
            try:
                iv = int(round(float(raw_bdx[idx]))) if idx < len(raw_bdx) else 0
            except (TypeError, ValueError):
                iv = 0
            clean_bdx.append(max(-60, min(60, iv)))
        # 与 geometry.BENCH 及徽章检测窗宽(70px)保持一致，严格阻止相邻两格微调后重叠或串读徽章（间距必须 ≥ 75px）
        _bench_x = (310, 415, 522, 626, 735, 840, 945, 1050, 1155, 1260)
        for idx in range(9):
            gap = (_bench_x[idx + 1] + clean_bdx[idx + 1]) - (_bench_x[idx] + clean_bdx[idx])
            if gap < 75:
                raise ValueError(f"第 {idx + 1} 号与第 {idx + 2} 号备战格单格微调重叠过近（{gap}px < 75px），请减小偏移量。")
        cfg["bench_slot_dx"] = clean_bdx
    if cfg.get("strategy", "") not in ("", "gold_99", "stack_999", "ban_yan_999"):
        raise ValueError("一键策略类型无效。")
    for k in ("clear_gear","balance","collect","skip_coins","skip_free_check","turbo","use_coin_gear","use_mimic_gear",
              "buy_gear_enabled","stop_bond_999","auto_upgrade_6","beacon_enabled","beacon_hold_without"):
        if type(cfg[k]) is not bool:
            raise ValueError("开关设置无效。")
    for k in ("low","high","limit","stop_money","stop_elites","upgrade_buffer",
              "vision_warmup","beacon_min_money","beacon_max_stock","buy_gear_min_money"):
        cfg[k] = int(cfg[k])
    if cfg["stop_money"] < 0 or cfg["stop_elites"] < 0 or cfg["upgrade_buffer"] < 0 or cfg["vision_warmup"] < 0:
        raise ValueError("策略停机阈值、升本余量和远见预热值不能小于零。")
    if cfg["buy_gear_min_money"] < 0:
        raise ValueError("自动买装备资金线不能小于零。")
    if cfg["beacon_min_money"] < 0 or not 1 <= cfg["beacon_max_stock"] <= 3:
        raise ValueError("信标冗余资金线不能小于零，最多囤信标数必须在 1～3 之间。")
    raw_bt = cfg.get("beacon_targets") or []
    if not isinstance(raw_bt, list):
        raise ValueError("联机信标发货名单格式无效。")
    clean_bt = []
    seen_bt = set()
    for row in raw_bt:
        if not isinstance(row, dict):
            raise ValueError("联机信标发货条目格式无效。")
        name = str(row.get("name", "")).strip()
        if not name or name in seen_bt:
            raise ValueError("请检查信标发货干员全名和重复项。")
        seen_bt.add(name)
        en = row.get("enabled", True)
        if type(en) is not bool:
            raise ValueError("信标发货启用状态无效。")
        quota = int(row.get("quota", 3))
        sent = int(row.get("sent", 0))
        if quota < 0 or sent < 0:
            raise ValueError("信标发货件数与已发计数不能小于零。")
        clean_bt.append({"name": name, "enabled": en, "quota": quota, "sent": sent})
    cfg["beacon_targets"] = clean_bt
    if cfg["limit"] < 0 or cfg["low"] < 0 or (needs_balance(cfg) and cfg["high"] <= cfg["low"]):
        raise ValueError("刷新上限和低线不能小于零。高线必须大于低线。")
    cfg["slots"] = sorted({int(i) for i in cfg["slots"]})
    for k in ("initial","locks"):
        cfg[k] = {str(int(i)):v.strip() for i,v in cfg[k].items() if v and v.strip()}
    raw_holders = cfg.get("gear_holders") or {}
    if not isinstance(raw_holders, dict):
        raise ValueError("装备仓格号设置无效。")
    clean_holders = {}
    for i, cnt in raw_holders.items():
        slot_num = int(i)
        val = int(cnt)
        if not 1 <= slot_num <= 10 or not 0 <= val <= HOLDER_CAP:
            raise ValueError("装备仓格号必须在 1～10 之间，单格存放件数在 0～2 之间。")
        clean_holders[str(slot_num)] = val
    cfg["gear_holders"] = clean_holders
    raw_holder_items = cfg.get("gear_holder_items") or {}
    if not isinstance(raw_holder_items, dict):
        raise ValueError("装备仓已存物品记录无效。")
    clean_holder_items = {}
    for i, names_list in raw_holder_items.items():
        key = str(int(i))
        if key not in clean_holders or not isinstance(names_list, list):
            continue
        items_clean = [str(x).strip() for x in names_list if str(x).strip()][:clean_holders[key]]
        if items_clean:
            clean_holder_items[key] = items_clean
    cfg["gear_holder_items"] = clean_holder_items
    if any(not 1 <= int(i) <= 10 for i in [*cfg["slots"], *cfg["initial"], *cfg["locks"]]):
        raise ValueError("干员格号必须在 1～10 之间。")
    if set(cfg["initial"]) & set(cfg["locks"]):
        raise ValueError("精锐锁定格无法登记为普通干员。")
    if set(cfg["gear_holders"]) & (set(map(str, cfg["slots"])) | set(cfg["initial"])):
        raise ValueError("装备仓干员必须位于未勾选的保护格，不能同时作为工作格或已登记干员。")
    if any(n > 2 for n in Counter(cfg["initial"].values()).values()):
        raise ValueError("每位干员最多登记两只普通干员。")
    cfg["keep"] = {k.strip():int(v) for k,v in cfg["keep"].items() if int(v) != 0}
    if any(not k or v < 0 for k,v in cfg["keep"].items()) or sum(cfg["keep"].values()) > MAX_KEEP_TOTAL:
        raise ValueError(f"装备保留清单总数不能超过 {MAX_KEEP_TOTAL} 件（装备栏 4 件 + 最多 10 位备战干员各 2 件）。")
    raw_buy_keep = cfg.get("buy_keep") or []
    if not isinstance(raw_buy_keep, list):
        raise ValueError("自动购买装备勾选格式无效。")
    seen_bk = set()
    clean_bk = []
    for item in raw_buy_keep:
        name = str(item).strip()
        if name and name not in seen_bk and name in cfg["keep"] and name not in SPECIAL_SHOP_GEAR:
            seen_bk.add(name)
            clean_bk.append(name)
    cfg["buy_keep"] = clean_bk
    return cfg


def positions(state, value=1):
    return {i for i, v in enumerate(state, 1) if v == value}


def equipment_excess(names, keep, *, skip=(), stored_counts=None, bar_limit=GEAR_BAR_CAP, elites=None):
    """每次只选一个待卖的格子。优先保全精锐装备，综合已存入装备仓件数与装备栏，并保证装备栏最多留 bar_limit 件预留周转格。"""
    retained = Counter(stored_counts or ())
    skip_set = set(skip)
    bar_kept = 0
    elite_flags = tuple(bool(x) for x in elites) if elites is not None else ()
    # 先计入装备栏内的精锐装备，确保超额销毁永远先清普通件而不误删精锐。
    for i, name in enumerate(names, 1):
        if name and name not in skip_set and i - 1 < len(elite_flags) and elite_flags[i - 1]:
            retained[name] += 1
            if retained[name] > keep.get(name, 0):
                return i
            bar_kept += 1
            if bar_limit and bar_kept > bar_limit:
                return i
    for i, name in enumerate(names, 1):
        if name and name not in skip_set and not (i - 1 < len(elite_flags) and elite_flags[i - 1]):
            retained[name] += 1
            if retained[name] > keep.get(name, 0):
                return i
            bar_kept += 1
            if bar_limit and bar_kept > bar_limit:
                return i
    return None


@dataclass
class Ledger:
    cfg: dict
    item_meta: dict = field(default_factory=dict)
    held: dict = field(default_factory=dict, init=False)
    locked: dict = field(default_factory=dict, init=False)
    holders: dict = field(default_factory=dict, init=False)
    holder_items: dict = field(default_factory=dict, init=False)
    pending: dict = field(default_factory=dict, init=False)
    reserved: set = field(default_factory=set, init=False)
    protected: bool = False

    def __post_init__(self):
        self.allowed = set(self.cfg['slots'])
        self.held = {int(i):v for i,v in self.cfg['initial'].items()}
        self.locked = {int(i):v for i,v in self.cfg['locks'].items()}
        self.holders = {int(i):int(v) for i,v in self.cfg.get('gear_holders',{}).items()}
        self.holder_items = {int(i):list(v) for i,v in self.cfg.get('gear_holder_items',{}).items()}
        self.earn_mode = self.cfg['earn_mode']
        self.main_actions = {r['name']:r['action'] for r in self.cfg['targets'] if r['enabled']}
        self.earn_actions = {r['name']:r['action'] for r in self.cfg['earn_targets'] if r['enabled']}
        self.beacon_enabled = bool(self.cfg.get("beacon_enabled"))
        self.beacon_min_money = int(self.cfg.get("beacon_min_money", 40))
        self.beacon_max_stock = int(self.cfg.get("beacon_max_stock", 2))
        self.beacon_hold_without = bool(self.cfg.get("beacon_hold_without"))
        self.beacon_rows = [dict(r) for r in self.cfg.get("beacon_targets", ())]
        self.use_mimic_gear = bool(self.cfg.get("use_mimic_gear", True))
        self.vision_warmup_active = int(self.cfg.get("vision_warmup") or 0) > 0
        self._rebuild_actions()

    @property
    def vision_warmup_active(self):
        # 切换模式保留原策略配置与 KEEP 名单，仅混合模式有可用远见干员时预热。
        return (self._warmup_pending and self.earn_mode == "mix"
                and any(n in self.earn_actions and n not in self.reserved for n in ("黍", "逻各斯")))

    @vision_warmup_active.setter
    def vision_warmup_active(self, active):
        self._warmup_pending = bool(active)

    def _rebuild_actions(self):
        if self.earn_mode == "focus":
            self.actions = dict(self.earn_actions)
            order = list(self.earn_actions)
        elif self.earn_mode in ("auto", "mix"):
            self.actions = {**self.earn_actions, **self.main_actions}
            order = list(self.main_actions) + [n for n in self.earn_actions if n not in self.main_actions]
        else:
            self.actions = dict(self.main_actions)
            order = list(self.main_actions)
        self.rank = {name:i for i,name in enumerate(order)}

    def drop_vision_earners(self, names=("黍", "逻各斯")):
        """远见满 999 后移出不再产出远见金币的运营干员（保留主目标设置不动）。"""
        dropped = [n for n in names if n in self.earn_actions]
        if not dropped:
            return []
        for n in dropped:
            self.earn_actions.pop(n, None)
        self._rebuild_actions()
        return dropped

    def has_stack_targets(self):
        return any(act in (STACK, KEEP) for name, act in self.actions.items() if name not in self.reserved)

    def _is_short_on_money(self, scene):
        if self.vision_warmup_active or self.protected:
            return True
        if self.earn_mode in ("auto", "mix") and scene.money is not None and scene.money < self.cfg["low"]:
            return True
        if self.earn_mode == "off" and self.cfg.get("balance") and scene.money is not None and scene.money < self.cfg["low"]:
            return True
        return False

    def mimic_target_slot(self, scene, *, vision_capped=False):
        """拟态物质助三连：挑选最优先触发 3 合 1 的备战区对子（缺钱先运营、不缺钱先主目标、远见999避开黍/逻各斯）。"""
        if not self.use_mimic_gear or not self.has_stack_targets():
            return None
        pair_map = {}
        for slot, name in self.held.items():
            if (name not in self.actions or name in self.reserved
                    or self.actions[name] not in (STACK, KEEP)):
                continue
            if slot not in self.allowed or slot in self.locked or slot in self.holders:
                continue
            if not (1 <= slot <= len(scene.bench) and scene.bench[slot - 1] == 1):
                continue
            pair_map.setdefault(name, []).append(slot)
        pairs = {n: slots for n, slots in pair_map.items() if len(slots) == 2}
        if not pairs:
            return None
        earn_order = {"逻各斯": 0, "黍": 1, "诗怀雅": 2}
        earn_cands = [n for n in pairs if self.earn_mode != "off" and n in self.earn_actions
                      and not (vision_capped and n in ("黍", "逻各斯"))]
        main_cands = [n for n in pairs if n in self.main_actions]
        short = self._is_short_on_money(scene)

        if self.earn_mode == "focus" or short:
            if not earn_cands:
                return None
            chosen = min(earn_cands, key=lambda n: (earn_order.get(n, 10), self.rank.get(n, 999)))
            return max(pairs[chosen])

        if main_cands:
            chosen = min(main_cands, key=lambda n: self.rank.get(n, 999))
            return max(pairs[chosen])

        # 无主目标对子时，若仍在刷钱区间（或备战区只剩 <=1 空位需解堵）顺手给运营对子提速
        in_earn_zone = (self.earn_mode == "mix" and (scene.money is None or scene.money < self.cfg["high"]))
        tight_bench = len(self.open_slots(scene)) <= 1
        if earn_cands and (in_earn_zone or tight_bench):
            chosen = min(earn_cands, key=lambda n: (earn_order.get(n, 10), self.rank.get(n, 999)))
            return max(pairs[chosen])
        return None

    def mimic_shop_action(self, scene, gear_names, *, vision_capped=False):
        """有对子立刻买。否则最多预囤一件，运营时留一张干员的钱，平时按原资金线。"""
        if not self.use_mimic_gear or not self.has_stack_targets() or scene.kind != "shop":
            return None
        if not scene.cards or scene.cards[0] != MIMIC_GEAR:
            return None
        price = scene.prices[0] if scene.prices else None
        if scene.money is None or price is None or scene.money < price:
            return None
        mimic_slots = [i for i, gn in enumerate(gear_names) if scene.gear[i] == 1 and gn == MIMIC_GEAR]
        if len(mimic_slots) >= 1:
            return None
        if self.mimic_target_slot(scene, vision_capped=vision_capped) is not None:
            return ("buy_mimic", 0) if scene.gear.count(0) >= 1 else None
        if scene.gear.count(0) < 2:
            return None
        # 预热和低线保护都在刷运营干员。排除已完成、远见封顶或被主目标覆盖为秒卖的项。
        if self.earn_mode != "off" and any(
            action in (STACK, KEEP) and self.actions.get(name) in (STACK, KEEP)
            and name not in self.reserved
            and not (vision_capped and name in ("黍", "逻各斯"))
            for name, action in self.earn_actions.items()
        ):
            return ("buy_mimic", 0) if scene.money >= price + 4 else None
        if self._is_short_on_money(scene) or not any(
            name in self.main_actions and name not in self.reserved and action in (STACK, KEEP)
            for name, action in self.actions.items()
        ):
            return None
        floor = max((self.cfg["low"] + price) if needs_balance(self.cfg) else 12, 12)
        if scene.money >= floor:
            return ("buy_mimic", 0)
        return None

    def merge_mimic(self, before, after, name):
        """拟态物质触发 3 合 1 时，游戏会销毁原两格并将新精锐落到最右空位或原两格之一。"""
        prior = {i for i, v in self.held.items() if v == name}
        if len(prior) != 2 or self.actions.get(name) not in (STACK, KEEP):
            raise Pause("出现预期外的拟态物质精锐合成，等待核对。")
        available = positions(before.bench, 0)
        dest = max(available) if available else None
        possible = prior | ({dest} if dest is not None else set())
        occupied = positions(after.bench)
        lost = (positions(before.bench) - prior) - occupied
        lost_real = (lost & self.allowed) | {k for k in lost if after.bench[k - 1] == 0}
        if lost_real or len(possible & occupied) != 1:
            raise Pause("无法确认拟态物质合成后精锐所在格，未按 X。")
        slot = next(iter(possible & occupied))
        self.permit(slot)
        for i in prior:
            self.held.pop(i)
        if self.actions[name] == KEEP:
            self.locked[slot] = name
            self.reserved.add(name)
        else:
            self.pending[slot] = (name, "待卖精锐")
        return slot

    def active_beacon_targets(self):
        if not self.beacon_enabled:
            return {}
        return {
            r["name"]: r for r in self.beacon_rows
            if r.get("enabled") and (int(r.get("quota", 0)) == 0 or int(r.get("sent", 0)) < int(r.get("quota", 0)))
        }

    def record_beacon_sent(self, name):
        for r in self.beacon_rows:
            if r["name"] == name:
                r["sent"] = int(r.get("sent", 0)) + 1
                return r["sent"], int(r.get("quota", 0))
        return 1, 0

    def beacon_shop_action(self, scene, gear_names):
        """联机信标批发：有冗余资金且仍有发货配额时，决定买信标或买待发干员。"""
        active = self.active_beacon_targets()
        if not active or scene.kind != "shop" or scene.money is None or scene.money < self.beacon_min_money:
            return None
        beacon_slots = [i for i, gn in enumerate(gear_names) if scene.gear[i] == 1 and gn == BEACON_GEAR]
        # 1) 优先在商店第 1 槽囤信标（始终为装备栏预留至少 1 格周转空位）
        if (scene.cards[0] == BEACON_GEAR
                and len(beacon_slots) < self.beacon_max_stock
                and scene.gear.count(0) >= 2
                and scene.prices[0] is not None and scene.money >= scene.prices[0]):
            return ("buy_beacon", 0)
        # 2) 商店出现待发干员：默认先囤信标再买秒发；若勾选无信标先暂存且空位充裕则最多暂存 1 只
        open_cnt = len(self.open_slots(scene))
        if open_cnt < 2:
            return None
        can_buy_op = bool(beacon_slots) or (self.beacon_hold_without and open_cnt >= 3)
        if not can_buy_op:
            return None
        for i, n in enumerate(scene.cards):
            if n not in active or n in self.actions:
                continue
            if self.count(n) >= 1:
                continue
            if scene.prices[i] is not None and scene.money >= scene.prices[i]:
                return ("buy_beacon_op", i)
        return None

    def can_hold_beacon_op(self, scene=None, gear_names=()):
        """是否允许在备战区暂存待发货干员（手里已有信标，或显式开启「无信标提前囤干员」）。"""
        if not self.active_beacon_targets():
            return False
        if self.beacon_hold_without:
            return True
        return any(
            gn == BEACON_GEAR and (scene is None or (i < len(scene.gear) and scene.gear[i] == 1))
            for i, gn in enumerate(gear_names)
        )

    def snapshot(self):
        return dict(initial={str(i):v for i,v in self.held.items()},
                    locks={str(i):v for i,v in self.locked.items()},
                    gear_holders={str(i):v for i,v in sorted(self.holders.items())},
                    gear_holder_items={str(i):list(v) for i,v in sorted(self.holder_items.items()) if v},
                    beacon_targets=[dict(r) for r in self.beacon_rows])

    def stored_gear_counts(self):
        counts = Counter()
        for items in self.holder_items.values():
            for raw in items:
                base, _ = strip_elite(raw)
                if base:
                    counts[base] += 1
        return counts

    def stored_gear_split(self, name):
        """返回装备仓内指定装备的 (精锐件数, 普通件数)。"""
        elites = normals = 0
        for items in self.holder_items.values():
            for raw in items:
                base, is_elite = strip_elite(raw)
                if base == name:
                    if is_elite:
                        elites += 1
                    else:
                        normals += 1
        return elites, normals

    def gear_can_merge(self, name):
        info = self.item_meta.get(name) or {}
        return bool(info.get("can_merge"))

    def gear_in_shop(self, name):
        info = self.item_meta.get(name)
        return True if info is None else bool(info.get("in_shop", True))

    def active_buy_gear(self):
        if not self.cfg.get("buy_gear_enabled"):
            return set()
        return {
            n for n in self.cfg.get("buy_keep", ())
            if self.cfg["keep"].get(n, 0) > 0
            and n not in SPECIAL_SHOP_GEAR
            and self.gear_in_shop(n)
        }

    def should_store_gear_item(self, name, *, is_elite=False):
        if not name or name in SPECIAL_SHOP_GEAR:
            return False
        goal = self.cfg["keep"].get(name, 0)
        if goal <= 0:
            return False
        s_elites, s_normals = self.stored_gear_split(name)
        if self.gear_can_merge(name) and is_elite:
            return s_elites < goal
        return (s_elites + s_normals) < goal

    def find_normal_holder_gear(self, name):
        for slot in sorted(self.holder_items):
            for raw in self.holder_items[slot]:
                base, is_elite = strip_elite(raw)
                if base == name and not is_elite:
                    return slot
        return None

    def consume_normal_holder_gear(self, name):
        """2 合 1 触发时，从备战区装备仓移走被吸走的 1 件普通装备并减 1 格占用。"""
        slot = self.find_normal_holder_gear(name)
        if slot is None:
            return None
        items = self.holder_items.get(slot, [])
        for idx, raw in enumerate(items):
            base, is_elite = strip_elite(raw)
            if base == name and not is_elite:
                items.pop(idx)
                break
        if not items:
            self.holder_items.pop(slot, None)
        if slot in self.holders:
            self.holders[slot] = max(0, self.holders[slot] - 1)
        return slot

    def gear_shop_action(self, scene, gear_names, gear_elites=()):
        """资金充足时自动买商店 1 号位勾选的保留装备（可 2 合 1 装备按最终精锐成品件数计）。"""
        active = self.active_buy_gear()
        if not active or scene.kind != "shop" or not scene.cards:
            return None
        name = scene.cards[0]
        if name not in active:
            return None
        if self._is_short_on_money(scene):
            return None
        price = scene.prices[0] if scene.prices else None
        min_money = int(self.cfg.get("buy_gear_min_money", 20))
        if scene.money is None or price is None or scene.money < max(min_money, price):
            return None
        goal = self.cfg["keep"].get(name, 0)
        s_elites, s_normals = self.stored_gear_split(name)
        b_elites = sum(
            1 for i, gn in enumerate(gear_names)
            if i < len(scene.gear) and scene.gear[i] == 1 and gn == name
            and i < len(gear_elites) and gear_elites[i]
        )
        b_normals = sum(
            1 for i, gn in enumerate(gear_names)
            if i < len(scene.gear) and scene.gear[i] == 1 and gn == name
            and not (i < len(gear_elites) and gear_elites[i])
        )
        can_merge = self.gear_can_merge(name)
        if can_merge:
            if s_elites + b_elites >= goal:
                return None
        else:
            if s_elites + s_normals + b_elites + b_normals >= goal:
                return None
        will_merge_bar = can_merge and b_normals >= 1
        will_merge_holder = can_merge and not will_merge_bar and s_normals >= 1
        # 动态容量硬上限：已占用装备格（装备仓 + 装备栏内保留装备）达到 4 + 装备仓×2 后，
        # 只允许买能立刻 2 合 1 精锐（净占格 +0）的第 2 件，绝不再买新增占格装备防溢出浪费金币。
        if not (will_merge_bar or will_merge_holder):
            bar_kept = sum(
                1 for i, gn in enumerate(gear_names)
                if i < len(scene.gear) and scene.gear[i] == 1 and gn
                and gn not in SPECIAL_SHOP_GEAR and self.cfg["keep"].get(gn, 0) > 0
            )
            owned_slots = sum(self.holders.values()) + bar_kept
            if owned_slots >= live_keep_cap(self.cfg):
                return None
        empty_gear = scene.gear.count(0)
        has_holder_room = self.next_gear_holder(scene) is not None
        if will_merge_bar or will_merge_holder or has_holder_room:
            if empty_gear < 1:
                return None
        else:
            if empty_gear < 2:
                return None
        return ("buy_gear", 0)

    def next_gear_holder(self, scene):
        for slot in sorted(self.holders):
            if self.holders[slot] < HOLDER_CAP and scene.bench[slot - 1] == 1:
                return slot
        return None

    def record_stored_gear(self, slot, name, *, is_elite=False):
        count = min(HOLDER_CAP, self.holders.get(slot, 0) + 1)
        self.holders[slot] = count
        if name:
            label = format_elite(name) if is_elite else strip_elite(name)[0]
            items = self.holder_items.setdefault(slot, [])
            items.append(label)
            del items[HOLDER_CAP:]
        return count

    def mark_holder_full(self, slot):
        if slot in self.holders:
            self.holders[slot] = HOLDER_CAP

    def assert_valid(self, scene):
        if len(scene.bench)!=10:
            raise Pause("没能对齐或认清 10 个干员格，已暂停。")
        # 非工作格隔离：仅严格要求已勾选的工作格为明确的 0/1；未勾选的保护格偶发特效遮挡(-1)放行不卡停。
        if any(scene.bench[i - 1] not in (0, 1) for i in self.allowed):
            raise Pause("勾选的工作格未能认清，已暂停。")
        present = positions(scene.bench)
        empty = positions(scene.bench, 0)
        expected_work = set(self.held) | set(self.pending) | (set(self.locked) & self.allowed)
        if not expected_work <= present:
            raise Pause(f"整备区与记录不符，请核对 {sorted(expected_work - present)} 号格。")
        locked_empty = (set(self.locked) - self.allowed) & empty
        if locked_empty:
            raise Pause(f"整备区与记录不符，请核对 {sorted(locked_empty)} 号格。")
        holders_empty = set(self.holders) & empty
        if holders_empty:
            raise Pause(f"装备仓干员格 {sorted(holders_empty)} 当前为空，请核对整备区。")
        if not (set(self.held) | set(self.pending)) <= self.allowed:
            raise Pause("已有登记落在未勾选的格子，请核对。")
        if set(self.locked) & (set(self.pending) | set(self.held)):
            raise Pause("锁定格与记录冲突，已停止。")
        if set(self.holders) & (self.allowed | set(self.held) | set(self.pending)):
            raise Pause("装备仓干员与工作格冲突，已停止。")

    def open_slots(self, scene):
        return positions(scene.bench,0) & self.allowed - self.locked.keys()

    def work_capacity(self, scene):
        """可用于凑精锐与买卖周转的工作格总数（空的可操作格 + 已持有 + 待卖即将腾出的格）。"""
        return len(self.open_slots(scene)) + len(self.held) + len(self.pending)

    def max_stack_kinds(self, scene):
        """抽屉原理防卡死上限：最多同时在手「工作格 - 2」种凑精锐干员。"""
        return max(0, self.work_capacity(scene) - 2)

    def landing(self, scene):
        self.assert_valid(scene)
        available = positions(scene.bench,0)
        if not available:
            raise Pause("整备区已满，没有安全的买入落点。")
        dest = max(available)
        if any(scene.bench[i - 1] == -1 for i in range(dest + 1, 11)):
            raise Pause("落点右侧的非工作格未认清，无法确认安全落点，已暂停。")
        self.permit(dest)
        return dest

    def permit(self,i):
        if i not in self.allowed or i in self.locked:
            raise Pause(f"{i} 号格未勾选或已锁定，已停止。")

    def count(self,name):
        return list(self.held.values()).count(name)

    def can_register_normal(self, name, scene, gear_names):
        """开跑盘点与三连纠偏共用同一套普通干员留存规则。"""
        count = self.count(name)
        return (self.actions.get(name) in (STACK, KEEP) and count < 2) or (
            count == 0 and name in self.active_beacon_targets()
            and self.can_hold_beacon_op(scene, gear_names)
        )

    def _protected_targets(self, money):
        names = [n for n in self.earn_actions if n not in self.reserved]
        refill = self.cfg["refill"]
        if not names and refill in self.main_actions and refill not in self.reserved:
            names.append(refill)
        # 自动运营的保护可延续到高线，但仅低线以下放行可立刻合成卖出的主目标。
        if money < self.cfg["low"] and not self.vision_warmup_active:
            names.extend(n for n in self.main_actions
                         if n not in self.reserved and n not in names
                         and self.actions[n] == STACK and self.count(n) == 2)
        if not names:
            raise Pause("已低于低线，请在「卫戍运营」启用运营干员。")
        return names

    def candidates(self, scene, choice=False, *, gear_names=(), exclude_choice=()):
        self.landing(scene)
        self.last_skipped_unaffordable = ()
        self.last_skip_hint = None
        all_names = [n for n in self.actions if n not in self.reserved]
        held_kinds = set(self.held.values())
        cap = self.max_stack_kinds(scene)
        if choice:
            if (scene.kind == "choice" and not any(scene.cards[:3]) and all(scene.cards[3:])
                    and tuple(scene.prices) == (None, None, None, 0, 0, 0)):
                choice_slots = (3, 4, 5)
            elif (scene.kind == "choice" and not any(scene.cards[:4]) and all(scene.cards[4:])
                    and tuple(scene.prices) == (None, None, None, None, 0, 0)):
                choice_slots = (4, 5)
            else:
                raise Pause("免费选卡尚未确认完整姓名和零费标记。")
            # 在目标、信标及兜底选择之前统一排除已保留的主力。
            choice_slots = tuple(i for i in choice_slots if scene.cards[i] not in exclude_choice)
            if not choice_slots:
                raise Pause("免费招募均为受保护的主力，已暂停核对。", fatal=True)
            # 三选一 / 信标二选一也不能破坏动态坑位上限；仅余 1 个空位时只拿能立刻三连或直接秒卖的目标。
            only_one = len(self.open_slots(scene)) <= 1
            main_stack = {
                n for n in self.main_actions
                if n not in self.reserved and self.actions.get(n) not in (None, SELL)
            }
            reserve_main_choice = (
                self.earn_mode == "mix" and not self.protected and cap >= 1
                and bool(main_stack) and not (held_kinds & main_stack)
                and len(held_kinds) >= cap - 1
            )
            def _choice_ok(n):
                if n not in all_names:
                    return False
                if self.actions[n] == SELL:
                    return True
                if only_one:
                    return self.count(n) == 2
                if n in held_kinds:
                    return True
                if len(held_kinds) >= cap:
                    return False
                return not reserve_main_choice or n in self.main_actions
            ids = [i for i in choice_slots if _choice_ok(scene.cards[i])]
            if not ids:
                # 仅当手里已有信标（或显式开启无信标提前囤）时，三选一才白嫖暂存发货干员，避免无信标时白白占死工作格。
                b_active = self.active_beacon_targets()
                if b_active and not only_one and self.can_hold_beacon_op(scene, gear_names):
                    b_ids = [i for i in choice_slots if scene.cards[i] in b_active and self.count(scene.cards[i]) == 0]
                    if b_ids:
                        return b_ids[0]
                # 优先挑一张“非目标（招募后立刻秒卖）”的卡，且无信标时优先避开发货干员，避免误囤或误导观感。
                sellable = [i for i in choice_slots
                            if scene.cards[i] not in self.reserved and scene.cards[i] not in all_names]
                if sellable:
                    non_beacon = [i for i in sellable if scene.cards[i] not in b_active]
                    return non_beacon[0] if non_beacon else sellable[0]
                first_slot = choice_slots[0]
                if scene.cards[first_slot] in self.reserved:
                    raise Pause("第一张奖励是已完成的战力目标，等待核对。")
                return first_slot
            main_set = {n for n in self.main_actions if n not in self.reserved}
            return min(ids, key=lambda i: (self.count(scene.cards[i]) != 2,
                     self.actions[scene.cards[i]] == SELL,
                     (self.earn_mode == "mix" and scene.cards[i] not in main_set),
                     self.count(scene.cards[i]) == 0,
                     self.rank[scene.cards[i]], i))
        if self.earn_mode == "focus":
            names = [n for n in self.earn_actions if n not in self.reserved]
            if not names:
                raise Pause("没有启用的卫戍运营目标，已暂停。")
            if self.cfg["balance"] and scene.money is None:
                raise Pause("余额没有读清，资金保护已暂停。")
        elif self.earn_mode == "mix":
            if scene.money is None:
                raise Pause("余额没有读清，资金保护已暂停。")
            main_names = [n for n in self.main_actions if n not in self.reserved]
            earn_names = [n for n in self.earn_actions if n not in self.reserved]
            if not main_names and not earn_names:
                raise Pause("没有启用的主目标或卫戍运营干员，已暂停。")
            if self.vision_warmup_active:
                self.protected = True
                names = [n for n in earn_names if n in ("黍", "逻各斯")]
            elif scene.money < self.cfg["low"]:
                self.protected = True
                names = self._protected_targets(scene.money)
            elif scene.money >= self.cfg["high"]:
                self.protected = False
                names = main_names
                if not names:
                    raise Pause("已达到高线停赚，且没有启用的主目标，已暂停。")
                leftover_pairs = [n for n in earn_names
                                  if n not in names and self.count(n) == 2 and self.actions[n] != SELL]
                if leftover_pairs:
                    names = names + leftover_pairs
            else:
                self.protected = False
                names = list(dict.fromkeys(main_names + earn_names))
        elif self.earn_mode == "auto":
            if scene.money is None:
                raise Pause("余额没有读清，资金保护已暂停。")
            if scene.money < self.cfg["low"]:
                self.protected = True
            elif scene.money >= self.cfg["high"]:
                self.protected = False
            if self.protected:
                names = self._protected_targets(scene.money)
            else:
                names = [n for n in self.main_actions if n not in self.reserved]
                if not names:
                    raise Pause("没有启用的目标，已暂停。")
                # 钱涨回高线切回主目标时，若备战区还留有 2 只运营干员对子，顺手补第 3 只合精锐清位。
                leftover_pairs = [n for n in self.earn_actions
                                  if n not in self.reserved and n not in names
                                  and self.count(n) == 2 and self.actions[n] != SELL]
                if leftover_pairs:
                    names = names + leftover_pairs
        else:
            names = [n for n in self.main_actions if n not in self.reserved]
            if not names:
                raise Pause("没有启用的目标，已暂停。")
            if self.cfg["balance"]:
                if scene.money is None:
                    raise Pause("余额没有读清，资金保护已暂停。")
                if scene.money < self.cfg["low"]:
                    self.protected=True
                elif scene.money >= self.cfg["high"]:
                    self.protected=False
                if self.protected:
                    names=[n for n in names if n==self.cfg["refill"]]
                    if not names:
                        raise Pause(
                            f"已低于低线（当前 {scene.money} 金，低线 {self.cfg['low']} 金）。"
                            "运营已关闭，独立余额保护已暂停购买。请在「卫戍运营」选择已启用的补金币主目标，"
                            "或手动补到低线后重新开始。"
                        )
        pre_cap_names = list(names)
        if len(self.open_slots(scene))<=1:
            ready=[n for n in names if self.count(n)==2 and self.actions[n]!=SELL]
            if not ready and self.earn_mode in ("auto", "mix"):
                ready=[n for n in all_names if self.count(n)==2 and self.actions[n]!=SELL]
            names=ready
            if not names:
                raise Pause("仅余 1 个可用空位，当前没有能立刻三连的目标。")
        else:
            # 动态防卡死限流：同时在手的凑精锐干员种数不超过「可用工作格 - 2」，直接秒卖不受限。
            # 边刷边运营模式在空位紧张且尚未养任何主目标时，把最后 1 个可新开凑精锐名额优先留给主目标。
            main_stack = {n for n in self.main_actions if n not in self.reserved and n in names and self.actions[n] != SELL}
            reserve_main = (
                self.earn_mode == "mix" and not self.protected and cap >= 1
                and bool(main_stack) and not (held_kinds & main_stack)
                and len(held_kinds) >= cap - 1
            )
            names = [n for n in names
                     if self.actions[n] == SELL or n in held_kinds
                     or (len(held_kinds) < cap and (not reserve_main or n in self.main_actions))]
            if not names:
                raise Pause("当前可用空位不足 3 格，无法安全新开凑精锐目标（凑精锐最少需留 3 个工作格）。")
        ids=[i for i,n in enumerate(scene.cards) if n in names]
        if not ids:
            # 商店里实际出现了目标干员但被防卡死坑位上限或资金保护跳过时，记录明确原因供播报提示一次。
            cap_blocked = list(dict.fromkeys(c for c in scene.cards if c and c in pre_cap_names and c not in names))
            if cap_blocked:
                cap_n = self.work_capacity(scene)
                held_txt = "、".join(sorted(held_kinds)) or "现有目标"
                skip_txt = "、".join(cap_blocked)
                if len(self.open_slots(scene)) <= 1:
                    self.last_skip_hint = (
                        ("only_one", cap_n, tuple(sorted(held_kinds))),
                        f"当前仅余 1 个空位，正等现有对子凑精锐腾空，暂跳过「{skip_txt}」。",
                    )
                elif len(held_kinds) >= cap:
                    self.last_skip_hint = (
                        ("cap", cap_n, tuple(sorted(held_kinds))),
                        f"当前仅 {cap_n} 个工作格（最多同时养 {cap} 种凑精锐防卡死），正专心凑「{held_txt}」，暂跳过「{skip_txt}」；腾出更多空位可同时买多种。",
                    )
                else:
                    self.last_skip_hint = (
                        ("reserve_main", cap_n, tuple(sorted(held_kinds))),
                        f"当前工作格较紧（{cap_n} 格），已为叠层主目标预留最后 1 个坑位，暂跳过运营干员「{skip_txt}」。",
                    )
            elif self.protected:
                prot_blocked = list(dict.fromkeys(
                    c for c in scene.cards if c and c in self.main_actions and c not in self.reserved and c not in names
                ))
                if prot_blocked:
                    skip_txt = "、".join(prot_blocked)
                    if self.vision_warmup_active:
                        self.last_skip_hint = (
                            ("warmup",),
                            f"远见预热中（目标 {self.cfg['vision_warmup']} 层），暂跳过主目标「{skip_txt}」，优先买逻各斯或黍。",
                        )
                    else:
                        self.last_skip_hint = (
                            ("low_money", self.cfg["low"]),
                            f"当前余额 {scene.money} 金，资金保护中，优先补金币，暂跳过主目标「{skip_txt}」。",
                        )
            return None
        if needs_balance(self.cfg):
            if scene.money is None:
                raise Pause("余额没有读清，资金保护已暂停。")
            affordable = [i for i in ids if scene.prices[i] is not None and scene.money >= scene.prices[i]]
            unpriced = [i for i in ids if scene.prices[i] is None]
            if affordable:
                ids = affordable
            elif unpriced:
                # 卫戍协议所有干员单卡最高原价为 6 金；若余额已清晰读出且 ≥15 金（远超单卡最高价），
                # 偶发卡价数字被光晕/偏移遮挡时安全放行购买，彻底避免手里 70+ 金还死卡不买！
                if scene.money is not None and scene.money >= 15:
                    ids = unpriced
                else:
                    slots_txt = "、".join(str(i + 1) for i in unpriced)
                    raise Pause(f"价格不清或余额不足，未购买（第 {slots_txt} 槽卡价未读清，当前余额 {scene.money} 金）。")
            else:
                # 确认价格清晰但暂买不起该高费卡：只要还有 FREE（或已显式开启跳过 FREE 检测）且手里 >=2 金，跳过继续免费刷新。
                free_ready = scene.enabled and (scene.free >= 0.90 or bool(self.cfg.get("skip_free_check")))
                if free_ready and scene.money is not None and scene.money >= 2:
                    self.last_skipped_unaffordable = tuple((scene.cards[i], scene.prices[i]) for i in ids)
                    return None
                raise Pause("价格不清或余额不足，未购买。")
        main_set = {n for n in self.main_actions if n not in self.reserved}
        return min(ids,key=lambda i:(self.count(scene.cards[i])!=2,
                                     (self.earn_mode == "mix" and scene.cards[i] not in main_set),
                                     self.count(scene.cards[i])==0,
                                     self.rank[scene.cards[i]],i))

    def place(self,slot,name,source,*,hold_beacon=True):
        self.permit(slot)
        if not name or slot in self.pending or slot in self.held:
            raise Pause("新增干员的来源或落点不清，未执行卖出。")
        if hold_beacon and name in self.active_beacon_targets() and name not in self.actions and self.count(name) == 0:
            self.held[slot] = name
            return
        action=self.actions.get(name,SELL)
        if name in self.reserved or self.count(name)>=2:
            raise Pause("需要核对本次新增是否触发合成。")
        if action==SELL:
            self.pending[slot]=(name,source)
        else:
            self.held[slot]=name

    def merge(self,before,after,name,dest):
        """用原来的两格和预测落点共同约束精锐位置。"""
        prior={i for i,v in self.held.items() if v==name}
        if len(prior)!=2 or self.actions.get(name) not in (STACK,KEEP):
            raise Pause("出现预期外的精锐合成，等待核对。")
        possible = prior | {dest}
        occupied = positions(after.bench)
        lost = (positions(before.bench) - prior) - occupied
        lost_real = (lost & self.allowed) | {k for k in lost if after.bench[k - 1] == 0}
        if lost_real or len(possible & occupied) != 1:
            raise Pause("无法确认合成后精锐所在格，未按 X。")
        slot=next(iter(possible & occupied))
        self.permit(slot)
        for i in prior:
            self.held.pop(i)
        if self.actions[name]==KEEP:
            self.locked[slot]=name
            self.reserved.add(name)
        else:
            self.pending[slot]=(name,"待卖精锐")
        return slot
