"""卫戍协议 3 套一键预设策略定义与配置生成器（纯数据逻辑，不直接触发键鼠）。"""
from __future__ import annotations

from copy import deepcopy

from .rules import STACK, settings

STRATEGY_IDS = ("", "gold_99", "stack_999", "ban_yan_999")

STRATEGY_META = (
    {
        "id": "gold_99",
        "name": "一键 99 金币",
        "badge": "5本起 · 不ban炎",
        "summary": "自动用诗怀雅 / 黍 / 逻各斯快速刷满 99 金币并自动清尾停机（逻各斯被 ban 也不影响）。",
        "min_tier": 5,
        "ban_yan": False,
        "allow_custom_stackers": False,
        "allow_auto_upgrade": False,
        "warning": "",
        "conditions": [
            "投资人达到 100 层（<获得时> 触发 3 次）",
            "奇迹 ≥ 328 层（刷新后 100% 概率获得免费刷新）",
            "游戏内「炎」盟约未被 ban",
            "商店至少 5 本，并具备最低启动资金与 ≥3 个可用空位",
        ],
    },
    {
        "id": "stack_999",
        "name": "一键 999 叠层",
        "badge": "5本自动升6 / 6本直叠",
        "summary": "边赚金币边倒卖自定义 <获得时> 叠层干员（如锏）；5 本开局若目标在 6 本，攒够升级余量后自动双击升 6 本。",
        "min_tier": 5,
        "ban_yan": False,
        "allow_custom_stackers": True,
        "allow_auto_upgrade": True,
        "warning": "",
        "conditions": [
            "投资人达到 100 层 · 奇迹 ≥ 328 层（100% 免费刷新）",
            "游戏内「炎」盟约未被 ban（边用诗怀雅/黍/逻各斯回血边叠层）",
            "5 本开局且目标为 6 阶干员时，攒够「升级费 + 安全余量」自动双击升级 6 本",
            "具备最低启动资金与充足工作空位（建议 ≥4 格）",
        ],
    },
    {
        "id": "ban_yan_999",
        "name": "ban 炎一键 999 叠层",
        "badge": "6本起 · 先冲150远见",
        "summary": "炎被 ban 时开局先专买 6 本逻各斯冲到 150 远见（降价至 2 金），再解锁并刷自定义叠层干员（如锏）；0 远见最低仅需 6 金即可启动。",
        "min_tier": 6,
        "ban_yan": True,
        "allow_custom_stackers": True,
        "allow_auto_upgrade": False,
        "warning": "⚠️ ban 炎特别提示：无法使用诗怀雅/黍，开局自动先专买 6 本「逻各斯」冲满 150 远见（0 远见最低 6 金起跑、80 远见 5 金、150 远见 2 金），达标后再买目标干员；【远见】满 999 后自动停买逻各斯防倒亏。",
        "conditions": [
            "投资人达到 100 层 · 奇迹 ≥ 328 层（100% 免费刷新）",
            "商店已达到 6 本（ban 炎模式不提供 5 升 6 过渡）",
            "0 远见最低启动资金仅需 6 金（自动先专买逻各斯冲到 150 远见再买目标干员）",
            "【远见】存在 999 层上限，满 999 后自动停买逻各斯并在余额见底时安全停机",
        ],
    },
)


def stacker_operators(operator_meta: dict) -> list[dict]:
    """从官方赛季元数据自动提取全部 <获得时> 叠层干员，按阶级与星级降序排列。"""
    out = []
    for name, info in (operator_meta or {}).items():
        if not isinstance(info, dict):
            continue
        gain_bonds = info.get("gain_bonds") or []
        if not gain_bonds:
            continue
        out.append({
            "name": name,
            "tier": int(info.get("tier") or 0),
            "rarity": int(info.get("rarity") or 0),
            "bonds": list(info.get("bonds") or []),
            "gain_bonds": list(gain_bonds),
            "on_gain": str(info.get("on_gain") or ""),
        })
    out.sort(key=lambda x: (-x["tier"], -x["rarity"], x["name"]))
    return out


