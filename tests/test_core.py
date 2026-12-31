from dataclasses import replace
import unittest
from app.controller import Controller
from app.rules import settings,Ledger,KEEP,STACK,SELL,Pause,equipment_excess
from app.simulator import frame,ToyShop,VirtualClock,simulate
from app.metrics import Metrics


def cfg(pairs=(("逻各斯",SELL),),**kwargs):
    options=dict(slots=[5,6,7,8,10],limit=5,targets=[
        {"name":name,"enabled":True,"action":mode} for name,mode in pairs])
    options.update(kwargs)
    return settings(options)


def ctl(opts=None, start=None, **kw):
    clock=VirtualClock()
    fake=ToyShop(clock,clock.sleep,start,**kw)
    runner=Controller(fake,fake,fake,opts or cfg(),clock=clock,sleep=clock.sleep,mode="模拟",
                      items=["盾","锤","石"], operators=["山","远牙","逻各斯","浊心斯卡蒂","甲","乙","卡达","空弦"])
    return runner,fake


def cards(n="逻各斯",**kw):
    return frame((n,"远牙","空弦","卡达","锏","山"),**kw)


def choice(opts=("远牙","浊心斯卡蒂","山"),**kw):
    return frame(("", "", "", *opts),choice=True,**kw)


class TestSafety(unittest.TestCase):
    def test_no_free_or_disabled(self):
        for s in [frame(free=.899),frame(enabled=False),choice(),frame(aligned=False)]:
            r,w=ctl(start=s)
            with self.assertRaises(Pause):
                r.refresh(s)
            self.assertEqual(w.trace,[])

    def test_no_overlap_and_late_cards(self):
        r,w=ctl(cadence=1)
        result=r.refresh(w.s)
        self.assertIn("逻各斯",result.cards)
        self.assertGreaterEqual(w.polls[0][1],.060)
        self.assertGreaterEqual(w.polls[-1][1],.252)
        self.assertEqual(len(w.trace),1)
        r.active_refresh=True
        with self.assertRaises(Pause):
            r.refresh(w.s)
        self.assertEqual(len(w.trace),1)

    def test_only_residual(self):
        r,w=ctl()
        w.drops=True
        with self.assertRaises(Pause):
            r.run()
        self.assertEqual(len(w.trace),1)
        self.assertFalse(r.stats.refresh)
        self.assertFalse(w.pressed)
        self.assertGreater(w.releases,0)

    def test_no_click_until_motion_complete(self):
        r,w=ctl(cadence=1)
        r.refresh(w.s)
        r.buy(w.s,3)
        d,click=w.trace[:2]
        self.assertGreaterEqual(click[0]-d[0],.27)
        self.assertFalse(w.problems)

    def test_live_refresh_respects_game_d_cooldown(self):
        # 稳健档死守 0.37s 冷却，极速档压缩到 0.26s 贴墙线
        r_steady,w_steady=ctl(cfg(speed_mode="steady"),cadence=1)
        r_steady.mode="实机"
        s=r_steady.refresh(w_steady.s)
        r_steady.refresh(s)
        ds=[x[0] for x in w_steady.trace if x[1]=="D"]
        self.assertEqual(len(ds),2)
        self.assertGreaterEqual(ds[1]-ds[0],.37)

        r_fast,w_fast=ctl(cfg(speed_mode="fast"),cadence=1)
        r_fast.mode="实机"
        sf=r_fast.refresh(w_fast.s)
        r_fast.refresh(sf)
        df=[x[0] for x in w_fast.trace if x[1]=="D"]
        self.assertEqual(len(df),2)
        self.assertGreaterEqual(df[1]-df[0],.26)
        self.assertLess(df[1]-df[0],ds[1]-ds[0])

    def test_live_dropped_d_retries_once_only_when_free_and_unchanged(self):
        r,w=ctl(cadence=1)
        r.mode="实机"
        orig_key=w.key
        drops=[1]
        def drop_first_d(name,hold=20):
            if name=="D" and drops[0]>0:
                drops[0]-=1
                w.trace.append((w.clock(),"D",None,None,hold))
                return
            orig_key(name,hold)
        w.key=drop_first_d
        res=r.refresh(w.s)
        self.assertTrue(res.aligned)
        self.assertEqual(sum(x[1]=="D" for x in w.trace),2)

    def test_live_dropped_d_never_retries_if_free_gone(self):
        r,w=ctl(cadence=1)
        r.mode="实机"
        def drop_and_lose_free(name,hold=20):
            w.trace.append((w.clock(),"D",None,None,hold))
            w.s=replace(w.s,free=.1)
        w.key=drop_and_lose_free
        with self.assertRaises(Pause):
            r.refresh(w.s)
        self.assertEqual(sum(x[1]=="D" for x in w.trace),1)

    def test_alternate_name(self):
        s=cards("拉普兰德")
        r,w=ctl(cfg([("拉普兰德",SELL)]),s)
        w.fail_read=True
        with self.assertRaises(Pause):
            r.run()
        self.assertEqual(w.trace,[])

    def test_card_swaps_during_final_read(self):
        r,w=ctl(start=cards())
        def swap(img,slot):
            w.s=cards("星极",token=17)
            return "逻各斯"
        w.read_slot=swap
        r.buy(w.s,0)
        self.assertEqual(w.trace,[])

    def test_switch_foreground(self):
        r,w=ctl()
        w.foreground=False
        with self.assertRaises(Pause):
            r.run()
        self.assertFalse(w.trace)
        self.assertEqual(w.releases,1)

    def test_exception_after_keydown(self):
        r,w=ctl()
        old=w.sleep
        def stop(t):
            if w.pressed:
                w.foreground=False
            old(t)
        w.sleep=stop
        with self.assertRaises(Pause):
            r.run()
        self.assertFalse(w.pressed)
        self.assertEqual(w.releases,1)

    def test_missing_frame_blocks_input(self):
        r,w=ctl(start=replace(cards(),bench=(-1,)*10))
        with self.assertRaises(Pause):
            r.run()
        self.assertEqual(w.trace,[])

    def test_unclickable_destination(self):
        r,w=ctl(cfg(slots=[5,6,7,8]),cards())
        with self.assertRaises(Pause):
            r.run()
        self.assertFalse(w.trace)

    def test_unstable_price(self):
        r,w=ctl(start=cards(prices=(None,)*6))
        with self.assertRaises(Pause):
            r.buy(w.s,0)
        self.assertFalse(w.trace)

    def test_changed_free_between_check_and_d(self):
        r,w=ctl(start=frame(free=.20))
        with self.assertRaises(Pause):
            r.refresh(frame())
        self.assertFalse(w.trace)


