"""旧版尾帧、串槽、补员及停止竞争的回归。所有动作只写入模拟对象。"""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from app.rules import Pause, SELL, KEEP, STACK, equipment_excess, format_elite
from app.simulator import frame
from app.service import Service, catalog_item_meta
from tests.test_core import cards, cfg, choice, ctl


class AnimationChecks(TestCase):
    def test_fade_cannot_pass_as_new_shop(self):
        for remaining in (1, 3, 5, 6):
            r,w=ctl()
            old=w.grab
            def fade(rect=None):
                if w.refresh_start is None:
                    return old(rect)
                w.sleep(.012)
                elapsed=w.clock()-w.refresh_start
                return replace(w.s,aligned=elapsed>.120,signature="渐暗",
                               cards=w.s.cards[:remaining]+("",)*(6-remaining))
            w.grab=fade
            with self.assertRaises(Pause):
                r.run()
            self.assertEqual([e[1] for e in w.trace],["D"])
            self.assertEqual(r.stats.report()["unconfirmed_d"],1)

    def test_rising_but_partial_install_fails(self):
        r,w=ctl()
        old=w.grab
        def partial(rect=None):
            s=old(rect)
            if w.serial and s.aligned:
                return replace(s,cards=("",*s.cards[1:]))
            return s
        w.grab=partial
        with self.assertRaises(Pause):
            r.run()
        self.assertEqual([e[1] for e in w.trace],["D"])

    def test_no_during_confirmation(self):
        for mode in ("refresh","start"):
            r,w=ctl(cfg(clear_gear=True),cards("确认购买",gear=("石","","","","")))
            with self.assertRaises(Pause):
                r.run(mode)
            self.assertFalse(w.trace)

    def test_residual_20ms_injected_in_clock(self):
        r,w=ctl()
        w.key("D",20)
        w.sleep(.008)
        self.assertEqual(w.grab(w.band(w.size())).signature,"上轮残影")
        r,w=ctl()
        r.refresh(w.s)
        self.assertGreaterEqual(min(t for _,t in w.polls),.060)
        self.assertTrue(any(e['event']=="发现新卡上滑" for e in r.stats.events))

    def test_animated_hit_is_only_a_prediction(self):
        r,w=ctl(cadence=1)
        s=r.refresh(w.s)
        self.assertEqual([e[1] for e in w.trace],["D"])
        predicted=next(e for e in r.stats.events if e["event"]=="预识别")
        self.assertLess(predicted["t"],r.stats.refresh[0])
        r.buy(s,3)
        self.assertGreater(w.trace[1][0]*1000,r.stats.refresh[0])

    def test_missing_other_slot_cannot_prove_purchase(self):
        r,w=ctl(start=cards())
        def wrong(game,i):
            game.s=replace(game.s,cards=("逻各斯","",*game.s.cards[2:]),
                           bench=frame(occupied=[10]).bench,signature=3)
            game.taken[10]="乙"
        w.on_click=wrong
        with self.assertRaises(Pause):
            r.run()
        self.assertEqual([e[1] for e in w.trace],["click"])
        self.assertEqual(r.stats.report()["unfinished"],1)

    def test_movement_before_click_cancels(self):
        for change in (dict(money=2),dict(prices=(5,4,1,2,2,4))):
            r,w=ctl(cfg(balance=True),cards(money=50))
            before=w.s
            w.s=replace(before,**change)
            r.buy(before,0)
            self.assertEqual(w.trace,[])

    def test_gift_and_fusion_wait_for_choice(self):
        r,w=ctl(cfg([("逻各斯",STACK)],initial={"5":"逻各斯","6":"逻各斯"}),
                cards(occupied=[5,6]))
        queue=[choice(occupied=[5,7],token=1),frame(occupied=[5,7,10],token=2)]
        w.taken={7:"乙"}
        w.on_click=lambda game,i:setattr(game,"s",queue.pop(0))
        s=r.buy(w.s,0)
        self.assertEqual(r.deferred_gifts,{7})
        self.assertEqual(len(w.trace),1)
        r.buy(s,3)
        self.assertEqual(r.deferred_gifts,set())
        self.assertEqual(set(r.book.pending),{5,7,10})
        self.assertEqual([a[2] for a in w.trace],["card","card","bench"])

    def test_choice_has_gift(self):
        r,w=ctl(cfg([("山",KEEP)]),choice())
        w.taken={8:"卡达"}
        w.on_click=lambda game,i:setattr(game,"s",frame(occupied=[10,8]))
        r.buy(w.s,5)
        self.assertEqual(r.book.held,{10:"山"})
        self.assertEqual(r.book.pending[8][0],"卡达")

    def test_stale_detail_cannot_authorize_sale(self):
        r,w=ctl(cfg(clear_gear=True,keep={"锤":1}),frame(gear=("锤","","","","")))
        w.s=replace(w.s,equipment=("",)*5)
        w.detail=lambda image:"石"
        self.assertIs(r.equipment(w.s), w.s)
        clicks = len(w.trace)
        r.equipment(w.s)
        self.assertEqual(len(w.trace), clicks)
        self.assertFalse(any(e[1]=="X" for e in w.trace))

    def test_detail_gone_for_one_frame_is_not_a_switch(self):
        r,w=ctl(cfg(clear_gear=True,keep={"锤":1}),frame(gear=("锤","","","","")))
        w.s=replace(w.s,equipment=("",)*5)
        seq=iter(["石","","石","石","锤"])
        w.detail=lambda img:next(seq,"锤")
        r.equipment(w.s)
        self.assertEqual(r.gear_names[0],"锤")
        self.assertFalse(any(e[1]=="X" for e in w.trace))

    def test_identical_items_via_detail_only(self):
        r,w=ctl(cfg(clear_gear=True,keep={"盾":1}),frame(gear=("盾","盾","","","")))
        w.scan=lambda img,**kw:replace(img,equipment=("",)*5)
        r.equipment(w.scan(w.s))
        self.assertEqual(w.s.gear,(0,1,0,0,0))
        # 发现第 2 件超额同名装备（1 号格）时详情已打开，应就地直接按 X 销毁 1 号格，不再折返回 2 号格。
        self.assertEqual([e[2] for e in w.trace if e[1]=="X"],[("gear",1)])

    def test_disappearing_wrong_item_is_not_success(self):
        r,w=ctl(cfg(clear_gear=True),frame(gear=("盾","锤","","","")))
        w.on_sell=lambda game,kind,i:setattr(game,"s",frame(gear=("盾","","","","")))
        with self.assertRaises(Pause):
            r.equipment(w.s)
        self.assertFalse(any(e["event"]=="卖出装备" for e in r.stats.events))
        self.assertEqual([e[1] for e in w.trace].count("X"),1)

    def test_refill_without_pending_indicator(self):
        r,w=ctl(cfg([("逻各斯",SELL),("乙",STACK)]),cards(pending=None))
        s=r.buy(w.s,0)
        def refill(game,kind,i):
            game.taken[i]="乙"
            game.viewing=""
        w.on_sell=refill
        r.sale(s,10)
        self.assertEqual(r.book.held[10],"乙")
        self.assertEqual([e[1] for e in w.trace].count("X"),1)

    def test_silent_sale_failure_same_detail(self):
        r,w=ctl(start=cards(pending=None))
        s=r.buy(w.s,0)
        w.on_sell=lambda *args:None
        with self.assertRaises(Pause):
            r.sale(s,10)
        self.assertEqual(r.stats.report()["completed"],0)
        self.assertEqual([e[1] for e in w.trace].count("X"),1)

    def test_never_clicked_outside_selection(self):
        r,w=ctl(start=cards())
        w.on_click=lambda game,i:setattr(game,"s",frame(("",*game.s.cards[1:]),occupied=[10,9]))
        with self.assertRaises(Pause):
            r.run()
        self.assertEqual([e[2] for e in w.trace],["card"])


