"""按已知位置读取短文字，使用本机 RapidOCR 模型，不触发联网下载。"""
from functools import lru_cache
import json
from pathlib import Path

import cv2 as cv
import numpy as np
import rapidocr
from rapidocr import RapidOCR
from rapidocr.ch_ppocr_rec.typings import TextRecInput

from .geometry import CARD, native, native_board, native_left, screen_part, shop_name_dy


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


@lru_cache(maxsize=1)
def _known_lower():
    return {n.lower(): n for n in _known_catalog() if any("A" <= ch <= "Z" or "a" <= ch <= "z" for ch in n)}


_TRAILING_NOISE = "。.,·•`'\" "
_SINGLE_ALIASES = {
    "タ": "夕", "ﾀ": "夕", "Ｗ": "W", "ｗ": "W",
    "黒": "黑", "陳": "陈", "紅": "红", "礫": "砾", "鐧": "锏", "铜": "锏", "遙": "遥",
}


def _clean_known(text, known):
    """去掉名条右侧装饰星点偶尔带出的尾部多余标点，并兼容英文/单字母干员名大小写（如 w -> W、mon3tr -> Mon3tr）。"""
    if not text or text in known:
        return text
    trimmed = text.rstrip(_TRAILING_NOISE)
    if trimmed and trimmed in known:
        return trimmed
    if trimmed:
        # 只处理完整单字，绝不替换长名字中的一部分，也不改动词库里的原名。
        canon = _SINGLE_ALIASES.get(trimmed)
        if canon and canon in known:
            return canon
        canon = _known_lower().get(trimmed.lower())
        if canon and canon in known:
            return canon
    return text


