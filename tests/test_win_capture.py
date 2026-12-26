"""用内存像素和模拟的 GDI 句柄走完 BitBlt 到 BGR 的流程。"""
import ctypes
import os
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import numpy as np

import platform_win as pc
import platform_win.native as native


class FakeGraphics:
    """不访问桌面的 Win32 替身，返回大于 32 位的模拟句柄。"""

    def __init__(self):
        self.client = native.Client(0x100000001, 44, -120, 40, 168, 100)
        self.dc = 0x100000002
        self.dib = 0x100000003
        self.src = 0x100000004
        self.desktops = {}
        self.bindings = {}
        self.draws, self.releases = [], []
        self.prints = []
        self.fail_next = 0
        self.fail_print = False
        self.black_print = False
        self.lost = False
        self.is_covered = Mock(return_value=False)

    def pressed(self, key):
        return False

    def inspect(self):
        if self.lost:
            raise pc.WindowStopped("模拟窗口丢失")
        return self.client

    def find_game(self):
        if self.lost:
            raise pc.WindowStopped("模拟游戏窗口丢失")
        return self.client

    def print_window(self, hwnd, dc, flags):
        self.prints.append((hwnd, dc, flags))
        assert hwnd == self.client.hwnd and flags == native._PW_CLIENT_RENDER_FULL
        if self.fail_print:
            return 0
        rgba = self.desktops[self.bindings[dc]]
        if self.black_print:
            rgba[:] = 0
            return 1
        h, w = rgba.shape[:2]
        rgba[:, :, 0] = np.arange(w)
        rgba[:, :, 1] = np.arange(h)[:, None]
        rgba[:, :, 2] = 77
        rgba[:, :, 3] = 255
        return 1

    def get_dc(self, hwnd):
        return self.src

    def release_dc(self, hwnd, dc):
        assert dc == self.src
        self.releases.append(dc)
        return 1

    def create_dc(self, source):
        assert source == self.src
        self.dc += 20
        return self.dc

    def create_dib(self, source, info, mode, pointer, hsection, offset):
        header = info._obj.header
        assert header.size == ctypes.sizeof(native._BitmapHeader)
        assert header.depth == 32 and header.height < 0
        assert source == self.src and mode == 0 and not hsection and not offset
        frame = np.zeros((-header.height, header.width, 4), dtype=np.uint8)
        self.dib += 20
        self.desktops[self.dib] = frame
        pointer._obj.value = frame.ctypes.data
        return self.dib

    def select(self, dc, dib):
        old = self.bindings.get(dc, 5)
        self.bindings[dc] = dib
        return old

    def blit(self, dc, x, y, w, h, src, sx, sy, mode):
        self.draws.append((dc, w, h, sx, sy))
        assert mode == 0x00CC0020 and src == self.src
        assert (x, y) == (0, 0)
        if self.fail_next:
            self.fail_next -= 1
            return 0
        rgba = self.desktops[self.bindings[dc]]
        assert rgba.shape == (h, w, 4)
        rgba[:, :, 0] = np.arange(w) + sx - self.client.left
        rgba[:, :, 1] = (np.arange(h) + sy - self.client.top)[:, None]
        rgba[:, :, 2] = 122
        rgba[:, :, 3] = 255
        return 1

    def flush(self):
        return 1

    def delete(self, dib):
        assert dib not in self.bindings.values()
        del self.desktops[dib]
        return 1

    def delete_dc(self, dc):
        self.bindings.pop(dc, None)
        return 1


