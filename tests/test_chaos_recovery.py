"""混沌抗造压测与分级自愈回归套件：覆盖真实联机故障、跨回合自复原、红线硬停与历史实机截图回放。"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from app.controller import Controller
from app.rules import Pause, SELL, STACK
from app.service import Service
from app.simulator import VirtualClock, frame
from tests.test_core import cards, cfg, choice, ctl
from web_ui.server import WebState


class ChaosSelfHealTests(unittest.TestCase):
    def test_stuck_confirm_purchase_mid_run_auto_dismisses_and_resumes(self):
        # 买卡双击第二下被吞停在「确认购买」：自愈应自动点空白取消、核对备战区未变、再正常买完卖出！
        r, w = ctl(cfg([("逻各斯", SELL)], limit=1), cards())
        dismissed = []
        swallowed = [True]

        def flaky_click(kind, i, count=1):
            w.check()
            w.trace.append((w.clock(), "click", kind, i, count))
            w.sleep(.044 if count == 2 else .012)
            if kind == "card" and swallowed[0]:
                swallowed[0] = False
                # 第一下弹出确认购买，第二下被吞，金币与备战区均未变化
                w.s = replace(w.s, cards=("确认购买", *w.s.cards[1:]), signature=50)
                return
            # 第二轮重试正常完成购买
            if kind == "card":
                b = list(w.s.bench)
                b[9] = 1
                w.taken[10] = "逻各斯"
                w.s = replace(w.s, cards=("", *w.s.cards[1:]), bench=tuple(b), signature=51)
            else:
                w.selected = (kind, i)

        def do_dismiss():
            dismissed.append(True)
            w.s = replace(w.s, cards=("逻各斯", *w.s.cards[1:]), signature=52)

        w.click = flaky_click
        w.dismiss_confirm = do_dismiss
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r.run()
        self.assertEqual(len(dismissed), 1)
        self.assertEqual(r._heal_count, 1)
        self.assertEqual(r.stats.report()["completed"], 1)
        self.assertEqual(r.stats.report()["heal_count"], 1)

    def test_collapsed_shop_and_lingering_detail_auto_restores(self):
        # 中途商店意外收起导致「未检测到普通商店」：自愈自动调用重展商店并继续完成刷新。
        r, w = ctl(cfg([("锏", STACK)], limit=1), frame())
        collapsed = [True]
        w.shop_collapsed = lambda img: collapsed[0]
        w.shop_toggle = lambda size: ("toggle", 1)
        orig_click = w.click

        def click_with_toggle(kind, i, count=1):
            if kind == "toggle":
                collapsed[0] = False
                w.s = frame(token=20)
                return
            orig_click(kind, i, count)

        w.click = click_with_toggle
        # 启动 settle 先正常，第一轮循环前商店意外切为 unknown（收起）
        orig_step = r._step
        first = [True]

        def step_collapsed(s):
            if first[0]:
                first[0] = False
                w.s = replace(s, kind="unknown", enabled=False, aligned=False)
                return orig_step(w.s)
            return orig_step(s)

        r._step = step_collapsed
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r.run()
        self.assertFalse(collapsed[0])
        self.assertGreaterEqual(r._heal_count, 1)
        self.assertEqual(r.stats.report()["valid_refresh"], 1)

    def test_late_refresh_lag_lands_during_calm_down_without_second_d(self):
        # 按 D 后因联机大延迟在 settle 超时前未落地，冷静期内 6 张新卡终于落稳：
        # 自愈应直接核实落稳并继续，绝不补按第二次 D！
        new_cards = ("歌利亚头盔", "隐德来希", "褐果", "风絮", "遥", "星源")
        r, w = ctl(cfg([("锏", STACK)], limit=1), frame())
        w.full_refresh_landed = lambda a, b: b.aligned and all(b.cards) and b.cards == new_cards
        orig_grab = w.grab

        def lag_then_land(rect=None):
            if w.refresh_start is None:
                return orig_grab(rect)
            w.sleep(.025)
            elapsed = w.clock() - w.refresh_start
            # 前 1.65s 一直处于卡顿未对齐，超过 1.6s settle 超时后才落稳为全新 6 张卡
            if elapsed < 1.64:
                return replace(w.s, aligned=False, signature=99, cards=("",)*6)
            return replace(w.s, aligned=True, signature=2, cards=new_cards)

        w.grab = lag_then_land
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r.run()
        self.assertEqual([e[1] for e in w.trace], ["D"])
        rep = r.stats.report()
        self.assertEqual(rep["d_attempts"], 1)
        self.assertEqual(rep["valid_refresh"], 1)
        self.assertEqual(rep["unconfirmed_d"], 0)
        self.assertEqual(rep["heal_count"], 1)

    def test_post_x_sale_vfx_stall_heals_both_sold_and_swallowed_x(self):
        # 1) 按 X 后已真实卖出，但因特效遮挡 settle 超时：自愈核实 10 号格已空，补记完成并继续！
        r1, w1 = ctl(cfg([("逻各斯", SELL)], limit=1), cards())
        orig_settle1 = r1.settle
        stall_once = [True]

        def stall_after_x(*args, **kwargs):
            if r1._pending_sale is not None and stall_once[0]:
                stall_once[0] = False
                # 让模拟时钟走过离场延迟，确保盘面已卖空，但本次 settle 假装超时
                w1.sleep(.30)
                raise Pause("没能确认本轮换卡并停稳，已暂停。不会补按 D 或重复购买。")
            return orig_settle1(*args, **kwargs)

        r1.settle = stall_after_x
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r1.run()
        self.assertEqual(r1.book.pending, {})
        self.assertEqual(r1.stats.report()["completed"], 1)
        self.assertEqual(r1._heal_count, 1)
        self.assertEqual(sum(1 for e in w1.trace if e[1] == "X"), 1)

        # 2) 按 X 后 settle 超时且 10 号格仍有同名干员（无法区分 X 被吞还是卖完后同格补位）：
        # 严格遵守防二次误卖红线（P0-01），绝不补发第二次 X，直接红线硬停！
        r2, w2 = ctl(cfg([("逻各斯", SELL)], limit=1), cards())
        swallow_x = [True]

        def first_x_swallowed(game, kind, slot):
            if swallow_x[0]:
                swallow_x[0] = False
                return
            b = list(game.s.bench)
            b[slot - 1] = 0
            game.taken.pop(slot, None)
            game.s = replace(game.s, bench=tuple(b), signature=game.s.signature + 1 if isinstance(game.s.signature, int) else 7)

        w2.on_sell = first_x_swallowed
        orig_settle2 = r2.settle
        fail_swallowed = [True]

        def stall_swallowed(*args, **kwargs):
            if r2._pending_sale is not None and fail_swallowed[0]:
                fail_swallowed[0] = False
                raise Pause("没能确认本轮换卡并停稳，已暂停。不会补按 D 或重复购买。")
            return orig_settle2(*args, **kwargs)

        r2.settle = stall_swallowed
        with self.assertRaisesRegex(Pause, "同格仍是同名干员"):
            r2.run()
        self.assertEqual(sum(1 for e in w2.trace if e[1] == "X"), 1)
        self.assertTrue(r2.final_diagnosis["fatal"])

    def test_max_three_consecutive_heals_stops_with_structured_diagnosis(self):
        # 持续无法恢复的瞬态异常最多自愈 3 次，第 4 次安全停机并输出完整诊断报告。
        r, w = ctl(cfg([("锏", STACK)], limit=10), frame())
        with patch.object(r, "equipment", side_effect=Pause("装备格没看清，未卖出装备。")):
            with self.assertRaisesRegex(Pause, "装备格没看清"):
                r.run()
        self.assertEqual(r._heal_count, 3)
        self.assertIsNotNone(r.final_diagnosis)
        self.assertFalse(r.final_diagnosis["fatal"])
        self.assertEqual(r.final_diagnosis["stage"], "整理装备")
        self.assertEqual(r.final_diagnosis["heal_count"], 3)
        self.assertGreaterEqual(len(r.final_diagnosis["attempts"]), 3)
        self.assertTrue(r.final_diagnosis["suggestion"])

    def test_hard_red_lines_never_self_heal(self):
        # 1) 意外触发场上精锐合成 -> 红线硬停，heal_count 必须为 0
        r1, w1 = ctl(cfg([("锏", STACK)], initial={"10": "锏"}), cards("锏", occupied=[7, 9, 10]))
        w1.on_click = lambda game, i: setattr(game, "s", choice(("耀骑士临光", "遥", "帕拉斯"), occupied=[9, 10], token=1))
        with self.assertRaisesRegex(Pause, "意外触发精锐合成"):
            r1.run()
        self.assertEqual(r1._heal_count, 0)
        self.assertTrue(r1.final_diagnosis["fatal"])

        # 2) FREE 真耗尽 -> 冷静复核后仍无 FREE，必须停机且 heal_count == 0
        r2, w2 = ctl(cfg([("锏", STACK)], limit=5), frame(free=0.0))
        with self.assertRaisesRegex(Pause, "未确认免费刷新"):
            r2.run()
        self.assertEqual(r2._heal_count, 0)
        self.assertTrue(r2.final_diagnosis["fatal"])

        # 3) 按 D 退场变暗 -> 绝不补按 D，heal_count == 0
        r3, w3 = ctl()
        orig = w3.grab
        def fade(rect=None):
            if w3.refresh_start is None:
                return orig(rect)
            w3.sleep(.012)
            return replace(w3.s, aligned=(w3.clock() - w3.refresh_start) > .120, signature="渐暗")
        w3.grab = fade
        with self.assertRaises(Pause):
            r3.run()
        self.assertEqual([e[1] for e in w3.trace], ["D"])
        self.assertEqual(r3._heal_count, 0)

    def test_cross_round_temp_protected_slot_restores_when_emptied(self):
        # 第 1 轮：4 号格站着非目标「霜叶」，开跑自检将其临时保护（不误卖）；
        # 第 2 轮：4 号格腾空后，自动恢复为可用工作格，不再把低空位拖进下一回合/下一局！
        # 手动精锐锁（3 号格）与装备仓（1 号格）保持不动。
        base_cfg = cfg(
            [("逻各斯", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            locks={"3": "山"},
            gear_holders={"1": 1},
        )
        s_round1 = frame(occupied=[1, 3, 4], token=1)
        r1, w1 = ctl(base_cfg, s_round1)
        w1.taken = {4: "霜叶"}
        r1._reconcile_startup(s_round1)
        self.assertNotIn(4, r1.book.allowed)
        self.assertIn(4, r1._temp_protected)
        self.assertEqual(r1.book.locked, {3: "山"})
        self.assertEqual(r1.book.holders, {1: 1})

        # 第 2 轮：4 号格变空，传入上一轮记录的 temp_protected={4}
        cfg_round2 = dict(base_cfg, slots=sorted(r1.book.allowed))
        s_round2 = frame(occupied=[1, 3], token=2)
        clk = VirtualClock()
        from app.simulator import ToyShop
        w2 = ToyShop(clk, clk.sleep, s_round2)
        r2 = Controller(w2, w2, w2, cfg_round2, clock=clk, sleep=clk.sleep, mode="模拟",
                        operators=("逻各斯", "霜叶", "山"), temp_protected=set(r1._temp_protected))
        r2._reconcile_startup(s_round2)
        self.assertIn(4, r2.book.allowed)
        self.assertIn(4, r2._restored_temp_slots)
        self.assertEqual(r2.book.locked, {3: "山"})
        self.assertEqual(r2.book.holders, {1: 1})

    def test_multi_fault_chaos_gauntlet_survives_and_resets_streak(self):
        # 连续向单次运行注入 3 种不同故障（商店短暂未看清 -> 卡确认购买 -> 卖前商店卡片渐显），
        # 验证成功买卡+卖出+刷新全部走通且 heal_streak 归零！
        r, w = ctl(cfg([("逻各斯", SELL)], limit=1), cards())
        faults = {"equip": True, "confirm": True}
        orig_equip = r.equipment

        def flaky_equip(s):
            if faults["equip"]:
                faults["equip"] = False
                raise Pause("装备格没看清，未卖出装备。")
            return orig_equip(s)

        def flaky_click(kind, i, count=1):
            w.check()
            w.trace.append((w.clock(), "click", kind, i, count))
            w.sleep(.044 if count == 2 else .012)
            if kind == "card" and faults["confirm"]:
                faults["confirm"] = False
                w.s = replace(w.s, cards=("确认购买", *w.s.cards[1:]), signature=60)
                return
            if kind == "card":
                b = list(w.s.bench)
                b[9] = 1
                w.taken[10] = "逻各斯"
                w.s = replace(w.s, cards=("", *w.s.cards[1:]), bench=tuple(b), signature=61)
            else:
                w.selected = (kind, i)

        w.click = flaky_click
        w.dismiss_confirm = lambda: setattr(w, "s", replace(w.s, cards=("逻各斯", *w.s.cards[1:]), signature=62))
        r.equipment = flaky_equip
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r.run()
        self.assertEqual(r.stats.report()["completed"], 1)
        self.assertEqual(r.stats.report()["valid_refresh"], 1)
        self.assertEqual(r._heal_count, 2)
        self.assertEqual(r._heal_streak, 0)

    def test_web_state_propagates_heal_count_and_diagnosis(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("app.service.LOCAL", root / "local"), patch("app.service.DIAG", root / "diag"):
                svc = Service(cfg(), offline=True)
                ws = WebState(svc, svc.cfg, ["逻各斯"], ["变形同构体"])
                diag_payload = {
                    "stage": "卖出干员",
                    "reason": "装备格没看清",
                    "fatal": False,
                    "heal_count": 2,
                    "heal_streak": 3,
                    "max_heal_streak": 3,
                    "attempts": [{"t": 100.0, "stage": "卖出干员", "reason": "波动", "action": "冷静重扫落稳", "ok": True}],
                    "suggestion": "请核对盘面后按 F8。",
                }
                svc.post(
                    heal_count=2,
                    diagnosis=diag_payload,
                    log="⚡ 自动自愈（第 2 次）[刷新商店]：遇「未停稳」，已执行冷静重扫落稳，继续运行。",
                )
                snap = ws.snapshot()
                self.assertEqual(snap["heal_count"], 2)
                self.assertEqual(snap["diagnosis"]["stage"], "卖出干员")
                self.assertEqual(snap["logs"][-1]["kind"], "metric")

    def test_real_historical_captures_replay_if_present(self):
        diag_dir = Path(__file__).resolve().parent.parent / "diagnostics"
        p_122116 = diag_dir / "preview_20261225_122116_935419_03d1a.png"
        l_122133 = diag_dir / "last_20261225_122133_800949_07566.png"
        j_122133 = diag_dir / "run_20261225_122133_800949_07566.json"
        if not (p_122116.is_file() and l_122133.is_file() and j_122133.is_file()):
            self.skipTest("本机无历史实机诊断图，跳过实机回放校验")
        import cv2 as cv
        import numpy as np
        import vision

        def imread_u(p):
            return cv.imdecode(np.fromfile(str(p), np.uint8), cv.IMREAD_COLOR)

        meta = json.loads(j_122133.read_text(encoding="utf-8"))
        old_full = imread_u(p_122116)
        new_band = imread_u(l_122133)
        bx0, by0, bx1, by1 = meta["capture_band"]
        size = tuple(meta["size"])
        new_full = old_full.copy()
        new_full[by0:by1, bx0:bx1] = new_band

        clk = VirtualClock()
        class ReplayWin:
            def __init__(self):
                self.d_sent = False
            def size(self): return size
            def check(self): pass
            def release_all(self): pass
            def key(self, name, hold_ms=20):
                clk.sleep(hold_ms / 1000.0)
                if name == "D":
                    self.d_sent = True
            def click(self, x, y, count=1):
                # 旧报告未保存刷新方式，新版默认点击；仅接受一次正确的刷新操作。
                if self.d_sent or count != 1 or (x, y) != vision.refresh_button(size):
                    raise AssertionError("历史回放收到非预期点击")
                clk.sleep(.02)
                self.d_sent = True
            def grab(self, rect=None):
                clk.sleep(0.016)
                src = new_full if self.d_sent else old_full
                return src if rect is None else src[rect[1]:rect[3], rect[0]:rect[2]]

        v = vision.Vision(None)
        c = Controller(ReplayWin(), v, vision, meta["end_settings"], clock=clk, sleep=clk.sleep, mode="实机")
        s0 = c.read(fast=False)
        s1 = c.refresh(s0)
        self.assertEqual(c.stats.report()["valid_refresh"], 1)
        self.assertEqual(c.stats.report()["unconfirmed_d"], 0)
        self.assertEqual(s1.cards, ("见钱眼开玩偶", "浊心斯卡蒂", "星源", "承曦格雷伊", "霍尔海雅", "克莱门莎"))

    def test_unfused_buy_auto_locks_already_elite_slot_and_carry_pending_resumes_sale(self):
        # 1) 复现 143614：9 号格实际已是精锐「逻各斯」却被误记在 initial 中，10 号格为普通「逻各斯」；
        #    买入第 3 张「逻各斯」未触发三选一、直接落在 5 号格 -> 自动点查 9/10 号格，识别 9 号精锐并锁格保护，
        #    将新买普通「逻各斯」登记到 5 号格，0 暂停直接续跑！
        opts = cfg(
            [("逻各斯", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            initial={"8": "锏", "9": "逻各斯", "10": "逻各斯", "7": "诗怀雅", "6": "诗怀雅"},
            limit=1,
        )
        s0 = frame(("汲取者之喙", "逻各斯", "归溟幽灵鲨", "霍尔海雅", "车尔尼", "缪尔赛思"),
                   occupied=[1, 2, 3, 6, 7, 8, 9, 10], token=1)
        r, w = ctl(opts, s0)
        w.taken = {5: "逻各斯", 6: "诗怀雅", 7: "诗怀雅", 8: "锏", 9: "逻各斯", 10: "逻各斯"}
        w.detail_is_elite = lambda img: w.selected == ("bench", 9)

        def normal_land_no_fusion(game, slot_1b):
            # 模拟 9 号已是精锐，买入槽 2（0-based idx=1）「逻各斯」未触发三连，正常落进 5 号格！
            b = list(game.s.bench)
            b[4] = 1
            cs = list(game.s.cards)
            cs[slot_1b - 1] = ""
            game.s = replace(game.s, cards=tuple(cs), bench=tuple(b), signature=2)

        w.on_click = normal_land_no_fusion
        after = r.buy(w.s, 1)
        self.assertEqual(after.kind, "shop")
        self.assertEqual(r.book.locked, {9: "逻各斯"})
        self.assertNotIn(9, r.book.allowed)
        self.assertEqual(r.book.held.get(5), "逻各斯")
        self.assertEqual(r.book.held.get(10), "逻各斯")
        self.assertEqual(r._heal_count, 1)

        # 2) 上轮暂停时尚未卖掉的待卖精锐（carry_pending），下一轮 F8 开跑自检核实同名且仍为精锐后自动续接卖出！
        from app.simulator import ToyShop
        clk = VirtualClock()
        s_pend = frame(occupied=[1, 2, 3, 8, 9], token=10)
        w2 = ToyShop(clk, clk.sleep, s_pend)
        w2.taken = {8: "锏", 9: "逻各斯"}
        w2.detail_is_elite = lambda img: w2.selected == ("bench", 9)
        r2 = Controller(
            w2, w2, w2,
            cfg([("逻各斯", STACK)], slots=[7, 8, 9], initial={"8": "锏"}, limit=1),
            clock=clk, sleep=clk.sleep, mode="模拟",
            operators=("逻各斯", "锏"),
            carry_pending={9: ("逻各斯", "待卖精锐")},
        )
        r2._reconcile_startup(s_pend)
        self.assertEqual(r2.book.pending, {9: ("逻各斯", "待卖精锐")})
        self.assertNotIn(9, r2.book.held)
        self.assertNotIn(9, r2.book.locked)

    def test_choice_same_cards_fade_never_fakes_chain_fusion_and_restore_never_collapses_open_shop(self):
        # 1) 复现 144702 Bug#1：三选一点「遥」后前 100ms 仍是同一组三选一退场变暗（changed=True 但卡未换），
        #    绝不能误判“触发场上精锐合成”，必须等到真正切回普通商店并落位 8 号格！
        s_ch = choice(("遥", "蕾缪安", "荒芜拉普兰德"), occupied=[1, 2, 3, 9, 10], token=1)
        r, w = ctl(cfg([("锏", STACK)], slots=[4, 5, 6, 7, 8, 9, 10], initial={"9": "锏"}), s_ch)
        w.taken = {8: "遥", 9: "锏", 10: "诗怀雅"}
        seq = [
            replace(s_ch, signature=2),  # 同一组三选一轻微变暗，changed=True，但不是新三选一！
            replace(s_ch, signature=3),
            frame(("甲", "乙", "丙", "丁", "戊", "己"), occupied=[1, 2, 3, 8, 9, 10], token=4),
        ]
        orig_grab = w.grab

        def seq_grab(rect=None):
            if w.trace and seq:
                w.sleep(.035)
                w.s = seq.pop(0)
            return orig_grab(rect)

        w.on_click = lambda game, slot_1b: None
        w.grab = seq_grab
        after = r.buy(s_ch, 3)
        self.assertEqual(after.kind, "shop")
        self.assertEqual(after.bench[7], 1)
        self.assertFalse(any("触发场上精锐合成" in (e.get("text") or "") for e in r.stats.events))

        # 2) 复现 144702 Bug#2：商店/三选一已展开（shop_collapsed=False）但左侧有详情（detail="遥"）时，
        #    _restore_shop() 绝不能反向点击 shop_toggle 把界面点收起，改为安全点空白关闭详情！
        r2, w2 = ctl(cfg([("锏", STACK)], limit=1), s_ch)
        toggle_clicks = []
        dismiss_calls = []
        w2.shop_collapsed = lambda img: False
        w2.shop_toggle = lambda size: ("toggle", 1)
        w2.detail = lambda img: "遥"
        w2.dismiss_confirm = lambda: dismiss_calls.append(True)
        orig_click2 = w2.click
        def track_click(kind, i, count=1):
            if kind == "toggle":
                toggle_clicks.append(True)
                return
            orig_click2(kind, i, count)
        w2.click = track_click
        res = r2._restore_shop()
        self.assertIsNone(res)
        self.assertEqual(toggle_clicks, [])
        self.assertEqual(len(dismiss_calls), 1)

        # 3) 若商店真的收起（shop_collapsed=True）且首次点展开被吞，_restore_shop(allow_choice=True) 会自动补点 1 次并允许展开三选一
        r3, w3 = ctl(cfg([("锏", STACK)], limit=1), replace(s_ch, kind="unknown", aligned=False, enabled=False))
        collapsed = [True]
        clicks = []
        w3.shop_collapsed = lambda img: collapsed[0]
        w3.shop_toggle = lambda size: ("toggle", 1)
        def flaky_toggle(kind, i, count=1):
            if kind == "toggle":
                clicks.append(True)
                if len(clicks) >= 2:
                    collapsed[0] = False
                    w3.s = s_ch
        w3.click = flaky_toggle
        res3 = r3._restore_shop(timeout=1.4, allow_choice=True)
        self.assertEqual(res3.kind, "choice")
        self.assertEqual(len(clicks), 2)

    def test_startup_collapsed_shop_auto_expands_and_confirm_dismiss_avoids_left_detail_panel(self):
        # 1) 复现 145912：F8 开跑时若商店正处于收起状态（展开 ▲），启动自检自动点开商店并正常继续，不再报“没能确认换卡”硬停。
        collapsed = [True]
        toggle_clicks = []
        r, w = ctl(cfg([("锏", STACK)], limit=1), replace(frame(), kind="unknown", aligned=False, enabled=False))
        w.shop_collapsed = lambda img: collapsed[0]
        w.shop_toggle = lambda size: ("toggle", 1)
        orig_click = w.click

        def click_expand(kind, i, count=1):
            if kind == "toggle":
                toggle_clicks.append(True)
                collapsed[0] = False
                w.s = frame()
                return
            orig_click(kind, i, count)

        w.click = click_expand
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r.run()
        self.assertEqual(len(toggle_clicks), 1)
        self.assertEqual(r.stats.report()["valid_refresh"], 1)

        # 2) 复现 150037：双击买卡第二下被吞停在「确认购买」时，
        #    a) buy() 应在 confirm_stuck_timeout 内快退（远小于 2.4s），绝不原地干卡 2.4 秒；
        #    b) _dismiss_confirm() 绝不点左侧详情面板覆盖区（x <= 560），依次点右侧安全空区直到确认购买真正消失！
        r2, w2 = ctl(cfg([("黍", SELL)], limit=1), cards("黍"))
        w2.size = lambda: (2560, 1440)
        r2.size = (2560, 1440)
        r2.g = type("G", (), {
            "point": staticmethod(lambda sz, kind, i, **kw: (1790, 1250) if kind == "card" else (kind, i + 1)),
            "band": staticmethod(lambda sz: None),
        })()
        dismiss_coords = []
        swallowed = [True]
        orig_click2 = w2.click

        def real_coord_click(x, y, count=1):
            w2.check()
            w2.sleep(.044 if count == 2 else .012)
            if isinstance(x, int) and isinstance(y, int):
                if count == 2 and x == 1790:
                    if swallowed[0]:
                        swallowed[0] = False
                        w2.s = replace(w2.s, cards=("确认购买", *w2.s.cards[1:]), signature=70)
                        return
                    b = list(w2.s.bench)
                    b[9] = 1
                    w2.taken[10] = "黍"
                    w2.s = replace(w2.s, cards=("", *w2.s.cards[1:]), bench=tuple(b), signature=71)
                    return
                dismiss_coords.append((x, y))
                # 模拟第一处备选未消掉，第二处右侧顶缘空区成功取消「确认购买」
                if len(dismiss_coords) >= 2:
                    w2.s = replace(w2.s, cards=("黍", *w2.s.cards[1:]), signature=72)
                return
            orig_click2(x, y, count)

        w2.click = real_coord_click
        t0 = w2.clock()
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r2.run()
        elapsed = w2.clock() - t0
        self.assertGreaterEqual(len(dismiss_coords), 2)
        # 全部取消点均严格避开左侧 0..560 详情面板（在 2560 宽下即 x > 900）
        for cx, cy in dismiss_coords:
            self.assertGreater(cx, 900, f"取消点 ({cx},{cy}) 落入左侧详情面板覆盖区")
        self.assertLess(elapsed, 1.8, f"卡确认购买快退+自愈总耗时过长: {elapsed:.2f}s")
        self.assertEqual(r2._heal_count, 1)
        self.assertEqual(r2.stats.report()["completed"], 1)

    def test_mimic_fusion_spawning_into_rightmost_empty_slot_succeeds(self):
        # 复现 151325 实机场景：5=诗怀雅、7=逻各斯、9=逻各斯、10=空位，
        # 拖拟态物质触发三合一后，游戏清空 7/9 号格并将精锐逻各斯落到最右空位 10 号格并弹出三选一！
        s_before = frame(
            ("甲", "乙", "丙", "丁", "戊", "己"),
            occupied=[1, 2, 3, 5, 7, 9],
            gear=("", "", "", "", "拟态物质"),
            money=22,
            token=1,
        )
        r, w = ctl(
            cfg([("锏", STACK), ("逻各斯", STACK)], slots=[4, 5, 6, 7, 8, 9, 10],
                initial={"5": "诗怀雅", "7": "逻各斯", "9": "逻各斯"}),
            s_before,
        )
        r.gear_names[4] = "拟态物质"
        w.taken = {5: "诗怀雅", 7: "逻各斯", 9: "逻各斯"}

        def drag_mimic(x1, y1, x2, y2):
            w.check()
            w.trace.append((w.clock(), "drag", (x1, y1), (x2, y2)))
            w.sleep(.04)
            w.taken = {5: "诗怀雅", 10: "逻各斯"}
            w.s = choice(("锏", "克莱门莎", "史尔特尔"), occupied=[1, 2, 3, 5, 10], token=2)

        w.drag = drag_mimic
        res = r._use_mimic(s_before)
        self.assertIsNotNone(res)
        self.assertEqual(res.kind, "choice")
        self.assertEqual(r.book.pending, {10: ("逻各斯", "待卖精锐")})
        self.assertEqual(r.book.held, {5: "诗怀雅"})
        self.assertEqual(r.deferred_gifts, set())

    def test_start_in_choice_reconciles_unregistered_bench_after_returning_to_shop(self):
        # 复现中途停在三选一后直接按 F8：完成三选一回到普通商店时，自动补查备战区未登记的旧干员（普通登记/非目标保护/精锐锁格）。
        s_ch = choice(("锏", "克莱门莎", "史尔特尔"), occupied=[1, 2, 3, 5, 10], token=1)
        r, w = ctl(
            cfg([("锏", STACK)], slots=[4, 5, 6, 7, 8, 9, 10], initial={}, limit=1),
            s_ch,
        )
        w.taken = {5: "诗怀雅", 9: "锏", 10: "逻各斯"}
        w.detail_is_elite = lambda img: w.selected == ("bench", 10)
        w.on_click = lambda game, idx: setattr(
            game, "s", frame(("甲", "乙", "丙", "丁", "戊", "己"), occupied=[1, 2, 3, 5, 9, 10], token=2)
        )
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r.run()
        self.assertEqual(r.book.locked.get(10), "逻各斯")
        self.assertIn(5, r._temp_protected)
        self.assertEqual(r.book.held.get(9), "锏")

    def test_store_gear_full_holder_replace_modal_safely_cancels_and_advances_to_next_holder(self):
        # 复现 154153 实机场景：1/2 号装备仓游戏内已满 2/2（本地记 0/2），拖「变形同构体」过去会弹出「销毁并替换」并收起商店（shop_collapsed=True）；
        # _store_gear() 应安全点「展开」取消弹窗（绝不替换）、把 1 号标满 2/2、自动顺延存进 2 号空仓并继续运行！
        s0 = frame(
            ("甲", "乙", "丙", "丁", "戊", "己"),
            occupied=[1, 2, 3],
            gear=("", "", "", "变形同构体", ""),
            token=1,
        )
        r, w = ctl(
            cfg(
                [("锏", STACK)],
                slots=[4, 5, 6, 7, 8, 9, 10],
                locks={"1": "星源", "2": "夏栎", "3": "承曦格雷伊"},
                gear_holders={"1": 0, "2": 0, "3": 0},
                keep={"变形同构体": 2},
                clear_gear=True,
                limit=1,
            ),
            s0,
        )
        r.gear_names[3] = "变形同构体"
        r.last_gear_scene = s0
        r._gear_dirty = False
        collapsed = [False]
        drag_targets = []
        expand_clicks = []
        w.shop_collapsed = lambda img: collapsed[0]
        w.shop_toggle = lambda size: ("toggle", 1)

        def drag_to_holder(x1, y1, x2, y2):
            w.check()
            w.sleep(.04)
            drag_targets.append(y2)
            if y2 == 1:
                # 1 号仓实际已满：弹出「销毁并替换」+ 商店收起
                collapsed[0] = True
                w.s = replace(s0, kind="unknown", aligned=False, enabled=False, signature=10)
            else:
                # 2 号仓有空位：顺利存入，装备 4 号格清空
                w.s = frame(("甲", "乙", "丙", "丁", "戊", "己"), occupied=[1, 2, 3], gear=("", "", "", "", ""), token=20)

        orig_click = w.click

        def click_expand(kind, i, count=1):
            if kind == "toggle":
                expand_clicks.append(True)
                collapsed[0] = False
                w.s = replace(s0, signature=11 + len(expand_clicks))
                return
            orig_click(kind, i, count)

        w.drag = drag_to_holder
        w.click = click_expand
        res1 = r.equipment(s0)
        self.assertEqual(r.book.holders[1], 2)
        self.assertEqual(len(expand_clicks), 1)
        self.assertEqual(res1.kind, "shop")
        self.assertEqual(r.gear_names[3], "变形同构体")
        # 下一步直接顺延存进 2 号装备仓成功！
        res2 = r.equipment(res1)
        self.assertEqual(r.book.holders[2], 1)
        self.assertEqual(res2.gear[3], 0)
        self.assertEqual(drag_targets, [1, 2])


if __name__ == "__main__":
    unittest.main()
