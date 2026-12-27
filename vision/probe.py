"""刷新中只找上滑文字。这里的图绝不能用于买卡、卖出或第二次刷新。"""
import cv2 as cv

from .features import _low_offset
from .geometry import CARD, native, resize


def band(size):
    w, h = int(size[0]), int(size[1])
    x1, y1 = native(size, 350, 928)
    x2, y2 = native(size, 1450, 1004)
    x1 = max(0, min(w - 2, x1))
    y1 = max(0, min(h - 2, y1))
    x2 = max(x1 + 2, min(w, x2))
    y2 = max(y1 + 2, min(h, y2))
    return (x1, y1, x2, y2)


def rising(image, old):
    if image is None or getattr(image, "size", 0) == 0 or old is None or old.signature is None:
        return False
    gray = cv.cvtColor(resize(image, (1100, 76)), cv.COLOR_BGR2GRAY)
    min_diff = 8.0 if getattr(old.signature, "skin", "light") == "dark" else 12.0
    count = 0
    for i, x in enumerate(CARD):
        patch = gray[:, x - 410:x - 270]
        if patch.shape[0] < 40 or patch.shape[1] < 140:
            continue
        if cv.mean(cv.absdiff(patch[:40], old.signature.strips[i]))[0] < min_diff:
            continue
        if _low_offset(patch) is not None:
            count += 1
            if count >= 2:
                return True
    return False
