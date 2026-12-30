from dataclasses import replace
import unittest
from unittest.mock import patch, Mock

from app.rules import Pause
from tests.test_core import cfg, ctl, cards
from tests.test_vision import picture, NAMES
from vision import Vision


class RefreshChecks(unittest.TestCase):
    def test_skip_bypasses_free_only_for_automatic_scans(self):
        v = Vision(None)
        pic = picture()
        reader = Mock()
        reader.names.side_effect = lambda crops: list(NAMES[-len(crops):]) if crops else []
        reader.batch.side_effect = lambda crops: [("2", .99)] * len(crops)
        r, w = ctl(cfg(skip_free_check=True))
        r.v, r.size = v, pic.shape[1::-1]
        with patch("vision.reader", return_value=reader), patch.object(v, "_free", return_value=.99) as detect:
            for fast in (True, False):
                scene = r.scan(pic, fast=fast, full=True)
                self.assertTrue(scene.enabled)
                self.assertEqual(scene.free, 0)
                self.assertFalse(v.last_diag["free_raw"])
            detect.assert_not_called()
            self.assertEqual(r.scan(pic, full=True, force_free=True).free, .99)
            self.assertEqual(v.scan(pic).free, .99)
            r.cfg["skip_free_check"] = False
            self.assertEqual(r.scan(pic, full=True).free, .99)
            self.assertEqual(detect.call_count, 3)
        report = r.stats.report()
        self.assertEqual(report["free_skipped"], 2)
        self.assertEqual(report["timings_ms"]["free_check"]["n"], 2)
        self.assertEqual(report["timings_ms"]["full_scan"]["n"], 3)
        self.assertFalse(w.trace)

    def test_skip_cannot_authorize_blind_second_refresh(self):
        r, w = ctl(cfg(skip_free_check=True, refresh_mode="key"))
        r.mode = "实机"
        def dropped(name, hold):
            w.trace.append(name)
            w.s = replace(w.s, free=0)
        w.key = dropped
        with patch.object(w, "scan", wraps=w.scan) as scan:
            with self.assertRaises(Pause):
                r.refresh(w.s)
            self.assertFalse(scan.call_args.kwargs.get("skip_free_check"))
            self.assertFalse(scan.call_args.kwargs["fast"])
        self.assertEqual(w.trace, ["D"])

    def test_one_changed_frame_forbids_second_refresh(self):
        r, w = ctl(cfg(refresh_mode="key"))
        r.mode = "实机"
        original = w.s
        w.key = lambda name, hold: w.trace.append(name)
        def grab(rect=None):
            w.sleep(.016)
            if w.trace and not getattr(w, "flashed", False):
                w.flashed = True
                return replace(original, signature=56)
            return original
        w.grab = grab
        with self.assertRaises(Pause):
            r.refresh(original)
        self.assertEqual(w.trace, ["D"])

    def test_buy_check_explains_and_never_clicks(self):
        for problem, message in [("name", "银灰"), ("price", "卡价"), ("late", "读名期间")]:
            with self.subTest(problem=problem):
                s = cards()
                r, w = ctl(start=s)
                if problem == "price":
                    w.s = replace(s, prices=(5,)*6)
                elif problem == "name":
                    w.read_slot = lambda img, i: "银灰"
                else:
                    def moved(img, i):
                        w.s = replace(s, signature=5)
                        return s.cards[i]
                    w.read_slot = moved
                r.buy(s, 0)
                self.assertFalse(w.trace)
                event = next(e for e in r.stats.events if e["event"] == "买前取消")
                self.assertEqual(event["slot"], 1)
                self.assertIn(message, event["reason"])
                timings = r.stats.report()["timings_ms"]
                self.assertEqual(timings["buy_check"]["n"], 1)
                self.assertEqual(timings["slot_name"]["n"], int(problem != "price"))

    def test_light_shop_recovers_only_two_matching_high_confidence_catalog_reads(self):
        for pair, accepted in [
            ([("渡桥", .99), ("渡桥", .97)], True),
            ([("渡桥", .99), ("远山", .99)], False),
            ([("渡桥", .99), ("渡桥", .89)], False),
            ([("渡", .99), ("渡", .99)], False),
        ]:
            with self.subTest(pair=pair):
                reader = Mock()
                reader.names.side_effect = [["甲", "", "丙", "丁", "戊", "己"], [""]]
                reader.batch.side_effect = lambda crops: pair if len(crops)==2 else [("2", .99)]*len(crops)
                with patch("vision.reader", return_value=reader), patch("vision._known_catalog", return_value={"渡桥","远山"}):
                    scene = Vision(None).scan(picture(), targets=("渡桥",), skip_free_check=True)
                self.assertEqual(scene.cards[1], "渡桥" if accepted else "")
                self.assertEqual(scene.aligned, accepted)
                self.assertEqual(scene.kind, "shop" if accepted else "unknown")
