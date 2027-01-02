"""Wave 3 稳定性压测：1200 步状态机混沌压测、多分辨率/亮度扰动矩阵与长时内存/磁盘/句柄防漏体检。"""
from dataclasses import replace
import gc
import json
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import MagicMock

import cv2 as cv
import numpy as np

from app.controller import Controller
from app.metrics import Metrics
from app.rules import KEEP, SELL, STACK, Pause
from app.service import Service, prune_generated_files
from app.simulator import frame
from platform_win.native import Dib
from tests.test_antistop import PanelShop
from tests.test_core import cfg, choice
from vision import Vision
from vision.cache import Templates
from vision.features import Signature
from vision.geometry import band, normalize


class ChaosFuzz1200Tests(unittest.TestCase):
    def test_1200_step_stateful_chaos_fuzz_zero_missell(self):
        """在保护格、精锐锁格、装备仓与 KEEP 主力全程紧邻工作格的高压下连续跑 1200 步随机混沌流，验证零误卖、零双卖、零卡死。"""
        rng = random.Random(20270101)
        protected_slots = {1, 2, 3}
        work_slots = [5, 6, 7, 8, 9, 10]
        pool_noise = ("甲", "乙", "丙", "丁", "戊", "己", "庚", "辛")
        pool_choice = ("银灰", "山", "能天使", "星熊", "闪灵", "塞雷娅")

        # 初始化盘面：1 号未勾选保护普通干员、2 号精锐锁、3 号装备仓干员
        taken = {1: "阿米娅", 2: "可露希尔", 3: "山"}
        elite_map = {1: False, 2: True, 3: False}
        money = 45
        token = 1
        stats = {"refresh": 0, "buys": 0, "elites": 0, "choices": 0, "sells": 0, "gray_recoveries": 0}

        def make_shop_cards():
            cards = [rng.choice(pool_noise) for _ in range(6)]
            # 随机注入高价值目标/三连/秒卖干员，制造高频混合买卖与连锁三选一
            for idx in range(6):
                p = rng.random()
                if p < 0.16:
                    cards[idx] = "逻各斯"
                elif p < 0.30:
                    cards[idx] = "黍"
                elif p < 0.40:
                    cards[idx] = "锏"
                elif p < 0.48:
                    cards[idx] = "夕"
            return tuple(cards)

        def make_scene(*, kind="shop", cards=None, enabled=None):
            nonlocal token
            token += 1
            if kind == "choice":
                c3 = cards or tuple(rng.sample(pool_choice, 3))
                return choice(c3, occupied=taken, money=money, token=token)
            en = (money >= 2) if enabled is None else enabled
            return frame(cards or make_shop_cards(), occupied=taken, enabled=en, free=en, money=money, token=token)

        init_scene = make_scene()

        class ChaosShop(PanelShop):
            def __init__(self, initial):
                super().__init__(initial)
                self._pending_cards = None

            def key(self, name, hold_ms=20):
                super().key(name, hold_ms)
                if name == "D":
                    stats["refresh"] += 1
                    nonlocal money
                    if money < 12:
                        money = 30
                    self._pending_cards = make_shop_cards()

            def grab(self, rect=None):
                self.check()
                self.sleep(.012 if rect else .018)
                if self.refresh_start is None:
                    return self.s
                delta = self.clock() - self.refresh_start
                if delta < .095:
                    if .019 <= delta < .045:
                        return replace(self.s, signature="上轮残影")
                    return self.s
                cards = self._pending_cards or make_shop_cards()
                if delta < .252:
                    return replace(self.s, aligned=False, cards=cards, signature=("上滑", self.serial))
                self.s = make_scene(kind="shop", cards=cards, enabled=(money >= 2))
                self.refresh_start = None
                self._pending_cards = None
                return self.s

        shop = ChaosShop(init_scene)
        shop.taken = dict(taken)
        shop.elite = dict(elite_map)
        config = cfg(
            [("逻各斯", STACK), ("黍", STACK), ("锏", KEEP), ("夕", SELL)],
            slots=work_slots,
            locks={"2": "可露希尔"},
            gear_holders={"3": 1},
            refresh_mode="key",
            limit=5000,
        )
        ctl = Controller(
            shop, shop, shop, config, mode="模拟", clock=shop.clock, sleep=shop.sleep,
            operators=list(pool_noise) + list(pool_choice) + ["阿米娅", "可露希尔", "山", "逻各斯", "黍", "锏", "夕"],
        )

        def on_refresh(game):
            nonlocal money
            stats["refresh"] += 1
            if money < 12:
                money = 30
            game.s = make_scene(kind="shop")

        def on_click(game, slot):
            nonlocal money
            stats["buys"] += 1
            cur = game.s
            op = cur.cards[slot - 1]
            is_choice = cur.kind == "choice"
            if not is_choice:
                # 偶发扣到 0 金，逼出「买完变灰键 → 先卖精锐/奖励回款」的真实高压分支
                cost = 3
                if rng.random() < 0.25 and money <= 12:
                    money = 0
                else:
                    money = max(0, money - cost)
            else:
                stats["choices"] += 1

            # 判断是否在工作格里已有 2 只同名普通干员 → 触发 3 合 1 精锐 + 三选一奖励
            same_normal = sorted(
                s for s in work_slots
                if game.taken.get(s) == op and not game.elite.get(s, False)
            )
            if len(same_normal) >= 2:
                keep_slot, gone_slot = same_normal[0], same_normal[1]
                game.taken.pop(gone_slot)
                game.elite.pop(gone_slot, None)
                game.elite[keep_slot] = True
                stats["elites"] += 1
                # 触发三选一（有时夹带已完成的 KEEP 干员「锏」，测试绝不会被选为待卖奖励）
                c_list = list(rng.sample(pool_choice, 3))
                if op == "锏" or rng.random() < 0.25:
                    c_list[0] = "锏"
                taken.clear()
                taken.update(game.taken)
                game.s = make_scene(kind="choice", cards=tuple(c_list))
                return

            empties = [s for s in work_slots if s not in game.taken]
            self.assertTrue(empties, "满仓时控制器不应发起无合成的买入")
            dest = empties[0]
            # 10% 概率在三选一奖励落地时落到另一个空工作格，测试意外落点复核分支
            if is_choice and len(empties) >= 2 and rng.random() < 0.10:
                dest = empties[1]
            game.taken[dest] = op
            game.elite[dest] = False
            taken.clear()
            taken.update(game.taken)
            if is_choice:
                en = money >= 2
                if not en:
                    stats["gray_recoveries"] += 1
                game.s = make_scene(kind="shop", enabled=en)
            else:
                new_cards = list(cur.cards)
                new_cards[slot - 1] = ""
                en = money >= 2
                game.s = make_scene(kind="shop", cards=tuple(new_cards), enabled=en)

        def on_sell(game, kind, slot):
            nonlocal money
            self.assertEqual(kind, "bench")
            self.assertNotIn(slot, protected_slots, f"严重红线违规：尝试卖出保护/锁格/装备仓 {slot} 号格！")
            self.assertIn(slot, game.taken, f"尝试卖出空位 {slot} 号格！")
            op = game.taken[slot]
            self.assertNotEqual(op, "锏", "严重红线违规：尝试卖出 KEEP 主力「锏」！")
            self.assertIn(slot, ctl.book.pending, f"尝试卖出未登记 pending 的 {slot} 号格！")
            game.taken.pop(slot)
            game.elite.pop(slot, None)
            game.viewing = ""
            taken.clear()
            taken.update(game.taken)
            money += 5
            stats["sells"] += 1
            # 卖出回款后若原商店为灰键，恢复为可刷新
            cur_cards = game.s.cards if game.s.kind == "shop" else make_shop_cards()
            game.s = make_scene(kind="shop", cards=cur_cards, enabled=(money >= 2))

        shop.on_refresh = on_refresh
        shop.on_click = on_click
        shop.on_sell = on_sell

        scene = shop.s
        keep_locked_seen = False
        for step in range(1200):
            # 若所有格都满且商店为灰键无待卖（极端低金兜底），注入回合金币继续压测
            if scene.kind == "shop" and not scene.enabled and not ctl.book.pending:
                money = 30
                shop.s = make_scene(kind="shop", enabled=True)
                scene = shop.s
            scene = ctl._step(scene)

            # 每一步硬不变量核验
            self.assertEqual(shop.taken.get(1), "阿米娅", f"step={step} 保护格 1 受损")
            self.assertEqual(shop.taken.get(2), "可露希尔", f"step={step} 精锐锁 2 受损")
            self.assertEqual(shop.taken.get(3), "山", f"step={step} 装备仓 3 受损")
            if any(s in ctl.book.locked and ctl.book.locked[s] == "锏" for s in ctl.book.locked):
                keep_locked_seen = True
                # 一旦「锏」合出精锐锁，后续任意步都不得丢失
                locked_jian_slots = [s for s, n in ctl.book.locked.items() if n == "锏"]
                for js in locked_jian_slots:
                    self.assertEqual(shop.taken.get(js), "锏", f"step={step} 精锐锁「锏」丢失")
                    self.assertTrue(shop.elite.get(js), f"step={step} 精锐锁「锏」星级异常")

        # 验证受保护格从未被点击过一次
        for ev in shop.events("click"):
            if len(ev) >= 4 and ev[2] == "bench":
                self.assertNotIn(ev[3], protected_slots, f"保护格被点击：{ev}")

        # 确认 1200 步确实充分压测到了每一条核心链路，且模拟商店自身零违规问题（零付费/双灰刷新、零叠刷、零误卖）
        self.assertEqual(shop.problems, [])
        self.assertGreater(stats["refresh"], 100)
        self.assertGreater(stats["buys"], 100)
        self.assertGreater(stats["elites"], 20)
        self.assertGreater(stats["choices"], 20)
        self.assertGreater(stats["sells"], 80)
        self.assertTrue(keep_locked_seen, "1200 步混沌流中应当触发并锁定至少一次 KEEP 精锐「锏」")

    def test_click_refresh_and_custom_sell_key_400_steps(self):
        """压测默认点击刷新模式（refresh_mode='click'）+ 自定义 Q/Z 键 400 步，确认绝不按 D/X 且零误卖保护格。"""
        rng = random.Random(20270102)
        work_slots = [6, 7, 8, 9, 10]
        protected_slots = {1, 2}
        taken = {1: "阿米娅", 2: "可露希尔"}
        elite_map = {1: False, 2: True}
        pool = ("甲", "乙", "丙", "丁", "逻各斯", "夕")
        token = 1
        stats = {"click_refresh": 0, "z_sells": 0, "elites": 0}

        def next_cards():
            return tuple(rng.choice(pool) for _ in range(6))

        def make_scene(*, kind="shop", cards=None):
            nonlocal token
            token += 1
            if kind == "choice":
                return choice(("银灰", "山", "能天使"), occupied=taken, money=35, token=token)
            return frame(cards or next_cards(), occupied=taken, enabled=True, free=True, money=35, token=token)

        class ClickRefreshShop(PanelShop):
            supports_click_refresh = True

            def __init__(self, initial):
                super().__init__(initial)
                self._pending_cards = None

            @staticmethod
            def refresh_button(size):
                return ("refresh", 0)

            def key(self, name, hold_ms=20):
                self.check()
                self.trace.append((self.clock(), name, self.selected))
                self.sleep(hold_ms / 1000)
                if name in ("D", "X", "Q"):
                    self.problems.append(f"不应按出 {name}")
                elif name == "Z":
                    kind, i = self.selected
                    self.selected = None
                    self.on_sell(self, kind, i)

            def click(self, kind, i, count=1):
                if kind == "refresh":
                    self.check()
                    self.trace.append((self.clock(), "click", kind, i, count))
                    self.sleep(.015)
                    stats["click_refresh"] += 1
                    self.refresh_start = self.clock()
                    self.serial += 1
                    self._pending_cards = next_cards()
                    return
                super().click(kind, i, count)

            def grab(self, rect=None):
                self.check()
                self.sleep(.012 if rect else .018)
                if self.refresh_start is None:
                    return self.s
                delta = self.clock() - self.refresh_start
                if delta < .095:
                    return self.s
                cards = self._pending_cards or next_cards()
                if delta < .252:
                    return replace(self.s, aligned=False, cards=cards, signature=("上滑", self.serial))
                self.s = make_scene(kind="shop", cards=cards)
                self.refresh_start = None
                self._pending_cards = None
                return self.s

        shop = ClickRefreshShop(make_scene())
        shop.taken = dict(taken)
        shop.elite = dict(elite_map)
        config = cfg(
            [("逻各斯", STACK), ("夕", SELL)],
            slots=work_slots,
            locks={"2": "可露希尔"},
            refresh_mode="click",
            refresh_key="Q",
            sell_key="Z",
            limit=2000,
        )
        ctl = Controller(
            shop, shop, shop, config, mode="模拟", clock=shop.clock, sleep=shop.sleep,
            operators=["甲", "乙", "丙", "丁", "逻各斯", "夕", "银灰", "山", "能天使", "阿米娅", "可露希尔"],
        )

        def on_click(game, slot):
            cur = game.s
            op = cur.cards[slot - 1]
            same_normal = sorted(s for s in work_slots if game.taken.get(s) == op and not game.elite.get(s, False))
            if len(same_normal) >= 2:
                game.taken.pop(same_normal[1])
                game.elite[same_normal[0]] = True
                stats["elites"] += 1
                taken.clear()
                taken.update(game.taken)
                game.s = make_scene(kind="choice")
                return
            empties = [s for s in work_slots if s not in game.taken]
            dest = empties[0]
            game.taken[dest] = op
            game.elite[dest] = False
            taken.clear()
            taken.update(game.taken)
            if cur.kind == "choice":
                game.s = make_scene(kind="shop")
            else:
                nc = list(cur.cards)
                nc[slot - 1] = ""
                game.s = make_scene(kind="shop", cards=tuple(nc))

        def on_sell(game, kind, slot):
            self.assertEqual(kind, "bench")
            self.assertNotIn(slot, protected_slots)
            self.assertIn(slot, ctl.book.pending)
            game.taken.pop(slot)
            game.elite.pop(slot, None)
            game.viewing = ""
            taken.clear()
            taken.update(game.taken)
            stats["z_sells"] += 1
            game.s = make_scene(kind="shop", cards=game.s.cards)

        shop.on_click = on_click
        shop.on_sell = on_sell

        scene = shop.s
        for _ in range(400):
            scene = ctl._step(scene)
            self.assertEqual(shop.taken.get(1), "阿米娅")
            self.assertEqual(shop.taken.get(2), "可露希尔")

        self.assertEqual(shop.problems, [])
        self.assertGreater(stats["click_refresh"], 50)
        self.assertGreater(stats["z_sells"], 40)
        self.assertGreater(stats["elites"], 5)

    def test_ban_yan_warmup_mimic_coin_chaos_400_steps(self):
        """压测 ban 炎模式（150 远见预热 + 拟态物质 + 盟约之币拖拽 + 远见 999 自动停买）400 步全链路。"""
        from app.rules import COIN_GEAR, MIMIC_GEAR
        rng = random.Random(20270103)
        work_slots = [5, 6, 7, 8, 9, 10]
        taken = {1: "阿米娅"}
        elite_map = {1: False}
        gear_bar = [""] * 5
        money = 28
        vision_stack = 0
        token = 1
        stats = {"mimic_drags": 0, "coin_drags": 0, "jian_buys": 0, "logos_buys": 0, "refresh": 0}

        def next_cards():
            pool = ("甲", "乙", "丙", "丁", "逻各斯", "锏", MIMIC_GEAR)
            return tuple(rng.choice(pool) for _ in range(6))

        def make_scene(*, kind="shop", cards=None):
            nonlocal token
            token += 1
            if kind == "choice":
                return choice(("银灰", "山", "能天使"), occupied=taken, gear=tuple(gear_bar), money=money, token=token)
            c = cards or next_cards()
            prices = tuple(4 if x == MIMIC_GEAR else 3 for x in c)
            return frame(c, occupied=taken, gear=tuple(gear_bar), prices=prices,
                         enabled=(money >= 2), free=(money >= 2), money=money, token=token)

        class WarmupShop(PanelShop):
            def __init__(self, initial):
                super().__init__(initial)
                self._pending_cards = None

            def synergies(self, img, valid_bonds=None):
                return {"远见": vision_stack, "炎": 0}

            def key(self, name, hold_ms=20):
                super().key(name, hold_ms)
                if name == "D":
                    stats["refresh"] += 1
                    nonlocal money
                    if money < 12:
                        money = 32
                    # 偶发在最右空装备格刷出盟约之币
                    if not gear_bar[4] and rng.random() < 0.20:
                        gear_bar[4] = COIN_GEAR
                    self._pending_cards = next_cards()

            def grab(self, rect=None):
                self.check()
                self.sleep(.012 if rect else .018)
                if self.refresh_start is None:
                    return self.s
                delta = self.clock() - self.refresh_start
                if delta < .095:
                    return self.s
                cards = self._pending_cards or next_cards()
                if delta < .252:
                    return replace(self.s, aligned=False, cards=cards, signature=("上滑", self.serial))
                self.s = make_scene(kind="shop", cards=cards)
                self.refresh_start = None
                self._pending_cards = None
                return self.s

        shop = WarmupShop(make_scene())
        shop.taken = dict(taken)
        shop.elite = dict(elite_map)
        config = cfg(
            [("锏", STACK)],
            strategy="ban_yan_999",
            earn_mode="mix",
            earn_targets=[{"name": "逻各斯", "enabled": True, "action": STACK}],
            vision_warmup=150,
            use_coin_gear=True,
            use_mimic_gear=True,
            slots=work_slots,
            refresh_mode="key",
            limit=2000,
        )
        ctl = Controller(
            shop, shop, shop, config, mode="模拟", clock=shop.clock, sleep=shop.sleep,
            operators=["甲", "乙", "丙", "丁", "逻各斯", "锏", "银灰", "山", "能天使", "阿米娅"],
            items=[COIN_GEAR, MIMIC_GEAR],
        )

        def on_click(game, slot):
            nonlocal money, vision_stack
            cur = game.s
            op = cur.cards[slot - 1]
            if op == MIMIC_GEAR:
                money = max(0, money - 4)
                for idx in range(4, -1, -1):
                    if not gear_bar[idx]:
                        gear_bar[idx] = MIMIC_GEAR
                        break
                nc = list(cur.cards)
                nc[slot - 1] = ""
                game.s = make_scene(kind="shop", cards=tuple(nc))
                return
            if cur.kind == "shop":
                money = max(0, money - 3)
            if op == "锏":
                self.assertGreaterEqual(vision_stack, 150, "未达 150 远见预热前绝不能提前买「锏」！")
                stats["jian_buys"] += 1
            elif op == "逻各斯":
                stats["logos_buys"] += 1
                vision_stack += 35

            same_normal = sorted(s for s in work_slots if game.taken.get(s) == op and not game.elite.get(s, False))
            if len(same_normal) >= 2:
                game.taken.pop(same_normal[1])
                game.elite[same_normal[0]] = True
                taken.clear()
                taken.update(game.taken)
                game.s = make_scene(kind="choice")
                return
            empties = [s for s in work_slots if s not in game.taken]
            dest = empties[0]
            game.taken[dest] = op
            game.elite[dest] = False
            taken.clear()
            taken.update(game.taken)
            if cur.kind == "choice":
                game.s = make_scene(kind="shop")
            else:
                nc = list(cur.cards)
                nc[slot - 1] = ""
                game.s = make_scene(kind="shop", cards=tuple(nc))

        def on_drag(game, src_kind, src_i, dst_kind, dst_i):
            nonlocal money, vision_stack
            self.assertEqual((src_kind, dst_kind), ("gear", "bench_drag"))
            self.assertNotEqual(dst_i, 1, "绝不能把装备拖给未勾选保护格 1！")
            gname = gear_bar[src_i - 1]
            gear_bar[src_i - 1] = ""
            if gname == COIN_GEAR:
                stats["coin_drags"] += 1
                money += 2
                game.s = make_scene(kind="shop", cards=game.s.cards)
            elif gname == MIMIC_GEAR:
                stats["mimic_drags"] += 1
                op = game.taken[dst_i]
                if op == "逻各斯":
                    vision_stack += 35
                same_normal = sorted(s for s in work_slots if game.taken.get(s) == op and not game.elite.get(s, False))
                self.assertGreaterEqual(len(same_normal), 2)
                keep_slot = min(same_normal)
                drop_slot = [s for s in same_normal if s != keep_slot][0]
                game.taken.pop(drop_slot)
                game.elite[keep_slot] = True
                taken.clear()
                taken.update(game.taken)
                game.s = make_scene(kind="choice")

        def on_sell(game, kind, slot):
            nonlocal money
            self.assertEqual(kind, "bench")
            self.assertNotEqual(slot, 1)
            game.taken.pop(slot)
            game.elite.pop(slot, None)
            game.viewing = ""
            taken.clear()
            taken.update(game.taken)
            money += 5
            game.s = make_scene(kind="shop", cards=game.s.cards)

        shop.on_click = on_click
        shop.on_drag = on_drag
        shop.on_sell = on_sell

        scene = shop.s
        for _ in range(400):
            if scene.kind == "shop" and not scene.enabled and not ctl.book.pending:
                money = 32
                shop.s = make_scene(kind="shop")
                scene = shop.s
            nxt = ctl._step(scene)
            if nxt == "STOP":
                break
            scene = nxt
            self.assertEqual(shop.taken.get(1), "阿米娅")

        self.assertEqual(shop.problems, [])
        self.assertGreater(stats["logos_buys"], 4)
        self.assertGreater(stats["jian_buys"], 4, "跨过 150 远见后应自动解锁并购入主目标「锏」")
        self.assertGreater(stats["coin_drags"], 2)
        self.assertGreater(stats["mimic_drags"], 1)


