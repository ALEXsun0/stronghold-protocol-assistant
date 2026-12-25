"""刷新中只找上滑文字。这里的图绝不能用于买卡、卖出或第二次刷新。"""
import cv2 as cv

from .features import _low_offset
from .geometry import CARD, native, resize


def band(size):
    return (*native(size,350,928),*native(size,1450,1004))


def rising(image, old):
    gray=cv.cvtColor(resize(image,(1100,76)),cv.COLOR_BGR2GRAY)
    min_diff=8.0 if getattr(old.signature,"skin","light")=="dark" else 12.0
    count=0
    for i,x in enumerate(CARD):
        patch=gray[:,x-410:x-270]
        if cv.mean(cv.absdiff(patch[:40],old.signature.strips[i]))[0]<min_diff:
            continue
        if _low_offset(patch) is not None:
            count+=1
            if count>=2:
                return True
    return False
