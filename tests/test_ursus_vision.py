"""乌萨斯商店离线回放。窗口为模拟对象，识别、买前复核和落稳等待均用生产代码。"""
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import cv2 as cv
import numpy as np

from app.controller import Controller
from app.rules import MIMIC_GEAR, STACK
from app.simulator import VirtualClock
from tests.test_core import cfg
from tests.test_vision import moved, picture
from vision import Vision, geometry
from vision.features import _name_changed_mask, is_confirm_patch, is_zero
from vision.geometry import CARD, cut, detect_gear_dx, normalize


SIZE = (2560, 1440)
ORIGIN = (213, 631)


class ShopGuards(unittest.TestCase):
    def test_digits_one_through_nine_never_free(self):
        for digit in "123456789":
            for color in ((190, 255, 173), (85, 235, 110), (190, 200, 30), (255, 255, 255)):
                for scale in (.72, .9, 1.13):
                    for thick in (1, 2, 3):
                        price = np.zeros((44, 43, 3), np.uint8)
                        cv.putText(price, digit, (8, 35), cv.FONT_HERSHEY_SIMPLEX,
                                   scale, color, thick, cv.LINE_AA)
                        self.assertFalse(is_zero(price), (digit, color, scale, thick))

    def test_dim_or_uniform_stripe_is_not_confirm(self):
        for color in ((115, 127, 121), (121, 145, 112), (100, 115, 126)):
            self.assertFalse(is_confirm_patch(np.full((40, 140, 3), color, np.uint8)))
        for alpha in (.6, 1):
            img = (picture() * alpha).astype(np.uint8)
            for x in CARD:
                self.assertFalse(is_confirm_patch(img[928:968, x-60:x+80]))

    def test_first_two_unsettled_slots_and_collapsed_shop_block_map_switch(self):
        v = Vision()
        clean = picture()
        with patch("vision.reader") as get_reader, patch("vision.detect_bench_dx", return_value=-42), \
                patch("vision.detect_gear_dx", return_value=-346):
            get_reader.return_value.batch.side_effect = lambda crops: [("3", .99)] * len(crops)
            get_reader.return_value.names.side_effect = lambda crops: ["山"] * len(crops)
            v.scan(clean, fast=True)
            self.assertTrue(v._dx_synced)
            original = v.dx_state()
            self.assertEqual(original["gear_dx"], -346)
            with patch("vision.detect_bench_dx", return_value=0), patch("vision.detect_gear_dx", return_value=0):
                for i in (0, 1):
                    s = v.scan(moved(clean, 18, [i]))
                    self.assertFalse(s.signature.at_base[i])
                    self.assertEqual(v.dx_state(), original)
                with patch.object(v, "shop_collapsed", return_value=True):
                    v.scan(clean)
                    self.assertEqual(v.dx_state(), original)
                v.scan(clean)
                self.assertEqual((v.bench_dx, v.gear_dx), (0, 0))


