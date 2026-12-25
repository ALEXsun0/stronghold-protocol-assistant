"""只读解析选定的旧日志区间，与新报告分别列出指标，不自动判定实机验收。"""
from datetime import datetime
from pathlib import Path
from statistics import mean
from hashlib import sha256
import argparse
import json
import re

from .metrics import summary
from .service import DIAG, stamp, save_json


def baseline(path, start, end):
    if not 1<=start<=end:
        raise ValueError("日志起止行号不正确。")
    raw=Path(path).read_text(encoding="utf-8-sig").splitlines()[start-1:end]
    if not raw or "开始自动模式" not in raw[0] or "性能汇总" not in raw[-1]:
        raise ValueError("请选择一段完整运行记录，从开始自动模式到性能汇总。")
    dms,marks,gaps,trades=[],[],[],[]
    span=float(re.search(r"总计([\d.]+)秒",raw[-1])[1])*1000
    capture=float(re.search(r"截图平均([\d.]+)ms",raw[-1])[1])
    def moment(line):
        return datetime.strptime(line[:23],"%Y-%m-%d %H:%M:%S,%f")
    finish=moment(raw[-1])
    previous=None
    for row in raw:
        if not re.match(r"^\d{4}-",row):
            continue
        t=round(span+(moment(row)-finish).total_seconds()*1000)
        if "D按键已发送并释放" in row:
            if previous is not None:
                gaps.append(t-previous)
            dms.append(t)
            previous=t
        if "已确认商店变化" in row:
            marks.append(t)
        if "已点击" in row and "卡片" in row:
            previous=None
            trades.append(dict(click=t,name=row.split("已点击",1)[1].split("卡片")[0]))
        if not trades:
            continue
        tx=trades[-1]
        if "买入后多帧确认" in row:
            tx.setdefault("landed",t)
        if "X按键已发送并释放" in row:
            tx["x"]=t
        if "已确认" in row and "卖出" in row:
            tx["sold"]=t
        if "闭环完成" in row:
            tx["done"]=t
    def delta(first,last):
        return summary([a[last]-a[first] for a in trades if first in a and last in a])
    figures=dict(buy_ms=delta("click","landed"), sale_ms=delta("x","sold"),
                 click_to_sale_ms=delta("click","sold"), cycle_ms=delta("click","done"),
                 capture_ms=dict(mean=capture),pure_hz=round(1000/mean(gaps),5) if gaps else None)
    windows={}
    for seconds in (10,30,60):
        ms=seconds*1000
        windows[str(seconds)]=dict(covered=span>=ms,sent_d=sum(t<=ms for t in dms),
            reported_change=sum(t<=ms for t in marks),
            attempts=sum(t["click"]<=ms for t in trades),
            completed=sum(t.get("done",float("inf"))<=ms for t in trades))
    return dict(kind="旧版历史日志",start_line=start,end_line=end,date=raw[0][:23],elapsed_ms=span,
        segment_sha256=sha256("\n".join(raw).encode()).hexdigest(),
        d_attempts=len(dms),reported_change=len(marks),confirmed_stable=None,windows=windows,
        attempts=len(trades),unfinished=sum("done" not in t for t in trades),
        completed=sum("done" in t for t in trades),trades=trades,figures=figures,
        pure_intervals_ms=gaps,send_times=dms,change_times=marks,
        note="按旧版汇总总时长倒推起点，窗口边界有舍入误差。旧版记录画面变化，无法从日志证明两帧落稳或零误操作。")


def compare(old,new):
    keys=("kind","elapsed_ms","d_attempts","valid_refresh","windows","attempts","unfinished",
          "completed","figures","problems","thresholds","reason","simulator","parameters","settings")
    return dict(old=old,new={k:new[k] for k in keys if k in new},
        verdict="未验收。模拟不能替代相同条件的实机对照。" if new["kind"]!="实机" else
                "待核对两次实机的相同目标、功能、出卡机会、设置、漏买和错误。任何误操作都不通过。",
        rules="纯刷新比较两次 D 释放间没有点击买卡的连续间隔。倒转只统计直接秒卖，尝试、未完成和总时长同时保留。")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log")
    parser.add_argument("first",type=int)
    parser.add_argument("last",type=int)
    parser.add_argument("report")
    args=parser.parse_args()
    old=baseline(args.log,args.first,args.last)
    data=compare(old,json.loads(Path(args.report).read_text(encoding="utf8")))
    path=DIAG/("compare_"+stamp()+".json")
    data["report_file"]=Path(args.report).name
    save_json(path,data)
    print(path)
    print(old["windows"],old["d_attempts"],old["reported_change"],old["figures"],len(old["pure_intervals_ms"]))
    print(data["verdict"])


if __name__=="__main__":
    main()
