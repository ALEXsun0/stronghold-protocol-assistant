"""每个时间都来自本轮同一时钟，模拟和游戏记录严格分开。"""
from statistics import mean, median
from time import perf_counter


def summary(values):
    if not values:
        return {"n":0, "mean":None, "median":None, "max":None}
    return {"n":len(values), "mean":round(mean(values),3),
            "median":round(median(values),3), "max":round(max(values),3)}


_MAX_EVENTS = 4000
_MAX_SAMPLES = 4000
_MAX_TIMING_SAMPLES = 2000


class Metrics:
    def __init__(self, mode, clock=perf_counter):
        self.clock, self.mode = clock, mode
        self.start = clock()
        self.events = []
        self.capture = []
        self.timings = {name: [] for name in ("fast_scan", "full_scan", "free_check", "buy_check", "slot_name")}
        self.free_skipped = 0
        self.sizes = []
        self.trades = []
        self.refresh = []
        self.gaps = []
        self.last_d = None
        self.attempts = 0
        self.pending_d = None
        self.coin_count = 0
        self._d_sent_times = []
        self._d_interrupted_count = 0
        self._heal_events = []

    def now(self):
        return round((self.clock()-self.start)*1000, 3)

    def _trim_samples(self):
        if len(self.capture) > _MAX_SAMPLES:
            overflow = len(self.capture) - _MAX_SAMPLES
            del self.capture[:overflow]
            if len(self.sizes) >= overflow:
                del self.sizes[:overflow]
        for vals in self.timings.values():
            if len(vals) > _MAX_TIMING_SAMPLES:
                del vals[:-_MAX_TIMING_SAMPLES]

    def event(self, event_type, **values):
        t = self.now()
        entry = dict(t=t, event=event_type, **values)
        self.events.append(entry)
        if len(self.events) > _MAX_EVENTS:
            del self.events[:-_MAX_EVENTS]
        if event_type == "D释放" and t <= 60000:
            self._d_sent_times.append(t)
        elif event_type == "刷新输入中断":
            self._d_interrupted_count += 1
        elif event_type == "自愈恢复":
            self._heal_events.append(entry)
            if len(self._heal_events) > 200:
                del self._heal_events[:-200]
        if len(self.capture) > _MAX_SAMPLES + 256:
            self._trim_samples()
        return t

    def send_d(self):
        self.pending_d = self.event("D释放")
        self.attempts += 1

    def settled(self):
        if self.pending_d is None:
            raise RuntimeError("未发送刷新，不能记为有效刷新")
        stamp = self.event("新卡落稳", since_d=round(self.now()-self.pending_d,3))
        self.refresh.append(stamp)
        if self.last_d is not None:
            self.gaps.append(self.pending_d-self.last_d)
        self.last_d, self.pending_d = self.pending_d, None

    def attempt(self, name, source):
        self.last_d = None
        t=self.event("准备点击",name=name,source=source)
        trade=dict(name=name, source=source, start=t,click=None,landed=None,x=None,sold=None,done=None)
        self.trades.append(trade)
        return trade

    def clicked(self, trade):
        trade["click"]=self.event("已点击购买", name=trade["name"], source=trade["source"])

    def report(self, reason=""):
        self._trim_samples()
        elapsed=self.now()
        normal=[t for t in self.trades if t["source"]=="直接秒卖"]
        def interval(a,b):
            return summary([t[b]-t[a] for t in normal if t[b] is not None and t[a] is not None])
        def counts(ms):
            return dict(covered=elapsed>=ms, valid_refresh=sum(x<=ms for x in self.refresh),
                        sent_d=sum(t<=ms for t in self._d_sent_times),
                        completed=sum(t["done"] is not None and t["done"]<=ms for t in normal),
                        attempts=sum(t["start"]<=ms for t in normal),
                        interrupted_clicks=sum(t["start"]<=ms and t["click"] is None for t in normal))
        figures = dict(capture_ms=summary(self.capture), buy_ms=interval("click","landed"),
                       sale_ms=interval("x","sold"), landed_to_sale_ms=interval("landed","sold"),
                       click_to_sale_ms=interval("click","sold"),
                       cycle_ms=interval("click","done"),
                       pure_hz=round(1000/mean(self.gaps),5) if self.gaps and mean(self.gaps)>0 else None)
        checks={}
        for k,limit in (("pure_hz",3.09),("click_to_sale_ms",635),("cycle_ms",774),("capture_ms",12.3)):
            actual=figures[k] if k=="pure_hz" else figures[k]["mean"]
            checks[k]={"target":limit,"value":actual,"within":None if actual is None
                       else actual>=limit if k=="pure_hz" else actual<=limit}
        complete=sum(t["done"] is not None for t in normal)
        heals=list(self._heal_events)
        return dict(kind=self.mode, elapsed_ms=elapsed, reason=reason,
                    thresholds=checks, unconfirmed_d=self.attempts-len(self.refresh),
                    operations_per_minute=round(60000*complete/elapsed,3) if elapsed else None,
                    d_attempts=self.attempts, valid_refresh=len(self.refresh),
                    d_interrupted=self._d_interrupted_count,
                    all_purchase_attempts=len(self.trades),
                    unconfirmed_purchases=sum(t["landed"] is None for t in self.trades),
                    heal_count=len(heals), heal_events=heals,
                    coins=self.coin_count, pure_intervals_ms=[round(x,3) for x in self.gaps[-_MAX_SAMPLES:]],
                    windows={str(i):counts(i*1000) for i in (10,30,60)},
                    attempts=len(normal), completed=sum(t['done'] is not None for t in normal),
                    unfinished=sum(t['done'] is None for t in normal),
                    capture_by_area={kind:summary([t for k,t in zip(self.sizes,self.capture) if k==kind])
                                     for kind in sorted(set(self.sizes))},
                    timings_ms={name:summary(values) for name,values in self.timings.items()},
                    free_skipped=self.free_skipped,
                    captures_ms=[round(x,3) for x in self.capture[-_MAX_SAMPLES:]],
                    figures=figures, trades=self.trades[-_MAX_SAMPLES:], events=self.events,
                    acceptance="待实机对照并审核误操作和漏买" if self.mode=="实机" else "不参与实机达标判断")


def readable(report):
    f=report['figures']
    def fmt(x):
        return '样本不足' if x is None else f'{x:.2f}'
    heals = int(report.get('heal_count') or 0)
    heal_txt = f"期间自动自愈 {heals} 次，" if heals else ""
    return (f"【{report['kind']}】耗时 {report['elapsed_ms']/1000:.2f} 秒，完成倒转 {report['completed']} 轮，"
            f"未完成 {report['unfinished']}，有效刷新 {report['valid_refresh']} 次，{heal_txt}"
            f"平均截图 {fmt(f['capture_ms']['mean'])} 毫秒，纯刷新 {fmt(f['pure_hz'])} 次/秒。"
            f"点击至卖出 {fmt(f['click_to_sale_ms']['mean'])} 毫秒，整轮 {fmt(f['cycle_ms']['mean'])} 毫秒。")
