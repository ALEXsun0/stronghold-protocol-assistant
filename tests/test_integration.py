"""整条入口、异常记录和锁格持久性均在不连接游戏的条件下验证。"""
import unittest
from dataclasses import replace
from unittest.mock import patch,MagicMock
import tkinter as tk

from app import service
from app.rules import SELL, STACK, Pause
from app.simulator import frame,simulate
from app.compare import compare
from tests.test_core import cfg,ctl,cards


class InterruptedRuns(unittest.TestCase):
    def test_click_interruption_does_not_disappear(self):
        r,w=ctl(start=cards())
        with patch.object(w,"click",side_effect=Pause("模拟一击后失焦")):
            with self.assertRaises(Pause):
                r.run()
        result=r.stats.report()
        self.assertEqual((result["attempts"],result["completed"],result["unfinished"]),(1,0,1))
        self.assertEqual(result["windows"]["10"]["interrupted_clicks"],1)
        self.assertIsNone(result["trades"][0]["click"])
        self.assertEqual(w.releases,1)

    def test_d_interruption_is_not_success(self):
        r,w=ctl()
        with patch.object(w,"key",side_effect=Pause("模拟出错")):
            with self.assertRaises(Pause):
                r.run()
        result=r.stats.report()
        self.assertEqual(result["d_interrupted"],1)
        self.assertEqual(result["valid_refresh"],0)

    def test_delayed_refill_after_full_bench(self):
        r,w=ctl(cfg([("逻各斯",SELL),("乙",STACK)]),cards(occupied=range(1,10),pending=None))
        # 从已满仓且有一笔已确认的待售交易开始，不放宽普通购买留空位的限制。
        w.s=replace(w.s,bench=(1,)*10)
        r.book.place(10,"逻各斯","赠品")
        def sold(game,kind,i):
            game.s=replace(game.s,bench=(1,)*9+(0,))
            game.viewing=""
            game.taken[10]="乙"
            game.scheduled=(w.clock()+.22,replace(game.s,bench=(1,)*10))
        w.on_sell=sold
        r.sale(w.s,10)
        self.assertEqual(r.book.held,{10:"乙"})
        self.assertEqual(sum(a[1]=="X" for a in w.trace),1)

    def test_mistaken_third_sell_pauses_before_click(self):
        r,w=ctl(cfg(initial={"5":"逻各斯","7":"逻各斯"}),cards(occupied=[5,7]))
        with self.assertRaises(Pause):
            r.run()
        self.assertFalse(w.trace)

    def test_mixed_samples_not_passed_as_real(self):
        result=simulate(10)
        self.assertIn("未验收",compare({},result)["verdict"])
        self.assertEqual(result["figures"]["sale_ms"]["n"],1)
        self.assertFalse(result["windows"]["60"]["covered"])


class OfflineApp(unittest.TestCase):
    def test_offline_entry_does_not_call_windows_api(self):
        import main
        import platform_win
        window=tk.Tk()
        window.withdraw()
        try:
            with patch.object(platform_win,"winapi",side_effect=AssertionError("不允许访问桌面")), \
                 patch.object(platform_win,"GameWindow",side_effect=AssertionError("不允许游戏")), \
                 patch.object(platform_win,"hotkeys",side_effect=AssertionError("不允许快捷键")), \
                 patch.object(main,"load_config",return_value=cfg()),patch.object(tk,"Tk",return_value=window):
                window.after(50,window.quit)
                main.desktop(True)
                self.assertIn("离线预览",window.title())
                self.assertFalse(window.winfo_ismapped())
        finally:
            window.destroy()

    def test_protected_slots_survive_stale_offline_configuration(self):
        app=service.Service(cfg(),offline=True)
        fake=MagicMock()
        with patch.object(service,"LOCAL",fake),patch.object(service,"save_json") as write, \
                patch.object(service,"load_config",return_value=cfg(locks={"7":"逻各斯"})):
            app.save(cfg())
            self.assertEqual(write.call_args.args[1]["locks"],{"7":"逻各斯"})
            self.assertEqual(app._paused_locks,{"7":"逻各斯"})

    def test_offline_preview_distinguishes_gear_states(self):
        app=service.Service(cfg(),offline=True)
        app._view(None,replace(frame(),gear=(1,0,-1,0,1)),None,cfg())
        self.assertEqual(app.poll()[0]["equipment"],["待核对","","待识别","","待核对"])