def build_strategy_config(
    base_cfg: dict,
    strategy_id: str,
    operator_meta: dict,
    *,
    stackers: list[str] | None = None,
    upgrade_buffer: int = 18,
    stop_elites: int = 0,
    auto_upgrade_6: bool | None = None,
    bond_caps: dict | None = None,
) -> dict:
    """基于现有配置生成一键策略的完整可执行配置（不篡改槽位/装备仓/保留清单）。"""
    cfg = deepcopy(settings(base_cfg))
    if strategy_id == "gold_99":
        cfg["strategy"] = "gold_99"
        cfg["earn_mode"] = "focus"
        cfg["earn_targets"] = [
            {"name": "诗怀雅", "enabled": True, "action": STACK},
            {"name": "黍", "enabled": True, "action": STACK},
            {"name": "逻各斯", "enabled": True, "action": STACK},
        ]
        cfg["use_coin_gear"] = True
        cfg["balance"] = True
        cfg["low"] = 10
        cfg["high"] = 99
        cfg["stop_money"] = 99
        cfg["stop_elites"] = 0
        cfg["stop_bond_999"] = False
        cfg["bond_caps"] = {}
        cfg["auto_upgrade_6"] = False
        cfg["vision_warmup"] = 0
        cfg["limit"] = 0
        return settings(cfg)

    chosen = [str(n).strip() for n in (stackers or []) if str(n).strip()]
    if not chosen:
        chosen = ["锏"]
    chosen = list(dict.fromkeys(chosen))
    clean_caps = {}
    if isinstance(bond_caps, dict):
        for bk, bv in bond_caps.items():
            bname = str(bk).strip()
            if bname and bv is not None and bv != "":
                iv = int(bv)
                if 1 <= iv <= 999:
                    clean_caps[bname] = iv

    if strategy_id == "stack_999":
        needs_6 = any(int((operator_meta.get(n) or {}).get("tier") or 0) >= 6 for n in chosen)
        cfg["strategy"] = "stack_999"
        cfg["targets"] = [{"name": n, "enabled": True, "action": STACK} for n in chosen]
        cfg["earn_targets"] = [
            {"name": "诗怀雅", "enabled": True, "action": STACK},
            {"name": "黍", "enabled": True, "action": STACK},
            {"name": "逻各斯", "enabled": True, "action": STACK},
        ]
        cfg["earn_mode"] = "mix"
        cfg["use_coin_gear"] = True
        cfg["balance"] = True
        cfg["low"] = 18
        cfg["high"] = 98
        cfg["stop_money"] = 0
        cfg["stop_elites"] = max(0, int(stop_elites or 0))
        cfg["stop_bond_999"] = True
        cfg["bond_caps"] = clean_caps
        cfg["auto_upgrade_6"] = bool(needs_6 if auto_upgrade_6 is None else auto_upgrade_6)
        cfg["upgrade_buffer"] = max(5, int(upgrade_buffer if upgrade_buffer is not None else 18))
        cfg["vision_warmup"] = 0
        cfg["limit"] = 0
        return settings(cfg)

    if strategy_id == "ban_yan_999":
        cfg["strategy"] = "ban_yan_999"
        cfg["targets"] = [{"name": n, "enabled": True, "action": STACK} for n in chosen]
        cfg["earn_targets"] = [
            {"name": "逻各斯", "enabled": True, "action": STACK},
        ]
        cfg["earn_mode"] = "mix"
        cfg["use_coin_gear"] = True
        cfg["balance"] = True
        cfg["low"] = 10
        cfg["high"] = 98
        cfg["stop_money"] = 0
        cfg["stop_elites"] = max(0, int(stop_elites or 0))
        cfg["stop_bond_999"] = True
        cfg["bond_caps"] = clean_caps
        cfg["auto_upgrade_6"] = False
        cfg["vision_warmup"] = 150
        cfg["limit"] = 0
        return settings(cfg)

    raise ValueError("未知的一键策略类型。")


