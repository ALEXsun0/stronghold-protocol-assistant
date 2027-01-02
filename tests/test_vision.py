"""离线单测。仅用几何图形和假的 OCR，不加载实拍图或接触桌面。"""
from concurrent.futures import Future
import unittest
from unittest.mock import Mock,patch
from dataclasses import replace

import cv2 as cv
import numpy as np

from contracts import Scene
import vision
from vision import Vision
from vision.cache import Templates
from vision.features import is_zero
from vision.geometry import BENCH, CARD, GEAR, native, normalize, point, shop_toggle, upgrade_button
from vision.prefetch import Prefetch
from vision.recognition import Reader

NAMES=("甲","乙","丙","丁","戊","己")


def picture(*,choice=False):
    img=np.zeros((1004,1680,3),np.uint8)
    img[480:740]=150
    img[453:478]=120
    img[710:738:3]=55
    if choice:
        img[663:696,1350:1455]=80
        img[663:696,1530:1635]=80
        img[667:681,1350:1455]=145
        img[667:681,1530:1635]=145
    else:
        img[663:696,1350:1455]=(210,47,0)
        img[663:696,1530:1635]=(0,196,240)
        img[638:650,1546:1561]=(204,218,7)
    for i,x in enumerate(CARD):
        if choice and i<3:
            continue
        img[810:916,x-60:x+60]=140+i*10
        img[928:968,x-60:x+80]=222
        img[968:995,x-60:x+80]=140
        img[941:959,x-50:x-24:2]=23
        img[941:959,x-20:x-15+i*5]=30
        if choice:
            cv.ellipse(img,(x+42,764),(6,9),0,0,360,(197,198,18),2)
        else:
            img[751:777,x+34:x+42]=188
    return img


def draw_tier_badge(canvas, x0, y0, tier="I", *, fg=(235, 235, 235), bg=(35, 35, 38)):
    """绘制符合游戏真实 2D 结构的圆角暗底 I~VI 阶位徽章（31×33），供离线单测构造装备/干员角标。"""
    w, h = 31, 33
    pts_out = np.array(
        [[x0 + 4, y0], [x0 + w - 5, y0], [x0 + w - 1, y0 + 4], [x0 + w - 1, y0 + h - 5],
         [x0 + w - 5, y0 + h - 1], [x0 + 4, y0 + h - 1], [x0, y0 + h - 5], [x0, y0 + 4]],
        dtype=np.int32,
    )
    pts_in = np.array(
        [[x0 + 5, y0 + 2], [x0 + w - 6, y0 + 2], [x0 + w - 3, y0 + 5], [x0 + w - 3, y0 + h - 6],
         [x0 + w - 6, y0 + h - 3], [x0 + 5, y0 + h - 3], [x0 + 2, y0 + h - 6], [x0 + 2, y0 + 5]],
        dtype=np.int32,
    )
    cv.fillPoly(canvas, [pts_out], fg)
    cv.fillPoly(canvas, [pts_in], bg)

    def _i(a, b):
        cv.rectangle(canvas, (x0 + a, y0 + 7), (x0 + b, y0 + 24), fg, -1)

    def _v(xl, xr):
        cx = (xl + xr) // 2
        pts = np.array(
            [[x0 + xl, y0 + 7], [x0 + xl + 3, y0 + 7], [x0 + cx, y0 + 19],
             [x0 + xr - 3, y0 + 7], [x0 + xr, y0 + 7], [x0 + cx + 2, y0 + 24], [x0 + cx - 2, y0 + 24]],
            dtype=np.int32,
        )
        cv.fillPoly(canvas, [pts], fg)

    if tier == "I":
        _i(14, 16)
    elif tier == "II":
        _i(9, 12); _i(18, 21)
    elif tier == "III":
        _i(6, 9); _i(14, 16); _i(21, 24)
    elif tier == "IV":
        _i(5, 8); _v(11, 25)
    elif tier == "V":
        _v(8, 22)
    elif tier == "VI":
        _v(5, 19); _i(22, 25)


def moved(img,dy,slots=range(6),opacity=1):
    out=img.copy()
    for i in slots:
        x=CARD[i]
        out[745+dy:,x-60:x+80]=img[745:1004-dy,x-60:x+80]*opacity
    return out


