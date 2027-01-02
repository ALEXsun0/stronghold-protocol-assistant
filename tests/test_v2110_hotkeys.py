"""全程使用假按键和本地临时配置，禁止发送真实输入。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
import unittest
from unittest.mock import Mock, patch

import platform_win as pc
from app.controller import Controller
from app.rules import Pause, settings
from app.service import Service, load_config
from contracts import HOTKEY_VKS
from tests.test_win_input import FakeDesktop
from web_ui.server import WebAppServer, WebState


class HotkeyTests(unittest.TestCase):
    def setUp(self):
        self.desktop = FakeDesktop()
        api = patch.object(pc, "winapi", return_value=self.desktop)
        api.start()
        self.addCleanup(api.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        local = patch("app.service.LOCAL", Path(temp.name))
        local.start()
        self.addCleanup(local.stop)

    def test_validation_and_legacy_defaults(self):
        self.assertEqual(Service({}).hotkey_vks(), (0x77, 0x78))
        for a, b in (("", ""), ("X", "Y"), ("f9", " F9 "), ("F0", "F13"),
                     ("F8", "F8"), ("F9", None), ([], 110), ("Ctrl+Q", "ESC")):
            cfg = settings(dict(start_hotkey=a, stop_hotkey=b))
            self.assertEqual((cfg["start_hotkey"], cfg["stop_hotkey"]), ("F8", "F9"))
        self.assertEqual(Service(dict(start_hotkey=" home ", stop_hotkey="f10")).hotkey_vks(),
                         (0x24, 0x79))
        self.assertEqual(Service(dict(start_hotkey="F9", stop_hotkey="F8")).hotkey_vks(),
                         (0x78, 0x77))
        with self.assertRaises(ValueError):
            pc.GameWindow(Event(), _api=self.desktop, start_vk=0x79, stop_vk=0x79)

    def test_every_emergency_key_aborts_held_input_and_cannot_heal(self):
        self.assertEqual(len(HOTKEY_VKS), 18)
        ctl = Controller.__new__(Controller)
        for name, vk in HOTKEY_VKS.items():
            with self.subTest(name=name):
                api = FakeDesktop()
                start = "F8" if name != "F8" else "F9"
                ctl.cfg = settings(dict(start_hotkey=start, stop_hotkey=name))
                w = pc.GameWindow(Event(), _api=api, start_vk=HOTKEY_VKS[start], stop_vk=vk)
                if name != "F9":
                    api.keys.add(0x78)
                w.check()
                api.after_emit = lambda *_: api.keys.add(vk)
                with self.assertRaisesRegex(pc.WindowStopped, f"已按 {name} 停止。") as err:
                    w.key("D", 30)
                self.assertEqual(api.events, [(68, True), (68, False)])
                self.assertTrue(ctl._is_fatal_pause(err.exception))
                self.assertTrue(ctl._is_fatal_pause(Pause(str(err.exception))))
                api.keys.clear()
                with self.assertRaises(pc.WindowStopped):
                    w.check()
                w.close()
        ctl.cfg = settings(dict(start_hotkey="F9", stop_hotkey="F10"))
        self.assertFalse(ctl._is_fatal_pause(Pause("商店抖动，请再按 F9。")))
        self.assertTrue(ctl._is_fatal_pause(pc.WindowStopped("窗口变化")))
        self.assertTrue(ctl._is_fatal_pause(Pause("已停止。")))

    def test_live_reload_during_poll_and_failed_save_keeps_original(self):
        svc = Service({})
        new = dict(start_hotkey="HOME", stop_hotkey="F10")
        with patch("app.service.save_json", side_effect=OSError("写入失败")), self.assertRaises(OSError):
            svc.save_sync(new)
        self.assertEqual(svc.hotkey_vks(), (0x77, 0x78))
        # 保存那一刻正按住 HOME，不得直接启动。其后的 F8/F9 失效，双键只触发急停。
        seq = [set(), {0x77}, set(), {0x24}, set(), {0x77, 0x78}, set(),
               {0x24}, {0x24}, set(), {0x24, 0x79}, {0x79}, set()]
        seen = []
        self.desktop.pressed = lambda k: k in seq[0]
        class Clock:
            def is_set(self):
                return not seq

            def wait(self, delay):
                seq.pop(0)
                if len(seq) == 10:
                    svc.save_sync(new)

        svc.listen_hotkeys(Clock(), seen.append, svc.stop)
        self.assertEqual(seen, [(0x77, 0x78), (0x24, 0x79)])
        self.assertEqual(svc.generation, 1)
        self.assertTrue(svc.fail_safe.is_set())
        self.assertIn("已按 F10 停止。", [msg.get("log") for msg in svc.poll()])
        self.assertEqual(load_config()["stop_hotkey"], "F10")
        with self.assertRaisesRegex(RuntimeError, "请先按 F10"):
            svc._busy = True
            svc.save_sync({})

    def test_modifiers_cannot_start_but_can_stop(self):
        for modifier in (0x10, 0x11, 0x12, 0x5B, 0x5C):
            seq = [{modifier, 0x73}, {0x73}, set(), {modifier, 0x21}, set(), {0x73}]
            clock = Mock()
            clock.is_set.side_effect = lambda: not seq
            clock.wait.side_effect = lambda _: seq.pop(0)
            self.desktop.pressed = lambda k: k in seq[0]
            seen = []
            pc.hotkeys(clock, lambda: seen.append("start"), lambda: seen.append("stop"), 0x73, 0x21)
            self.assertEqual(seen, ["stop", "start"])

    def test_listener_error_stops_and_blocks_new_input(self):
        svc = Service({})
        self.desktop.pressed = Mock(side_effect=OSError("读键失败"))
        svc.listen_hotkeys(Event(), Mock(), svc.stop)
        self.assertTrue(svc.fail_safe.is_set())
        self.assertIn("读键失败", svc.poll()[0]["log"])
        self.assertEqual(svc.command("refresh"), "error")
        self.assertIsNone(svc.worker)

    def test_draft_and_queued_toggle_cannot_override_saved_hotkeys(self):
        svc = Service({})
        state = WebState(svc, svc.cfg, [], [], avatar_store=Mock(), gear_icon_store=Mock())
        old = svc.hotkey_vks()
        cfg = dict(start_hotkey="HOME", stop_hotkey="F10")
        state.update_config(cfg, draft=True)
        self.assertEqual(state.config["stop_hotkey"], "F9")
        with patch.object(svc, "_work") as work:
            svc.command("audit", cfg)
            svc.worker.join()
            self.assertEqual(work.call_args.args[1]["stop_hotkey"], "F9")
        svc._busy = False
        state.diagnosis = {"suggestion": "请再按 F8。"}
        state.update_config(svc.save_sync(cfg))
        self.assertIn("HOME", state.status)
        self.assertIn("HOME", state.diagnosis["suggestion"])
        server = WebAppServer.__new__(WebAppServer)
        server._cmd_lock, server.state = Lock(), state
        with patch.object(svc, "command") as command:
            server.trigger_hotkey_start(svc.generation, old)
            command.assert_not_called()
            server.trigger_hotkey_start(svc.generation, svc.hotkey_vks())
            self.assertEqual(command.call_args.args[1]["stop_hotkey"], "F10")

    def test_countdown_window_and_capture_use_saved_stop_key(self):
        svc = Service(dict(start_hotkey="HOME", stop_hotkey="F10"))
        self.desktop.keys.add(0x79)
        with patch.object(pc, "enable_dpi", return_value=True):
            with self.assertRaisesRegex(pc.WindowStopped, "已按 F10 停止"):
                svc._grab_game(Event())
        with patch.object(pc, "GameWindow", side_effect=pc.WindowStopped("测试结束")) as factory, \
                patch("vision.recognition.reader"), patch.object(svc.fail_safe, "wait", return_value=False):
            svc._work("audit", svc.cfg, {})
        self.assertEqual(factory.call_args.kwargs["start_vk"], 0x24)
        self.assertEqual(factory.call_args.kwargs["stop_vk"], 0x79)
        self.assertEqual(sum("F10 立即停止" in ev.get("log", "") for ev in svc.poll()), 2)
