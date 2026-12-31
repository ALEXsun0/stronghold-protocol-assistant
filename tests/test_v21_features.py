"""v2.1.0 专项回归与新特性单测：
1. 本地网页连接修复（代理绕过参数、心跳与关闭信标、Win11 Edge 提前退出时不自杀、单开 /api/ping）；
2. 多分辨率/比例支持（16:10 居中黑边、21:9 带鱼屏居中黑边、浅底皮肤底边放宽、刷新按钮点击坐标）；
3. 默认点击刷新按钮 vs 键盘 D 键切换；
4. 按盟约自定义叠层上限（单盟约提前停买该干员、全盟约达标自动停机、策略配置透传）；
5. 轻量热更新全链路（镜像回退、SHA256 校验与拒篡改、Zip Slip 防护、原子切换与崩溃自动回滚）。
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
import urllib.request
import zipfile

import cv2 as cv
import numpy as np

from app.controller import Controller
from app.rules import SELL, STACK, settings
from app.simulator import ToyShop, VirtualClock, frame
from app.strategies import build_strategy_config
from app.updater import (
    UpdateManager,
    download_and_stage_hotfix,
    fetch_manifest,
)
from app.version import APP_VERSION, SHELL_VERSION, is_newer_version, parse_version
import launcher_entry
from platform_win import native as win_native
import vision
from vision import Vision
from vision.geometry import (CARD, active_viewport, bench_y_offset, clear_detected_viewports,
                             detect_active_viewport, free_offset, native, native_board,
                             native_right, native_shop, normalize, point, refresh_button,
                             set_shop_calibration, shop_name_dy)
from web_ui.launcher import launch_desktop_window
from web_ui.server import WebAppServer


def _make_16x9_shop_image():
    """生成一张 1920×1080 标准 16:9 合成商店图。"""
    base = np.zeros((1004, 1680, 3), np.uint8)
    base[480:740] = 150
    base[453:478] = 120
    base[710:738:3] = 55
    base[663:696, 1350:1455] = (210, 47, 0)
    base[663:696, 1530:1635] = (0, 196, 240)
    base[638:650, 1546:1561] = (204, 218, 7)
    for i, x in enumerate(CARD):
        base[810:916, x - 60:x + 60] = 140 + i * 10
        base[928:968, x - 60:x + 80] = 222
        base[968:1004, x - 60:x + 80] = 110  # 较亮底边装饰条（旧版 <44 会误拒）
        base[941:959, x - 50:x - 24:2] = 23
        base[941:959, x - 20:x - 15 + i * 5] = 30
        base[751:777, x + 34:x + 42] = 188
    return cv.resize(base, (1920, 1080), interpolation=cv.INTER_LINEAR)


class AspectRatioAndSkinTests(unittest.TestCase):
    def setUp(self):
        self.reader = Mock()
        self.reader.names.side_effect = lambda crops: ["甲", "乙", "丙", "丁", "戊", "己"][:len(crops)]
        self.reader.batch.side_effect = lambda crops: [
            ("FREE", 0.99) if c.shape[:2] == (23, 59) else ("3", 0.99) for c in crops
        ]
        p = patch("vision.reader", return_value=self.reader)
        p.start()
        self.addCleanup(p.stop)

    def test_16x10_letterbox_and_21x9_pillarbox_recognition(self):
        self.addCleanup(clear_detected_viewports)
        self.addCleanup(lambda: set_shop_calibration(None))
        img_16x9 = _make_16x9_shop_image()

        # 1a) 16:10 笔电全屏【有真实上下黑边】（1920×1200：上下各 60px 纯黑边 + 居中 1920×1080 画面）
        canvas_16x10 = np.zeros((1200, 1920, 3), np.uint8)
        canvas_16x10[60:1140, :, :] = img_16x9
        self.assertEqual(detect_active_viewport(canvas_16x10), (0, 60, 1920, 1080))
        v10 = Vision(None)
        s10 = v10.scan(canvas_16x10)
        self.assertEqual(s10.kind, "shop")
        self.assertTrue(s10.enabled and s10.aligned)
        self.assertEqual(s10.cards, ("甲", "乙", "丙", "丁", "戊", "己"))
        rx10, ry10 = refresh_button((1920, 1200))
        rx9, ry9 = refresh_button((1920, 1080))
        self.assertEqual((rx10, ry10), (rx9, ry9 + 60))

        # 1b) 16:10 笔电全屏【满铺无黑边】（明日方舟实机排版：上方 120px 是彩色战场画面，下方 1080px 贴底 16:9 商店栏！）
        full_16x10 = np.full((1200, 1920, 3), (70, 95, 120), np.uint8)
        full_16x10[120:1200, :, :] = img_16x9
        self.assertEqual(detect_active_viewport(full_16x10), (0, 120, 1920, 1080))
        self.assertLess(bench_y_offset((1920, 1200)), -20)
        rx10b, ry10b = refresh_button((1920, 1200))
        self.assertEqual((rx10b, ry10b), (rx9, ry9 + 120))
        s10_full = Vision(None).scan(full_16x10)
        self.assertEqual(s10_full.kind, "shop")
        self.assertTrue(s10_full.enabled)
        self.assertEqual(s10_full.cards, ("甲", "乙", "丙", "丁", "戊", "己"))

        # 2) 21:9 带鱼屏全屏（2560×1080：左右各 320px 黑边 + 居中 1920×1080 画面）
        canvas_21x9 = np.zeros((1080, 2560, 3), np.uint8)
        canvas_21x9[:, 320:2240, :] = img_16x9
        self.assertEqual(detect_active_viewport(canvas_21x9), (320, 0, 1920, 1080))
        v21 = Vision(None)
        s21 = v21.scan(canvas_21x9)
        self.assertEqual(s21.kind, "shop")
        self.assertTrue(s21.enabled and s21.aligned)
        self.assertEqual(s21.cards, ("甲", "乙", "丙", "丁", "戊", "己"))
        rx21, ry21 = refresh_button((2560, 1080))
        self.assertEqual((rx21, ry21), (rx9 + 320, ry9))

        # 3) 极端畸形比例依然清晰报错并附带实际分辨率
        with self.assertRaisesRegex(ValueError, "1680×500"):
            normalize(np.zeros((500, 1680, 3), np.uint8))

    def test_shop_manual_calibration_fixes_scaled_and_shifted_ui(self):
        self.addCleanup(lambda: set_shop_calibration(None))
        img_16x9 = _make_16x9_shop_image()
        # 1) 模拟玩家游戏内开启「85% UI 缩放」：
        #    - 区域 1（3D 备战席/装备区）保持 100% 原画比例不动；
        #    - 区域 2（底部 6 张商店卡）缩至 85% 并向右/上偏移；
        #    - 区域 3（右下角冻结/刷新/FREE/金币）缩至 85% 且独立锚定在更靠右下角的位置！
        bench_before = point((1920, 1080), "bench", 0)
        gear_before = point((1920, 1080), "gear", 0)
        sw, sh = round(1920 * 0.85), round(1080 * 0.85)
        shrunk = cv.resize(img_16x9, (sw, sh), interpolation=cv.INTER_AREA)
        # 底图保持 100% 原画（保留完整 3D 备战木板），把原画底部商店清空后贴入 85% 缩放贴底居中的卡槽与独立偏移的右下角组
        shifted = img_16x9.copy()
        shifted[int(1080 * 0.745):, :] = 20
        shifted[int(1080 * 0.61):, int(1920 * 0.78):] = 20
        ox_c, oy_c = 144, 1080 - sh
        # 粘贴 85% 卡槽区 (y >= 742/1004 * sh, x <= 1510/1680 * sw)
        cy1 = int(round(742 * sh / 1004.0))
        cx2 = int(round(1510 * sw / 1680.0))
        paste_h = min(sh - cy1, 1080 - (oy_c + cy1))
        shifted[oy_c + cy1:oy_c + cy1 + paste_h, ox_c:ox_c + cx2] = shrunk[cy1:cy1 + paste_h, :cx2]
        # 粘贴 85% 右下角组（相对卡槽额外右移 +65px、上移 -22px，模拟右下角独立锚定！）
        ox_r, oy_r = ox_c + 65, oy_c - 22
        rx1_s, rx2_s = int(round(1330 * sw / 1680.0)), sw
        ry1_s, ry2_s = int(round(620 * sh / 1004.0)), int(round(790 * sh / 1004.0))
        shifted[oy_r + ry1_s:oy_r + ry2_s, ox_r + rx1_s:ox_r + rx2_s] = shrunk[ry1_s:ry2_s, rx1_s:rx2_s]

        # 点选第 1 张卡名中心、第 6 张卡名中心与独立偏移的刷新键中心
        x1 = ox_c + 415 * sw / 1680.0
        x6 = ox_c + 1365 * sw / 1680.0
        y_name = oy_c + 948 * sh / 1004.0
        rx = ox_r + 1580 * sw / 1680.0
        ry = oy_r + 675 * sh / 1004.0
        cal = settings({"shop_cal": {"w": 1920, "h": 1080, "x1": x1, "y1": y_name, "x6": x6, "y6": y_name, "rx": rx, "ry": ry}})["shop_cal"]
        set_shop_calibration(cal)

        # 关键断言 1：3D 备战席与装备区坐标必须 100% 纹丝不动，绝不被 85% 商店校位拉变形！
        self.assertEqual(point((1920, 1080), "bench", 0), bench_before)
        self.assertEqual(point((1920, 1080), "gear", 0), gear_before)
        # 关键断言 2：3 区同时精准识别（6 卡 + 独立偏移的刷新/FREE/金币 + 100% 原画备战席）！
        s_cal = Vision(None).scan(shifted, balance=True)
        self.assertEqual(s_cal.kind, "shop")
        self.assertTrue(s_cal.enabled and s_cal.aligned)
        self.assertEqual(s_cal.cards, ("甲", "乙", "丙", "丁", "戊", "己"))
        self.assertEqual(s_cal.bench, (0,) * 10)
        self.assertEqual(refresh_button((1920, 1080)), (round(rx), round(ry)))

    def test_free_word_accepts_freex1_and_rejects_lookalikes(self):
        self.assertTrue(Vision._is_free_word("FREE", 0.95))
        self.assertTrue(Vision._is_free_word("FREE x1", 0.94))
        self.assertTrue(Vision._is_free_word("FREEx2", 0.92))
        self.assertTrue(Vision._is_free_word("FREE×1", 0.91))
        self.assertFalse(Vision._is_free_word("FREE", 0.89))
        self.assertFalse(Vision._is_free_word("FREE1", 0.99))
        self.assertFalse(Vision._is_free_word("FRE", 0.99))

    def test_transparent_overlay_ignored_while_real_window_reports_title(self):
        api = win_native.WinAPI.__new__(win_native.WinAPI)
        api.visible = lambda hwnd: True
        api.iconic = lambda hwnd: False
        api.dwm_attr = lambda *args: 0
        api.previous = lambda hwnd, direction: 2 if hwnd == 1 else None

        def full_overlap(hwnd, rect):
            rect._obj.left, rect._obj.top, rect._obj.right, rect._obj.bottom = 0, 0, 1920, 1080
            return 1

        api.outer = full_overlap
        api.last_title = lambda hwnd, buf, n: setattr(buf, "value", "NVIDIA GeForce Overlay") or 22
        api.class_name = lambda hwnd, buf, n: setattr(buf, "value", "CEF-OSC-WIDGET") or 14

        # 1) 透明鼠标穿透悬浮层（WS_EX_TRANSPARENT | WS_EX_LAYERED）必须放行，不误报遮挡
        api.ex_style = lambda hwnd, idx: win_native._WS_EX_TRANSPARENT | win_native._WS_EX_LAYERED
        api._uncovered(1, 0, 0, 1920, 1080)

        # 2) alpha=0 全透明分层窗必须放行
        api.ex_style = lambda hwnd, idx: win_native._WS_EX_LAYERED
        api.class_name = lambda hwnd, buf, n: setattr(buf, "value", "SomeHelper") or 10
        def zero_alpha(hwnd, pkey, palpha, pflags):
            palpha._obj.value = 0
            pflags._obj.value = win_native._LWA_ALPHA
            return 1
        api.layered_attr = zero_alpha
        api._uncovered(1, 0, 0, 1920, 1080)

        # 3) 停在屏幕顶部角落的小型悬浮球（如 80×80 迅雷悬浮球，未压到下半屏商店/备战区）自动放行
        api.ex_style = lambda hwnd, idx: 0
        api.last_title = lambda hwnd, buf, n: setattr(buf, "value", "迅雷悬浮窗") or 5
        def top_corner_ball(hwnd, rect):
            rect._obj.left, rect._obj.top, rect._obj.right, rect._obj.bottom = 1780, 40, 1860, 120
            return 1
        api.outer = top_corner_ball
        api._uncovered(1, 0, 0, 1920, 1080)

        # 4) 但若同一个小悬浮球拖到下半屏商店区，或任何大窗（如「微信」）遮挡游戏，依然严格拦截并报窗口名！
        def bottom_shop_ball(hwnd, rect):
            rect._obj.left, rect._obj.top, rect._obj.right, rect._obj.bottom = 900, 800, 980, 880
            return 1
        api.outer = bottom_shop_ball
        with self.assertRaisesRegex(win_native.WindowStopped, "迅雷"):
            api._uncovered(1, 0, 0, 1920, 1080)

        api.outer = full_overlap
        api.last_title = lambda hwnd, buf, n: setattr(buf, "value", "微信") or 2
        with self.assertRaisesRegex(win_native.WindowStopped, "微信"):
            api._uncovered(1, 0, 0, 1920, 1080)

    def test_low_saturation_buttons_and_bright_footer_light_skin(self):
        img = _make_16x9_shop_image()
        v = Vision(None)
        s = v.scan(img)
        self.assertTrue(s.enabled and s.aligned)
        self.assertEqual(v.last_diag.get("fail_reason"), "")

    def test_default_dark_skin_lower_name_and_decoupled_shop_cal_name_dy(self):
        from vision.features import stripe_position
        self.addCleanup(lambda: set_shop_calibration(None))

        # 1) 默认罗德岛深色皮肤：卡名在 y=946..972（中心 ~959），上方 931..940 为暗绿英文副标题，必须判定停稳！
        dark_strip = np.full((50, 140), 58, np.uint8)
        dark_strip[5:10, 12:75] = 98   # 弱英文副标题行
        dark_strip[20:42, 12:80] = 225  # 亮白中文字（y=948..970，中心 959）
        self.assertTrue(stripe_position(dark_strip, y_base=928))

        # 1b) 浅色皮肤手点校位偏差 ±4px 仍应判定停稳（不再误报位置偏移）
        light_strip = np.full((40, 140), 235, np.uint8)
        light_strip[17:34, 14:76] = 40  # 中心 y = 928 + 25 = 953（偏 +3.5px）
        self.assertTrue(stripe_position(light_strip, y_base=928))

        # 2) 3 区彻底解耦：商店卡名偏移 + 刷新键独立横纵偏移 + FREE 独立微调，互不干扰！
        w, h = 1920, 1080
        x1 = 415 * w / 1680.0
        x6 = 1365 * w / 1680.0
        y_dark_name = 958.0 * h / 1004.0
        rx = 1580.0 * w / 1680.0 + 36.0
        ry = 675.0 * h / 1004.0 - 18.0
        cal = settings({"shop_cal": {
            "w": w, "h": h, "x1": x1, "y1": y_dark_name, "x6": x6, "y6": y_dark_name,
            "rx": rx, "ry": ry, "base_name_y": 958.0, "free_dx": 12.0, "free_dy": -6.0,
        }})["shop_cal"]
        set_shop_calibration(cal)
        self.assertEqual(free_offset((w, h)), (12.0, -6.0))
        # 右下角金币框跟随刷新键 (rx, ry) 同步横移 +36、上移 -18，而 3D 备战席纹丝不动！
        mx, my = native_right((w, h), 1558, 746)
        self.assertAlmostEqual(mx, round(1558 * w / 1680.0 + 36.0), delta=2)
        self.assertAlmostEqual(my, round(746 * h / 1004.0 - 18.0), delta=2)
        bx, by = native_board((w, h), 310, 674)
        self.assertEqual((bx, by), (round(310 * w / 1680.0), round(674 * h / 1004.0)))

    def test_tulip_and_prototype_operators_in_catalog(self):
        from app.service import catalog, catalog_meta
        ops = set(catalog("operators"))
        meta = catalog_meta()
        for name in ("郁金香", "Sharp", "Pith", "Touch", "Stormeye", "预备干员-近战"):
            self.assertIn(name, ops)
            self.assertIn(name, meta)
        self.assertEqual(meta["郁金香"].get("tier"), 6)
        self.assertIn("协防干员", meta["郁金香"].get("bonds", ()))

    def test_dark_skin_low_tier_upgrade_button_detected_at_lower_y(self):
        from vision import _is_upgrade_slot_batch
        img = _make_16x9_shop_image()
        # 模拟默认皮肤 1 本：y=895..932 切半读不出，但 y=914..952 读出「升级」
        calls = []
        def fake_batch(crops):
            calls.append(len(crops))
            return [("", 0.0), ("升级", 0.91), ("", 0.0)]
        self.reader.batch.side_effect = fake_batch
        found = _is_upgrade_slot_batch(img, (0, 0), (1920, 1080), [1])
        self.assertEqual(found, {1})


class ClickRefreshAndBondCapsTests(unittest.TestCase):
    def test_click_refresh_default_and_key_mode_toggle(self):
        clk = VirtualClock()
        shop = ToyShop(clk, clk.sleep, initial=frame(cards=("远牙", "阿米娅", "空弦", "银灰", "卡达", "山")))
        shop.supports_click_refresh = True
        clicks = []
        keys = []

        orig_key = shop.key
        orig_click = shop.click

        def spy_key(name, hold_ms=20):
            keys.append(name)
            return orig_key(name, hold_ms)

        def spy_click(x, y, count=1):
            clicks.append((x, y, count))
            if (x, y) == refresh_button(shop.size()):
                # 模拟点击刷新按钮触发商店刷新
                return orig_key("D", 20)
            return orig_click(x, y, count)

        shop.key = spy_key
        shop.click = spy_click
        shop.refresh_button = refresh_button

        cfg_click = settings({"targets": [{"name": "逻各斯", "enabled": True, "action": SELL}], "slots": [7, 8, 9, 10]})
        self.assertEqual(cfg_click["refresh_mode"], "click")
        ctl_click = Controller(shop, shop, shop, cfg_click, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl_click.run("refresh")
        self.assertEqual(clicks, [(*refresh_button((1680, 1004)), 1)])

        # 切换为键盘 D 键模式后必须发送 D 而非点击按钮
        clicks.clear()
        keys.clear()
        cfg_key = settings({
            "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}],
            "slots": [7, 8, 9, 10],
            "refresh_mode": "key",
        })
        ctl_key = Controller(shop, shop, shop, cfg_key, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl_key.run("refresh")
        self.assertEqual(clicks, [])
        self.assertEqual(keys, ["D"])

    def test_per_bond_custom_caps_disable_individual_stacker_then_stop(self):
        clk = VirtualClock()
        shop = ToyShop(clk, clk.sleep, initial=frame())
        meta = {
            "锏": {"tier": 6, "rarity": 6, "bonds": ["卡西米尔", "谢拉格"], "gain_bonds": ["卡西米尔", "谢拉格"]},
            "逻各斯": {"tier": 6, "rarity": 6, "bonds": ["奥术", "远见"], "gain_bonds": ["奥术", "远见"]},
        }
        cfg = build_strategy_config(
            {"slots": [5, 6, 7, 8, 9, 10]},
            "stack_999",
            meta,
            stackers=["锏", "逻各斯"],
            bond_caps={"谢拉格": 420, "奥术": 999},
        )
        self.assertEqual(cfg["bond_caps"], {"谢拉格": 420, "奥术": 999})

        syns_state = {"谢拉格": 420, "奥术": 500}
        shop.synergies = lambda img, tracked: {k: v for k, v in syns_state.items() if k in tracked}

        disabled_events = []
        ctl = Controller(
            shop, shop, shop, cfg,
            notify=lambda **kw: disabled_events.append(kw["disable"]) if "disable" in kw else None,
            clock=clk, sleep=clk.sleep, mode="模拟", operator_meta=meta,
        )
        # 1) 谢拉格达到 420，奥术仅 500：自动停买「锏」，但保留「逻各斯」继续运行！
        ctl._need_bond_check = True
        res1 = ctl._check_strategy_stop(shop.s)
        self.assertIsNone(res1)
        self.assertNotIn("锏", ctl.book.main_actions)
        self.assertIn("逻各斯", ctl.book.main_actions)
        self.assertIn("锏", disabled_events)

        # 2) 奥术也达到 999：全部自定义盟约达标 → 自动停机！
        syns_state["奥术"] = 999
        ctl._need_bond_check = True
        res2 = ctl._check_strategy_stop(shop.s)
        self.assertEqual(res2, "STOP")
        self.assertNotIn("逻各斯", ctl.book.main_actions)


class LauncherAndHotUpdateTests(unittest.TestCase):
    def test_launcher_passes_no_proxy_and_anti_throttle_flags(self):
        fake_proc = Mock()
        with patch("web_ui.launcher._find_chromium_app", return_value=r"C:\Edge\msedge.exe"), \
             patch("web_ui.launcher.subprocess.Popen", return_value=fake_proc) as popen:
            res = launch_desktop_window("http://127.0.0.1:12345/")
            self.assertIs(res, fake_proc)
            cmd = popen.call_args.args[0]
            self.assertIn("--no-proxy-server", cmd)
            self.assertIn("--proxy-bypass-list=127.0.0.1;localhost", cmd)
            self.assertIn("--disable-background-timer-throttling", cmd)

    def test_server_ping_heartbeat_quit_and_update_endpoints(self):
        class FakeService:
            offline = True
            generation = 0
            def poll(self): return []
            def command(self, *a, **k): pass

        with TemporaryDirectory() as tmp:
            mgr = UpdateManager(Path(tmp), offline=True)
            srv = WebAppServer(FakeService(), settings(), ["诗怀雅"], ["盟约之币"],
                               updater=mgr, is_admin=False)
            url = srv.start()
            try:
                # 1) /api/ping 不触发 client_seen
                with urllib.request.urlopen(url + "api/ping", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    data = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(data["ok"])
                    self.assertEqual(data["app_version"], APP_VERSION)
                self.assertFalse(srv.client_seen)

                # 2) /api/bootstrap 返回版本号、管理员状态、更新状态并记录心跳
                with urllib.request.urlopen(url + "api/bootstrap", timeout=3) as r:
                    boot = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(boot["app_version"], APP_VERSION)
                    self.assertEqual(boot["shell_version"], SHELL_VERSION)
                    self.assertFalse(boot["is_admin"])
                    self.assertIn("update", boot)
                self.assertTrue(srv.client_seen)
                self.assertIsNone(srv.quit_requested_at)

                # 3) sendBeacon /api/quit?token=... 记录关闭时间，但随后心跳到达时立即取消关闭（防 F5 误杀）
                req = urllib.request.Request(url + f"api/quit?token={srv.token}", data=b"", method="POST")
                with urllib.request.urlopen(req, timeout=3) as r:
                    self.assertEqual(r.status, 200)
                self.assertIsNotNone(srv.quit_requested_at)
                with urllib.request.urlopen(url + "api/state", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                self.assertIsNone(srv.quit_requested_at)
            finally:
                srv.close()

    def test_updater_mirror_fallback_sha256_zipslip_swap_and_rollback(self):
        self.assertTrue(is_newer_version("2.1.1", "2.1.0"))
        self.assertTrue(is_newer_version("v2.10.0", "2.2.0"))
        self.assertFalse(is_newer_version("2.1.0", "2.1.0"))
        self.assertEqual(parse_version("v2.1.0"), (2, 1, 0))

        # 1) 构造合法 hotfix zip 包
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("main.py", "print('new v2.1.1')\n")
            zf.writestr("app/version.py", "APP_VERSION = '2.1.1'\nSHELL_VERSION = 2\n")
        good_zip = buf.getvalue()
        good_sha = hashlib.sha256(good_zip).hexdigest()

        manifest = {
            "version": "2.1.1",
            "min_shell_version": SHELL_VERSION,
            "changelog": ["测试热更新"],
            "hotfix_url": "https://example.com/hotfix_v2.1.1.zip",
            "hotfix_sha256": good_sha,
            "hotfix_size": len(good_zip),
        }

        # 2) 镜像 1 返回 HTML 垃圾，镜像 2 返回正常 JSON → 自动回退成功
        def fake_fetch_manifest(url, *, timeout, max_bytes):
            if "gh-proxy.org" in url:
                return b"<html>blocked</html>"
            return json.dumps(manifest).encode("utf-8")

        got, used = fetch_manifest("https://example.com/manifest.json", fetcher=fake_fetch_manifest)
        self.assertEqual(got["version"], "2.1.1")
        self.assertEqual(used, "ghproxy.net")

        # 3) SHA256 篡改必须拒绝
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runtime").mkdir()
            (root / "runtime" / "main.py").write_text("old v2.1.0", encoding="utf-8")

            bad_manifest = dict(manifest, hotfix_sha256="0" * 64)
            with self.assertRaisesRegex(RuntimeError, "校验失败|下载或校验失败"):
                download_and_stage_hotfix(
                    root, bad_manifest,
                    fetcher=lambda u, *, timeout, max_bytes: good_zip,
                    allow_nonfrozen=True,
                )

            # 4) Zip Slip 路径穿越必须拒绝
            evil_buf = io.BytesIO()
            with zipfile.ZipFile(evil_buf, "w") as zf:
                zf.writestr("../pwned.txt", "bad")
            evil_bytes = evil_buf.getvalue()
            evil_manifest = dict(manifest, hotfix_sha256=hashlib.sha256(evil_bytes).hexdigest())
            with self.assertRaisesRegex(ValueError, "越界"):
                download_and_stage_hotfix(
                    root, evil_manifest,
                    fetcher=lambda u, *, timeout, max_bytes: evil_bytes,
                    allow_nonfrozen=True,
                )

            # 5) 正常下载暂存 + launcher_entry 原子切换 + 崩溃自动回滚全流程
            res = download_and_stage_hotfix(
                root, manifest,
                fetcher=lambda u, *, timeout, max_bytes: good_zip,
                allow_nonfrozen=True,
            )
            self.assertTrue(res["ready_to_restart"])
            self.assertTrue((root / "local" / "pending_runtime" / "main.py").is_file())

            swapped = launcher_entry.apply_pending_runtime(root)
            self.assertTrue(swapped)
            self.assertIn("new v2.1.1", (root / "runtime" / "main.py").read_text(encoding="utf-8"))
            self.assertIn("old v2.1.0", (root / "local" / "backup_runtime" / "main.py").read_text(encoding="utf-8"))
            self.assertTrue((root / "local" / "tmp" / "hotfix_trial.json").is_file())

            rolled = launcher_entry.rollback_runtime(root, "模拟新代码启动报错")
            self.assertTrue(rolled)
            self.assertIn("old v2.1.0", (root / "runtime" / "main.py").read_text(encoding="utf-8"))
            self.assertFalse((root / "local" / "tmp" / "hotfix_trial.json").is_file())


class V214FeedbackFixesTests(unittest.TestCase):
    def test_skip_free_check_allows_refresh_when_enabled_and_blocks_when_gray(self):
        from dataclasses import replace as dc_replace
        from app.strategies import evaluate_preflight

        clk = VirtualClock()
        s0 = dc_replace(frame(cards=("远牙", "阿米娅", "空弦", "银灰", "卡达", "山")), free=0.0, enabled=True)
        shop = ToyShop(clk, clk.sleep, initial=s0)
        cfg_skip = settings({
            "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}],
            "slots": [7, 8, 9, 10],
            "skip_free_check": True,
            "refresh_mode": "key",
        })
        ctl = Controller(shop, shop, shop, cfg_skip, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl.run("refresh")
        self.assertEqual([e[1] for e in shop.trace], ["D"])

        # 按钮已变灰 (enabled=False) 时哪怕开了跳过 FREE 也依然安全停机
        shop_gray = ToyShop(clk, clk.sleep, initial=dc_replace(s0, enabled=False))
        ctl_gray = Controller(shop_gray, shop_gray, shop_gray, cfg_skip, clock=clk, sleep=clk.sleep, mode="模拟")
        with self.assertRaises(Exception):
            ctl_gray.run("refresh")

        # 预检在开启跳过 FREE 时给温和 warn 而非红错拦截
        checks = evaluate_preflight("gold_99", {"stable": True, "shop_level": 5, "free": False, "money": 30, "synergies": {}}, cfg_skip, {})
        self.assertFalse(any(c["level"] == "error" for c in checks))

    def test_wide_free_capsule_and_x1_fallback_even_when_tight_box_empty(self):
        img = _make_16x9_shop_image()
        # 把原始紧框 FREE 区域清空，把亮色胶囊移到右侧 x1 区间模拟偏移/皮肤差异
        h, w = img.shape[:2]
        x1, y1 = native((w, h), 1536, 632)
        x2, y2 = native((w, h), 1595, 655)
        img[y1:y2, x1:x2] = 0
        wx1, wy1 = native((w, h), 1598, 630)
        wx2, wy2 = native((w, h), 1632, 654)
        img[wy1:wy2, wx1:wx2] = (40, 235, 190)

        fake_reader = Mock()
        fake_reader.names.side_effect = lambda crops: ["甲", "乙", "丙", "丁", "戊", "己"][:len(crops)]
        fake_reader.batch.side_effect = lambda crops: [
            ("x1", 0.94) if c.shape[1] > c.shape[0] else ("3", 0.99) for c in crops
        ]
        with patch("vision.reader", return_value=fake_reader):
            v = Vision(None)
            sc = v.scan(img)
            self.assertGreaterEqual(sc.free, 0.90)
            # 宽框模板已缓存，随后 fast=True 同样 0.2ms 命中！
            fake_reader.batch.reset_mock()
            sc_fast = v.scan(img, fast=True)
            self.assertGreaterEqual(sc_fast.free, 0.90)
            fake_reader.batch.assert_not_called()

    def test_card_price_fallback_and_high_money_unpriced_buy(self):
        from app.rules import Ledger
        # 1) 卡价紧框漏读 -> 宽框/二值化复读成功
        img = _make_16x9_shop_image()
        calls = []
        fake_reader = Mock()
        fake_reader.names.side_effect = lambda crops: ["甲", "乙", "丙", "丁", "戊", "己"][:len(crops)]
        def batch_price_retry(crops):
            calls.append(len(crops))
            # 首次紧框返回空，补读宽框返回 "5"
            if len(crops) == 1 and crops[0].shape[:2] == (23, 59):
                return [("FREE", 0.99)]
            if len(calls) == 2:
                return [("", 0.0)] * len(crops)
            return [("5", 0.91)] * len(crops)
        fake_reader.batch.side_effect = batch_price_retry
        with patch("vision.reader", return_value=fake_reader):
            sc = Vision(None).scan(img, targets=("甲",))
            self.assertEqual(sc.prices[0], 5)

        # 2) 余额 72 金（>=15 金远超单卡最高价 6 金）时，即便卡价被光晕完全遮挡为 None 也能安全买入不死卡！
        cfg_bal = settings({"targets": [{"name": "锏", "enabled": True, "action": STACK}], "slots": [7, 8, 9, 10], "balance": True, "low": 10, "high": 50})
        book = Ledger(cfg_bal)
        s_rich = frame(cards=("锏", "甲", "乙", "丙", "丁", "戊"), money=72, prices=(None, 2, 2, 2, 2, 2))
        self.assertEqual(book.candidates(s_rich), 0)

    def test_bench_slot_offsets_and_16x10_hint_and_top_mapping(self):
        from vision.geometry import (aspect_hint, bench_coords, get_bench_slot_offsets,
                                     native_top, set_bench_slot_offsets)
        self.addCleanup(clear_detected_viewports)
        self.addCleanup(lambda: set_bench_slot_offsets(None))

        cfg_off = settings({"bench_slot_dx": [0, 0, 0, 0, 14, -12, 0, 18, 0, 0]})
        self.assertEqual(cfg_off["bench_slot_dx"], [0, 0, 0, 0, 14, -12, 0, 18, 0, 0])
        base_pts = [point((1920, 1080), "bench", i) for i in range(10)]
        set_bench_slot_offsets(cfg_off["bench_slot_dx"])
        self.assertEqual(get_bench_slot_offsets()[4], 14)
        self.assertEqual(bench_coords()[4] - bench_coords()[0], (735 + 14) - 310)
        # 5/6/8 号格独立偏移，其余格纹丝不动
        self.assertEqual(point((1920, 1080), "bench", 0), base_pts[0])
        self.assertGreater(point((1920, 1080), "bench", 4)[0], base_pts[4][0] + 10)
        self.assertLess(point((1920, 1080), "bench", 5)[0], base_pts[5][0] - 8)
        self.assertGreater(point((1920, 1080), "bench", 7)[0], base_pts[7][0] + 15)

        # 16:10 提示与顶部盟约锚定
        self.assertIn("2560×1440", aspect_hint((2560, 1600)))
        self.assertEqual(aspect_hint((1920, 1080)), "")
        full_16x10 = np.full((1600, 2560, 3), (60, 80, 100), np.uint8)
        detect_active_viewport(full_16x10)
        _, top_y = native_top((2560, 1600), 532, 123)
        _, board_y = native_board((2560, 1600), 532, 123)
        self.assertLess(top_y, board_y - 100)  # 顶部条贴近屏幕 y=0，不被 160px 贴底偏移推下去

    def test_probe_band_clamped_with_shifted_shop_cal_and_startup_full_fallback(self):
        from vision import probe
        self.addCleanup(lambda: set_shop_calibration(None))
        # 故意把卡名 Y 往下偏移超出底边，probe.band 必须严格夹在 [0, w]×[0, h] 内不抛越界！
        set_shop_calibration({"w": 1920, "h": 1080, "x1": 470, "y1": 1045, "x6": 1560, "y6": 1045})
        x1, y1, x2, y2 = probe.band((1920, 1080))
        self.assertTrue(0 <= x1 < x2 <= 1920 and 0 <= y1 < y2 <= 1080)

        # 启动窄带失败但全图成功时自动降级为全图安全模式无缝完成
        clk = VirtualClock()
        shop = ToyShop(clk, clk.sleep, initial=frame(cards=("远牙", "阿米娅", "空弦", "银灰", "卡达", "山")))
        orig_scan = shop.scan
        def narrow_fails_full_ok(img, fast=False, full=False, **kw):
            if kw.get("origin", (0, 0)) != (0, 0):
                return frame(kind="unknown", aligned=False, enabled=False)
            return orig_scan(img, fast=fast, **kw)
        shop.scan = narrow_fails_full_ok
        shop.shop_collapsed = lambda img: False
        shop.shop_toggle = lambda sz: (1565, 933)
        cfg_t = settings({"targets": [{"name": "逻各斯", "enabled": True, "action": SELL}], "slots": [7, 8, 9, 10], "turbo": True, "refresh_mode": "key"})
        ctl = Controller(shop, shop, shop, cfg_t, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl.run("refresh")
        self.assertIsNone(ctl.band)
        self.assertEqual([e[1] for e in shop.trace], ["D"])


class V215FinalCleanupTests(unittest.TestCase):
    def test_single_char_w_and_shu_recognition_and_read_slot_contrast(self):
        from vision.recognition import Reader
        model = Reader.__new__(Reader)
        # 1) 小写 w / 超窄单字母 W 在 36% 极窄框上被准确归一为 W
        white_narrow = np.full((46, 186, 3), 235, np.uint8)
        white_narrow[10:36, 8:28] = 25
        seq_w = iter([[("w", 0.78)], [("w", 0.80)], [("w", 0.82)], [("w", 0.90)]])
        model.batch = lambda crops: next(seq_w)
        self.assertEqual(model.names([white_narrow]), ["W"])

        # 2) 单字「黍」在 55% 框提分（0.82 -> 0.89）直接放行，不再被 len>=2 误杀
        seq_shu = iter([[("黍", 0.82)], [("黍", 0.83)], [("黍", 0.89)]])
        model.batch = lambda crops: next(seq_shu)
        self.assertEqual(model.names([white_narrow]), ["黍"])

        # 3) read_slot 原图漏读但对比度增强命中（与 Vision.scan 一致）时不再连续三次买前复核失败
        img = _make_16x9_shop_image()
        calls = {"n": 0}
        def fake_names(crops):
            calls["n"] += 1
            return ["黍"] if calls["n"] == 3 else [""]
        model.names = fake_names
        self.assertEqual(model.read_slot(img, 0), "黍")
        self.assertEqual(calls["n"], 3)

    def test_verify_card_allows_high_gold_unpriced_and_retries_low_gold_price(self):
        clk = VirtualClock()
        s_rich = frame(cards=("诗怀雅", "甲", "乙", "丙", "丁", "戊"), money=72, prices=(None, 2, 2, 2, 2, 2))
        shop = ToyShop(clk, clk.sleep, initial=s_rich)
        cfg_rich = settings({"targets": [{"name": "诗怀雅", "enabled": True, "action": SELL}], "slots": [7, 8, 9, 10], "balance": True, "low": 10, "high": 50})
        ctl = Controller(shop, shop, shop, cfg_rich, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl.size = (1680, 1004)
        self.assertTrue(ctl.verify_card(s_rich, 0))

        # 低余额（8 金）且 s.prices[0] 漏读时，单槽补读返回 3 金可放行；若仍读不出则照常红线拦截
        s_low = frame(cards=("诗怀雅", "甲", "乙", "丙", "丁", "戊"), money=8, prices=(None, 2, 2, 2, 2, 2))
        shop_low = ToyShop(clk, clk.sleep, initial=s_low)
        shop_low.read_price = lambda img, slot: 3
        ctl_low = Controller(shop_low, shop_low, shop_low, cfg_rich, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl_low.size = (1680, 1004)
        self.assertTrue(ctl_low.verify_card(s_low, 0))

        shop_low.read_price = lambda img, slot: None
        with self.assertRaisesRegex(Exception, "卡价"):
            ctl_low.verify_card(s_low, 0)

    def test_choice_detection_tolerant_gray_and_two_of_three_zeros(self):
        from tests.test_vision import picture
        from vision.features import gray_button
        # 1) 深色/略偏冷灰按钮（如乌萨斯皮肤三选一）应判为灰化按钮
        tinted_gray = np.full((33, 105, 3), (62, 54, 48), np.uint8)
        tinted_gray[:, ::3] = (92, 84, 78)
        self.assertTrue(gray_button(tinted_gray))

        # 2) 三选一 3 张卡里即便有 1 张 0 费圈被抗锯齿抹糊，单槽 OCR 确认其确为 "0" 即可识别为 choice（而非 0 数字仍严格拒绝）
        img = picture(choice=True)
        x3 = CARD[3]
        img[745:785, x3 + 22:x3 + 65] = 0
        mr = Mock()
        mr.names.side_effect = lambda crops: ["锏", "史尔特尔", "玛恩纳"][:len(crops)]
        mr.batch.side_effect = lambda crops: [("0", 0.96)] * len(crops)
        with patch("vision.reader", return_value=mr):
            sc = Vision(None).scan(img)
            self.assertEqual(sc.kind, "choice")
            self.assertEqual(sc.prices, (None, None, None, 0, 0, 0))
        mr.batch.side_effect = lambda crops: [("3", 0.99)] * len(crops)
        with patch("vision.reader", return_value=mr):
            sc_bad = Vision(None).scan(img)
            self.assertEqual(sc_bad.kind, "unknown")

    def test_dual_monitor_mixed_dpi_cursor_retry_and_border_overhang(self):
        import platform_win.native as native
        api = native.WinAPI.__new__(native.WinAPI)
        # 模拟异 DPI 跨屏：第 1 次 SetCursorPos 被系统映射偏了 180px，第 2 次落到目标 ±1px 精度内
        cur_pos = [0, 0]
        moves = []
        def fake_cursor(x, y):
            moves.append((x, y))
            if len(moves) == 1:
                cur_pos[0], cur_pos[1] = x - 180, y + 60
            else:
                cur_pos[0], cur_pos[1] = x + 1, y - 1
            return 1
        def fake_get_cursor(pt_ptr):
            pt_ptr._obj.x, pt_ptr._obj.y = cur_pos[0], cur_pos[1]
            return 1
        api.cursor = fake_cursor
        api.get_cursor = fake_get_cursor
        api.move(-960, 540)
        self.assertEqual(len(moves), 2)

        # 真实人工拉走鼠标（偏移 40px）依然严格拦截
        cur_pos[0] = -920
        with self.assertRaisesRegex(native.WindowStopped, "鼠标位置"):
            api.confirm_cursor(-960, 540)

        # 副屏无边框窗口边缘探出 1px（x=-1）时，四角内缩 2px 校验不再误报“未完整在屏幕内”
        api.foreground = lambda: 1
        api.iconic = lambda h: False
        api.visible = lambda h: True
        api.last_title = lambda h, b, n: setattr(b, "value", "明日方舟")
        api.class_name = lambda h, b, n: setattr(b, "value", "UnityWndClass")
        api.pid = lambda h, p: (setattr(p._obj, "value", 42), 1)[1]
        def fake_bounds(h, r):
            r._obj.right, r._obj.bottom = 1920, 1080
            return 1
        def fake_screen(h, p):
            p._obj.x, p._obj.y = -1, 0
            return 1
        api.bounds = fake_bounds
        api.screen = fake_screen
        api.monitor = lambda pt, fl: 1 if 0 <= pt.x < 1920 and 0 <= pt.y < 1080 else 0
        api._uncovered = lambda *a: None
        api.confirm_target = lambda *a: None
        cli = api.inspect()
        self.assertEqual((cli.left, cli.width, cli.height), (-1, 1920, 1080))


class V216FinalPolishTests(unittest.TestCase):
    def test_native_left_fixes_wide_windowed_detail_and_preserves_16x9(self):
        from vision.geometry import native_board, native_left
        # 标准 16:9 下 native_left 与 native_board 1 像素不差（零回退）
        self.assertEqual(native_left((1920, 1080), 12, 273), native_board((1920, 1080), 12, 273))
        self.assertEqual(native_left((2560, 1440), 72, 315), native_board((2560, 1440), 72, 315))
        # 带标题栏最大化窗口 1918×1009（ratio=1.901 > 1.79）下贴窗口最左边缘，不再被居中 ox 切掉前 60px！
        lx, ly = native_left((1918, 1009), 12, 273)
        bx, by = native_board((1918, 1009), 12, 273)
        self.assertEqual(ly, by)
        self.assertLess(lx, 20)
        self.assertGreater(bx - lx, 45)

    def test_dark_skin_otsu_retry_recovers_rare_name_qingzhi(self):
        from tests.test_vision import picture
        img = picture()
        # 构造深底亮字名条（触发 dark skin 分支）
        for x in CARD:
            img[928:976, x - 60:x + 80] = 32
            img[942:964, x - 40:x + 10:3] = 225
        calls = {"n": 0}
        mr = Mock()
        def fake_names(crops):
            calls["n"] += 1
            if calls["n"] == 1:
                return ["紧急调遣券", "", "极光", "波登可", "斯卡蒂", "缪尔赛思"]
            # 前几次原图/提对比都漏读「青枳」，最后一次 Otsu 反色二值化成功读出「青枳」
            if calls["n"] <= 4:
                return [""] * len(crops)
            return ["青枳"] * len(crops)
        mr.names.side_effect = fake_names
        mr.batch.side_effect = lambda crops: [("FREE", 0.99)] if len(crops) == 1 and crops[0].shape[:2] == (23, 59) else [("3", 0.99)] * len(crops)
        with patch("vision.reader", return_value=mr):
            sc = Vision(None).scan(img)
            self.assertEqual(sc.kind, "shop")
            self.assertEqual(sc.cards[1], "青枳")

    def test_custom_refresh_and_sell_hotkeys_end_to_end(self):
        from threading import Event
        import platform_win as pc
        from tests.test_win_input import FakeDesktop

        cfg = settings({"refresh_key": "r", "sell_key": "z", "refresh_mode": "key", "slots": [7, 8, 9, 10],
                        "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        self.assertEqual((cfg["refresh_key"], cfg["sell_key"]), ("R", "Z"))
        with self.assertRaises(ValueError):
            settings({"refresh_key": "R", "sell_key": "R"})
        with self.assertRaises(ValueError):
            settings({"refresh_key": "F8"})

        api = FakeDesktop()
        win = pc.GameWindow(Event(), _api=api, refresh_key="R", sell_key="Z")
        self.addCleanup(win.close)
        # 未绑定的 D / X 必须拒绝，绑定的 R / Z 正常发送，且 Z 依然严格要求先单击选中目标！
        with self.assertRaises(ValueError):
            win.key("D")
        with self.assertRaises(ValueError):
            win.key("X")
        win.key("R")
        win.click(632, 611)
        win.key("Z")
        with self.assertRaises(pc.WindowStopped):
            win.key("Z")
        self.assertEqual(api.events, [(ord("R"), True), (ord("R"), False), (1, True), (1, False), (ord("Z"), True), (ord("Z"), False)])

        # Controller 在刷新时实际发送自定义按键 R
        clk = VirtualClock()
        shop = ToyShop(clk, clk.sleep, initial=frame(cards=("远牙", "阿米娅", "空弦", "银灰", "卡达", "山")))
        sent_keys = []
        orig_key = shop.key
        def proxy_key(k, ms=32):
            sent_keys.append(k)
            return orig_key("D" if k == "R" else k, ms)
        shop.key = proxy_key
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl.run("refresh")
        self.assertEqual(sent_keys, ["R"])


class CodexAuditFixesTests(unittest.TestCase):
    """覆盖 Codex 深度审查实锤修复（P0/P1/P2/稳定性加固）的专项回归测试。"""

    def test_p0_01_audit_board_accepts_vision_package_on_occluded_gear_retry(self):
        from app.scanner import audit_board
        self.assertEqual((vision.WIDTH, vision.HEIGHT), (1680, 1004))

        s_shop = frame(occupied=[], gear=(1, 0, 0, 0, 0))
        gear_pos = vision.point((1920, 1080), "gear", 0)
        clicks = []
        state = {"detail": "", "collapsed": False}

        class FakeWin:
            def size(self):
                return (1920, 1080)

            def grab(self, rect=None):
                return np.zeros((1080, 1920, 3), dtype=np.uint8)

            def click(self, x, y, count=1):
                clicks.append((x, y))
                if (x, y) == gear_pos:
                    state["detail"] = "银灰"
                    state["collapsed"] = True
                elif x == gear_pos[0] and y < gear_pos[1]:
                    state["detail"] = "谢拉格不融冰"
                    state["collapsed"] = True
                else:
                    state["detail"] = ""
                    state["collapsed"] = False

            def park(self):
                pass

            def check(self):
                pass

            def release_all(self):
                pass

        class FakeVis:
            bench_dx = 0
            gear_dx = 0

            def scan(self, img, **kw):
                return s_shop

            def detail(self, img):
                return state["detail"]

            def shop_collapsed(self, img):
                return state["collapsed"]

            def elite_hints(self, img):
                return ("normal",) * 10

            def detail_is_elite(self, img):
                return False

        clk = VirtualClock()
        # 故意把顶层 vision 包传给 geom 参数（复现旧版 audit_board 读取 geom.HEIGHT 崩溃路径）
        res = audit_board(
            FakeWin(), FakeVis(), vision,
            operators=["银灰"], items=["谢拉格不融冰"],
            clock=clk, sleep=clk.sleep,
        )
        self.assertEqual(res["gear"][0], "谢拉格不融冰")
        self.assertTrue(any(x == gear_pos[0] and y < gear_pos[1] for x, y in clicks))

    def test_p0_02_sale_aborts_without_x_on_wrong_detail_or_unopened_panel(self):
        from app.rules import Pause

        # 1) 点开备战格后详情名与预期待卖干员不符：立即 fatal 熔断，绝不按 X
        clk = VirtualClock()
        cfg = settings({"slots": [10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        s0 = frame(cards=("逻各斯", "阿米娅", "空弦", "银灰", "卡达", "山"))
        shop = ToyShop(clk, clk.sleep, initial=s0)
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        s1 = ctl.buy(shop.s, 0)
        shop.detail = lambda pic: "银灰"
        with self.assertRaises(Pause) as ctx:
            ctl.sale(s1, 10)
        self.assertTrue(getattr(ctx.exception, "fatal", False))
        self.assertIn("防误卖", str(ctx.exception))
        self.assertFalse(any(e[1] == "X" for e in shop.trace))

        # 2) 实机模式下点击备战格超时仍未见详情（无论商店是否收起）：绝不盲按 X
        for collapsed_flag in (False, True):
            clk2 = VirtualClock()
            shop2 = ToyShop(clk2, clk2.sleep, initial=s0)
            ctl2 = Controller(shop2, shop2, shop2, cfg, clock=clk2, sleep=clk2.sleep, mode="模拟")
            s2 = ctl2.buy(shop2.s, 0)
            shop2.shop_collapsed = lambda pic, f=collapsed_flag: f
            shop2.detail = lambda pic: ""
            with self.assertRaises(Pause) as ctx2:
                ctl2.sale(s2, 10)
            self.assertIn("防误卖", str(ctx2.exception))
            self.assertFalse(any(e[1] == "X" for e in shop2.trace))
        # 3) 实机模式下点击后仅单帧残影匹配（未连续两帧稳定确认）：同样拒绝按 X
        clk3 = VirtualClock()
        shop3 = ToyShop(clk3, clk3.sleep, initial=s0)
        ctl3 = Controller(shop3, shop3, shop3, cfg, clock=clk3, sleep=clk3.sleep, mode="模拟")
        s3 = ctl3.buy(shop3.s, 0)
        shop3.shop_collapsed = lambda pic: True
        seq = iter(["", "逻各斯", ""])
        shop3.detail = lambda pic: next(seq, "")
        with self.assertRaises(Pause) as ctx3:
            ctl3.sale(s3, 10)
        self.assertIn("防误卖", str(ctx3.exception))
        self.assertFalse(any(e[1] == "X" for e in shop3.trace))

    def test_p0_03_preview_never_clears_locks_on_unaligned_or_uncertain_bench(self):
        from dataclasses import replace
        from app.service import Service
        import platform_win

        fake_img = np.zeros((100, 168, 3), dtype=np.uint8)
        # 场景 A：aligned=False 但卡面不空（旧版靠 cards_settled 会误清锁！）
        unaligned_scene = replace(frame(occupied=[]), aligned=False)
        # 场景 B：aligned=True 但备战区含 -1 未认清（必须保守不动锁）
        uncertain_scene = replace(frame(occupied=[]), aligned=True, bench=(0, 0, 0, 0, 0, -1, 0, 0, 0, 0))
        for bad_scene in (unaligned_scene, uncertain_scene):
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                opts = settings({"slots": [8, 9, 10], "locks": {"7": "阿米娅"}, "initial": {"9": "锏"}})
                svc = Service(opts)
                svc._vision = type("V", (), {"scan": lambda self, img, balance=True: bad_scene})()
                with patch.object(platform_win, "grab_game_window", return_value=fake_img), \
                     patch("vision.recognition.reader", return_value=None), \
                     patch("app.service.LOCAL", root / "local"), \
                     patch("app.service.DIAG", root / "diag"), \
                     patch("app.service.write_image"):
                    svc._work("preview", svc.cfg, {})
                self.assertEqual(svc.cfg["locks"], {"7": "阿米娅"})
                self.assertEqual(svc.cfg["initial"], {"9": "锏"})

    def test_p1_01_buy_with_last_gold_disabled_refresh_still_settles_and_sells(self):
        from dataclasses import replace

        clk = VirtualClock()
        cfg = settings({"slots": [10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        s0 = frame(cards=("逻各斯", "阿米娅", "空弦", "银灰", "卡达", "山"), money=3)
        shop = ToyShop(clk, clk.sleep, initial=s0)
        orig_scan = shop.scan

        # 模拟买完最后 3 金后余额归 0 导致刷新按钮变灰（enabled=False），卖出后恢复 enabled=True
        def scan_zero_gold(pic, **kw):
            sc = orig_scan(pic, **kw)
            if sc.kind == "shop" and sc.bench[9] == 1:
                return replace(sc, enabled=False, money=0)
            return sc

        shop.scan = scan_zero_gold
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        after_buy = ctl.buy(shop.s, 0)
        self.assertFalse(after_buy.enabled)
        self.assertIn(10, ctl.book.pending)
        # 紧接着下一步即使刷新键暂灰，仍应顺利卖出回款恢复商店
        after_sell = ctl._step(after_buy)
        self.assertTrue(after_sell.enabled)
        self.assertEqual(ctl.book.pending, {})

    def test_p1_02_cold_start_16x10_full_frame_detects_viewport_in_normalize(self):
        clear_detected_viewports()
        self.addCleanup(clear_detected_viewports)
        img_16x9 = _make_16x9_shop_image()
        canvas = np.zeros((1200, 1920, 3), dtype=np.uint8)
        canvas[60:1140, 0:1920] = img_16x9

        mr = Mock()
        mr.names.return_value = ["阿米娅", "银灰", "能天使", "山", "铃兰", "逻各斯"]
        mr.batch.side_effect = (
            lambda crops: [("FREE", 0.99)] if len(crops) == 1 and crops[0].shape[:2] == (23, 59)
            else [("3", 0.99)] * len(crops)
        )
        with patch("vision.reader", return_value=mr):
            sc = Vision(None).scan(canvas)
        self.assertEqual(active_viewport((1920, 1200)), (0, 60, 1920, 1080))
        self.assertEqual(sc.kind, "shop")

    def test_p1_04_bench_drag_applies_per_slot_offset_even_when_dx_zero(self):
        from app.service import Service
        from vision.geometry import set_bench_slot_offsets
        set_bench_slot_offsets([0] * 10)
        self.addCleanup(set_bench_slot_offsets, [0] * 10)
        base_x, base_y = point((1920, 1080), "bench_drag", 4, dx=0)
        set_bench_slot_offsets([0, 0, 0, 0, 24, 0, 0, 0, 0, 0])
        shifted_x, shifted_y = point((1920, 1080), "bench_drag", 4, dx=0)
        self.assertEqual(shifted_y, base_y)
        self.assertGreater(shifted_x - base_x, 20)
        # 复核 Service.set_bench_slot_offsets 保存后必须立即同步几何偏移（不留滞后状态）
        set_bench_slot_offsets([0] * 10)
        with TemporaryDirectory() as tmp:
            with patch("app.service.LOCAL", Path(tmp) / "local"):
                svc = Service(settings())
                svc.set_bench_slot_offsets([0, 0, 0, 0, 24, 0, 0, 0, 0, 0])
                after_save_x, _ = point((1920, 1080), "bench_drag", 4, dx=0)
                self.assertGreater(after_save_x - base_x, 20)

    def test_p1_08_detail_is_elite_preserves_none_and_controller_falls_back_to_hints(self):
        img = np.zeros((1004, 1680, 3), dtype=np.uint8)
        mr = Mock()
        mr.batch.return_value = [("", 0.0)]
        with patch("vision.reader", return_value=mr), \
             patch("vision.detail_has_e2_emblem", return_value=True):
            self.assertIsNone(Vision(None).detail_is_elite(img))

        # Controller.discover 必须保留 None（绝不 bool(None) -> False），让 _reconcile_startup 回退到 elite_hints 锁格保护！
        clk = VirtualClock()
        cfg = settings({"slots": [9, 10], "targets": [{"name": "锏", "enabled": True, "action": STACK}]})
        s0 = frame(occupied=[9])
        shop = ToyShop(clk, clk.sleep, initial=s0)
        shop.taken = {9: "锏"}
        shop.detail_is_elite = lambda pic: None
        shop.elite_hints = lambda pic: tuple("elite" if i == 8 else "normal" for i in range(10))
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl._reconcile_startup(shop.s)
        self.assertEqual(ctl.book.locked.get(9), "锏")
        self.assertNotIn(9, ctl.book.allowed)

    def test_p1_09_reader_read_slot_dark_skin_otsu_retry(self):
        from vision.recognition import Reader

        img = np.zeros((1004, 1680, 3), dtype=np.uint8)
        x = CARD[1]
        img[928:976, x - 60:x + 80] = 30
        img[942:964, x - 40:x + 12:3] = 230
        r = object.__new__(Reader)
        calls = {"n": 0}

        def fake_names(crops):
            calls["n"] += 1
            if calls["n"] <= 3:
                return [""] * len(crops)
            return ["青枳"] * len(crops)

        r.names = fake_names
        self.assertEqual(r.read_slot(img, 1), "青枳")

    def test_p1_12_gear_changed_detects_red_green_badge_diff_with_same_blue(self):
        from types import SimpleNamespace
        from vision.features import gear_changed

        badge_a = np.full((12, 12, 3), (40, 20, 220), dtype=np.uint8)
        badge_b = np.full((12, 12, 3), (40, 220, 20), dtype=np.uint8)
        same_icon = np.full((24, 24), 120, dtype=np.uint8)
        sig_a = SimpleNamespace(gear_icons=(same_icon,) * 5, gear_badges=(badge_a,) * 5)
        sig_b = SimpleNamespace(gear_icons=(same_icon,) * 5, gear_badges=(badge_b,) * 5)
        sa = frame(gear=("谢拉格不融冰",) * 5, signature=sig_a)
        sb = frame(gear=("谢拉格不融冰",) * 5, signature=sig_b)
        self.assertTrue(gear_changed(sa, sb, 0))
        # 同时验证纯蓝色通道变化（ΔB=45, ΔG=0, ΔR=0）不会被三通道平均稀释漏检！
        badge_blue_a = np.full((12, 12, 3), (40, 20, 20), dtype=np.uint8)
        badge_blue_b = np.full((12, 12, 3), (85, 20, 20), dtype=np.uint8)
        sba = frame(gear=("谢拉格不融冰",) * 5, signature=SimpleNamespace(gear_icons=(same_icon,) * 5, gear_badges=(badge_blue_a,) * 5))
        sbb = frame(gear=("谢拉格不融冰",) * 5, signature=SimpleNamespace(gear_icons=(same_icon,) * 5, gear_badges=(badge_blue_b,) * 5))
        self.assertTrue(gear_changed(sba, sbb, 0))

    def test_p1_13_purchase_gear_card_stops_after_three_mismatches(self):
        from app.rules import Pause

        clk = VirtualClock()
        cfg = settings({"slots": [10], "keep": {"谢拉格不融冰": 1}, "buy_gear_enabled": True, "buy_keep": ["谢拉格不融冰"]})
        s0 = frame(cards=("谢拉格不融冰", "阿米娅", "空弦", "银灰", "卡达", "山"))
        shop = ToyShop(clk, clk.sleep, initial=s0)
        shop.read_slot = lambda img, slot: "别的装备"
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟", items=["谢拉格不融冰"])
        for _ in range(2):
            after, fb = ctl._purchase_gear_card(
                shop.s, 0, "谢拉格不融冰",
                mismatch_msg="mismatch",
                expect_fn=lambda a: True,
            )
            self.assertIsNone(after)
            self.assertIsNotNone(fb)
        with self.assertRaises(Pause) as ctx:
            ctl._purchase_gear_card(
                shop.s, 0, "谢拉格不融冰",
                mismatch_msg="mismatch",
                expect_fn=lambda a: True,
            )
        self.assertIn("连续三次买前复核装备", str(ctx.exception))
        self.assertFalse(ctl._is_fatal_pause(ctx.exception))
        self.assertFalse(shop.trace)
        self.assertTrue(ctl.normal(ctl._self_heal(ctx.exception, s0)))

    def test_p1_14_and_3_1_web_api_rejects_config_and_calibration_while_busy(self):
        import urllib.error
        from tests.test_web_ui import FakeService

        svc = FakeService(offline=True)
        svc._busy = True
        svc.is_busy = lambda: svc._busy
        srv = WebAppServer(svc, svc.cfg, ["银灰"], ["谢拉格不融冰"])
        srv.start()
        self.addCleanup(srv.close)

        def post(path, payload):
            req = urllib.request.Request(
                f"{srv.url}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-Session-Token": srv.token,
                },
                method="POST",
            )
            return urllib.request.urlopen(req, timeout=3)

        for ep, body in (
            ("api/config", {"config": svc.cfg}),
            ("api/command", {"mode": "start", "config": svc.cfg}),
            ("api/command", {"mode": "apply_strategy", "strategy_id": "logos"}),
            ("api/calibrate/grab", {}),
            ("api/calibrate/test", {}),
            ("api/calibrate/apply", {"bench_dx": 10}),
        ):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                post(ep, body)
            self.assertEqual(ctx.exception.code, 409)

    def test_3_2_updater_zip_bomb_concurrency_and_apply_pending_rollback(self):
        from app.updater import MAX_HOTFIX_FILES, _safe_extract_zip

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) 文件数超限 Zip 炸弹
            many_zip = root / "many.zip"
            with zipfile.ZipFile(many_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for idx in range(MAX_HOTFIX_FILES + 5):
                    zf.writestr(f"f{idx}.txt", "x")
            with self.assertRaises(ValueError):
                _safe_extract_zip(many_zip, root / "out1")

            # 2) 解压总字节超限 Zip 炸弹
            big_zip = root / "big.zip"
            with zipfile.ZipFile(big_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("main.py", "print(1)\n")
                zf.writestr("app/version.py", "APP_VERSION='2.1.7'\n")
                zf.writestr("zeros.bin", b"\x00" * (65 * 1024 * 1024))
            with self.assertRaises(ValueError):
                _safe_extract_zip(big_zip, root / "out2")

            # 3) apply_sync 并发互斥锁拒绝第二次重入
            mgr = UpdateManager(root, offline=False, allow_nonfrozen=True)
            mgr._apply_lock.acquire()
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    mgr.apply_sync()
                self.assertIn("进行中", str(ctx.exception))
            finally:
                mgr._apply_lock.release()

            # 4) apply_pending_runtime 在写入 hotfix_trial.json 失败时也必须把旧版从 backup_runtime 恢复回 runtime
            (root / "runtime").mkdir()
            (root / "runtime" / "main.py").write_text("# old v216\n", encoding="utf-8")
            (root / "local" / "pending_runtime" / "app").mkdir(parents=True)
            (root / "local" / "pending_runtime" / "main.py").write_text("# new broken\n", encoding="utf-8")
            (root / "local" / "pending_runtime" / "app" / "version.py").write_text('APP_VERSION="2.1.7"\n', encoding="utf-8")
            (root / "local" / "pending_runtime" / ".hotfix_committed").write_text('{"to_version":"2.1.7"}\n', encoding="utf-8")
            orig_write_text = Path.write_text

            def fail_trial(self, *a, **kw):
                if self.name == "hotfix_trial.json":
                    raise OSError("disk full")
                return orig_write_text(self, *a, **kw)

            with patch.object(Path, "write_text", fail_trial):
                ok = launcher_entry.apply_pending_runtime(root)
            self.assertFalse(ok)
            self.assertEqual((root / "runtime" / "main.py").read_text(encoding="utf-8"), "# old v216\n")

            # 5) 若清理陈旧 backup_runtime 时即失败（当前 runtime 尚未动过），绝不能拿残缺旧备份覆盖当前正常版本！
            root2 = Path(tmp) / "r2"
            (root2 / "runtime").mkdir(parents=True)
            (root2 / "runtime" / "main.py").write_text("# current good\n", encoding="utf-8")
            (root2 / "local" / "backup_runtime").mkdir(parents=True)
            (root2 / "local" / "backup_runtime" / "main.py").write_text("# stale partial\n", encoding="utf-8")
            (root2 / "local" / "pending_runtime" / "app").mkdir(parents=True)
            (root2 / "local" / "pending_runtime" / "main.py").write_text("# pending new\n", encoding="utf-8")
            (root2 / "local" / "pending_runtime" / "app" / "version.py").write_text('APP_VERSION="2.1.7"\n', encoding="utf-8")
            (root2 / "local" / "pending_runtime" / ".hotfix_committed").write_text('{"to_version":"2.1.7"}\n', encoding="utf-8")
            with patch("launcher_entry.shutil.rmtree", side_effect=PermissionError("locked")):
                ok2 = launcher_entry.apply_pending_runtime(root2)
            self.assertFalse(ok2)
            self.assertEqual((root2 / "runtime" / "main.py").read_text(encoding="utf-8"), "# current good\n")

    def test_3_4_self_heal_branch2_late_readonly_buy_confirmation(self):
        from app.rules import Pause

        clk = VirtualClock()
        cfg = settings({"slots": [10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        s0 = frame(cards=("逻各斯", "阿米娅", "空弦", "银灰", "卡达", "山"))
        shop = ToyShop(clk, clk.sleep, initial=s0)
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")

        # 模拟双击买卡已生效落地，但 buy() 里的 settle() 提前超时抛 Pause
        orig_settle = ctl.settle
        timed_out = {"done": False}

        def timeout_once(*a, **kw):
            if not timed_out["done"] and ctl._pending_buy is not None:
                timed_out["done"] = True
                raise Pause("没能确认本轮换卡并停稳，已暂停。")
            return orig_settle(*a, **kw)

        ctl.settle = timeout_once
        ctl._stage = "买入干员"
        with self.assertRaises(Pause) as ctx:
            ctl.buy(shop.s, 0)
        # 模拟游戏延迟在超时后真正落地（ToyShop arrival_delay=0.245s）
        clk.sleep(0.30)
        card_clicks_before = sum(1 for e in shop.trace if e[1] == "click" and e[2] == "card")
        # 触发 _self_heal 分支 2：核实 10 号格确为「逻各斯」后才补记账本，绝不补点买卡！
        healed = ctl._self_heal(ctx.exception, s0)
        card_clicks_after = sum(1 for e in shop.trace if e[1] == "click" and e[2] == "card")
        self.assertEqual(card_clicks_before, card_clicks_after)
        self.assertIn(10, ctl.book.pending)
        self.assertEqual(ctl.book.pending[10][0], "逻各斯")
        self.assertFalse(ctl.review)
        self.assertEqual(healed.bench[9], 1)

        # 零金币场景：延迟落地后余额为 0 导致刷新键暂灰（enabled=False），discover(allow_disabled=True) 仍能核实身份并安全恢复！
        from dataclasses import replace as _dc_replace
        clk_z = VirtualClock()
        shop_z = ToyShop(clk_z, clk_z.sleep, initial=s0)
        orig_scan_z = shop_z.scan
        shop_z.scan = lambda pic, **kw: (_dc_replace(sc, enabled=False, money=0)
                                         if (sc := orig_scan_z(pic, **kw)).kind == "shop" and sc.bench[9] == 1
                                         else sc)
        ctl_z = Controller(shop_z, shop_z, shop_z, cfg, clock=clk_z, sleep=clk_z.sleep, mode="模拟")
        orig_settle_z = ctl_z.settle
        timed_z = {"done": False}
        def timeout_z(*a, **kw):
            if not timed_z["done"] and ctl_z._pending_buy is not None:
                timed_z["done"] = True
                raise Pause("没能确认本轮换卡并停稳，已暂停。")
            return orig_settle_z(*a, **kw)
        ctl_z.settle = timeout_z
        ctl_z._stage = "买入干员"
        with self.assertRaises(Pause) as ctx_z:
            ctl_z.buy(shop_z.s, 0)
        clk_z.sleep(0.30)
        healed_z = ctl_z._self_heal(ctx_z.exception, s0)
        self.assertFalse(healed_z.enabled)
        self.assertIn(10, ctl_z.book.pending)
        self.assertEqual(ctl_z.book.pending[10][0], "逻各斯")

        # 反例测试：若 10 号格实际落入的是其他干员「银灰」，延迟自愈必须拒绝认领与入待卖，防止后续误卖！
        clk_bad = VirtualClock()
        shop_bad = ToyShop(clk_bad, clk_bad.sleep, initial=s0)
        ctl_bad = Controller(shop_bad, shop_bad, shop_bad, cfg, clock=clk_bad, sleep=clk_bad.sleep, mode="模拟",
                             operators=("逻各斯", "银灰"))
        orig_settle_bad = ctl_bad.settle
        timed_bad = {"done": False}

        def timeout_bad(*a, **kw):
            if not timed_bad["done"] and ctl_bad._pending_buy is not None:
                timed_bad["done"] = True
                raise Pause("没能确认本轮换卡并停稳，已暂停。")
            return orig_settle_bad(*a, **kw)

        ctl_bad.settle = timeout_bad
        ctl_bad._stage = "买入干员"
        with self.assertRaises(Pause) as ctx_bad:
            ctl_bad.buy(shop_bad.s, 0)
        clk_bad.sleep(0.30)
        shop_bad.grab()
        shop_bad.taken[10] = "银灰"
        with self.assertRaises(Pause):
            ctl_bad._self_heal(ctx_bad.exception, s0)
        self.assertEqual(ctl_bad.book.pending, {})

    def test_choice_multi_slot_zero_ocr_fallback_and_upgrade_slot_at_base(self):
        from tests.test_vision import picture

        # 1) 模拟 1080p/暗色皮肤下三选一全部 3 张卡的 0 费标空心轮廓失效（实心色块），批量 OCR 均读出 '0' 应正常识别为 choice
        src = picture(choice=True)
        for i in (3, 4, 5):
            src[745:782, CARD[i] + 25:CARD[i] + 62] = 0
            cv.rectangle(src, (CARD[i] + 34, 754), (CARD[i] + 48, 774), (190, 200, 30), -1)  # 无内孔的实心块
        mr = Mock()
        mr.names.return_value = ["银灰", "能天使", "逻各斯"]
        mr.batch.side_effect = lambda crops: [("0", 0.95)] * len(crops)
        with patch("vision.reader", return_value=mr):
            sc = Vision(None).scan(src, fast=False)
            self.assertEqual(sc.kind, "choice")
            self.assertEqual(sc.prices, (None, None, None, 0, 0, 0))
            self.assertEqual(sc.cards[3:], ("银灰", "能天使", "逻各斯"))

        # 反例：若其中 1 张 OCR 读出 '3'（非 0），必须严格拒判为 unknown，绝不把普通灰化商店误认成免费三选一！
        mr_bad = Mock()
        mr_bad.names.return_value = ["银灰", "能天使", "逻各斯"]
        mr_bad.batch.side_effect = lambda crops: [("0", 0.95), ("3", 0.96), ("0", 0.95)][:len(crops)]
        with patch("vision.reader", return_value=mr_bad):
            sc_bad = Vision(None).scan(src, fast=False)
            self.assertEqual(sc_bad.kind, "unknown")

        # 2) 1~3 本三选一且 1 号槽升级按钮恰好满足 at_base=True：full 扫描通过升级按钮 OCR 放行并记住 _upgrade_slot，后续 fast 扫描(verify_card)也持续认出 choice！
        low_ch = picture(choice=True)
        x0 = CARD[0]
        low_ch[810:916, x0 - 60:x0 + 60] = 170
        low_ch[928:968, x0 - 60:x0 + 80] = 222
        low_ch[968:995, x0 - 60:x0 + 80] = 140
        low_ch[941:959, x0 - 50:x0 - 24:2] = 23
        low_ch[941:959, x0 - 20:x0 - 10] = 30
        mr_up = Mock()
        mr_up.names.return_value = ["银灰", "能天使", "逻各斯"]
        mr_up.batch.side_effect = lambda crops: [("升级", 0.96), ("", 0.0), ("LEVEL", 0.95)] if len(crops) == 3 else [("", 0.0)] * len(crops)
        with patch("vision.reader", return_value=mr_up):
            vis = Vision(None)
            sc_full = vis.scan(low_ch, fast=False)
            self.assertEqual(sc_full.kind, "choice")
            self.assertEqual(sc_full.prices, (None, None, None, 0, 0, 0))
            sc_fast = vis.scan(low_ch, fast=True)
            self.assertEqual(sc_fast.kind, "choice")
            self.assertTrue(sc_fast.aligned)

    def test_persistent_audit_focus_choice_keyerror_and_money_none_typeerror(self):
        from app.rules import Ledger, Pause
        # 1) 先选 999 叠层（含主目标「锏」），再切一键 99 金币（earn_mode='focus'）：三选一/二选一绝不报 KeyError('锏')！
        base = settings({"slots": [6, 7, 8, 9, 10], "targets": [{"name": "锏", "enabled": True, "action": STACK}]})
        cfg_99 = build_strategy_config(base, "gold_99", {})
        self.assertEqual(cfg_99["earn_mode"], "focus")
        bk = Ledger(cfg_99)
        ch3 = frame(cards=("", "", "", "银灰", "逻各斯", "山"), choice=True, occupied=[10])
        pick3 = bk.candidates(ch3, choice=True)
        self.assertEqual(pick3, 4)
        ch2 = frame(cards=("", "", "", "", "银灰", "山"), choice=True, prices=(None, None, None, None, 0, 0), occupied=[10])
        pick2 = bk.candidates(ch2, choice=True)
        self.assertIn(pick2, (4, 5))

        # 2) balance=False 但开了 stop_money / auto_upgrade_6 / beacon_enabled，余额偶发漏读(None)时应抛可控 Pause 而非 TypeError 崩溃！
        for extra in (
            {"stop_money": 99},
            {"auto_upgrade_6": True},
            {"beacon_enabled": True, "beacon_targets": [{"name": "山", "enabled": True, "quota": 2}]},
        ):
            c = settings({"slots": [8, 9, 10], "balance": False, "earn_mode": "off",
                          "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}], **extra})
            bk2 = Ledger(c)
            s_none = frame(cards=("逻各斯", "阿米娅", "空弦", "银灰", "卡达", "山"), money=None)
            with self.assertRaises(Pause) as ctx:
                bk2.candidates(s_none)
            self.assertIn("余额没有读清", str(ctx.exception))

    def test_persistent_audit_zero_geometry_rejects_4689_and_fast_otsu_consistent(self):
        from tests.test_vision import picture
        from vision.features import _has_hollow_zero

        # 1) 几何空心 0 必须拒掉 4 / 6 / 8 / 9（防止 6 金卡被误认成 0 费奖励），同时放行椭圆 0
        ov = np.zeros((34, 33), np.uint8)
        cv.ellipse(ov, (16, 17), (6, 9), 0, 0, 360, 255, 2)
        self.assertTrue(_has_hollow_zero(ov))
        for digit in ("4", "6", "8", "9"):
            for th in (1, 2):
                img_d = np.zeros((44, 43), np.uint8)
                cv.putText(img_d, digit, (12, 30), cv.FONT_HERSHEY_SIMPLEX, 0.72, 255, th, cv.LINE_AA)
                _, bw = cv.threshold(img_d, 120, 255, cv.THRESH_BINARY)
                self.assertFalse(_has_hollow_zero(bw), f"digit {digit} (th={th}) must not pass _has_hollow_zero")

        # 2) 原图 0 费 OCR 置信度偏低(0.61)、Otsu 反色高分(0.94)时，fast=True 与 fast=False 必须一致认出 choice！
        src = picture(choice=True)
        for i in (3, 4, 5):
            src[745:782, CARD[i] + 25:CARD[i] + 62] = 0
            cv.rectangle(src, (CARD[i] + 34, 754), (CARD[i] + 48, 774), (190, 200, 30), -1)
        call_n = {"n": 0}
        mr = Mock()
        mr.names.return_value = ["银灰", "能天使", "逻各斯"]
        def fake_batch(crops):
            call_n["n"] += 1
            # 奇数次模拟原图低分 0.61，偶数次模拟 Otsu 反色高分 0.94
            return [("0", 0.61)] * len(crops) if call_n["n"] % 2 == 1 else [("0", 0.94)] * len(crops)
        mr.batch.side_effect = fake_batch
        with patch("vision.reader", return_value=mr):
            vis = Vision(None)
            self.assertEqual(vis.scan(src, fast=True).kind, "choice")
            self.assertEqual(vis.scan(src, fast=False).kind, "choice")

    def test_persistent_audit_carry_elite_guard_delayed_sale_count_and_keep_stop(self):
        from app.rules import KEEP, Pause

        # 1) 上轮普通干员待卖记录(直接秒卖)在续跑时若同格已变为同名精锐，必须锁格保护绝不误卖！
        clk = VirtualClock()
        cfg = settings({"slots": [9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        s0 = frame(occupied=[10])
        shop = ToyShop(clk, clk.sleep, initial=s0)
        shop.taken = {10: "逻各斯"}
        shop.detail_is_elite = lambda pic: True
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟",
                         carry_pending={10: ("逻各斯", SELL)})
        ctl._reconcile_startup(shop.s)
        self.assertEqual(ctl.book.pending, {})
        self.assertEqual(ctl.book.locked.get(10), "逻各斯")

        # 2) 联机延迟导致卖出目标精锐进自愈分支 3 确认离场后，必须正确计入 _main_elites_sold 触发停机！
        clk2 = VirtualClock()
        cfg2 = settings({"slots": [9, 10], "stop_elites": 1,
                         "targets": [{"name": "锏", "enabled": True, "action": STACK}]})
        s_empty = frame(occupied=[])
        shop2 = ToyShop(clk2, clk2.sleep, initial=s_empty)
        ctl2 = Controller(shop2, shop2, shop2, cfg2, clock=clk2, sleep=clk2.sleep, mode="模拟")
        ctl2.book.pending[10] = ("锏", "待卖精锐")
        ctl2._pending_sale = (10, "锏")
        ctl2._stage = "卖出干员"
        ctl2.review = True
        ctl2._self_heal(Pause("卖出超时"), frame(occupied=[10]))
        self.assertEqual(ctl2._main_elites_sold, 1)
        self.assertEqual(ctl2._check_strategy_stop(s_empty), "STOP")

        # 3) 唯一 KEEP 目标完成后 _step() 直接停机（绝不继续按 D 刷新）；且 stop_money 清尾绝不误卖 KEEP 对子！
        clk3 = VirtualClock()
        cfg3 = settings({"slots": [8, 9, 10], "stop_money": 99,
                         "targets": [{"name": "锏", "enabled": True, "action": KEEP}]})
        s_rich = frame(occupied=[9, 10], money=120)
        shop3 = ToyShop(clk3, clk3.sleep, initial=s_rich)
        ctl3 = Controller(shop3, shop3, shop3, cfg3, clock=clk3, sleep=clk3.sleep, mode="模拟")
        ctl3.book.held = {9: "锏", 10: "锏"}
        self.assertEqual(ctl3._check_strategy_stop(s_rich), "STOP")
        self.assertFalse(any(e[1] == "X" for e in shop3.trace))

        ctl3.book.held.clear()
        ctl3.book.reserved.add("锏")
        ctl3.cfg["stop_money"] = 0
        self.assertEqual(ctl3._step(frame(occupied=[10])), "STOP")
        self.assertFalse(any(e[1] == "D" for e in shop3.trace))


class CodexAuditV2FixesTests(unittest.TestCase):
    """覆盖 Codex 6.3 persistent 终审报告全部 P0/P1/P2 及签收遗漏项的硬核回归测试。"""

    def test_audit2_money_none_pauses_even_without_target_cards(self):
        from app.rules import Pause

        clk = VirtualClock()
        cfg = settings({
            "slots": [8, 9, 10],
            "balance": False,
            "earn_mode": "off",
            "stop_money": 99,
            "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}],
        })
        s_none = frame(cards=("远牙", "阿米娅", "空弦", "银灰", "卡达", "山"), money=None, free=1.0)
        shop = ToyShop(clk, clk.sleep, initial=s_none)
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        with self.assertRaises(Pause) as ctx:
            ctl._step(s_none)
        self.assertIn("余额没有读清", str(ctx.exception))
        self.assertFalse(any(e[1] == "D" for e in shop.trace))

    def test_audit3_hollow_zero_rejects_codex_4_and_broken_8_and_choice_040(self):
        from tests.test_vision import picture
        from vision.features import _has_hollow_zero

        # 1) 标准椭圆 0 通过，Codex 构造的 scale=1.13 th=1 数字 4 与断开中横线的 8 均被拒绝
        ov = np.zeros((34, 33), np.uint8)
        cv.ellipse(ov, (16, 17), (6, 9), 0, 0, 360, 255, 2)
        self.assertTrue(_has_hollow_zero(ov))

        img4 = np.zeros((44, 43), np.uint8)
        cv.putText(img4, "4", (8, 35), cv.FONT_HERSHEY_SIMPLEX, 1.13, 255, 1, cv.LINE_AA)
        _, bw4 = cv.threshold(img4, 100, 255, cv.THRESH_BINARY)
        self.assertFalse(_has_hollow_zero(bw4))

        img8 = np.zeros((44, 43), np.uint8)
        cv.ellipse(img8, (21, 15), (6, 6), 0, 0, 360, 255, 2)
        cv.ellipse(img8, (21, 29), (6, 6), 0, 0, 360, 255, 2)
        img8[20:24, 17:26] = 0
        self.assertFalse(_has_hollow_zero(img8))

        # 2) 合成价格为 0 / 4 / 0 的三选一画面，若 OCR 返回非 0 则绝不能误判成免费三选一
        src = picture(choice=True)
        x4 = CARD[4]
        src[745:782, x4 + 25:x4 + 62] = 0
        patch4 = np.zeros((37, 37), np.uint8)
        cv.putText(patch4, "4", (6, 31), cv.FONT_HERSHEY_SIMPLEX, 1.13, 255, 1, cv.LINE_AA)
        src[745:782, x4 + 25:x4 + 62][patch4 > 100] = (190, 200, 30)
        mr = Mock()
        mr.names.return_value = ["银灰", "能天使", "逻各斯"]
        mr.batch.side_effect = lambda crops: [("4", 0.96)] * len(crops)
        with patch("vision.reader", return_value=mr):
            vis = Vision(None)
            self.assertEqual(vis.scan(src, fast=True).kind, "unknown")
            self.assertEqual(vis.scan(src, fast=False).kind, "unknown")

    def test_audit5_and_p0_02_carry_pending_unknown_tier_keep_and_cancelled_target(self):
        from app.rules import KEEP

        # (a) 详情星级返回 None（未知）且外围提示为 normal：绝不降级成 normal 续卖，必须保守临时保护！
        clk = VirtualClock()
        cfg = settings({"slots": [9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        shop = ToyShop(clk, clk.sleep, initial=frame(occupied=[10]))
        shop.taken = {10: "逻各斯"}
        shop.detail_is_elite = lambda pic: None
        shop.elite_hints = lambda pic: ("normal",) * 10
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟",
                         carry_pending={10: ("逻各斯", SELL)})
        ctl._reconcile_startup(shop.s)
        self.assertEqual(ctl.book.pending, {})
        self.assertNotIn(10, ctl.book.allowed)
        self.assertIn(10, ctl._temp_protected)

        # (b) 上轮逻各斯为待卖精锐，本轮用户改为 KEEP：覆盖旧待卖，自动锁格保护，绝不按 X！
        clk2 = VirtualClock()
        cfg2 = settings({"slots": [9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": KEEP}]})
        shop2 = ToyShop(clk2, clk2.sleep, initial=frame(occupied=[10]))
        shop2.taken = {10: "逻各斯"}
        shop2.detail_is_elite = lambda pic: True
        ctl2 = Controller(shop2, shop2, shop2, cfg2, clock=clk2, sleep=clk2.sleep, mode="模拟",
                          carry_pending={10: ("逻各斯", "待卖精锐")})
        ctl2._reconcile_startup(shop2.s)
        self.assertEqual(ctl2.book.pending, {})
        self.assertEqual(ctl2.book.locked.get(10), "逻各斯")

        # (c) 上轮为达标清尾或直接秒卖，本轮用户取消了该目标：覆盖旧待卖，绝不误卖！
        clk3 = VirtualClock()
        cfg3 = settings({"slots": [9, 10], "targets": [{"name": "锏", "enabled": True, "action": STACK}]})
        shop3 = ToyShop(clk3, clk3.sleep, initial=frame(occupied=[10]))
        shop3.taken = {10: "逻各斯"}
        shop3.detail_is_elite = lambda pic: False
        ctl3 = Controller(shop3, shop3, shop3, cfg3, clock=clk3, sleep=clk3.sleep, mode="模拟",
                          carry_pending={10: ("逻各斯", "达标清尾")})
        ctl3._reconcile_startup(shop3.s)
        self.assertEqual(ctl3.book.pending, {})
        self.assertNotIn(10, ctl3.book.allowed)

    def test_audit6_heal_cleanup_unpressed_slot_never_increments_sold_count(self):
        clk = VirtualClock()
        cfg = settings({"slots": [9, 10], "stop_elites": 1,
                        "targets": [{"name": "锏", "enabled": True, "action": STACK}]})
        s_empty = frame(occupied=[])
        shop = ToyShop(clk, clk.sleep, initial=s_empty)
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟",
                         operator_meta={"锏": {"gain_bonds": ["谢拉格"]}})
        ctl.book.pending[10] = ("锏", "待卖精锐")
        ctl._pending_sale = None
        ctl._reconcile_startup(s_empty, is_heal=True)
        self.assertEqual(ctl.book.pending, {})
        self.assertEqual(ctl._main_elites_sold, 0)
        self.assertFalse(ctl._need_bond_check)
        self.assertIsNone(ctl._check_strategy_stop(s_empty))

    def test_audit7_keep_completed_with_one_open_slot_stops_instead_of_fatal_pause(self):
        from app.rules import KEEP

        clk = VirtualClock()
        cfg = settings({"slots": [8, 9, 10],
                        "targets": [{"name": "锏", "enabled": True, "action": KEEP}]})
        s_one_open = frame(occupied=[9, 10])
        shop = ToyShop(clk, clk.sleep, initial=s_one_open)
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl.book.locked[10] = "锏"
        ctl.book.allowed.discard(10)
        ctl.book.reserved.add("锏")
        ctl._check_reserved_space = True
        self.assertEqual(ctl._step(s_one_open), "STOP")
        self.assertIn("锏", ctl._completed_reserved)

    def test_p0_01_self_heal_branch3_blocks_retry_x_when_survivor_is_elite_or_unknown(self):
        from app.rules import Pause

        for tier_val in (True, None):
            clk = VirtualClock()
            cfg = settings({"slots": [9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
            s_occ = frame(occupied=[10])
            shop = ToyShop(clk, clk.sleep, initial=s_occ)
            shop.taken = {10: "逻各斯"}
            shop.detail_is_elite = lambda pic, v=tier_val: v
            ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
            ctl.book.pending[10] = ("逻各斯", SELL)
            ctl._pending_sale = (10, "逻各斯", SELL)
            ctl._stage = "卖出干员"
            ctl.review = True
            with self.assertRaises(Pause) as ctx:
                ctl._self_heal(Pause("卖出超时"), s_occ)
            self.assertTrue(getattr(ctx.exception, "fatal", False))
            self.assertFalse(any(e[1] == "X" for e in shop.trace))

    def test_p0_03_pre_x_guard_blocks_sale_when_held_ordinary_is_actually_elite(self):
        from app.rules import Pause

        clk = VirtualClock()
        cfg = settings({
            "slots": [9, 10],
            "initial": {"10": "诗怀雅"},
            "stop_money": 99,
            "targets": [{"name": "诗怀雅", "enabled": True, "action": STACK}],
        })
        s_rich = frame(occupied=[10], money=100)
        shop = ToyShop(clk, clk.sleep, initial=s_rich)
        shop.taken = {10: "诗怀雅"}
        shop.detail_is_elite = lambda pic: True
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        with self.assertRaises(Pause) as ctx:
            ctl._check_strategy_stop(s_rich)
        self.assertTrue(getattr(ctx.exception, "fatal", False))
        self.assertIn("防误卖", str(ctx.exception))
        self.assertFalse(any(e[1] == "X" for e in shop.trace))

    def test_p0_04_p1_06_p1_08_keep_and_earn_bond_cap_protections(self):
        from app.rules import KEEP

        # (a) 盟约达标清尾绝不卖 KEEP 对子，且普通 STACK 干员达标后同步从 earn_actions 移除 (P0-04 + P1-08)
        clk = VirtualClock()
        cfg = settings({
            "slots": [7, 8, 9, 10],
            "earn_mode": "mix",
            "bond_caps": {"奥术": 50, "谢拉格": 999},
            "targets": [
                {"name": "逻各斯", "enabled": True, "action": KEEP},
                {"name": "锏", "enabled": True, "action": STACK},
            ],
            "earn_targets": [
                {"name": "诗怀雅", "enabled": True, "action": STACK},
            ],
        })
        s = frame(occupied=[9, 10], money=50)
        shop = ToyShop(clk, clk.sleep, initial=s)
        shop.synergies = lambda pic, tracked: {"奥术": 60, "谢拉格": 10}
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟",
                         operator_meta={"逻各斯": {"gain_bonds": ["奥术"]}, "锏": {"gain_bonds": ["谢拉格"]}})
        ctl.book.held = {9: "逻各斯", 10: "逻各斯"}
        ctl._need_bond_check = True
        ctl._check_strategy_stop(s)
        self.assertEqual(ctl.book.held, {9: "逻各斯", 10: "逻各斯"})
        self.assertEqual(ctl.book.pending, {})
        self.assertFalse(any(e[1] == "X" for e in shop.trace))

        # P1-08: 逻各斯为 STACK 且同时在 earn_targets，奥术达标后从 main_actions 与 earn_actions 一并移除！
        cfg2 = settings({
            "slots": [7, 8, 9, 10],
            "earn_mode": "mix",
            "bond_caps": {"奥术": 300, "谢拉格": 999},
            "targets": [
                {"name": "逻各斯", "enabled": True, "action": STACK},
                {"name": "锏", "enabled": True, "action": STACK},
            ],
            "earn_targets": [
                {"name": "逻各斯", "enabled": True, "action": STACK},
                {"name": "诗怀雅", "enabled": True, "action": STACK},
            ],
        })
        shop2 = ToyShop(clk, clk.sleep, initial=frame(occupied=[], money=50))
        shop2.synergies = lambda pic, tracked: {"奥术": 320, "谢拉格": 10}
        ctl2 = Controller(shop2, shop2, shop2, cfg2, clock=clk, sleep=clk.sleep, mode="模拟",
                          operator_meta={"逻各斯": {"gain_bonds": ["奥术"]}, "锏": {"gain_bonds": ["谢拉格"]}})
        ctl2._need_bond_check = True
        ctl2._check_strategy_stop(shop2.s)
        self.assertNotIn("逻各斯", ctl2.book.main_actions)
        self.assertNotIn("逻各斯", ctl2.book.earn_actions)
        self.assertNotIn("逻各斯", ctl2.book.actions)

        # P1-06: KEEP 干员同时挂在信标名单里时，信标发货绝不能拆掉 KEEP 对子！
        cfg3 = settings({
            "slots": [8, 9, 10],
            "targets": [{"name": "逻各斯", "enabled": True, "action": KEEP}],
            "beacon_enabled": True,
            "beacon_targets": [{"name": "逻各斯", "enabled": True, "quota": 2}],
        })
        s_b = frame(occupied=[9, 10], gear=(1, 0, 0, 0, 0), money=80)
        shop3 = ToyShop(clk, clk.sleep, initial=s_b)
        ctl3 = Controller(shop3, shop3, shop3, cfg3, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl3.book.held = {9: "逻各斯", 10: "逻各斯"}
        ctl3.gear_names[0] = "信标"
        self.assertIsNone(ctl3._use_beacon(s_b))
        self.assertEqual(ctl3.book.held, {9: "逻各斯", 10: "逻各斯"})

    def test_p0_06_and_p1_01_cal_isolated_free_and_name_cache(self):
        from tests.test_vision import picture
        from vision.geometry import cal_tag, get_shop_calibration, set_shop_calibration

        prev_cal = get_shop_calibration()
        self.addCleanup(set_shop_calibration, prev_cal)

        # P0-06: 带 free_dy=-60 校位学过 FREE 模板后，FREE 消失时 fast/full 都必须拒绝放行！
        # 使用标准 1920x1080 16:9 画布（sy=1.0, oy=0.0），精准擦除偏移后的真实 FREE 胶囊区！
        cal_free = {
            "w": 1920, "h": 1080,
            "x1": round(415.0 * 1920 / 1680, 1), "y1": round(948.0 * 1080 / 1004, 1),
            "x6": round(1365.0 * 1920 / 1680, 1), "y6": round(948.0 * 1080 / 1004, 1),
            "free_dx": 0, "free_dy": -60,
        }
        set_shop_calibration(cal_free)
        self.assertTrue(bool(cal_tag((1920, 1080))))

        base_1080 = cv.resize(picture(), (1920, 1080), interpolation=cv.INTER_LINEAR)
        x0, x1 = round(1518 * 1920 / 1680), round(1642 * 1920 / 1680)
        y0_orig, y1_orig = round(620 * 1080 / 1004), round(664 * 1080 / 1004)
        y0_sh, y1_sh = round((620 - 60) * 1080 / 1004), round((664 - 60) * 1080 / 1004)
        img_with = base_1080.copy()
        img_with[y0_orig:y1_orig, x0:x1] = (20, 20, 20)
        img_with[y0_sh:y1_sh, x0:x1] = (30, 50, 30)
        cv.putText(img_with, "x1", (x0 + 48, y0_sh + 32), cv.FONT_HERSHEY_SIMPLEX, 0.85, (120, 240, 120), 2)
        img_without = base_1080.copy()
        img_without[y0_orig:y1_orig, x0:x1] = (20, 20, 20)
        img_without[y0_sh:y1_sh, x0:x1] = (20, 20, 20)

        ocr_flag = {"has_free": True}
        mr = Mock()
        mr.names.return_value = ["阿米娅", "银灰", "能天使", "山", "铃兰", "逻各斯"]
        mr.batch.side_effect = lambda crops: [("x1", 0.97) if ocr_flag["has_free"] else ("", 0.0)] * len(crops)
        with patch("vision.reader", return_value=mr):
            vis = Vision(None)
            sc1 = vis.scan(img_with, fast=False)
            self.assertGreaterEqual(sc1.free, 0.90)
            ocr_flag["has_free"] = False
            sc2_fast = vis.scan(img_without, fast=True)
            sc2_full = vis.scan(img_without, fast=False)
            self.assertLess(sc2_fast.free, 0.90)
            self.assertLess(sc2_full.free, 0.90)

        # P1-01: 缓存里已有目标模板但与当前画面不匹配时（如旧缓存过期），绝不能跳过 OCR 返回 6 个空卡名！
        set_shop_calibration(None)
        img_shop = picture()
        vis2 = Vision(None)
        # 故意注入一张不匹配的过期“诗怀雅”条纹模板（模拟偏移后的陈旧磁盘缓存）
        stale_tmpl = np.full((32, 128), 30, np.uint8)
        stale_tmpl[8:24, 10:118:4] = 240
        vis2.templates.store(
            vis2.templates.key("诗怀雅", (1680, 1004), "light", ""),
            stale_tmpl,
        )
        mr2 = Mock()
        mr2.names.return_value = ["阿米娅", "银灰", "诗怀雅", "山", "铃兰", "逻各斯"]
        mr2.batch.return_value = [("FREE", 0.99)]
        with patch("vision.reader", return_value=mr2):
            sc_heal = vis2.scan(img_shop, targets=("诗怀雅",), fast=False)
            self.assertEqual(sc_heal.cards[2], "诗怀雅")
            self.assertGreaterEqual(mr2.names.call_count, 1)

    def test_p0_05_p1_09_p1_10_p1_11_p2_02_service_and_web_safety(self):
        import urllib.error
        from app.service import Service
        from tests.test_web_ui import FakeService

        # P0-05: 请求进入 /api/command 时绑定 generation，保存期间 F9(stop) 到来后绝不能启动工作线程！
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("app.service.LOCAL", root / "local"), patch("app.service.DIAG", root / "diag"):
                svc = Service(settings({"slots": [8, 9, 10]}), offline=False)
                orig_save = svc.save
                started = {"n": 0}
                svc._work = lambda *a, **kw: started.__setitem__("n", started["n"] + 1)

                def save_then_f9(cfg):
                    orig_save(cfg)
                    svc.stop()  # 模拟保存期间用户按下 F9！

                svc.save = save_then_f9
                srv = WebAppServer(svc, svc.cfg, ["诗怀雅", "黍", "逻各斯"], ["盟约之币"])
                srv.start()
                self.addCleanup(srv.close)
                req = urllib.request.Request(
                    f"{srv.url}api/command",
                    data=json.dumps({
                        "mode": "apply_strategy",
                        "strategy_id": "gold_99",
                        "launch": True,
                        "config": svc.cfg,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Session-Token": srv.token},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_cancel:
                    urllib.request.urlopen(req, timeout=3)
                self.assertEqual(ctx_cancel.exception.code, 409)
                self.assertEqual(started["n"], 0)
                self.assertFalse(svc.is_busy())

                # P1-11: save_sync 磁盘写入抛 OSError 时，/api/config 必须返回 HTTP 500 且不污染 state.config！
                svc.save = lambda cfg: (_ for _ in ()).throw(OSError("disk full"))
                bad_cfg = settings({"slots": [6, 7, 8, 9, 10]})
                req_cfg = urllib.request.Request(
                    f"{srv.url}api/config",
                    data=json.dumps({"config": bad_cfg}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Session-Token": srv.token},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                    urllib.request.urlopen(req_cfg, timeout=3)
                self.assertEqual(ctx_err.exception.code, 500)
                self.assertEqual(srv.state.config["slots"], [8, 9, 10])

                # P2-02: apply_strategy launch 仅勾 2 格时必须返回 HTTP 400！
                svc.save = orig_save
                req_2slots = urllib.request.Request(
                    f"{srv.url}api/command",
                    data=json.dumps({
                        "mode": "apply_strategy",
                        "strategy_id": "gold_99",
                        "launch": True,
                        "config": settings({"slots": [9, 10]}),
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Session-Token": srv.token},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_2:
                    urllib.request.urlopen(req_2slots, timeout=3)
                self.assertEqual(ctx_2.exception.code, 400)

        # P1-09: trigger_hotkey_start 必须先 drain() 队列再拷贝最新配置
        fsvc = FakeService(offline=False)
        fsrv = WebAppServer(fsvc, fsvc.cfg, ["逻各斯"], ["盟约之币"])
        fsrv.start()
        self.addCleanup(fsrv.close)
        fsvc.messages.append({"slots": [6, 7, 8, 9, 10]})
        captured = {}
        fsvc.command = lambda mode, cfg=None, **kw: captured.update(mode=mode, slots=list(cfg["slots"]))
        fsrv.trigger_hotkey_start(getattr(fsvc, "generation", 0))
        self.assertEqual(captured.get("slots"), [6, 7, 8, 9, 10])

    def test_p1_02_p1_03_p1_04_p1_05_overlay_drag_and_bench_spacing(self):
        from ctypes import wintypes as w
        from threading import Event
        import platform_win as pc
        from platform_win.native import WinAPI, _IGNORED_OVERLAY_CLASSES, WindowStopped
        from tests.test_win_input import FakeDesktop
        from vision.geometry import set_bench_slot_offsets

        # P1-03: ApplicationFrameWindow 绝不再免检放行
        self.assertNotIn("ApplicationFrameWindow", _IGNORED_OVERLAY_CLASSES)

        # P1-02: 左侧详情面板上方 (70,318)-(196,362) 以及右上角压到盟约条的实心小窗均绝不能放行！
        fake_api = object.__new__(WinAPI)
        fake_api.ex_style = lambda hwnd, idx: 0
        fake_api.class_name = lambda hwnd, buf, n: 0
        rect_left_detail = w.RECT(70, 318, 196, 362)
        self.assertFalse(fake_api._is_transparent_overlay(99, rect_left_detail, 0, 0, 1680, 1004))
        rect_top_right = w.RECT(1400, 20, 1480, 100)
        self.assertFalse(fake_api._is_transparent_overlay(99, rect_top_right, 0, 0, 1680, 1004))

        # P1-04: drag 最后松手前鼠标被人工挪偏时，必须抛 WindowStopped 而非在错误位置静默松手！
        api = FakeDesktop()
        win = pc.GameWindow(Event(), _api=api, fast_input=True)
        self.addCleanup(win.close)
        orig_hold = win._hold
        def nudge_before_drop(ms):
            orig_hold(ms)
            if ms == 26 and api.position == (-1400, 144):
                api.position = (-1290, 144)  # 偏移 110px！
        win._hold = nudge_before_drop
        with self.assertRaises(WindowStopped):
            win.drag(70, 10, 200, 102)

        # P1-05: 相邻备战单格微调重叠（spacing < 45）在配置校验和几何接口均抛出 ValueError！
        bad_dx = [0, 0, 0, 0, 0, 0, 0, 0, 60, -45]
        with self.assertRaises(ValueError):
            settings({"bench_slot_dx": bad_dx})
        with self.assertRaises(ValueError):
            set_bench_slot_offsets(bad_dx)

    def test_p1_07_and_p1_13_gear_cap_and_scanner_unknown_tier(self):
        from app.scanner import audit_board

        # P1-07: 关闭 clear_gear / coin / mimic 仅开自动买装备(保留 1 件变形同构体)，
        # 装备栏已持有 1 件时，equipment() 必须点开盘点出来，从而不再买第 2 件！
        clk = VirtualClock()
        cfg = settings({
            "slots": [8, 9, 10],
            "clear_gear": False,
            "use_coin_gear": False,
            "use_mimic_gear": False,
            "buy_gear_enabled": True,
            "keep": {"变形同构体": 1},
            "buy_keep": ["变形同构体"],
            "targets": [{"name": "逻各斯", "enabled": True, "action": STACK}],
        })
        s = frame(cards=("变形同构体", "阿米娅", "空弦", "银灰", "卡达", "山"),
                  gear=(1, 0, 0, 0, 0), money=60)
        shop = ToyShop(clk, clk.sleep, initial=s)
        shop.gear_taken = {0: "变形同构体"}
        clicked_gear = {"on": False}
        orig_click = shop.click
        def click_gear_proxy(x, y, count=1):
            clicked_gear["on"] = not clicked_gear["on"]
            return orig_click(x, y, count=count)
        shop.click = click_gear_proxy
        shop.detail = lambda pic: "变形同构体" if clicked_gear["on"] else ""
        ctl = Controller(shop, shop, shop, cfg, clock=clk, sleep=clk.sleep, mode="模拟",
                         items=["变形同构体"], item_meta={"变形同构体": {"can_merge": False, "in_shop": True}})
        ctl.equipment(s)
        self.assertEqual(ctl.gear_names[0], "变形同构体")
        self.assertIsNone(ctl.book.gear_shop_action(s, ctl.gear_names, ctl.gear_elites))

        # P1-13: 盘点时 detail_is_elite 返回 None 且外围提示为 normal，tier 必须标 unsure 而非 normal！
        s_aud = frame(occupied=[9], gear=(0, 0, 0, 0, 0))
        class _W:
            def size(self): return (1920, 1080)
            def grab(self, rect=None): return np.zeros((1080, 1920, 3), dtype=np.uint8)
            def click(self, x, y, count=1): pass
            def park(self): pass
            def check(self): pass
            def release_all(self): pass
        class _V:
            bench_dx = 0
            gear_dx = 0
            def scan(self, img, **kw): return s_aud
            def detail(self, img): return "锏"
            def shop_collapsed(self, img): return True
            def elite_hints(self, img): return ("normal",) * 10
            def detail_is_elite(self, img): return None
        res = audit_board(_W(), _V(), vision, operators=["锏"], items=[], clock=clk, sleep=clk.sleep)
        slot9 = next(e for e in res["bench"] if e["slot"] == 9)
        self.assertEqual(slot9["tier"], "unsure")

    def test_p1_14_p1_15_launcher_interrupted_swap_and_updater_cleanup(self):
        import hashlib
        from app.updater import download_and_stage_hotfix

        with TemporaryDirectory() as tmp:
            # P1-14: 上次换包在 runtime->backup 后中断（runtime 缺失、backup_runtime 有效），下次启动不能删掉唯一旧版备份！
            root = Path(tmp) / "p14"
            (root / "local" / "backup_runtime").mkdir(parents=True)
            (root / "local" / "backup_runtime" / "main.py").write_text("# sole good old\n", encoding="utf-8")
            (root / "local" / "pending_runtime" / "app").mkdir(parents=True)
            (root / "local" / "pending_runtime" / "main.py").write_text("# broken new\n", encoding="utf-8")
            (root / "local" / "pending_runtime" / "app" / "version.py").write_text('APP_VERSION="2.1.7"\n', encoding="utf-8")
            (root / "local" / "pending_runtime" / ".hotfix_committed").write_text('{"to_version":"2.1.7"}\n', encoding="utf-8")
            self.assertTrue(launcher_entry.apply_pending_runtime(root))
            self.assertTrue((root / "local" / "backup_runtime" / "main.py").is_file())
            self.assertTrue(launcher_entry.rollback_runtime(root, "crash"))
            self.assertEqual((root / "runtime" / "main.py").read_text(encoding="utf-8"), "# sole good old\n")

            # P1-15: download_and_stage_hotfix 写 pending_meta.json 失败后必须清理已移入的 pending_runtime！
            root2 = Path(tmp) / "p15"
            (root2 / "runtime").mkdir(parents=True)
            (root2 / "runtime" / "main.py").write_text("# old\n", encoding="utf-8")
            buf_path = root2 / "hf.zip"
            with zipfile.ZipFile(buf_path, "w") as zf:
                zf.writestr("main.py", "# new\n")
                zf.writestr("app/version.py", 'APP_VERSION = "2.1.7"\n')
            raw_zip = buf_path.read_bytes()
            sha = hashlib.sha256(raw_zip).hexdigest()
            manifest = {
                "version": "2.1.7",
                "min_shell_version": 2,
                "hotfix_url": "https://example.com/hf.zip",
                "hotfix_sha256": sha,
            }
            orig_wt = Path.write_text
            def fail_meta(self, *a, **kw):
                if self.name == "pending_meta.json":
                    raise OSError("meta write failed")
                return orig_wt(self, *a, **kw)
            with patch.object(Path, "write_text", fail_meta):
                with self.assertRaises(OSError):
                    download_and_stage_hotfix(
                        root2, manifest,
                        fetcher=lambda url, **kw: raw_zip,
                        allow_nonfrozen=True,
                    )
            self.assertFalse((root2 / "local" / "pending_runtime").exists())
            self.assertFalse((root2 / "local" / "pending_meta.json").exists())

    def test_p2_01_p2_03_p2_04_preflight_earn_disable_and_offline_probe(self):
        import main as app_main
        from app.strategies import evaluate_preflight

        # P2-01: 预检必须把勾选格与 readout["empty"] 求交集，真实空位不足 3 格报红
        cfg = settings({"slots": [6, 7, 8, 9, 10]})
        readout = {"stable": True, "shop_level": 6, "free": True, "money": 30, "empty": ["9", "10"], "synergies": {}}
        checks = evaluate_preflight("gold_99", readout, cfg, {})
        slot_chk = next(c for c in checks if "可用工作空位" in c["text"])
        self.assertEqual(slot_chk["level"], "error")
        self.assertIn("2 格", slot_chk["text"])

        # P2-04: _probe_existing_server(offline=False) 绝不复用 offline=True 的实例！
        with TemporaryDirectory() as tmp:
            active_file = Path(tmp) / "active_server.json"
            active_file.write_text(json.dumps({"port": 18888, "pid": 1234, "offline": True}), encoding="utf-8")
            with patch.object(app_main, "ACTIVE_SERVER_FILE", active_file), \
                 patch.object(app_main.urllib.request, "urlopen") as mock_open:
                self.assertIsNone(app_main._probe_existing_server(offline=False))
                mock_open.assert_not_called()

        # P2-03: 运营目标设 KEEP 并在运行中完成（book.reserved 已被清空但 _completed_reserved 记住了名字），
        # Service._work 收尾保存配置时仍必须把 earn_targets 中该干员置为 enabled=False！
        from app.rules import KEEP
        from app.service import Service
        import platform_win
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            opts = settings({
                "slots": [8, 9, 10],
                "earn_mode": "focus",
                "earn_targets": [{"name": "逻各斯", "enabled": True, "action": KEEP}],
            })
            with patch("app.service.LOCAL", root / "local"), \
                 patch("app.service.DIAG", root / "diag"), \
                 patch("vision.recognition.reader", return_value=None):
                svc = Service(opts, offline=False)
                fake_win = Mock()
                fake_win.roi_fallbacks = 0
                fake_vis = Mock()
                fake_vis.bench_bg = {}
                fake_vis.dx_state.return_value = {"manual": False, "bench_dx": 0, "gear_dx": 0}
                svc._vision = fake_vis

                class _DoneCtl:
                    def __init__(self, *a, **kw):
                        self.book = type("B", (), {
                            "snapshot": lambda s: {"initial": {}, "locks": {"10": "逻各斯"}, "gear_holders": {}, "gear_holder_items": {}, "beacon_targets": []},
                            "reserved": set(),
                            "actions": {},
                            "allowed": {8, 9},
                            "pending": {},
                        })()
                        self._completed_reserved = {"逻各斯"}
                        self._auto_cleared_locks = set()
                        self._reconciled_slots = False
                        self._temp_protected = set()
                        self._restored_temp_slots = set()
                        self._heal_count = 0
                        self.final_diagnosis = None
                        self.stats = type("S", (), {"report": lambda s, r: {"reason": r}})()
                        self.review = False
                        self.deferred_gifts = set()
                        self.band = None
                        self.size = (1680, 1004)
                        self.last_image = None
                        self.before = None

                    def run(self, mode):
                        return None

                with patch.object(platform_win, "GameWindow", return_value=fake_win), \
                     patch("app.service.Controller", _DoneCtl), \
                     patch.object(svc.fail_safe, "wait", return_value=False):
                    svc._work("start", svc.cfg, {})
                self.assertFalse(svc.cfg["earn_targets"][0]["enabled"])

    def test_signoff_v2_adversarial_fixes(self):
        """专项验证 Codex 终审二轮挖出的全部对抗性反例与 2 项新回归（新 P1-A / 新 P1-B / P0-01..06 / P1-02..15 / P2-02）。"""
        import urllib.error
        from app.rules import KEEP, Pause
        from app.service import Service, load_config
        from platform_win.native import WinAPI, _IGNORED_OVERLAY_CLASSES, _LWA_ALPHA, _WS_EX_LAYERED, _WS_EX_TRANSPARENT
        from vision.cache import Templates
        from vision.features import _has_hollow_zero

        # 1) #3: Codex 新构造的 scale=0.52 th=2 数字 6 与 scale=0.90 th=1 断笔 8 均被拒绝！
        c6 = np.zeros((48, 48), np.uint8)
        cv.putText(c6, "6", (10, 38), cv.FONT_HERSHEY_SIMPLEX, 0.52, 255, 2, cv.LINE_AA)
        _, bw6 = cv.threshold(c6, 100, 255, cv.THRESH_BINARY)
        self.assertFalse(_has_hollow_zero(bw6))
        c8 = np.zeros((48, 48), np.uint8)
        cv.putText(c8, "8", (10, 38), cv.FONT_HERSHEY_SIMPLEX, 0.90, 255, 1, cv.LINE_AA)
        _, bw8 = cv.threshold(c8, 100, 255, cv.THRESH_BINARY)
        bw8[22:25, 14:26] = 0
        self.assertFalse(_has_hollow_zero(bw8))

        # 2) #5: gifts() 收到精锐或未知星级时必须锁格/临时保护，绝不记为普通干员！
        clk = VirtualClock()
        cfg = settings({"slots": [8, 9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": STACK}]})
        s_gift = frame(occupied=[9, 10])
        shop_g = ToyShop(clk, clk.sleep, initial=s_gift)
        shop_g.taken = {9: "逻各斯", 10: "逻各斯"}
        el_seq = iter([True, None])
        shop_g.detail_is_elite = lambda pic: next(el_seq, None)
        ctl_g = Controller(shop_g, shop_g, shop_g, cfg, clock=clk, sleep=clk.sleep, mode="模拟")
        ctl_g.gifts(s_gift, {9, 10})
        self.assertEqual(ctl_g.book.held, {})
        self.assertEqual(ctl_g.book.locked.get(10), "逻各斯")
        self.assertIn(9, ctl_g._temp_protected)

        # 3) 新 P1-A: 确认卖出后捡币阶段超时进自愈分支 3，绝不重复计次！
        clk_a = VirtualClock()
        cfg_a = settings({"slots": [9, 10], "stop_elites": 2, "collect": True, "skip_coins": True,
                          "targets": [{"name": "锏", "enabled": True, "action": STACK}]})
        s_a = frame(occupied=[10])
        shop_a = ToyShop(clk_a, clk_a.sleep, initial=s_a)
        shop_a.taken = {10: "锏"}
        shop_a.detail_is_elite = lambda pic: True
        ctl_a = Controller(shop_a, shop_a, shop_a, cfg_a, clock=clk_a, sleep=clk_a.sleep, mode="模拟")
        ctl_a.book.pending[10] = ("锏", "待卖精锐")
        ctl_a.collect = lambda sc: (_ for _ in ()).throw(Pause("捡币画面不稳定"))
        with self.assertRaises(Pause):
            ctl_a.sale(s_a, 10)
        self.assertIsNone(ctl_a._pending_sale)
        self.assertEqual(ctl_a._main_elites_sold, 1)

        # 4) 新 P1-B: 旧版 config.json 含冲突 bench_slot_dx=[..., 60, -45] 时，load_config 兼容清零并完整保留锁格！
        with TemporaryDirectory() as tmp:
            loc = Path(tmp) / "local"
            loc.mkdir()
            (loc / "config.json").write_text(
                json.dumps({"locks": {"7": "锏"}, "slots": [8, 9, 10],
                            "bench_slot_dx": [0, 0, 0, 0, 0, 0, 0, 0, 60, -45]}),
                encoding="utf-8",
            )
            with patch("app.service.LOCAL", loc):
                loaded = load_config()
            self.assertEqual(loaded["locks"], {"7": "锏"})
            self.assertEqual(loaded["bench_slot_dx"], [0] * 10)
        # 且 +30/-30 (gap=45 < 75) 仍被 settings 严格拒绝 (P1-05)
        with self.assertRaises(ValueError):
            settings({"bench_slot_dx": [0, 0, 0, 0, 0, 0, 0, 0, 30, -30]})

        # 5) P0-02: earn_mode='off' 且主目标取消逻各斯（默认 earn_targets 仍含逻各斯）时，绝不续卖旧待卖精锐！
        clk_p2 = VirtualClock()
        cfg_p2 = settings({
            "slots": [9, 10],
            "earn_mode": "off",
            "targets": [{"name": "锏", "enabled": True, "action": STACK}],
        })
        shop_p2 = ToyShop(clk_p2, clk_p2.sleep, initial=frame(occupied=[10]))
        shop_p2.taken = {10: "逻各斯"}
        shop_p2.detail_is_elite = lambda pic: True
        ctl_p2 = Controller(shop_p2, shop_p2, shop_p2, cfg_p2, clock=clk_p2, sleep=clk_p2.sleep, mode="模拟",
                            operators=("逻各斯", "锏"),
                            carry_pending={10: ("逻各斯", "待卖精锐")})
        ctl_p2._reconcile_startup(shop_p2.s)
        self.assertEqual(ctl_p2.book.pending, {})
        self.assertEqual(ctl_p2.book.locked.get(10), "逻各斯")

        # 6) P0-03: 卖出最后等待期间变为精锐，现帧重抓立即拦截绝不按 X！
        clk_p3 = VirtualClock()
        cfg_p3 = settings({"slots": [9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        s_p3 = frame(occupied=[10])
        shop_p3 = ToyShop(clk_p3, clk_p3.sleep, initial=s_p3)
        shop_p3.taken = {10: "逻各斯"}
        el_state = {"val": False}
        shop_p3.detail_is_elite = lambda pic: el_state["val"]
        ctl_p3 = Controller(shop_p3, shop_p3, shop_p3, cfg_p3, clock=clk_p3, sleep=clk_p3.sleep, mode="模拟")
        ctl_p3.book.pending[10] = ("逻各斯", SELL)
        orig_wait = ctl_p3.wait
        def morph_during_wait(sec):
            orig_wait(sec)
            if sec == ctl_p3._tm["sale_post_detail"]:
                el_state["val"] = True
        ctl_p3.wait = morph_during_wait
        with self.assertRaises(Pause) as ctx_p3:
            ctl_p3.sale(s_p3, 10)
        self.assertTrue(ctx_p3.exception.fatal)
        self.assertFalse(any(e[1] == "X" for e in shop_p3.trace))

        # 7) P0-04: 运营名单设逻各斯 KEEP，远见满 999 调用 drop_vision_earners 后绝不把 9/10 号 KEEP 对子卖出！
        for em in ("focus", "mix", "auto"):
            clk_p4 = VirtualClock()
            cfg_p4 = settings({
                "slots": [8, 9, 10],
                "earn_mode": em,
                "targets": [{"name": "锏", "enabled": True, "action": STACK}],
                "earn_targets": [{"name": "逻各斯", "enabled": True, "action": KEEP}],
            })
            s_p4 = frame(occupied=[9, 10], money=50)
            shop_p4 = ToyShop(clk_p4, clk_p4.sleep, initial=s_p4)
            shop_p4.synergies = lambda pic, tracked: {"远见": 999}
            ctl_p4 = Controller(shop_p4, shop_p4, shop_p4, cfg_p4, clock=clk_p4, sleep=clk_p4.sleep, mode="模拟")
            ctl_p4.book.held = {9: "逻各斯", 10: "逻各斯"}
            ctl_p4._need_vision_check = True
            ctl_p4._check_vision_cap(s_p4)
            self.assertEqual(ctl_p4.book.held, {9: "逻各斯", 10: "逻各斯"})
            self.assertEqual(ctl_p4.book.pending, {})
            self.assertFalse(any(e[1] == "X" for e in shop_p4.trace))

        # 8) P0-06: Templates.get("free-wide-1680x1004") 绝不误加载带 cal_tag 后缀的旧文件！
        with TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            t = Templates(tdir)
            sample_g = np.full((40, 124), 120, np.uint8)
            cv.imencode(".png", sample_g)[1].tofile(str(tdir / "free-wide-1680x1004-c0daa90c6-1767041234.png"))
            self.assertIsNone(t.get("free-wide-1680x1004"))

        # 9) P1-02 / P1-03: 不透明度 255 的穿透分层窗以及 NativeHWNDHost / CoreWindow 绝不放行！
        self.assertNotIn("NativeHWNDHost", _IGNORED_OVERLAY_CLASSES)
        self.assertNotIn("Windows.UI.Core.CoreWindow", _IGNORED_OVERLAY_CLASSES)
        fake_api = object.__new__(WinAPI)
        fake_api.ex_style = lambda hwnd, idx: (_WS_EX_TRANSPARENT | _WS_EX_LAYERED)
        def fake_la(hwnd, p_key, p_alpha, p_flags):
            p_alpha._obj.value = 255
            p_flags._obj.value = _LWA_ALPHA
            return 1
        fake_api.layered_attr = fake_la
        fake_api.class_name = lambda hwnd, buf, n: 0
        from ctypes import wintypes as w
        self.assertFalse(fake_api._is_transparent_overlay(99, w.RECT(70, 318, 196, 362), 0, 0, 1680, 1004))

        # 10) P1-06: 10 号格旧登记为锏、实为保留逻各斯时，_use_beacon 实时核验并拦截防误发！
        clk_b = VirtualClock()
        cfg_b = settings({
            "slots": [8, 9, 10],
            "initial": {"10": "锏"},
            "targets": [{"name": "逻各斯", "enabled": True, "action": KEEP}],
            "beacon_enabled": True,
            "beacon_targets": [{"name": "锏", "enabled": True, "quota": 2}],
        })
        s_b = frame(occupied=[10], gear=(1, 0, 0, 0, 0), money=60)
        shop_b = ToyShop(clk_b, clk_b.sleep, initial=s_b)
        shop_b.taken = {10: "逻各斯"}
        ctl_b = Controller(shop_b, shop_b, shop_b, cfg_b, clock=clk_b, sleep=clk_b.sleep, mode="模拟",
                           operators=("锏", "逻各斯"))
        ctl_b.gear_names[0] = "信标"
        self.assertIs(ctl_b._use_beacon(s_b), s_b)
        self.assertEqual(ctl_b.book.held.get(10), "逻各斯")
        self.assertFalse(any(e[1] in ("drag", "X") for e in shop_b.trace))
        self.assertIsNone(ctl_b._use_beacon(s_b))

        # 11) P1-15: 缺少完整提交标记的残缺 pending_runtime 目录绝不被 launcher_entry 安装！
        with TemporaryDirectory() as tmp:
            r_inc = Path(tmp)
            (r_inc / "runtime").mkdir()
            (r_inc / "runtime" / "main.py").write_text("# old\n", encoding="utf-8")
            (r_inc / "local" / "pending_runtime").mkdir(parents=True)
            (r_inc / "local" / "pending_runtime" / "main.py").write_text("# uncommitted\n", encoding="utf-8")
            self.assertFalse(launcher_entry.apply_pending_runtime(r_inc))
            self.assertEqual((r_inc / "runtime" / "main.py").read_text(encoding="utf-8"), "# old\n")

        # 12) P2-02: 提交 8/9/10 三格，但磁盘/服务已锁 9 号格（合并后仅剩 2 格），apply_strategy launch 必须返回 HTTP 400！
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("app.service.LOCAL", root / "local"), patch("app.service.DIAG", root / "diag"):
                svc_l = Service(settings({"slots": [8, 10], "locks": {"9": "锏"}}), offline=False)
                srv_l = WebAppServer(svc_l, svc_l.cfg, ["诗怀雅", "黍", "逻各斯"], ["盟约之币"])
                srv_l.start()
                self.addCleanup(srv_l.close)
                req_l = urllib.request.Request(
                    f"{srv_l.url}api/command",
                    data=json.dumps({
                        "mode": "apply_strategy",
                        "strategy_id": "gold_99",
                        "launch": True,
                        "config": settings({"slots": [8, 9, 10], "locks": {}}),
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Session-Token": srv_l.token},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_l:
                    urllib.request.urlopen(req_l, timeout=3)
                self.assertEqual(ctx_l.exception.code, 400)

        # 13) Codex v3 专项反例补充验证：
        # (a) #3 DUPLEX 0.90 th=1 thr=65 断笔 8 绝不通过 _has_hollow_zero
        d8 = np.zeros((44, 43), np.uint8)
        cv.putText(d8, "8", (9, 31), cv.FONT_HERSHEY_DUPLEX, 0.90, 255, 1, cv.LINE_AA)
        d8[20:23, 15:21] = 0
        _, d8_bw = cv.threshold(d8, 65, 255, cv.THRESH_BINARY)
        self.assertFalse(_has_hollow_zero(d8_bw))

        # (b) P0-01 分支 3 同格仍在场必须从 book.pending 中冻结清除，防止重启后跨轮 _carry_pending 再次卖出！
        clk_r = VirtualClock()
        cfg_r = settings({"slots": [9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        s_r = frame(occupied=[10])
        shop_r = ToyShop(clk_r, clk_r.sleep, initial=s_r)
        shop_r.taken = {10: "逻各斯"}
        ctl_r = Controller(shop_r, shop_r, shop_r, cfg_r, clock=clk_r, sleep=clk_r.sleep, mode="模拟")
        ctl_r.book.pending[10] = ("逻各斯", SELL)
        ctl_r._pending_sale = (10, "逻各斯", SELL)
        ctl_r._stage = "卖出干员"
        with self.assertRaises(Pause) as ctx_r:
            ctl_r._self_heal(Pause("卖出超时"), s_r)
        self.assertTrue(ctx_r.exception.fatal)
        self.assertNotIn(10, ctl_r.book.pending)
        self.assertIn(10, ctl_r._temp_protected)

        # (c) P1-02 仅设色键 LWA_COLORKEY 的实心穿透窗绝不放行！
        fake_api2 = object.__new__(WinAPI)
        fake_api2.ex_style = lambda hwnd, idx: (_WS_EX_TRANSPARENT | _WS_EX_LAYERED)
        def fake_colorkey(hwnd, p_key, p_alpha, p_flags):
            p_flags._obj.value = 0x00000001  # LWA_COLORKEY only
            return 1
        fake_api2.layered_attr = fake_colorkey
        fake_api2.class_name = lambda hwnd, buf, n: 0
        self.assertFalse(fake_api2._is_transparent_overlay(99, w.RECT(70, 318, 196, 362), 0, 0, 1680, 1004))

        # (d) P1-15 损坏 JSON 的 .hotfix_committed 或缺 app/version.py 绝不被接管！
        with TemporaryDirectory() as tmp:
            r_cor = Path(tmp)
            (r_cor / "runtime").mkdir()
            (r_cor / "runtime" / "main.py").write_text("# old\n", encoding="utf-8")
            (r_cor / "local" / "pending_runtime" / "app").mkdir(parents=True)
            (r_cor / "local" / "pending_runtime" / "main.py").write_text("# bad\n", encoding="utf-8")
            (r_cor / "local" / "pending_runtime" / "app" / "version.py").write_text('APP_VERSION="2.1.7"\n', encoding="utf-8")
            (r_cor / "local" / "pending_runtime" / ".hotfix_committed").write_text("{corrupt json", encoding="utf-8")
            self.assertFalse(launcher_entry.apply_pending_runtime(r_cor))
            for bad_meta in ('{"to_version": null}', '{"to_version": []}', '{"to_version": ""}'):
                (r_cor / "local" / "pending_runtime" / ".hotfix_committed").write_text(bad_meta, encoding="utf-8")
                self.assertFalse(launcher_entry.apply_pending_runtime(r_cor))
            self.assertEqual((r_cor / "runtime" / "main.py").read_text(encoding="utf-8"), "# old\n")

        # (e) P1-04 窗口临松手左移 110px 时，必须先撤回当前窗口安全空区再释放左键（绝不能先在 310,102 松手再移动！）
        from dataclasses import replace as _dc_rep
        from threading import Event as _Ev
        import platform_win as _pc
        from platform_win.native import WindowStopped as _WS, _MOUSE_LEFT as _ML
        from tests.test_win_input import FakeDesktop as _FD
        fapi = _FD()
        fwin = _pc.GameWindow(_Ev(), _api=fapi, fast_input=True)
        self.addCleanup(fwin.close)
        rel_pos = []
        orig_emit = fapi.emit
        def track_emit(k, down):
            if k == _ML and not down:
                rel_pos.append(fapi.position)
            return orig_emit(k, down)
        fapi.emit = track_emit
        orig_h = fwin._hold
        def shift_win_on_drop(ms):
            orig_h(ms)
            if ms == 26 and fapi.position == (-1400, 144):
                fapi.client = _dc_rep(fapi.client, left=fapi.client.left - 110)
        fwin._hold = shift_win_on_drop
        with self.assertRaises(_WS):
            fwin.drag(70, 10, 200, 102)
        self.assertEqual(len(rel_pos), 1)
        # 必须已撤回至新窗口左下角安全区，而非旧光标 (-1400, 144)！
        self.assertNotEqual(rel_pos[0], (-1400, 144))

        # (f) P0-01: w.key("X") 内部在释放后返回前触发急停异常，_pending_sale 已在发键前登记，绝不写入 _carry_pending！
        clk_x = VirtualClock()
        cfg_x = settings({"slots": [9, 10], "targets": [{"name": "逻各斯", "enabled": True, "action": SELL}]})
        s_x = frame(occupied=[10])
        shop_x = ToyShop(clk_x, clk_x.sleep, initial=s_x)
        shop_x.taken = {10: "逻各斯"}
        ctl_x = Controller(shop_x, shop_x, shop_x, cfg_x, clock=clk_x, sleep=clk_x.sleep, mode="模拟")
        ctl_x.book.pending[10] = ("逻各斯", SELL)
        shop_x.key = lambda k, ms=32: (_ for _ in ()).throw(_WS("已按 F9 停止。"))
        with self.assertRaises(_WS):
            ctl_x.sale(s_x, 10)
        self.assertEqual(ctl_x._pending_sale, (10, "逻各斯", SELL))


if __name__ == "__main__":
    unittest.main()
