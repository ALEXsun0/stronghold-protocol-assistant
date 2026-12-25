"""独立的合成商店。没有 Win32 依赖，动作只会改变 Python 对象。"""
from dataclasses import replace
import time

from contracts import Scene
from .controller import Controller
from .rules import Pause, SELL


def frame(cards=("远牙","阿米娅","空弦","银灰","卡达","山"), *,
          occupied=(), choice=False, gear=("",)*5, token=0, **kw):
    flags = tuple(int(i in occupied) for i in range(1,11))
    s=Scene(kind="choice" if choice else "shop", free=.97, enabled=not choice,
            cards=tuple(cards), prices=(None,None,None,0,0,0) if choice else (3,4,1,2,2,4),
            money=47,bench=flags,gear=tuple(int(bool(n)) for n in gear),
            equipment=tuple(gear),signature=token,aligned=True,pending=False)
    return replace(s,**kw)


class VirtualClock:
    def __init__(self):
        self.value=0.0

    def __call__(self):
        return self.value

    def sleep(self,duration):
        self.value+=max(0,duration)


class ToyVision:
    @staticmethod
    def point(size,kind,slot):
        return (kind,slot+1)

    @staticmethod
    def band(size):
        return (165,495,1645,1004)

    def scan(self,image,**kwargs):
        return image

    def changed(self,a,b):
        return a.signature!=b.signature or a.cards!=b.cards

    @staticmethod
    def rising(s):
        return isinstance(s.signature,tuple) and s.signature[0]=="上滑"

    @staticmethod
    def empty_shop(s):
        return s.kind=="shop" and not any(s.cards)

    def slot_changed(self,a,b,i):
        return a.cards[i]!=b.cards[i]

    def money_changed(self,a,b):
        return a.money!=b.money

    def price_changed(self,a,b,i):
        return a.prices[i]!=b.prices[i]

    def motion(self,a,b):
        return 0 if a.aligned and b.aligned else 2

    def read_slot(self, image, slot):
        return image.cards[slot]

    def gear_changed(self,a,b,i):
        return a.equipment[i]!=b.equipment[i]

    def detail(self,img):
        return getattr(self,"viewing","")

    def coin_points(self,img):
        return ()


