"""Wave 2 离线验证：一键脱敏排障摘要/包、100% UI 缩放自动预警、策略配置安全分享与 HTTP 接口鉴权。"""
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import zipfile

import cv2 as cv
import numpy as np

from app.diagnostics import build_diag_bundle_zip, build_diag_summary, sanitize_config, scrub_text
from app.rules import KEEP, SELL, STACK, settings
from app.share import SHARE_FIELDS, SHARE_SCHEMA, export_share_config, import_share_config
from tests.test_web_ui import FakeService
from vision import Vision
from vision.features import buttons
from vision.geometry import BAND, band, normalize
from web_ui.server import WebAppServer


class DiagnosticsScrubTests(unittest.TestCase):
    def test_scrub_text_removes_user_paths_unc_and_tokens(self):
        raw = (
            r"读取 C:\Users\SecretAlice\Desktop\GarrisonAssistant\local\config.json 失败；"
            r"空格目录 C:\Users\Alice Smith\Desktop\shot.png 和 C:\Users\BareUser；"
            r"项目目录 D:\AI Production\app\config.json；"
            r"网络路径 \\192.168.1.9\share\secret.txt；"
            '{"X-Session-Token": "quotedSecret999", "api_token": "tok888"} '
            "Authorization: Bearer eyJtopsecret123; token='singleQuoted777' /Users/Bob/test.png"
        )
        cleaned = scrub_text(raw)
        for leaked in ("SecretAlice", "Alice", "Smith", "BareUser", "AI Production",
                       "192.168.1.9", "quotedSecret999", "tok888", "eyJtopsecret123",
                       "singleQuoted777", "Bob"):
            self.assertNotIn(leaked, cleaned, f"脱敏遗漏: {leaked} -> {cleaned}")
        self.assertIn("config.json", cleaned)
        self.assertIn("<已脱敏>", cleaned)
        # 校验结构化字段模糊键名脱敏 + 新鲜 vdiag 优先覆盖旧 readout
        _, diag_state = build_diag_summary(
            {
                "readout": {"ui_scale_suspected_100": True, "fail_reason": "旧缩放告警"},
                "diagnosis": {"x-session-token": "abc", "access_token": "xyz", "reason": "正常停机"},
            },
            app_version="2.1.10",
            service_diag={"ui_scale_suspected_100": False, "fail_reason": ""},
        )
        self.assertFalse(diag_state["ui_scale_suspected_100"])
        self.assertEqual(diag_state["diagnosis"]["x-session-token"], "<已脱敏>")
        self.assertEqual(diag_state["diagnosis"]["access_token"], "<已脱敏>")

    def test_bundle_zip_includes_sanitized_files_and_blocks_outside_preview(self):
        with TemporaryDirectory() as tmp, TemporaryDirectory() as outside:
            diag_dir = Path(tmp) / "diag"
            diag_dir.mkdir()
            (diag_dir / "run_20270101_001.json").write_text(
                json.dumps({"path": r"C:\Users\HiddenUser\run.png", "token": "secret123", "ok": True}),
                encoding="utf-8",
            )
            outside_png = Path(outside) / "evil.png"
            outside_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 64)
            snap = {
                "app_version": "2.1.10",
                "offline": False,
                "status": r"已暂停：读取 C:\Users\HiddenUser\foo.png 失败",
                "status_error": True,
                "readout": {
                    "kind": "unknown",
                    "stable": False,
                    "client_size": [1920, 1080],
                    "ui_scale_suspected_100": True,
                    "fail_reason": "检测到游戏内 UI 缩放疑似为 100%",
                },
                "config": settings({
                    "targets": [{"name": "锏", "enabled": True, "action": STACK}],
                    "locks": {"1": "逻各斯"},
                }),
                "logs": [{"t": "19:00:00", "kind": "error", "text": r"打开 D:\Private\demo.png 失败"}],
            }
            fname, zbytes = build_diag_bundle_zip(
                snap,
                app_version="2.1.10",
                diag_dir=diag_dir,
                preview_path=outside_png,
                allowed_preview_roots=(diag_dir,),
                service_diag={"skin": "dark", "buttons_enabled": False, "ui_scale_suspected_100": True},
            )
            self.assertTrue(fname.startswith("garrison_diag_") and fname.endswith(".zip"))
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(names, {"diag_summary.txt", "diag_state.json", "latest_run.json"})
                self.assertNotIn("latest_preview.png", names)
                summary = zf.read("diag_summary.txt").decode("utf-8")
                self.assertIn("UI 缩放疑似为 100%", summary)
                self.assertNotIn("HiddenUser", summary)
                self.assertNotIn("Private", summary)
                run_data = json.loads(zf.read("latest_run.json").decode("utf-8"))
                self.assertEqual(run_data["token"], "<已脱敏>")
                self.assertNotIn("HiddenUser", run_data["path"])

            # 合法目录内的 PNG 正常打入排障包
            good_png = diag_dir / "preview_20270101_001.png"
            good_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"G" * 80)
            _, zbytes2 = build_diag_bundle_zip(
                snap, app_version="2.1.10", diag_dir=diag_dir, preview_path=good_png, allowed_preview_roots=(diag_dir,)
            )
            with zipfile.ZipFile(io.BytesIO(zbytes2), "r") as zf:
                self.assertIn("latest_preview.png", zf.namelist())


