"""离线复现详情、赠送、信标和装备抖动。所有输入只改变 ToyShop。"""
import unittest
from unittest.mock import Mock

from app.controller import Controller
from app.rules import KEEP, SELL, Pause
from app.simulator import ToyShop, VirtualClock, frame
from tests.test_core import cards, cfg


class PanelShop(ToyShop):
    """只有点击成功才能出现详情。可独立设置读名错误和点击被吞。"""

    def __init__(self, scene):
        clock = VirtualClock()
        super().__init__(clock, clock.sleep, scene)
        self.missed = 0
        self.reading = {}
        self.elite = {}

    def shop_collapsed(self, pic):
        return self.selected is not None

    def detail(self, pic):
        if not self.selected:
            return ""
        return self.reading.get(self.selected, self.viewing)

    def detail_is_elite(self, pic):
        if not self.selected or self.selected[0] != "bench":
            return None
        return self.elite.get(self.selected[1], False)

    def shop_toggle(self, size):
        return ("toggle", 0)

    def dismiss_confirm(self):
        self.check()
        self.selected = None
        self.viewing = ""

    def click(self, kind, i, count=1):
        if kind == "toggle" or (kind == "bench" and self.missed):
            self.trace.append((self.clock(), "click", kind, i, count))
            if kind == "bench":
                self.missed -= 1
            else:
                self.dismiss_confirm()
            return
        super().click(kind, i, count)

    def events(self, action):
        return [e for e in self.trace if e[1] == action]


