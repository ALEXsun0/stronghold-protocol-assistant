"""卫戍协议叠层耗时与资金动态测算引擎（基于本赛季官方数据 + 库存权重 + 本机实测速率）。"""
from __future__ import annotations

import math

# 官方单卡购买价格（shopCharChessInfoData）
TIER_BUY_PRICE = {1: 2, 2: 3, 3: 3, 4: 3, 5: 4, 6: 4}
# 社区实测单人卡池基准库存（用于估算非保底槽位出卡权重）
TIER_STOCK = {1: 12, 2: 14, 3: 18, 4: 16, 5: 8, 6: 5}
# 当前赛季（V3_1_1）各阶总干员数
SEASON_TIER_COUNTS = {1: 20, 2: 25, 3: 27, 4: 27, 5: 25, 6: 20}
# 单局通常启用约 80% 干员（扣除禁选盟约后）
ACTIVE_POOL_RATIO = 0.80

# 15 位官方 <获得时> 叠层干员的基础单次触发增量（投资人 100 层触发 3 次：普通 +3N，精锐 +6N，1 轮精锐共 +12N）
# "shop_level" 表示随当前本数变化（截云）；角峰单次触发渐进至 8 层，长局按均效 7.2 估算
STACKER_BASE_GAINS: dict[str, dict[str, float | str]] = {
    "逻各斯": {"奥术": 10.0, "远见": 5.0},
    "锏": {"卡西米尔": 8.0, "谢拉格": 8.0, "莱塔尼亚": 8.0},
    "黍": {"炎": 8.0, "远见": 4.0},
    "仇白": {"炎": 6.0, "灵巧": 6.0},
    "忍冬": {"叙拉古": 6.0, "迅捷": 6.0},
    "哈洛德": {"维多利亚": 4.0, "谢拉格": 4.0},
    "截云": {"炎": "shop_level"},
    "锡人": {"投资人": 4.0},
    "雪猎": {"谢拉格": 4.0, "精准": 4.0},
    "拉普兰德": {"叙拉古": 3.0},
    "拜松": {"炎": 2.0, "坚守": 2.0},
    "摆渡人": {"坚守": 1.0, "不屈": 1.0},
    "灰喉": {"精准": 2.0},
    "角峰": {"谢拉格": 7.2},
    "霜叶": {"灵巧": 2.0},
}

# 内置常用快查预设（方便玩家一键试算对比）
ESTIMATE_PRESETS = (
    {
        "id": "solo_degen_6",
        "label": "单锏冲 999（6 本）",
        "strategy_id": "stack_999",
        "stackers": ["锏"],
        "shop_level": 6,
        "ban_yan": False,
    },
    {
        "id": "kjerag_trio_6",
        "label": "锏 + 雪猎 + 哈洛德（6 本速冲谢拉格）",
        "strategy_id": "stack_999",
        "stackers": ["锏", "雪猎", "哈洛德"],
        "shop_level": 6,
        "ban_yan": False,
    },
    {
        "id": "shu_5",
        "label": "5 本单黍冲炎 / 远见 999",
        "strategy_id": "stack_999",
        "stackers": ["黍"],
        "shop_level": 5,
        "ban_yan": False,
    },
    {
        "id": "ban_yan_degen_6",
        "label": "ban 炎 6 本单锏冲 999",
        "strategy_id": "ban_yan_999",
        "stackers": ["锏"],
        "shop_level": 6,
        "ban_yan": True,
    },
)


def _op_tier(name: str, operator_meta: dict) -> int:
    return int((operator_meta.get(name) or {}).get("tier") or 0)


def op_gain_per_elite(name: str, shop_level: int, operator_meta: dict) -> dict[str, float]:
    """返回投资人 100 层（3 倍触发）下，合成 1 轮精锐（2 普通 + 1 精锐）各盟约总叠层数。"""
    raw = STACKER_BASE_GAINS.get(name)
    if not raw:
        info = operator_meta.get(name) or {}
        gbs = info.get("gain_bonds") or []
        if not gbs:
            return {}
        tier = _op_tier(name, operator_meta) or 3
        fallback = {1: 2.0, 2: 4.0, 3: 6.0, 4: 6.0, 5: 8.0, 6: 8.0}.get(tier, 4.0)
        return {b: fallback * 12.0 for b in gbs}
    out = {}
    for bond, val in raw.items():
        base = float(max(1, min(6, shop_level))) if val == "shop_level" else float(val)
        # 2 只普通各触发 3 次 (+6*base) + 1 只精锐触发 3 次双倍 (+6*base) = 12*base
        out[bond] = round(base * 12.0, 1)
    return out