def _detail_ink_box(region):
    """只取左起第一组连续白字。跨过字内和字间小空隙，在右侧图标前停下。"""
    h = region.shape[0]
    white = cv.inRange(region, (195, 195, 195), (255, 255, 255))
    cols = np.flatnonzero(np.count_nonzero(white, axis=0) >= max(2, h // 25))
    if not cols.size or cols[0] > h:
        return None
    gaps = np.flatnonzero(np.diff(cols) > h * .30)
    left = int(cols[0])
    right = int(cols[gaps[0] if gaps.size else -1]) + 1
    _, top, _, height = cv.boundingRect(white[:, left:right])
    if height < h * .25 or right - left < h * .10:
        return None
    return left, top, right, top + height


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
        # 纯色过渡帧不含任何笔画，不必把每个空框都交给模型。
        if len(crops) == 1 and crops[0].size and np.ptp(crops[0]) == 0:
            return [("", 0.0)]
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
        retry1_pairs = {}
        if retry:
            tight = [prepared[i][:, :max(1, round(prepared[i].shape[1] * 0.72))] for i in retry]
            for i, (s, score) in zip(retry, self.batch(tight)):
                s = _clean_known(s, known)
                retry1_pairs[i] = (s, score)
                prev_s = _clean_known(pairs[i][0], known)
                prev_score = pairs[i][1]
                same_single = (len(s) == 1 and s == prev_s
                               and score >= 0.80 and score > prev_score + 0.03)
                same_known = (len(s) >= 2 and s == prev_s and s in known
                              and min(score, prev_score) >= 0.82 and max(score, prev_score) >= 0.85)
                if s and (score >= 0.93 or same_single or same_known):
                    out[i] = s
        # 若仍未过线且 55%~72% 区间无字迹（确为 1~2 字短名，双向兼容浅底深字与深底亮字），再收窄至 55%。
        def _right_blank(crop, f1, f2, max_ink=10):
            gray = cv.cvtColor(crop, cv.COLOR_BGR2GRAY)
            h, w = gray.shape
            mid = gray[int(h * 0.2):int(h * 0.8), int(w * f1):int(w * f2)]
            if not mid.size:
                return False
            bg = int(cv.mean(mid)[0])
            full_bg = int(sorted(gray.ravel().tolist())[gray.size // 2])
            ink_px = int(np.count_nonzero(cv.absdiff(mid, full_bg) > 55))
            return ink_px <= max_ink and abs(bg - full_bg) <= 30

        retry2 = [i for i in retry if not out[i] and _right_blank(prepared[i], 0.55, 0.72, 10)]
        retry2_pairs = {}
        if retry2:
            tight2 = [prepared[i][:, :max(1, round(prepared[i].shape[1] * 0.55))] for i in retry2]
            for i, (s, score) in zip(retry2, self.batch(tight2)):
                s = _clean_known(s, known)
                retry2_pairs[i] = (s, score)
                prev_s = _clean_known(pairs[i][0], known)
                prev_score = pairs[i][1]
                r1_s, r1_score = retry1_pairs.get(i, ("", 0.0))
                best_prev_score = min(prev_score, r1_score) if (s == prev_s and s == r1_s) else prev_score
                same_single = (
                    len(s) == 1 and (not known or s in known)
                    and (s == prev_s and score >= 0.80 and score > best_prev_score + 0.03
                         or (s == r1_s and score >= 0.82 and score > r1_score + 0.03))
                )
                same_known = (len(s) >= 2 and s == prev_s and s in known
                              and min(score, prev_score) >= 0.82 and max(score, prev_score) >= 0.85)
                if s and (score >= 0.93 or same_single or same_known):
                    out[i] = s
        # 超窄单字/单字母干员（如 W、黍、山、夕）：仅当左侧 2%~36% 确有字迹且 36%~55% 纯空白时，再收窄至 36% 消除大片空白拖低置信度。
        retry3 = [
            i for i in retry2
            if not out[i] and _right_blank(prepared[i], 0.36, 0.55, 8) and not _right_blank(prepared[i], 0.02, 0.36, 12)
        ]
        if retry3:
            tight3 = [prepared[i][:, :max(1, round(prepared[i].shape[1] * 0.36))] for i in retry3]
            for i, (s, score) in zip(retry3, self.batch(tight3)):
                s = _clean_known(s, known)
                prev_s = _clean_known(pairs[i][0], known)
                prev_score = pairs[i][1]
                r2_s, r2_score = retry2_pairs.get(i, ("", 0.0))
                same_single = (
                    len(s) == 1 and (not known or s in known)
                    and ((s == prev_s and score >= 0.80 and score > prev_score + 0.03)
                         or (s == r2_s and score >= 0.82 and score > r2_score + 0.03)
                         or (s == "W" and score >= 0.88))
                )
                if s and (score >= 0.93 or same_single):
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
        prim_crop = None
        for y1, y2 in ((933 + ndy, 965 + ndy), (943 + ndy, 975 + ndy)):
            x1, py1 = native(size, x - 50, y1)
            x2, py2 = native(size, x + 72, y2)
            crop = image[max(0, py1):min(image.shape[0], py2), max(0, x1):min(image.shape[1], x2), :3]
            if crop.size == 0:
                continue
            if prim_crop is None:
                prim_crop = crop
            cand = self.names([crop])[0]
            if cand and (not known or cand in known):
                return cand
            if cand and not best:
                best = cand
        # 与 Vision.scan 保持一致：原图单槽漏认或读出非词库乱字时（常见于低对比 1080p 单字干员 黍/W 或深色皮肤生僻字 青枳），
        # 依次补跑轻度对比度增强与 Otsu 白字反黑二值化复读，避免「全盘扫描认识，买前单槽复核失败」。
        if prim_crop is not None and not (best and (not known or best in known)):
            boosted = cv.convertScaleAbs(prim_crop, alpha=1.15, beta=-12)
            cand_b = self.names([boosted])[0]
            if cand_b and (not known or cand_b in known):
                return cand_b
            if cand_b and not best:
                best = cand_b
            g_c = cv.cvtColor(prim_crop, cv.COLOR_BGR2GRAY) if prim_crop.ndim == 3 else prim_crop
            _, bw = cv.threshold(g_c, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)
            cand_o = self.names([cv.cvtColor(255 - bw, cv.COLOR_GRAY2BGR)])[0]
            if cand_o and (not known or cand_o in known):
                return cand_o
            if cand_o and not best:
                best = cand_o
        return best

    def _read_detail_region(self, region, known):
        if region is None or region.size == 0:
            return ""
        region = self.prepare_patch(region)
        h, w = region.shape[:2]
        box = _detail_ink_box(region)
        single = box is not None and box[2] - box[0] <= h * .90
        crops = [region]
        if box is not None:
            left, top, right, bottom = box
            pad = max(1, round(h * .02))
            crops.append(region[max(0, top - pad):bottom + pad, max(0, left - pad):right + pad])
        widths = (.17, .12, .32, .52, .68) if single else (.68, .52, .32, .17, .12)
        for frac in widths:
            width = max(1, round(w * frac))
            # 例如「阿米娅」「梅尔」首字本身就在词库里。不能裁掉后半截再认。
            if box is None or width >= box[2]:
                crops.append(region[:, :width])

        def read(crop):
            text, conf = self.batch([crop])[0]
            if not text or conf < .94:
                return ""
            name = _clean_known(text, known)
            # 本机模型常把「孑」读作「子」。仅在确实只有一个字的详情框内纠正。
            if single and name == "子" and name not in known and "孑" in known:
                return "孑"
            if len(name) == 1 and box is not None and not single:
                return ""
            return name if not known or name in known else ""

        if name := read(region):
            return name
        # 商店左边的图标框从顶边贯穿到底，底部有连续白线，不是详情姓名。
        # 原框没读出已知名字时直接结束，避免空面板反复尝试十多个裁切。
        if box is not None and box[1] == 0 and box[3] > h * .9 and box[2] - box[0] > h * 1.5:
            bottom = region[round(h * .88):, box[0]:box[2]]
            if np.any(np.mean(np.min(bottom, axis=2) >= 195, axis=1) > .90):
                return ""
        for crop in crops[1:]:
            if name := read(crop):
                return name
        for crop in crops:
            if name := read(cv.convertScaleAbs(crop, alpha=1.15, beta=-12)):
                return name
        for crop in crops:
            gray = cv.cvtColor(crop, cv.COLOR_BGR2GRAY)
            _, bw = cv.threshold(gray, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)
            if name := read(cv.cvtColor(255 - bw, cv.COLOR_GRAY2BGR)):
                return name
        # 乱码即使高分也不算姓名，留给异形屏的第二个位置继续复核。
        return ""

    def detail(self, image):
        # 详情左侧白字：优先贴窗口左边缘（兼容 1918×1009 带标题栏最大化窗口与 21:9）；若遇黑边居中异形屏再回退 native_board。
        size = image.shape[1::-1]
        known = _known_catalog()
        lx1, ly1 = native_left(size, 12, 273)
        lx2, ly2 = native_left(size, 300, 317)
        region = image[max(0, ly1):min(image.shape[0], ly2), max(0, lx1):min(image.shape[1], lx2), :3]
        got = self._read_detail_region(region, known)
        if got:
            return got
        bx1, by1 = native_board(size, 12, 273)
        bx2, by2 = native_board(size, 300, 317)
        if (bx1, by1, bx2, by2) != (lx1, ly1, lx2, ly2):
            region2 = image[max(0, by1):min(image.shape[0], by2), max(0, bx1):min(image.shape[1], bx2), :3]
            return self._read_detail_region(region2, known)
        return ""


@lru_cache(maxsize=1)
def reader():
    return Reader()