class TestTrade(unittest.TestCase):
    def test_direct(self):
        r,w=ctl(start=cards())
        s=r.buy(w.s,0)
        self.assertEqual(set(r.book.pending),{10})
        out=r.sale(s,10)
        self.assertEqual(out.bench,(0,)*10)
        self.assertEqual(r.stats.report()["completed"],1)
        self.assertEqual([x[1] for x in w.trace],["click","click","X"])

    def test_leave_one(self):
        s=cards(occupied=[5,6,7,8])
        r,w=ctl()
        with self.assertRaises(Pause):
            r.book.candidates(s)
        book=Ledger(cfg([("逻各斯",STACK)],initial={"6":"逻各斯","7":"逻各斯"}))
        self.assertEqual(book.candidates(s),0)
        self.assertIsNone(book.candidates(frame(occupied=[5,6,7,8])))

    def test_keep_lock(self):
        opts=cfg([("逻各斯",KEEP)],initial={"5":"逻各斯","6":"逻各斯"})
        r,w=ctl(opts,cards(occupied=[5,6]))
        w.on_click=lambda game,i:setattr(game,'s',choice(occupied=[5],token=1))
        r.buy(w.s,0)
        self.assertEqual(r.book.locked,{5:"逻各斯"})
        self.assertIn("逻各斯",r.book.reserved)
        self.assertEqual(r.book.snapshot()["initial"],{})
        with self.assertRaises(Pause):
            r.book.permit(5)

    def test_two_targets_hold(self):
        bk=Ledger(cfg([("甲",STACK),("乙",KEEP)]))
        for i,n in [(10,"甲"),(8,"乙"),(7,"甲"),(6,"乙")]:
            bk.place(i,n,"买入")
        self.assertEqual((bk.count("甲"),bk.count("乙")),(2,2))
        self.assertEqual(bk.landing(frame(occupied=[1,2,3,4,6,7,8,9,10])),5)

    def test_chain_first_pick_complete_then_pending_sales(self):
        opts=cfg([("逻各斯",STACK),("浊心斯卡蒂",KEEP)],slots=[5,6,7,8,9,10],
                 initial={"5":"逻各斯","6":"逻各斯","7":"浊心斯卡蒂","8":"浊心斯卡蒂"})
        r,w=ctl(opts,cards(occupied=[5,6,7,8]))
        scenes=[choice(occupied=[5,7,8],token=1),
                choice(("山","卡达","远牙"),occupied=[5,7],token=2),
                frame(occupied=[5,7,10],token=3,free=.1)]
        def take(game,i):
            game.s=scenes.pop(0)
        w.on_click=take
        with self.assertRaisesRegex(Pause,"免费"):
            r.run()
        self.assertEqual([x[3] for x in w.trace if x[1]=="click" and x[2]=="card"],[1,5,4])
        self.assertEqual([x[1] for x in w.trace[:3]],["click"]*3)
        self.assertEqual([x[3] for x in w.trace if x[1]=="click" and x[2]=="bench"],[5,10])
        self.assertEqual(r.book.locked,{7:"浊心斯卡蒂"})
        self.assertNotIn("浊心斯卡蒂",r.book.actions)
        self.assertFalse(r.book.pending)

    def test_choice_respects_action(self):
        for speed, min_wait in (("steady", .18), ("fast", .13)):
            for action in (SELL,STACK,KEEP):
                opts=cfg([("山",action)],speed_mode=speed)
                r,w=ctl(opts,choice(("卡达","山","空弦")))
                w.on_click=lambda game,i:setattr(game,"s",frame(occupied=[10]))
                t0=r.clock()
                r.buy(w.s,r.book.candidates(w.s,True))
                self.assertGreaterEqual(w.trace[0][0]-t0,min_wait)
                self.assertEqual(w.trace[0][4],2)
                self.assertEqual(r.book.count("山"),int(action!=SELL))
                self.assertEqual(bool(r.book.pending),action==SELL)

    def test_choice_entrance_glow_fade_does_not_trigger_verify_retry(self):
        opts=cfg([("山",STACK)],speed_mode="fast")
        s0=choice(("卡达","山","空弦"),token=1)
        r,w=ctl(opts,s0)
        # 模拟过场 0.13s 后三选一入场微光消退导致 signature 改变，但同槽仍是“山”且画面停稳
        orig_wait=r.wait
        def glow_fade(sec):
            orig_wait(sec)
            if sec>=0.10:
                w.s=choice(("卡达","山","空弦"),token=2)
        w.on_click=lambda game,i:setattr(game,"s",frame(occupied=[10],token=3))
        from unittest.mock import patch
        with patch.object(r,"wait",side_effect=glow_fade):
            after=r.buy(s0,4)
        self.assertEqual(after.kind,"shop")
        self.assertEqual(r.retry,0)
        self.assertEqual(r.book.held,{10:"山"})

    def test_choice_unknown(self):
        with self.assertRaises(Pause):
            Ledger(cfg()).candidates(choice(("","山","锏")),True)

    def test_choice_battlefield_chain_fusion_continues_cleanly(self):
        opts=cfg([("历阵锐枪芬",STACK)],slots=[6,7,8,9,10])
        r,w=ctl(opts,choice(("逻各斯","山","锏"),occupied=[10],token=1))
        r.book.pending[10]=("历阵锐枪芬","待卖精锐")
        # 免费三选一选到逻各斯后与场上两只合成精锐，备战区未变并直接弹出下一次三选一
        w.on_click=lambda game,i:setattr(game,"s",choice(("遥","荒芜拉普兰德","引星棘刺"),occupied=[10],token=2))
        after=r.buy(w.s,3)
        self.assertEqual(after.kind,"choice")
        self.assertEqual(after.cards[3],"遥")
        self.assertEqual(r.book.held,{})
        self.assertEqual(r.book.pending,{10:("历阵锐枪芬","待卖精锐")})

    def test_choice_transient_confirm_frame_does_not_abort_completed_recruit(self):
        opts=cfg([("诗怀雅",STACK)],slots=[6,7,8,9,10])
        r,w=ctl(opts,choice(("机械师","遥","魔王"),occupied=[10],token=1))
        r.book.pending[10]=("诗怀雅","待卖精锐")
        # 双击三选一后先短时停在“确认购买”界面，再完成招募切回普通商店
        def click_with_confirm(game,i):
            game.s=choice(("确认购买","遥","魔王"),occupied=[10],token=2)
            game.scheduled=(game.clock()+0.12,frame(occupied=[9,10],token=3))
        w.on_click=click_with_confirm
        after=r.buy(w.s,3)
        self.assertEqual(after.kind,"shop")
        self.assertEqual(r.book.pending[9],("机械师","三选一"))

    def test_gift_new_and_locked_name(self):
        r,w=ctl(cfg([("甲",STACK)],locks={"6":"逻各斯"}),cards("甲",occupied=[6]))
        def gift(game,i):
            game.s=replace(game.s,cards=("",*game.s.cards[1:]),bench=frame(occupied=[6,10,8]).bench,signature=2)
            game.taken={10:"甲",8:"逻各斯"}
        w.on_click=gift
        s=r.buy(w.s,0)
        self.assertEqual(r.book.held,{10:"甲"})
        self.assertEqual(set(r.book.pending),{8})
        r.sale(s,8)
        self.assertEqual(r.book.locked,{6:"逻各斯"})

    def test_refill_same_name(self):
        r,w=ctl(start=cards())
        s=r.buy(w.s,0)
        w.s=s=replace(s,pending=True)
        def same_refill(game,kind,i):
            game.s=replace(s,pending=False)
            game.viewing=""
        w.on_sell=same_refill
        with self.assertRaisesRegex(Pause,"同名"):
            r.sale(s,10)
        self.assertEqual(sum(x[1]=="X" for x in w.trace),1)

    def test_refill_different_target(self):
        r,w=ctl(cfg([("逻各斯",SELL),("乙",STACK)]),cards())
        s=r.buy(w.s,0)
        w.s=s=replace(s,pending=True)
        def refill(game,kind,i):
            game.s=replace(s,pending=False)
            game.taken[i]="乙"
        w.on_sell=refill
        r.sale(s,10)
        self.assertEqual(r.book.held,{10:"乙"})
        self.assertEqual(sum(x[1]=="X" for x in w.trace),1)

    def test_sale_no_result(self):
        r,w=ctl(start=cards())
        s=r.buy(w.s,0)
        w.on_sell=lambda *args:None
        with self.assertRaises(Pause):
            r.sale(s,10)
        self.assertEqual(sum(x[1]=="X" for x in w.trace),1)
        self.assertEqual(r.stats.report()['unfinished'],1)

    def test_sale_resettles_on_shop_tail_motion(self):
        r,w=ctl(start=cards())
        s=r.buy(w.s,0)
        orig_motion=r.v.motion
        calls=[0]
        def jitter_once(a,b):
            calls[0]+=1
            return 1.8 if calls[0]==1 else orig_motion(a,b)
        r.v.motion=jitter_once
        after=r.sale(s,10)
        self.assertEqual(after.bench[9],0)
        self.assertEqual(sum(x[1]=="X" for x in w.trace),1)

    def test_gear_clean(self):
        gear=("盾","盾","锤","盾","石")
        r,w=ctl(cfg(keep={"盾":2,"锤":1},clear_gear=True),frame(gear=gear))
        for _ in range(4):
            r.equipment(w.s)
        self.assertEqual(w.s.equipment,("盾","盾","锤","",""))
        self.assertEqual(sum(x[1]=="X" for x in w.trace),2)
        # 清单允许超过 4 件（配合装备仓干员最多 24 件），但实机装备栏仍强制最多留 4 件预留 1 格周转
        self.assertEqual(cfg(keep={"盾":8})["keep"]["盾"],8)
        self.assertEqual(equipment_excess(("盾","盾","盾","盾","盾"),{"盾":8}),5)
        self.assertEqual(equipment_excess(("盾","盾","","",""),{"盾":3},stored_counts={"盾":2}),2)
        with self.assertRaises(ValueError):
            cfg(keep={"盾":25})

    def test_unknown_gear_never_sold(self):
        r,w=ctl(cfg(clear_gear=True),frame(gear=("盾","","","","未登记")))
        self.assertIs(r.equipment(w.s), w.s)
        self.assertTrue(r.normal(w.s))
        self.assertFalse(any(x[1]=="X" for x in w.trace))

    def test_balance_limits(self):
        bk=Ledger(cfg([("甲",SELL),("乙",SELL)],balance=True,refill="乙"))
        for amount,slot in [(8,1),(35,1),(45,0)]:
            s=frame(("甲","乙","卡达","山","锏","空弦"),money=amount)
            self.assertEqual(bk.candidates(s),slot)
        with self.assertRaises(Pause):
            bk.candidates(replace(s,money=None))

    def test_transient_money_glow_recovers_before_pause(self):
        s=frame(("空弦","卡达","山","锏","真言","遥"),money=None,free=.1)
        r,w=ctl(cfg([("空弦",SELL)],balance=True,refill="空弦"),s)
        orig_read=r.read
        calls=[0]
        def flash_then_clear(fast=False,full=False):
            calls[0]+=1
            if not fast and calls[0]>=2:
                w.s=replace(w.s,money=7)
            return orig_read(fast,full)
        r.read=flash_then_clear
        with self.assertRaisesRegex(Pause,"免费"):
            r.run()
        self.assertEqual(sum(x[1]=="X" for x in w.trace),1)

    def test_coin_gear_drags_to_swire_before_sale_and_destroys_other_gear(self):
        opts=cfg((),earn_mode="focus",
                 earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK}],
                 use_coin_gear=True,clear_gear=True,keep={},
                 initial={"7":"诗怀雅","8":"诗怀雅"},slots=[6,7,8,9,10])
        start=frame(("诗怀雅","远牙","空弦","卡达","锏","山"),occupied=[7,8],money=6)
        r,w=ctl(opts,start)
        w.taken={7:"诗怀雅",8:"诗怀雅"}
        seq=[
            choice(("风丸","卡达","远牙"),occupied=[7],gear=("","盟约之币","","盾","盟约之币"),token=1),
            frame(("远牙","卡达","山","锏","真言","遥"),occupied=[7,10],
                  gear=("","盟约之币","","盾","盟约之币"),token=2,free=.1),
        ]
        def step_click(game,i):
            game.s=seq.pop(0)
            if game.s.kind=="shop":
                game.taken={7:"诗怀雅",10:"风丸"}
        w.on_click=step_click
        with self.assertRaisesRegex(Pause,"免费"):
            r.run()
        # 先拖两枚盟约之币给 7 号格精锐诗怀雅，再按 X 销毁 4 号格防爆盾，最后才卖精锐诗怀雅和三选一风丸
        drags=[e for e in w.trace if e[1]=="drag"]
        self.assertEqual([(e[2],e[3],e[4],e[5]) for e in drags],
                         [("gear",5,"bench_drag",7),("gear",2,"bench_drag",7)])
        x_targets=[e[2] for e in w.trace if e[1]=="X"]
        self.assertEqual(x_targets[0],("gear",4))
        self.assertEqual(set(x_targets[1:]),{("bench",7),("bench",10)})
        # 两个盟约之币的拖拽都发生在卖 7 号精锐诗怀雅之前
        last_drag_idx=max(i for i,e in enumerate(w.trace) if e[1]=="drag")
        sell_swire_idx=next(i for i,e in enumerate(w.trace) if e[1]=="X" and e[2]==("bench",7))
        self.assertLess(last_drag_idx,sell_swire_idx)
        self.assertEqual(w.s.gear,(0,0,0,0,0))

    def test_coin_gear_fallback_to_controlled_operator_and_never_destroyed_when_empty(self):
        # 1) 备战区没有诗怀雅但有可控三选一干员（10号格）→ 拖给 10 号格
        opts=cfg([("诗怀雅",STACK)],use_coin_gear=True,clear_gear=True,keep={})
        r,w=ctl(opts,frame(occupied=[10],gear=("","盟约之币","","","")))
        r.book.pending[10]=("风丸","三选一")
        w.taken={10:"风丸"}
        out=r.equipment(w.s)
        self.assertEqual(out.gear,(0,0,0,0,0))
        self.assertEqual([(e[2],e[3],e[4],e[5]) for e in w.trace if e[1]=="drag"],
                         [("gear",2,"bench_drag",10)])
        self.assertFalse(any(e[1]=="X" for e in w.trace))
        # 2) 备战区没有任何可控干员（仅有锁格精锐）→ 绝不销毁盟约之币，只按 X 销毁其他装备
        opts2=cfg([("诗怀雅",STACK)],use_coin_gear=True,clear_gear=True,keep={},locks={"6":"诗怀雅"})
        r2,w2=ctl(opts2,frame(occupied=[6],gear=("盾","盟约之币","","","")))
        out2=r2.equipment(w2.s)
        self.assertEqual(out2.gear,(0,1,0,0,0))
        self.assertEqual([e[2] for e in w2.trace if e[1]=="X"],[("gear",1)])
        self.assertFalse(any(e[1]=="drag" for e in w2.trace))

    def test_earn_mode_auto_and_focus_switching(self):
        opts_auto=cfg([("逻各斯",SELL)],earn_mode="auto",low=20,high=40,
                      earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK}])
        bk=Ledger(opts_auto)
        s=frame(("逻各斯","诗怀雅","卡达","山","锏","空弦"),money=50)
        self.assertEqual(bk.candidates(s),0)
        self.assertEqual(bk.candidates(replace(s,money=15)),1)
        self.assertEqual(bk.candidates(replace(s,money=30)),1)
        self.assertEqual(bk.candidates(replace(s,money=40)),0)
        opts_focus=cfg([("逻各斯",SELL)],earn_mode="focus",
                       earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK}])
        bk_f=Ledger(opts_focus)
        self.assertEqual(bk_f.candidates(replace(s,money=99)),1)

    def test_mix_mode_three_stage_priority_and_main_slot_reservation(self):
        # 边刷边运营（多管齐下）：low=15, high=70
        opts=cfg([("锏",KEEP)],earn_mode="mix",low=15,high=70,
                 earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK},
                               {"name":"黍","enabled":True,"action":STACK}],
                 slots=[7,8,9,10])
        bk=Ledger(opts)
        # 1) 低于低线（money=10 < 15）：停买主目标锏，专心运营买诗怀雅
        s_low=frame(("锏","诗怀雅","卡达","山","远牙","空弦"),money=10)
        self.assertEqual(bk.candidates(s_low),1)
        # 2) 低线～高线之间（money=40）：主目标和运营同刷，同屏出现时主目标「锏」优先于「诗怀雅」
        s_mid=frame(("诗怀雅","锏","卡达","山","远牙","空弦"),money=40)
        self.assertEqual(bk.candidates(s_mid),1)
        # 3) 空位紧张留坑护栏（4 个工作格 cap=2，已持有 1 只诗怀雅且还没持有主目标锏）：
        #    仅剩最后 1 个新开名额必须留给主目标「锏」，不让新运营干员「黍」把坑占满！
        bk_tight=Ledger(cfg([("锏",KEEP)],earn_mode="mix",low=15,high=70,
                            earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK},
                                          {"name":"黍","enabled":True,"action":STACK}],
                            slots=[7,8,9,10],initial={"10":"诗怀雅"}))
        s_only_shu=frame(("黍","卡达","山","远牙","空弦","真言"),occupied=[10],money=40)
        self.assertIsNone(bk_tight.candidates(s_only_shu))
        # 但已在手的诗怀雅可继续买凑对子，主目标锏也可进入预留坑
        self.assertEqual(bk_tight.candidates(frame(("黍","诗怀雅","卡达","山","远牙","空弦"),occupied=[10],money=40)),1)
        self.assertEqual(bk_tight.candidates(frame(("黍","锏","卡达","山","远牙","空弦"),occupied=[10],money=40)),1)
        # 4) 能立刻 3 合 1 的运营对子（2 只诗怀雅）最优先，即使同屏也有主目标锏
        bk_pair=Ledger(cfg([("锏",KEEP)],earn_mode="mix",low=15,high=70,
                           earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK}],
                           slots=[6,7,8,9,10],initial={"9":"诗怀雅","10":"诗怀雅"}))
        self.assertEqual(bk_pair.candidates(frame(("锏","诗怀雅","卡达","山","远牙","空弦"),occupied=[9,10],money=40)),1)
        # 5) 达到高线（money=75 >= 70）：停止新买运营干员防 99 溢出，只买主目标；但备战区已有 2 只运营对子时顺手合精锐清位
        self.assertIsNone(bk.candidates(frame(("诗怀雅","黍","卡达","山","远牙","空弦"),money=75)))
        self.assertEqual(bk.candidates(frame(("诗怀雅","锏","卡达","山","远牙","空弦"),money=75)),1)
        self.assertEqual(bk_pair.candidates(frame(("诗怀雅","卡达","山","远牙","空弦","真言"),occupied=[9,10],money=75)),0)

    def test_dynamic_slot_cap_prevents_deadlock_with_four_stack_targets(self):
        # 5 个工作格最多同时在手 5-2=3 种凑精锐目标：开启 4 个目标（诗怀雅/黍/逻各斯/锏）也不会卡死
        opts=cfg([("诗怀雅",STACK),("黍",STACK),("逻各斯",STACK),("锏",STACK)],
                 slots=[6,7,8,9,10],
                 initial={"10":"诗怀雅","9":"黍","8":"逻各斯"})
        bk=Ledger(opts)
        # 已有 3 种在手，商店只有第 4 种「锏」时必须暂缓跳过（返回 None）
        s_only_fourth=frame(("锏","卡达","山","远牙","空弦","真言"),occupied=[8,9,10])
        self.assertIsNone(bk.candidates(s_only_fourth))
        # 商店出现已在手的「逻各斯」时正常买入凑对子
        s_in_hand=frame(("锏","逻各斯","卡达","山","远牙","空弦"),occupied=[8,9,10])
        self.assertEqual(bk.candidates(s_in_hand),1)
        # 三选一也不能硬拿第 4 种「锏」打破上限，应改选非目标「风丸」立刻卖掉
        c_overflow=choice(("锏","风丸","遥"),occupied=[8,9,10])
        self.assertEqual(bk.candidates(c_overflow,choice=True),4)
        # 仅 3 个工作格时上限为 1 种；已有 1 种在手则跳过其他新凑精锐目标
        bk3=Ledger(cfg([("诗怀雅",STACK),("黍",STACK)],slots=[8,9,10],initial={"10":"诗怀雅"}))
        self.assertIsNone(bk3.candidates(frame(("黍","卡达","山","远牙","空弦","真言"),occupied=[10])))
        # 3 个工作格刚合出精锐诗怀雅（在 pending 即将卖出）进三选一时，仍应正确算出 3 格容量并白嫖免费的逻各斯
        bk3_choice=Ledger(cfg([("诗怀雅",STACK),("逻各斯",STACK)],slots=[8,9,10]))
        bk3_choice.pending[10]=("诗怀雅","待卖精锐")
        self.assertEqual(bk3_choice.candidates(choice(("遥","逻各斯","真言"),occupied=[10]),choice=True),4)
        # 直接秒卖不受动态限流限制，2 格也能买
        bk2=Ledger(cfg([("逻各斯",SELL)],slots=[9,10]))
        self.assertEqual(bk2.candidates(frame(("逻各斯","卡达","山","远牙","空弦","真言"))),0)

    def test_auto_earn_mode_finishes_leftover_earn_pair_after_switching_to_main(self):
        opts=cfg([("逻各斯",STACK),("锏",STACK)],earn_mode="auto",low=20,high=40,
                 earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK}],
                 slots=[6,7,8,9,10],initial={"9":"诗怀雅","10":"诗怀雅"})
        bk=Ledger(opts)
        # 资金 >= 40 切回主目标后，若备战区已有 2 只诗怀雅对子，顺手补第 3 只合精锐腾位
        s_pair=frame(("诗怀雅","卡达","山","远牙","空弦","真言"),occupied=[9,10],money=45)
        self.assertEqual(bk.candidates(s_pair),0)
        # 若备战区只有 1 只诗怀雅单张，切回主目标后不再买诗怀雅
        bk_single=Ledger(cfg([("逻各斯",STACK),("锏",STACK)],earn_mode="auto",low=20,high=40,
                             earn_targets=[{"name":"诗怀雅","enabled":True,"action":STACK}],
                             slots=[6,7,8,9,10],initial={"10":"诗怀雅"}))
        s_single=frame(("诗怀雅","卡达","山","远牙","空弦","真言"),occupied=[10],money=45)
        self.assertIsNone(bk_single.candidates(s_single))

    def test_discover_gear_handles_collapsed_shop_and_restores(self):
        opts=cfg([("诗怀雅",STACK)],use_coin_gear=True,clear_gear=True,keep={})
        r,w=ctl(opts,frame(occupied=[10],gear=("","盾","","","")))
        r.book.held[10]="诗怀雅"
        collapsed={"on":False}
        orig_click=w.click
        orig_scan=w.scan
        def shop_toggle(size):
            return ("toggle",0)
        w.shop_toggle=shop_toggle
        w.shop_collapsed=lambda img: collapsed["on"]
        def click_collapse(kind,i,count=1):
            if kind=="toggle":
                collapsed["on"]=False
                w.selected=None
                w.viewing=""
                w.trace.append((w.clock(),"click",kind,i,count))
                return
            orig_click(kind,i,count)
            if kind=="gear":
                collapsed["on"]=True
        def scan_collapse(img,**kw):
            s=orig_scan(img,**kw)
            return replace(s,kind="unknown",enabled=False,aligned=False) if collapsed["on"] else s
        orig_key=w.key
        def key_expand(name,hold=20):
            orig_key(name,hold)
            if name=="X":
                collapsed["on"]=False
        w.click=click_collapse
        w.scan=scan_collapse
        w.key=key_expand
        # 强制通过点开详情识别（隐藏 equipment 直读字段）
        w.s=replace(w.s,equipment=("",)*5)
        w.detail=lambda img: "盾" if collapsed["on"] else ""
        out=r.equipment(w.s)
        self.assertEqual(out.gear,(0,0,0,0,0))
        self.assertEqual([e[2] for e in w.trace if e[1]=="X"],[("gear",2)])

    def test_coin_gear_learns_once_then_drags_remaining_without_clicking(self):
        opts=cfg([("诗怀雅",STACK)],use_coin_gear=True,clear_gear=True,keep={},slots=[6,7,8,9,10])
        r,w=ctl(opts,frame(occupied=[10],gear=("","","盟约之币","盟约之币","盟约之币")))
        r.book.held[10]="诗怀雅"
        w.taken={10:"诗怀雅"}
        learned={"coin":False}
        orig_scan=w.scan
        def scan_with_coin_cache(img,**kw):
            s=orig_scan(img,**kw)
            if not learned["coin"]:
                return replace(s,equipment=("",)*5)
            return replace(s,equipment=tuple("盟约之币" if n=="盟约之币" else "" for n in s.equipment))
        def learn_coin(scene,slot,name="盟约之币"):
            if name=="盟约之币" and not learned["coin"]:
                learned["coin"]=True
                return True
            return False
        w.scan=scan_with_coin_cache
        w.learn_gear=learn_coin
        s=w.scan(w.s)
        for _ in range(4):
            nxt=r.equipment(s)
            if nxt is s:
                break
            s=nxt
        self.assertEqual(w.s.gear,(0,0,0,0,0))
        # 仅第 1 枚（5 号格）点开详情并学习，4 号格和 3 号格免点直接从右到左连拖！
        gear_clicks=[e[3] for e in w.trace if e[1]=="click" and e[2]=="gear"]
        self.assertEqual(gear_clicks,[5])
        drags=[(e[2],e[3],e[4],e[5]) for e in w.trace if e[1]=="drag"]
        self.assertEqual(drags,[("gear",5,"bench_drag",10),
                                ("gear",4,"bench_drag",10),
                                ("gear",3,"bench_drag",10)])

    def test_non_coin_gear_clears_right_to_left_without_pre_clicking_other_slots(self):
        opts=cfg([("诗怀雅",STACK)],use_coin_gear=True,clear_gear=True,keep={"盾":1},slots=[6,7,8,9,10])
        r,w=ctl(opts,frame(occupied=[10],gear=("","","石","盾","石")))
        r.book.held[10]="诗怀雅"
        w.taken={10:"诗怀雅"}
        collapsed={"on":False}
        orig_click=w.click
        orig_scan=w.scan
        orig_key=w.key
        w.shop_toggle=lambda size:("toggle",0)
        w.shop_collapsed=lambda img:collapsed["on"]
        def click_sim(kind,i,count=1):
            if kind=="toggle":
                collapsed["on"]=False
                w.selected=None
                w.viewing=""
                w.trace.append((w.clock(),"click",kind,i,count))
                return
            orig_click(kind,i,count)
            if kind=="gear":
                collapsed["on"]=True
        def scan_sim(img,**kw):
            s=orig_scan(img,**kw)
            if collapsed["on"]:
                return replace(s,kind="unknown",enabled=False,aligned=False)
            return replace(s,equipment=("",)*5)
        def key_sim(name,hold=20):
            orig_key(name,hold)
            if name=="X":
                collapsed["on"]=False
        w.click=click_sim
        w.scan=scan_sim
        w.key=key_sim
        s=w.scan(w.s)
        for _ in range(5):
            nxt=r.equipment(s)
            if nxt is s:
                break
            s=nxt
        self.assertEqual(w.s.equipment,("","","","盾",""))
        # 从右到左依次：点 5 号石立即按 X 烧掉（不先点 3/4）→ 点 4 号盾保留 → 恢复商店后点 3 号石立即按 X 烧掉
        gear_clicks=[e[3] for e in w.trace if e[1]=="click" and e[2]=="gear"]
        self.assertEqual(gear_clicks,[5,4,3])
        x_targets=[e[2] for e in w.trace if e[1]=="X"]
        self.assertEqual(x_targets,[("gear",5),("gear",3)])
        toggle_clicks=[e for e in w.trace if e[1]=="click" and e[2]=="toggle"]
        self.assertEqual(len(toggle_clicks),1)

    def test_metrics(self):
        report=simulate()
        self.assertEqual(report["problems"],[])
        self.assertIn("不参与",report["acceptance"])
        self.assertGreater(report["windows"]["60"]["completed"],0)
        self.assertTrue(all(x["covered"] for x in report["windows"].values()))
        self.assertFalse(simulate(3)["windows"]["10"]["covered"])


if __name__=="__main__":
    unittest.main()