def op_hit_rate_per_refresh(tier: int, shop_level: int, *, miracle_100: bool = True, ban_yan: bool = False) -> float:
    """估算单次刷新见到某位指定等阶干员的概率（库存加权 + 奇迹保底 1 张同阶）。"""
    if tier <= 0 or tier > shop_level:
        return 0.0
    # 5/6 本正常 5 个干员槽：奇迹 ≥100 层时 1 槽保底本阶 + 4 槽按库存加权抽取
    pool_ratio = 0.72 if ban_yan else ACTIVE_POOL_RATIO
    active_by_tier = {t: max(1.0, SEASON_TIER_COUNTS[t] * pool_ratio) for t in range(1, shop_level + 1)}
    total_stock = sum(active_by_tier[t] * TIER_STOCK[t] for t in range(1, shop_level + 1))
    normal_slots = 4.0 if miracle_100 else 5.0
    p_normal = normal_slots * (TIER_STOCK[tier] / total_stock)
    p_guar = (1.0 / active_by_tier[tier]) if (miracle_100 and tier == shop_level) else 0.0
    return min(0.45, p_guar + p_normal)


def _earn_cycle_profit(name: str, vision: float) -> float:
    """100 层投资人下，1 轮精锐运营干员（含卖精锐 +1 与三选一 +1）的净金币收益。"""
    if name == "诗怀雅":
        return 5.0  # -9 + 12(盟约之币) + 2(卖出) = +5
    if vision >= 999:
        # 远见顶满 999 后不再给每 10 层 +2 金币，黍和逻各斯立刻倒贴！
        disc = 2.0
        return -(4.0 - disc) * 3.0 + 2.0
    disc = (1.0 if vision >= 80 else 0.0) + (1.0 if vision >= 150 else 0.0)
    buy_total = (4.0 - disc) * 3.0
    if name == "黍":
        return -buy_total + 48.0 * 0.2 + 2.0  # -0.4 / +2.6 / +5.6
    if name == "逻各斯":
        return -buy_total + 60.0 * 0.2 + 2.0  # +2.0 / +5.0 / +8.0
    return 0.0


def _fmt_range(mid_sec: float) -> dict:
    lo = max(0.3, round((mid_sec * 0.84) / 60.0, 1))
    mid = max(0.4, round(mid_sec / 60.0, 1))
    hi = max(0.5, round((mid_sec * 1.20) / 60.0, 1))
    return {"min_min": lo, "mid_min": mid, "max_min": hi, "text": f"约 {lo:.1f}～{hi:.1f} 分钟"}


