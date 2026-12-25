"""低位姓名预读。只在后台处理副本，绝不占用或阻塞主线程的文字模型。"""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from time import monotonic

import cv2 as cv

from .geometry import CARD,cut
from .recognition import Reader

_POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix="moving-text")


@lru_cache(maxsize=1)
def _worker():
    return Reader()


def _read(crops):
    names=_worker().names(crops)
    if len(names)!=6 or not all(names) or "确认购买" in names:
        return None
    patches=[cv.cvtColor(img[4:36,6:134],cv.COLOR_BGR2GRAY) for img in crops]
    return names,patches


class Prefetch:
    """每轮最多一个任务。新的正式扫描使旧任务失效。"""

    def __init__(self):
        self.task=None
        self.deadline=0
        self.used=0

    def warmup(self):
        return _POOL.submit(_worker)

    def submit(self,frame,offsets):
        if not all(offsets):
            return
        if self.task is not None and (not self.task.done() or monotonic()<self.deadline):
            return
        crops=[cut(frame,x-60,928+d,x+80,968+d).copy() for x,d in zip(CARD,offsets)]
        self.task=_POOL.submit(_read,crops)
        self.deadline=monotonic()+.8

    def invalidate(self):
        self.deadline=0

    def peek(self,sig):
        if self.task is None or not self.task.done() or monotonic()>=self.deadline:
            return None
        try:
            result=self.task.result(timeout=0)
        except Exception:
            # 预读失败仍走主模型。主模型无法识别时由控制器停止。
            return None
        if result is None:
            return None
        names,templates=result
        # 六条完整带边距的姓名都要对得上。只允许上下少量位移。
        for strip,patch in zip(sig.strips,templates):
            score=cv.matchTemplate(strip[:,6:134],patch,cv.TM_CCOEFF_NORMED).max()
            if not score>=.975:
                return None
        return names