class AntiStop(unittest.TestCase):
    def make(self, scene=None, *, carry=None, **options):
        shop = PanelShop(scene or frame(occupied=[9]))
        options.setdefault("limit", 1)
        opts = cfg([("逻各斯", SELL), ("锏", KEEP)], slots=[7, 8, 9, 10], **options)
        ctl = Controller(shop, shop, shop, opts, clock=shop.clock, sleep=shop.sleep,
                         mode="模拟", operators=["夕", "银灰", "山"], items=["石", "盾"],
                         carry_pending=carry)
        if shop.s.bench[8] == 1:
            shop.taken[9] = "逻各斯"
        return ctl, shop

    def test_ordinary_sale_rechecks_open_panel_and_clears_once(self):
        for seen in ("", "タ", "银灰"):
            with self.subTest(seen=seen):
                ctl, shop = self.make()
                ctl.book.pending[9] = ("夕", "三选一")
                shop.reading["bench", 9] = seen
                after = ctl.sale(shop.s, 9)
                self.assertEqual(after.bench[8], 0)
                self.assertEqual([e[2] for e in shop.events("X")], [("bench", 9)])
                self.assertFalse(ctl.book.pending or ctl._temp_protected)
                self.assertIn(9, ctl.book.allowed)
                self.assertTrue(any("直接卖出" in e.get("text", "") for e in ctl.stats.events))

    def test_stale_unreadable_panel_must_not_authorize_sale_of_another_slot(self):
        ctl, shop = self.make(frame(occupied=[8, 9]))
        ctl.book.pending[9] = ("夕", "三选一")
        shop.taken[8] = "锏"
        shop.reading["bench", 8] = ""
        shop.click("bench", 8)
        shop.missed = 1
        ctl.sale(shop.s, 9)
        self.assertEqual([e[2] for e in shop.events("X")], [("bench", 9)])
        self.assertEqual(shop.taken, {8: "锏"})

    def test_wrong_name_and_swallowed_x_never_create_a_second_sale(self):
        for seen in ("", "银灰"):
            with self.subTest(seen=seen):
                ctl, shop = self.make()
                ctl.book.pending[9] = ("夕", "三选一")
                shop.taken[9] = "银灰"
                shop.reading["bench", 9] = seen
                # X 后名字恢复可读，格子没空，不能当成新获赠的干员再卖。
                shop.on_sell = lambda game, kind, slot: game.reading.clear()
                with self.assertRaises(Pause):
                    ctl.run(until=10)
                self.assertEqual(len(shop.events("X")), 1)
                self.assertFalse(shop.events("D"))
                self.assertFalse(ctl.book.pending)
                self.assertIn(9, ctl._temp_protected)

    def test_sell_red_lines_still_fatal(self):
        for seen, elite, source in (("锏", False, SELL), ("タ", True, SELL),
                                    ("", False, "待卖精锐"), ("夕", None, SELL)):
            with self.subTest(seen=seen, elite=elite, source=source):
                ctl, shop = self.make()
                ctl.book.pending[9] = ("夕", source)
                shop.reading["bench", 9] = seen
                shop.elite[9] = elite
                shop.elite_hints = lambda pic: ["normal"] * 8 + ["elite", "normal"]
                with self.assertRaises(Pause) as caught:
                    ctl.sale(shop.s, 9)
                self.assertTrue(caught.exception.fatal)
                self.assertFalse(shop.events("X"))

    def test_one_keep_read_survives_blank_or_changed_gift_and_carry(self):
        for startup in (False, True):
            for later in ("", "银灰"):
                with self.subTest(startup=startup, later=later):
                    ctl, shop = self.make(carry={9: ("夕", "三选一")} if startup else None)
                    names = iter(["锏"])
                    shop.detail = lambda pic: next(names, later) if shop.selected else ""
                    with self.assertRaisesRegex(Pause, "留精锐") as caught:
                        if startup:
                            ctl._reconcile_startup(shop.s)
                        else:
                            ctl.gifts(shop.s, {9})
                    self.assertTrue(caught.exception.fatal)
                    self.assertFalse(ctl.book.pending or shop.events("X"))

    def test_uncertain_level_uses_full_preclick_image_even_in_turbo(self):
        from dataclasses import replace
        for fail in (False, True):
            ctl, shop = self.make(turbo=True)
            ctl.book.pending[9] = ("逻各斯", SELL)
            shop.elite[9] = None
            full = replace(shop.s)
            original = shop.grab
            shop.grab = lambda rect=None: full if rect is None and not shop.selected else original(rect)
            shop.elite_hints = Mock(side_effect=ValueError("提示读取失败") if fail else None,
                                   return_value=["elite"] * 10)
            with self.assertRaisesRegex(Pause, "星级未确认") as caught:
                ctl.sale(shop.s, 9)
            self.assertTrue(caught.exception.fatal)
            self.assertIs(shop.elite_hints.call_args.args[0], full)
            self.assertFalse(shop.events("X"))

    def test_disabled_refresh_confirmed_after_rescan_stops_without_input(self):
        ctl, shop = self.make(frame(enabled=False))
        with self.assertRaises(Pause):
            ctl.run(until=10)
        self.assertTrue(ctl.final_diagnosis["fatal"])
        self.assertEqual(ctl._heal_count, 0)
        self.assertFalse(shop.trace)

    def test_confirmed_late_sale_resets_heal_budget(self):
        ctl, shop = self.make()
        ctl._heal_streak = 4
        ctl.book.pending[9] = ("逻各斯", SELL)
        shop.departure_delay = 1.825
        ctl.refresh = Mock(side_effect=Pause("已达到本次刷新上限"))
        with self.assertRaisesRegex(Pause, "刷新上限"):
            ctl.run(until=12)
        self.assertEqual(ctl._heal_count, 1)
        self.assertEqual(ctl._heal_streak, 0)
        self.assertEqual(len(shop.events("X")), 1)

    def test_keep_appears_during_anonymous_level_recheck(self):
        for seen in ("锏", "タ"):
            with self.subTest(seen=seen):
                ctl, shop = self.make()
                ctl.book.pending[9] = ("夕", "三选一")
                shop.reading["bench", 9] = "タ"

                def change_name(pic):
                    if shop.detail_is_elite.call_count == 1:
                        shop.reading["bench", 9] = seen
                        return None
                    return False

                shop.detail_is_elite = Mock(side_effect=change_name)
                if seen == "锏":
                    with self.assertRaises(Pause) as caught:
                        ctl.sale(shop.s, 9)
                    self.assertTrue(caught.exception.fatal)
                    self.assertFalse(shop.events("X"))
                else:
                    ctl.sale(shop.s, 9)
                    self.assertEqual(len(shop.events("X")), 1)
                self.assertTrue(shop.detail_is_elite.called)

    def test_protections_block_even_before_selection(self):
        for protection in ("unselected", "temp", "holder", "locked", "keep"):
            with self.subTest(protection=protection):
                ctl, shop = self.make()
                ctl.book.pending[9] = ("锏" if protection == "keep" else "夕", "三选一")
                if protection == "temp":
                    ctl._temp_protected.add(9)
                elif protection == "unselected":
                    ctl.book.allowed.discard(9)
                elif protection == "holder":
                    ctl.book.holders[9] = "夕"
                elif protection == "locked":
                    ctl.book.locked[9] = "夕"
                with self.assertRaises(Pause):
                    ctl.sale(shop.s, 9)
                self.assertFalse(shop.trace)

    def test_click_missed_once_or_twice(self):
        for misses in (1, 2):
            with self.subTest(misses=misses):
                ctl, shop = self.make()
                ctl.book.pending[9] = ("逻各斯", SELL)
                shop.missed = misses
                if misses == 1:
                    ctl.sale(shop.s, 9)
                else:
                    with self.assertRaises(Pause) as caught:
                        ctl.sale(shop.s, 9)
                    self.assertFalse(ctl._is_fatal_pause(caught.exception))
                self.assertEqual(sum(e[2:4] == ("bench", 9) for e in shop.events("click")), 2)
                self.assertEqual(len(shop.events("X")), int(misses == 1))

    def test_anonymous_gift_retries_and_sells_only_ordinary(self):
        for elite in (False, True):
            with self.subTest(elite=elite):
                ctl, shop = self.make()
                shop.missed = 1
                shop.reading["bench", 9] = ""
                shop.elite[9] = elite
                ctl._last_detail_elite = not elite
                s = ctl.gifts(shop.s, {9})
                self.assertEqual(sum(e[2] == "bench" for e in shop.events("click")), 2)
                self.assertFalse(shop.events("X"))
                if elite:
                    self.assertIn(9, ctl.book.locked)
                    self.assertNotIn(9, ctl.book.pending)
                else:
                    self.assertEqual(ctl.book.pending[9][1], "赠送清位")
                    self.assertNotIn(9, ctl._temp_protected)
                    ctl.sale(s, 9)
                    self.assertEqual(len(shop.events("X")), 1)

    def test_resume_pending_ordinary_gifts_and_choice(self):
        for source in ("三选一", "赠送", "自动补入", "赠送清位"):
            for seen in ("夕", ""):
                with self.subTest(source=source, seen=seen):
                    ctl, shop = self.make(carry={9: ("夕", source)})
                    shop.reading["bench", 9] = seen
                    s = ctl._reconcile_startup(shop.s)
                    self.assertIn(9, ctl.book.pending)
                    self.assertIn(9, ctl.book.allowed)
                    self.assertNotIn(9, ctl._temp_protected)
                    ctl.sale(s, 9)
                    self.assertEqual(len(shop.events("X")), 1)

    def test_no_anonymous_sale_without_intent_or_with_keep_or_elite(self):
        for carry, seen, elite in (({}, "", False), ({9: ("锏", "赠送")}, "", False),
                                   ({9: ("夕", "赠送")}, "锏", False),
                                   ({9: ("夕", "三选一")}, "", True)):
            with self.subTest(carry=carry, seen=seen, elite=elite):
                ctl, shop = self.make(carry=carry)
                shop.elite[9] = elite
                shop.reading["bench", 9] = seen
                ctl._reconcile_startup(shop.s)
                self.assertFalse(ctl.book.pending or shop.events("X"))

    def beacon(self):
        ctl, shop = self.make(frame(occupied=[9], gear=("", "", "", "", "信标")),
                              initial={"9": "夕"}, beacon_enabled=True,
                              beacon_targets=[dict(name="夕", quota=2, enabled=True)])
        ctl.gear_names[4] = "信标"
        shop.taken[9] = "夕"
        return ctl, shop

    def test_beacon_rejection_does_not_block_main_loop(self):
        for seen, elite in (("夕", True), ("锏", False), ("银灰", False), ("", False)):
            with self.subTest(seen=seen, elite=elite):
                ctl, shop = self.beacon()
                shop.reading["bench", 9] = seen
                shop.elite[9] = elite
                with self.assertRaisesRegex(Pause, "刷新上限"):
                    ctl.run(until=15)
                self.assertFalse(shop.events("drag") or shop.events("X"))
                self.assertEqual(len(shop.events("D")), 1)
                self.assertIsNone(shop.selected)
                if elite:
                    self.assertIn(9, ctl.book.locked)
                if seen:
                    self.assertNotEqual(ctl.book.held.get(9), "夕")

    def test_equipment_unclear_or_mismatch_leaves_free_space_and_resumes(self):
        for reading in ("", "盾"):
            with self.subTest(reading=reading):
                ctl, shop = self.make(frame(gear=("", "", "", "", "石")), clear_gear=True)
                shop.reading["gear", 5] = reading
                with self.assertRaisesRegex(Pause, "刷新上限"):
                    ctl.run(until=15)
                self.assertEqual(len(shop.events("D")), 1)
                self.assertFalse(shop.events("X"))
                self.assertIsNone(shop.selected)

    def test_optional_checks_never_swallow_focus_loss(self):
        for kind in ("gear", "bench"):
            with self.subTest(kind=kind):
                if kind == "gear":
                    ctl, shop = self.make(frame(gear=("", "", "", "", "石")), clear_gear=True)
                    check = ctl.equipment
                else:
                    ctl, shop = self.beacon()
                    check = ctl._use_beacon
                ctl.discover = Mock(side_effect=Pause("已失焦"))
                with self.assertRaisesRegex(Pause, "失焦"):
                    check(shop.s)
                self.assertFalse(shop.trace)

    def test_unknown_result_after_equipment_input_never_replays(self):
        for action in ("X", "drag"):
            with self.subTest(action=action):
                if action == "X":
                    ctl, shop = self.make(frame(gear=("", "", "", "", "石")), clear_gear=True)
                    shop.on_sell = lambda *args: None
                else:
                    ctl, shop = self.beacon()
                    shop.on_drag = lambda *args: None
                with self.assertRaises(Pause):
                    ctl.run(until=20)
                self.assertEqual(len(shop.events(action)), 1)
                self.assertFalse(shop.events("D"))

    def test_live_animation_waits_simulation_does_not(self):
        for check in ("money_changed", "price_changed"):
            for mode in ("模拟", "实机"):
                with self.subTest(check=check, mode=mode):
                    ctl, shop = self.make(cards(), balance=True)
                    ctl.mode = mode  # 只切换等待时长，设备仍为 PanelShop。
                    setattr(shop, check, Mock(return_value=True))
                    ctl.wait = Mock(wraps=ctl.wait)
                    self.assertFalse(ctl.verify_card(shop.s, 0))
                    waits = [c.args[0] for c in ctl.wait.call_args_list]
                    self.assertEqual(any(.10 <= sec <= .14 for sec in waits), mode == "实机")
                    self.assertFalse(shop.trace)

    def test_equipment_unknown_occupancy_with_free_space_or_full_bar(self):
        from dataclasses import replace
        for occupied in ((0, 0, 0, 0, -1), (1, 1, 1, 1, -1)):
            with self.subTest(occupied=occupied):
                ctl, shop = self.make(replace(frame(), gear=occupied), clear_gear=True)
                if 0 in occupied:
                    self.assertTrue(ctl.normal(ctl.equipment(shop.s)))
                    self.assertEqual(ctl._skip_gear, occupied)
                else:
                    with self.assertRaises(Pause):
                        ctl.equipment(shop.s)
                self.assertFalse(shop.trace)

    def test_equipment_disappearing_at_final_check_never_sends_x(self):
        ctl, shop = self.make(frame(gear=("", "", "", "", "石")), clear_gear=True)
        reads = iter(["石", "石", "石"])
        shop.detail = lambda pic: next(reads, "盾") if shop.selected else ""
        self.assertTrue(ctl.normal(ctl.equipment(shop.s)))
        self.assertFalse(shop.events("X"))
        self.assertIsNone(shop.selected)

    def test_five_gear_prechecks_do_not_buy_and_can_heal(self):
        ctl, shop = self.make(frame())
        shop.price_changed = lambda *args: True
        with self.assertRaisesRegex(Pause, "连续五次买前复核装备") as caught:
            for _ in range(5):
                ctl._purchase_gear_card(shop.s, 0, "石", mismatch_msg="", expect_fn=lambda s: True)
        self.assertFalse(ctl._is_fatal_pause(caught.exception))
        self.assertTrue(ctl.normal(ctl._self_heal(caught.exception, shop.s)))
        self.assertFalse(shop.trace)

    def test_three_animated_balances_heal_then_buy_once(self):
        ctl, shop = self.make(frame(("逻各斯", *frame().cards[1:])), balance=True)
        readings = iter([True] * 3)
        shop.money_changed = lambda a, b: next(readings, False)
        with self.assertRaisesRegex(Pause, "刷新上限"):
            ctl.run(until=15)
        self.assertEqual(ctl._heal_count, 1)
        self.assertEqual(ctl._heal_streak, 0)
        self.assertEqual(sum(e[2] == "card" for e in shop.events("click")), 1)
        self.assertEqual(len(shop.events("X")), 1)
        self.assertEqual(len(shop.events("D")), 1)