def _simulate_gold_phase(
    need_gold: float,
    shop_level: int,
    start_vision: float,
    ban_yan: bool,
    pure_rps: float,
) -> tuple[float, int, float]:
    """估算纯攒够 need_gold 金币所需时间（秒）、刷新次数与结束后远见层数。"""
    if need_gold <= 0:
        return 0.0, 0, start_vision
    earners = ["逻各斯"] if ban_yan else (["诗怀雅", "黍", "逻各斯"] if shop_level >= 6 else ["诗怀雅", "黍"])
    tiers = {"诗怀雅": 3, "黍": 5, "逻各斯": 6}
    vis_per_elite = {"诗怀雅": 0.0, "黍": 48.0, "逻各斯": 60.0}
    act_sec_per_elite = {"诗怀雅": 7.4, "黍": 4.2, "逻各斯": 4.2}  # 极速档：2 normal + 1 elite(含卖/拖币)

    earned = 0.0
    vision = float(start_vision)
    refs = 0.0
    sec = 0.0
    # 计算每个被选干员在工作本数下的命中率、每轮叠层与净花费
    ref_sec = 1.0 / max(0.8, pure_rps)

    # 按小步推进，精确反映跨过 80 / 150 / 999 远见阈值时的收益变化
    while earned < need_gold and refs < 1500:
        step = 10.0
        g_rate = 0.0
        v_rate = 0.0
        t_extra = 0.0
        for op in earners:
            if op in ("黍", "逻各斯") and vision >= 999:
                continue  # 远见 999 防倒亏保护自动停买
            p = op_hit_rate_per_refresh(tiers[op], shop_level, ban_yan=ban_yan)
            if p <= 0:
                continue
            cycles_per_ref = p / 3.0
            g_rate += cycles_per_ref * _earn_cycle_profit(op, vision)
            v_rate += cycles_per_ref * vis_per_elite[op]
            t_extra += cycles_per_ref * act_sec_per_elite[op]
        if g_rate <= 0.005:
            # 极端情况（如 ban 炎且远见已 999 无法再赚钱）
            return -1.0, int(refs), vision
        take = min(step, (need_gold - earned) / g_rate)
        refs += take
        sec += take * (ref_sec + t_extra)
        earned += take * g_rate
        vision = min(999.0, vision + take * v_rate)
    return sec, int(round(refs)), vision


