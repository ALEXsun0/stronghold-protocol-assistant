"""三连、连锁奖励和暂停续卖。所有点击和按键只改变 PanelShop 的内存状态。"""
from dataclasses import replace
from unittest import TestCase

from app.controller import Controller
from app.rules import KEEP, STACK, Pause
from app.simulator import frame
from tests.test_antistop import PanelShop
from tests.test_core import cfg, choice


class Wave1Sale(TestCase):
    def make(self, scene, *, carry=None, **opts):
        shop = PanelShop(scene)
        opts.setdefault("slots", [6, 7, 8, 9, 10])
        config = cfg([("逻各斯", STACK), ("黍", STACK), ("锏", KEEP)], **opts)
        ctl = Controller(shop, shop, shop, config, mode="模拟", clock=shop.clock,
                         sleep=shop.sleep, operators=["夕", "银灰", "山"], carry_pending=carry)

        def sell(game, kind, slot):
            self.assertEqual(kind, "bench")
            self.assertEqual(game.taken.pop(slot), ctl.book.pending[slot][0])
            game.viewing = ""
            game.s = replace(game.s, bench=frame(occupied=game.taken).bench)

        shop.on_sell = sell
        return ctl, shop

    def test_chain_to_two_elites_then_reward_each_sold_once(self):
        initial = {6: "逻各斯", 7: "逻各斯", 8: "黍", 9: "黍"}
        scene = frame(("逻各斯", "山", "夕", "甲", "乙", "丙"), occupied=initial)
        ctl, shop = self.make(scene, initial=initial)
        shop.taken = dict(initial)

        def land(game, slot):
            name = game.s.cards[slot - 1]
            if name == "逻各斯":
                game.elite[6] = True
                game.taken.pop(7)
                game.s = choice(("夕", "黍", "山"), occupied=game.taken, token=1)
            elif name == "黍":
                game.elite[8] = True
                game.taken.pop(9)
                game.s = choice(("夕", "银灰", "山"), occupied=game.taken, token=2)
            else:
                self.assertEqual(name, "夕")
                game.taken[10] = name
                game.s = frame(occupied=game.taken, enabled=False, money=0, token=3)

        shop.on_click = land
        for _ in range(3):
            scene = ctl._step(scene)
        self.assertEqual(ctl.book.pending, {6: ("逻各斯", "待卖精锐"),
                                           8: ("黍", "待卖精锐"), 10: ("夕", "三选一")})
        for _ in range(3):
            scene = ctl._step(scene)
        self.assertEqual([x[2] for x in shop.events("X")], [("bench", i) for i in (6, 8, 10)])
        self.assertEqual(ctl._main_elites_sold, 2)
        self.assertFalse(ctl.book.pending or shop.taken or shop.events("D"))

    def test_elite_name_can_finish_sliding_after_quarter_second(self):
        ctl, shop = self.make(frame(occupied=[9]))
        ctl.book.pending[9] = ("逻各斯", "待卖精锐")
        shop.taken[9], shop.elite[9] = "逻各斯", True
        shop.detail = lambda pic: ("逻" if shop.clock() < .46 else "逻各斯") if shop.selected else ""
        ctl.sale(shop.s, 9)
        self.assertEqual([x[2] for x in shop.events("X")], [("bench", 9)])
        self.assertGreater(shop.events("X")[0][0], .46)

    def test_elite_always_requires_full_name_and_tier(self):
        for seen, tier in (("逻", True), ("银灰", True), ("锏", True),
                           ("逻各斯", False), ("逻各斯", None)):
            with self.subTest(seen=seen, tier=tier):
                ctl, shop = self.make(frame(occupied=[9]))
                ctl.book.pending[9] = ("逻各斯", "待卖精锐")
                shop.taken[9], shop.elite[9] = seen, tier
                with self.assertRaises(Pause):
                    ctl.sale(shop.s, 9)
                self.assertFalse(shop.events("X"))

    def test_gray_shop_unexpected_reward_slot_requires_name_and_work_slot(self):
        for slot, seen, tier, ok in ((9, "夕", False, True), (9, "银灰", False, False),
                                     (9, "夕", None, False), (9, "夕", True, False),
                                     (5, "夕", False, False)):
            with self.subTest(slot=slot, seen=seen, tier=tier):
                ctl, shop = self.make(choice(("夕", "银灰", "山")))

                def land(game, card):
                    game.s = frame(occupied=[slot], enabled=False, money=0, token=2)
                    game.taken[slot] = seen
                    game.elite[slot] = tier

                shop.on_click = land
                if ok:
                    landed = ctl._step(shop.s)
                    self.assertEqual(ctl.book.pending, {9: ("夕", "三选一")})
                    ctl._step(landed)
                else:
                    with self.assertRaises(Pause):
                        ctl._step(shop.s)
                self.assertEqual(len(shop.events("X")), int(ok))
                self.assertFalse(shop.events("D"))

    def test_gray_shop_resumes_only_matching_carry(self):
        for source, tier, seen, ok in (("三选一", False, "夕", True),
                                       ("待卖精锐", True, "逻各斯", True),
                                       ("三选一", False, "银灰", False),
                                       ("待卖精锐", None, "逻各斯", False),
                                       ("待卖精锐", True, "锏", False)):
            with self.subTest(source=source, tier=tier, seen=seen):
                expected = "夕" if source == "三选一" else "逻各斯"
                ctl, shop = self.make(frame(occupied=[8, 9], enabled=False, money=0),
                                      carry={9: (expected, source)})
                shop.taken = {8: "银灰", 9: seen}
                shop.elite[9] = tier
                s = ctl._reconcile_startup(shop.s)
                self.assertEqual(bool(ctl.book.pending), ok)
                if ok:
                    ctl._step(s)
                self.assertEqual(len(shop.events("X")), int(ok))
                self.assertFalse(any(x[2:4] == ("bench", 8) for x in shop.events("click")))
                self.assertFalse(shop.events("D"))

    def test_glow_alone_cannot_reinstate_pending_elite(self):
        ctl, shop = self.make(frame(occupied=[9]), carry={9: ("逻各斯", "待卖精锐")})
        shop.taken[9], shop.elite[9] = "逻各斯", None
        shop.elite_hints = lambda pic: ["elite"] * 10
        ctl._reconcile_startup(shop.s)
        self.assertFalse(ctl.book.pending or shop.events("X"))
        self.assertEqual(ctl.book.locked, {9: "逻各斯"})

    def test_completed_keep_is_never_selected_as_disposable_reward(self):
        ctl, shop = self.make(frame(occupied=[8]))
        ctl.book.locked[8] = "锏"
        ctl.book.reserved.add("锏")
        ctl.book.pending[9] = ("夕", "三选一")
        shop.taken = {8: "锏", 9: "夕"}
        shop.s = frame(occupied=shop.taken)
        ctl._step(shop.s)  # 保留完成，清除临时 reserved 名单，卖完普通奖励。
        self.assertIn("锏", ctl._completed_reserved)
        shop.s = choice(("锏", "夕", "银灰"), occupied=[8], token=3)

        def land(game, slot):
            self.assertEqual(slot, 5)
            game.taken[10] = "夕"
            game.s = frame(occupied=game.taken, token=4)

        shop.on_click = land
        landed = ctl._step(shop.s)
        self.assertEqual(ctl.book.pending, {10: ("夕", "三选一")})
        ctl._step(landed)
        self.assertEqual(shop.taken, {8: "锏"})

    def test_gray_carry_final_check_rejects_changed_name(self):
        ctl, shop = self.make(frame(occupied=[9], enabled=False), carry={9: ("夕", "三选一")})
        shop.taken[9] = "夕"
        s = ctl._reconcile_startup(shop.s)
        self.assertIn(9, ctl.book.pending)
        shop.taken[9] = "银灰"
        with self.assertRaises(Pause):
            ctl._step(s)
        self.assertFalse(shop.events("X"))

    def test_carry_waiting_behind_choice_when_shop_stays_gray(self):
        ctl, shop = self.make(choice(("夕", "银灰", "山"), occupied=[9]),
                              carry={9: ("逻各斯", "待卖精锐")})
        shop.taken[9], shop.elite[9] = "逻各斯", True
        ctl._need_post_choice_reconcile = True

        def land(game, slot):
            game.taken[10] = "夕"
            game.s = frame(occupied=game.taken, enabled=False, money=0, token=2)

        shop.on_click = land
        s = ctl._step(shop.s)
        s = ctl._step(s)
        ctl._step(s)
        self.assertEqual([x[2] for x in shop.events("X")], [("bench", 10), ("bench", 9)])
        self.assertFalse(shop.taken or ctl.book.pending or shop.events("D"))

    def test_work_slot_change_during_gray_carry_never_sells(self):
        ctl, shop = self.make(frame(occupied=[9], enabled=False), carry={9: ("夕", "三选一")})
        shop.taken[9] = "夕"
        dismiss = shop.dismiss_confirm

        def changed():
            dismiss()
            shop.s = frame(occupied=[9, 10], enabled=False)

        shop.dismiss_confirm = changed
        with self.assertRaises(Pause):
            ctl._reconcile_startup(shop.s)
        self.assertFalse(shop.events("X") or ctl.book.pending)

    def test_never_click_protected_or_holder_or_keep(self):
        for slot, name in ((4, "夕"), (5, "夕"), (7, "锏"), (8, "夕")):
            with self.subTest(slot=slot):
                ctl, shop = self.make(frame(occupied=[4, 5, 7, 8]), gear_holders={"5": 1},
                                      locks={"8": "夕"})
                ctl.book.pending[slot] = (name, "三选一")
                with self.assertRaises(Pause):
                    ctl.sale(shop.s, slot)
                self.assertFalse(shop.trace)
