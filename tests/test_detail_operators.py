"""离线验收详情识别。设置 CODEX_REAL_FRAMES 后会额外核对 32 张原始截图。"""
import json
import os
from pathlib import Path
import unittest

import cv2 as cv
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from vision import Vision, _is_choice_zeros, band as shop_band, probe
from vision.features import gear_changed, is_confirm_patch, is_zero
from vision.geometry import CARD, cut, native_left, normalize
from vision.recognition import Reader, _clean_known, _detail_ink_box


OPERATORS = Path(__file__).resolve().parents[1] / "data/seasons/current/operators.json"
SINGLES = "W令余吽夕孑宴山年望林梅煌矩砾空红芬遥锏阿陈黍黑"
FONT = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyhbd.ttc"


DETAILS = {
    "elite_closure_lv60_2161s": "可露希尔",
    "elite_logos_lv60_a_2429s": "逻各斯",
    "elite_logos_lv60_b_2474s": "逻各斯",
    "elite_logos_lv60_rc_921s": "逻各斯",
    "normal_degenbrecher_lv1_1304p6s": "锏",
    "normal_degenbrecher_lv1_1331p2s": "锏",
    "normal_dusk_lv1_153800": "夕",
    "normal_lappland_lv1_2514s": "荒芜拉普兰德",
    "normal_lee_lv1_1200s": "老鲤",
    "normal_muelsyse_lv1_976s": "缪尔赛思",
    "normal_muelsyse_lv1_995p8s": "缪尔赛思",
    "normal_viviana_lv1_1259p25s": "薇薇安娜",
}


