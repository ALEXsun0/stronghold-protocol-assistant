"""乌萨斯暗底商店的单字纠偏、流光与退场边界。"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2 as cv
import numpy as np

from vision import Vision
from vision.geometry import CARD, band, native, native_left
from vision.recognition import _clean_known, _known_catalog, reader


class SingleAliasTests(unittest.TestCase):
    def test_only_exact_unknown_single_with_known_target(self):
        names = _known_catalog()
        self.assertIn("锏", names)
        self.assertNotIn("铜", names)
        self.assertEqual(_clean_known("铜", names), "锏")
        self.assertEqual(_clean_known("铜", {"铜", "锏"}), "铜")
        self.assertEqual(_clean_known("铜", {"砾"}), "铜")
        for text in ("青铜", "铜锏", "铜人"):
            self.assertEqual(_clean_known(text, names), text)

    def test_detail_corrects_single_but_rejects_partial_long_name(self):
        frame = np.zeros((1004, 1680, 3), np.uint8)
        x, y = native_left(frame.shape[1::-1], 12, 273)
        frame[y+8:y+36, x+8:x+36] = 255
        with patch.object(reader(), "batch", return_value=[("铜", .999)]):
            self.assertEqual(Vision().detail(frame), "锏")
            frame[y+8:y+36, x+40:x+68] = 255
            self.assertEqual(Vision().detail(frame), "")


def card(frame, i):
    """仅用于 2560×1440 回放，取整张牌的中央部分，避开相邻卡。"""
    x, y = native(frame.shape[1::-1], CARD[i] - 70, 755)
    return frame[y:, x:x+245]


@unittest.skipUnless(os.environ.get("CODEX_REAL_FRAMES"), "需指定原图目录 CODEX_REAL_FRAMES")
class MultiGlowReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(os.environ["CODEX_REAL_FRAMES"])

        def load(name):
            return cv.imdecode(np.fromfile(folder / name, np.uint8), cv.IMREAD_COLOR)

        cls.shop = load("ursus_jian_as_tong_173753.png")
        cls.before = load("ursus_dual_shine_a_t125.png")
        cls.after = load("ursus_dual_shine_b_t145.png")

    def test_all_names_and_single_slot_review(self):
        v = Vision()
        for _ in range(2):
            self.assertEqual(v.scan(self.shop).cards, ("投机骰子", "旅骨", "陨星", "锏", "瑰盐", "逻各斯"))
        self.assertEqual(v.read_slot(self.shop, 3), "锏")

    def test_two_or_three_simultaneous_glows_in_both_directions(self):
        v = Vision()
        size = self.before.shape[1::-1]
        x, y, r, b = band(size)
        for count in (2, 3):
            frames = [self.before.copy(), self.after.copy()]
            if count == 3:
                # 复制两张实拍中的锡人供第三格同步闪烁，不把合成场景算作实拍。
                for image in frames:
                    card(image, 3)[:] = card(image, 1)
            for cropped in (False, True):
                with self.subTest(count=count, cropped=cropped):
                    a, z = [v.scan(f[y:b, x:r], origin=(x, y), size=size, fast=True)
                            if cropped else v.scan(f) for f in frames]
                    for start, end in ((a, z), (z, a)):
                        self.assertTrue(start.aligned and end.aligned)
                        self.assertIs(v.changed(start, end), False)
                        self.assertLess(v.motion(start, end), 1)
                        for i in range(6):
                            self.assertFalse(v.slot_changed(start, end, i))

    def test_four_or_more_dimming_slots_are_never_exempt(self):
        v = Vision()
        for count in (4, 5, 6):
            # 最容易误放的情况：单卡逐一看都符合金光条件，只有张数越界。
            bright, dim = self.after.copy(), self.before.copy()
            for i in (3, 0, 2, 4)[:count-2]:
                card(bright, i)[:] = card(self.after, 1)
                card(dim, i)[:] = card(self.before, 1)
            for fade in (False, True):
                with self.subTest(count=count, fade=fade):
                    if fade:
                        bright = self.before
                        dim = bright.copy()
                        for i in range(count):
                            card(dim, i)[:] = card(bright, i) * .70
                    a, z = (v.scan(f, fast=True) for f in (bright, dim))
                    self.assertIs(v.changed(a, z), True)
                    self.assertGreaterEqual(v.motion(a, z), 1)
                    self.assertFalse(v.full_refresh_landed(a, z))

    def test_early_shop_fade_cannot_be_both_changed_and_stationary(self):
        v = Vision()
        for frame in (self.before, self.after, self.shop):
            # 整店刚暗下 12% 时，立绘已明显变暗，名条却未必大幅变化。
            faded = frame.copy()
            faded[1074:] = frame[1074:] * .88
            a, z = (v.scan(f, fast=True) for f in (frame, faded))
            for start, end in ((a, z), (z, a)):
                self.assertTrue(v.changed(start, end))
                self.assertGreaterEqual(v.motion(start, end), 1)
                self.assertFalse(v.full_refresh_landed(start, end))

    def test_glow_does_not_mask_other_changes(self):
        v = Vision()
        a = v.scan(self.before, fast=True)
        for action in ("sold", "confirm", "slide", "dim", "portrait"):
            with self.subTest(action=action):
                image = self.after.copy()
                slot = card(image, 1)
                if action == "sold":
                    slot[:] = 0
                elif action == "confirm":
                    slot[-109:-42] = (180, 245, 125)
                elif action == "slide":
                    slot[:] = np.roll(slot, -18, axis=0)
                elif action == "dim":
                    slot[:] = slot * .65
                else:
                    slot[:135] = card(self.after, 2)[:135]
                z = v.scan(image, fast=True)
                if action == "confirm":
                    self.assertEqual(z.cards[1], "确认购买")
                self.assertTrue(v.changed(a, z))
                self.assertGreaterEqual(v.motion(a, z), 1)