class ShareConfigTests(unittest.TestCase):
    def test_export_import_preserves_local_state_and_resets_beacon_sent(self):
        author_cfg = settings({
            "strategy": "stack_999",
            "targets": [{"name": "逻各斯", "enabled": True, "action": STACK}, {"name": "锏", "enabled": True, "action": KEEP}],
            "bond_caps": {"奥术": 999, "远见": 420},
            "keep": {"谢拉格不融冰": 2},
            "buy_keep": ["谢拉格不融冰"],
            "buy_gear_enabled": True,
            "auto_upgrade_6": True,
            "upgrade_buffer": 22,
            "beacon_enabled": True,
            "beacon_targets": [{"name": "逻各斯", "enabled": True, "quota": 3, "sent": 2}],
            # 以下本机专属状态绝不能被导出
            "slots": [6, 7, 8],
            "locks": {"1": "可露希尔"},
            "initial": {"6": "逻各斯"},
            "gear_holders": {"2": 1},
            "start_hotkey": "F6",
            "stop_hotkey": "F7",
            "refresh_key": "Q",
            "sell_key": "Z",
            "shop_cal": {"w": 1920, "h": 1080, "x1": 400, "y1": 900, "x6": 1500, "y6": 900},
        })
        shared = export_share_config(author_cfg, app_version="2.1.10")
        self.assertEqual(shared["schema"], SHARE_SCHEMA)
        for private_key in ("slots", "locks", "initial", "gear_holders", "start_hotkey",
                            "stop_hotkey", "refresh_key", "sell_key", "shop_cal", "bench_slot_dx"):
            self.assertNotIn(private_key, shared["config"])
        self.assertEqual(shared["config"]["beacon_targets"][0]["sent"], 0)

        # 接收者自己的本地锁格/热键/校位必须纹丝不动
        receiver_cfg = settings({
            "slots": [5, 6, 7, 8, 9, 10],
            "locks": {"3": "夕"},
            "initial": {"5": "诗怀雅"},
            "gear_holders": {"4": 2},
            "start_hotkey": "HOME",
            "stop_hotkey": "END",
            "refresh_key": "R",
            "sell_key": "C",
            "shop_cal": {"w": 2560, "h": 1440, "x1": 600, "y1": 1300, "x6": 2100, "y6": 1300},
        })
        # 即使恶意在 JSON 中夹带 locks / stop_hotkey，导入也必须忽略
        tampered = json.loads(json.dumps(shared, ensure_ascii=False))
        tampered["config"]["locks"] = {"9": "恶作剧"}
        tampered["config"]["stop_hotkey"] = "F1"

        merged, report = import_share_config(
            receiver_cfg,
            json.dumps(tampered, ensure_ascii=False),
            valid_operators=["逻各斯", "锏", "诗怀雅", "黍", "夕"],
            valid_items=["谢拉格不融冰"],
        )
        self.assertEqual(merged["strategy"], "stack_999")
        self.assertEqual(merged["bond_caps"], {"奥术": 999, "远见": 420})
        self.assertEqual(merged["keep"], {"谢拉格不融冰": 2})
        self.assertEqual(merged["slots"], [5, 6, 7, 8, 9, 10])
        self.assertEqual(merged["locks"], {"3": "夕"})
        self.assertEqual(merged["initial"], {"5": "诗怀雅"})
        self.assertEqual(merged["gear_holders"], {"4": 2})
        self.assertEqual(merged["start_hotkey"], "HOME")
        self.assertEqual(merged["stop_hotkey"], "END")
        self.assertEqual(merged["refresh_key"], "R")
        self.assertEqual(merged["sell_key"], "C")
        self.assertEqual(merged["shop_cal"]["w"], 2560)
        self.assertEqual(set(report["ignored_fields"]), {"locks", "stop_hotkey"})
        self.assertEqual(report["targets_enabled"], 2)

    def test_import_rejects_bad_schema_unknown_op_and_oversized(self):
        base = settings()
        with self.assertRaises(ValueError):
            import_share_config(base, "{bad json")
        with self.assertRaises(ValueError):
            import_share_config(base, {"schema": "other-v1", "config": {}})
        with self.assertRaises(ValueError):
            import_share_config(
                base,
                {"schema": SHARE_SCHEMA, "config": {"targets": [{"name": "不存在干员", "enabled": True, "action": SELL}]}},
                valid_operators=["逻各斯", "锏"],
            )
        with self.assertRaises(ValueError):
            import_share_config(base, " " * (70 * 1024))


