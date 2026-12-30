"""现代本地桌面界面与开源头像缓存的离线单元测试。绝不联网或接触游戏窗口。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import urllib.error
import urllib.request

from app.avatars import (AvatarStore, HOT_OPERATORS, fallback_gear_svg, fallback_svg,
                         make_gear_icon_store, prts_avatar_url, prts_gear_url)
from app.rules import KEEP, SELL, STACK, settings
from app.service import catalog
from web_ui.server import WebAppServer


class FakeService:
    def __init__(self, cfg=None, *, offline=True):
        self.offline = offline
        self.cfg = settings(cfg)
        self.generation = 1
        self._busy = False
        self.calls = []
        self.messages = []

    def command(self, mode, config=None, **kw):
        self.calls.append((mode, config, kw))
        if mode == "clear_state" and config is not None:
            self.cfg = settings(config)
            self.messages.append(dict(initial=self.cfg["initial"], locks=self.cfg["locks"],
                                      slots=self.cfg["slots"], log="已清除"))
        elif mode == "save" and config is not None:
            self.cfg = settings(config)
            self.messages.append(dict(log="已保存"))

    def poll(self):
        out, self.messages = self.messages, []
        return out

    def stop(self):
        self.calls.append(("stop", None, {}))

    def calibration_state(self):
        return getattr(self, "_cal", {"manual": False, "bench_dx": 0, "gear_dx": 0, "shop_cal": None})

    def set_calibration(self, bench_dx, gear_dx=None):
        bdx = int(bench_dx)
        gdx = bdx if gear_dx is None else int(gear_dx)
        cur_shop = self.calibration_state().get("shop_cal")
        self._cal = {"manual": True, "bench_dx": bdx, "gear_dx": gdx, "shop_cal": cur_shop}
        self.messages.append(dict(calibration=self._cal, log="已手动锁定本局校位"))
        return dict(self._cal)

    def set_shop_calibration(self, shop_cal):
        cur = dict(self.calibration_state())
        cur["shop_cal"] = dict(shop_cal) if isinstance(shop_cal, dict) else None
        self._cal = cur
        self.messages.append(dict(calibration=self._cal, log="已保存商店绿框校位"))
        return dict(self._cal)

    def clear_calibration(self):
        self._cal = {"manual": False, "bench_dx": 0, "gear_dx": 0, "shop_cal": None}
        self.messages.append(dict(calibration=self._cal, bench_bg_slots=[], log="已恢复全自动校位"))
        return dict(self._cal)

    def grab_calibration_frame(self, fallback_path=None):
        p = Path(fallback_path) if fallback_path else None
        if not p or not p.is_file():
            raise ValueError("离线模式下请先上传一张本地游戏截图。")
        return {
            "path": str(p),
            "source": "file",
            "width": 1680,
            "height": 1004,
            "skin": "dark",
            "bench_dy": 0,
            "auto": {"bench_dx": -41, "gear_dx": -236},
            "calibration": self.calibration_state(),
        }

    def test_calibration_frame(self, path=None, *, shop_cal=None, bench_dx=None, gear_dx=None):
        return {
            "buttons_ok": True,
            "buttons_enabled": True,
            "free_ok": True,
            "money": 8,
            "cards": ["突袭手雷", "奥斯塔", "砾", "铃兰", "杰克", "逻各斯"],
            "active": [True] * 6,
            "at_base": [True] * 6,
            "aligned": True,
            "kind": "shop",
            "skin": "dark",
            "fail_reason": "",
        }


class TestAvatarStore(unittest.TestCase):
    def test_prts_url_and_offline_svg_fallback_and_disk_hit(self):
        url = prts_avatar_url("拜松")
        self.assertTrue(url.startswith("https://media.prts.wiki/b/b2/"))
        with TemporaryDirectory() as tmp:
            store = AvatarStore(tmp, offline=True)
            data, ctype = store.get("诗怀雅")
            self.assertEqual(ctype, "image/svg+xml")
            self.assertIn("诗", data.decode("utf-8"))
            self.assertEqual(store.cached_count(), 0)
            # 写入合法 PNG 缓存后直接命中本机文件，不发网络请求
            png_fake = b"\x89PNG\r\n\x1a\n" + b"0" * 300
            p = store._path("诗怀雅")
            p.write_bytes(png_fake)
            data2, ctype2 = store.get("诗怀雅")
            self.assertEqual(ctype2, "image/png")
            self.assertEqual(data2, png_fake)
            self.assertEqual(store.cached_count(), 1)
            store.close()
        self.assertIn(b"<svg", fallback_svg("逻各斯"))

    def test_gear_icon_store_prts_url_elite_strip_and_offline_fallback(self):
        url = prts_gear_url("谢拉格不融冰")
        self.assertTrue(url.startswith("https://media.prts.wiki/"))
        self.assertEqual(prts_gear_url("精锐·谢拉格不融冰"), url)
        self.assertIn(b"<svg", fallback_gear_svg("精锐·谢拉格不融冰"))
        with TemporaryDirectory() as tmp:
            gstore = make_gear_icon_store(tmp, offline=True)
            data, ctype = gstore.get("精锐·谢拉格不融冰")
            self.assertEqual(ctype, "image/svg+xml")
            png_fake = b"\x89PNG\r\n\x1a\n" + b"1" * 300
            gstore._path("谢拉格不融冰").write_bytes(png_fake)
            data2, ctype2 = gstore.get("精锐·谢拉格不融冰")
            self.assertEqual(ctype2, "image/png")
            self.assertEqual(data2, png_fake)
            gstore.close()


class TestWebAppServer(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.svc = FakeService(dict(
            targets=[{"name": "锏", "enabled": True, "action": KEEP}],
            earn_mode="mix", low=15, high=70,
            slots=[5, 6, 8, 9, 10], initial={"10": "诗怀雅"}, locks={"7": "阿米娅"},
        ), offline=True)
        self.avatars = AvatarStore(Path(self.tmp.name) / "avatars", offline=True)
        self.gear_icons = make_gear_icon_store(Path(self.tmp.name) / "gear_icons", offline=True)
        self.server = WebAppServer(
            self.svc, self.svc.cfg, catalog("operators"), catalog("items"),
            port=0, avatar_store=self.avatars, gear_icon_store=self.gear_icons,
        )
        self.url = self.server.start()
        self.addCleanup(self.server.close)

    def _get(self, path):
        with urllib.request.urlopen(self.url + path.lstrip("/"), timeout=5) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()

    def _post(self, path, payload, *, token=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Session-Token"] = token
        req = urllib.request.Request(
            self.url + path.lstrip("/"),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))

    def test_static_pages_bootstrap_and_avatar_endpoint(self):
        st, ctype, html = self._get("/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", ctype)
        html_text = html.decode("utf-8")
        self.assertIn(f'window.__SESSION_TOKEN__ = "{self.server.token}"', html_text)
        self.assertIn("卫戍运营", html_text)
        self.assertIn('id="compact-hud"', html_text)
        self.assertIn('id="pause-recovery-card"', html_text)
        self.assertIn('type="module" src="/static/app.js"', html_text)

        for asset in (
            "static/styles.css",
            "static/state.js",
            "static/board.js",
            "static/targets.js",
            "static/strategy.js",
            "static/pickers.js",
            "static/app.js",
        ):
            st_a, _, body = self._get(asset)
            self.assertEqual(st_a, 200)
            self.assertGreater(len(body), 500)

        st_b, _, raw = self._get("api/bootstrap")
        self.assertEqual(st_b, 200)
        boot = json.loads(raw.decode("utf-8"))
        self.assertTrue(boot["offline"])
        self.assertEqual(boot["config"]["earn_mode"], "mix")
        self.assertGreater(len(boot["operators"]), 400)
        self.assertTrue(set(HOT_OPERATORS[:5]).issubset(set(boot["hot_operators"])))
        self.assertTrue(boot["boot_id"])
        meta = boot["operator_meta"]
        self.assertEqual(len(meta), len(boot["operators"]))
        self.assertEqual((meta["诗怀雅"]["rarity"], meta["诗怀雅"]["tier"]), (5, 3))
        self.assertIn("炎", meta["诗怀雅"]["bonds"])
        self.assertEqual((meta["黍"]["rarity"], meta["黍"]["tier"]), (6, 5))
        self.assertEqual(meta["黍"]["gain_bonds"], ["炎", "远见"])
        self.assertEqual((meta["逻各斯"]["rarity"], meta["逻各斯"]["tier"]), (6, 6))
        self.assertEqual(set(meta["逻各斯"]["gain_bonds"]), {"奥术", "远见"})
        self.assertEqual((meta["锏"]["rarity"], meta["锏"]["tier"]), (6, 6))
        self.assertEqual(set(meta["锏"]["gain_bonds"]), {"卡西米尔", "谢拉格", "莱塔尼亚"})

        self.assertEqual(len(boot["bonds"]), 25)
        bond_names = {b["name"] for b in boot["bonds"]}
        self.assertTrue({"炎", "投资人", "奇迹", "远见", "谢拉格"}.issubset(bond_names))
        # 10 个阵营大盟约必须全部排在 15 个小盟约之前
        self.assertEqual([b["group"] for b in boot["bonds"][:10]], ["major"] * 10)
        self.assertEqual([b["group"] for b in boot["bonds"][10:]], ["minor"] * 15)
        self.assertEqual([s["id"] for s in boot["strategies"]], ["gold_99", "stack_999", "ban_yan_999"])
        stacker_names = {s["name"] for s in boot["stackers"]}
        self.assertEqual(len(boot["stackers"]), 15)
        self.assertTrue({"锏", "逻各斯", "黍", "仇白"}.issubset(stacker_names))

        st_av, av_type, av_body = self._get("api/avatar?name=%E9%94%8F&fetch=0")
        self.assertEqual(st_av, 200)
        self.assertEqual(av_type, "image/svg+xml")
        self.assertIn(b"<svg", av_body)

    def test_custom_hot_operators_and_restart_command(self):
        updated = settings(self.svc.cfg)
        updated["hot_operators"] = ["锏", "诗怀雅", "锏", "黍"]
        st, body = self._post("api/config", {"config": updated}, token=self.server.token)
        self.assertEqual(st, 200)
        self.assertEqual(body["state"]["config"]["hot_operators"], ["锏", "诗怀雅", "黍"])

        self.assertFalse(self.server.restart_event.is_set())
        st_r, body_r = self._post("api/command", {
            "mode": "restart",
            "config": body["state"]["config"],
        }, token=self.server.token)
        self.assertEqual(st_r, 200)
        self.assertTrue(body_r["restarting"])
        self.assertEqual(body_r["boot_id"], self.server.boot_id)
        self.assertTrue(self.server.restart_event.is_set())
        self.assertEqual(self.svc.calls[-1][0], "stop")

    def test_post_requires_session_token_and_handles_config_and_clear_state(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("api/config", {"config": self.svc.cfg}, token="wrong")
        self.assertEqual(ctx.exception.code, 403)

        updated = settings(self.svc.cfg)
        updated["earn_mode"] = "mix"
        updated["low"] = 18
        updated["high"] = 75
        st, body = self._post("api/config", {"config": updated}, token=self.server.token)
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["state"]["config"]["low"], 18)
        self.assertEqual(self.svc.calls[-1][0], "save")

        # 清空状态接口
        cleared_cfg = settings(updated)
        cleared_cfg["locks"] = {}
        cleared_cfg["initial"] = {}
        cleared_cfg["slots"] = [5, 6, 7, 8, 9, 10]
        st2, body2 = self._post("api/command", {
            "mode": "clear_state",
            "config": cleared_cfg,
            "slots": [7],
            "message": "已清空",
        }, token=self.server.token)
        self.assertEqual(st2, 200)
        self.assertEqual(body2["state"]["config"]["locks"], {})
        self.assertEqual(body2["state"]["config"]["initial"], {})
        self.assertIn(7, body2["state"]["config"]["slots"])

    def test_auto_cleared_slots_event_propagates_to_state(self):
        self.svc.messages.append(dict(
            initial={}, locks={}, auto_cleared_slots=[7],
            log="只读识别确认 7 号格已变空",
        ))
        _, _, raw = self._get("api/state")
        st = json.loads(raw.decode("utf-8"))
        self.assertEqual(st["config"]["locks"], {})
        self.assertEqual(st["auto_cleared_slots"], [7])
        self.assertIn(7, st["config"]["slots"])

    def test_gear_holders_config_save_and_overlap_rejection(self):
        updated = settings(self.svc.cfg)
        updated["slots"] = [5, 6, 8, 9, 10]
        updated["gear_holders"] = {"2": 1, "3": 0}
        updated["gear_holder_items"] = {"2": ["变形同构体"]}
        st, body = self._post("api/config", {"config": updated}, token=self.server.token)
        self.assertEqual(st, 200)
        self.assertEqual(body["state"]["config"]["gear_holders"], {"2": 1, "3": 0})
        self.assertEqual(body["state"]["config"]["gear_holder_items"], {"2": ["变形同构体"]})

        bad = settings(updated)
        bad["slots"] = [2, 5, 6]
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("api/config", {"config": bad}, token=self.server.token)
        self.assertEqual(ctx.exception.code, 400)

    def test_one_click_strategies_apply_and_preflight_event(self):
        # 策略 1：一键 99 金币（保留原槽位/锁格，仅覆盖运营目标和停机阈值）
        st1, body1 = self._post("api/command", {
            "mode": "apply_strategy",
            "strategy_id": "gold_99",
            "launch": False,
        }, token=self.server.token)
        self.assertEqual(st1, 200)
        c1 = body1["config"]
        self.assertEqual(c1["strategy"], "gold_99")
        self.assertEqual(c1["earn_mode"], "focus")
        self.assertEqual(c1["stop_money"], 99)
        self.assertEqual([r["name"] for r in c1["earn_targets"]], ["诗怀雅", "黍", "逻各斯"])
        self.assertEqual(c1["slots"], [5, 6, 8, 9, 10])
        self.assertEqual(c1["locks"], {"7": "阿米娅"})

        # 策略 2：一键 999 叠层（6 阶锏自动开启 5→6 自动升本；5 阶黍默认不自动升 6）
        st2, body2 = self._post("api/command", {
            "mode": "apply_strategy",
            "strategy_id": "stack_999",
            "stackers": ["锏"],
            "upgrade_buffer": 20,
            "stop_elites": 5,
            "launch": False,
        }, token=self.server.token)
        self.assertEqual(st2, 200)
        c2 = body2["config"]
        self.assertEqual(c2["strategy"], "stack_999")
        self.assertTrue(c2["auto_upgrade_6"])
        self.assertEqual(c2["upgrade_buffer"], 20)
        self.assertEqual(c2["stop_elites"], 5)
        self.assertTrue(c2["stop_bond_999"])
        self.assertEqual([r["name"] for r in c2["targets"]], ["锏"])

        st2b, body2b = self._post("api/command", {
            "mode": "apply_strategy",
            "strategy_id": "stack_999",
            "stackers": ["黍"],
            "launch": False,
        }, token=self.server.token)
        self.assertEqual(st2b, 200)
        self.assertFalse(body2b["config"]["auto_upgrade_6"])

        # 策略 3：ban 炎一键 999 叠层（仅逻各斯赚差价，禁止自动升 6）
        st3, body3 = self._post("api/command", {
            "mode": "apply_strategy",
            "strategy_id": "ban_yan_999",
            "stackers": ["锏"],
            "launch": False,
        }, token=self.server.token)
        self.assertEqual(st3, 200)
        c3 = body3["config"]
        self.assertEqual(c3["strategy"], "ban_yan_999")
        self.assertFalse(c3["auto_upgrade_6"])
        self.assertEqual([r["name"] for r in c3["earn_targets"]], ["逻各斯"])
        self.assertEqual(c3["low"], 10)
        self.assertEqual(c3["vision_warmup"], 150)

        # 离线模式下 launch=True 必须拒绝
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("api/command", {
                "mode": "apply_strategy",
                "strategy_id": "gold_99",
                "launch": True,
            }, token=self.server.token)
        self.assertEqual(ctx.exception.code, 400)

        # preflight 事件透传到 /api/state
        self.svc.messages.append(dict(
            preflight={"strategy_id": "gold_99", "checks": [{"level": "ok", "text": "商店本数已确认：5 本"}]},
        ))
        _, _, raw = self._get("api/state")
        st = json.loads(raw.decode("utf-8"))
        self.assertEqual(st["preflight_seq"], 1)
        self.assertEqual(st["preflight"]["strategy_id"], "gold_99")

    def test_estimate_endpoint_and_beacon_config_roundtrip(self):
        _, _, raw_b = self._get("api/bootstrap")
        boot = json.loads(raw_b.decode("utf-8"))
        self.assertEqual(len(boot["estimate_presets"]), 4)

        # 测算接口：勾选雪猎冲谢拉格/精准、以及策略 1 / ban 炎策略 3
        st_e, body_e = self._post("api/estimate", {
            "strategy_id": "stack_999",
            "stackers": ["锏", "雪猎", "哈洛德"],
            "shop_level": 6,
            "start_money": 12,
        }, token=self.server.token)
        self.assertEqual(st_e, 200)
        est = body_e["estimate"]
        self.assertEqual(len(est["compare_vision"]), 2)
        self.assertEqual(est["per_bond"][0]["bond"], "谢拉格")
        self.assertEqual(set(est["per_bond"][0]["operators"]), {"锏", "雪猎", "哈洛德"})

        st_g, body_g = self._post("api/estimate", {
            "strategy_id": "gold_99",
            "shop_level": 5,
            "start_money": 20,
        }, token=self.server.token)
        self.assertEqual(st_g, 200)
        self.assertEqual(body_g["estimate"]["kind"], "gold_99")

        # 联机信标批发配置保存与非法校验
        updated = settings(self.svc.cfg)
        updated["beacon_enabled"] = True
        updated["beacon_min_money"] = 45
        updated["beacon_max_stock"] = 2
        updated["beacon_hold_without"] = False
        updated["beacon_targets"] = [{"name": "缪尔赛思", "enabled": True, "quota": 3, "sent": 0}]
        st_c, body_c = self._post("api/config", {"config": updated}, token=self.server.token)
        self.assertEqual(st_c, 200)
        self.assertTrue(body_c["state"]["config"]["beacon_enabled"])
        self.assertEqual(body_c["state"]["config"]["beacon_targets"][0]["name"], "缪尔赛思")

        bad = settings(updated)
        bad["beacon_max_stock"] = 4
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("api/config", {"config": bad}, token=self.server.token)
        self.assertEqual(ctx.exception.code, 400)

    def test_speed_mode_mimic_toggle_and_inline_keep_quantity_config(self):
        updated = settings(self.svc.cfg)
        self.assertEqual(updated["speed_mode"], "fast")
        self.assertTrue(updated["use_mimic_gear"])
        updated["speed_mode"] = "steady"
        updated["use_mimic_gear"] = False
        updated["keep"] = {"谢拉格不融冰": 4, "变形同构体": 6}
        st, body = self._post("api/config", {"config": updated}, token=self.server.token)
        self.assertEqual(st, 200)
        self.assertEqual(body["state"]["config"]["speed_mode"], "steady")
        self.assertFalse(body["state"]["config"]["use_mimic_gear"])
        self.assertEqual(body["state"]["config"]["keep"], {"谢拉格不融冰": 4, "变形同构体": 6})

        bad_speed = settings(updated)
        bad_speed["speed_mode"] = "turbo_invalid"
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("api/config", {"config": bad_speed}, token=self.server.token)
        self.assertEqual(ctx.exception.code, 400)

        bad_keep = settings(updated)
        bad_keep["keep"] = {"谢拉格不融冰": 15, "变形同构体": 10}
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            self._post("api/config", {"config": bad_keep}, token=self.server.token)
        self.assertEqual(ctx2.exception.code, 400)

    def test_item_meta_gear_icon_endpoint_and_buy_gear_config_roundtrip(self):
        _, _, raw_b = self._get("api/bootstrap")
        boot = json.loads(raw_b.decode("utf-8"))
        imeta = boot["item_meta"]
        self.assertEqual(len(imeta), 88)
        self.assertEqual(sum(1 for v in imeta.values() if v.get("in_shop")), 70)
        self.assertTrue(imeta["谢拉格不融冰"]["can_merge"])
        self.assertEqual(imeta["谢拉格不融冰"]["tier"], 4)
        self.assertFalse(imeta["变形同构体"]["can_merge"])
        self.assertEqual(imeta["变形同构体"]["tier"], 6)

        st_i, ctype_i, body_i = self._get("api/gear_icon?name=%E8%B0%A2%E6%8B%89%E6%A0%BC%E4%B8%8D%E8%9E%8D%E5%86%B0&fetch=0")
        self.assertEqual(st_i, 200)
        self.assertEqual(ctype_i, "image/svg+xml")
        self.assertIn(b"<svg", body_i)

        updated = settings(self.svc.cfg)
        self.assertFalse(updated["buy_gear_enabled"])
        self.assertEqual(updated["buy_gear_min_money"], 20)
        updated["keep"] = {"谢拉格不融冰": 1, "变形同构体": 2}
        updated["buy_gear_enabled"] = True
        updated["buy_gear_min_money"] = 25
        # 含不在 keep 中的项及专属消耗品信标，保存后应自动清理
        updated["buy_keep"] = ["谢拉格不融冰", "变形同构体", "不存在装备", "信标"]
        st, body = self._post("api/config", {"config": updated}, token=self.server.token)
        self.assertEqual(st, 200)
        cfg_out = body["state"]["config"]
        self.assertTrue(cfg_out["buy_gear_enabled"])
        self.assertEqual(cfg_out["buy_gear_min_money"], 25)
        self.assertEqual(cfg_out["buy_keep"], ["谢拉格不融冰", "变形同构体"])

        # 本局空地板底样事件透传与 learn_floor 命令路由
        self.svc.messages.append(dict(bench_bg_slots=[4, 5, 6, 7], log="已学习当前地图空位地板底样"))
        _, _, raw_s = self._get("api/state")
        st_s = json.loads(raw_s.decode("utf-8"))
        self.assertEqual(st_s["bench_bg_slots"], [4, 5, 6, 7])
        st_lf, _ = self._post("api/command", {"mode": "learn_floor"}, token=self.server.token)
        self.assertEqual(st_lf, 200)
        self.assertEqual(self.svc.calls[-1][0], "learn_floor")

        # 2 点可视化校位接口（抓图、读图、锁定、恢复自动）
        with TemporaryDirectory() as tmp:
            fake_png = Path(tmp) / "calib.png"
            fake_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 120)
            self.server.state.preview_path = str(fake_png)
            st_g, body_g = self._post("api/calibrate/grab", {}, token=self.server.token)
            self.assertEqual(st_g, 200)
            self.assertEqual(body_g["auto"], {"bench_dx": -41, "gear_dx": -236})
            st_img, ctype_img, raw_img = self._get("api/calibrate_image")
            self.assertEqual(st_img, 200)
            self.assertEqual(ctype_img, "image/png")
            self.assertTrue(raw_img.startswith(b"\x89PNG"))

        st_a, body_a = self._post("api/calibrate/apply", {"bench_dx": -43, "gear_dx": -238}, token=self.server.token)
        self.assertEqual(st_a, 200)
        self.assertEqual(body_a["state"]["calibration"], {"manual": True, "bench_dx": -43, "gear_dx": -238, "shop_cal": None})

        shop_payload = {"w": 2560, "h": 1440, "x1": 640, "y1": 1350, "x6": 2080, "y6": 1350, "rx": 2410, "ry": 968}
        st_sc, body_sc = self._post("api/calibrate/apply", {"apply_bench": False, "shop_cal": shop_payload}, token=self.server.token)
        self.assertEqual(st_sc, 200)
        self.assertEqual(body_sc["state"]["calibration"]["shop_cal"], shop_payload)

        st_tc, body_tc = self._post("api/calibrate/test", {"shop_cal": shop_payload}, token=self.server.token)
        self.assertEqual(st_tc, 200)
        self.assertTrue(body_tc["result"]["buttons_ok"] and body_tc["result"]["free_ok"])
        self.assertEqual(body_tc["result"]["money"], 8)

        st_r, body_r = self._post("api/calibrate/apply", {"reset": True}, token=self.server.token)
        self.assertEqual(st_r, 200)
        self.assertEqual(body_r["state"]["calibration"], {"manual": False, "bench_dx": 0, "gear_dx": 0, "shop_cal": None})


if __name__ == "__main__":
    unittest.main()
