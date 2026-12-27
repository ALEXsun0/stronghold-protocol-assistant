"""按已知位置读取短文字，使用本机 RapidOCR 模型，不触发联网下载。"""
from functools import lru_cache
import json
from pathlib import Path

import cv2 as cv
import rapidocr
from rapidocr import RapidOCR
from rapidocr.ch_ppocr_rec.typings import TextRecInput

from .geometry import CARD, native, native_board, screen_part, shop_name_dy


@lru_cache(maxsize=1)
def _known_catalog():
    data_dir = Path(__file__).resolve().parents[1] / "data" / "seasons" / "current"
    names = set()
    for fname in ("operators.json", "items.json"):
        path = data_dir / fname
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    names.update(str(x).strip() for x in raw if str(x).strip())
            except (OSError, json.JSONDecodeError):
                pass
    return frozenset(names)


_TRAILING_NOISE = "。.,·•`'\" "


def _clean_known(text, known):
    """去掉名条右侧装饰星点偶尔带出的尾部多余标点（仅在去标点后精确命中词表时生效）。"""
    if not text or text in known:
        return text
    trimmed = text.rstrip(_TRAILING_NOISE)
    if trimmed and trimmed in known:
        return trimmed
    return text


class Reader:
    def __init__(self):
        root = Path(rapidocr.__file__).parent / "models"
        models = {
            "Rec.model_path": "PP-OCRv6_rec_small.onnx",
            "Det.model_path": "PP-OCRv6_det_small.onnx",
            "Cls.model_path": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        }
        params = {}
        for key, basename in models.items():
            path = root / basename
            if not path.is_file():
                raise RuntimeError("缺少本机文字识别模型，未联网下载：" + basename)
            params[key] = str(path)
        # RapidOCR 3.9.2。直接调用文字识别器，绕过检测、方向分类及全图排版。
        params.update({
            "Global.use_det": False,
            "Global.use_cls": False,
            "Global.use_rec": True,
            "Global.log_level": "error",
            "Rec.rec_img_shape": [3, 48, 64],
            "EngineConfig.onnxruntime.intra_op_num_threads": 4,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        })
        self.engine = RapidOCR(params=params).text_rec

    def batch(self, crops):
        if not crops:
            return []
        result = self.engine(TextRecInput(img=crops))
        return [(s.strip(), float(conf)) for s, conf in zip(result.txts, result.scores)]

    @staticmethod
    def _prepare_name(crop):
        if crop.shape[:2] == (40, 140):
            # 兼容 1680×1004 归一化条带（预读等），切掉左侧职业色条与底部装饰线。
            crop = crop[5:37, 10:132]
        h = crop.shape[0]
        if 0 < h < 42:
            scale = 46.0 / h
            return cv.resize(crop, None, fx=scale, fy=scale, interpolation=cv.INTER_CUBIC)
        return crop

    def names(self, crops):
        if not crops:
            return []
        prepared = [self._prepare_name(c) for c in crops]
        pairs = self.batch(prepared)
        known = _known_catalog()
        out = [_clean_known(s, known) if score >= 0.93 else "" for s, score in pairs]
        # 单字或短名卡右侧的电脑/星标装饰容易拉低置信度；未过线时自动裁掉右侧装饰区复读。
        retry = [i for i, (name, crop) in enumerate(zip(out, prepared))
                 if not name and crop.shape[1] > crop.shape[0] * 2.6]
        if retry:
            tight = [prepared[i][:, :max(1, round(prepared[i].shape[1] * 0.72))] for i in retry]
            for i, (s, score) in zip(retry, self.batch(tight)):
                s = _clean_known(s, known)
                prev_s = _clean_known(pairs[i][0], known)
                prev_score = pairs[i][1]
                same_single = (len(s) == 1 and (s == prev_s or (s == "夕" and prev_s == "タ"))
                               and score >= 0.80 and score > prev_score + 0.05)
                same_known = (len(s) >= 2 and s == prev_s and s in known
                              and min(score, prev_score) >= 0.82 and max(score, prev_score) >= 0.85)
                if s and (score >= 0.93 or same_single or same_known):
                    out[i] = s
        # 若仍未过线且 55%~72% 区间无字迹（确为 1~2 字短名，双向兼容浅底深字与深底亮字），再收窄至 55%。
        retry2 = []
        for i in retry:
            if out[i]:
                continue
            gray = cv.cvtColor(prepared[i], cv.COLOR_BGR2GRAY)
            h, w = gray.shape
            mid = gray[int(h * 0.2):int(h * 0.8), int(w * 0.55):int(w * 0.72)]
            if mid.size:
                bg = int(cv.mean(mid)[0])
                full_bg = int(sorted(gray.ravel().tolist())[gray.size // 2])
                ink_px = int(cv.countNonZero(cv.absdiff(mid, full_bg) > 55))
                if ink_px <= 10 and abs(bg - full_bg) <= 30:
                    retry2.append(i)
        if retry2:
            tight2 = [prepared[i][:, :max(1, round(prepared[i].shape[1] * 0.55))] for i in retry2]
            for i, (s, score) in zip(retry2, self.batch(tight2)):
                s = _clean_known(s, known)
                prev_s = _clean_known(pairs[i][0], known)
                prev_score = pairs[i][1]
                same_known = (len(s) >= 2 and s == prev_s and s in known
                              and min(score, prev_score) >= 0.82 and max(score, prev_score) >= 0.85)
                if s and (score >= 0.93 or same_known):
                    out[i] = s
        return out

    @staticmethod
    def prepare_patch(crop, target_h=46):
        """将低分辨率小图（金币/FREE/升级按钮等）等比放大至接近 PP-OCRv6 标准高度 48px，防止 900p/1080p 漏识。"""
        if crop is None or crop.size == 0:
            return crop
        h = crop.shape[0]
        if 0 < h < target_h - 4:
            scale = float(target_h) / h
            return cv.resize(crop, None, fx=scale, fy=scale, interpolation=cv.INTER_CUBIC)
        return crop

    def read_slot(self, image, slot):
        if not 0 <= slot < len(CARD):
            raise ValueError("商店卡槽不在 1～6 之间")
        x = CARD[slot]
        size = image.shape[1::-1]
        ndy = round(shop_name_dy(size))
        known = _known_catalog()
        best = ""
        for y1, y2 in ((933 + ndy, 965 + ndy), (943 + ndy, 975 + ndy)):
            x1, py1 = native(size, x - 50, y1)
            x2, py2 = native(size, x + 72, y2)
            crop = image[max(0, py1):min(image.shape[0], py2), max(0, x1):min(image.shape[1], x2), :3]
            if crop.size == 0:
                continue
            cand = self.names([crop])[0]
            if cand and (not known or cand in known):
                return cand
            if cand and not best:
                best = cand
        return best

    def detail(self, image):
        # 详情左侧白字。直接截原生分辨率保留单字笔画（如“锏”），未过线再收窄右侧背景复读。
        size = image.shape[1::-1]
        x1, y1 = native_board(size, 12, 273)
        x2, y2 = native_board(size, 300, 317)
        region = image[max(0, y1):min(image.shape[0], y2), max(0, x1):min(image.shape[1], x2), :3]
        h = region.shape[0]
        if 0 < h < 42:
            scale = 46.0 / h
            region = cv.resize(region, None, fx=scale, fy=scale, interpolation=cv.INTER_CUBIC)
        known = _known_catalog()
        name, conf = self.batch([region])[0]
        name = _clean_known(name, known)
        if name and conf >= 0.94 and (name in known or not known):
            return name
        w = region.shape[1]
        best = (name, conf) if name and conf >= 0.94 else ("", 0.0)
        for frac in (0.68, 0.52, 0.32, 0.17):
            sub, sconf = self.batch([region[:, :max(1, round(w * frac))]])[0]
            sub = _clean_known(sub, known)
            if sub and sconf >= 0.94:
                if sub in known:
                    return sub
                if not best[0]:
                    best = (sub, sconf)
        if best[0]:
            if len(best[0]) >= 3 and best[0] not in known and best[0][:-1] in known:
                return best[0][:-1]
            return best[0]
        return ""


@lru_cache(maxsize=1)
def reader():
    return Reader()