class Commands(TestCase):
    def test_f9_stops_old_queued_start(self):
        service=Service(cfg())
        token=service.generation
        service.stop()
        with patch("app.service.threading.Thread") as thread:
            service.command("start",generation=token)
            thread.assert_not_called()
        self.assertTrue(service.fail_safe.is_set())

    def test_f9_during_setup(self):
        service=Service(cfg())
        with patch.object(service,"save",side_effect=lambda x:service.stop()), \
             patch("app.service.threading.Thread") as thread:
            service.command("start")
            thread.assert_not_called()
        self.assertFalse(service._busy)

    def test_offline_never_starts_game_worker(self):
        service=Service(cfg(),offline=True)
        with patch("app.service.threading.Thread") as thread:
            for mode in ("start","choice","refresh","benchmark","preview"):
                service.command(mode)
            thread.assert_not_called()
        self.assertEqual(len(service.poll()),5)

    def test_preview_and_choice_capture_directly_without_countdown(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import numpy as np
        import platform_win
        fake_img=np.zeros((100,168,3),dtype=np.uint8)
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for mode,scene,expected_status in (
                ("preview",frame(),"已直接读取游戏商店和格位，没有进行买卖。"),
                ("choice",choice(),"已直接读取免费三选一。"),
                ("preview",replace(frame(),kind="unknown",aligned=False),"没读清商店，请确认游戏里商店已展开且停稳后再识别。"),
            ):
                with self.subTest(mode=mode,kind=scene.kind):
                    svc=Service(cfg())
                    fake_vision=type("V",(),{"scan":lambda self,img,balance=True:scene})()
                    svc._vision=fake_vision
                    with patch.object(platform_win,"grab_game_window",return_value=fake_img) as grab, \
                         patch.object(platform_win,"GameWindow",side_effect=AssertionError("只读识别不应切前台")), \
                         patch("vision.recognition.reader",return_value=None), \
                         patch("app.service.LOCAL",root/"local"), \
                         patch("app.service.DIAG",root/"diag"), \
                         patch("app.service.write_image"), \
                         patch.object(svc.fail_safe,"wait",side_effect=AssertionError("只读识别不应倒计时")):
                        svc._work(mode,cfg(),{})
                    grab.assert_called_once_with(svc.fail_safe)
                    msgs=svc.poll()
                    self.assertEqual(msgs[-1]["status"],expected_status)
                    self.assertFalse(msgs[-1]["busy"])

    def test_start_clean_exit_reports_trade_finished(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import platform_win
        svc=Service(cfg([("逻各斯",SELL)],slots=[5,6,7,8,9,10]))
        svc._vision=type("V",(),{"warmup":lambda self:None})()
        fake_win=type("W",(),{"check":lambda self:None,"close":lambda self:None,"roi_fallbacks":0})()
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(svc.fail_safe,"wait",return_value=False), \
                 patch.object(platform_win,"GameWindow",return_value=fake_win), \
                 patch("vision.recognition.reader",return_value=None), \
                 patch("app.service.LOCAL",root/"local"), \
                 patch("app.service.DIAG",root/"diag"), \
                 patch("app.service.Controller") as ctl_cls, \
                 patch.object(svc,"save"), \
                 patch("app.service.save_json"):
                ctl=ctl_cls.return_value
                ctl.book.snapshot.return_value={"initial":{},"locks":{}}
                ctl.book.reserved=set()
                ctl.book.actions={"逻各斯":SELL}
                ctl.book.pending={}
                ctl.deferred_gifts=set()
                ctl.review=False
                ctl.band=None
                ctl.size=(1680,1004)
                ctl.last_image=None
                ctl.before=None
                ctl.stats.report.return_value={"attempts":0,"completed":0,"unfinished":0,"valid_refresh":0,
                                               "unconfirmed_d":0,"d_interrupted":0,"windows":{},"figures":{},"trades":[]}
                svc._work("start",svc.cfg,{})
        msgs=svc.poll()
        self.assertEqual(msgs[-1]["status"],"自动买卖已结束")

    def test_keep_completion_updates_controller_targets(self):
        r,w=ctl(cfg([("山",KEEP),("逻各斯",SELL)],initial={"5":"山","6":"山"}),
                cards("山",occupied=[5,6]))
        seq=[choice(("卡达","空弦","远牙"),occupied=[5],token=1),
             frame(("卡达","空弦","远牙","锏","甲","乙"),occupied=[5,10],token=2)]
        w.on_click=lambda game,i:setattr(game,"s",seq.pop(0))
        with patch.object(r,"refresh",side_effect=Pause("停止本轮")):
            with self.assertRaisesRegex(Pause,"停止本轮"):
                r.run()
        self.assertEqual(r.book.locked,{5:"山"})
        self.assertNotIn("山",r.book.actions)
        self.assertEqual(r.targets,("逻各斯",))

    def test_audit_board_reads_bench_and_gear_and_recovers_collapsed_shop(self):
        from app.scanner import audit_board
        from app.simulator import VirtualClock
        import vision.geometry as geom

        clock = VirtualClock()
        size = (1680, 1004)
        base_scene = frame(occupied=[1, 3, 4], gear=("", "不退者之盾", "", "", "维式重锤"))
        collapsed_scene = replace(base_scene, kind="unknown", enabled=False, aligned=False)
        state = {"collapsed": False, "detail": "", "gear2_tries": 0}
        clicks = []

        class FakeWindow:
            def size(self):
                return size
            def check(self):
                pass
            def key(self, *args, **kw):
                raise AssertionError("盘点绝不允许发送按键")
            def grab(self):
                return ("collapsed" if state["collapsed"] else "open", state["detail"])
            def click(self, x, y, count=1):
                clicks.append((x, y, count))
                if (x, y) == geom.shop_toggle(size):
                    state["collapsed"] = False
                    state["detail"] = ""
                    return
                if (x, y) == geom.point(size, "bench", 0):
                    state["detail"] = "" if state["detail"] == "锡人" else "锡人"
                elif (x, y) == geom.point(size, "bench", 2):
                    state["collapsed"] = True
                    state["detail"] = "可露希尔"
                elif (x, y) == geom.point(size, "bench", 3):
                    state["detail"] = ""
                elif (x, y) == geom.point(size, "gear", 1):
                    state["gear2_tries"] += 1
                    state["collapsed"] = True
                    state["detail"] = "山"
                elif x == geom.point(size, "gear", 1)[0] and y < geom.point(size, "gear", 1)[1]:
                    state["collapsed"] = True
                    state["detail"] = "不退者之盾"
                elif (x, y) == geom.point(size, "gear", 4):
                    state["collapsed"] = True
                    state["detail"] = "维式重锤"
                else:
                    raise AssertionError(f"意外点击坐标: {(x, y)}")

        class FakeVision:
            def scan(self, img, fast=False, balance=False):
                return collapsed_scene if img[0] == "collapsed" else base_scene
            def detail(self, img):
                return img[1]
            def shop_collapsed(self, img):
                return img[0] == "collapsed"
            def elite_hints(self, img):
                hints = ["normal"] * 10
                hints[2] = "elite"
                return tuple(hints)

        res = audit_board(FakeWindow(), FakeVision(), geom,
                          operators=("锡人", "可露希尔", "山"),
                          items=("不退者之盾", "维式重锤"),
                          clock=clock, sleep=clock.sleep)
        self.assertEqual(res["bench"][0], {"slot": 1, "state": "occupied", "name": "锡人", "tier": "normal"})
        self.assertEqual(res["bench"][2], {"slot": 3, "state": "occupied", "name": "可露希尔", "tier": "elite"})
        self.assertEqual(res["bench"][3]["state"], "unknown")
        self.assertEqual(res["bench"][4]["state"], "empty")
        self.assertEqual(res["gear"], ["", "不退者之盾", "", "", "维式重锤"])
        self.assertIn((*geom.shop_toggle(size), 1), clicks)

    def test_service_explicit_unlock_preserves_other_locks(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("app.service.LOCAL", root / "local"):
                svc = Service(cfg(locks={"5": "逻各斯", "7": "可露希尔"}))
                svc.save(svc.cfg)
                svc.command("unlock", svc.cfg, slots=[5])
                self.assertEqual(svc._paused_locks, {"7": "可露希尔"})
                self.assertEqual(svc.cfg["locks"], {"7": "可露希尔"})
                self.assertTrue(list((root / "local" / "backups").glob("config-*.json.bak")))

    def test_unexpected_fusion_reports_unregistered_operator_immediately(self):
        r,w=ctl(cfg([("锏",STACK)],initial={"10":"锏"}),cards("锏",occupied=[7,9,10]))
        w.on_click=lambda game,i:setattr(game,"s",choice(("耀骑士临光","遥","帕拉斯"),occupied=[9,10],token=1))
        with self.assertRaisesRegex(Pause,"意外触发精锐合成"):
            r.buy(w.s,0)

    def test_sale_waits_for_detail_panel_before_pressing_x(self):
        r,w=ctl(start=cards())
        s=r.buy(w.s,0)
        r.sale(s,10)
        bench_click=next(e for e in w.trace if e[1]=="click" and e[2]=="bench")
        x_press=next(e for e in w.trace if e[1]=="X")
        self.assertGreaterEqual(x_press[0]-bench_click[0],0.06)

    def test_refresh_recovers_single_transient_unknown_bench_frame(self):
        r,w=ctl()
        orig=w.grab
        blipped={"done":False}
        def one_blip(rect=None):
            s=orig(rect)
            if not blipped["done"] and w.refresh_start is None:
                blipped["done"]=True
                return replace(s,bench=(0,0,0,0,0,-1,0,0,0,0),aligned=False)
            return s
        w.grab=one_blip
        out=r.refresh(w.s)
        self.assertEqual([e[1] for e in w.trace],["D"])
        self.assertTrue(out.aligned)

    def test_sale_resettles_when_shop_signature_drifts_after_gear_clear(self):
        r,w=ctl(start=cards())
        s=r.buy(w.s,0)
        w.s=replace(w.s,signature=999)
        r.sale(s,10)
        self.assertEqual(r.book.pending,{})
        self.assertEqual([e[1] for e in w.trace].count("X"),1)

    def test_keep_completion_sells_pending_choice_before_checking_open_slots(self):
        # 复现实机盘面：1-4、8-10 已被占，可用工作格仅 5/6/7（共 3 格）。
        # 阿米娅在 7 号格留精锐，三选一招募机械师暂落 6 号格（待卖）。
        # 应先卖掉 6 号格机械师腾出 5/6 两个空位再检查空间，绝不能把待卖干员算成占格提前误停。
        base=[1,2,3,4,8,9,10]
        r,w=ctl(cfg([("阿米娅",KEEP),("逻各斯",SELL)],
                    slots=[5,6,7],initial={"6":"阿米娅","7":"阿米娅"}),
                cards("阿米娅",occupied=base+[6,7]))
        seq=[choice(("机械师","空弦","远牙"),occupied=base+[7],token=1),
             frame(("卡达","空弦","远牙","锏","甲","乙"),occupied=base+[6,7],token=2)]
        def step(game,i):
            game.s=seq.pop(0)
            if game.s.kind=="shop":
                game.taken={6:"机械师",7:"阿米娅"}
        w.on_click=step
        w.on_sell=lambda game,kind,i:setattr(game,"s",replace(game.s,bench=frame(occupied=base+[7]).bench))
        with patch.object(r,"refresh",side_effect=Pause("停止本轮")):
            with self.assertRaisesRegex(Pause,"停止本轮"):
                r.run()
        self.assertEqual(r.book.locked,{7:"阿米娅"})
        self.assertEqual(r.book.pending,{})
        self.assertEqual([e[2] for e in w.trace if e[1]=="X"],[("bench",6)])

        # 若三选一拿到的是已有在手对子的凑精锐目标（落入 6 号格，真正只剩 4 号格 1 个空位），
        # 仍应在清完待卖后正常提示可用空位不足暂停。
        base2=[1,2,3,8,9,10]
        r2,w2=ctl(cfg([("阿米娅",KEEP),("逻各斯",STACK)],
                      slots=[4,5,6,7],initial={"5":"逻各斯","6":"阿米娅","7":"阿米娅"}),
                  cards("阿米娅",occupied=base2+[5,6,7]))
        seq2=[choice(("逻各斯","空弦","远牙"),occupied=base2+[5,7],token=1),
              frame(("卡达","空弦","远牙","锏","甲","乙"),occupied=base2+[5,6,7],token=2)]
        def step2(game,i):
            game.s=seq2.pop(0)
            if game.s.kind=="shop":
                game.taken={5:"逻各斯",6:"逻各斯",7:"阿米娅"}
        w2.on_click=step2
        with self.assertRaisesRegex(Pause,"可用空位不足"):
            r2.run()
        self.assertEqual(r2.book.locked,{7:"阿米娅"})
        self.assertEqual(r2.book.held,{5:"逻各斯",6:"逻各斯"})
        self.assertEqual(r2.book.pending,{})

    def test_preview_auto_clears_only_empty_stale_locks_and_persists(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import numpy as np
        import platform_win
        fake_img=np.zeros((100,168,3),dtype=np.uint8)
        # 7 号格已变空（应自动清锁并恢复勾选），6 号格仍有人（必须死守旧锁不动！）
        scene=frame(occupied=[6])
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            opts=cfg([("锏",KEEP)],slots=[5,8,9,10],initial={"9":"锏"},locks={"6":"山","7":"阿米娅"})
            svc=Service(opts)
            svc._vision=type("V",(),{"scan":lambda self,img,balance=True:scene})()
            with patch.object(platform_win,"grab_game_window",return_value=fake_img), \
                 patch("vision.recognition.reader",return_value=None), \
                 patch("app.service.LOCAL",root/"local"), \
                 patch("app.service.DIAG",root/"diag"), \
                 patch("app.service.write_image"):
                svc._work("preview",svc.cfg,{})
            self.assertEqual(svc.cfg["locks"],{"6":"山"})
            self.assertEqual(svc.cfg["initial"],{})
            self.assertIn(7,svc.cfg["slots"])
            self.assertIn(9,svc.cfg["slots"])
            msgs=svc.poll()
            cleared=next(m for m in msgs if "auto_cleared_slots" in m)
            self.assertEqual(cleared["auto_cleared_slots"],[7,9])

    def test_refresh_waits_out_multi_frame_landing_halo_bench_unknown(self):
        base = frame(occupied=[7, 8, 9, 10])
        halo = replace(base, aligned=False, bench=(0, 0, 0, 0, 0, 0, 1, -1, 1, 1))
        next_shop = frame(("甲", "乙", "丙", "丁", "戊", "己"), occupied=[7, 8, 9, 10], token=2)
        r, w = ctl(cfg([("老鲤", KEEP)], slots=[4, 5, 6, 7, 8, 9, 10]), base)
        reads = [halo, halo, halo, base]
        orig_read = r.read

        def fake_read(fast=False, full=False):
            if fast and reads:
                return reads.pop(0)
            return orig_read(fast=fast, full=full)

        with patch.object(r, "read", side_effect=fake_read):
            res = r.refresh(base)
        self.assertEqual(reads, [])
        self.assertEqual(r.stats.attempts, 1)
        self.assertEqual(len(r.stats.refresh), 1)

    def test_buy_filters_transient_ghost_neighbor_from_long_weapon_landing(self):
        base = frame(("歌蕾蒂娅", "甲", "乙", "丙", "丁", "戊"), occupied=[5, 8, 9, 10])
        ghost = frame(("", "甲", "乙", "丙", "丁", "戊"), occupied=[5, 6, 7, 8, 9, 10], token=2)
        clean = frame(("", "甲", "乙", "丙", "丁", "戊"), occupied=[5, 7, 8, 9, 10], token=2)
        r, w = ctl(cfg([("歌蕾蒂娅", SELL)], slots=[4, 5, 6, 7, 8, 9, 10],
                       initial={"5": "诗怀雅", "8": "Mon3tr", "9": "Mon3tr", "10": "诗怀雅"}), base)
        state = {"stage": 0}

        def on_click(game, i):
            game.s = ghost
            state["stage"] = 1

        orig_wait = r.wait

        def fake_wait(sec):
            orig_wait(sec)
            if state["stage"] == 1 and sec >= 0.20:
                w.s = clean
                state["stage"] = 2

        w.on_click = on_click
        with patch.object(r, "wait", side_effect=fake_wait):
            after = r.buy(base, 0)
        self.assertEqual(after.bench, clean.bench)
        self.assertEqual(r.book.pending, {7: ("歌蕾蒂娅", SELL)})
        self.assertEqual(r.deferred_gifts, set())

    def test_discover_waits_out_midair_drop_obscuring_gear_and_bench(self):
        base = frame(occupied=[5, 6, 7, 8, 9, 10], gear=("", "变形同构体", "盟约之币", "盟约之币", "变形同构体"))
        midair = replace(base, aligned=False, bench=(0, 0, 0, 0, -1, 1, 1, 1, 1, 1), gear=(-1, 1, 1, 1, 1))
        r, w = ctl(cfg([("诗怀雅", STACK)], slots=[4, 5, 6, 7, 8, 9, 10]), base)
        scans = [midair]
        orig_scan = r.scan

        def fake_scan(image, fast=False, full=False):
            if fast and full and scans:
                return scans.pop(0)
            return orig_scan(image, fast=fast, full=full)

        with patch.object(r, "scan", side_effect=fake_scan):
            name = r.discover("gear", 4, {"盟约之币", "变形同构体"}, base)
        self.assertEqual(name, "盟约之币")
        self.assertEqual(scans, [])

    def test_gear_storage_stores_kept_items_handles_bounce_full_and_destroys_overflow(self):
        # 2 号格实机已满（模拟拖过去弹回），3 号格可收 2 件；清单保留 3 件变形同构体（2 件进仓 + 1 件留栏），第 4 件就地 X 销毁。
        s0 = frame(occupied=[1, 2, 3], gear=("", "", "", "", "变形同构体"))
        opts = cfg([("老鲤", SELL)], slots=[4, 5, 6, 7, 8, 9, 10],
                   keep={"变形同构体": 3}, clear_gear=True,
                   gear_holders={"2": 0, "3": 0})
        r, w = ctl(opts, s0)
        drags = []

        def fake_drag(x1, y1, x2, y2):
            drags.append((x1, y1, x2, y2))
            if (x2, y2) == ("bench_drag", 2):
                # 2 号格弹回：装备栏不变！
                return
            if (x2, y2) == ("bench_drag", 3):
                # 3 号格收下：把 src 对应的装备格清空！
                slot_idx = y1 - 1
                g = list(w.s.equipment)
                g[slot_idx] = ""
                w.s = frame(w.s.cards, occupied=[1, 2, 3], gear=tuple(g), token=w.s.signature + 1)

        w.drag = fake_drag
        # 第 1 件：先试 2 号格弹回 → 自动标 2/2 → 下一拍免点复核直接存进 3 号格 (1/2)
        s1 = r.equipment(w.s)
        self.assertEqual(r.book.holders[2], 2)
        self.assertEqual(s1.gear, (0, 0, 0, 0, 1))
        s2 = r.equipment(s1)
        self.assertEqual(r.book.holders[3], 1)
        self.assertEqual(r.book.holder_items[3], ["变形同构体"])
        self.assertEqual(s2.gear, (0, 0, 0, 0, 0))
        # 第 2 件：直接存入 3 号格 (2/2)
        w.s = frame(w.s.cards, occupied=[1, 2, 3], gear=("", "", "", "", "变形同构体"), token=10)
        s3 = r.equipment(w.s)
        self.assertEqual(r.book.holders[3], 2)
        self.assertEqual(r.book.holder_items[3], ["变形同构体", "变形同构体"])
        self.assertEqual(s3.gear, (0, 0, 0, 0, 0))
        # 所有仓库已满：再掉 2 件变形同构体 → 保留 1 件在装备栏，超额第 2 件就地按 X 销毁！
        w.s = frame(w.s.cards, occupied=[1, 2, 3], gear=("", "", "", "变形同构体", "变形同构体"), token=20)
        s4 = r.equipment(w.s)
        self.assertEqual(s4.gear, (0, 0, 0, 1, 0))
        self.assertTrue(any(ev.get("event") == "卖出装备" and ev.get("name") == "变形同构体" for ev in r.stats.events))

    def test_gear_holders_validation_and_empty_slot_safety(self):
        with self.assertRaises(ValueError):
            cfg([("老鲤", SELL)], slots=[2, 4, 5], gear_holders={"2": 0})
        with self.assertRaises(ValueError):
            cfg([("老鲤", SELL)], slots=[4, 5], gear_holders={"2": 3})
        opts = cfg([("老鲤", SELL)], slots=[4, 5, 6], gear_holders={"2": 0})
        r, w = ctl(opts, frame(occupied=[1, 3]))  # 2 号格为空！
        with self.assertRaisesRegex(Pause, "装备仓干员格"):
            r.book.assert_valid(w.s)

    def test_strategy_gold_99_sells_tail_and_auto_stops(self):
        from app.service import catalog_meta
        from app.strategies import build_strategy_config

        base_cfg = cfg([("锏", STACK)], slots=[4, 5, 6, 7, 8, 9, 10], initial={"4": "诗怀雅"})
        s1_cfg = build_strategy_config(base_cfg, "gold_99", catalog_meta())
        s0 = frame(("甲", "乙", "丙", "丁", "戊", "己"), occupied=[1, 2, 3, 4], money=99)
        r, w = ctl(s1_cfg, s0)
        w.taken = {4: "诗怀雅"}
        r.run()
        self.assertEqual(r.book.held, {})
        self.assertEqual(r.book.pending, {})
        self.assertEqual(w.s.bench[3], 0)
        self.assertTrue(any(ev.get("event") == "策略达标停机" and ev.get("money") == 99 for ev in r.stats.events))

    def test_strategy_stack_999_auto_upgrades_from_5_to_6_and_stops(self):
        from app.service import catalog_meta
        from app.strategies import build_strategy_config

        meta = catalog_meta()
        base_cfg = cfg([], slots=[4, 5, 6, 7, 8, 9, 10])
        s2_cfg = build_strategy_config(base_cfg, "stack_999", meta, stackers=["锏"], upgrade_buffer=18, stop_elites=2)
        s0 = frame(("甲", "乙", "丙", "丁", "戊", "己"), occupied=[1, 2, 3], money=25)
        r, w = ctl(s2_cfg, s0)
        r.operator_meta = meta
        state = {"level": 5, "cost": 12}
        clicks = []
        orig_click = w.click

        def fake_click(x, y, count=1):
            clicks.append((x, y, count))
            if (x, y) == ("upgrade", 0) and count == 2:
                state["level"] = 6
                state["cost"] = None
                w.s = replace(w.s, money=w.s.money - 12, signature=w.s.signature + 1)
                return
            orig_click(x, y, count=count)

        w.click = fake_click
        r.g = type("G", (), {
            "band": r.g.band,
            "point": r.g.point,
            "upgrade_button": staticmethod(lambda size: ("upgrade", 0)),
        })()
        r.v.shop_tier = lambda img: (state["level"], state["cost"])
        r.v.synergies = lambda img, valid=None: {"谢拉格": 999}

        # 25 金 < 升级费 12 + 余量 18 = 30，绝不能点升级
        self.assertIsNone(r._maybe_upgrade_to_6(w.s))
        self.assertEqual(clicks, [])

        # 涨到 32 金 >= 30：二帧复核 5 本后双击升级，确认到 6 本！
        w.s = replace(w.s, money=32, signature=w.s.signature + 1)
        upgraded = r._maybe_upgrade_to_6(w.s)
        self.assertIsNotNone(upgraded)
        self.assertEqual(clicks, [("upgrade", 0, 2)])
        self.assertTrue(r._upgraded_to_6)
        self.assertEqual(state["level"], 6)
        self.assertTrue(any(ev.get("event") == "自动升6本" for ev in r.stats.events))

        # 顶部盟约达到 999 自动停机
        r._need_bond_check = True
        self.assertEqual(r._check_strategy_stop(upgraded), "STOP")

        # 精锐轮数达标自动停机
        r.cfg["stop_bond_999"] = False
        r._main_elites_sold = 2
        self.assertEqual(r._check_strategy_stop(upgraded), "STOP")

    def test_evaluate_preflight_checks_ban_yan_and_tier_gate(self):
        from app.service import catalog_meta
        from app.strategies import evaluate_preflight

        meta = catalog_meta()
        base_cfg = cfg([], slots=[4, 5, 6, 7, 8, 9, 10])
        readout_5 = {
            "stable": True, "shop_level": 5, "upgrade_cost": 12,
            "money": 44, "free": True,
            "synergies": {"奇迹": 335, "投资人": 101, "远见": 594},
        }
        # 5 本对策略 1 全部绿标 ok（奇迹 335 >= 328）
        ch1 = evaluate_preflight("gold_99", readout_5, base_cfg, meta)
        self.assertTrue(all(c["level"] == "ok" for c in ch1))
        self.assertTrue(any("328" in c["text"] for c in ch1))

        # 奇迹仅 200 层（< 328 层）时必须黄标提醒未达 100% 免费刷新
        readout_low_mir = dict(readout_5, synergies={"奇迹": 200, "投资人": 101})
        ch1_low = evaluate_preflight("gold_99", readout_low_mir, base_cfg, meta)
        self.assertTrue(any(c["level"] == "warn" and "328" in c["text"] for c in ch1_low))

        # 5 本对策略 3（ban 炎）必须标红 error（要求至少 6 本）
        ch3_5 = evaluate_preflight("ban_yan_999", readout_5, base_cfg, meta)
        self.assertTrue(any(c["level"] == "error" and "6 本" in c["text"] for c in ch3_5))

        # 6 本且远见已满 999 时，策略 3 给出黄标提示远见上限
        readout_6 = dict(readout_5, shop_level=6, upgrade_cost=None, synergies={"奇迹": 335, "投资人": 101, "远见": 999})
        ch3_6 = evaluate_preflight("ban_yan_999", readout_6, base_cfg, meta)
        self.assertFalse(any(c["level"] == "error" for c in ch3_6))
        self.assertTrue(any(c["level"] == "warn" and "999" in c["text"] for c in ch3_6))

    def test_vision_999_auto_guard_switches_to_swire_and_stops_ban_yan(self):
        from app.service import catalog_meta
        from app.strategies import build_strategy_config

        meta = catalog_meta()
        # 1) 不 ban 炎：远见满 999 时自动将黍/逻各斯移出运营名单、保留诗怀雅并清掉多余暂存黍
        base = cfg([], slots=[4, 5, 6, 7, 8, 9, 10], initial={"10": "黍"})
        s2_cfg = build_strategy_config(base, "stack_999", meta, stackers=["锏"])
        r, w = ctl(s2_cfg, frame(occupied=[1, 2, 3, 10], money=40))
        w.taken = {10: "黍"}
        r.v.synergies = lambda img, valid=None: {"远见": 999}
        r._need_vision_check = True
        res = r._check_vision_cap(w.s)
        self.assertIsNotNone(res)
        self.assertNotEqual(res, "STOP")
        self.assertEqual(list(r.book.earn_actions), ["诗怀雅"])
        self.assertIn("锏", r.book.main_actions)
        self.assertEqual(r.book.held, {})
        self.assertEqual(w.s.bench[9], 0)

        # 2) ban 炎：远见满 999 后移出逻各斯；若余额低于低线（8 < 10）直接安全停机防倒亏
        s3_cfg = build_strategy_config(cfg([], slots=[4, 5, 6, 7, 8, 9, 10]), "ban_yan_999", meta, stackers=["锏"])
        r2, w2 = ctl(s3_cfg, frame(occupied=[1, 2, 3], money=8))
        r2.book.vision_warmup_active = False
        r2.v.synergies = lambda img, valid=None: {"远见": 999}
        r2._need_vision_check = True
        self.assertEqual(r2._check_vision_cap(w2.s), "STOP")
        self.assertEqual(r2.book.earn_actions, {})

        # 3) 开局本身就已经 999 远见（无需等卖精锐）：第 1 拍就必须自动查顶部、踢掉黍/逻各斯、绝不花钱买！
        s2_start999 = build_strategy_config(cfg([], slots=[4, 5, 6, 7, 8, 9, 10]), "stack_999", meta, stackers=["仇白"])
        s_shop_ls = frame(("逻各斯", "黍", "甲", "乙", "丙", "丁"), occupied=[1, 2, 3], money=67, prices=(2, 2, 2, 2, 2, 2))
        r3, w3 = ctl(s2_start999, s_shop_ls)
        self.assertTrue(r3._need_vision_check)
        r3.v.synergies = lambda img, valid=None: {"远见": 999}
        r3._check_vision_cap(w3.s)
        self.assertTrue(r3._vision_capped)
        self.assertEqual(list(r3.book.earn_actions), ["诗怀雅"])
        self.assertIsNone(r3.book.candidates(w3.s))

        # 4) ban 炎开局即 999 远见（warmup 仍开）：同一拍既解锁预热又直接触发 999 停买保护！
        r4, w4 = ctl(s3_cfg, frame(("逻各斯", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 2, 3], money=60))
        r4.v.synergies = lambda img, valid=None: {"远见": 999}
        r4._check_vision_cap(w4.s)
        self.assertFalse(r4.book.vision_warmup_active)
        self.assertTrue(r4._vision_capped)
        self.assertEqual(r4.book.earn_actions, {})
        self.assertIsNone(r4.book.candidates(w4.s))

    def test_ban_yan_vision_warmup_from_6_gold_unlocks_at_150_or_2g_logos(self):
        from app.service import catalog_meta
        from app.strategies import build_strategy_config, evaluate_preflight

        meta = catalog_meta()
        base = cfg([], slots=[4, 5, 6, 7, 8, 9, 10])
        s3 = build_strategy_config(base, "ban_yan_999", meta, stackers=["锏"])
        self.assertEqual(s3["vision_warmup"], 150)

        # 1) 动态最低启动资金校验：0 远见 6 金 ok / 5 金 warn；80 远见 5 金 ok；150 远见 2 金 ok
        r_0_ok = {"stable": True, "shop_level": 6, "money": 6, "free": True, "synergies": {"奇迹": 335, "投资人": 100, "远见": 0}}
        self.assertTrue(any(c["level"] == "ok" and "6 金" in c["text"] for c in evaluate_preflight("ban_yan_999", r_0_ok, base, meta)))
        r_0_low = dict(r_0_ok, money=5)
        self.assertTrue(any(c["level"] == "warn" and "6 金" in c["text"] for c in evaluate_preflight("ban_yan_999", r_0_low, base, meta)))
        r_80_ok = dict(r_0_ok, money=5, synergies={"奇迹": 335, "投资人": 100, "远见": 80})
        self.assertTrue(any(c["level"] == "ok" and "5 金" in c["text"] for c in evaluate_preflight("ban_yan_999", r_80_ok, base, meta)))
        r_150_ok = dict(r_0_ok, money=2, synergies={"奇迹": 335, "投资人": 100, "远见": 150})
        self.assertTrue(any(c["level"] == "ok" and "2 金" in c["text"] for c in evaluate_preflight("ban_yan_999", r_150_ok, base, meta)))

        # 2) 0 远见 6 金起手：商店同时刷出「锏」和「逻各斯」时，只买逻各斯（槽 1），绝不提前买锏（槽 0）！
        s_shop = frame(("锏", "逻各斯", "甲", "乙", "丙", "丁"), occupied=[1, 2, 3], money=6, prices=(4, 4, 2, 2, 2, 2))
        r, w = ctl(s3, s_shop)
        self.assertTrue(r.book.vision_warmup_active)
        self.assertEqual(r.book.candidates(s_shop), 1)
        s_only_degen = frame(("锏", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 2, 3], money=15, prices=(4, 2, 2, 2, 2, 2))
        self.assertIsNone(r.book.candidates(s_only_degen))

        # 3) 只要商店见到 2 金的逻各斯，哪怕顶部未扫到远见，也立刻解锁主目标「锏」！
        s_2g = frame(("锏", "逻各斯", "甲", "乙", "丙", "丁"), occupied=[1, 2, 3], money=15, prices=(4, 2, 2, 2, 2, 2))
        r._check_vision_cap(s_2g)
        self.assertFalse(r.book.vision_warmup_active)
        self.assertEqual(r.book.candidates(s_2g), 0)

    def test_beacon_wholesale_buys_beacon_drags_to_op_and_handles_two_choice(self):
        opts = cfg(
            [("锏", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            clear_gear=True,
            beacon_enabled=True,
            beacon_targets=[{"name": "缪尔赛思", "enabled": True, "quota": 2, "sent": 0}],
            beacon_min_money=40,
            beacon_max_stock=2,
            beacon_hold_without=False,
        )
        # 1) 无信标时默认不买缪尔赛思；商店第 1 槽出现信标且资金 50 >= 40 时，买信标落入装备 5 号格
        s0 = frame(("信标", "缪尔赛思", "甲", "乙", "丙", "丁"), occupied=[1, 2, 3], money=50, prices=(3, 4, 2, 2, 2, 2))
        r, w = ctl(opts, s0)
        self.assertEqual(r.book.beacon_shop_action(w.s, r.gear_names), ("buy_beacon", 0))

        # 模拟购买信标：槽 1（ToyShop 1-based）变空，装备 5 号格出现信标，金币 -3
        orig_click = w.click
        def on_buy_beacon(x, y, count=1):
            if x == "card" and y == 1 and count == 2:
                w.s = frame(("", "缪尔赛思", "甲", "乙", "丙", "丁"), occupied=[1, 2, 3],
                            gear=("", "", "", "", "信标"), money=47, prices=(None, 4, 2, 2, 2, 2), token=2)
                return
            orig_click(x, y, count=count)
        w.click = on_buy_beacon
        s1 = r._buy_beacon(w.s, 0)
        self.assertEqual(r.gear_names[4], "信标")
        # clear_gear=True 下，信标属于白名单绝不能被销毁！
        s1_clean = r.equipment(s1)
        self.assertEqual(s1_clean.gear, (0, 0, 0, 0, 1))
        self.assertEqual(r.gear_names[4], "信标")

        # 2) 现在手里有信标，beacon_shop_action 选择买 1 号槽缪尔赛思，且真实走 r.buy() 不能因不在主/运营名单报 KeyError！
        self.assertEqual(r.book.beacon_shop_action(s1_clean, r.gear_names), ("buy_beacon_op", 1))
        def on_buy_beacon_op(x, y, count=1):
            if x == "card" and y == 2 and count == 2:
                w.s = frame(("", "", "甲", "乙", "丙", "丁"), occupied=[1, 2, 3, 10],
                            gear=("", "", "", "", "信标"), money=43, prices=(None, None, 2, 2, 2, 2), token=5)
                w.taken = {10: "缪尔赛思"}
                return
            orig_click(x, y, count=count)
        w.click = on_buy_beacon_op
        s1b = r.buy(s1_clean, 1)
        self.assertEqual(r.book.held, {10: "缪尔赛思"})

        # 3) 拖信标给 10 号格缪尔赛思 → 销毁并弹出二选一（槽 5、6：隐德来希 & 锏）
        def fake_drag(x1, y1, x2, y2):
            self.assertEqual((x1, y1), ("gear", 5))
            self.assertEqual((x2, y2), ("bench_drag", 10))
            w.s = replace(
                frame(("", "", "", "", "隐德来希", "锏"), occupied=[1, 2, 3],
                      gear=("", "", "", "", ""), money=43, prices=(None, None, None, None, 0, 0), token=9),
                kind="choice", enabled=False, free=0.0,
            )
        w.drag = fake_drag
        s2 = r._use_beacon(s1b)
        self.assertEqual(s2.kind, "choice")
        self.assertEqual(r.book.held, {})
        self.assertEqual(r.book.beacon_rows[0]["sent"], 1)
        # 二选一优先挑主目标「锏」（槽 index 5）！
        self.assertEqual(r.book.candidates(s2, choice=True), 5)

    def test_mimic_substance_priority_prestock_full_bench_and_merge_flow(self):
        # 1) 优先级：不缺钱优先给主目标对子（哪怕低阶雪猎也优先于运营对子逻各斯）；缺钱优先给运营对子（逻各斯 > 黍 > 诗怀雅）
        opts = cfg(
            [("雪猎", STACK), ("锏", KEEP)],
            earn_mode="mix", low=18, high=98,
            earn_targets=[
                {"name": "诗怀雅", "enabled": True, "action": STACK},
                {"name": "黍", "enabled": True, "action": STACK},
                {"name": "逻各斯", "enabled": True, "action": STACK},
            ],
            slots=[4, 5, 6, 7, 8, 9, 10],
            initial={"4": "雪猎", "5": "雪猎", "6": "逻各斯", "7": "逻各斯", "8": "诗怀雅", "9": "诗怀雅"},
            clear_gear=True,
            use_mimic_gear=True,
        )
        s_rich = frame(("拟态物质", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 2, 3, 4, 5, 6, 7, 8, 9],
                       money=50, prices=(4, 2, 2, 2, 2, 2))
        r, w = ctl(opts, s_rich)
        # 不缺钱：主目标对子「雪猎」（5号格）优先于运营对子「逻各斯」（7号格）
        self.assertEqual(r.book.mimic_target_slot(s_rich), 5)
        # 缺钱（10 < 18）：优先给运营对子「逻各斯」（7号格）
        s_poor = replace(s_rich, money=10)
        self.assertEqual(r.book.mimic_target_slot(s_poor), 7)
        # 缺钱但远见满 999：自动避开逻各斯/黍，改给「诗怀雅」（9号格）！
        self.assertEqual(r.book.mimic_target_slot(s_poor, vision_capped=True), 9)

        # 2) 无对子时预囤上限 1 个（需 >=2 装备空位且不缺钱）；已有 1 个拟态物质时不买第 2 个，且 clear_gear 绝不误删
        opts_pre = cfg([("锏", STACK)], slots=[4, 5, 6, 7, 8, 9, 10], clear_gear=True, use_mimic_gear=True, balance=True, low=15, high=80)
        s_pre = frame(("拟态物质", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 2, 3], money=30, prices=(4, 2, 2, 2, 2, 2))
        r_pre, _ = ctl(opts_pre, s_pre)
        self.assertEqual(r_pre.book.mimic_shop_action(s_pre, r_pre.gear_names), ("buy_mimic", 0))
        # 装备栏已有 1 个拟态物质 → 不再买第 2 个
        r_pre.gear_names[4] = "拟态物质"
        s_has_one = replace(s_pre, gear=(0, 0, 0, 0, 1), equipment=("", "", "", "", "拟态物质"))
        self.assertIsNone(r_pre.book.mimic_shop_action(s_has_one, r_pre.gear_names))
        # 装备栏仅剩 1 个空位时，无对子不预囤
        r_pre.gear_names = ["", "盾", "盾", "盾", "盾"]
        s_tight_gear = replace(s_pre, gear=(0, 1, 1, 1, 1), equipment=("", "盾", "盾", "盾", "盾"))
        self.assertIsNone(r_pre.book.mimic_shop_action(s_tight_gear, r_pre.gear_names))

        # 3) 满备战区（0 空位）+ 有对子「仇白」（5、8号格）：买拟态物质 → 秒拖合精锐 → 腾出 1 格并进入三选一！
        opts_full = cfg([("仇白", STACK)], slots=[4, 5, 6, 7, 8, 9, 10],
                        initial={"5": "仇白", "8": "仇白"}, clear_gear=True, use_mimic_gear=True)
        s_full = frame(("拟态物质", "甲", "乙", "丙", "丁", "戊"),
                       occupied=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
                       money=60, prices=(4, 2, 2, 2, 2, 2))
        rf, wf = ctl(opts_full, s_full)
        self.assertEqual(rf.book.mimic_shop_action(s_full, rf.gear_names), ("buy_mimic", 0))

        orig_click = wf.click
        def on_buy_mimic(x, y, count=1):
            if x == "card" and y == 1 and count == 2:
                wf.s = frame(("", "甲", "乙", "丙", "丁", "戊"),
                             occupied=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
                             gear=("", "", "", "", "拟态物质"),
                             money=56, prices=(None, 2, 2, 2, 2, 2), token=2)
                return
            orig_click(x, y, count=count)
        wf.click = on_buy_mimic
        s_bought = rf._buy_mimic(wf.s, 0)
        self.assertEqual(rf.gear_names[4], "拟态物质")
        # clear_gear=True 下拟态物质在白名单中，绝不被销毁
        s_kept = rf.equipment(s_bought)
        self.assertEqual(s_kept.gear, (0, 0, 0, 0, 1))

        # 拖给 8 号格仇白 → 5号/8号三合一留在 5 号格（8号变空！）并进入免费三选一
        def on_drag_mimic(x1, y1, x2, y2):
            self.assertEqual((x1, y1), ("gear", 5))
            self.assertEqual((x2, y2), ("bench_drag", 8))
            wf.s = replace(
                frame(("", "", "", "锏", "遥", "星源"),
                      occupied=[1, 2, 3, 4, 5, 6, 7, 9, 10],
                      gear=("", "", "", "", ""), money=56,
                      prices=(None, None, None, 0, 0, 0), token=5),
                kind="choice", enabled=False, free=0.0,
            )
        wf.drag = on_drag_mimic
        s_choice = rf._use_mimic(s_kept)
        self.assertEqual(s_choice.kind, "choice")
        self.assertEqual(rf.book.held, {})
        self.assertEqual(rf.book.pending, {5: ("仇白", "待卖精锐")})
        self.assertEqual(rf.gear_names[4], "")

        # 4) 同店同时刷出「拟态物质」和备战区对子的第 3 张「仇白」时，优先直接买仇白省下拟态物质！
        opts_same = cfg([("仇白", STACK)], slots=[4, 5, 6, 7, 8, 9, 10],
                        initial={"5": "仇白", "8": "仇白"}, use_mimic_gear=True)
        s_same = frame(("拟态物质", "仇白", "甲", "乙", "丙", "丁"),
                       occupied=[1, 2, 3, 5, 8], money=60, prices=(4, 4, 2, 2, 2, 2))
        rs, ws = ctl(opts_same, s_same)
        clicked_cards = []
        def stop_on_card(x, y, count=1):
            if x == "card":
                clicked_cards.append(y)
                raise Pause("已验证选卡")
        ws.click = stop_on_card
        with self.assertRaisesRegex(Pause, "已验证选卡"):
            rs.run()
        # y=2 对应 index 1（仇白），而不是 y=1（拟态物质）！
        self.assertEqual(clicked_cards, [2])

        # 5) 刚买完第 2 只仇白后 8 号格出现短暂落地青色光晕（bench[7]==-1, aligned=False）：
        #    _use_mimic 必须短等光晕散去再拖拟态物质，绝不误报「画面有变」暂停！
        opts_halo = cfg([("仇白", STACK)], slots=[4, 5, 6, 7, 8, 9, 10],
                        initial={"8": "仇白", "10": "仇白"}, use_mimic_gear=True)
        s_clean = frame(("甲", "乙", "丙", "丁", "戊", "己"),
                        occupied=[1, 2, 3, 8, 9, 10], gear=("", "", "", "", "拟态物质"), money=63, token=1)
        s_halo = replace(s_clean, aligned=False, bench=(1, 1, 1, 0, 0, 0, 0, -1, 1, 1))
        rh, wh = ctl(opts_halo, s_clean)
        rh.gear_names[4] = "拟态物质"
        reads = [s_halo, s_halo, s_clean]
        orig_read = rh.read
        def fake_read_halo(fast=False, full=False):
            if fast and reads:
                return reads.pop(0)
            return orig_read(fast=fast, full=full)
        def on_drag_halo(x1, y1, x2, y2):
            self.assertEqual((x1, y1), ("gear", 5))
            self.assertEqual((x2, y2), ("bench_drag", 10))
            wh.s = replace(
                frame(("", "", "", "锏", "遥", "星源"),
                      occupied=[1, 2, 3, 9, 10], gear=("", "", "", "", ""), money=63,
                      prices=(None, None, None, 0, 0, 0), token=3),
                kind="choice", enabled=False, free=0.0,
            )
        wh.drag = on_drag_halo
        with patch.object(rh, "read", side_effect=fake_read_halo):
            out_h = rh._use_mimic(s_clean)
        self.assertEqual(reads, [])
        self.assertEqual(out_h.kind, "choice")
        self.assertEqual(rh.book.pending, {10: ("仇白", "待卖精锐")})

    def test_buy_gear_non_mergeable_threshold_warmup_and_anti_jam(self):
        meta = catalog_item_meta()
        opts = cfg(
            [("锏", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            keep={"变形同构体": 2},
            buy_gear_enabled=True,
            buy_gear_min_money=20,
            buy_keep=["变形同构体"],
            clear_gear=True,
            vision_warmup=150,
            earn_mode="mix",
            earn_targets=[{"name": "逻各斯", "enabled": True, "action": STACK}],
            low=10, high=80,
        )
        s_shop = frame(("变形同构体", "甲", "乙", "丙", "丁", "戊"),
                       occupied=[1, 2, 3], money=30, prices=(3, 2, 2, 2, 2, 2))
        r, w = ctl(opts, s_shop)
        r.item_meta = meta
        r.book.item_meta = meta

        # 1) 远见预热期不花钱买装备
        self.assertTrue(r.book.vision_warmup_active)
        self.assertIsNone(r.book.gear_shop_action(s_shop, r.gear_names, r.gear_elites))
        r.book.vision_warmup_active = False

        # 2) 资金不足 20 金不买
        self.assertIsNone(r.book.gear_shop_action(replace(s_shop, money=19), r.gear_names, r.gear_elites))

        # 3) 无装备仓且装备栏仅剩 1 空位时触发防卡死护栏不买
        s_tight = replace(s_shop, gear=(0, 1, 1, 1, 1), equipment=("", "盾", "盾", "盾", "盾"))
        self.assertIsNone(r.book.gear_shop_action(s_tight, ["", "盾", "盾", "盾", "盾"], r.gear_elites))

        # 4) 资金充足且有 2+ 装备空位：正常买入 2 件，满 2 件即停
        self.assertEqual(r.book.gear_shop_action(s_shop, r.gear_names, r.gear_elites), ("buy_gear", 0))
        r.gear_names[4] = "变形同构体"
        s_one = replace(s_shop, gear=(0, 0, 0, 0, 1))
        self.assertEqual(r.book.gear_shop_action(s_one, r.gear_names, r.gear_elites), ("buy_gear", 0))
        r.gear_names[3] = "变形同构体"
        s_two = replace(s_shop, gear=(0, 0, 0, 1, 1))
        self.assertIsNone(r.book.gear_shop_action(s_two, r.gear_names, r.gear_elites))

    def test_buy_gear_2in1_merge_from_bench_holder_and_re_store_elite(self):
        meta = catalog_item_meta()
        opts = cfg(
            [("锏", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            gear_holders={"2": 0},
            keep={"谢拉格不融冰": 1},
            buy_gear_enabled=True,
            buy_gear_min_money=20,
            buy_keep=["谢拉格不融冰"],
            clear_gear=True,
        )
        s0 = frame(("谢拉格不融冰", "甲", "乙", "丙", "丁", "戊"),
                   occupied=[1, 2, 3], money=40, prices=(2, 2, 2, 2, 2, 2), token=1)
        r, w = ctl(opts, s0)
        r.item_meta = meta
        r.book.item_meta = meta

        # 第 1 件普通「谢拉格不融冰」：买进装备 5 号格 -> 自动拖进 2 号装备仓（1/2）
        self.assertEqual(r.book.gear_shop_action(s0, r.gear_names, r.gear_elites), ("buy_gear", 0))
        orig_click = w.click
        def click_buy1(x, y, count=1):
            if x == "card" and y == 1 and count == 2:
                w.s = frame(("", "甲", "乙", "丙", "丁", "戊"),
                            occupied=[1, 2, 3], gear=("", "", "", "", "谢拉格不融冰"),
                            money=38, prices=(None, 2, 2, 2, 2, 2), token=2)
                return
            orig_click(x, y, count=count)
        w.click = click_buy1
        s1 = r._buy_gear(w.s, 0)
        self.assertEqual(r.gear_names[4], "谢拉格不融冰")
        self.assertFalse(r.gear_elites[4])

        drag_log = []
        def on_drag_store(x1, y1, x2, y2):
            drag_log.append((x1, y1, x2, y2))
            w.s = replace(w.s, gear=(0, 0, 0, 0, 0), equipment=("", "", "", "", ""),
                          signature=w.s.signature + 1)
        w.drag = on_drag_store
        s1_stored = r.equipment(s1)
        self.assertEqual(drag_log, [("gear", 5, "bench_drag", 2)])
        self.assertEqual(r.book.holders[2], 1)
        self.assertEqual(r.book.holder_items[2], ["谢拉格不融冰"])
        self.assertEqual(r.gear_names[4], "")

        # 第 2 件普通「谢拉格不融冰」出现：因为精锐数 0 < 1，继续买！
        s2_shop = frame(("谢拉格不融冰", "甲", "乙", "丙", "丁", "戊"),
                        occupied=[1, 2, 3], money=38, prices=(2, 2, 2, 2, 2, 2), token=10)
        w.s = s2_shop
        self.assertEqual(r.book.gear_shop_action(s2_shop, r.gear_names, r.gear_elites), ("buy_gear", 0))

        # 买第 2 件触发 2 合 1：2 号装备仓普通件消失（1->0），装备 5 号格直接出现精锐！
        def click_buy2(x, y, count=1):
            if x == "card" and y == 1 and count == 2:
                w.s = frame(("", "甲", "乙", "丙", "丁", "戊"),
                            occupied=[1, 2, 3], gear=("", "", "", "", "谢拉格不融冰"),
                            money=36, prices=(None, 2, 2, 2, 2, 2), token=11)
                return
            orig_click(x, y, count=count)
        w.click = click_buy2
        s2_merged = r._buy_gear(w.s, 0)
        self.assertEqual(r.book.holders[2], 0)
        self.assertNotIn(2, r.book.holder_items)
        self.assertEqual(r.gear_names[4], "谢拉格不融冰")
        self.assertTrue(r.gear_elites[4])

        # 紧接着 equipment() 自动把精锐拖回 2 号装备仓并记为「精锐·谢拉格不融冰」
        drag_log.clear()
        s2_re_stored = r.equipment(s2_merged)
        self.assertEqual(drag_log, [("gear", 5, "bench_drag", 2)])
        self.assertEqual(r.book.holders[2], 1)
        self.assertEqual(r.book.holder_items[2], [format_elite("谢拉格不融冰")])
        self.assertEqual(r.gear_names[4], "")
        self.assertFalse(r.gear_elites[4])

        # 再刷到第 3 件「谢拉格不融冰」：已有 1 件精锐达标，绝不再买！
        s3_shop = frame(("谢拉格不融冰", "甲", "乙", "丙", "丁", "戊"),
                        occupied=[1, 2, 3], money=36, prices=(2, 2, 2, 2, 2, 2), token=20)
        self.assertIsNone(r.book.gear_shop_action(s3_shop, r.gear_names, r.gear_elites))

        # 进阶场景：目标设为 2 件精锐，2 号仓已满 2/2（1件精锐 + 1件普通）时买第 4 件仍可触发 2 合 1，
        # 只吸走普通件而不动已有精锐！
        r.cfg["keep"]["谢拉格不融冰"] = 2
        r.book.record_stored_gear(2, "谢拉格不融冰", is_elite=False)
        self.assertEqual(r.book.holders[2], 2)
        self.assertEqual(r.book.stored_gear_split("谢拉格不融冰"), (1, 1))
        self.assertEqual(r.book.gear_shop_action(s3_shop, r.gear_names, r.gear_elites), ("buy_gear", 0))
        freed = r.book.consume_normal_holder_gear("谢拉格不融冰")
        self.assertEqual(freed, 2)
        self.assertEqual(r.book.holders[2], 1)
        self.assertEqual(r.book.holder_items[2], [format_elite("谢拉格不融冰")])

    def test_buy_gear_2in1_in_bar_merge_and_elite_preserving_excess(self):
        meta = catalog_item_meta()
        opts = cfg(
            [("锏", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            keep={"谢拉格不融冰": 1},
            buy_gear_enabled=True,
            buy_gear_min_money=20,
            buy_keep=["谢拉格不融冰"],
            clear_gear=True,
        )
        # 装备 5 号格已有 1 件普通「谢拉格不融冰」（无装备仓）
        s0 = frame(("谢拉格不融冰", "甲", "乙", "丙", "丁", "戊"),
                   occupied=[1, 2, 3], gear=("", "", "", "", "谢拉格不融冰"),
                   money=40, prices=(2, 2, 2, 2, 2, 2), token=1)
        r, w = ctl(opts, s0)
        r.item_meta = meta
        r.book.item_meta = meta
        r.gear_names[4] = "谢拉格不融冰"
        r.gear_elites[4] = False
        r.last_gear_scene = s0
        r._gear_dirty = False

        # clear_gear=True 下，1 件普通件 <= keep(1)，绝不误删
        self.assertIsNone(equipment_excess(r.gear_names, r.cfg["keep"], elites=r.gear_elites))
        self.assertEqual(r.book.gear_shop_action(s0, r.gear_names, r.gear_elites), ("buy_gear", 0))

        # 买第 2 件：装备栏件数不变（仍是 1 格占用），但图标/余额发生变化，原地合成精锐！
        orig_click = w.click
        def click_bar_merge(x, y, count=1):
            if x == "card" and y == 1 and count == 2:
                w.s = frame(("", "甲", "乙", "丙", "丁", "戊"),
                            occupied=[1, 2, 3], gear=("", "", "", "", "谢拉格不融冰"),
                            money=38, prices=(None, 2, 2, 2, 2, 2), token=2)
                return
            orig_click(x, y, count=count)
        w.click = click_bar_merge
        s_merged = r._buy_gear(w.s, 0)
        self.assertEqual(r.gear_names[4], "谢拉格不融冰")
        self.assertTrue(r.gear_elites[4])

        # 已有 1 件精锐在装备栏 -> 不再继续买
        s_next = replace(s_merged, cards=("谢拉格不融冰", "甲", "乙", "丙", "丁", "戊"), prices=(2, 2, 2, 2, 2, 2))
        self.assertIsNone(r.book.gear_shop_action(s_next, r.gear_names, r.gear_elites))

        # 若此时 4 号格又随机掉落 1 件普通「谢拉格不融冰」，必须销毁 4 号格（普通），绝不误删 5 号格（精锐）！
        r.gear_names[3] = "谢拉格不融冰"
        r.gear_elites[3] = False
        self.assertEqual(equipment_excess(r.gear_names, r.cfg["keep"], elites=r.gear_elites), 4)

    def test_buy_gear_enforces_live_capacity_cap_while_allowing_2in1_merge(self):
        meta = catalog_item_meta()
        # 1 位装备仓(2格) + 装备栏(4格) = 实际容量上限 6 件；即使配置里超配到 8 件，买满 6 件后绝不再买占新格装备！
        opts = cfg(
            [("锏", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            gear_holders={"2": 2},
            gear_holder_items={"2": ["维式重锤", "精锐·谢拉格不融冰"]},
            keep={"变形同构体": 4, "维式重锤": 2, "谢拉格不融冰": 2},
            buy_gear_enabled=True,
            buy_gear_min_money=20,
            buy_keep=["变形同构体", "维式重锤", "谢拉格不融冰"],
            clear_gear=True,
        )
        # 装备仓已有 2 件 + 装备栏已有 4 件保留装备 = 6/6 已达实际容量上限（仍留 1 格空位）
        s_full_cap = frame(("变形同构体", "甲", "乙", "丙", "丁", "戊"),
                           occupied=[1, 2, 3],
                           gear=("", "变形同构体", "变形同构体", "变形同构体", "维式重锤"),
                           money=60, prices=(3, 2, 2, 2, 2, 2))
        r, _ = ctl(opts, s_full_cap)
        r.item_meta = meta
        r.book.item_meta = meta
        r.gear_names = ["", "变形同构体", "变形同构体", "变形同构体", "维式重锤"]
        # 1) 再买单件不合的「变形同构体」会占第 7 格 > 6 上限 -> 必须拦截不买！
        self.assertIsNone(r.book.gear_shop_action(s_full_cap, r.gear_names, r.gear_elites))
        # 2) 但商店 1 号位刷到「维式重锤」可触发 2 合 1（净占格 +0）-> 仍允许买来合精锐！
        s_merge_ok = replace(s_full_cap, cards=("维式重锤", "甲", "乙", "丙", "丁", "戊"), prices=(1, 2, 2, 2, 2, 2))
        self.assertEqual(r.book.gear_shop_action(s_merge_ok, r.gear_names, r.gear_elites), ("buy_gear", 0))

    def test_non_work_slot_isolation_ignores_protected_occlusion_and_guards_right_edge(self):
        # 1) 勾选 4~10 号工作格，未勾选的 1~3 号保护格中 2 号被特效挡住(-1)，买→卖→刷新全流程应丝滑放行不卡停！
        opts = cfg([("逻各斯", SELL)], slots=[4, 5, 6, 7, 8, 9, 10], gear_holders={"1": 0}, limit=1)
        start = replace(
            frame(("逻各斯", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 3], money=50),
            bench=(1, -1, 1, 0, 0, 0, 0, 0, 0, 0),
        )
        seen_ui = []
        r, w = ctl(opts, start)
        r.notify = lambda **kw: seen_ui.append(kw)
        # 2 号保护格在买卡前后还偶发 -1 <-> 1 抖动，绝不能触发“原有干员发生异常变化”或 settle 超时
        def buy_with_flicker(game, i):
            game.s = replace(
                frame(("", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 2, 3, 10], money=47, token=2),
                bench=(1, 1, 1, 0, 0, 0, 0, 0, 0, 1),
            )
        w.on_click = buy_with_flicker
        s_after_buy = r.buy(w.s, 0)
        self.assertEqual(r.book.pending, {10: ("逻各斯", SELL)})
        # 卖出时 2 号保护格再次被特效遮成 -1，依然丝滑卖出不误停，且界面收到 2 号格“待核对”轻提示
        def sell_with_flicker(game, kind, slot):
            game.s = replace(
                frame(("", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 3], money=49, token=3),
                bench=(1, -1, 1, 0, 0, 0, 0, 0, 0, 0),
            )
        w.on_sell = sell_with_flicker
        s_after_sell = r.sale(s_after_buy, 10)
        self.assertEqual(r.book.pending, {})
        r.show(s_after_sell)
        self.assertEqual(seen_ui[-1]["bench"][1], "待核对")

        # 2) 安全底线 1：若被勾选的工作格（如 6 号格）为 -1，必须严格暂停！
        bad_work = replace(start, bench=(1, 1, 1, 0, 0, -1, 0, 0, 0, 0))
        with self.assertRaises(Pause):
            r.book.assert_valid(bad_work)

        # 3) 安全底线 2：若最右侧未勾选格（10 号）为 -1 而试图买进 9 号格，必须安全暂停防止落点偏移！
        opts_left = cfg([("逻各斯", SELL)], slots=[4, 5, 6, 7, 8, 9])
        r_left, _ = ctl(opts_left, replace(frame(), bench=(1, 1, 1, 0, 0, 0, 0, 0, 0, -1)))
        with self.assertRaisesRegex(Pause, "右侧的非工作格未认清"):
            r_left.book.landing(replace(frame(), bench=(1, 1, 1, 0, 0, 0, 0, 0, 0, -1)))

    def test_f8_startup_auto_heals_empty_records_and_peeks_unregistered_ops(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import platform_win

        # 1) 盘面实况：2/5/6 已变空（旧装备仓/旧精锐锁/旧登记均过期）；8 号站精锐锏、9 号站未登记逻各斯、10 号站非目标霜叶
        opts = cfg(
            [("逻各斯", STACK), ("锏", STACK)],
            slots=[4, 6, 7, 8, 9, 10],
            initial={"6": "逻各斯"},
            locks={"5": "山"},
            gear_holders={"2": 0},
        )
        start = frame(("逻各斯", "甲", "乙", "丙", "丁", "戊"), occupied=[1, 8, 9, 10], money=50)
        r, w = ctl(opts, start)
        w.taken = {8: "锏", 9: "逻各斯", 10: "霜叶"}
        r.v.elite_hints = lambda img: ("normal", "normal", "normal", "normal", "normal", "normal", "normal", "elite", "normal", "normal")
        # 买完店里第 1 槽「逻各斯」（落入 7 号空位）后，在刷新处停下验盘
        with patch.object(r, "refresh", side_effect=Pause("本轮验盘结束")):
            with self.assertRaisesRegex(Pause, "本轮验盘结束"):
                r.run()
        self.assertEqual(r.book.holders, {})
        self.assertEqual(r.book.locked, {8: "锏"})
        self.assertEqual(r._auto_cleared_locks, {5})
        self.assertIn(5, r.book.allowed)
        self.assertNotIn(8, r.book.allowed)
        self.assertNotIn(10, r.book.allowed)
        self.assertEqual(r.book.held, {7: "逻各斯", 9: "逻各斯"})
        # 绝不能误卖 10 号保护干员霜叶
        self.assertFalse(any(e[1] == "X" for e in w.trace))

        # 2) 验证 Service 结束后自动把 _auto_cleared_locks 从 _paused_locks 与磁盘同步清除，绝不让僵尸锁复活
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("app.service.LOCAL", root / "local"), \
                 patch("app.service.DIAG", root / "diag"):
                svc = Service(cfg([("逻各斯", STACK)], slots=[6, 7, 8, 9, 10], locks={"5": "山"}))
                svc.save(svc.cfg)
                self.assertEqual(svc._paused_locks, {"5": "山"})
                svc._vision = type("V", (), {"warmup": lambda self: None})()
                fake_win = type("W", (), {"check": lambda self: None, "close": lambda self: None, "roi_fallbacks": 0})()
                with patch.object(svc.fail_safe, "wait", return_value=False), \
                     patch.object(platform_win, "GameWindow", return_value=fake_win), \
                     patch("vision.recognition.reader", return_value=None), \
                     patch("app.service.Controller") as ctl_cls:
                    c = ctl_cls.return_value
                    c._auto_cleared_locks = {5}
                    c._reconciled_slots = True
                    c.book.allowed = {5, 6, 7, 8, 9}
                    c.book.snapshot.return_value = {"initial": {"5": "逻各斯"}, "locks": {}, "gear_holders": {}, "gear_holder_items": {}, "beacon_targets": []}
                    c.book.reserved = set()
                    c.book.actions = {"逻各斯": STACK}
                    c.book.pending = {}
                    c.deferred_gifts = set()
                    c.review = False
                    c.band = None
                    c.size = (1680, 1004)
                    c.last_image = None
                    c.before = None
                    c.stats.report.return_value = {"attempts": 0, "completed": 0, "unfinished": 0, "valid_refresh": 0,
                                                   "unconfirmed_d": 0, "d_interrupted": 0, "windows": {}, "figures": {}, "trades": []}
                    svc._work("start", svc.cfg, {})
                self.assertEqual(svc._paused_locks, {})
                self.assertEqual(svc.cfg["locks"], {})
                self.assertEqual(svc.cfg["initial"], {"5": "逻各斯"})
                self.assertEqual(svc.cfg["slots"], [5, 6, 7, 8, 9])

    def test_pre_action_shimmer_auto_retries_while_real_missing_free_still_pauses(self):
        # 1) 刷新前 FREE 偶发 1 帧闪烁（0.20 -> 0.10s 后恢复 1.0）：自动重测通过并发送 1 次 D
        r1, w1 = ctl()
        orig_read1 = r1.read
        blinks = [replace(w1.s, free=0.20)]
        def blink_once(fast=False, full=False):
            if fast and blinks:
                return blinks.pop(0)
            return orig_read1(fast=fast, full=full)
        with patch.object(r1, "read", side_effect=blink_once):
            out1 = r1.refresh(w1.s)
        self.assertEqual([e[1] for e in w1.trace], ["D"])
        self.assertTrue(out1.aligned)

        # 2) 刷新前 FREE 真正消失（连续两次均 0.20）：绝不发 D，安全暂停
        r2, w2 = ctl()
        w2.s = replace(w2.s, free=0.20)
        with self.assertRaisesRegex(Pause, "刷新前画面或 FREE 标记已变"):
            r2.refresh(replace(w2.s, free=1.0))
        self.assertEqual(w2.trace, [])

        # 3) 卖出前出现 1 帧未对齐微抖：自动等稳复核后顺利卖出，绝不误停
        r3, w3 = ctl(start=cards())
        s_bought = r3.buy(w3.s, 0)
        orig_read3 = r3.read
        shimmers = [replace(s_bought, aligned=False, signature=777)]
        def shimmer_sale(fast=False, full=False):
            if fast and shimmers:
                return shimmers.pop(0)
            return orig_read3(fast=fast, full=full)
        with patch.object(r3, "read", side_effect=shimmer_sale):
            r3.sale(s_bought, 10)
        self.assertEqual(r3.book.pending, {})
        self.assertEqual([e[1] for e in w3.trace].count("X"), 1)

    def test_price_ocr_miss_rescans_once_and_unaffordable_card_skips_with_free(self):
        # 1) 目标卡价偶发漏读（price=None）-> 60ms 重扫一次读到 3 金后正常买入
        opts1 = cfg([("逻各斯", SELL)], balance=True, low=1, high=10)
        s_miss = frame(("逻各斯", "甲", "乙", "丙", "丁", "戊"), money=10, prices=(None, 2, 2, 2, 2, 2))
        r1, w1 = ctl(opts1, s_miss)
        orig_wait1 = r1.wait
        def fix_price_on_rescan(sec):
            orig_wait1(sec)
            if sec == 0.06:
                w1.s = replace(w1.s, prices=(3, 2, 2, 2, 2, 2))
        with patch.object(r1, "wait", side_effect=fix_price_on_rescan), \
             patch.object(r1, "refresh", side_effect=Pause("已买完停下")):
            with self.assertRaisesRegex(Pause, "已买完停下"):
                r1.run()
        self.assertEqual(r1.stats.report()["completed"], 1)

        # 2) 价格清晰（4金）但余额 3 金买不起，且有 FREE 且 >=2 金：跳过高费卡继续按 D 免费刷新！
        opts2 = cfg([("锏", STACK)], balance=True, low=1, high=10, limit=1)
        s_exp = frame(("锏", "甲", "乙", "丙", "丁", "戊"), money=3, prices=(4, 2, 2, 2, 2, 2), free=1.0)
        r2, w2 = ctl(opts2, s_exp)
        with self.assertRaisesRegex(Pause, "刷新上限"):
            r2.run()
        self.assertEqual([e[1] for e in w2.trace], ["D"])
        self.assertTrue(any("暂买不起" in (ev.get("text") or "") for ev in r2.stats.events))

        # 3) 真正只剩 1 金（<2 金）或无 FREE：仍安全暂停，绝不白刷
        r3, w3 = ctl(opts2, replace(s_exp, money=1))
        with self.assertRaisesRegex(Pause, "价格不清或余额不足"):
            r3.book.candidates(w3.s)
        r4, w4 = ctl(opts2, replace(s_exp, free=0.0))
        with self.assertRaisesRegex(Pause, "价格不清或余额不足"):
            r4.book.candidates(w4.s)

    def test_choice_respects_beacon_hold_without_false_and_allows_when_holding_beacon(self):
        opts = cfg(
            [("锏", STACK)],
            slots=[4, 5, 6, 7, 8, 9, 10],
            beacon_enabled=True,
            beacon_targets=[{"name": "缪尔赛思", "enabled": True, "quota": 2, "sent": 0}],
            beacon_hold_without=False,
        )
        s_ch = choice(("缪尔赛思", "卡达", "远牙"), occupied=[1, 2, 3])
        r, w = ctl(opts, s_ch)
        # 1) 装备栏无信标且未勾选无信标提前囤：三选一不拿缪尔赛思，改挑非目标卡达秒卖
        self.assertEqual(r.book.candidates(s_ch, choice=True, gear_names=r.gear_names), 4)
        # 即便三选一落入缪尔赛思（例如全为信标目标），hold_beacon=False 时进 pending 秒卖，绝不长期占死工作格！
        r.book.place(10, "缪尔赛思", "免费招募", hold_beacon=r.book.can_hold_beacon_op(s_ch, r.gear_names))
        self.assertEqual(r.book.held, {})
        self.assertIn(10, r.book.pending)

        # 2) 当装备栏里已有信标时：三选一立刻白嫖选中缪尔赛思并存入 held 待秒拖发货！
        r2, _ = ctl(opts, replace(s_ch, gear=(0, 0, 0, 0, 1)))
        r2.gear_names[4] = "信标"
        self.assertEqual(r2.book.candidates(replace(s_ch, gear=(0, 0, 0, 0, 1)), choice=True, gear_names=r2.gear_names), 3)
        r2.book.place(10, "缪尔赛思", "免费招募", hold_beacon=r2.book.can_hold_beacon_op(replace(s_ch, gear=(0, 0, 0, 0, 1)), r2.gear_names))
        self.assertEqual(r2.book.held, {10: "缪尔赛思"})

    def test_missed_rising_recovers_on_sustained_full_refresh_and_rejects_one_frame_flash(self):
        # 1) 复现 122133 漏捕上滑死锁：按 D 后跳过上滑帧、直接落稳为全新 6 张卡（且持续 >=45ms），
        #    无论期间是否抓到过 1 帧 unaligned，都必须安全确认换卡而不卡死暂停。
        new_cards = ("见钱眼开玩偶", "浊心斯卡蒂", "星源", "承曦格雷伊", "霍尔海雅", "克莱门莎")
        for had_unaligned in (False, True):
            r, w = ctl(cfg([("锏", STACK)], limit=1), frame(("甲", "乙", "丙", "丁", "", "己")))
            w.full_refresh_landed = lambda a, b: b.aligned and all(b.cards) and b.cards != a.cards
            orig_grab = w.grab
            def landed_grab(rect=None, *, _had=had_unaligned, _orig=orig_grab, _w=w):
                if _w.refresh_start is None:
                    return _orig(rect)
                _w.sleep(.018)
                elapsed = _w.clock() - _w.refresh_start
                if _had and elapsed < .090:
                    return replace(_w.s, aligned=False, signature=99, cards=("",)*6)
                return replace(_w.s, aligned=True, signature=2, cards=new_cards)
            w.grab = landed_grab
            res = r.refresh(w.s)
            self.assertEqual(res.cards, new_cards)
            self.assertEqual(r.stats.report()["valid_refresh"], 1)
            self.assertTrue(any(e.get("event") == "发现新卡落稳" for e in r.stats.events))

        # 2) 单帧（17ms）预刷闪现后紧跟空白退场与旧卡变暗：绝不能把 17ms 闪现误认为已落稳！
        r2, w2 = ctl(cfg([("锏", STACK)], limit=1))
        w2.full_refresh_landed = lambda a, b: b.aligned and all(b.cards) and b.cards == new_cards
        orig_grab2 = w2.grab
        def flash_then_fade(rect=None):
            if w2.refresh_start is None:
                return orig_grab2(rect)
            w2.sleep(.017)
            elapsed = w2.clock() - w2.refresh_start
            if .070 <= elapsed < .090:
                # 仅闪现 1 帧（<45ms）的新卡
                return replace(w2.s, aligned=True, signature=2, cards=new_cards)
            if .090 <= elapsed < .130:
                return replace(w2.s, aligned=False, signature=3, cards=("",)*6)
            return replace(w2.s, aligned=True, signature="渐暗", cards=w2.s.cards)
        w2.grab = flash_then_fade
        with self.assertRaises(Pause):
            r2.refresh(w2.s)
        self.assertEqual(r2.stats.report()["unconfirmed_d"], 1)

        # 3) 仅装入 5 张卡（缺 1 槽）哪怕 full_refresh_landed 被强制返回 True，仍受 all(occupied) 拦截！
        r3, w3 = ctl(cfg([("锏", STACK)], limit=1))
        w3.full_refresh_landed = lambda a, b: True
        orig_grab3 = w3.grab
        def partial_landed(rect=None):
            if w3.refresh_start is None:
                return orig_grab3(rect)
            w3.sleep(.018)
            return replace(w3.s, aligned=True, signature=2, cards=("", *new_cards[1:]))
        w3.grab = partial_landed
        with self.assertRaises(Pause):
            r3.refresh(w3.s)
        self.assertEqual(r3.stats.report()["unconfirmed_d"], 1)

    def test_sale_survives_post_choice_shop_fade_in_and_logs_species_cap_hint(self):
        # 1) 复现 123942 停机：三选一刚关时底层商店卡面渐显（occupied 补全，或闪 1 帧 unknown），
        #    只要工作格和待卖格（9号）仍在原位，sale() 应自动等稳继续按 X 卖出，绝不卡停！
        opts = cfg([("逻各斯", STACK)], slots=[7, 8, 9], initial={"8": "锏"})
        s_fading = frame(("", "隐德来希", "褐果", "", "风絮", "遥"), occupied=[1, 2, 3, 4, 5, 6, 8, 9, 10], token=10)
        s_full = frame(("歌利亚头盔", "隐德来希", "褐果", "", "风絮", "遥"), occupied=[1, 2, 3, 4, 5, 6, 8, 9, 10], token=11)
        r, w = ctl(opts, s_fading)
        r.book.pending[9] = ("逻各斯", "待卖精锐")
        w.taken = {8: "锏", 9: "逻各斯"}
        # 卖出前抓帧：先闪 1 帧 unknown，再切为 5 张卡全部显全的新 shop（occupied 相对 s_fading 有变化）
        seq = [replace(s_fading, kind="unknown", aligned=False, enabled=False)]
        orig_grab = w.grab
        def fade_in_grab(rect=None):
            if seq:
                w.sleep(.016)
                return seq.pop(0)
            if w.s is s_fading:
                w.s = s_full
            return orig_grab(rect)
        w.grab = fade_in_grab
        out = r.sale(s_fading, 9)
        self.assertEqual(r.book.pending, {})
        self.assertEqual(out.bench[8], 0)
        self.assertEqual([e[1] for e in w.trace].count("X"), 1)

        # 2) 若待卖格自己消失或工作格真变了，sale() 仍严格暂停不按 X！
        r_bad, w_bad = ctl(opts, s_full)
        r_bad.book.pending[9] = ("逻各斯", "待卖精锐")
        w_bad.s = replace(s_full, bench=frame(occupied=[1, 2, 3, 4, 5, 6, 8, 10]).bench)
        with self.assertRaisesRegex(Pause, "卖出前场景或待卖位置发生变化"):
            r_bad.sale(s_full, 9)
        self.assertFalse(any(e[1] == "X" for e in w_bad.trace))

        # 3) 仅 3 工作格且已在养「逻各斯」时刷到「诗怀雅」「黍」，candidates() 产出防卡死限流原因提示
        opts_cap = cfg(
            [("锏", STACK)],
            earn_mode="mix",
            earn_targets=[
                {"name": "诗怀雅", "action": STACK, "enabled": True},
                {"name": "黍", "action": STACK, "enabled": True},
                {"name": "逻各斯", "action": STACK, "enabled": True},
            ],
            slots=[7, 8, 9],
            initial={"9": "逻各斯"},
            balance=True,
            low=18,
            high=98,
        )
        s_cap = frame(("歌利亚头盔", "诗怀雅", "黍", "褐果", "风絮", "遥"), occupied=[1, 2, 3, 4, 5, 6, 9, 10], money=15)
        r_cap, _ = ctl(opts_cap, s_cap)
        self.assertIsNone(r_cap.book.candidates(s_cap))
        self.assertIsNotNone(r_cap.book.last_skip_hint)
        self.assertIn("最多同时养 1 种", r_cap.book.last_skip_hint[1])
        self.assertIn("诗怀雅", r_cap.book.last_skip_hint[1])
        self.assertIn("黍", r_cap.book.last_skip_hint[1])