def _estimate_stack_scenario(
    stackers: list[str],
    operator_meta: dict,
    *,
    start_level: int,
    start_vision: float,
    start_money: float,
    current_bond_stacks: float,
    target_stacks: float,
    ban_yan: bool,
    upgrade_cost: int,
    upgrade_buffer: int,
    pure_rps: float,
) -> dict:
    need_stacks = max(0.0, float(target_stacks) - float(current_bond_stacks))
    max_op_tier = max((_op_tier(n, operator_meta) for n in stackers), default=6)
    need_upgrade = (start_level == 5 and max_op_tier >= 6 and not ban_yan)
    work_level = 6 if (need_upgrade or start_level >= 6) else start_level

    upgrade_sec = 0.0
    upgrade_refs = 0
    vis_after_up = float(start_vision)
    money_after_up = float(start_money)
    if need_upgrade:
        need_up_gold = max(0.0, float(upgrade_cost + upgrade_buffer) - float(start_money))
        upgrade_sec, upgrade_refs, vis_after_up = _simulate_gold_phase(
            need_up_gold, 5, start_vision, False, pure_rps
        )
        if upgrade_sec < 0:
            upgrade_sec = 0.0
        else:
            upgrade_sec += 1.5  # 双击升本动画
        money_after_up = max(float(upgrade_buffer), float(start_money) - float(upgrade_cost))

    # ban 炎且远见 < 150 时：先专买逻各斯冲到 150 远见（0 远见最低仅需 6 金起跑），再解锁买目标干员！
    warmup_sec = 0.0
    warmup_refs = 0
    if ban_yan and vis_after_up < 150.0:
        need_vis = 150.0 - vis_after_up
        p_logos = op_hit_rate_per_refresh(6, work_level, ban_yan=True)
        if p_logos > 0:
            elites_needed = need_vis / 60.0
            warmup_refs = int(round(elites_needed * 3.0 / p_logos))
            warmup_sec = warmup_refs * (1.0 / max(0.8, pure_rps)) + elites_needed * 4.2
            # 0->150 约 2.5~3 轮精锐逻各斯净赚约 +8~11 金（6金起跑可涨至 ~15 金）
            gain_gold = elites_needed * 3.5
            vis_after_up = 150.0
            money_after_up = min(99.0, money_after_up + gain_gold)
    # 计算每个被选干员在工作本数下的命中率、每轮叠层与净花费
    ref_sec = 1.0 / max(0.8, pure_rps)
    bond_rates: dict[str, dict] = {}
    total_target_gold_per_ref = 0.0
    total_target_act_per_ref = 0.0
    total_target_vis_per_ref = 0.0

    for name in stackers:
        tier = _op_tier(name, operator_meta)
        p = op_hit_rate_per_refresh(tier, work_level, ban_yan=ban_yan)
        cycles_per_ref = p / 3.0
        gains = op_gain_per_elite(name, work_level, operator_meta)
        # 目标自身买 3 只 + 卖精锐/三选一回 2 金
        if name in ("黍", "逻各斯"):
            net_cost = max(0.0, -_earn_cycle_profit(name, vis_after_up))
            total_target_vis_per_ref += cycles_per_ref * (48.0 if name == "黍" else 60.0)
        else:
            net_cost = TIER_BUY_PRICE.get(tier, 4) * 3.0 - 2.0
        total_target_gold_per_ref += cycles_per_ref * net_cost
        total_target_act_per_ref += cycles_per_ref * 4.2  # 极速档单轮买卖与三选一耗时
        for bond, per_elite in gains.items():
            entry = bond_rates.setdefault(bond, {
                "bond": bond,
                "operators": [],
                "stacks_per_ref": 0.0,
                "gold_per_ref": 0.0,
            })
            entry["operators"].append(name)
            entry["stacks_per_ref"] += cycles_per_ref * per_elite
            entry["gold_per_ref"] += cycles_per_ref * net_cost

    # 计算并刷期间运营干员的回血速度与操作耗时（含远见 999 自动切换至诗怀雅）
    earn_ops = ["逻各斯"] if ban_yan else (["诗怀雅", "黍", "逻各斯"] if work_level >= 6 else ["诗怀雅", "黍"])
    earn_tiers = {"诗怀雅": 3, "黍": 5, "逻各斯": 6}
    earn_vis = {"诗怀雅": 0.0, "黍": 48.0, "逻各斯": 60.0}
    earn_act = {"诗怀雅": 7.4, "黍": 4.2, "逻各斯": 4.2}

    per_bond = []
    for bond, info in bond_rates.items():
        s_rate = info["stacks_per_ref"]
        if s_rate <= 0:
            per_bond.append({
                "bond": bond,
                "operators": info["operators"],
                "reachable": False,
                "refreshes": 0,
                "net_gold": 0,
                "time": {"min_min": 0, "mid_min": 0, "max_min": 0, "text": "当前本数刷不到"},
            })
            continue
        # 刷出足够目标卡所需基础刷新次数
        raw_refs = need_stacks / s_rate
        # 估算期间总净耗金币与运营并发回血
        gross_gold_need = max(0.0, raw_refs * total_target_gold_per_ref - max(0.0, money_after_up - 12.0))
        vis = vis_after_up
        earn_refs_needed = 0.0
        extra_earn_sec = 0.0
        vision_hit_999 = vis >= 999
        ban_yan_short = False

        # 计算在 raw_refs 次并行刷新内，运营干员能顺手赚多少资金 + 占多少操作时间
        earned_inline = 0.0
        inline_refs = 0.0
        while inline_refs < raw_refs:
            step = min(15.0, raw_refs - inline_refs)
            g_r = 0.0
            v_r = total_target_vis_per_ref
            a_r = 0.0
            for eop in earn_ops:
                if eop in stackers:
                    continue
                if eop in ("黍", "逻各斯") and vis >= 999:
                    continue
                ep = op_hit_rate_per_refresh(earn_tiers[eop], work_level, ban_yan=ban_yan)
                cyc = ep / 3.0
                g_r += cyc * _earn_cycle_profit(eop, vis)
                v_r += cyc * earn_vis[eop]
                a_r += cyc * earn_act[eop]
            # 只需要赚够花费（有余量后高线停赚，节省操作耗时）
            if earned_inline < gross_gold_need + 10.0 and g_r > 0:
                earned_inline += step * g_r
                extra_earn_sec += step * a_r
                vis = min(999.0, vis + step * v_r)
                if vis >= 999.0:
                    vision_hit_999 = True
            inline_refs += step

        # 若并行刷新还不够赚回所需金币，补算额外纯刷钱阶段
        shortfall = max(0.0, gross_gold_need - earned_inline)
        extra_money_sec = 0.0
        if shortfall > 0:
            extra_money_sec, earn_refs_needed, vis = _simulate_gold_phase(
                shortfall, work_level, vis, ban_yan, pure_rps
            )
            if vis >= 999.0:
                vision_hit_999 = True
            if extra_money_sec < 0:
                ban_yan_short = True
                extra_money_sec = 0.0

        total_refs = int(round(upgrade_refs + warmup_refs + raw_refs + earn_refs_needed))
        total_sec = upgrade_sec + warmup_sec + raw_refs * (ref_sec + total_target_act_per_ref) + extra_earn_sec + extra_money_sec
        per_bond.append({
            "bond": bond,
            "operators": info["operators"],
            "reachable": True,
            "refreshes": total_refs,
            "net_gold": int(round(raw_refs * total_target_gold_per_ref)),
            "end_vision": int(round(vis)),
            "vision_hit_999": vision_hit_999,
            "ban_yan_short": ban_yan_short,
            "time": _fmt_range(total_sec),
            "mid_sec": round(total_sec, 1),
        })

    per_bond.sort(key=lambda x: (not x["reachable"], x.get("mid_sec", 9e9)))
    primary = per_bond[0] if per_bond else None
    return {
        "work_level": work_level,
        "need_upgrade": need_upgrade,
        "upgrade_sec": round(upgrade_sec, 1),
        "warmup_sec": round(warmup_sec, 1),
        "primary": primary,
        "per_bond": per_bond,
    }


