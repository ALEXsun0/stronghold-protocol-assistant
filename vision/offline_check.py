"""只读核验指定的四张原图。只向标准输出写 JSON，绝不落盘图片。"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, median
import sys
from time import perf_counter

import cv2 as cv
import numpy as np

from . import Vision, band
from .recognition import reader
from .geometry import normalize, CARD


# 文件顺序为商店、购买确认、三选一、用户的十格与装备示例。
CASES = (
    ("shop", ("博士投影","远牙","阿米娅","逻各斯","锡人","魔王"),
     (5,3,4,2,3,4),47,(3,4,5,6),3),
    ("shop", ("源石溶剂","忍冬","卡达","铃兰","砾","确认购买"),
     (1,3,2,4,3,2),55,(3,4,5,6,9,10),2),
    ("choice", ("","","","浊心斯卡蒂","耀骑士临光","蕾缪安"),
     (None,None,None,0,0,0),60,(3,4,5,6),4),
    ("shop", ("不退者之盾","卡达","空弦","莎草","荒芜拉普兰德","真言"),
     (2,2,1,3,4,4),91,(1,2,3,4,9),4),
)


def measure(fn,runs=1):
    samples=[]
    for _ in range(runs):
        t=perf_counter()
        result=fn()
        samples.append(round(1000*(perf_counter()-t),3))
    return result,dict(samples=samples,mean=round(mean(samples),3),median=round(median(samples),3))


def describe(scene):
    return dict(kind=scene.kind,aligned=scene.aligned,enabled=scene.enabled,
                free=scene.free>=.9,cards=scene.cards,prices=scene.prices,
                money=scene.money,bench=scene.bench,gear=scene.gear)


def slide_check(img,case):
    # 只在内存里模拟上滑。对照两侧均用同一目标、同一 1680 画布。
    src=normalize(img)
    v=Vision(None)
    _,startup=measure(lambda:v.prefetch.warmup().result(timeout=5))
    kw=dict(origin=(235,440),size=(1680,1004))
    v.scan(src,**kw)
    targets=(case[1][case[-1]],"拉普兰德")
    cold,cold_ms=measure(lambda:v.scan(src,targets=targets,**kw))
    v.templates.data.pop(v.templates.key(targets[0],kw["size"]),None)
    low=src.copy()
    low[331:,89:1235]=src[305:-26,89:1235]*.85
    moving,fast_ms=measure(lambda:v.scan(low,fast=True,targets=targets,**kw))
    # 只在这个离线测速工具内等候任务，以便单独计量后台耗时。
    # 正式控制器从不等候它，若没来得及读完则直接使用主模型。
    task=v.prefetch.task
    if task is None:
        return dict(passed=False,issue="未检测到预期上滑")
    _,wait_ms=measure(lambda:task.result(timeout=5))
    fresh,fresh_ms=measure(lambda:v.scan(src,targets=targets,**kw))
    ready=v.prefetch.used==1
    # 将一个槽位替换为不同的卡，保持六槽齐全，绝不使用旧的预判。
    alternate=src.copy()
    x=CARD[case[-1]]-235
    other=CARD[1]-235
    alternate[307:,x-60:x+80]=src[307:,other-60:other+80]
    v.scan(low,fast=True,targets=targets,**kw)
    if v.prefetch.task is not None:
        v.prefetch.task.result(timeout=5)
    changed=v.scan(alternate,targets=targets,**kw)
    rejected=changed.cards[case[-1]]==case[1][1] and v.prefetch.used==int(ready)
    return dict(passed=v.rising(moving) and not moving.aligned and rejected
                and cold.cards==fresh.cards==case[1],used=ready,swap_rejected=rejected,
                note="内存模拟下移 26 像素，亮度 85%。后台耗时单列，节省量取决于动画余时。",
                prefetch_init_ms=startup,cold_ms=cold_ms,submit_ms=fast_ms,background_remaining_ms=wait_ms,
                settled_ms=fresh_ms)


def examine(img,case,native,runs):
    kind,cards,prices,money,occupied,index=case
    expected=dict(kind=kind,aligned=True,enabled=kind=="shop",free=kind=="shop",
                  cards=cards,prices=prices,money=money,
                  bench=tuple(int(i in occupied) for i in range(1,11)),gear=(0,0,0,0,1))
    results={}
    issues=[]
    size=img.shape[1::-1]
    x,y,r,b=band(size)
    roi=img[y:b,x:r]
    kw=dict(size=size,origin=(x,y))

    def check(label,actual,expected_value):
        if actual!=expected_value:
            issues.append(dict(field=label,expected=expected_value,actual=actual))

    engine=Vision(None)
    full,results["full_ocr"]=measure(lambda:engine.scan(img,balance=True))
    narrow,results["band_ocr"]=measure(lambda:engine.scan(roi,**kw,balance=True))
    for label,scene in (("full",full),("band",narrow)):
        for field,value in describe(scene).items():
            check(label+"."+field,value,expected[field])
    check("motion",engine.motion(full,narrow),0)
    check("changed",engine.changed(full,narrow),False)
    check("price_changed",engine.price_changed(full,narrow,index),False)
    check("money_changed",engine.money_changed(full,narrow),False)
    check("rising",engine.rising(narrow),False)
    check("slot_changed",engine.slot_changed(full,narrow,index),False)
    single,results["final_single_slot"]=measure(lambda:engine.read_slot(img,index),runs)
    check("final_single_slot",single,cards[index])
    targets=(cards[index],)
    first,results["first_target"]=measure(lambda:engine.scan(roi,**kw,targets=targets))
    warm,results["repeat_target"]=measure(lambda:engine.scan(roi,**kw,targets=targets),runs)
    fast,results["fast"]=measure(lambda:engine.scan(roi,**kw,targets=targets,fast=True),runs)
    for label,scene in (("first",first),("warm",warm),("fast",fast)):
        check(label+".aligned",scene.aligned,True)
        check(label+".kind",scene.kind,kind)
        check(label+".free",scene.free>=.90,kind=="shop")
        if label!="fast":
            check(label+".target_price",scene.prices[index],prices[index])
        # 确认购买画面禁止自动学习，快扫只需拦截，不要求认出所有姓名。
        if label!="fast" or "确认购买" not in cards:
            check(label+".target",scene.cards[index],cards[index])
        if "确认购买" in cards:
            check(label+".confirm",scene.cards[5],"确认购买")
    detail=None
    if "确认购买" in cards:
        detail,results["detail"]=measure(lambda:engine.detail(img))
        check("detail",detail,"逻各斯")
    slide=None
    if native and kind=="shop" and "确认购买" not in cards:
        slide=slide_check(img,case)
        check("simulated_slide",slide["passed"],True)
    return dict(native=native,size=size,roi=(x,y,r,b),full=describe(full),band=describe(narrow),
                simulated_slide=slide,
                free_scores=[round(scene.free,5) for scene in (full,narrow)],
                target_slot=index+1,final_read=single,detail=detail,
                times_ms=results,passed=not issues,issues=issues)


def run(paths,runs=3):
    if len(paths)!=4 or not 1<=runs<=100:
        raise ValueError("请按顺序提供四张原图，计时次数在 1 至 100 之间。")
    _,init=measure(reader)
    rows=[]
    for path,case in zip(paths,CASES):
        raw=Path(path).read_bytes()
        image=cv.imdecode(np.frombuffer(raw,np.uint8),cv.IMREAD_COLOR)
        if image is None:
            raise ValueError("图片解码失败，请检查路径和格式。")
        size=image.shape[1::-1]
        variants=[examine(image,case,True,runs)]
        for wh in ((1280,720),(1920,1080),(2560,1440)):
            if wh==size:
                continue
            method=cv.INTER_AREA if size[0]>wh[0] else cv.INTER_LINEAR
            resized=cv.resize(image,wh,interpolation=method)
            variants.append(examine(resized,case,False,1))
        rows.append(dict(file=Path(path).name,sha256=sha256(raw).hexdigest(),variants=variants))
    all_rows=[item for row in rows for item in row["variants"]]
    return dict(kind="离线识别。缩放只在内存中完成，耗时不含截图、输入和动画。不能代替实机验收。",
                reader_load_ms=init,images=rows,real_images=len(rows),
                resized_images=len(all_rows)-len(rows),checks=len(all_rows),
                passed=all(item["passed"] for item in all_rows))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files",nargs=4,help="依次为普通店、确认购买、免费三选一、用户十格原图")
    parser.add_argument("--runs",type=int,default=3,help="原图快扫、重复目标、终检计时次数")
    args=parser.parse_args()
    try:
        report=run(args.files,args.runs)
    except (OSError,RuntimeError,ValueError,cv.error) as exc:
        report=dict(passed=False,error=str(exc))
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report["passed"] else 1


if __name__=="__main__":
    sys.exit(main())