class LongRunResourceLeakTests(unittest.TestCase):
    def test_metrics_6000_cycle_bounds_memory_and_preserves_exact_totals(self):
        t = [0.0]
        m = Metrics("模拟", clock=lambda: t[0])
        for i in range(6000):
            t[0] += 0.35
            m.capture.append(4.2)
            m.sizes.append("band")
            m.timings["fast_scan"].append(2.1)
            m.send_d()
            t[0] += 0.12
            m.settled()
            if i % 100 == 0:
                m.event("自愈恢复", reason="test")
        rep = m.report("压测结束")
        self.assertLessEqual(len(m.events), 4000)
        self.assertLessEqual(len(m.capture), 4000)
        self.assertLessEqual(len(m.timings["fast_scan"]), 2000)
        self.assertEqual(rep["d_attempts"], 6000)
        self.assertEqual(rep["valid_refresh"], 6000)
        self.assertEqual(rep["heal_count"], 60)
        encoded = json.dumps(rep, ensure_ascii=False).encode("utf-8")
        self.assertLess(len(encoded), 1500 * 1024, "6000 轮报告体积应保持紧凑")

    def test_service_filelog_cap_and_prune_generated_files(self):
        svc = Service({}, offline=True)
        for i in range(4500):
            svc.post(log=f"line-{i}")
        self.assertLessEqual(len(svc._filelog), 4000)
        self.assertEqual(svc._filelog[-1][1], "line-4499")

        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            # 创建 55 个程序生成文件与 1 个用户自建文件
            for i in range(55):
                p = d / f"preview_20270101_{i:04d}.png"
                p.write_bytes(b"x")
                os.utime(p, (1_700_000_000 + i, 1_700_000_000 + i))
            user_file = d / "my_manual_screenshot.png"
            user_file.write_bytes(b"keep-me")

            removed = prune_generated_files(d, "preview_2*.png", keep=40)
            self.assertEqual(removed, 15)
            rem_gen = sorted(p.name for p in d.glob("preview_2*.png"))
            self.assertEqual(len(rem_gen), 40)
            self.assertEqual(rem_gen[0], "preview_20270101_0015.png")
            self.assertTrue(user_file.is_file(), "用户自定义文件绝不可被自动清理")

    def test_templates_known_bucket_cap_and_dib_idempotent_cleanup(self):
        tpl = Templates(None)
        strip = np.full((40, 140), 230, dtype=np.uint8)
        strip[8:30, 10:60] = 30
        sig = Signature(
            np.zeros((120, 70), np.uint8), np.zeros((96, 18), np.uint8), (),
            (True, False, False, False, False, False),
            (strip,) + (np.zeros((40, 140), np.uint8),) * 5,
            (True,) * 6, (), (), np.zeros((26, 53), np.uint8), skin="light",
        )
        for k in range(15):
            tpl.learn_known(sig, (1920 + k * 2, 1080), targets=("锏",), cards=("银灰", "", "", "", "", ""))
        self.assertLessEqual(len(tpl.known), 8)

        # 验证 Dib.close 幂等且 __del__ 兜底不漏句柄也不二次释放
        api = MagicMock()
        api.create_dc.return_value = 101
        api.select.return_value = 202
        buf = (np.zeros((4, 4, 4), dtype=np.uint8))
        ptr = buf.ctypes.data

        def fake_create_dib(src, info_p, usage, bits_p, sec, off):
            bits_p._obj.value = ptr
            return 303

        api.create_dib.side_effect = fake_create_dib
        d = Dib(api, 99, 4, 4)
        d.close()
        d.close()
        del d
        gc.collect()
        api.select.assert_called_with(101, 202)
        self.assertEqual(api.delete.call_count, 1)
        self.assertEqual(api.delete_dc.call_count, 1)