def estimate_strategy(
    *,
    strategy_id: str,
    operator_meta: dict,
    stackers: list[str] | None = None,
    shop_level: int = 6,
    start_vision: int | None = None,
    start_money: int | None = None,
    current_bond_stacks: int = 0,
    target_stacks: int = 999,
    ban_yan: bool | None = None,
    upgrade_cost: int = 12,
    upgrade_buffer: int = 18,
    pure_rps: float = 2.55,
) -> dict:
    """统一对外估算入口：支持策略 1（刷 99 金币）、策略 2/3（999 叠层）和总台自定义干员测算。"""
    sid = str(strategy_id or "custom").strip()
    is_ban_yan = (sid == "ban_yan_999") if ban_yan is None else bool(ban_yan)
    lvl = max(1, min(6, int(shop_level or 6)))
    cur_money = int(start_money) if start_money is not None else (6 if is_ban_yan else (12 if lvl >= 6 else 8))
    tips = [
        f"估算基准：各阶卡池库存权重 + 奇迹保底同阶 + 本机实测纯刷 {pure_rps:.1f} 次/秒，受禁选盟约与手气波动约 ±15%。"
    ]

    if sid == "gold_99":
        need_g = max(0.0, 99.0 - float(cur_money))
        cmp = []
        vis_points = [("0 远见起手", 0), ("150 远见起手", 150)]
        if start_vision is not None and start_vision not in (0, 150):
            vis_points.insert(0, (f"当前实测 {int(start_vision)} 远见", int(start_vision)))
        for label, v0 in vis_points:
            sec, refs, end_v = _simulate_gold_phase(need_g, lvl, v0, False, pure_rps)
            cmp.append({
                "label": label,
                "start_vision": v0,
                "refreshes": refs,
                "end_vision": int(round(end_v)),
                "time": _fmt_range(sec) if sec >= 0 else {"text": "无法达成"},
            })
        if cur_money >= 99:
            tips.append("当前已满 99 金币，启动后会自动清尾并立刻停机。")
        elif lvl == 5:
            tips.append("5 本保底刷 5 阶黍 + 3 阶诗怀雅效率极高，150 远见后每轮精锐黍直接净赚 +5.6 金。")
        return {
            "kind": "gold_99",
            "title": f"一键 99 金币耗时测算（{lvl} 本 · {cur_money} → 99 金）",
            "shop_level": lvl,
            "start_money": cur_money,
            "ban_yan": False,
            "compare_vision": cmp,
            "per_bond": [],
            "tips": tips,
            "presets": list(ESTIMATE_PRESETS),
        }

    chosen = [str(n).strip() for n in (stackers or []) if str(n).strip()]
    valid_stackers = [n for n in dict.fromkeys(chosen) if op_gain_per_elite(n, lvl, operator_meta)]
    if not valid_stackers:
        return {
            "kind": "stack",
            "title": "叠层耗时测算",
            "shop_level": lvl,
            "start_money": cur_money,
            "ban_yan": is_ban_yan,
            "compare_vision": [],
            "per_bond": [],
            "tips": ["请至少勾选 1 位带 <获得时> 叠层效果的干员（如 锏、雪猎、哈洛德、黍、仇白、忍冬、逻各斯等）。"],
            "presets": list(ESTIMATE_PRESETS),
        }

    max_tier = max(_op_tier(n, operator_meta) for n in valid_stackers)
    if is_ban_yan and lvl < 6:
        tips.append("⚠️ ban 炎模式必须至少 6 本起跑（以下结果按 6 本推演）。")
        lvl = 6
    elif not is_ban_yan and lvl == 6 and max_tier <= 5:
        tips.append(f"💡 你选的干员最高为 {max_tier} 阶：若还未升 6 本，留在 5 本刷卡出率通常比 6 本更高！")
    elif not is_ban_yan and lvl == 5 and max_tier >= 6:
        tips.append(f"将先在 5 本攒够升级费({upgrade_cost}) + 安全余量({upgrade_buffer}) 自动双击升 6 本，再刷 6 阶目标。")

    vis_points = [("0 远见起手", 0), ("150 远见起手", 150)]
    if start_vision is not None and start_vision not in (0, 150):
        vis_points.insert(0, (f"当前实测 {int(start_vision)} 远见", int(start_vision)))

    compare_vision = []
    detail_scenario = None
    for idx, (label, v0) in enumerate(vis_points):
        sc = _estimate_stack_scenario(
            valid_stackers, operator_meta,
            start_level=lvl, start_vision=v0, start_money=cur_money,
            current_bond_stacks=current_bond_stacks, target_stacks=target_stacks,
            ban_yan=is_ban_yan, upgrade_cost=upgrade_cost, upgrade_buffer=upgrade_buffer,
            pure_rps=pure_rps,
        )
        if idx == 0:
            detail_scenario = sc
        pri = sc["primary"]
        compare_vision.append({
            "label": label,
            "start_vision": v0,
            "primary_bond": pri["bond"] if pri else "",
            "refreshes": pri["refreshes"] if pri else 0,
            "net_gold": pri["net_gold"] if pri else 0,
            "upgrade_sec": sc["upgrade_sec"],
            "warmup_sec": sc["warmup_sec"],
            "vision_hit_999": bool(pri and pri.get("vision_hit_999")),
            "ban_yan_short": bool(pri and pri.get("ban_yan_short")),
            "time": pri["time"] if pri else {"text": "无法估算"},
        })

    if is_ban_yan:
        tips.append("💡 ban 炎最低启动资金：0 远见仅需 6 金（先专买逻各斯冲 150 远见，期间不买目标干员）、80 远见需 5 金、150 远见仅需 2 金。")
    if any(x.get("vision_hit_999") for x in compare_vision):
        if is_ban_yan:
            tips.append("⚠️ ban 炎模式下【远见】满 999 层后逻各斯不再产钱；实机已内置自动防倒亏保护，余额跌破底线会自动停机。")
        else:
            tips.append("🛡️ 推演显示中途【远见】大概率顶满 999 层：实机已内置自动防倒亏保护，满 999 后自动踢掉黍/逻各斯、改由诗怀雅单扛印钞。")
    if any(x.get("ban_yan_short") for x in compare_vision):
        tips.append("🚨 ban 炎下当前剩余远见预算可能不够赚足目标所需金币，建议带更高启动资金或减少同时叠层的目标！")

    return {
        "kind": "stack",
        "title": f"{' + '.join(valid_stackers)} 冲 {target_stacks} 层测算（{lvl} 本{' · ban炎' if is_ban_yan else ''}）",
        "stackers": valid_stackers,
        "shop_level": lvl,
        "work_level": detail_scenario["work_level"] if detail_scenario else lvl,
        "start_money": cur_money,
        "current_bond_stacks": int(current_bond_stacks),
        "target_stacks": int(target_stacks),
        "ban_yan": is_ban_yan,
        "compare_vision": compare_vision,
        "per_bond": detail_scenario["per_bond"] if detail_scenario else [],
        "tips": tips,
        "presets": list(ESTIMATE_PRESETS),
    }
