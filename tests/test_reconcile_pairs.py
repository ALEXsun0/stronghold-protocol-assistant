"""模拟 22:49:44 的三连纠偏、后续免费招募和低金补对子。"""
from dataclasses import replace
from unittest import TestCase

from app.rules import KEEP, STACK, Ledger
from app.simulator import frame
from tests.test_core import cfg, choice, ctl


class ReconcilePairs(TestCase):
    def heal(self, seen="逻各斯", elite=False, action=STACK, extra=None, **options):
        initial = {"7": "锏", "9": "锏", **(extra or {})}
        settings = cfg([("锏", STACK), ("逻各斯", action)], initial=initial,
                       slots=list(range(4, 10)), **options)
        start = frame(("锏", "逻各斯", "卡达", "山", "甲", "乙"),
                      occupied=[10, *map(int, initial)])
        r, w = ctl(settings, start)
        w.taken = {7: "锏", 9: seen}
        w.detail_is_elite = lambda img: elite if w.selected == ("bench", 9) else False

        def land(game, slot):
            game.s = replace(start, cards=("", *start.cards[1:]),
                             bench=(*start.bench[:7], 1, 1, 1), signature=1)

        w.on_click = land
        after = r.buy(start, 0)
        r.book.assert_valid(after)
        self.assertEqual(r.book.count("锏"), 2)
        self.assertEqual(r.book.held[8], "锏")
        w.on_click = None
        return r, w

    def test_corrected_pair_can_merge_from_choice_without_unexpected_fusion(self):
        for action in (STACK, KEEP):
            with self.subTest(action=action):
                r, w = self.heal(action=action)
                self.assertEqual(r.book.held[9], "逻各斯")
                self.assertIn(9, r.book.allowed)
                self.assertNotIn(9, r._temp_protected)
                r.buy(w.s, 1)
                self.assertEqual(r.book.count("逻各斯"), 2)
                w.s = choice(("山", "逻各斯", "远牙"), occupied=[6, 7, 8, 9, 10], token=3)
                def merge(game, slot):
                    game.s = choice(occupied=[7, 8, 9, 10], token=4)
                w.on_click = merge
                r.buy(w.s, r.book.candidates(w.s, choice=True))
                if action == KEEP:
                    self.assertEqual(r.book.locked, {9: "逻各斯"})
                    self.assertFalse(r.book.pending)
                else:
                    self.assertEqual(r.book.pending, {9: ("逻各斯", "待卖精锐")})

    def test_different_elite_locks_by_actual_name(self):
        r, _ = self.heal(elite=True)
        self.assertEqual(r.book.locked, {9: "逻各斯"})
        self.assertNotIn(9, r.book.allowed | r._temp_protected)

    def test_unknown_unwanted_or_full_pair_stays_protected(self):
        for changes in (dict(elite=None), dict(seen="远牙"),
                        dict(extra={"4": "逻各斯", "5": "逻各斯"})):
            with self.subTest(**changes):
                r, _ = self.heal(**changes)
                self.assertIn(9, r._temp_protected)
                self.assertNotIn(9, r.book.allowed)
                self.assertNotIn(9, r.book.held)

    def test_beacon_requires_quota_storage_permission_and_no_existing_copy(self):
        for allow, sent, extra, eligible in ((True, 0, {}, True), (False, 0, {}, False),
                                             (True, 1, {}, False), (True, 0, {"4": "远牙"}, False)):
            with self.subTest(allow=allow, sent=sent, extra=extra):
                r, _ = self.heal(seen="远牙", beacon_enabled=True, beacon_hold_without=allow,
                                 beacon_targets=[dict(name="远牙", quota=1, sent=sent)], extra=extra)
                self.assertEqual(r.book.held.get(9), "远牙" if eligible else None)
                self.assertEqual(9 in r._temp_protected, not eligible)


class LowMoneyPairs(TestCase):
    def pair(self, mode, *, action=STACK, copies=2, **options):
        initial = {str(9 + i): "锏" for i in range(copies)}
        settings = cfg([("锏", action)], initial=initial, slots=[6, 7, 8, 9, 10],
                       earn_mode=mode, low=10, high=40, **options)
        return Ledger(settings), frame(("山", "锏", "卡达", "甲", "乙", "远牙"),
                                       money=9, occupied=list(map(int, initial)))

    def test_pair_affordable_or_too_expensive(self):
        for mode in ("mix", "auto"):
            book, s = self.pair(mode)
            self.assertEqual(book.candidates(s), 1)
            self.assertTrue(book.protected)
            self.assertIsNone(book.candidates(replace(s, money=3)))
            self.assertEqual(book.last_skipped_unaffordable, (("锏", 4),))
            book, s = self.pair(mode, earn_targets=[])
            self.assertEqual(book.candidates(s), 1)

    def test_exceptions_do_not_cover_keep_single_reserved_or_warmup(self):
        for mode in ("mix", "auto"):
            for kwargs in (dict(action=KEEP), dict(copies=1), dict()):
                book, s = self.pair(mode, **kwargs)
                if not kwargs:
                    book.reserved.add("锏")
                self.assertIsNone(book.candidates(s))
        book, s = self.pair("mix", vision_warmup=150)
        self.assertIsNone(book.candidates(s))

    def test_auto_exception_ends_at_low_line_even_while_protection_continues(self):
        book, s = self.pair("auto")
        self.assertEqual(book.candidates(s), 1)
        self.assertIsNone(book.candidates(replace(s, money=10)))
        self.assertTrue(book.protected)
