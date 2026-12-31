"""详情等级及顶部盟约回归。用模拟识别结果测试裁剪和安全边界。"""
import unittest
from unittest.mock import patch

import cv2 as cv
import numpy as np

from vision import Vision, _detect_synergy_xs, _stack_crop


class LevelAndSynergyTests(unittest.TestCase):
    def setUp(self):
        self.image = np.full((1004, 1680, 3), 28, np.uint8)
        self.vision = Vision()

    def test_obscured_or_dim_wings_cannot_authorize_sale(self):
        for brightness in (0, 155):
            self.image[322:350, 80:109] = brightness
            self.assertIsNone(self.vision.detail_is_elite(self.image))
        # 高亮的下半翼看似单翼，上半翼变暗时仍须复核。
        self.image[332:345, 82:107] = 235
        self.assertIsNone(self.vision.detail_is_elite(self.image))
        self.image[322:332, 80:109] = 28
        self.image[345:350, 80:109] = 28
        self.assertIs(self.vision.detail_is_elite(self.image), False)
        for side in (np.s_[315:332, 72:116], np.s_[345:358, 72:116], np.s_[315:358, 72:82]):
            occluded = self.image.copy()
            occluded[side] = 0
            self.assertIsNone(self.vision.detail_is_elite(occluded))
        for invalid in (None, np.zeros((1, 1, 3)), np.zeros((200, 160, 1))):
            self.assertIsNone(self.vision.detail_is_elite(invalid))

    def test_stack_crop_keeps_all_digits_and_ignores_ring_edges(self):
        for number in ("0", "7", "20", "220", "250", "999", "1200"):
            with self.subTest(number=number):
                crop = np.full((46, 112, 3), 45, np.uint8)
                crop[:8, :5] = 170
                crop[:8, -5:] = 170
                for i in range(len(number)):
                    left = 56 - 11 * len(number) + 22 * i
                    crop[10:36, left:left+18] = 245
                initial = _stack_crop(crop)
                retry = _stack_crop(crop, retry=True)
                if len(number) == 1:
                    self.assertEqual(initial.shape, crop.shape)
                    self.assertLess(retry.shape[1], crop.shape[1])
                else:
                    self.assertEqual(np.count_nonzero(initial == 245), np.count_nonzero(crop == 245))
                    self.assertEqual(retry.shape, crop.shape)
                    if len(number) == 2:
                        self.assertNotIn(170, initial)

    @patch("vision.detail_has_e2_emblem", return_value=True)
    @patch("vision.reader")
    def test_lv1_rechecks_weak_or_duplicated_digit(self, reader, emblem):
        self.image[325:355, 143:146] = 245
        batch = reader.return_value.batch
        for first in [("1", .447), ("1", .648), ("11", .786)]:
            with self.subTest(first=first):
                batch.return_value = [first, ("LV 1", .94), ("1", .98)]
                self.assertIs(self.vision.detail_is_elite(self.image), False)
        standard, wide, mask = batch.call_args.args[0]
        self.assertGreater(standard.shape[0], 44)
        self.assertGreater(wide.shape[1], standard.shape[1])
        self.assertEqual(set(np.unique(mask)), {0, 255})

    @patch("vision.detail_has_e2_emblem", return_value=True)
    @patch("vision.reader")
    def test_two_digit_levels_and_unresolved_conflicts(self, reader, emblem):
        batch = reader.return_value.batch
        for level in ("20", "LV60", "90"):
            batch.return_value = [(level, .99)] * 3
            self.assertIs(self.vision.detail_is_elite(self.image), True)
        for reads in [[("1", .99), ("60", .96), ("1", .92)],
                      [("11", .98), ("1", .45), ("6X0", .98)]]:
            batch.return_value = reads
            self.assertIsNone(self.vision.detail_is_elite(self.image))
        # 第二位仍有显著亮字，即使文字识别一致漏读也禁止当普通。
        self.image[325:355, 165:171] = 245
        batch.return_value = [("1", .99)] * 3
        self.assertIsNone(self.vision.detail_is_elite(self.image))

    def test_ring_alignment_including_left_shifted_six(self):
        for count, base in [(n, 840 - (n - 1) * 47.25) for n in range(1, 8)] + [(6, 593), (8, 532.5)]:
            with self.subTest(count=count, base=base):
                self.image.fill(28)
                for i in range(count):
                    cv.circle(self.image, (round(base + 94.5 * i), 113), 25, (220, 225, 230), 3, cv.LINE_AA)
                xs = _detect_synergy_xs(self.image)
                self.assertEqual(len(xs), min(7, count))
                self.assertAlmostEqual(xs[0], base, delta=2.5)

    @patch("vision._detect_synergy_xs", return_value=[593, 687.5])
    @patch("vision.reader")
    def test_retry_keeps_hundreds_and_thousands(self, reader, detect):
        batch = reader.return_value.batch
        batch.side_effect = [[("265", .57), ("1200r", .98), ("远见", .99), ("投资人", .99)],
                             [("265", .99), ("1200", .99)]]
        self.assertEqual(self.vision.synergies(self.image), {"远见": 265, "投资人": 1200})
        for call in batch.call_args_list:
            for crop in call.args[0][:2]:
                height, width = crop.shape[:2]
                self.assertGreaterEqual(height, 42)
                self.assertGreaterEqual(width / height, 56 / 23)