class DetailRecognitionTests(unittest.TestCase):
    def test_4k_synthetic_shop_and_refresh_probe(self):
        from tests.test_vision import picture, moved
        original = picture()
        size = (3840, 2160)
        full = cv.resize(original, size)
        v = Vision()
        scene = v.scan(full, fast=True)
        self.assertTrue(scene.aligned and scene.enabled)
        self.assertEqual(scene.signature.active, (True,) * 6)
        x, y, r, b = shop_band(size)
        strip = v.scan(full[y:b, x:r], origin=(x, y), size=size, fast=True)
        self.assertTrue(strip.aligned)
        self.assertFalse(v.changed(scene, strip))
        x, y, r, b = probe.band(size)
        for image, rising in ((original, False), (moved(original, 25, [0]), False),
                              (moved(original, 0, opacity=.5), False), (moved(original, 25), True)):
            self.assertIs(probe.rising(cv.resize(image, size)[y:b, x:r], scene), rising)

    def test_catalog_and_exact_aliases(self):
        names = set(json.loads(OPERATORS.read_text(encoding="utf-8")))
        self.assertEqual(sorted(n for n in names if len(n) == 1), sorted(SINGLES))
        for n in names:
            self.assertEqual(_clean_known(n, names), n)
        for text, expected in [("タ", "夕"), ("ﾀ。", "夕"), ("ｗ", "W"), ("黒", "黑")]:
            self.assertEqual(_clean_known(text, names), expected)
            self.assertEqual(_clean_known(text, {"阿"}), text)
        for text in ("タ", "タ月", "夕タ", "子", "阿米娅"):
            self.assertEqual(_clean_known(text, {"タ", "夕", "孑", "阿"}), text)

    @unittest.skipUnless(FONT.is_file(), "需本机微软雅黑粗体，未下载字体")
    def test_real_ocr_on_rendered_single_and_prefix_names(self):
        # 原始截图只覆盖部分单字，另用本机字体生成整页输入，走真实模型。
        v = Vision()
        for width, height in ((1600, 900), (1680, 1004), (1920, 1080), (2560, 1440), (3840, 2160)):
            size = width, height
            font = ImageFont.truetype(str(FONT), round(36 * height / 1440))
            frame = np.full((height, width, 3), 35, np.uint8)
            x1, y1 = native_left(size, 12, 273)
            x2, y2 = native_left(size, 300, 317)
            for name in [*SINGLES, "阿米娅", "子月", "梅尔", "空弦", "红豆", "黑角"]:
                with self.subTest(size=size, name=name):
                    panel = Image.new("RGB", (x2 - x1, y2 - y1), (35, 35, 35))
                    ImageDraw.Draw(panel).text(
                        (round(16 * height / 1440), panel.height // 2),
                        name, font=font, anchor="lm", fill="white",
                    )
                    frame[y1:y2, x1:x2] = np.asarray(panel)
                    self.assertEqual(v.detail(frame), name)

    def test_white_box_includes_disconnected_strokes_and_skips_right_icon(self):
        region = np.full((50, 320, 3), 30, np.uint8)
        region[10:38, 12:19] = 255
        region[12:39, 24:35] = 245
        region[8:48, 100:150] = 255
        self.assertEqual(_detail_ink_box(region), (12, 10, 35, 39))
        r = Reader.__new__(Reader)

        def batch(crops):
            return [("锏", .96) if c.shape[:2] == (31, 25) else ("铜", .999) for c in crops]

        r.batch = batch
        self.assertEqual(r._read_detail_region(region, {"锏"}), "锏")
        region[10:38, 39:61] = 245
        r.batch = lambda crops: [("阿", .999)] * len(crops)
        self.assertEqual(r._read_detail_region(region, {"阿", "阿米娅"}), "")

    def test_narrow_crop_wins_over_high_confidence_garbage(self):
        r = Reader.__new__(Reader)
        r.batch = lambda crops: [
            ("夕", .99686) if c.shape[1] == 36 else ("乱码", .9999) for c in crops
        ]
        self.assertEqual(r._read_detail_region(np.zeros((50, 300, 3), np.uint8), {"夕"}), "夕")

    def test_blank_and_shop_icon_avoid_repeated_inference(self):
        r = Reader.__new__(Reader)
        region = np.full((50, 300, 3), 30, np.uint8)
        # 未加载模型，纯色空白图也应直接识别为空。
        self.assertEqual(r._read_detail_region(region, {"夕"}), "")
        region[:48, 12:15] = 245
        region[45:48, 12:112] = 245
        calls = []

        def batch(crops):
            calls.extend(crops)
            return [("乱码", .999)] * len(crops)

        r.batch = batch
        self.assertEqual(r._read_detail_region(region, {"夕"}), "")
        self.assertEqual(len(calls), 1)

    def test_contrast_then_otsu_then_no_invented_name(self):
        region = np.full((50, 300, 3), 40, np.uint8)
        region[12:36, 14:34] = 160
        boosted = cv.convertScaleAbs(region, alpha=1.15, beta=-12)
        inverse = np.where(region == 160, 0, 255).astype(np.uint8)
        r = Reader.__new__(Reader)
        for target in ("boosted", "inverse", None):
            seen = []

            def batch(crops):
                results = []
                for c in crops:
                    label = ("boosted" if np.array_equal(c, boosted)
                             else "inverse" if np.array_equal(c, inverse) else "raw")
                    seen.append(label)
                    results.append(("黍", .99) if label == target else ("泰", .998))
                return results

            r.batch = batch
            self.assertEqual(r._read_detail_region(region, {"黍"}), "黍" if target else "")
            self.assertEqual(seen[0], "raw")
            if target == "boosted":
                self.assertNotIn("inverse", seen)
            else:
                self.assertLess(seen.index("boosted"), seen.index("inverse"))


@unittest.skipUnless(os.environ.get("CODEX_REAL_FRAMES"), "需指定原图目录 CODEX_REAL_FRAMES")
class RealFrameTests(unittest.TestCase):
    def test_32_real_frames(self):
        self._check_frames(upscale=False)

    def test_4k_replay(self):
        self._check_frames(upscale=True)

    def _check_frames(self, *, upscale):
        folder = Path(os.environ["CODEX_REAL_FRAMES"])
        details = DETAILS
        synergies = {
            "synergy_vis220_inv117_1213s": (220, 117),
            "synergy_vis220_inv117_1234s": (220, 117),
            "synergy_vis250_inv120_1261s": (250, 120),
            "synergy_vis250_inv120_1308s": (250, 120),
            "synergy_vis265_inv120_1334s": (265, 120),
        }
        gear = {
            "gear_boss_1274p5s": (1, 1, 0, 0, 0),
            "gear_boss_1335p0s": (1, 1, 0, 0, 0),
            "gear_boss_1356p0s": (1, 1, 0, 0, 0),
            "gear_round14_980p5s": (0, 0, 1, 1, 0),
            "gear_round14_985p0s": (0, 0, 1, 1, 0),
        }
        ursus = {
            "ursus_mimic_before_174708", "ursus_confirm_slot0_t628", "ursus_mimic_after_174708",
            "ursus_choice_174607", "ursus_choice_3gold_174721", "ursus_shine_a_t450", "ursus_shine_b_t470",
            "ursus_jian_as_tong_173753", "ursus_dual_shine_a_t125", "ursus_dual_shine_b_t145",
        }
        expected = set(details) | set(synergies) | set(gear) | ursus
        self.assertEqual(len(expected), 32)
        self.assertEqual({f.stem for f in folder.glob("*.png")}, expected)
        v = Vision()
        previous = {}
        for key in sorted(expected):
            with self.subTest(frame=key):
                frame = cv.imdecode(np.fromfile(folder / (key + ".png"), np.uint8), cv.IMREAD_COLOR)
                self.assertIsNotNone(frame)
                cropped = key in ("ursus_mimic_after_174708", "ursus_choice_3gold_174721")
                origin = (213, 631) if cropped else (0, 0)
                size = (2560, 1440) if cropped else frame.shape[1::-1]
                if key in ursus:
                    self.assertEqual(frame.shape[1::-1], (2329, 809) if cropped else (2560, 1440))
                if upscale:
                    size = (3840, 2160)
                    if cropped:
                        x, y, r, b = shop_band(size)
                        origin = (x, y)
                        frame = cv.resize(frame, (r - x, b - y))
                    else:
                        frame = cv.resize(frame, size)
                band = normalize(frame, origin, size)
                for i, x in enumerate(CARD):
                    self.assertEqual(is_confirm_patch(cut(band, x-60, 928, x+80, 968)),
                                     key == "ursus_confirm_slot0_t628" and i == 0, (key, i))
                    # 原图必须单靠几何形状识别。4K 二次插值会影响对称度，另测实际识别的复读路径。
                    zero = is_zero(cut(band, x+22, 742, x+65, 786))
                    if upscale and "choice" in key and i >= 3 and not zero:
                        only_this_slot = tuple(j == i for j in range(6))
                        zero = _is_choice_zeros(band, only_this_slot, image=frame, origin=origin, size=size)
                    self.assertEqual(zero, "choice" in key and i >= 3, (key, i))
                if key in details:
                    for _ in range(3 if details[key] == "夕" else 1):
                        self.assertEqual(v.detail(frame), details[key])
                        self.assertIs(v.detail_is_elite(frame), key.startswith("elite_"))
                        self.assertTrue(v.shop_collapsed(frame))
                        self.assertFalse(v._can_sync_dx(band))
                elif key in synergies:
                    got = v.synergies(frame)
                    self.assertEqual((got["远见"], got["投资人"]), synergies[key])
                    self.assertEqual(got["助力"], 43)
                elif key in ursus:
                    scene = v.scan(frame, origin=origin, size=size, fast="confirm" in key)
                    if "confirm" in key:
                        self.assertEqual(scene.cards[0], "确认购买")
                    else:
                        self.assertTrue(scene.aligned)
                        self.assertEqual(scene.kind, "choice" if "choice" in key else "shop")
                        self.assertEqual(scene.signature.skin, "dark")
                        self.assertTrue(all(scene.signature.at_base))
                        if "choice" in key:
                            for fast in (True, False):
                                pick = Vision().scan(frame, origin=origin, size=size, fast=fast)
                                self.assertTrue(pick.aligned)
                                self.assertEqual(pick.kind, "choice")
                                self.assertEqual(pick.prices, (None, None, None, 0, 0, 0))
                                expected_cards = (("机械师", "蕾缪安", "缪尔赛思") if "3gold" in key
                                                  else ("酒神", "烛煌", "逻各斯"))
                                self.assertEqual(pick.cards[3:], expected_cards)
                        elif "jian_as_tong" in key:
                            self.assertEqual(scene.cards, ("投机骰子", "旅骨", "陨星", "锏", "瑰盐", "逻各斯"))
                            x, y, r, b = shop_band(size)
                            narrow = v.scan(frame[y:b, x:r], origin=(x, y), size=size, balance=True)
                            self.assertTrue(narrow.aligned)
                            self.assertEqual(narrow.cards, scene.cards)
                            self.assertEqual(narrow.prices, (3, 3, 2, 4, 3, 4))
                            self.assertEqual(narrow.money, 9)
                            self.assertGreaterEqual(narrow.free, .90)
                            x, y, r, b = probe.band(size)
                            self.assertFalse(probe.rising(frame[y:b, x:r], scene))
                        elif "dual_shine" in key:
                            self.assertEqual((scene.cards[1], scene.cards[5]), ("锡人", "帕拉斯"))
                            if "dual" in previous:
                                self.assertIs(v.changed(previous["dual"], scene), False)
                                self.assertLess(v.motion(previous["dual"], scene), 1)
                            previous["dual"] = scene
                        elif "shine" in key:
                            self.assertEqual(scene.cards[4], "锡人")
                        elif "before" in key:
                            self.assertEqual((scene.cards[0], scene.prices[0]), ("拟态物质", 4))
                        elif "after" in key:
                            self.assertFalse(scene.signature.active[0])
                else:
                    self.assertEqual(v.detail(frame), "")
                    scene = v.scan(frame, balance=False)
                    self.assertEqual(scene.gear, gear[key])
                    group = key.split("_")[1]
                    if group in previous:
                        for i in range(5):
                            self.assertFalse(gear_changed(previous[group], scene, i))
                    previous[group] = scene
