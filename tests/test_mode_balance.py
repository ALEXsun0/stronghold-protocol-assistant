"""12 月 30 日实机配置切换与独立余额保护。仅使用模拟商店。"""
from unittest import TestCase
from unittest.mock import Mock

from app.rules import KEEP, STACK, Ledger, Pause
from app.simulator import frame
from tests.test_core import cfg, ctl


def options(**changes):
    values = dict(strategy="ban_yan_999", earn_mode="off", balance=True,
                  low=10, high=98, refill="", vision_warmup=150,
                  earn_targets=[dict(name="逻各斯", enabled=True, action=STACK)])
    values.update(changes)
    return cfg([("锡人", STACK), ("山", STACK)], **values)


def shop(money):
    return frame(("锡人", "逻各斯", "山", "诗怀雅", "甲", "乙"),
                 money=money, prices=(3, 3, 3, 3, 3, 3))


class ModeBalanceTests(TestCase):
    def test_off_ignores_stale_warmup_and_does_not_scan_for_vision(self):
        runner, fake = ctl(options(), shop(10))
        fake.synergies = Mock(return_value={"远见": 58})
        runner._check_vision_cap(fake.s)
        fake.synergies.assert_not_called()
        self.assertFalse(runner.book.vision_warmup_active)
        self.assertFalse(runner.book._is_short_on_money(fake.s))
        self.assertEqual(runner.book.candidates(fake.s), 0)
        self.assertEqual(runner.cfg["vision_warmup"], 150)
        self.assertEqual(fake.trace, [])

    def test_off_never_borrows_disabled_earners_to_bypass_low_limit(self):
        for refill in ("", "逻各斯", "失效目标"):
            with self.subTest(refill=refill):
                book = Ledger(options(refill=refill))
                with self.assertRaisesRegex(Pause, "已低于低线.*9 金.*10 金.*补金币主目标"):
                    book.candidates(shop(9))
                self.assertTrue(book.protected)
        self.assertEqual(Ledger(options(low=2)).candidates(shop(9)), 0)
        self.assertEqual(Ledger(options(balance=False)).candidates(shop(9)), 0)

    def test_off_refill_only_until_high_and_balance_unreadable_stops(self):
        book = Ledger(options(refill="山"))
        for money, slot in [(9, 2), (10, 2), (97, 2), (98, 0)]:
            self.assertEqual(book.candidates(shop(money)), slot)
        with self.assertRaisesRegex(Pause, "余额没有读清"):
            book.candidates(shop(None))
        book.reserved.add("山")
        with self.assertRaisesRegex(Pause, "已低于低线"):
            book.candidates(shop(9))

    def test_switching_back_to_mix_reactivates_only_usable_vision_earners(self):
        original = options()
        for mode in ("off", "auto", "focus"):
            self.assertFalse(Ledger(dict(original, earn_mode=mode)).vision_warmup_active)
        book = Ledger(dict(original, earn_mode="mix"))
        self.assertTrue(book.vision_warmup_active)
        self.assertEqual(book.candidates(shop(15)), 1)
        book.reserved.add("逻各斯")
        self.assertFalse(book.vision_warmup_active)
        self.assertEqual(book.candidates(shop(15)), 0)
        earn = [dict(name="诗怀雅", enabled=True, action=STACK)]
        self.assertFalse(Ledger(options(earn_mode="mix", earn_targets=earn)).vision_warmup_active)
        earn.append(dict(name="黍", enabled=True, action=STACK))
        book = Ledger(options(earn_mode="mix", earn_targets=earn))
        self.assertTrue(book.vision_warmup_active)
        self.assertIsNone(book.candidates(shop(15)))

    def test_off_keeps_cross_mode_keep_guard(self):
        runner, _ = ctl(options(earn_targets=[dict(name="逻各斯", enabled=True, action=KEEP)]))
        self.assertNotIn("逻各斯", runner.book.actions)
        self.assertTrue(runner._is_keep_operator("逻各斯"))

    def test_off_does_not_spend_mimic_on_stale_earner_when_low(self):
        book = Ledger(options(initial={"5": "山", "6": "山"},
                              earn_targets=[dict(name="山", enabled=True, action=STACK)]))
        self.assertIsNone(book.mimic_target_slot(frame(money=9, occupied=[5, 6])))
        self.assertEqual(book.mimic_target_slot(frame(money=10, occupied=[5, 6])), 6)