class WebWave2EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.diag_dir = Path(self.tmp.name) / "diag"
        self.diag_dir.mkdir()
        self.svc = FakeService(dict(
            targets=[{"name": "锏", "enabled": True, "action": STACK}],
            locks={"1": "逻各斯"},
            slots=[6, 7, 8],
            start_hotkey="F6",
            stop_hotkey="F7",
        ))
        self.svc.diag_dir = self.diag_dir
        self.svc.last_vision_diag = lambda: {"skin": "dark", "buttons_enabled": True, "ui_scale_suspected_100": False}
        self.srv = WebAppServer(
            self.svc, self.svc.cfg,
            operators=["锏", "逻各斯", "诗怀雅", "黍", "夕"],
            items=["谢拉格不融冰"],
            port=0,
        )
        self.srv.start()
        self.addCleanup(self.srv.close)

    def _post(self, path, payload=None, *, token=None):
        body = json.dumps(payload if payload is not None else {}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Session-Token"] = token
        req = urllib.request.Request(self.srv.url + path, data=body, headers=headers, method="POST")
        return urllib.request.urlopen(req, timeout=5)

    def test_auth_required_on_all_wave2_endpoints(self):
        for path in ("/api/diag/summary", "/api/diag/bundle", "/api/config/export_share", "/api/config/import_share"):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self._post(path, {}, token=None)
                self.assertEqual(ctx.exception.code, 403)

    def test_diag_summary_and_bundle_and_share_roundtrip(self):
        with self._post("/api/diag/summary", {}, token=self.srv.token) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertIn("卫戍小助手排障摘要", data["summary"])
        self.assertEqual(data["diag"]["vision_diag"]["skin"], "dark")

        with self._post("/api/diag/bundle", {}, token=self.srv.token) as resp:
            self.assertEqual(resp.headers.get("Content-Type"), "application/zip")
            self.assertTrue(resp.headers.get("X-Diag-Filename", "").endswith(".zip"))
            zbytes = resp.read()
        with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
            self.assertIn("diag_summary.txt", zf.namelist())
            self.assertIn("diag_state.json", zf.namelist())

        with self._post("/api/config/export_share", {}, token=self.srv.token) as resp:
            exp = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(exp["ok"])
        self.assertEqual(exp["share"]["schema"], SHARE_SCHEMA)

        # 修改导入内容并在导入后确认本机 locks/hotkeys 仍保留
        modified = json.loads(exp["text"])
        modified["config"]["targets"] = [{"name": "逻各斯", "enabled": True, "action": STACK}]
        modified["config"]["keep"] = {"谢拉格不融冰": 1}
        with self._post("/api/config/import_share", {"text": json.dumps(modified)}, token=self.srv.token) as resp:
            imp = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["state"]["config"]["locks"], {"1": "逻各斯"})
        self.assertEqual(imp["state"]["config"]["stop_hotkey"], "F7")
        self.assertEqual(imp["state"]["config"]["targets"][0]["name"], "逻各斯")

        # 验证付费卡（无青绿笔画，仅有极微弱 G-R 噪点）绝不会生成被拉成高对比的 jade 二值图
        from vision import _choice_retry_crops
        paid_tight = np.full((46, 44, 3), (40, 42, 40), dtype=np.uint8)
        paid_tight[10:36, 12:32] = (30, 180, 210)  # 金黄数字（R > G）
        wide_stub = np.zeros((44, 43, 3), dtype=np.uint8)
        crops = list(_choice_retry_crops(paid_tight, wide_stub))
        self.assertEqual(len(crops), 1, "无真实青绿笔画时不应产出 jade Otsu 二值图")

        # 运行中禁止导入
        self.svc.is_busy = lambda: True
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/api/config/import_share", {"text": exp["text"]}, token=self.srv.token)
        self.assertEqual(ctx.exception.code, 409)

        # 未排空的后台消息（如刚结束一轮更新了 locks）在导入分享前必须先 drain，避免覆盖新锁格
        self.svc.is_busy = lambda: False
        self.svc.messages.append({"locks": {"2": "可露希尔"}})
        with self._post("/api/config/import_share", {"text": exp["text"]}, token=self.srv.token) as resp:
            imp2 = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(imp2["state"]["config"]["locks"], {"2": "可露希尔"})


