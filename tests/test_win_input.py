"""安全检查用的假窗口。禁止访问桌面或系统按键。"""
from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import patch

import platform_win as pc
from platform_win.native import Client, WindowStopped, _F8, _F9, _MOUSE_LEFT

X, D = 0x58, 0x44


class FakeDesktop:
    def __init__(self):
        self.client = Client(11, 12, -1600, 42, 1280, 720)
        self.keys = set()
        self.events = []
        self.position = None
        self.cover = False
        self.focus = self.client.hwnd
        self.after_emit = None

    def pressed(self, key):
        return key in self.keys

    def inspect(self):
        if self.focus != self.client.hwnd:
            raise WindowStopped("模拟前台丢失")
        return self.client

    def foreground(self):
        return self.focus

    def target_visible(self, hwnd, x, y):
        return not self.cover

    def confirm_target(self, hwnd, x, y):
        if not self.target_visible(hwnd, x, y) or hwnd != self.focus:
            raise WindowStopped("模拟遮挡")

    def confirm_cursor(self, x, y):
        if (x, y) != self.position:
            raise WindowStopped("模拟手动移动鼠标")

    def move(self, x, y):
        self.position = x, y

    def emit(self, key, down):
        self.events.append((key, down))
        if self.after_emit is not None:
            self.after_emit(key, down)