class CaptureTests(TestCase):
    def setUp(self):
        no_desktop = patch.object(pc, "winapi", side_effect=AssertionError("禁止实机"))
        no_desktop.start()
        self.addCleanup(no_desktop.stop)
        self.api = FakeGraphics()
        self.win = pc.GameWindow(Event(), _api=self.api)
        self.addCleanup(self.win.close)

    def test_overlap_uses_window_pixels_and_client_crop(self):
        self.api.is_covered.return_value = True
        pixels = self.win.grab((4, 7, 50, 37))
        self.api.is_covered.assert_called_once_with(self.api.client.hwnd, -116, 47, -70, 77)
        self.assertEqual(pixels.shape, (30, 46, 3))
        self.assertEqual(pixels[0, 0].tolist(), [4, 7, 77])
        self.assertEqual(pixels[-1, -1].tolist(), [49, 36, 77])
        self.assertFalse(self.api.draws)
        self.assertEqual(len(self.api.prints), 1)

    def test_overlay_arriving_during_blit_discards_desktop_frame(self):
        self.api.is_covered.side_effect = [False, True]
        pixels = self.win.grab()
        self.assertEqual(len(self.api.draws), 1)
        self.assertEqual(pixels[0, 0].tolist(), [0, 0, 77])

    def test_failed_direct_capture_never_reads_overlay(self):
        self.api.is_covered.return_value = True
        self.api.black_print = True
        with self.assertRaisesRegex(pc.WindowStopped, "黑屏"):
            self.win.grab((0, 0, 20, 20))
        self.assertFalse(self.api.draws)

    def test_empty_print_cannot_reuse_last_desktop_frame(self):
        self.win.grab()
        self.api.is_covered.return_value = True
        self.api.print_window = Mock(return_value=1)
        with self.assertRaisesRegex(pc.WindowStopped, "黑屏"):
            self.win.grab()

    def test_bgr_orientation_offsets_lifetime_reuse(self):
        a = self.win.grab((4, 7, 50, 37))
        b = self.win.grab((17, 22, 63, 52))
        self.assertEqual(self.api.draws[0][0], self.api.draws[1][0])
        self.assertEqual(a.shape, (30, 46, 3))
        self.assertEqual(a.dtype, np.uint8)
        self.assertEqual(a[0, 0].tolist(), [4, 7, 122])
        self.assertEqual(a[-1, -1].tolist(), [49, 36, 122])
        self.assertEqual(b[0, 0].tolist(), [17, 22, 122])
        self.win.close()
        self.assertEqual(len(self.api.releases), 2)
        self.assertEqual(len(self.api.bindings), 0)
        self.assertEqual(len(self.api.desktops), 0)
        self.assertEqual(a[0, 0].tolist(), [4, 7, 122])

    def test_crop_failure_fallback_without_retyping_inputs(self):
        self.api.fail_next = 1
        frame = self.win.grab((4, 7, 50, 37))
        self.assertEqual(self.win.roi_fallbacks, 1)
        self.assertEqual(frame.shape, (30, 46, 3))
        self.assertEqual(frame[0, 0].tolist(), [4, 7, 122])
        self.assertEqual(self.api.draws[-1][1:3], (168, 100))
        self.assertEqual(len(self.api.releases), 2)

    def test_full_failure_does_not_keep_retrying(self):
        self.api.fail_next = 3
        with self.assertRaises(pc.WindowStopped):
            self.win.grab()
        self.assertEqual(len(self.api.draws), 1)
        self.assertFalse(self.api.desktops)
        self.assertFalse(self.api.bindings)
        self.assertEqual(len(self.api.releases), 1)

    def test_stops_without_exposing_frame_on_focus_change(self):
        def simulate_focus_loss():
            self.api.lost = True
            return 1
        self.api.flush = simulate_focus_loss
        with self.assertRaises(pc.WindowStopped):
            self.win.grab((0, 0, 40, 30))
        self.assertEqual(len(self.api.draws), 1)
        self.assertFalse(self.win.foreground())

    def test_outside_crop_never_reaches_api(self):
        for rect in ((-1, 0, 20, 10), (0, 0, 169, 80), (2, 5, 2, 10)):
            with self.assertRaises(ValueError):
                self.win.grab(rect)
        self.assertFalse(self.api.draws)

    def test_thread_buffers_separate_and_three_sizes_kept(self):
        self.win.grab()
        frames = []
        worker = Thread(target=lambda:frames.append(self.win.grab()))
        worker.start()
        worker.join(3)
        self.assertEqual(len(frames), 1)
        self.assertNotEqual(self.api.draws[0][0], self.api.draws[1][0])
        for width in range(3, 14):
            self.win.grab((1, 1, width, 10))
        self.assertEqual(len(self.api.desktops), 4)
        self.win.close()
        self.assertFalse(self.api.bindings)
        self.assertFalse(self.api.desktops)

    def test_fake_benchmark_exact_crop(self):
        result = pc.benchmark(self.win, 4)
        self.assertEqual(result["n"], 4)
        self.assertEqual(result["roi_fallbacks"], 0)
        self.assertEqual(result["max_abs_diff"], 0)
        self.assertEqual(result["mean_abs_diff"], 0)
        self.assertEqual(result["changed_pixel_ratio"], 0)
        self.assertEqual(len(self.api.draws), 10)
        with self.assertRaises(ValueError):
            pc.benchmark(self.win, 0)

    def test_fake_benchmark_pixel_diff(self):
        original_blit = self.api.blit
        def difference(dc, x, y, w, h, src, sx, sy, mode):
            status = original_blit(dc, x, y, w, h, src, sx, sy, mode)
            if w != self.api.client.width:
                self.api.desktops[self.api.bindings[dc]][:, :, 2] += 3
            return status
        self.api.blit = difference
        stats = pc.benchmark(self.win, 3)
        self.assertEqual(stats["max_abs_diff"], 3)
        self.assertEqual(stats["mean_abs_diff"], 1)
        self.assertEqual(stats["changed_pixel_ratio"], 1)

    def test_benchmark_production_roi_is_explicit(self):
        region = (23, 44, 166, 100)
        stats = pc.benchmark(self.win, 2, roi=region)
        self.assertEqual(stats["roi"], region)
        self.assertEqual(stats["max_abs_diff"], 0)
        self.assertIn((143, 56, -97, 84), [draw[1:] for draw in self.api.draws])
        with self.assertRaises(ValueError):
            pc.benchmark(self.win, 1, roi=(23, 44, 169, 100))

    @skipUnless(os.name == "nt", "仅用于 Windows 结构大小和模拟 DLL 签名")
    def test_64_bit_signatures_without_loading_libraries(self):
        with patch.object(native.c, "WinDLL", side_effect=lambda *a, **k:Mock()):
            api = native.WinAPI()
        self.assertEqual(ctypes.sizeof(native._Input), 40)
        self.assertEqual(ctypes.sizeof(native._BitmapHeader), 40)
        for function in (api.get_dc, api.create_dc, api.create_dib, api.select, api.foreground):
            self.assertEqual(ctypes.sizeof(function.restype), 8)
        self.assertEqual(len(api.blit.argtypes), 9)
        self.assertEqual(len(api.send.argtypes), 3)
        self.assertEqual(len(api.map_key.argtypes), 2)
        self.assertEqual(len(api.class_name.argtypes), 3)
        self.assertEqual(len(api.enum_windows.argtypes), 2)
        self.assertEqual(len(api.print_window.argtypes), 3)
        api.dpi_context.return_value = False
        api.dpi_level.return_value = 1
        self.assertFalse(api.set_dpi())
        api.dpi_level.return_value = 2
        self.assertTrue(api.set_dpi())

    def test_game_identity_and_region_specific_occlusion(self):
        api = native.WinAPI.__new__(native.WinAPI)
        api.foreground = lambda: 1
        api.iconic = lambda hwnd: False
        api.visible = lambda hwnd: True
        api.last_title = lambda hwnd, result, length: setattr(result, "value", "其他窗口")
        with self.assertRaises(pc.WindowStopped):
            api.inspect()
        api.last_title = lambda hwnd, result, length: setattr(result, "value", "明日方舟")
        api.class_name = lambda hwnd, result, length: setattr(result, "value", "Qt5158QWindowIcon")
        with self.assertRaisesRegex(pc.WindowStopped, "启动器"):
            api.inspect()
        api.previous = lambda hwnd, direction: 2 if hwnd == 1 else None
        def overlap(hwnd, bounds):
            bounds._obj.right = 15
            bounds._obj.bottom = 20
            return 1
        api.outer = overlap
        api.dwm_attr = lambda *args: 0
        self.assertTrue(api.is_covered(1, 0, 0, 20, 30))
        self.assertFalse(api.is_covered(1, 15, 0, 20, 30))
        api._cloaked = lambda hwnd: True
        self.assertFalse(api.is_covered(1, 0, 0, 20, 30))

    def test_inspect_allows_covered_center_but_target_still_checked(self):
        api = native.WinAPI.__new__(native.WinAPI)
        api.foreground = lambda: 1
        api.iconic = lambda hwnd: False
        api.visible = lambda hwnd: True
        api.last_title = lambda hwnd, s, n: setattr(s, "value", "明日方舟")
        api.class_name = lambda hwnd, s, n: setattr(s, "value", "UnityWndClass")
        api.pid = lambda hwnd, out: setattr(out._obj, "value", 42) or 1
        def bounds(hwnd, out):
            out._obj.right, out._obj.bottom = 1280, 720
            return 1
        api.bounds = bounds
        api.screen = lambda hwnd, out: 1
        api.monitor = lambda point, flags: 1
        api.window_at = lambda pt: 2 if pt.x == 640 else 1
        api.ancestor = lambda hwnd, flags: hwnd
        self.assertEqual(api.inspect().hwnd, 1)
        api.confirm_target(1, 50, 50)
        with self.assertRaisesRegex(pc.WindowStopped, "遮挡"):
            api.confirm_target(1, 640, 360)

    def test_find_game_filters_launcher_cloaked_and_errors(self):
        windows = {
            1: dict(vis=False, title="明日方舟", cls="UnityWndClass", cloaked=False, iconic=False, w=1920, h=1080),
            2: dict(vis=True, title="明日方舟", cls="Qt5158QWindowIcon", cloaked=False, iconic=False, w=1312, h=754),
            3: dict(vis=True, title="明日方舟", cls="UnityWndClass", cloaked=True, iconic=False, w=1920, h=1080),
            4: dict(vis=True, title="其他窗口", cls="UnityWndClass", cloaked=False, iconic=False, w=1920, h=1080),
            5: dict(vis=True, title="明日方舟", cls="UnityWndClass", cloaked=False, iconic=False, w=1920, h=1080),
        }
        api = native.WinAPI.__new__(native.WinAPI)
        api.visible = lambda hwnd: windows[hwnd]["vis"]
        api.iconic = lambda hwnd: windows[hwnd]["iconic"]
        api.last_title = lambda hwnd, buf, n: setattr(buf, "value", windows[hwnd]["title"]) or len(windows[hwnd]["title"])
        api.class_name = lambda hwnd, buf, n: setattr(buf, "value", windows[hwnd]["cls"]) or len(windows[hwnd]["cls"])
        def dwm(hwnd, attr, ptr, size):
            ctypes.c_ulong.from_address(ctypes.addressof(ptr._obj)).value = 1 if windows[hwnd]["cloaked"] else 0
            return 0
        api.dwm_attr = dwm
        def enum_windows(cb, lparam):
            for hwnd in list(windows):
                if not cb(hwnd, lparam):
                    break
            return 1
        api.enum_windows = enum_windows
        def pid(hwnd, out):
            out._obj.value = 1000 + hwnd
            return 1
        def bounds(hwnd, rect):
            rect._obj.right = windows[hwnd]["w"]
            rect._obj.bottom = windows[hwnd]["h"]
            return 1
        def screen(hwnd, pt):
            pt._obj.x, pt._obj.y = 10, 20
            return 1
        api.pid, api.bounds, api.screen = pid, bounds, screen

        client = api.find_game()
        self.assertEqual(client, native.Client(5, 1005, 10, 20, 1920, 1080))

        windows[5]["iconic"] = True
        with self.assertRaisesRegex(pc.WindowStopped, "最小化"):
            api.find_game()
        windows[5]["iconic"] = False

        windows[5]["w"] = 320
        with self.assertRaisesRegex(pc.WindowStopped, "尺寸无效"):
            api.find_game()
        windows[5]["w"] = 1920

        windows[6] = dict(vis=True, title="明日方舟", cls="UnityWndClass", cloaked=False, iconic=False, w=1920, h=1080)
        with self.assertRaisesRegex(pc.WindowStopped, "多个"):
            api.find_game()
        del windows[6]
        del windows[5]
        with self.assertRaisesRegex(pc.WindowStopped, "未找到"):
            api.find_game()

    def test_grab_game_window_uses_print_window_and_cleans_up(self):
        api = FakeGraphics()
        api.inspect = Mock(side_effect=AssertionError("只读抓窗口不应校验前台或遮挡"))
        frame = pc.grab_game_window(Event(), _api=api)
        self.assertEqual(frame.shape, (100, 168, 3))
        self.assertEqual(frame.dtype, np.uint8)
        self.assertEqual(frame[0, 0].tolist(), [0, 0, 77])
        self.assertEqual(frame[99, 167].tolist(), [167, 99, 77])
        self.assertEqual(len(api.prints), 1)
        self.assertFalse(api.draws)
        self.assertFalse(api.bindings)
        self.assertFalse(api.desktops)
        self.assertEqual(len(api.releases), 1)

        api.black_print = True
        with self.assertRaisesRegex(pc.WindowStopped, "黑屏"):
            pc.grab_game_window(Event(), _api=api)
        self.assertFalse(api.bindings)
        self.assertFalse(api.desktops)
        self.assertEqual(len(api.releases), 2)
        api.black_print = False

        api.fail_print = True
        with self.assertRaises(pc.WindowStopped):
            pc.grab_game_window(Event(), _api=api)
        self.assertFalse(api.bindings)
        self.assertFalse(api.desktops)
        self.assertEqual(len(api.releases), 3)
        api.fail_print = False

        cancelled = Event()
        cancelled.set()
        with self.assertRaisesRegex(pc.WindowStopped, "取消"):
            pc.grab_game_window(cancelled, _api=api)

        moved = FakeGraphics()
        moved_clients = iter([moved.client, native.Client(0x100000001, 44, 0, 40, 168, 100)])
        moved.find_game = lambda: next(moved_clients)
        with self.assertRaisesRegex(pc.WindowStopped, "变化"):
            pc.grab_game_window(Event(), _api=moved)
        self.assertFalse(moved.bindings)
        self.assertFalse(moved.desktops)

    def test_emit_keyboard_includes_hardware_scan_code(self):
        api = native.WinAPI.__new__(native.WinAPI)
        sent = []
        api.map_key = lambda vk, mode: {0x44: 0x20, 0x58: 0x2D}[vk] if mode == 0 else 0
        def fake_send(count, ptr, size):
            self.assertEqual(count, 1)
            self.assertEqual(size, ctypes.sizeof(native._Input))
            ev = ptr._obj
            sent.append((ev.type, ev.data.keyboard.vk, ev.data.keyboard.scan, ev.data.keyboard.flags, ev.data.mouse.flags))
            return 1
        api.send = fake_send
        api.emit(0x44, True)
        api.emit(0x44, False)
        api.emit(0x58, True)
        api.emit(native._MOUSE_LEFT, True)
        self.assertEqual(sent[0][:4], (1, 0x44, 0x20, 0))
        self.assertEqual(sent[1][:4], (1, 0x44, 0x20, 0x0002))
        self.assertEqual(sent[2][:4], (1, 0x58, 0x2D, 0))
        self.assertEqual((sent[3][0], sent[3][4]), (0, 0x0002))