@unittest.skipUnless(os.environ.get("CODEX_REAL_FRAMES"), "需指定原图目录 CODEX_REAL_FRAMES")
class UiScale100DetectionTests(unittest.TestCase):
    @staticmethod
    def _synth_100(raw, origin, size):
        frame = normalize(raw, origin=origin, size=size)
        h, w = frame.shape[:2]
        ax, ay = 1680 - BAND[0], 1004 - BAND[1]
        k = 100.0 / 90.0
        m = np.array([[k, 0, ax * (1 - k)], [0, k, ay * (1 - k)]], dtype=np.float32)
        warped = cv.warpAffine(frame, m, (w, h), flags=cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)
        # 放回标准 1680x1004 画布以经由完整 Vision.scan 测试
        canvas = np.zeros((1004, 1680, 3), dtype=np.uint8)
        canvas[BAND[1]:BAND[3], BAND[0]:BAND[2]] = warped
        return canvas

    def test_zero_false_positive_on_all_32_real_90pct_frames(self):
        folder = Path(os.environ["CODEX_REAL_FRAMES"])
        v = Vision()
        for f in sorted(folder.glob("*.png")):
            raw = cv.imdecode(np.fromfile(f, np.uint8), cv.IMREAD_COLOR)
            sz = (2560, 1440) if raw.shape[1] == 2329 else raw.shape[1::-1]
            origin = band(sz)[:2] if raw.shape[1] == 2329 else (0, 0)
            v.scan(raw, origin=origin, size=sz, fast=False)
            self.assertFalse(v.last_diag.get("ui_scale_suspected_100"), f.stem)

    def test_detects_100pct_scale_on_real_shop_frames(self):
        folder = Path(os.environ["CODEX_REAL_FRAMES"])
        v = Vision()
        for stem in ("ursus_shine_a_t450", "ursus_jian_as_tong_173753", "gear_round14_980p5s"):
            raw = cv.imdecode(np.fromfile(folder / f"{stem}.png", np.uint8), cv.IMREAD_COLOR)
            canvas100 = self._synth_100(raw, (0, 0), raw.shape[1::-1])
            sc = v.scan(canvas100, fast=False)
            self.assertFalse(sc.aligned, stem)
            self.assertTrue(v.last_diag.get("ui_scale_suspected_100"), (stem, v.last_diag))
            self.assertIn("UI 缩放疑似为 100%", v.last_diag["fail_reason"])
