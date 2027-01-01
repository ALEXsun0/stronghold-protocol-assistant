"""卖出前的姓名、展开按钮、徽标与等级必须各自有明确证据。"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2 as cv
import numpy as np

from tests.test_detail_operators import DETAILS
from vision import Vision, geometry
from vision.features import detail_has_e2_emblem

SIZES = ((1600, 900), (1920, 1080), (2560, 1440), (3840, 2160))


class DetailGuards(unittest.TestCase):
    @patch("vision.reader")
    def test_expand_requires_whole_word_and_high_confidence(self, reader):
        frame = np.zeros((900, 1600, 3), np.uint8)
        v = Vision()
        for text, score, expected in (("展开", .84, False), ("展", .99, False),
                                      ("收起", .99, False), ("收起展开", .99, False),
                                      ("展开", .99, True)):
            with self.subTest(text=text, score=score):
                batch = reader.return_value.batch
                batch.reset_mock()
                batch.side_effect = lambda crops: [(text, score)] * len(crops)
                self.assertIs(v.shop_collapsed(frame), expected)
                if expected:
                    batch.assert_called_once()
                    self.assertGreaterEqual(batch.call_args.args[0][0].shape[0], 42)

    @patch("vision.detail_has_e2_emblem", return_value=True)
    @patch("vision.reader")
    def test_level_spelling_and_uncertain_evidence(self, reader, _emblem):
        frame = np.full((1004, 1680, 3), 30, np.uint8)
        frame[325:355, 143:147] = 250
        v = Vision()
        batch = reader.return_value.batch
        cases = {"LV.60": True, "Lv 50": True, "LV.90": True, "60": True,
                 "LV 1": False, "LV.1": False, "LV.19": None, "LV.91": None, "6x0": None, "": None}
        for text, expected in cases.items():
            with self.subTest(level=text):
                batch.return_value = [(text, .99)] * 3
                self.assertIs(v.detail_is_elite(frame), expected)
        # 低分一致也不能直接当普通。复读出冲突数字或右边还有字，仍须拦截。
        weak = [("1", .743), ("1", .572), ("1", .728)]
        for retry in (("1", .94), ("60", .99), ("", 0.0)):
            with self.subTest(retry=retry):
                batch.side_effect = [weak, [retry]]
                self.assertIsNone(v.detail_is_elite(frame))
        batch.side_effect = [[("1", .73), ("60", .93), ("1", .72)]]
        self.assertIsNone(v.detail_is_elite(frame))
        for brightness in (190, 240):
            with self.subTest(second_digit=brightness):
                frame[325:355, 166:173] = brightness
                batch.side_effect = [weak, [("1", .99)]]
                self.assertIsNone(v.detail_is_elite(frame))


@unittest.skipUnless(os.environ.get("CODEX_REAL_FRAMES"), "需指定原图目录 CODEX_REAL_FRAMES")
class DetailReplays(unittest.TestCase):
    def setUp(self):
        self.folder = Path(os.environ["CODEX_REAL_FRAMES"])
        self.v = Vision()
        self.addCleanup(geometry.set_shop_calibration, geometry.get_shop_calibration())
        geometry.set_shop_calibration(None)

    def load(self, key):
        raw = np.fromfile(self.folder / (key + ".png"), np.uint8)
        return cv.imdecode(raw, cv.IMREAD_COLOR)

    def test_all_operator_details_four_resolutions(self):
        self.assertEqual(len(DETAILS), 12)
        for key, name in DETAILS.items():
            source = self.load(key)
            for size in SIZES:
                with self.subTest(frame=key, size=size):
                    frame = cv.resize(source, size)
                    self.assertEqual(self.v.detail(frame), name)
                    self.assertTrue(self.v.shop_collapsed(frame))
                    # 这 12 张均为双翼，普通与精锐只差 LV 1 和 LV 60。
                    self.assertIs(detail_has_e2_emblem(frame), True)
                    self.assertIs(self.v.detail_is_elite(frame), key.startswith("elite_"))

    def test_misplaced_refresh_anchor_and_partial_capture(self):
        for key, expected in (("elite_closure_lv60_2161s", True), ("ursus_choice_174607", False)):
            source = self.load(key)
            for size in SIZES:
                with self.subTest(frame=key, size=size):
                    frame = cv.resize(source, size)
                    _, _, sx, sy = geometry.viewport_affine(size)
                    rx, ry = geometry.REFRESH_BUTTON
                    # 模拟刷新键误钉在上方，整组右侧控件框都错开。
                    geometry.set_shop_calibration({
                        "w": size[0], "h": size[1], "x1": geometry.CARD[0] * sx,
                        "x6": geometry.CARD[5] * sx, "y1": 948 * sy, "y6": 948 * sy,
                        "rx": rx * sx, "ry": (ry - 53) * sy,
                    })
                    self.assertIs(self.v.shop_collapsed(frame), expected)
                    x, y, r, b = geometry.band(size)
                    self.assertIs(self.v.shop_collapsed(frame[y:b, x:r], origin=(x, y), size=size), expected)