@unittest.skipUnless(os.environ.get("CODEX_REAL_FRAMES"), "需指定原图目录 CODEX_REAL_FRAMES")
class UrsusReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(os.environ["CODEX_REAL_FRAMES"])
        def load(name):
            return cv.imdecode(np.fromfile(folder / (name + ".png"), np.uint8), cv.IMREAD_COLOR)
        cls.before = load("ursus_mimic_before_174708")
        cls.confirm = load("ursus_confirm_slot0_t628")
        cls.after = load("ursus_mimic_after_174708")
        cls.choice = load("ursus_choice_3gold_174721")
        cls.shine_a = load("ursus_shine_a_t450")
        cls.shine_b = load("ursus_shine_b_t470")

    def test_detail_bar_is_not_a_portal_and_confirm_cannot_resync(self):
        band = normalize(self.confirm)
        self.assertEqual(detect_gear_dx(band, -42), -346)
        v = Vision()
        before = v.scan(self.before)
        self.assertEqual((v.bench_dx, v.gear_dx), (-42, -346))
        self.assertEqual(before.gear, (0, 0, 0, 1, 1))
        # 单独移除生命条或确认名条，验证另一道保护独立生效。
        base = normalize(self.before)
        for rect in ((437, 463, 548, 499), (CARD[0]-60, 928, CARD[0]+80, 968)):
            partial = band.copy()
            cut(partial, *rect)[:] = cut(base, *rect)
            self.assertFalse(v._can_sync_dx(partial))
        with patch("vision.detect_gear_dx", return_value=-41):
            for fast in (True, False):
                during = v.scan(self.confirm, fast=fast)
                self.assertEqual(during.cards[0], "确认购买")
                self.assertEqual(during.gear, before.gear)
                self.assertEqual((v.bench_dx, v.gear_dx), (-42, -346))
        after = v.scan(self.after, origin=ORIGIN, size=SIZE, fast=True)
        self.assertTrue(v.slot_changed(before, after, 0))
        self.assertEqual(after.gear, (0, 0, 1, 1, 1))

    def test_buy_mimic_through_confirmation_without_timeout(self):
        clock = VirtualClock()
        window = Mock()
        window.size.return_value = SIZE
        def grab(rect):
            if rect is None:
                return self.before
            self.assertEqual(rect, geometry.band(SIZE))
            clock.sleep(.03)
            if clock() <= .15:
                return self.confirm[631:, 213:2542]
            return self.after
        window.grab.side_effect = grab
        opts = cfg([], earn_mode="focus", earn_targets=[
            {"name": "逻各斯", "action": STACK, "enabled": True}])
        ctl = Controller(window, Vision(), geometry, opts, clock=clock, sleep=clock.sleep, mode="模拟")
        before = ctl.read(full=True)
        self.assertEqual((before.money, before.prices[0]), (15, 4))
        self.assertEqual(ctl.book.mimic_shop_action(before, ctl.gear_names), ("buy_mimic", 0))
        after = ctl._buy_mimic(before, 0)
        window.click.assert_called_once_with(*geometry.point(SIZE, "card", 0), count=2)
        self.assertLess(clock(), 2.2)
        self.assertEqual((after.money, after.cards[0]), (11, ""))
        self.assertEqual(after.gear, (0, 0, 1, 1, 1))
        self.assertEqual(ctl.gear_names[2], MIMIC_GEAR)
        self.assertEqual(ctl.v.gear_dx, -346)

    def test_gold_choice_cold_start_both_paths(self):
        band = normalize(self.choice, ORIGIN, SIZE)
        for x in CARD[3:]:
            self.assertTrue(is_zero(cut(band, x+22, 742, x+65, 786)))
            self.assertTrue(is_zero(cut(band, x+27, 747, x+60, 781)))
        for fast in (True, False):
            v = Vision()
            for _ in range(2):
                s = v.scan(self.choice, origin=ORIGIN, size=SIZE, fast=fast)
                self.assertEqual((s.kind, s.aligned, s.signature.skin), ("choice", True, "dark"))
                self.assertEqual(s.signature.active, (False, False, False, True, True, True))
                self.assertEqual(s.signature.at_base, (True,) * 6)
                self.assertEqual(s.cards, ("", "", "", "机械师", "蕾缪安", "缪尔赛思"))
                self.assertEqual(s.prices, (None, None, None, 0, 0, 0))

    def test_shine_in_both_directions_full_and_cropped(self):
        for cropped in (False, True):
            v = Vision()
            def scan(img):
                if cropped:
                    return v.scan(img[631:, 213:2542], origin=ORIGIN, size=SIZE, fast=True)
                return v.scan(img, fast=True)
            a, b = scan(self.shine_a), scan(self.shine_b)
            for start, end in ((a, b), (b, a)):
                self.assertTrue(start.aligned and end.aligned)
                self.assertFalse(_name_changed_mask(start.signature, end.signature)[4])
                self.assertFalse(v.changed(start, end))
                self.assertLess(v.motion(start, end), 1)
                self.assertFalse(v.slot_changed(start, end, 4))

    def test_fade_name_change_and_portrait_change_are_not_shine(self):
        v = Vision()
        first = v.scan(self.shine_b, fast=True)
        for factor in (.55, .70, .85):
            faded = self.shine_b.copy()
            faded[1074:] = faded[1074:] * factor
            last = v.scan(faded, fast=True)
            self.assertTrue(v.changed(first, last))
            self.assertGreaterEqual(v.motion(first, last), 1)
            self.assertFalse(v.full_refresh_landed(first, last))
        for top, bottom, dim in ((928, 978, True), (928, 978, False), (810, 916, False)):
            img = self.shine_b.copy()
            def area(i):
                x1, y1 = geometry.native(SIZE, CARD[i]-60, top)
                _, y2 = geometry.native(SIZE, CARD[i]+60, bottom)
                return img[y1:y2, x1:x1+183]
            area(4)[:] = area(4)*.85 if dim else area(1)
            last = v.scan(img, fast=True)
            self.assertTrue(v.changed(first, last), (top, dim))
            self.assertGreaterEqual(v.motion(first, last), 1)