@unittest.skipUnless(os.environ.get("CODEX_REAL_FRAMES"), "需指定原图目录 CODEX_REAL_FRAMES")
class MultiResJitterRealFrameTests(unittest.TestCase):
    def test_brightness_and_resolution_jitter_on_choice_and_shop(self):
        folder = Path(os.environ["CODEX_REAL_FRAMES"])
        v = Vision()
        cases = (
            ("ursus_choice_174607", "choice", ("酒神", "烛煌", "逻各斯"), 13),
            ("ursus_choice_3gold_174721", "choice", ("机械师", "蕾缪安", "缪尔赛思"), 15),
            ("ursus_jian_as_tong_173753", "shop", ("投机骰子", "旅骨", "陨星", "锏", "瑰盐", "逻各斯"), 9),
        )
        for stem, kind, expected_cards, money in cases:
            raw = cv.imdecode(np.fromfile(folder / f"{stem}.png", np.uint8), cv.IMREAD_COLOR)
            for size in ((1600, 900), (1920, 1080), (2560, 1440), (3840, 2160)):
                x, y, r, b = band(size) if raw.shape[1] == 2329 else (0, 0, *size)
                resized = cv.resize(raw, (r - x, b - y), interpolation=cv.INTER_AREA)
                for alpha in (0.94, 1.06):
                    with self.subTest(stem=stem, size=size, alpha=alpha):
                        jittered = cv.convertScaleAbs(resized, alpha=alpha, beta=0)
                        sc = v.scan(jittered, origin=(x, y), size=size, fast=False, balance=True)
                        self.assertEqual(sc.kind, kind)
                        self.assertTrue(all(sc.signature.at_base))
                        self.assertEqual(sc.money, money)
                        got = sc.cards[3:] if kind == "choice" else sc.cards
                        self.assertEqual(got, expected_cards)