class WindowInputTests(TestCase):
    def setUp(self):
        no_desktop = patch.object(pc, "winapi", side_effect=AssertionError("禁止实机"))
        no_desktop.start()
        self.addCleanup(no_desktop.stop)
        self.api = FakeDesktop()
        self.cancel = Event()
        self.win = pc.GameWindow(self.cancel, _api=self.api)
        self.addCleanup(self.win.close)

    def test_unrelated_overlay_does_not_block_click(self):
        self.api.target_visible = lambda hwnd, x, y: x != self.api.client.left + 640
        self.win.click(30, 40)
        self.assertEqual(self.api.events, [(_MOUSE_LEFT, True), (_MOUSE_LEFT, False)])

    def test_background_game_cannot_start(self):
        self.api.focus = 99
        with self.assertRaises(WindowStopped):
            self.win.click(20, 40)
        self.assertIsNone(self.api.position)
        self.assertFalse(self.api.events)

    def test_covered_park_skipped_but_click_blocked(self):
        self.api.cover = True
        self.win.park()
        self.assertIsNone(self.api.position)
        with self.assertRaisesRegex(WindowStopped, "遮挡"):
            self.win.click(20, 40)
        self.assertFalse(self.api.events)

    def test_covered_drag_end_stops_before_mouse_down(self):
        self.api.target_visible = lambda hwnd, x, y: x != self.api.client.left + 200
        with self.assertRaisesRegex(WindowStopped, "遮挡"):
            self.win.drag(70, 10, 200, 102)
        self.assertIsNone(self.api.position)
        self.assertFalse(self.api.events)

    def test_one_sale_needs_one_click_and_consumes_it(self):
        self.assertEqual(self.win.size(), (1280, 720))
        self.win.click(632, 611)
        self.assertEqual(self.api.position, (-968, 653))
        self.win.check()
        self.win.key("X")
        with self.assertRaises(WindowStopped):
            self.win.key("X")
        self.assertEqual(self.api.events, [(1, True), (1, False), (X, True), (X, False)])

    def test_move_before_x_cancels_sale(self):
        self.win.click(75, 66)
        self.api.position = (31, 212)
        with self.assertRaises(WindowStopped):
            self.win.key("X")
        self.assertEqual(self.api.events, [(1, True), (1, False)])

    def test_double_click_does_not_arm_x(self):
        self.win.click(120, 570, count=2)
        with self.assertRaises(WindowStopped):
            self.win.key("X")
        self.assertEqual(self.api.events, [(1, True), (1, False)] * 2)

    def test_single_click_then_refresh_does_not_arm_x(self):
        self.win.click(75, 66)
        self.win.key("D")
        with self.assertRaises(WindowStopped):
            self.win.key("X")
        self.assertEqual(self.api.events, [(1, True), (1, False), (D, True), (D, False)])

    def test_cancel_during_double_click_releases_once(self):
        self.api.after_emit = lambda *_: self.cancel.set()
        with self.assertRaises(WindowStopped):
            self.win.click(85, 66, count=2)
        self.assertEqual(self.api.events, [(1, True), (1, False)])
        self.cancel.clear()
        with self.assertRaises(WindowStopped):
            self.win.click(85, 66)

    def test_lost_focus_interrupts_drag_and_releases(self):
        self.api.after_emit = lambda *_: setattr(self.api, "focus", 1234)
        with self.assertRaises(WindowStopped):
            self.win.drag(70, 10, 200, 102)
        self.assertEqual(self.api.events, [(_MOUSE_LEFT, True), (_MOUSE_LEFT, False)])
        self.assertEqual(self.api.position, (-1530, 52))
        self.api.focus = self.api.client.hwnd
        self.assertFalse(self.win.foreground())

    def test_f9_during_hold_releases_even_with_external_interrupt(self):
        self.api.after_emit = lambda *_: self.api.keys.add(_F9)
        with self.assertRaises(WindowStopped):
            self.win.key("D")
        self.assertEqual(self.api.events, [(D, True), (D, False)])
        self.assertFalse(self.win.foreground())

    def test_release_on_system_error(self):
        def inject(key, down):
            if down:
                raise OSError("模拟输入异常")
        self.api.after_emit = inject
        with self.assertRaises(OSError):
            self.win.key("D")
        self.assertEqual(self.api.events, [(D, True), (D, False)])

    def test_failed_up_is_retried_by_finally(self):
        def inject(key, down):
            if not down:
                self.api.after_emit = None
                raise OSError("第一次松键失败")
        self.api.after_emit = inject
        with self.assertRaises(OSError):
            self.win.key("D")
        self.win.release_all()
        self.assertEqual(self.api.events, [(D, True), (D, False), (D, False)])
        self.assertFalse(self.win._held)

    def test_second_simultaneous_command_never_queued(self):
        def nested(key, down):
            if down:
                with self.assertRaises(WindowStopped):
                    self.win.click(1, 2)
        self.api.after_emit = nested
        self.win.key("D", 1)
        self.assertEqual(self.api.events, [(D, True), (D, False)])

    def test_window_moved_stops_before_click(self):
        self.win.check()
        self.api.client = replace(self.api.client, left=200)
        with self.assertRaises(WindowStopped):
            self.win.click(111, 112)
        self.assertEqual(self.api.events, [])

    def test_human_drag_not_interrupted(self):
        self.api.keys.add(_MOUSE_LEFT)
        with self.assertRaises(WindowStopped):
            self.win.click(10, 20)
        self.assertIsNone(self.api.position)
        self.assertEqual(self.api.events, [])

    def test_disallow_unexpected_keys_clicks_and_coordinates(self):
        for key in ("Q", "F8", "S"):
            with self.assertRaises(ValueError):
                self.win.key(key)
        with self.assertRaises(ValueError):
            self.win.click(100, 150, 3)
        with self.assertRaises(WindowStopped):
            self.win.drag(0, 0, 0, 720)
        self.assertEqual(self.api.events, [])
        self.assertIsNone(self.api.position)

    def test_f8_edge_f9_priority(self):
        sequence = [set(), {_F8}, {_F8}, set(), {_F8, _F9}, {_F9}, set(), {_F8}]
        history = []
        class FakeStop:
            def is_set(self):
                return not sequence

            def wait(self, timeout):
                sequence.pop(0)
        api = FakeDesktop()
        api.pressed = lambda key: key in sequence[0]
        with patch.object(pc, "winapi", return_value=api):
            pc.hotkeys(FakeStop(), lambda:history.append("F8"), lambda:history.append("F9"))
        self.assertEqual(history, ["F8", "F9", "F8"])

    def test_closed_window_refuses_new_input(self):
        self.win.close()
        with self.assertRaises(WindowStopped):
            self.win.key("D")
        self.assertEqual(self.api.events, [])

    def test_park_moves_cursor_away_and_clears_selection(self):
        self.win.click(632, 611)
        self.win.park()
        # 停靠在左下角纯黑空区（y 远低于四人联机左侧队友头像栏，x 位于升级按钮左侧）
        self.assertEqual(self.api.position, (-1547, 659))
        with self.assertRaises(WindowStopped):
            self.win.key("X")

    def test_fast_input_profile_preserves_event_sequence_and_safety(self):
        fast_win = pc.GameWindow(self.cancel, _api=self.api, fast_input=True)
        self.addCleanup(fast_win.close)
        fast_win.click(120, 570, count=2)
        self.assertEqual(self.api.events, [(1, True), (1, False)] * 2)
        self.api.events.clear()
        fast_win.drag(70, 10, 200, 102)
        self.assertEqual(self.api.events, [(_MOUSE_LEFT, True), (_MOUSE_LEFT, False)])
        self.assertEqual(self.api.position, (-1400, 144))
