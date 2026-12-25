"""只读材料与内存回放。真实视觉和主流程，虚构动画、落位和按键结果。"""
from argparse import ArgumentParser
from time import perf_counter, sleep
from pathlib import Path
from bisect import bisect_right

import vision
from vision.geometry import CARD
from app.compare import baseline
from app.controller import Controller
from app.metrics import readable
from app.rules import Pause,SELL
from app.service import load_picture,save_json,stamp,DIAG


def pictures(base,landed,shift,hit):
    image=base.copy()
    order=[0,1,2,3 if hit else 0,4,5]
    order=order[shift:]+order[:shift]
    for x,index in zip(CARD,order):
        src=CARD[index]
        image[747:,x-88:x+88]=base[747:,src-88:src+88]
    frames=[image]
    for dy in (32,19,10):
        moving=image.copy()
        moving[747+dy:]=image[747:-dy]
        moving[747:747+dy]=0
        frames.append(moving)
    if hit:
        slot=order.index(3)
        x=CARD[slot]
        cleared=image.copy()
        cleared[747:,x-88:x+88]=0
        present=cleared.copy()
        present[609:710,1213:1305]=landed[609:710,1213:1305]
        frames.extend((present,cleared,slot))
    return frames


class Replay:
    """无 Win32 操作。所有截图从内存数组裁剪，点击或按键只切换数组。"""
    def __init__(self,base,landed,hits,delay):
        self.hits=hits
        self.delay=delay
        self.frames={(i,hit):pictures(base,landed,i,hit) for i in range(6) for hit in (True,False)}
        self.fade=base.copy()
        self.fade[747:]=0
        self.serial=0
        self.image=self.frames[0,False][0]
        self.state="shop"
        self.switch=None
        self.selected=False
        self.problems=[]
        self.success=0
        self.actions=[]
        self.origin=perf_counter()

    def check(self):
        pass

    def size(self):
        return (1680,1004)

    def release_all(self):
        self.selected=False

    def bad(self,text):
        self.problems.append(text)
        raise Pause(text)

    def key(self,key,hold_ms):
        self.actions.append([perf_counter()-self.origin,key])
        sleep(hold_ms/1000)
        if key=="D":
            if self.state!="shop":
                self.bad("叠刷或买卖中刷新")
            if self.serial in self.hits and self.image is self.current[0]:
                self.bad("漏买")
            self.serial+=1
            self.current=self.frames[self.serial%6,self.serial in self.hits]
            self.switch=perf_counter()
            self.state="sliding"
        elif key=="X":
            if not self.selected or self.state!="landed":
                self.bad("误卖")
            self.selected=False
            self.state="leaving"
            self.switch=perf_counter()
        else:
            self.bad("未知按键")

    def click(self,x,y,count=1):
        self.actions.append([perf_counter()-self.origin,"click",x,y,count])
        if count==2:
            if (self.state!="shop" or self.serial not in self.hits or self.image is not self.current[0]
                or (x,y)!=vision.point(self.size(),"card",self.current[-1])):
                self.bad("误买")
            sleep(.044)
            self.switch=perf_counter()
            self.state="buying"
        else:
            if (x,y)!=vision.point(self.size(),"bench",9) or self.state!="landed":
                self.bad("点错干员格")
            sleep(.012)
            self.selected=True

    def grab(self,rect=None):
        if self.delay:
            sleep(self.delay/1000)
        img=self.image
        if self.switch is not None:
            age=perf_counter()-self.switch
            if self.state=="sliding":
                if age>=.252:
                    self.state="shop"
                    self.image=img=self.current[0]
                    self.switch=None
                elif age>=.125:
                    img=self.current[1+bisect_right((.174,.209),age)]
                elif age>=.095 or .019<=age<.04:
                    img=self.fade
            elif age>=.245:
                if self.state=="buying":
                    self.state="landed"
                    self.image=img=self.current[4]
                elif self.state=="leaving":
                    self.state="shop"
                    self.image=img=self.current[5]
                    self.success+=1
                self.switch=None
        x,y,r,b=rect or (0,0,*self.size())
        return img[y:b,x:r].copy()


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("before",type=Path)
    parser.add_argument("bought",type=Path)
    parser.add_argument("log",type=Path)
    parser.add_argument("--seconds",type=float,default=60)
    parser.add_argument("--delay-ms",type=float,default=12.3)
    args=parser.parse_args()
    old=baseline(args.log,3623,6389)
    hits=[sum(t<a["click"] for t in old["send_times"]) for a in old["trades"]]
    base,landed=map(load_picture,(args.before,args.bought))
    v=vision.Vision(None)
    v.scan(base)
    v.warmup()
    shop=Replay(base,landed,hits,args.delay_ms)
    cfg=dict(slots=[7,8,9,10],limit=0,balance=True,collect=True,skip_coins=True,
             targets=[dict(name="逻各斯",enabled=True,action=SELL)])
    c=Controller(shop,v,vision,cfg,mode="离线图片回放")
    reason="计时结束"
    try:
        c.run(until=c.stats.start+args.seconds)
    except Exception as exc:
        reason=str(exc)
    report=c.stats.report(reason)
    report.update(problems=shop.problems,actual_sales=shop.success,actions=shop.actions,
        settings=cfg,simulator="实拍图局部在内存中构建测试帧。模拟键鼠和动画，真实本地 OCR，不连接游戏。",
        parameters=dict(hit_rounds=hits,slide_ms=252,arrival_ms=245,departure_ms=245,
                        simulated_wait_per_grab_ms=args.delay_ms,seconds=args.seconds),
        note="卡序、动画与出入场时间为模拟值。模拟截图耗时含主动等待加内存复制，不是 BitBlt。"
             "仅按旧日志安排命中刷新轮次，旧日志未能还原每张牌。余额图固定，开启余额核对与收币，未配置金币模板，未模拟装备清理。")
    path=DIAG/("replay_"+stamp()+".json")
    save_json(path,report)
    print(path,readable(report),reason,shop.problems)
    print(report["windows"])
    if reason!="计时结束" or shop.problems or shop.success!=report["completed"]:
        print(report["events"][-5:])
        raise SystemExit(1)


if __name__=="__main__":
    main()