class ToyShop(ToyVision):
    def __init__(self, clock, sleep, initial=None, *, cancelled=None, cadence=17):
        self.clock, self.sleep=clock,sleep
        self.s=initial or frame()
        self.cancelled=cancelled
        self.refresh_start=None
        self.cadence=cadence
        self.serial=0
        self.trace=[]
        self.pressed=set()
        self.releases=0
        self.selected=None
        self.taken={}
        self.polls=[]
        self.problems=[]
        self.on_click=None
        self.on_sell=None
        self.on_drag=None
        self.foreground=True
        self.drops=False
        self.fail_read=False
        self.arrival_delay=.245
        self.departure_delay=.245
        self.scheduled=None

    def check(self):
        if not self.foreground or self.cancelled and self.cancelled.is_set():
            raise Pause("模拟失焦或停止。")

    def size(self):
        return (1680,1004)

    def release_all(self):
        self.releases+=1
        self.pressed.clear()

    def key(self,name,hold_ms=20):
        self.check()
        self.pressed.add(name)
        self.trace.append((self.clock(),name,self.selected))
        self.sleep(hold_ms/1000)
        self.check()
        self.pressed.remove(name)
        if name=="D":
            if self.s.free<.9 or not self.s.enabled:
                self.problems.append("付费刷新或双灰刷新")
            if self.refresh_start is not None:
                self.problems.append("叠刷")
            self.refresh_start=self.clock()
            self.serial+=1
        elif name=="X":
            if not self.selected or self.s.kind!="shop":
                self.problems.append("误卖")
                raise Pause("模拟中发现未选中或弹窗卖出。")
            kind,i=self.selected
            self.selected=None
            if self.on_sell:
                self.on_sell(self,kind,i)
                return
            if kind=="gear":
                eq=list(self.s.equipment)
                if not eq[i-1]: self.problems.append("重复卖装备")
                eq[i-1]=""
                self.s=replace(self.s,equipment=tuple(eq),gear=tuple(int(bool(x)) for x in eq))
            else:
                b=list(self.s.bench)
                if not b[i-1]: self.problems.append("重复卖人")
                b[i-1]=0
                if self.taken.get(i)!="逻各斯":
                    self.problems.append("非模拟目标卖出")
                self.taken.pop(i,None)
                self.scheduled=(self.clock()+self.departure_delay,replace(self.s,bench=tuple(b)))
            self.viewing=""

    def click(self,kind,i,count=1):
        self.check()
        self.trace.append((self.clock(),"click",kind,i,count))
        self.sleep(.044 if count==2 else .012)
        self.check()
        if kind!="card":
            if self.selected==(kind,i):
                self.selected=None
                self.viewing=""
                return
            self.selected=(kind,i)
            self.viewing=self.taken.get(i,"") if kind=="bench" else self.s.equipment[i-1]
            return
        if self.refresh_start is not None or not self.s.aligned:
            self.problems.append("动画中买入")
        if self.on_click:
            self.on_click(self,i)
            return
        if self.s.cards[i-1]!="逻各斯":
            self.problems.append("误买")
        b=list(self.s.bench)
        dest=10-b[::-1].index(0)
        b[dest-1]=1
        self.taken[dest]=self.s.cards[i-1]
        cards=list(self.s.cards)
        cards[i-1]=""
        self.scheduled=(self.clock()+self.arrival_delay,
                        replace(self.s,bench=tuple(b),cards=tuple(cards),signature=f"buy-{self.serial}"))

    def drag(self, src_kind, src_i, dst_kind, dst_i):
        self.check()
        self.trace.append((self.clock(), "drag", src_kind, src_i, dst_kind, dst_i))
        self.sleep(0.18)
        self.check()
        self.selected = None
        self.viewing = ""
        if self.on_drag:
            self.on_drag(self, src_kind, src_i, dst_kind, dst_i)
            return
        if src_kind == "gear" and dst_kind == "bench_drag":
            eq = list(self.s.equipment)
            if not eq[src_i - 1]:
                self.problems.append("拖拽空装备格")
            name = eq[src_i - 1]
            eq[src_i - 1] = ""
            bonus = 2 if name == "盟约之币" else 0
            money = (self.s.money + bonus) if self.s.money is not None else None
            self.s = replace(self.s, equipment=tuple(eq),
                             gear=tuple(int(bool(x)) for x in eq),
                             money=money)

    def grab(self,rect=None):
        self.check()
        self.sleep(.012 if rect else .018)
        if self.scheduled and self.clock()>=self.scheduled[0]:
            self.s=self.scheduled[1]
            self.scheduled=None
        if self.refresh_start is None:
            return self.s
        delta=self.clock()-self.refresh_start
        self.polls.append((self.serial,round(delta,5)))
        if self.drops or delta<.095:
            # 20 毫秒时的人为尾帧干扰，不能被计为本轮变化。
            if .019<=delta<.045:
                return replace(self.s,signature="上轮残影")
            return self.s
        cards=list(frame().cards)
        if self.serial%self.cadence==0:
            cards[3]="逻各斯"
        if delta<.252:
            return replace(self.s,aligned=False,cards=tuple(cards),signature=("上滑",self.serial))
        self.s=replace(self.s,cards=tuple(cards),signature=self.serial)
        self.refresh_start=None
        return self.s

    def read_slot(self,image,slot):
        return "荒芜拉普兰德" if self.fail_read else super().read_slot(image,slot)


def simulate(seconds=60, *, realtime=False, cancelled=None):
    if realtime:
        clock,sleep=time.perf_counter,time.sleep
    else:
        clock=VirtualClock()
        sleep=clock.sleep
    fake=ToyShop(clock,sleep,cancelled=cancelled)
    cfg=dict(targets=[dict(name="逻各斯",action=SELL,enabled=True)],slots=[5,6,7,8,10],limit=0)
    ctl=Controller(fake,fake,fake,cfg,clock=clock,sleep=sleep,mode="模拟")
    reason="模拟到时"
    try:
        ctl.run(until=clock()+seconds)
    except Pause as e:
        reason=str(e)
    report=ctl.stats.report(reason)
    report.update(problems=fake.problems, trace=fake.trace,
                  simulator="真实计时，合成画面与模拟输入" if realtime else "虚拟时钟，合成画面与模拟输入",
                  parameters=dict(refresh_slide_ms=252,band_grab_ms=12,full_grab_ms=18,
                                  hit_every=fake.cadence, simulated_arrival_ms=fake.arrival_delay*1000,
                                  simulated_departure_ms=fake.departure_delay*1000))
    return report
