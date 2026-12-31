"""12 月 30 日三次实机卖出暂停的离线回归。所有输入只发给 ToyShop。"""
import unittest
from dataclasses import replace
from threading import Event

from app.controller import Controller
from app.rules import Pause, SELL, settings
from app.simulator import ToyShop, VirtualClock, frame


class SaleStability(unittest.TestCase):
    def make(self, readings, *, name="逻各斯", slot=9, source=SELL, elite=False,
             opened=(), reuse=False, fallback=""):
        clock = VirtualClock()
        shop = ToyShop(clock, clock.sleep, frame(occupied=[slot]), cancelled=Event())
        cfg = settings({"slots": [slot], "targets": [{"name": name, "action": SELL, "enabled": True}]})
        ctl = Controller(shop, shop, shop, cfg, clock=clock, sleep=clock.sleep, mode="模拟",
                         operators=["山", "远山", "银灰", "黍", "逻各斯", "妮芙", "拉普兰德", "荒芜拉普兰德"])
        ctl.book.pending[slot] = (name, source)
        shop.taken[slot] = name
        if reuse:
            ctl.last_selection = ("bench", slot, name)
            shop.selected = ("bench", slot)
        names, panels = iter(readings), iter(opened)
        shop.detail = lambda pic: next(names, fallback) if shop.selected else ""
        shop.shop_collapsed = lambda pic: next(panels, True)
        shop.detail_is_elite = lambda pic: elite
        # 让每张截图都是独立对象，能检查保存的是否为拦截瞬间的图。
        original_grab = shop.grab

        def grab(rect=None):
            shop.latest = replace(original_grab(rect))
            return shop.latest

        shop.grab = grab
        return ctl, shop

    def assert_blocked(self, ctl, shop):
        with self.assertRaisesRegex(Pause, "防误卖") as caught:
            ctl.sale(shop.s, 9)
        self.assertTrue(caught.exception.fatal)
        self.assertFalse(any(event[1] == "X" for event in shop.trace))
        self.assertIsNone(ctl._pending_sale)
        self.assertIs(ctl.last_image, shop.latest)
        self.assertIsNot(ctl.last_image, ctl.before)
        return str(caught.exception)

    def test_slide_in_real_fragments_and_single_character_name(self):
        for slot, name, part in ((9, "逻各斯", "逻"), (7, "荒芜拉普兰德", "兰德"),
                                 (8, "妮芙", "妮"), (10, "黍", "")):
            with self.subTest(name=name):
                seq = ["", part, name, name]
                ctl, shop = self.make(seq + [name], name=name, slot=slot)
                ctl.sale(shop.s, slot)
                self.assertEqual([e[2] for e in shop.trace if e[1] == "X"], [("bench", slot)])
                self.assertEqual([e["seen"] for e in ctl.stats.events if e["event"] == "卖出验名"], seq)
                self.assertFalse(ctl.book.pending)

    def test_known_shorter_fragment_waits_before_direct_sale(self):
        for short, full in (("山", "远山"), ("拉普兰德", "荒芜拉普兰德")):
            with self.subTest(name=full):
                ctl, shop = self.make([short, short, full, full, full], name=full)
                ctl.sale(shop.s, 9)
                self.assertEqual(sum(e[1] == "X" for e in shop.trace), 1)
                ctl, shop = self.make([], name=full, fallback=short)
                ctl.sale(shop.s, 9)
                self.assertGreaterEqual(next(e[0] for e in shop.trace if e[1] == "X"), .20)
                self.assertFalse(ctl.book.pending)

    def test_short_target_waits_for_full_panel_even_if_first_three_frames_match(self):
        for short, full in (("山", "远山"), ("拉普兰德", "荒芜拉普兰德")):
            with self.subTest(name=short):
                ctl, shop = self.make([short] * 3, name=short, fallback=full)
                ctl._keep_ops.add(full)
                self.assertIn(full, self.assert_blocked(ctl, shop))
                ctl, shop = self.make([short] * 6 + [""], name=short, fallback=short)
                ctl.sale(shop.s, 9)
                self.assertEqual(sum(e[1] == "X" for e in shop.trace), 1)
                reads = [e for e in ctl.stats.events if e["event"] == "卖出验名"]
                self.assertGreaterEqual(reads[-1]["t"] - reads[7]["t"], 200)

    def test_other_keep_operator_blocks_even_on_reuse(self):
        for reuse in (False, True):
            for other in ("银灰", "黍"):
                with self.subTest(reuse=reuse, other=other):
                    ctl, shop = self.make([other, other], reuse=reuse, fallback="逻各斯")
                    ctl._keep_ops.add(other)
                    self.assertIn(other, self.assert_blocked(ctl, shop))

    def test_one_wrong_name_and_repeated_fragment_do_not_lock_out(self):
        for reuse in (False, True):
            ctl, shop = self.make(["银灰", "逻", "逻", "逻各斯", "逻各斯", "逻各斯"], reuse=reuse)
            ctl.sale(shop.s, 9)
            self.assertEqual(sum(e[1] == "X" for e in shop.trace), 1)
            self.assertEqual(sum(e[1] == "click" for e in shop.trace), int(not reuse))

    def test_unconfirmed_names_clear_once_after_panel_stabilizes(self):
        for seq, panels in ((["逻各斯", "逻", "逻各斯"], []),
                            (["逻各斯", "逻各斯", "逻各斯"], [True, False, True]),
                            (["银灰", "山", "银灰"], []), ([], [])):
            with self.subTest(seq=seq, panels=panels):
                ctl, shop = self.make(seq, opened=panels, fallback="逻")
                ctl.sale(shop.s, 9)
                self.assertEqual([e[2] for e in shop.trace if e[1] == "X"], [("bench", 9)])
                self.assertGreaterEqual(shop.clock(), .20)
                self.assertLess(shop.clock(), 1.5)

    def test_final_frame_non_keep_mismatch_can_clear_only_open_panel(self):
        for last in ("银灰", "逻", ""):
            ctl, shop = self.make(["逻各斯", "逻各斯", last])
            ctl.sale(shop.s, 9)
            self.assertEqual([e[2] for e in shop.trace if e[1] == "X"], [("bench", 9)])
        ctl, shop = self.make(["逻各斯"] * 3, opened=[True, True] + [False] * 100)
        with self.assertRaises(Pause) as caught:
            ctl.sale(shop.s, 9)
        self.assertFalse(caught.exception.fatal)
        self.assertFalse(any(e[1] == "X" for e in shop.trace))
        ctl, shop = self.make(["逻各斯", "逻各斯", "银灰"])
        ctl._keep_ops.add("银灰")
        self.assert_blocked(ctl, shop)

    def test_final_elite_must_pass(self):
        for last, opened, elite, source in (
            ("逻各斯", True, None, SELL),
            ("逻各斯", True, True, SELL), ("逻各斯", True, False, "待卖精锐"),
            ("逻各斯", True, None, "待卖精锐"),
        ):
            with self.subTest(last=last, opened=opened, elite=elite, source=source):
                ctl, shop = self.make(["逻各斯", "逻各斯", last], opened=[True, True, opened],
                                      elite=elite, source=source)
                self.assert_blocked(ctl, shop)

    def test_stop_while_waiting_for_full_name(self):
        ctl, shop = self.make([], fallback="逻各斯")
        original_detail = shop.detail

        def stop_in_panel(pic):
            if shop.selected:
                shop.cancelled.set()
                return "逻"
            return original_detail(pic)

        shop.detail = stop_in_panel
        with self.assertRaisesRegex(Pause, "停止"):
            ctl.sale(shop.s, 9)
        self.assertFalse(any(event[1] == "X" for event in shop.trace))
        self.assertIsNone(ctl._pending_sale)
