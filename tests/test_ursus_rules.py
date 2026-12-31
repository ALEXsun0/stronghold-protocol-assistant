"""拟态物质的运营预购与即时合成。键鼠只驱动模拟商店。"""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from app.rules import KEEP, MIMIC_GEAR, SELL, STACK, Ledger, Pause
from app.simulator import frame
from tests.test_core import cfg, choice, ctl


def options(mode="mix", warmup=0, count=0, name="逻各斯", action=STACK, enabled=True, **kw):
    return cfg([("山", STACK)], earn_mode=mode, vision_warmup=warmup,
               earn_targets=[dict(name=name, action=action, enabled=enabled)],
               initial={str(i): name for i in range(5, 5 + count)}, **kw)


def shop(money=8, count=0, gear=("",) * 5, price=4):
    return frame((MIMIC_GEAR, "甲", "乙", "丙", "丁", "戊"),
                 occupied=range(5, 5 + count), money=money, gear=gear,
                 prices=(price, 2, 2, 2, 2, 2))


def decide(book, s, capped=False):
    return book.mimic_shop_action(s, s.equipment, vision_capped=capped)


class MimicEarnerTests(TestCase):
    def test_prestock_keeps_four_gold_and_a_free_slot(self):
        for mode, goal in (("mix", 150), ("mix", 0), ("focus", 0), ("auto", 0)):
            for count in (0, 1):
                with self.subTest(mode=mode, goal=goal, count=count):
                    book = Ledger(options(mode, goal, count))
                    book.protected = True
                    self.assertEqual(book.vision_warmup_active, bool(goal))
                    for money in (None, 3, 4, 5, 6, 7):
                        self.assertIsNone(decide(book, shop(money, count)))
                    for money in (8, 10, 20):
                        s = shop(money, count, ("", "", "盾", "盾", "盾"))
                        self.assertEqual(decide(book, s), ("buy_mimic", 0))
                    self.assertIsNone(decide(book, shop(8, count, ("",) + ("盾",) * 4)))
                    self.assertIsNone(decide(book, shop(8, count, ("",) * 4 + (MIMIC_GEAR,))))
                    self.assertIsNone(decide(book, shop(8, count, price=None)))
                    self.assertIsNone(decide(book, shop(8, count, price=5)))
                    self.assertEqual(decide(book, shop(9, count, price=5)), ("buy_mimic", 0))

    def test_no_discount_for_off_disabled_reserved_sell_or_capped_earner(self):
        for opt in (options("off", 150), options(enabled=False), options(action=SELL),
                    options(use_mimic_gear=False)):
            self.assertIsNone(decide(Ledger(opt), shop()))
        book = Ledger(options())
        book.reserved.add("逻各斯")
        self.assertIsNone(decide(book, shop()))
        # 主目标保留原低线 + 价钱的预囤条件。
        self.assertIsNone(decide(book, shop(23)))
        self.assertEqual(decide(book, shop(24)), ("buy_mimic", 0))
        for name in ("逻各斯", "黍"):
            book = Ledger(options("focus", name=name, action=KEEP))
            self.assertEqual(decide(book, shop()), ("buy_mimic", 0))
            for money in (8, 40):
                self.assertIsNone(decide(book, shop(money), capped=True))
        self.assertEqual(decide(Ledger(options(name="诗怀雅")), shop(), capped=True),
                         ("buy_mimic", 0))

    def test_step_removes_capped_earner_before_purchasing(self):
        runner, fake = ctl(options("mix", 150), shop())
        fake.synergies = Mock(return_value={"远见": 999})
        self.assertEqual(runner._step(fake.s), "STOP")
        self.assertTrue(runner._vision_capped)
        self.assertNotIn("逻各斯", runner.targets)
        self.assertEqual(fake.trace, [])

    def test_step_scans_and_prestocks_before_refresh(self):
        for mode, goal in (("mix", 150), ("focus", 0), ("auto", 0)):
            with self.subTest(mode=mode):
                runner, fake = ctl(options(mode, goal, 1), shop(8, 1))
                self.assertIn(MIMIC_GEAR, runner.targets)
                self.assertTrue(runner._should_manage_mimic())
                fake.on_click = self.receive_mimic
                landed = runner._step(fake.s)
                self.assertEqual(landed.money, 4)
                self.assertEqual(runner.gear_names[4], MIMIC_GEAR)
                self.assertEqual([e[1:] for e in fake.trace], [("click", "card", 1, 2)])
                self.assertIsNone(decide(runner.book, shop(30, 1, landed.equipment)))

    def receive_mimic(self, fake, slot):
        self.assertEqual(slot, 1)
        money = fake.s.money - 4
        fake.s = replace(fake.s, money=money, enabled=money > 0, free=.97 if money else 0,
                         cards=("", *fake.s.cards[1:]), equipment=("",) * 4 + (MIMIC_GEAR,),
                         gear=(0, 0, 0, 0, 1), signature=2)

    def test_pair_needs_only_one_free_gear_slot_and_four_gold(self):
        book = Ledger(options("mix", 150, 2))
        s = shop(4, 2, ("",) + ("盾",) * 4)
        self.assertEqual(decide(book, s), ("buy_mimic", 0))
        self.assertIsNone(decide(book, replace(s, money=3)))
        self.assertIsNone(decide(book, shop(4, 2, ("盾",) * 5)))
        self.assertIsNone(decide(book, shop(4, 2, ("",) * 4 + (MIMIC_GEAR,))))

    def test_step_buys_for_pair_and_merges_even_if_last_gold_disables_refresh(self):
        for mode, goal in (("mix", 150), ("focus", 0)):
            for money in (4, 7):
                with self.subTest(mode=mode, money=money):
                    runner, fake = ctl(options(mode, goal, 2), shop(money, 2))
                    fake.on_click = self.receive_mimic

                    def merge(game, *points):
                        self.assertEqual(points, ("gear", 5, "bench_drag", 6))
                        game.s = choice(occupied=[5], money=money - 4, token=3)

                    fake.on_drag = merge
                    result = runner._step(fake.s)
                    if result.kind == "shop":
                        result = runner._step(result)
                    self.assertEqual(result.kind, "choice")
                    self.assertEqual([e[1] for e in fake.trace], ["click", "drag"])
                    self.assertEqual(runner.book.pending, {5: ("逻各斯", "待卖精锐")})

    def test_gray_shop_alone_never_authorizes_a_drag(self):
        s = replace(shop(0, 2, ("",) * 4 + (MIMIC_GEAR,)), enabled=False)
        runner, fake = ctl(options("focus", count=2), s)
        runner.gear_names[4] = MIMIC_GEAR
        with self.assertRaises(Pause):
            runner._step(s)
        self.assertIsNone(runner._use_mimic(s))
        self.assertEqual(fake.trace, [])

    def test_depleted_purchase_requires_unambiguous_landing(self):
        for changes in (dict(money=None), dict(money=1), dict(pending=True),
                        dict(gear=(0, 0, 0, 1, 1)),
                        dict(equipment=("",) * 4 + ("盾",)),
                        dict(bench=frame(occupied=[5, 6, 7]).bench)):
            with self.subTest(changes=changes):
                runner, fake = ctl(options("focus", count=2), shop(4, 2))

                def ambiguous(game, slot):
                    self.receive_mimic(game, slot)
                    game.s = replace(game.s, **changes)

                fake.on_click = ambiguous
                runner._step(fake.s)
                self.assertEqual([e[1] for e in fake.trace], ["click"])

    def test_money_change_at_final_check_cancels_prestock(self):
        runner, fake = ctl(options("focus"), shop())
        fake.s = shop(7)
        runner._step(shop(8))
        self.assertEqual(fake.trace, [])
