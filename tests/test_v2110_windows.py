"""只用模拟句柄检查窗口识别、权限提示和无边框全屏，不连接桌面。"""
import unittest
from unittest.mock import Mock

from platform_win import native


def _game(width=1920, height=1080, left=0, top=0, *, title="明日方舟", cls="UnityWndClass"):
    api = native.WinAPI.__new__(native.WinAPI)
    api.foreground = lambda: 1
    api.enum_windows = lambda callback, param: callback(1, param)
    api.visible = lambda hwnd: True
    api.iconic = lambda hwnd: False
    api.last_title = lambda hwnd, buf, n: setattr(buf, "value", title[:n-1] if hwnd == 1 else "")
    api.class_name = lambda hwnd, buf, n: setattr(buf, "value", cls if hwnd == 1 else api.overlay_class)
    api.pid = lambda hwnd, p: setattr(p._obj, "value", 42) or 1
    api.dwm_attr = lambda *args: 0
    api.previous = lambda hwnd, direction: None
    api.window_at = lambda pt: 1
    api.ancestor = lambda hwnd, kind: hwnd
    api.monitor = lambda pt, flags: left <= pt.x < left + width and top <= pt.y < top + height

    def bounds(hwnd, rect):
        rect._obj.right, rect._obj.bottom = width, height
        return 1

    def screen(hwnd, point):
        point._obj.x, point._obj.y = left, top
        return 1

    api.bounds, api.screen = bounds, screen
    return api


def _overlay(api, cls, rect):
    api.previous = lambda hwnd, direction: 2 if hwnd == 1 else None
    api.overlay_class = cls

    def outer(hwnd, out):
        r = out._obj
        r.left, r.top, r.right, r.bottom = rect
        return 1

    api.outer = outer


class WindowChecks(unittest.TestCase):
    def test_padded_game_title_supported_by_both_paths(self):
        for title in (" 明日方舟 ", "\ufeff\u3000明日方舟\u200b", "\t\u200d明日方舟\u2060 "):
            with self.subTest(title=title):
                api = _game(title=title)
                expected = native.Client(1, 42, 0, 0, 1920, 1080)
                self.assertEqual(api.find_game(), expected)
                self.assertEqual(api.inspect(), expected)

    def test_title_suffix_truncation_emulator_and_launcher_still_rejected(self):
        for api in (_game(title="明日方舟 启动器"), _game(title="MuMu 明日方舟"),
                    _game(title="明日方舟" + " " * 130 + "模拟器"),
                    _game(title="明日 方舟"), _game(title=" 明日方舟 ", cls="Qt5158QWindowIcon")):
            for check in (api.find_game, api.inspect):
                with self.assertRaises(native.WindowStopped):
                    check()

    def test_minimized_and_system_hidden_games_have_actionable_messages(self):
        api = _game()
        api.iconic = lambda hwnd: True
        for check in (api.find_game, api.inspect):
            with self.assertRaisesRegex(native.WindowStopped, "最小化"):
                check()
        api.iconic = lambda hwnd: False
        api.dwm_attr = lambda hwnd, attr, ptr, size: setattr(ptr._obj, "value", 2) or 0
        for check in (api.find_game, api.inspect):
            with self.assertRaisesRegex(native.WindowStopped, "虚拟桌面"):
                check()

    def test_window_query_and_input_failures_explain_permission_mismatch(self):
        for field in ("pid", "bounds", "screen"):
            api = _game()
            setattr(api, field, lambda *args: 0)
            for check in (api.find_game, api.inspect):
                with self.subTest(field=field, check=check.__name__):
                    with self.assertRaisesRegex(native.WindowStopped, "管理员.*普通权限"):
                        check()
        api = _game()
        api.send = Mock(return_value=0)
        with self.assertRaisesRegex(native.WindowStopped, "输入发送失败.*管理员"):
            api.emit(native._MOUSE_LEFT, True)
        api.send.assert_called_once()

    def test_borderless_single_and_secondary_monitor_and_auto_hidden_tray(self):
        for width, height in ((1920, 1080), (2560, 1440), (3840, 2160)):
            for left, top in ((0, 0), (-width, -180), (1920, 90)):
                with self.subTest(width=width, left=left):
                    api = _game(width, height, left, top)
                    expected = native.Client(1, 42, left, top, width, height)
                    self.assertEqual(api.inspect(), expected)
                    tray = "Shell_SecondaryTrayWnd" if left else "Shell_TrayWnd"
                    bottom = top + height
                    _overlay(api, tray, (left, bottom - 2, left + width, bottom + 40))
                    self.assertEqual(api.inspect(), expected)
                    _overlay(api, tray, (left, bottom - 40, left + width, bottom))
                    with self.assertRaisesRegex(native.WindowStopped, "任务栏.*挡住"):
                        api.inspect()

    def test_invisible_topmost_allowed_but_opaque_or_unverified_blocks(self):
        api = _game(3840, 2160)
        _overlay(api, "TopMost", (0, 0, 3840, 2160))
        api.ex_style = lambda hwnd, idx: native._WS_EX_LAYERED | 0x8

        def transparent(hwnd, key, alpha, flags):
            flags._obj.value, alpha._obj.value = native._LWA_ALPHA, 0
            return 1

        api.layered_attr = transparent
        self.assertEqual(api.inspect().width, 3840)
        api.layered_attr = lambda *args: 0
        with self.assertRaisesRegex(native.WindowStopped, "挡住"):
            api.inspect()
        api.ex_style = lambda hwnd, idx: 0x8
        with self.assertRaisesRegex(native.WindowStopped, "挡住"):
            api.inspect()
        api.dwm_attr = lambda hwnd, attr, ptr, n: setattr(ptr._obj, "value", int(hwnd == 2)) or 0
        self.assertEqual(api.inspect().width, 3840)

    def test_outside_screen_and_intercepted_center_remain_blocked(self):
        api = _game(3840, 2160)
        api.monitor = lambda pt, flags: pt.x < 3837
        with self.assertRaisesRegex(native.WindowStopped, "屏幕内"):
            api.inspect()
        api = _game()
        api.window_at = lambda pt: 2
        with self.assertRaisesRegex(native.WindowStopped, "遮挡"):
            api.inspect()