class VisionCases(unittest.TestCase):
    def setUp(self):
        self.reader=Mock()
        self.reader.names.side_effect=lambda crops:list(NAMES[-len(crops):]) if crops else []
        self.reader.batch.side_effect=lambda crops:[
            ("FREE",.98) if c.shape[:2]==(23,59) else ("2",.99) for c in crops]
        transaction=patch("vision.reader",return_value=self.reader)
        transaction.start()
        self.addCleanup(transaction.stop)
        self.v=Vision(None)
        self.img=picture()

    def test_free_requires_clear_letters(self):
        self.assertEqual(self.v.scan(self.img,fast=True).free,0)
        self.assertGreaterEqual(self.v.scan(self.img).free,.90)
        self.reader.batch.reset_mock()
        self.assertGreaterEqual(self.v.scan(self.img,fast=True).free,.90)
        self.reader.batch.assert_not_called()
        self.img[632:655,1536:1595]=0
        self.assertEqual(self.v.scan(self.img,fast=True).free,0)

    def test_free_lookalike_untrusted(self):
        for bad in [("FREE",.89),("FRE",1),("FREE1",1),("免",1)]:
            self.reader.batch.side_effect=lambda crops:[bad]*len(crops)
            self.assertEqual(self.v.scan(self.img).free,0)

    def test_blank_or_cut(self):
        scene=self.v.scan(np.zeros_like(self.img),fast=True)
        self.assertFalse(scene.aligned)
        self.assertFalse(self.v.empty_shop(scene))
        self.assertEqual(scene.kind,"unknown")
        with self.assertRaises(ValueError):
            normalize(self.img[:,400:],origin=(400,0),size=(1680,1004))
        with self.assertRaises(ValueError):
            normalize(self.img[:500], origin=(0, 0), size=(1680, 1004))
        with self.assertRaises(ValueError):
            normalize(self.img[:,:,0])

    def test_equal_crop_and_full(self):
        a=self.v.scan(self.img,balance=True)
        l,t,r,b=vision.band((1680,1004))
        c=self.v.scan(self.img[t:b,l:r],origin=(l,t),size=(1680,1004),balance=True)
        self.assertTrue(a.aligned and c.aligned)
        self.assertEqual(a.money,2)
        self.assertEqual(a.cards,c.cards)
        self.assertEqual(a.prices,c.prices)
        self.assertEqual(a.bench,(0,)*10)
        self.assertEqual(a.gear,(0,)*5)
        self.assertEqual(self.v.motion(a,c),0)
        self.assertFalse(self.v.changed(a,c))
        self.assertFalse(self.v.money_changed(a,c))

    def test_choice_requires_both_gray_and_three_hollow_zeros(self):
        src=picture(choice=True)
        choice=self.v.scan(src)
        self.assertEqual(choice.kind,"choice")
        self.assertFalse(choice.enabled)
        self.assertEqual(choice.cards,("","","","丁","戊","己"))
        self.assertEqual(choice.prices,(None,None,None,0,0,0))
        src[747:781,CARD[3]+27:CARD[3]+60]=0
        self.assertEqual(self.v.scan(src).kind,"unknown")
        src=picture(choice=True)
        src[663:696,1350:1455]=(180,33,22)
        self.assertEqual(self.v.scan(src).kind,"unknown")
        src=picture(choice=True)
        src[810:916,355:475]=220
        self.assertEqual(self.v.scan(src).kind,"unknown")
        self.assertFalse(is_zero(np.full((34,33,3),(195,180,40),np.uint8)))

    def test_partial_read_retries_only_unread_names(self):
        self.reader.names.side_effect=[["甲","乙","","丁","戊","己"],["丙"]]
        good=self.v.scan(self.img,targets=("甲",))
        self.assertTrue(good.aligned)
        self.assertEqual(good.cards,NAMES)
        self.assertEqual(len(self.reader.names.call_args.args[0]),1)
        self.reader.names.side_effect=[["甲","乙","","丁","戊","己"],[""]]
        bad=self.v.scan(self.img)
        self.assertFalse(bad.aligned)
        self.assertFalse(bad.enabled)
        self.assertEqual(bad.free,0.0)

    def test_ocr_choice_failure(self):
        self.reader.names.side_effect=lambda crops:["甲","","乙"]
        scene=self.v.scan(picture(choice=True))
        self.assertFalse(scene.aligned)
        self.assertEqual(scene.kind,"unknown")

    def test_centres_inside_the_correct_rows(self):
        for w,h in [(1680,1004),(1280,720),(1920,1080),(2560,1440)]:
            size=(w,h)
            for row,count in [("card",6),("gear",5),("bench",10),("bench_drag",10)]:
                coords=[point(size,row,i) for i in range(count)]
                self.assertEqual(sorted(set(coords)),coords)
                self.assertTrue(all(0<x<w and 0<y<h for x,y in coords))
                with self.assertRaises(ValueError):
                    point(size,row,count)
                with self.assertRaises(ValueError):
                    point(size,row,-1)
            self.assertEqual(point(size,"bench",9),native(size,1260,674))
            self.assertGreater(point(size,"bench_drag",8)[1],point(size,"bench",8)[1])
            self.assertLess(point(size,"gear",4)[1],point(size,"bench",8)[1])
            self.assertLess(point(size,"bench",9)[1],point(size,"card",0)[1])

    def test_slot_difference_not_neighbour(self):
        a=self.v.scan(self.img,fast=True)
        self.img[750:1004,CARD[1]-60:CARD[1]+80]=0
        b=self.v.scan(self.img,fast=True)
        self.assertTrue(self.v.slot_changed(a,b,1))
        self.assertFalse(self.v.slot_changed(a,b,0))
        self.assertFalse(self.v.slot_changed(a,Scene(),1))
        self.assertTrue(self.v.price_changed(a,b,1))
        self.assertFalse(self.v.price_changed(a,b,0))
        self.assertFalse(self.v.money_changed(a,b))

    def test_prices_and_balance_have_independent_checks(self):
        a=self.v.scan(self.img,fast=True)
        self.img[751:777,CARD[3]+32:CARD[3]+49]=255
        b=self.v.scan(self.img,fast=True)
        self.assertTrue(self.v.price_changed(a,b,3))
        self.assertFalse(self.v.price_changed(a,b,2))
        self.assertFalse(self.v.money_changed(a,b))
        self.assertTrue(self.v.price_changed(a,Scene(),3))
        self.img[759:773,1575:1580]=210
        self.assertTrue(self.v.money_changed(b,self.v.scan(self.img,fast=True)))
        self.assertTrue(self.v.money_changed(a,Scene()))

    def test_empty_shop_is_not_confirmation_of_refresh(self):
        self.img[750:]=0
        a=self.v.scan(self.img)
        self.assertTrue(self.v.empty_shop(a))
        self.assertFalse(a.aligned)
        self.assertFalse(self.v.rising(a))
        self.assertFalse(self.v.empty_shop(replace(a,enabled=False)))

    def test_rising_only_when_two_or_more_shifted(self):
        a=self.v.scan(self.img,fast=True)
        self.assertFalse(self.v.rising(a))
        for shift in (12,20,35,40):
            b=self.v.scan(moved(self.img,shift,[0]),fast=True)
            self.assertFalse(self.v.rising(b))
            for opacity in (.65,1):
                frame=moved(self.img,shift,opacity=opacity)
                c=self.v.scan(frame,fast=True)
                self.assertFalse(c.aligned)
                self.assertTrue(self.v.rising(c))
                self.assertGreater(self.v.motion(a,c),1)
        faded=self.v.scan(moved(self.img,0,opacity=.52),fast=True)
        self.assertFalse(self.v.rising(faded))
        self.assertGreater(self.v.motion(a,faded),1)

    def test_hover_glow_and_corner_sparkle_do_not_trigger_motion(self):
        a=self.v.scan(self.img,fast=True)
        x=CARD[2]
        # 模拟卡片右下角旋转四角星特效 + 三连提示卡金色扫光（立绘+名条同时大幅提亮）
        lit=self.img.copy()
        lit[928:968,x+40:x+80]=0
        lit[810:916,x-60:x+60]=np.clip(lit[810:916,x-60:x+60].astype(np.int16)+38,0,255).astype(np.uint8)
        lit[928:968,x-60:x+40]=np.clip(lit[928:968,x-60:x+40].astype(np.float32)*0.85+58,0,255).astype(np.uint8)
        b=self.v.scan(lit,fast=True)
        self.assertLess(self.v.motion(a,b),1.0)
        self.assertFalse(self.v.changed(a,b))
        self.assertFalse(self.v.slot_changed(a,b,2))
        # 若整条大幅变暗/淡出，仍必须判为有运动
        dim=self.img.copy()
        dim[928:968,x-60:x+80]=(dim[928:968,x-60:x+80]*0.6).astype(np.uint8)
        c=self.v.scan(dim,fast=True)
        self.assertGreater(self.v.motion(a,c),1.0)
        # 仅 2px 纵向微滑（仍在落稳高度容差内的缓动尾段）也必须判为仍在运动，避免过早落稳
        shifted=np.roll(self.img,2,axis=0)
        d=self.v.scan(shifted,fast=True)
        self.assertGreater(self.v.motion(a,d),1.0)

    def test_rise_probe_must_reject_a_dark_or_single_slot(self):
        scene=self.v.scan(self.img,fast=True)
        x,y,r,b=vision.probe.band(self.img.shape[1::-1])
        for img in [self.img,moved(self.img,0,opacity=.5),moved(self.img,25,[0])]:
            self.assertFalse(vision.probe.rising(img[y:b,x:r],scene))
        for shift in [12,20,35,40]:
            self.assertTrue(vision.probe.rising(moved(self.img,shift)[y:b,x:r],scene))

    def test_money_reused_only_when_pixels_identical(self):
        s=self.v.scan(self.img,balance=True,targets=("无",))
        self.reader.batch.reset_mock()
        self.assertEqual(s.money,self.v.scan(self.img,balance=True,targets=("无",)).money)
        self.reader.batch.assert_not_called()
        self.img[751,1577]=255
        self.v.scan(self.img,balance=True,targets=("无",))
        self.reader.batch.assert_called_once()
        # 高分屏（如 2560×1440）读取金币和卡价时应直接裁原生图，避免把 16 等数字缩糊降置信度
        big=cv.resize(self.img,(2560,1440))
        self.reader.batch.reset_mock()
        self.v.scan(big,balance=True,targets=("无",))
        self.assertGreater(self.reader.batch.call_args[0][0][0].shape[0],30)
        # 原图直读失败（如 1 金币极细笔画）时自动二值反相复读
        self.v._last_money=None
        self.reader.batch.reset_mock()
        self.reader.batch.side_effect=[[("147",0.32)],[("1",0.987)]]
        self.assertEqual(self.v.scan(big,balance=True,targets=("无",)).money,1)
        self.assertEqual(self.reader.batch.call_count,2)

    def test_cache_only_for_enabled_targets(self):
        s=self.v.scan(self.img,targets=("甲",))
        self.assertEqual(s.cards[0],"甲")
        self.reader.names.reset_mock()
        self.assertEqual(self.v.scan(self.img,fast=True,targets=("甲",)).cards[0],"甲")
        self.reader.names.assert_not_called()
        self.v.scan(self.img,targets=("甲","乙"))
        self.reader.names.assert_called_once()
        self.assertEqual(len(self.v.templates.data),3)
        self.reader.read_slot.return_value="荒芜拉普兰德"
        self.assertEqual(self.v.read_slot(self.img,4),"荒芜拉普兰德")
        self.reader.read_slot.assert_called_once_with(self.img,4)

    def test_read_slot_is_strict(self):
        model=Reader.__new__(Reader)
        model.batch=Mock(return_value=[("山",.92)])
        self.assertEqual(model.read_slot(self.img,2),"")
        with self.assertRaises(ValueError):
            model.read_slot(self.img,6)

    def test_names_retries_tight_left_crop_when_wide_low_confidence(self):
        model=Reader.__new__(Reader)
        seen=[]
        def fake_batch(crops):
            seen.append([c.shape[1] for c in crops])
            return [("铜",0.72)] if len(seen)==1 else [("锏",0.985)]
        model.batch=fake_batch
        wide=np.zeros((46,186,3),np.uint8)
        self.assertEqual(model.names([wide]),["锏"])
        self.assertEqual(len(seen),2)
        self.assertLess(seen[1][0],seen[0][0])
        # 单字“夕”与片假名“タ”字形重叠导致模型上限约 0.89：两框同字且收窄后显著提分（>=0.86）应放行
        seq=iter([[("夕",0.77)],[("夕",0.89)]])
        model.batch=lambda crops: next(seq)
        self.assertEqual(model.names([wide]),["夕"])
        # 2 字短名（如“青枳”）在 55%~72% 为纯白无字迹时再收窄至 55% 复读
        white=np.full((46,186,3),230,np.uint8)
        white[10:36,8:70]=30
        seq2=iter([[("青枳",0.83)],[("青枳",0.84)],[("青枳",0.986)]])
        model.batch=lambda crops: next(seq2)
        self.assertEqual(model.names([white]),["青枳"])

    def test_detail_uses_native_resolution_and_tight_single_char_fallback(self):
        model=Reader.__new__(Reader)
        widths=[]
        def fake_batch(crops):
            widths.append(crops[0].shape[1])
            return [("锏",0.98)] if len(widths)==3 else [("铜",0.70)]
        model.batch=fake_batch
        big=np.zeros((1440,2560,3),np.uint8)
        self.assertEqual(model.detail(big),"锏")
        self.assertEqual(len(widths),3)
        self.assertGreater(widths[0],350)
        self.assertGreater(widths[0],widths[1])
        self.assertGreater(widths[1],widths[2])

    def test_soft_landing_glow_on_empty_bench_stays_empty(self):
        img=picture()
        x=BENCH[5]
        # 模拟相邻格干员落地传送残影掠过空位：无锐利轮廓边缘，但亮度略有渐变（tex≈17）
        grad=np.linspace(125,185,50,dtype=np.uint8)[None,:]
        img[646:695,x-25:x+25]=grad[:,:,None]
        scene=self.v.scan(img,fast=True)
        self.assertEqual(scene.bench[5],0)
        self.assertTrue(scene.aligned)
        # 精锐合成瞬间的强白光闪过脚下（大量 >=220 像素）应判为 -1 等散去，绝不能误判为空位 0
        img_flash=picture()
        fx=BENCH[9]
        img_flash[655:685,fx-20:fx+20]=232
        flash_scene=self.v.scan(img_flash,fast=True)
        self.assertEqual(flash_scene.bench[9],-1)
        self.assertFalse(flash_scene.aligned)

    def test_adjacent_long_weapon_overlap_on_empty_bench_stays_empty(self):
        img=picture()
        x=BENCH[9]
        # 模拟 9 号格干员（克莱门莎、荒芜拉普兰德、史尔特尔等）长武器伸进邻格空位脚下，但上方躯干区空无一人
        img[656:688,x-24:x-14]=205
        img[662:682,x-22:x-15]=105
        img[670:673,x-14:x+10]=205
        scene=self.v.scan(img,fast=True)
        self.assertEqual(scene.bench[9],0)
        self.assertTrue(scene.aligned)

    def test_empty_slot_background_fade_does_not_trigger_motion(self):
        img1=picture()
        x=CARD[5]
        img1[750:1004,x-60:x+80]=42
        img2=img1.copy()
        img2[750:1004,x-60:x+80]=12
        a=self.v.scan(img1,fast=True)
        b=self.v.scan(img2,fast=True)
        self.assertFalse(a.signature.active[5] or b.signature.active[5])
        self.assertLess(self.v.motion(a,b),1.0)
        self.assertFalse(self.v.changed(a,b))

    def test_dimmed_unaffordable_or_full_gear_card_stays_aligned(self):
        img=picture()
        x=CARD[0]
        # 满装备时装备卡整体压暗约 0.6 倍（底色 ~133），仍应判为已落稳，不能死锁整局
        img[750:1000,x-60:x+80]=(img[750:1000,x-60:x+80].astype(np.float32)*0.60).astype(np.uint8)
        s=self.v.scan(img,fast=True)
        self.assertTrue(s.signature.at_base[0])
        self.assertTrue(s.aligned)

    def test_changed_detects_new_shop_with_similar_brightness_portraits(self):
        a=self.v.scan(self.img,fast=True)
        nxt=self.img.copy()
        # 模拟换卡后 6 张新卡立绘均偏浅灰（立绘均值差 < 18），但卡名文字已完全更换
        for i,x in enumerate(CARD):
            nxt[936:960,x-50:x+30]=222
            nxt[940:956,x-30+i*3:x-10+i*3]=25
        b=self.v.scan(nxt,fast=True)
        self.assertTrue(self.v.changed(a,b))

    def test_gear_mark_and_change(self):
        a=self.v.scan(self.img,fast=True)
        x=GEAR[4]
        self.img[453:478,x-58:x-33]=5
        self.img[458:471,x-49:x-45]=230
        b=self.v.scan(self.img,fast=True)
        self.assertEqual(b.gear,(0,0,0,0,1))
        self.assertTrue(self.v.gear_changed(a,b,4))
        self.assertFalse(self.v.gear_changed(a,b,3))
        self.img[528:588,x-28:x+28]=0
        c=self.v.scan(self.img,fast=True)
        self.assertTrue(self.v.gear_changed(b,c,4))
        # III 阶翠绿装备角标（偏亮、偏上 3px）也必须稳认作 1
        img_t3=picture()
        gx=GEAR[3]
        draw_tier_badge(img_t3, gx - 58, 449, "III", fg=(140, 225, 45), bg=(32, 36, 34))
        self.assertEqual(self.v.scan(img_t3,fast=True).gear[3],1)

    def test_manual_templates_without_disk(self):
        store=Templates(None)
        with self.assertRaises(ValueError):
            store.remember("甲",self.img[0:20,0:20])
        with self.assertRaises(ValueError):
            store.remember("甲",self.img[:2,:15])
        store.remember("甲",self.img[928:968,355:495])
        self.assertIsNotNone(store.get(store.key("甲")))
        self.assertIsNone(store.get(store.key("乙")))
        self.assertEqual(store.coins(self.img),())

    def test_background_never_waits_and_does_not_reuse_wrong_card(self):
        job=Future()
        with patch("vision.prefetch._POOL.submit",return_value=job) as launch:
            self.v.scan(moved(self.img,31),fast=True,targets=("甲",))
            self.v.scan(moved(self.img,16),fast=True,targets=("甲",))
            launch.assert_called_once()
            actual=self.v.scan(self.img,fast=True)
            self.assertIsNone(self.v.prefetch.peek(actual.signature))
            templates=[s[4:36,6:134] for s in actual.signature.strips]
            job.set_result((NAMES,templates))
            self.assertEqual(self.v.prefetch.peek(actual.signature),NAMES)
            self.img[941:959,CARD[4]-40:CARD[4]+41]=70
            swapped=self.v.scan(self.img,fast=True)
            self.assertIsNone(self.v.prefetch.peek(swapped.signature))
            self.v.scan(self.img,targets=("甲",))
            self.reader.names.assert_called_once()
            self.assertEqual(self.v.prefetch.used,0)

    def test_old_or_failed_pre_read_is_ignored(self):
        job=Prefetch()
        job.task=Future()
        job.deadline=float("inf")
        job.task.set_exception(RuntimeError("模拟后台出错"))
        self.assertIsNone(job.peek(None))
        job.invalidate()
        self.assertIsNone(job.peek(None))

    def test_shop_toggle_and_elite_hints(self):
        self.assertEqual(shop_toggle((1680, 1004)), (1565, 933))
        self.assertEqual(shop_toggle((2560, 1440)), native((2560, 1440), 1565, 933))
        img = picture()
        # 在第 3 格（index 2）肩侧绘制明显金色光晕，在第 5 格绘制边界疑似光晕
        x_elite = BENCH[2]
        img[595:645, x_elite - 40:x_elite - 18] = (20, 210, 250)
        img[595:645, x_elite + 18:x_elite + 40] = (20, 210, 250)
        x_unsure = BENCH[4]
        img[600:615, x_unsure - 40:x_unsure - 20] = (20, 210, 250)
        hints = self.v.elite_hints(img)
        self.assertEqual(len(hints), 10)
        self.assertEqual(hints[2], "elite")
        self.assertEqual(hints[4], "unsure")
        self.assertEqual(hints[0], "normal")
        self.reader.batch.side_effect = lambda crops: [("展开", 0.99)]
        self.assertTrue(self.v.shop_collapsed(img))
        self.reader.batch.side_effect = lambda crops: [("收起", 0.99)]
        self.assertFalse(self.v.shop_collapsed(img))

    def test_coin_gear_icon_learning_matches_shifted_coin_and_rejects_other_gear(self):
        from tempfile import TemporaryDirectory
        from vision.cache import _WRITER

        def add_badge(canvas, slot_idx):
            x = GEAR[slot_idx]
            draw_tier_badge(canvas, x - 58, 449, "I", fg=(210, 210, 210), bg=(28, 28, 30))

        def draw_coin(canvas, slot_idx, dx=0, dy=0):
            add_badge(canvas, slot_idx)
            cx, cy = GEAR[slot_idx] + dx, 554 + dy
            cv.circle(canvas, (cx, cy), 22, (35, 195, 245), -1)
            cv.circle(canvas, (cx, cy), 15, (20, 145, 210), 2)
            cv.rectangle(canvas, (cx - 5, cy - 6), (cx + 5, cy + 6), (80, 225, 255), -1)

        def draw_blue_shield(canvas, slot_idx):
            add_badge(canvas, slot_idx)
            cx, cy = GEAR[slot_idx], 554
            cv.circle(canvas, (cx, cy), 22, (235, 170, 45), -1)
            cv.circle(canvas, (cx, cy), 15, (210, 120, 20), 2)
            cv.rectangle(canvas, (cx - 5, cy - 6), (cx + 5, cy + 6), (255, 215, 120), -1)

        with TemporaryDirectory() as tmp:
            vis = Vision(tmp)
            img1 = picture()
            draw_coin(img1, 4)
            s1 = vis.scan(img1)
            self.assertEqual(s1.gear, (0, 0, 0, 0, 1))
            self.assertEqual(s1.equipment, ("",) * 5)
            # 首次确认盟约之币后自动记住图标，重复学习同一图标返回 False
            self.assertTrue(vis.learn_gear(s1, 4, "盟约之币"))
            self.assertFalse(vis.learn_gear(s1, 4, "盟约之币"))
            # 3 号格偏移 3px 放同一金币、4 号格放同形状蓝色盾牌、5 号格放金币
            img2 = picture()
            draw_coin(img2, 2, dx=3, dy=-2)
            draw_blue_shield(img2, 3)
            draw_coin(img2, 4)
            s2 = vis.scan(img2)
            self.assertEqual(s2.gear, (0, 0, 1, 1, 1))
            self.assertEqual(s2.equipment, ("", "", "盟约之币", "", "盟约之币"))
            # 重启新实例后从缓存目录重新加载，依然能免点直认金币且拒绝蓝色盾牌
            _WRITER.submit(lambda: None).result(timeout=5)
            vis2 = Vision(tmp)
            s3 = vis2.scan(img2, fast=True)
            self.assertEqual(s3.equipment, ("", "", "盟约之币", "", "盟约之币"))

    def test_two_crop_catalog_consensus_accepts_known_name_and_rejects_unknown(self):
        from vision.recognition import Reader

        r = Reader.__new__(Reader)
        blank = np.full((46, 186, 3), 240, dtype=np.uint8)
        responses = iter([
            [("冻河", 0.858), ("未知噪点", 0.870), ("冻河", 0.780)],
            [("冻河", 0.835), ("未知噪点", 0.880), ("冻河", 0.860)],
            [("未知噪点", 0.890), ("冻河", 0.860)],
        ])
        r.batch = lambda crops: next(responses)
        self.assertEqual(r.names([blank, blank, blank]), ["冻河", "", ""])

    def test_coin_badge_gate_rejects_wrong_tier_and_debounce_ignores_bench_below(self):
        from tempfile import TemporaryDirectory

        def draw_badge(canvas, slot_idx, fg=(235, 235, 235), bg=(22, 22, 22), wide=False):
            x = GEAR[slot_idx]
            draw_tier_badge(canvas, x - 58, 449, "VI" if wide else "I", fg=fg, bg=bg)

        def draw_gold_coin(canvas, slot_idx, tint=0):
            cx, cy = GEAR[slot_idx], 550
            cv.circle(canvas, (cx, cy), 20, (min(255, 35 + tint), min(255, 195 + tint), min(255, 245 + tint)), -1)
            cv.circle(canvas, (cx, cy), 13, (min(255, 20 + tint), min(255, 145 + tint), min(255, 210 + tint)), 2)
            cv.rectangle(canvas, (cx - 4, cy - 5), (cx + 4, cy + 5), (min(255, 80 + tint), min(255, 225 + tint), 255), -1)

        with TemporaryDirectory() as tmp:
            vis = Vision(tmp)
            img1 = picture()
            draw_badge(img1, 4)  # I-tier white vertical bar
            draw_gold_coin(img1, 4)
            s1 = vis.scan(img1)
            self.assertTrue(vis.learn_gear(s1, 4, "盟约之币"))

            # 3 号格放同款金色金币但左上角是 VI 阶橙金宽牌（必须拒判）；
            # 4 号格放 I 阶牌 + 轻微出生闪光提亮金币（必须免点直认）；
            # 5 号格下方备战区画干员帽子（y=574..606），gear_changed 必须判未变！
            img2 = picture()
            draw_badge(img2, 2, fg=(40, 150, 245), bg=(20, 30, 50), wide=True)
            draw_gold_coin(img2, 2)
            draw_badge(img2, 3)
            draw_gold_coin(img2, 3, tint=22)
            draw_badge(img2, 4)
            draw_gold_coin(img2, 4)
            x5 = GEAR[4]
            img2[574:606, x5 - 30:x5 + 30] = (180, 40, 190)
            s2 = vis.scan(img2)
            self.assertEqual(s2.equipment[2], "")
            self.assertEqual(s2.equipment[3], "盟约之币")
            self.assertEqual(s2.equipment[4], "盟约之币")
            self.assertFalse(vis.gear_changed(s1, s2, 4))

    def test_shop_tier_upgrade_button_and_synergies(self):
        self.assertEqual(upgrade_button((1680, 1004)), (242, 855))
        self.assertEqual(upgrade_button((2560, 1440)), native((2560, 1440), 242, 855))

        self.reader.batch.side_effect = [
            [("V", 0.98), ("V", 0.97), ("12", 0.99), ("升级", 0.95)],
            [("VI", 0.99), ("VI", 0.99), ("", 0.0), ("满级", 0.95)],
            [("", 0.0), ("", 0.0), ("", 0.0), ("已满级", 0.96)],
        ]
        self.assertEqual(self.v.shop_tier(self.img), (5, 12))
        self.assertEqual(self.v.shop_tier(self.img), (6, None))
        self.assertEqual(self.v.shop_tier(self.img), (6, None))

        # 顶部可见盟约条：先 7 个数值框，再 7 个盟约名框
        syn_res = [
            ("335", 0.99), ("101", 0.99), ("594", 0.98), ("", 0.0), ("0", 0.95), ("", 0.0), ("", 0.0),
            ("奇迹", 0.99), ("投资人", 0.99), ("远见", 0.98), ("未知噪音", 0.50), ("萨尔贡", 0.96), ("", 0.0), ("", 0.0),
        ]
        self.reader.batch.side_effect = [syn_res]
        syns = self.v.synergies(self.img, ["奇迹", "投资人", "远见", "萨尔贡", "炎"])
        self.assertEqual(syns, {"奇迹": 335, "投资人": 101, "远见": 594, "萨尔贡": 0})

    def test_two_choice_beacon_screen_and_beacon_gear_learning(self):
        from tempfile import TemporaryDirectory

        # 构造信标二选一画面：槽 1..4 空，槽 5..6 有卡且带空心青色 0，冻结/刷新双灰
        src = picture(choice=True)
        x3 = CARD[3]
        src[745:1004, x3 - 60:x3 + 80] = 0
        self.reader.names.side_effect = lambda crops: ["隐德来希", "溯光星源"][:len(crops)]
        sc = self.v.scan(src)
        self.assertEqual(sc.kind, "choice")
        self.assertTrue(sc.aligned)
        self.assertFalse(sc.enabled)
        self.assertEqual(sc.cards, ("", "", "", "", "隐德来希", "溯光星源"))
        self.assertEqual(sc.prices, (None, None, None, None, 0, 0))
        # 只剩 1 张卡时不能误判为 choice
        src_one = src.copy()
        src_one[745:1004, CARD[4] - 60:CARD[4] + 80] = 0
        self.assertEqual(self.v.scan(src_one).kind, "unknown")

        # 校验信标图标免点直认（暗灰对讲机 + V阶橙色角标）不与盟约之币互相误判
        with TemporaryDirectory() as tmp:
            vis = Vision(tmp)
            img_b = picture()
            gx = GEAR[4]
            draw_tier_badge(img_b, gx - 58, 449, "V", fg=(35, 195, 245), bg=(25, 35, 55))  # V阶金标
            cv.rectangle(img_b, (gx - 10, 535), (gx + 10, 562), (70, 75, 85), -1)
            cv.line(img_b, (gx - 6, 526), (gx - 6, 535), (210, 210, 210), 2)
            cv.rectangle(img_b, (gx - 6, 540), (gx + 6, 548), (195, 205, 215), -1)
            sb1 = vis.scan(img_b)
            self.assertEqual(sb1.gear, (0, 0, 0, 0, 1))
            self.assertTrue(vis.learn_gear(sb1, 4, "信标"))
            sb2 = vis.scan(img_b, fast=True)
            self.assertEqual(sb2.equipment[4], "信标")

    def test_known_non_target_cache_eliminates_six_card_ocr_when_target_uncached(self):
        def make_distinct_shop(labels):
            canvas = picture()
            for i, (x, lbl) in enumerate(zip(CARD, labels)):
                canvas[928:968, x - 60:x + 80] = 232
                cv.putText(canvas, lbl, (x - 52, 958), cv.FONT_HERSHEY_SIMPLEX, 0.72, (20, 20, 20), 2, cv.LINE_AA)
            return canvas

        shop1 = make_distinct_shop(["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"])
        self.reader.names.side_effect = lambda crops: ["星源", "霜叶", "温蒂", "妮芙", "遥", "卡达"][:len(crops)]
        s1 = self.v.scan(shop1, targets=("拟态物质", "锏"))
        self.assertTrue(s1.aligned)
        self.assertEqual(len(self.reader.names.call_args.args[0]), 6)
        # 非目标绝不写入 self.templates.data（不落盘），只驻留内存 known
        self.assertEqual(len(self.v.templates.known[(1680, 1004)]), 6)
        self.assertNotIn(self.v.templates.key("星源", (1680, 1004)), self.v.templates.data)

        # 第 2 次刷新仍是 6 张熟非目标卡，即便“拟态物质”尚未出过（缺模板），OCR 调用次数直接降至 0！
        self.reader.names.reset_mock()
        s2 = self.v.scan(shop1, targets=("拟态物质", "锏"))
        self.assertTrue(s2.aligned)
        self.reader.names.assert_not_called()

        # 第 3 次刷新第 1 槽刷出全新“拟态物质”，其余 5 槽是熟卡 → 只送 1 槽去 OCR 并立刻学进 self.data！
        shop3 = make_distinct_shop(["MIM", "BBB", "CCC", "DDD", "EEE", "FFF"])
        self.reader.names.reset_mock()
        self.reader.names.side_effect = lambda crops: ["拟态物质"] if len(crops) == 1 else ["ERR"] * len(crops)
        s3 = self.v.scan(shop3, targets=("拟态物质", "锏"))
        self.assertTrue(s3.aligned)
        self.assertEqual(s3.cards[0], "拟态物质")
        self.assertEqual(len(self.reader.names.call_args.args[0]), 1)
        self.assertIsNotNone(self.v.templates.get(self.v.templates.key("拟态物质", (1680, 1004))))

    def test_mimic_gear_icon_learning_recognizes_without_clicking_and_isolates(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp:
            vis = Vision(tmp)
            img_m = picture()
            gx = GEAR[3]
            draw_tier_badge(img_m, gx - 58, 449, "V", fg=(35, 195, 245), bg=(25, 35, 55))  # V阶金标
            # 绘制拟态物质黄色分裂球体图案
            cv.circle(img_m, (gx - 4, 544), 10, (40, 215, 240), -1)
            cv.circle(img_m, (gx + 9, 556), 6, (50, 225, 245), -1)
            cv.line(img_m, (gx - 1, 548), (gx + 6, 553), (255, 255, 255), 2)
            sm1 = vis.scan(img_m)
            self.assertEqual(sm1.gear, (0, 0, 0, 1, 0))
            self.assertTrue(vis.learn_gear(sm1, 3, "拟态物质"))
            sm2 = vis.scan(img_m, fast=True)
            self.assertEqual(sm2.equipment[3], "拟态物质")
            # 模拟拟态物质漂浮动画上下微晃 ±4px（带局部亮度轻扰）：仍应免点直认，绝不反复点开查看
            for dy in (-4, 4):
                bob = picture()
                draw_tier_badge(bob, gx - 58, 449, "V", fg=(35, 195, 245), bg=(25, 35, 55))
                cv.circle(bob, (gx - 4, 544 + dy), 10, (44, 210, 236), -1)
                cv.circle(bob, (gx + 9, 556 + dy), 6, (54, 220, 240), -1)
                cv.line(bob, (gx - 1, 548 + dy), (gx + 6, 553 + dy), (245, 245, 245), 2)
                self.assertEqual(vis.scan(bob, fast=True).equipment[3], "拟态物质")
            # 同为 V 阶徽章但非暖金色的信标（暗灰对讲机）绝不能被拟态物质放宽匹配误认！
            beacon_img = picture()
            draw_tier_badge(beacon_img, gx - 58, 449, "V", fg=(35, 195, 245), bg=(25, 35, 55))
            cv.rectangle(beacon_img, (gx - 10, 535), (gx + 10, 562), (70, 75, 85), -1)
            cv.rectangle(beacon_img, (gx - 6, 540), (gx + 6, 548), (195, 205, 215), -1)
            self.assertNotEqual(vis.scan(beacon_img, fast=True).equipment[3], "拟态物质")

    def test_all_three_official_skin_palettes_and_skin_bucket_cache(self):
        def make_dark_skin(*, freeze_bgr, refresh_bgr, body_bgr, name_bgr, bot_bgr, free_bgr):
            img = np.zeros((1004, 1680, 3), np.uint8)
            img[480:740] = 150
            img[453:478] = 120
            img[710:738:3] = 55
            img[663:696, 1350:1455] = freeze_bgr
            img[663:696, 1530:1635] = refresh_bgr
            img[638:650, 1546:1561] = free_bgr
            for i, x in enumerate(CARD):
                img[810:916, x - 60:x + 60] = body_bgr
                # 绘制卡面立绘反差纹理（模拟暗黑终端皮肤的干员立绘）
                img[825:895, x - 30:x + 30] = (145, 155, 165)
                img[928:968, x - 60:x + 80] = name_bgr
                img[968:1004, x - 60:x + 80] = bot_bgr
                # 深底亮白字笔画
                img[941:959, x - 50:x - 24:2] = (238, 238, 238)
                img[941:959, x - 20:x - 15 + i * 5] = (232, 232, 232)
                img[751:777, x + 34:x + 42] = 188
            return img

        # 1) 「卫戍协议终端」默认皮肤：浅天蓝冻结 + 暖金刷新 + 深灰底白字 + 金色底边 + 金色 FREE
        term = make_dark_skin(
            freeze_bgr=(194, 162, 97), refresh_bgr=(25, 129, 167),
            body_bgr=(62, 70, 75), name_bgr=(44, 52, 58), bot_bgr=(19, 108, 143),
            free_bgr=(20, 210, 240),
        )
        st = self.v.scan(term, targets=("甲",))
        self.assertEqual(st.kind, "shop")
        self.assertTrue(st.enabled)
        self.assertTrue(st.aligned)
        self.assertEqual(st.signature.skin, "dark")
        self.assertGreaterEqual(st.free, 0.90)
        self.assertEqual(st.cards, NAMES)
        # 皮肤分桶：深色皮肤缓存写入 dark 桶，不污染浅色皮肤桶
        self.assertIsNotNone(self.v.templates.get(self.v.templates.key("甲", (1680, 1004), "dark")))
        self.assertIsNone(self.v.templates.get(self.v.templates.key("甲", (1680, 1004), "light")))
        # 切回浅色可露希尔皮肤照常识别并各自命中对应桶
        sl = self.v.scan(self.img, targets=("甲",))
        self.assertEqual(sl.signature.skin, "light")
        self.assertTrue(sl.aligned)
        self.assertIsNotNone(self.v.templates.get(self.v.templates.key("甲", (1680, 1004), "light")))
        # 深底皮肤上滑动画与淡出校验同样严格
        self.assertTrue(self.v.rising(self.v.scan(moved(term, 24), fast=True)))
        self.assertFalse(self.v.scan(moved(term, 0, opacity=0.52), fast=True).aligned)
        # 不可购 0.60x 压暗的深底卡仍保持落稳
        dim_term = term.copy()
        dim_term[750:1000, CARD[0] - 60:CARD[0] + 80] = (
            dim_term[750:1000, CARD[0] - 60:CARD[0] + 80].astype(np.float32) * 0.60
        ).astype(np.uint8)
        self.assertTrue(self.v.scan(dim_term, fast=True).aligned)

        # 2) 「乌萨斯齐心团」皮肤：墨绿青冻结 + 深橙刷新 + 深棕灰底白字 + 红褐底边 + 浅白青确认购买遮罩
        ursus = make_dark_skin(
            freeze_bgr=(134, 133, 96), refresh_bgr=(21, 109, 158),
            body_bgr=(125, 140, 150), name_bgr=(48, 56, 72), bot_bgr=(54, 71, 126),
            free_bgr=(220, 235, 240),
        )
        su = self.v.scan(ursus)
        self.assertEqual(su.kind, "shop")
        self.assertTrue(su.enabled and su.aligned)
        # 浅白青「确认购买」遮罩（R=180 > 旧阈值 115）也能在 fast 模式直接识别
        ursus_confirm = ursus.copy()
        ursus_confirm[928:968, CARD[2] - 60:CARD[2] + 80] = (232, 245, 180)
        sc = self.v.scan(ursus_confirm, fast=True)
        self.assertEqual(sc.cards[2], "确认购买")
        # 余额不足时的冷蓝灰压暗卡（B > G 且亮度偏低）绝不能误判成「确认购买」
        blue_dim = ursus.copy()
        blue_dim[928:968, CARD[2] - 60:CARD[2] + 80] = (166, 154, 132)
        self.assertNotEqual(self.v.scan(blue_dim, fast=True).cards[2], "确认购买")

        # 3) 白色空心 0（非青色皮肤的三选一零费标）也能通过 is_zero 校验
        white_zero = np.full((34, 33, 3), 25, np.uint8)
        cv.ellipse(white_zero, (16, 17), (6, 9), 0, 0, 360, (240, 240, 240), 2)
        self.assertTrue(is_zero(white_zero))

    def test_adaptive_bench_floor_background_for_busy_and_dark_maps(self):
        # 1) 构造极花哨高纹理棋盘/电路地板（静态阈值会误判为有人或 -1）
        busy_map = picture()
        yy, xx = np.mgrid[600:705, 260:1320]
        checker = (((xx // 4) + (yy // 4)) % 2) * 95 + 55
        busy_map[600:705, 260:1320] = np.stack([checker, checker, np.clip(checker + 25, 0, 255)], axis=2).astype(np.uint8)
        # 升级为 2D 阶位徽章结构引擎后，哪怕不学空地板，极花棋盘/电路地砖也直接 10 格零误判！
        raw_scene = self.v.scan(busy_map, fast=True)
        self.assertEqual(raw_scene.bench, (0,) * 10)
        self.assertTrue(raw_scene.aligned)

        # 显式学空地板接口仍向下兼容，学习后依然稳判空位与差分干员
        learned = self.v.learn_bench_empty(busy_map, range(1, 11))
        self.assertEqual(learned, list(range(1, 11)))
        cal_scene = self.v.scan(busy_map, fast=True)
        self.assertEqual(cal_scene.bench, (0,) * 10)
        self.assertTrue(cal_scene.aligned)

        # 在 5 号格站入一名深色干员（覆盖脚下 + 躯干）-> 立即精准识别为 1！
        with_op = busy_map.copy()
        x5 = BENCH[4]
        with_op[612:692, x5 - 15:x5 + 15] = (30, 35, 45)
        with_op[620:645, x5 - 10:x5 + 10] = (180, 160, 140)
        # 在 8 号格仅脚下边缘掠过邻格长武器（躯干空）-> 依然稳判为 0！
        x8 = BENCH[7]
        with_op[665:685, x8 - 24:x8 - 14] = (230, 230, 230)
        # 在 10 号格脚下闪过强白合成光 -> 判为 -1 等闪光散去！
        x10 = BENCH[9]
        with_op[652:688, x10 - 20:x10 + 20] = (242, 242, 242)
        op_scene = self.v.scan(with_op, fast=True)
        self.assertEqual(op_scene.bench[4], 1)
        self.assertEqual(op_scene.bench[7], 0)
        self.assertEqual(op_scene.bench[9], -1)
        self.assertEqual(op_scene.bench[0], 0)

        # 2) 纯黑夜地图（装备栏背景接近纯黑 15）：空装备格必须稳判为 0，绝不卡成 -1！
        dark_map = picture()
        dark_map[445:490, :] = 15
        sd = self.v.scan(dark_map, fast=True)
        self.assertEqual(sd.gear, (0, 0, 0, 0, 0))
        # 黑夜地图上出现真实装备角标（圆角亮框 + 居中罗马数字）仍稳判为 1，无框亮噪点绝不误判
        gx = GEAR[2]
        dark_noise = dark_map.copy()
        dark_noise[458:472, gx - 50:gx - 42] = 235
        self.assertEqual(self.v.scan(dark_noise, fast=True).gear[2], 0)
        draw_tier_badge(dark_map, gx - 58, 449, "I", fg=(200, 200, 200), bg=(18, 18, 20))
        self.assertEqual(self.v.scan(dark_map, fast=True).gear[2], 1)

        self.v.clear_bench_bg()
        self.assertEqual(self.v.bench_bg_slots(), [])

    def test_detect_bench_dx_shifts_bench_and_gear_for_offset_maps(self):
        from vision.geometry import detect_bench_dx

        # 构造左移 -54 像素的新地图待部署木板（左缘位于 x=190，参考基线为 244）
        shifted = picture()
        shifted[706:724, 140:190] = 35
        shifted[706:724, 190:1270] = 155
        self.assertEqual(detect_bench_dx(normalize(shifted)), -54)
        self.assertEqual(point((1680, 1004), "bench", 9, dx=-54), (1206, 674))
        self.assertEqual(point((1680, 1004), "gear", 4, dx=-54), (1101, 568))
        # 拖装备镜头拉近重汇聚：1 号格偏左约 0.70*dx，9/10 号格随透视微张，绝不能整体左移 1.18*dx 拖偏出格
        self.assertEqual(point((1680, 1004), "bench_drag", 0, dx=-53), (180, 844))
        self.assertEqual(point((1680, 1004), "bench_drag", 8, dx=-53), (1228, 844))
        self.assertEqual(point((1680, 1004), "bench_drag", 9, dx=-53), (1360, 844))
        # 在左移后的 10 号格（x=1206）放 1 名干员，学空地板后自动以 dx=-54 精准检出 10 号格有人
        self.v.learn_bench_empty(shifted, range(1, 11))
        self.assertEqual(self.v.bench_dx, -54)
        with_op = shifted.copy()
        x10 = BENCH[9] - 54
        with_op[612:692, x10 - 15:x10 + 15] = (30, 35, 45)
        with_op[620:645, x10 - 10:x10 + 10] = (200, 180, 150)
        sc = self.v.scan(with_op, fast=True)
        self.assertEqual(sc.bench[9], 1)
        self.assertEqual(sc.bench[8], 0)

        # 3) 场上干员深色边缘+亮色地砖扫到空装备格上方（亮像素 >= 暗像素）：必须判 0 而非 -1
        bg_op = shifted.copy()
        gx5 = GEAR[4] - 54
        bg_op[450:478, gx5 - 58:gx5 - 33] = 200
        bg_op[450:478, gx5 - 58:gx5 - 50] = 35
        self.assertEqual(self.v.scan(bg_op, fast=True).gear[4], 0)

        # 4) 悬赏决策/战斗/观战等非商店弹窗画面，不得篡改已量好的 bench_dx 或清空已学空地板
        overlay = shifted.copy()
        overlay[650:730, :] = 100
        overlay[706:724, 140:290] = 30
        overlay[706:724, 290:600] = 200
        ov = self.v.scan(overlay, fast=True)
        self.assertEqual(ov.kind, "unknown")
        self.assertEqual(self.v.bench_dx, -54)
        self.assertEqual(len(self.v.bench_bg), 10)

        # 5) 1~3 本免费三选一时升级按钮占据 1 号或 2 号槽，仍应正确识别为 choice 且屏蔽升级槽
        low_choice = picture(choice=True)
        x0 = CARD[0]
        low_choice[810:916, x0 - 60:x0 + 60] = 170
        low_choice[900:926, x0 - 30:x0 + 30] = 55  # 升级按钮字样区域对比度
        low_choice[928:968, x0 - 60:x0 + 80] = 225
        low_choice[955:975, x0 - 40:x0 + 40] = 40  # 偏低重心（模拟升级按钮）
        # 明确提供升级文字，避免用图片对比度冒充升级证据。
        with patch.object(self.reader, "batch", side_effect=lambda crops: [("升级", .96)] * len(crops)):
            sc_low = self.v.scan(low_choice, fast=True)
        self.assertEqual(sc_low.kind, "choice")
        self.assertTrue(sc_low.aligned)
        self.assertEqual(sc_low.prices, (None, None, None, 0, 0, 0))

        # 6) 0 金无 FREE 时（冻结键彩色、刷新键灰掉）：商店仍可识别卡面与备战区，但 enabled=False 绝不刷新或买入
        zero_gold = picture()
        zero_gold[663:696, 1530:1635] = 95
        zero_gold[672:686, 1550:1615] = 135
        sz = self.v.scan(zero_gold, fast=True)
        self.assertEqual(sz.kind, "shop")
        self.assertFalse(sz.enabled)
        self.assertEqual(sz.free, 0.0)

        # 7) 镜像 Boss 右侧图（蓝门在右侧 x=900..1160）：装备栏自动左移 304px 对齐待部署 2~6 号格上方，
        #    且即使左侧装备区放满青色装备（变形同构体等 y=515..575）也不干扰蓝门上半区判定！
        from vision.geometry import detect_gear_dx
        mirrored = picture()
        mirrored[445:500, 960:1040] = (230, 185, 45)  # 右侧高亮蓝门上半区
        mirrored[515:575, 420:620] = (240, 220, 40)   # 模拟左侧装备格青色变形同构体
        self.assertEqual(detect_gear_dx(normalize(mirrored), -43), -347)
        std_map = picture()
        std_map[445:500, 450:530] = (230, 185, 45)  # 标准图左侧蓝门
        self.assertEqual(detect_gear_dx(normalize(std_map), -53), -53)

        # 7b) 雪地 Boss 右侧图（冰崖左缘误导 lip=-31，但 2D 徽章真实在 dx=-43）：detect_bench_dx 应以 2D 徽章锁准 -43！
        ice_right = picture()
        ice_right[706:724, 140:213] = 35
        ice_right[706:724, 213:1270] = 175  # 故意制造会误导 lip_grad 为 -31 的斜面冰缘
        for slot_i, tier in ((0, "IV"), (1, "II"), (4, "VI"), (7, "III")):
            bx = BENCH[slot_i] - 43
            draw_tier_badge(ice_right, bx - 50, 550, tier)
        self.assertEqual(detect_bench_dx(normalize(ice_right)), -43)

        # 8) 手动 2 点校位锁定：锁死期间自动量距绝不覆盖，clear_bench_bg(keep_manual=True) 保留锁位，clear_manual_dx 恢复自动
        st = self.v.set_manual_dx(-42, -342)
        self.assertEqual(st, {"manual": True, "bench_dx": -42, "gear_dx": -342})
        self.v.scan(shifted, fast=True)
        self.assertEqual(self.v.bench_dx, -42)
        self.assertEqual(self.v.gear_dx, -342)
        self.v.clear_bench_bg(keep_manual=True)
        self.assertTrue(self.v.manual_dx)
        self.assertEqual(self.v.bench_dx, -42)
        st_reset = self.v.clear_manual_dx()
        self.assertEqual(st_reset, {"manual": False, "bench_dx": 0, "gear_dx": 0})
        self.v.scan(shifted, fast=True)
        self.assertEqual(self.v.bench_dx, -54)

        # 9) 干员左肩 I~VI 阶位牌主判据（配合脚下身形反差防空位背后雕塑误判）；1 本最左空槽停白光标绝不判为卡片
        self.v.clear_manual_dx()
        snow = picture()
        bx5 = BENCH[4]
        draw_tier_badge(snow, bx5 - 50, 549, "IV", fg=(235, 175, 25), bg=(32, 34, 38))
        snow[650:692, bx5 - 12:bx5 + 12] = 45  # 脚下干员身形反差
        self.assertEqual(self.v.scan(snow, fast=True).bench[4], 1)
        # 空宫殿雕像在肩标区留出暗块+白边，但脚下为平地（tex<14），绝不能误判为有人
        bx2 = BENCH[1]
        draw_tier_badge(snow, bx2 - 50, 549, "I", fg=(210, 210, 210), bg=(32, 34, 38))
        self.assertEqual(self.v.scan(snow, fast=True).bench[1], 0)
        cursor_empty = picture()
        x0 = CARD[0]
        cursor_empty[750:1004, x0 - 60:x0 + 80] = 20
        cursor_empty[938:958, x0 - 10:x0 + 6] = 245  # 空槽内白色鼠标光标
        sc_cur = self.v.scan(cursor_empty, fast=True)
        self.assertFalse(sc_cur.signature.active[0])

    def test_badge_structure_all_six_tiers_drift_and_pluggable_detector(self):
        from vision import OccupancyDetector

        img = picture()
        tiers = ("I", "II", "III", "IV", "V", "VI")
        colors = (
            (185, 185, 185), (245, 245, 245), (140, 225, 45),
            (240, 175, 25), (30, 195, 245), (20, 125, 245),
        )
        # 在 6 个备战格绘制 I~VI 全套阶位徽章（含 ±6px 水平随机漂移）+ 5 个装备格绘制 I~V 徽章
        drifts = (-6, -3, 0, 3, 6, -4)
        for idx, (tier, col, d) in enumerate(zip(tiers, colors, drifts)):
            bx = BENCH[idx]
            draw_tier_badge(img, bx - 50 + d, 549, tier, fg=col, bg=(35, 36, 40))
            img[650:692, bx - 12:bx + 12] = 45
        for idx, (tier, col) in enumerate(zip(tiers[:5], colors[:5])):
            gx = GEAR[idx]
            draw_tier_badge(img, gx - 58 + (idx - 2) * 2, 449, tier, fg=col, bg=(35, 36, 40))
        # 空备战格放置“暗花盆/雕塑/谱架”等杂色干扰块，必须全部稳判为 0
        bx8 = BENCH[7]
        img[546:582, bx8 - 56:bx8 - 22] = (30, 38, 32)
        img[552:564, bx8 - 44:bx8 - 30] = (95, 120, 105)
        s = self.v.scan(img, fast=True)
        self.assertEqual(s.bench, (1, 1, 1, 1, 1, 1, 0, 0, 0, 0))
        self.assertEqual(s.gear, (1, 1, 1, 1, 1))
        self.assertTrue(s.aligned)

        # 验证可替换 OccupancyDetector 接口（未来可直接插拔轻量 ONNX 小模型）
        class StubModelDetector(OccupancyDetector):
            name = "stub_onnx_v0"
            def detect(self, gray, *, frame=None, bench_bg=None, dx=0, gear_dx=None):
                return (-1, -1, 1, 0, 0, 0, 0, 0, 0, 1), (0, 0, 0, 1, 0)

        v_custom = Vision(None, detector=StubModelDetector())
        # 默认全看 10 格：1/2 号格为 -1 -> aligned=False
        s_all = v_custom.scan(self.img, fast=True)
        self.assertEqual(s_all.bench[:3], (-1, -1, 1))
        self.assertFalse(s_all.aligned)
        # 非工作格隔离：仅勾选 4~10 号工作格时，1/2 号保护格为 -1 仍保持 aligned=True（且 bench 保留 -1 供界面轻提示）
        s_iso = v_custom.scan(self.img, fast=True, watch_slots={4, 5, 6, 7, 8, 9, 10})
        self.assertEqual(s_iso.bench[:3], (-1, -1, 1))
        self.assertTrue(s_iso.aligned)
        # 若被勾选的工作格（如 1 号格）为 -1，则必须仍严格返回 aligned=False
        s_strict = v_custom.scan(self.img, fast=True, watch_slots={1, 4, 5, 6, 7, 8, 9, 10})
        self.assertFalse(s_strict.aligned)
        # 热替换检测器接口校验
        with self.assertRaises(TypeError):
            v_custom.set_detector(object())
        v_custom.set_detector(self.v.detector)
        self.assertEqual(v_custom.scan(self.img, fast=True).bench, (0,) * 10)

    def test_confirm_overlay_and_covered_plank_never_poison_bench_dx(self):
        # 1) 标准 dx=0 地图完成一次干净同步后，哪怕后续 fast 帧出现「确认购买」遮罩 + 左侧半透明详情暗幕，
        #    绝不能把 bench_dx 从 0 毒化成 -43 并锁死后续所有 fast 扫描！
        self.v.clear_manual_dx()
        s0 = self.v.scan(self.img, fast=True)
        self.assertEqual(self.v.bench_dx, 0)
        self.assertTrue(self.v._dx_synced)
        self.assertTrue(s0.aligned)

        confirm_frame = self.img.copy()
        # 模拟双击买卡第一下弹出左侧详情暗幕（压暗木板左缘，让原始 detect_bench_dx 误算为 -43）+ 右侧确认购买青绿遮罩
        confirm_frame[706:724, 140:201] = 25
        confirm_frame[706:724, 201:360] = 165
        cx = CARD[5]
        confirm_frame[928:968, cx - 60:cx + 80] = (200, 225, 40)
        # 哪怕是首次尚未同步（_dx_synced=False）或 full 扫描，见到确认购买遮罩也绝不能刷新 bench_dx！
        self.v._dx_synced = False
        self.v.scan(confirm_frame, fast=True)
        self.assertEqual(self.v.bench_dx, 0)
        self.assertFalse(self.v._dx_synced)
        self.v.scan(confirm_frame, fast=False)
        self.assertEqual(self.v.bench_dx, 0)

        # 2) 助手窗口刚关闭、底部木板被灰白遮挡时（无横向木板边），也绝不能把窗口边缘误学成 bench_dx
        covered = self.img.copy()
        covered[706:742, 260:1220] = 180
        covered[706:724, 140:219] = 30
        covered[706:724, 219:260] = 180
        self.v.scan(covered, fast=True)
        self.assertEqual(self.v.bench_dx, 0)
        self.assertFalse(self.v._dx_synced)

        # 3) 沙漠黄沙地砖（低饱和暖黄 BGR=(120,175,205)）绝不能触发 elite_hints 误报「疑似精锐」
        sand = picture()
        sx = BENCH[8]
        sand[590:650, sx - 42:sx + 42] = (120, 175, 205)
        self.assertEqual(self.v.elite_hints(sand)[8], "normal")

    def test_top_synergy_phase_alignment_and_single_digit_retry(self):
        from vision import _detect_synergy_xs

        # 1) 验证奇数个居中(7盟约: cx=556.5+k*94.5)、偶数个居中(6盟约: cx=603.75+k*94.5)、8+左对齐横滚(cx=532.5+k*94.5) 均精准对齐圆环
        for label, base, count in (("odd7", 556.5, 7), ("even6", 603.75, 6), ("scroll8", 532.5, 7)):
            img = picture()
            img[65:175, 450:1220] = 28
            for k in range(count):
                cx = round(base + k * 94.5)
                cv.circle(img, (cx, 113), 25, (215, 225, 235), 3, cv.LINE_AA)
            xs = _detect_synergy_xs(img)
            self.assertEqual(len(xs), count, msg=label)
            self.assertLessEqual(abs(xs[0] - base), 2.5, msg=f"{label}: {xs}")

        # 2) 验证初扫个位数低置信度自动收窄复读 + 绝技等无层数盟约不误报数字
        img_odd = picture()
        img_odd[65:175, 450:1220] = 28
        for k in range(7):
            cv.circle(img_odd, (round(556.5 + k * 94.5), 113), 25, (215, 225, 235), 3, cv.LINE_AA)
        first_batch = [
            ("334", 0.99), ("100", 0.99), ("3", 0.95), ("今", 0.42), ("", 0.0), ("", 0.0), ("", 0.0),
            ("奇迹", 0.99), ("投资人", 0.99), ("绝技", 0.99), ("精准", 0.99), ("", 0.0), ("", 0.0), ("", 0.0),
        ]
        retry_batch = [("7", 0.96)]
        self.reader.batch.side_effect = [first_batch, retry_batch]
        syns = self.v.synergies(img_odd, ["奇迹", "投资人", "绝技", "精准"])
        self.assertEqual(syns, {"奇迹": 334, "投资人": 100, "精准": 7})

    def test_full_refresh_landed_and_active_flip_changed(self):
        old_img = self.img.copy()
        s_old = self.v.scan(old_img, fast=True)
        self.assertTrue(s_old.aligned)

        # 1) 真实换卡（>=3 槽立绘与名条结构同步剧变）：full_refresh_landed 必须返回 True
        new_img = self.img.copy()
        for idx in (0, 2, 4, 5):
            cx = CARD[idx]
            new_img[810:916, cx - 60:cx + 60] = (40 + idx * 30, 180 - idx * 20, 95 + idx * 15)
            new_img[934:964, cx - 54:cx + 36] = 240
            # 与默认 picture() 截然不同的笔画排布，确保 NCC<0.84
            for k in range(3):
                u = cx - 44 + k * 24 + (idx % 2) * 8
                cv.rectangle(new_img, (u, 941), (u + 12, 957), (25, 25, 25), -1)
        s_new = self.v.scan(new_img, fast=True)
        self.assertTrue(s_new.aligned)
        self.assertTrue(self.v.full_refresh_landed(s_old, s_new))

        # 2) 退场变暗 / 整体压暗（0.55 / 0.70 / 0.85）：NCC 保持 ~1.0，绝不能误判为新卡落稳
        for alpha in (0.55, 0.70, 0.85):
            dim = np.clip(old_img.astype(np.float32) * alpha, 0, 255).astype(np.uint8)
            s_dim = self.v.scan(dim, fast=True)
            self.assertFalse(self.v.full_refresh_landed(s_old, s_dim), msg=f"alpha={alpha}")

        # 3) 仅买走 1 张卡（5 卡缺 1 槽）或只换 1 槽：full_refresh_landed 为 False，但 active_flip 让 changed() 必为 True
        one_gone = old_img.copy()
        cx0 = CARD[0]
        one_gone[750:1004, cx0 - 60:cx0 + 80] = 24
        s_one = self.v.scan(one_gone, fast=True)
        self.assertFalse(s_one.signature.active[0])
        self.assertFalse(self.v.full_refresh_landed(s_old, s_one))
        self.assertTrue(self.v.changed(s_old, s_one))

        # 4) 1~2px 整体微移缓动（pic_d 小）：绝不能误判为换卡落稳
        shifted = old_img.copy()
        shifted[810:968, 350:1450] = old_img[812:970, 350:1450]
        s_sh = self.v.scan(shifted, fast=True)
        self.assertFalse(self.v.full_refresh_landed(s_old, s_sh))

    def test_detail_is_elite_distinguishes_e1_normal_vs_e2_lv1_vs_e2_elite(self):
        self.reader.batch.side_effect = None
        # 1) 精英 1（低阶普通干员如霜叶，即使 LV55 也不是精锐）-> False
        e1 = np.full((1004, 1680, 3), 24, dtype=np.uint8)
        cv.rectangle(e1, (82, 332), (106, 344), (235, 235, 235), -1)
        self.reader.batch.return_value = [("55", 0.99)]
        self.assertFalse(self.v.detail_is_elite(e1))
        # 2) 精英 2 + LV 1（高阶普通干员如诗怀雅/锏/逻各斯，卫戍协议普通态均为精2 1级）-> False！
        e2 = np.full((1004, 1680, 3), 24, dtype=np.uint8)
        cv.rectangle(e2, (80, 322), (108, 349), (240, 240, 240), -1)
        self.reader.batch.return_value = [("1", 0.99)]
        self.assertFalse(self.v.detail_is_elite(e2))
        # 3) 精英 2 + LV 60（三合一精锐干员：双翼 + 高等级 LV50/55/60+）-> True！
        self.reader.batch.return_value = [("60", 0.99)]
        self.assertTrue(self.v.detail_is_elite(e2))

    def test_synergies_strips_overlapping_operator_roman_tier_prefix(self):
        # 场上干员阶位角标（如 V/VI）紧贴顶部盟约名左侧导致 OCR 读出 “V远见” 时，仍应准确归一为 “远见”！
        img = picture()
        self.reader.batch.side_effect = None
        # _detect_synergy_xs 默认返回 7 个槽位 -> batch 共 14 项（前 7 数字 + 后 7 名称）
        self.reader.batch.return_value = (
            [("999", 0.99), ("334", 0.99)] + [("", 0.0)] * 5
            + [("V远见", 0.96), ("VI奇迹", 0.95)] + [("", 0.0)] * 5
        )
        res = self.v.synergies(img, {"远见", "奇迹"})
        self.assertEqual(res, {"远见": 999, "奇迹": 334})


if __name__=="__main__":
    unittest.main()
