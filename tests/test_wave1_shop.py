"""三选一、付费反例与右侧控件的离线回放。"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2 as cv
import numpy as np

import vision
from tests.test_vision import picture
from vision import Vision, _is_choice_zeros, _read_money, geometry
from vision.features import buttons, stripe_position
from vision.geometry import CARD, band, normalize, set_shop_calibration, viewport_affine

SIZES = ((1600, 900), (1920, 1080), (2560, 1440), (3840, 2160))


def calibration(size, *, scale=1., dy=10., **extra):
    _, _, sx, sy = viewport_affine(size)
    return dict(w=size[0], h=size[1], x1=CARD[0]*sx, x6=(CARD[0]+950*scale)*sx,
                y1=(948+dy)*sy, y6=(948+dy)*sy, **extra)


class ShopGuards(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_shop_calibration, geometry.get_shop_calibration())
        set_shop_calibration(None)

    def test_gray_diagnostics_and_upgrade_must_use_current_frame(self):
        v = Vision()
        for fast in (True, False):
            for reason, slots in (("layout", []), ("zero_unread", [4, 6]), ("upgrade", [1]),
                                  ("nonzero", [4]), ("names", [5])):
                with self.subTest(reason=reason, fast=fast), patch("vision.reader") as r:
                    im = picture(choice=True)
                    if reason in ("layout", "upgrade"):
                        i = 2 if reason == "layout" else 0
                        x = CARD[i]
                        im[810:916, x-60:x+60] = 170
                        im[900:926, x-30:x+30] = 55
                        v._upgrade_slot = i
                    if reason in ("zero_unread", "nonzero"):
                        for idx in slots:
                            x = CARD[idx-1]
                            im[742:786, x+22:x+65] = 0
                    pair = ("6", .97) if reason == "nonzero" else ("", .0)
                    r.return_value.batch.side_effect = lambda crops: [pair] * len(crops)
                    r.return_value.names.return_value = ["夕", "", "锏"]
                    scene = v.scan(im, fast=fast)
                    self.assertEqual(scene.kind, "unknown")
                    self.assertFalse(scene.aligned)
                    self.assertTrue(v.last_diag["buttons_gray"])
                    self.assertEqual(v.last_diag["choice_fail_detail"], reason)
                    self.assertEqual(v.last_diag.get("choice_failed_slots", []), slots)
                    self.assertNotIn("未检测到", v.last_diag["fail_reason"])
                    for slot in slots:
                        self.assertIn(str(slot), v.last_diag["fail_reason"])
                    if reason == "nonzero":
                        r.return_value.batch.assert_called_once()
        v.scan(np.zeros_like(im))
        self.assertIn("未检测到", v.last_diag["fail_reason"])

    @patch("vision.reader")
    def test_tight_before_wide_and_conflicting_retry_veto(self, r):
        im = picture(choice=True)
        x = CARD[4]
        im[742:786, x+22:x+65] = 0
        im[754:775, x+34:x+48] = (190, 220, 20)
        batch = r.return_value.batch
        for token in ("1", "4", "6", "8", "9", "4.", "①"):
            batch.side_effect = [[("0", .6)], [("0", .99), (token, .95)]]
            self.assertFalse(_is_choice_zeros(normalize(im), (False,)*3 + (True,)*3))
            first, retry = batch.call_args_list[-2:]
            tight, = first.args[0]
            jade, wide = retry.args[0]
            self.assertEqual(tight.shape[:2], (46, 44))
            self.assertEqual(wide.shape[:2], (44, 43))
            self.assertEqual(set(np.unique(jade)), {0, 255})
            self.assertEqual(jade[0, 0, 0], 255)

    def test_free_banner_and_name_cache_fast_full(self):
        im = picture(choice=True)
        im[625:663, 1520:1640] = (155, 230, 40)
        im[663:696, 1530:1635, 0] += 10
        self.assertEqual(buttons(normalize(im)), (False, True))
        v = Vision()
        with patch("vision.reader") as r:
            r.return_value.names.return_value = ["山", "夕", "黍"]
            for fast in (True, False, True):
                s = v.scan(im, fast=fast)
                self.assertEqual((s.kind, s.cards[3:]), ("choice", ("山", "夕", "黍")))
            r.return_value.names.assert_called_once()
            r.return_value.batch.assert_not_called()
            im[946, CARD[4]] = 0
            v.scan(im, fast=True)
            self.assertEqual(r.return_value.names.call_count, 2)

    def test_calibration_boundary_and_dark_terminal_stripe(self):
        for size in SIZES:
            for scale in (.96, 1., 1.04, .85, 1.11):
                with self.subTest(size=size, scale=scale):
                    set_shop_calibration(calibration(size, scale=scale))
                    expected = viewport_affine if .96 <= scale <= 1.04 else geometry.shop_card_affine
                    self.assertEqual(geometry.shop_right_affine(size), expected(size))
            set_shop_calibration(calibration(size, rx=1234., ry=650.))
            self.assertEqual(geometry.native_right(size, *geometry.REFRESH_BUTTON), (1234, 650))
            stripe = np.full((50, 140), 50, np.uint8)
            stripe[5:10, 12:80] = 95
            stripe[20:42, 12:80] = 225
            scaled = cv.resize(stripe, (round(size[0]/12), round(size[1]*50/1004)))
            self.assertTrue(stripe_position(cv.resize(scaled, (140, 50))))
            self.assertEqual(vision._slot_y_band("dark"), (943, 975))

    def test_scan_cache_tracks_fallback_even_when_primary_stays_blank(self):
        size = SIZES[1]
        im = cv.resize(picture(), size)
        _, _, sx, sy = viewport_affine(size)
        set_shop_calibration(calibration(size, dy=0, rx=1580*sx, ry=610*sy))
        v = Vision()
        with patch("vision.buttons", return_value=(True, False)), patch("vision.reader") as r:
            r.return_value.names.return_value = ["山"]*6
            r.return_value.batch.side_effect = lambda crops: [
                (str(int(c[0, 0, 0])), .99) if int(c[0, 0, 0]) in (11, 15) else ("", 0)
                for c in crops]
            with patch("vision._read_money", wraps=_read_money) as read:
                for money in (15, 15, 11):
                    vision._native_board_rect(im, (0, 0), size, 1552, 738, 1624, 786)[:] = money
                    scene = v.scan(im, balance=True, skip_free_check=True)
                    self.assertEqual(scene.money, money)
                self.assertEqual(read.call_count, 2)


@unittest.skipUnless(os.environ.get("CODEX_REAL_FRAMES"), "需指定原图目录 CODEX_REAL_FRAMES")
class ShopReplays(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_shop_calibration, geometry.get_shop_calibration())
        set_shop_calibration(None)

    @staticmethod
    def load(stem):
        file = Path(os.environ["CODEX_REAL_FRAMES"]) / (stem + ".png")
        return cv.imdecode(np.fromfile(file, np.uint8), cv.IMREAD_COLOR)

    def test_choices_all_resolutions_both_paths(self):
        for key, names, money in (("ursus_choice_174607", ("酒神", "烛煌", "逻各斯"), 13),
                                  ("ursus_choice_3gold_174721", ("机械师", "蕾缪安", "缪尔赛思"), 15)):
            raw = self.load(key)
            for size in SIZES:
                x, y, r, b = band(size) if "3gold" in key else (0, 0, *size)
                for mode in (cv.INTER_AREA, cv.INTER_LINEAR):
                    img = cv.resize(raw, (r-x, b-y), interpolation=mode)
                    for fast in (True, False):
                        with self.subTest(key=key, size=size, fast=fast, mode=mode):
                            s = Vision().scan(img, origin=(x, y), size=size, fast=fast, balance=True)
                            self.assertEqual((s.kind, s.aligned, s.cards[3:]), ("choice", True, names))
                            self.assertEqual(s.prices, (None, None, None, 0, 0, 0))
                            self.assertEqual(s.money, money)

    def test_paid_digits_in_gray_choice_layout(self):
        # 在真图第 5 槽替换 0，另外两张保持免费。即便双键灰掉也不能放行。
        raw = self.load("ursus_choice_174607")
        rect = vision._native_rect(raw, (0, 0), raw.shape[1::-1], CARD[4]+27, 747, CARD[4]+60, 781)
        for size in SIZES:
            for digit in "123456789":
                with self.subTest(size=size, digit=digit):
                    rect[:] = 12
                    cv.putText(rect, digit, (11, 36), cv.FONT_HERSHEY_SIMPLEX, 1.14,
                               (130, 240, 60), 3, cv.LINE_AA)
                    img = cv.resize(raw, size)
                    self.assertFalse(_is_choice_zeros(normalize(img), (False, False, False, False, True, False),
                                                      image=img, size=size))
                    for fast in (True, False):
                        self.assertEqual(Vision().scan(img, fast=fast).kind, "unknown")

    def test_gold_ring_is_not_a_zero_when_four_is_clipped(self):
        size = SIZES[1]
        im = cv.resize(self.load("ursus_shine_a_t450"), size, interpolation=cv.INTER_AREA)
        set_shop_calibration(dict(w=1920, h=1080, x1=474, y1=1007, x6=1560, y6=1007))
        self.assertFalse(_is_choice_zeros(normalize(im), (0, 0, 0, 1, 0, 0), image=im, size=size))

    def test_money_and_ordinary_shops(self):
        for stem, money in (("ursus_shine_a_t450", 15), ("ursus_jian_as_tong_173753", 9),
                            ("gear_round14_980p5s", 24)):
            raw = self.load(stem)
            for size in SIZES:
                with self.subTest(stem=stem, size=size):
                    set_shop_calibration(None)
                    img = cv.resize(raw, size)
                    s = Vision().scan(img, balance=True)
                    self.assertEqual((s.kind, s.aligned, s.money), ("shop", True, money))
                    self.assertFalse(Vision().shop_collapsed(img))
                    _, _, sx, sy = viewport_affine(size)
                    for cal in (calibration(size, scale=1.015),
                                calibration(size, rx=1580*sx, ry=610*sy)):
                        set_shop_calibration(cal)
                        self.assertEqual(_read_money(img, (0, 0), size), money)

    def test_mirrored_gear_portal_all_four_resolutions(self):
        from vision.geometry import detect_gear_dx
        for stem, mirrored in (("gear_round14_980p5s", True), ("gear_round14_985p0s", True),
                               ("ursus_dual_shine_b_t145", True), ("gear_boss_1274p5s", False)):
            raw = self.load(stem)
            for size in SIZES:
                with self.subTest(stem=stem, size=size):
                    img = cv.resize(raw, size, interpolation=cv.INTER_AREA)
                    self.assertEqual(detect_gear_dx(normalize(img), 0), -304 if mirrored else 0)