def evaluate_preflight(strategy_id: str, readout: dict, cfg: dict, operator_meta: dict) -> list[dict]:
    """把只读预检结果转为前端直观的绿/黄/红检查条目。"""
    meta = next((s for s in STRATEGY_META if s["id"] == strategy_id), None)
    if not meta:
        return []
    checks = []
    stable = bool(readout.get("stable"))
    level = readout.get("shop_level")
    cost = readout.get("upgrade_cost")
    money = readout.get("money")
    free = bool(readout.get("free"))
    syns = readout.get("synergies") or {}
    locked = set(map(int, (cfg.get("locks") or {}).keys()))
    raw_empty = readout.get("empty")
    if isinstance(raw_empty, (list, tuple, set)):
        empty_set = {int(x) for x in raw_empty}
        usable = len([s for s in (cfg.get("slots") or []) if s not in locked and s in empty_set])
    else:
        usable = len([s for s in (cfg.get("slots") or []) if s not in locked])

    if not stable:
        checks.append({"level": "error", "text": "尚未读清游戏商店，请确认游戏内商店已展开并停稳。"})
        return checks

    # 1) 本数校验
    min_tier = meta["min_tier"]
    if level is None:
        checks.append({"level": "warn", "text": f"商店本数未读清（本策略要求至少 {min_tier} 本），请人工核对。"})
    elif level < min_tier:
        checks.append({"level": "error", "text": f"当前商店仅 {level} 本，本策略至少需要 {min_tier} 本！"})
    else:
        extra = f"（升级 6 本费用 {cost} 金币）" if level == 5 and cost is not None else ""
        checks.append({"level": "ok", "text": f"商店本数已确认：{level} 本{extra}"})

    # 2) FREE 与空位
    if cfg.get("skip_free_check") and not free:
        checks.append({
            "level": "warn",
            "text": "未扫到 FREE，但已开启「跳过 FREE 检测直接刷新」（请自行确认已满 328 奇迹，避免误花金币）",
        })
    else:
        checks.append({
            "level": "ok" if free else "error",
            "text": "本次刷新已确认 FREE 免费" if free else "未确认 FREE 免费标记（奇迹未满 100% 或按钮不可用；若已满 328 可在测试页开启跳过 FREE 检测）",
        })
    if readout.get("aspect_hint"):
        checks.append({"level": "warn", "text": str(readout["aspect_hint"])})
    min_slots = 4 if strategy_id != "gold_99" else 3
    checks.append({
        "level": "ok" if usable >= min_slots else ("warn" if usable >= 3 else "error"),
        "text": f"可用工作空位 {usable} 格（建议至少 {min_slots} 格）",
    })

    # 3) 金币校验（ban 炎按当前远见动态算最低启动资金：0远见=6金 / 80远见=5金 / 150远见=2金）
    vis_cur = syns.get("远见")
    if strategy_id == "ban_yan_999":
        if vis_cur is not None and vis_cur >= 150:
            min_money, m_note = 2, "150 远见逻各斯 2 金，最低 2 金即可启动"
        elif vis_cur is not None and vis_cur >= 80:
            min_money, m_note = 5, "80 远见逻各斯 3 金，最低 5 金即可先买逻各斯冲 150"
        else:
            min_money, m_note = 6, "0 远见先专买逻各斯冲 150 远见，最低仅需 6 金启动"
    else:
        min_money, m_note = 3, "满足启动要求"
    if money is None:
        checks.append({"level": "warn", "text": "余额暂未读清，请确认启动资金充足。"})
    elif money < min_money:
        checks.append({"level": "warn", "text": f"当前金币 {money} 偏低（{m_note}）。"})
    else:
        checks.append({"level": "ok", "text": f"当前金币 {money}（{m_note}）"})

    # 4) 顶部可见盟约参考（横滚挤出屏幕外不强行报错）
    inv = syns.get("投资人")
    if inv is not None:
        checks.append({
            "level": "ok" if inv >= 100 else "warn",
            "text": f"顶部读到【投资人】{inv} 层" + ("（已达 100 层三倍触发）" if inv >= 100 else "（未满 100 层！）"),
        })
    else:
        checks.append({"level": "info", "text": "顶部未扫到【投资人】（可能被横滚遮挡），请确认已满 100 层。"})

    mir = syns.get("奇迹")
    if mir is not None:
        checks.append({
            "level": "ok" if mir >= 328 else "warn",
            "text": (
                f"顶部读到【奇迹】{mir} 层（已达 328 层，100% 免费刷新）"
                if mir >= 328
                else f"顶部读到【奇迹】{mir} 层（未满 328 层，免费刷新概率未达 100%！）"
            ),
        })
    else:
        checks.append({"level": "info", "text": "顶部未扫到【奇迹】（可能被横滚遮挡），请确认已满 328 层（100% 免费刷新）。"})

    if strategy_id == "ban_yan_999":
        vis_val = syns.get("远见")
        if vis_val is not None:
            checks.append({
                "level": "warn" if vis_val >= 950 else "info",
                "text": f"顶部读到【远见】{vis_val} / 999 层" + ("（已接近或达到 999 上限！）" if vis_val >= 950 else "（注意远见上限 999）"),
            })
    return checks
