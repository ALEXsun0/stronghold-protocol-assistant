"""实机停机和反复开店回归，全部点击只进入模拟商店。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from app.rules import KEEP, Pause, SELL, STACK
from app.simulator import frame
from tests.test_core import cards, cfg, ctl
from vision.features import gear_changed


class LiveRecovery(TestCase):
    def test_keep_in_other_list_blocks_all_sale_sources(self):
        for source in (SELL, "待卖精锐", "三选一", "达标清尾"):
            r, w = ctl(cfg([("逻各斯", SELL)], earn_mode="off",
                           earn_targets=[dict(name="逻各斯", enabled=True, action=KEEP)]),
                       frame(occupied=[10]))
            r.book.pending[10] = ("逻各斯", source)
            with self.assertRaisesRegex(Pause, "留精锐"):
                r.sale(w.s, 10)
            self.assertFalse(w.trace)

    def test_sale_retries_only_unknown_and_stops_if_details_change(self):
        for checks, change, allowed in [
            ([None, None, False], "", True), ([None, True], "", False),
            ([None] * 3, "", False), ([None, False], "name", False),
            ([None, False], "closed", False), ([True], "", False),
        ]:
            with self.subTest(checks=checks, change=change):
                r, w = ctl(start=frame(occupied=[10]))
                r.book.pending[10] = ("逻各斯", SELL)
                w.taken[10] = "逻各斯"
                w.detail_is_elite = Mock(side_effect=checks)
                w.shop_collapsed = lambda img: not (change == "closed" and w.detail_is_elite.called)
                w.detail = lambda img: "山" if change == "name" and w.detail_is_elite.called else w.viewing
                w.viewing = ""
                if allowed:
                    r.sale(w.s, 10)
                else:
                    with self.assertRaises(Pause):
                        r.sale(w.s, 10)
                self.assertEqual(sum(e[1] == "X" for e in w.trace), int(allowed))
                self.assertEqual(w.detail_is_elite.call_count, 1 if change else len(checks))

    def test_startup_and_beacon_recheck_the_same_operator(self):
        opts = cfg([("山", STACK)], beacon_enabled=True, beacon_hold_without=True,
                   beacon_targets=[dict(name="逻各斯", quota=1)])
        r, w = ctl(opts, frame(occupied=[10], gear=("", "", "", "", "信标")))
        w.taken[10] = "逻各斯"
        w.detail_is_elite = Mock(side_effect=[None, False, None, True])
        r._reconcile_startup(w.s)
        self.assertEqual(r.book.held[10], "逻各斯")
        r.gear_names[4] = "信标"
        self.assertIs(r._use_beacon(w.s), w.s)
        self.assertEqual(r.book.locked.get(10), "逻各斯")
        self.assertNotIn(10, r.book.held)
        self.assertNotIn(10, r.book.allowed)
        self.assertEqual(w.detail_is_elite.call_count, 4)
        self.assertFalse(any(e[1] == "drag" for e in w.trace))

    def test_warmup_rechecks_missing_and_low_without_buying(self):
        for first, interval in [({}, 1), ({"远见": 20}, 4)]:
            opts = cfg([("山", STACK)], earn_mode="mix", vision_warmup=150,
                       earn_targets=[dict(name="逻各斯", enabled=True, action=STACK)])
            r, w = ctl(opts)
            w.synergies = Mock(side_effect=[first, {"远见": 220}])
            for n in range(interval):
                r.stats.attempts = n
                r._check_vision_cap(w.s)
                self.assertTrue(r.book.vision_warmup_active)
            r.stats.attempts = interval
            r._check_vision_cap(w.s)
            self.assertFalse(r.book.vision_warmup_active)
            self.assertEqual(w.synergies.call_count, 2)

    def test_refresh_only_rechecks_after_cooldown_and_rejects_lost_free(self):
        for free in (0, .97):
            r, w = ctl()
            r.mode = "实机"  # 仅启用计时逻辑，窗口仍为 ToyShop
            r.last_d_at = w.clock()
            original = r._stabilize_before_action
            def inspect(*args, **kwargs):
                self.assertGreaterEqual(w.clock(), r._tm["d_cooldown"])
                w.s = replace(w.s, free=free)
                return original(*args, **kwargs)
            r._stabilize_before_action = Mock(side_effect=inspect)
            if free:
                r.refresh(w.s)
            else:
                with self.assertRaises(Pause):
                    r.refresh(w.s)
                self.assertFalse(w.trace)
            r._stabilize_before_action.assert_called_once()

    def test_separate_capture_cannot_refresh_an_old_free_check(self):
        r, w = ctl()
        old = r.settle()
        w.sleep(.3)
        w.s = replace(w.s, free=0)
        r.grab(True)
        with self.assertRaises(Pause):
            r.refresh(old)
        self.assertFalse(w.trace)

    def test_sale_only_settles_again_when_coin_dragged(self):
        for found in ([], [(30, 30)]):
            r, w = ctl(cfg(collect=True, skip_coins=True), frame(occupied=[10]))
            w.taken[10] = "逻各斯"
            r.book.pending[10] = ("逻各斯", SELL)
            w.coin_points = lambda pic: found
            r.settle = Mock(wraps=r.settle)
            r.sale(w.s, 10)
            self.assertEqual(sum(x[1] == "X" for x in w.trace), 1)
            self.assertEqual(r.settle.call_count, 1 + len(found))


class GearStability(TestCase):
    def test_destroy_and_beacon_accept_right_shift_without_duplicate_input(self):
        after = frame(gear=("", "", "", "", "盾"))
        r, w = ctl(cfg(clear_gear=True, keep={"盾": 1}), frame(gear=("", "", "", "盾", "石")))
        w.on_sell = lambda game, *args: setattr(game, "s", after)
        self.assertIs(r.equipment(w.s), after)
        self.assertEqual(sum(e[1] == "X" for e in w.trace), 1)
        self.assertIs(r.last_gear_scene, after)
        self.assertEqual(tuple(r.gear_names), after.equipment)

        r, w = ctl(cfg([("山", STACK)], beacon_enabled=True, beacon_hold_without=True,
                       beacon_targets=[dict(name="逻各斯", quota=1)], initial={"10": "逻各斯"}),
                   frame(occupied=[10], gear=("", "", "", "盾", "信标")))
        r.gear_names[:] = w.s.equipment
        w.on_drag = lambda game, *args: setattr(game, "s", after)
        self.assertIs(r._use_beacon(w.s), after)
        self.assertEqual(sum(e[1] == "drag" for e in w.trace), 1)
        self.assertIs(r.last_gear_scene, after)
        self.assertEqual(tuple(r.gear_names), after.equipment)

    def test_unrelated_missing_gear_cannot_confirm_a_move(self):
        r, w = ctl(start=frame(gear=("", "", "盾", "石", "盟约之币")))
        r.gear_names[:] = w.s.equipment
        wrong = frame(gear=("", "", "", "石", "盟约之币"))
        self.assertIsNone(r._gear_removal_map(w.s, wrong, 4))
        self.assertIsNone(r._gear_removal_map(w.s, frame(gear=("", "", "盾", "石", "")), 2))

    def test_choice_overlay_cannot_erase_an_elite_gear_mark(self):
        r, w = ctl(cfg([("山", STACK)], clear_gear=True, keep={"盾": 1}),
                   frame(gear=("", "", "", "盾", "拟态物质")))
        r.gear_names[:] = w.s.equipment
        r.gear_elites[3] = True
        hidden = replace(frame(choice=True), gear=(-1,) * 5)
        r._gear_removed(w.s, hidden, 4)
        self.assertIs(r.last_gear_scene, hidden)
        after = replace(frame(gear=("", "", "", "", "盾")), equipment=("",) * 5)
        self.assertIs(r.equipment(after), after)
        self.assertEqual(r.gear_names[4], "盾")
        self.assertTrue(r.gear_elites[4])
        self.assertIsNone(r._pending_gear_removal)
        self.assertFalse(w.trace)

    def test_same_slot_replaced_before_drag_or_purchase(self):
        s = frame(occupied=[10], gear=("", "", "", "", "盟约之币"))
        r, w = ctl(cfg(use_coin_gear=True), s)
        w.s = replace(s, equipment=("", "", "", "", "盾"))
        r.book.pending[10] = ("逻各斯", SELL)
        with self.assertRaises(Pause):
            r.equipment(s)
        self.assertFalse(w.trace)
        s = frame(("盾", "甲", "乙", "丙", "丁", "戊"), gear=("", "", "", "", "盾"))
        r, w = ctl(cfg(keep={"盾": 1}, buy_gear_enabled=True, buy_keep=["盾"]), s)
        r.gear_names[:] = s.equipment
        w.s = replace(s, equipment=("", "", "", "", "石"))
        self.assertIs(r._buy_gear(s, 0), w.s)
        self.assertTrue(r._gear_dirty)
        self.assertFalse(w.trace)

    def test_ordinary_trade_no_gear_clicks_but_new_slot_inspected(self):
        start = cards(gear=("?", "?", "", "", ""))
        r, w = ctl(cfg([("逻各斯", SELL), ("山", STACK)], clear_gear=False,
                       use_mimic_gear=True), start)
        r.gear_names[:2] = ["盾", "变形同构体"]
        r.last_gear_scene = start
        w.gear_changed = Mock(return_value=True)
        bought = r.buy(start, 0)
        r.equipment(bought)
        sold = r.sale(bought, 10)
        r.equipment(sold)
        w.gear_changed.assert_not_called()
        self.assertFalse([x for x in w.trace if x[1:3] == ("click", "gear")])
        w.s = replace(sold, gear=(1, 1, 1, 0, 0))
        r.discover = Mock(return_value="石")
        r.equipment(w.s)
        r.discover.assert_called_once_with("gear", 3, r.equip_names, w.s)
        self.assertEqual(r.gear_names[:3], ["盾", "变形同构体", "石"])

    def test_consumption_updates_snapshot_and_preserves_shifted_elite(self):
        r, w = ctl(start=frame(occupied=[10], gear=("", "", "盾", "石", "盟约之币")))
        r.gear_names[:] = w.s.equipment
        r.gear_elites[2] = True
        result = frame(occupied=[10], gear=("", "", "", "盾", "石"), money=49)
        w.on_drag = lambda game, *args: setattr(game, "s", result)
        after = r._use_coin_gear(w.s, 4, 10, need_restore=False)
        self.assertIs(r.last_gear_scene, after)
        self.assertEqual(tuple(r.gear_names), result.equipment)
        self.assertEqual(r.gear_elites, [False, False, False, True, False])

    def test_icon_and_badge_jitter_versus_actual_replacement(self):
        icon = np.tile(np.arange(24, dtype=np.uint8) % 2 * 120, (24, 1))
        badge = np.repeat(icon[:, :, None], 3, axis=2)
        def scene(pic, tag):
            sig = SimpleNamespace(gear_icons=(pic,) * 5, gear_badges=(tag,) * 5)
            return frame(gear=("盾",) * 5, signature=sig)
        a = scene(icon, badge)
        shifted = np.roll(icon, 1, axis=1)
        shifted[20:] = 255
        self.assertFalse(gear_changed(a, scene(shifted, np.roll(badge, 1, axis=1)), 0))
        self.assertTrue(gear_changed(a, scene(np.full_like(icon, 200), badge), 0))
