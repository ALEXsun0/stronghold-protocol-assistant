"""可替换的待部署区/装备栏格位占有检测引擎。

默认使用「2D 阶位徽章结构识别（BadgeStructureDetector）」：
- 纯数学几何绘制 I~VI 罗马数字圆角暗底徽章，开源仓内零游戏版权素材、零外部依赖；
- 经粗筛 + 半尺度通用模板 + 局部全尺度精匹配三段流水线，15 格全扫耗时约 1ms；
- 任何新地图地砖纹路、花盆、雕像、谱架、雪缝、熔岩或后排干员均不会伪造出 2D 阶位徽章；
- 通过 OccupancyDetector 统一接口解耦，未来若积累足够多地图样本，可零改动替换为轻量本地 ONNX 小模型。
"""
from __future__ import annotations

import cv2 as cv
import numpy as np

from .geometry import BAND, bench_coords, cut, gear_coords

_BADGE_W, _BADGE_H = 31, 33
_TIERS = ("I", "II", "III", "IV", "V", "VI")


def _build_badge_templates():
    """纯数学绘制 6 阶 2D 圆角暗底阶位徽章模板（uint8）与外框索引，无任何图片资产。"""
    w, h = _BADGE_W, _BADGE_H
    pts_out = np.array(
        [[4, 0], [w - 5, 0], [w - 1, 4], [w - 1, h - 5],
         [w - 5, h - 1], [4, h - 1], [0, h - 5], [0, 4]],
        dtype=np.int32,
    )
    pts_in = np.array(
        [[5, 2], [w - 6, 2], [w - 3, 5], [w - 3, h - 6],
         [w - 6, h - 3], [5, h - 3], [2, h - 6], [2, 5]],
        dtype=np.int32,
    )
    border_mask = np.zeros((h, w), dtype=np.uint8)
    cv.fillPoly(border_mask, [pts_out], 255)
    cv.fillPoly(border_mask, [pts_in], 0)

    def _base():
        canvas = np.full((h, w), 140, dtype=np.uint8)
        cv.fillPoly(canvas, [pts_out], 215)
        cv.fillPoly(canvas, [pts_in], 42)
        return canvas

    def _draw_i(canvas, x1, x2):
        cv.rectangle(canvas, (x1, 7), (x2, 24), 235, -1)

    def _draw_v(canvas, x_left, x_right):
        cx = (x_left + x_right) // 2
        pts = np.array(
            [[x_left, 7], [x_left + 3, 7], [cx, 19], [x_right - 3, 7],
             [x_right, 7], [cx + 2, 24], [cx - 2, 24]],
            dtype=np.int32,
        )
        cv.fillPoly(canvas, [pts], 235)

    specs = {
        "I": lambda c: _draw_i(c, 14, 16),
        "II": lambda c: (_draw_i(c, 9, 12), _draw_i(c, 18, 21)),
        "III": lambda c: (_draw_i(c, 6, 9), _draw_i(c, 14, 16), _draw_i(c, 21, 24)),
        "IV": lambda c: (_draw_i(c, 5, 8), _draw_v(c, 11, 25)),
        "V": lambda c: _draw_v(c, 8, 22),
        "VI": lambda c: (_draw_v(c, 5, 19), _draw_i(c, 22, 25)),
    }
    full = {}
    acc = np.zeros((h, w), dtype=np.float32)
    for tier in _TIERS:
        img = _base()
        specs[tier](img)
        img = cv.GaussianBlur(img, (3, 3), 0.6)
        full[tier] = img
        acc += img.astype(np.float32)
    avg = np.clip(np.rint(acc / len(_TIERS)), 0, 255).astype(np.uint8)
    coarse = cv.resize(avg, (16, 17), interpolation=cv.INTER_AREA)
    return full, coarse, np.flatnonzero(border_mask)


_FULL_TEMPLATES, _COARSE_TEMPLATE, _BORDER_IDX = _build_badge_templates()


def _bench_with_ref(frame, gray, x, ref, dy=0):
    """兼容显式提供空地板底样（bench_bg）时的差分判格回退。"""
    ref_floor, ref_torso = ref
    by = int(dy)
    floor_bgr = cut(frame, x - 25, max(BAND[1], 646 + by), x + 25, min(BAND[3], 695 + by))
    torso_bgr = cut(frame, x - 16, max(BAND[1], 608 + by), x + 16, min(BAND[3], 652 + by))
    if floor_bgr.shape != ref_floor.shape or torso_bgr.shape != ref_torso.shape:
        return None
    fl_diff = cv.absdiff(floor_bgr, ref_floor).max(axis=2)
    to_diff = cv.absdiff(torso_bgr, ref_torso).max(axis=2)
    floor_gray = cut(gray, x - 25, max(BAND[1], 646 + by), x + 25, min(BAND[3], 695 + by))
    if int(np.count_nonzero((floor_gray >= 220) & (fl_diff >= 26))) >= 250:
        return -1
    fl_changed = float(np.count_nonzero(fl_diff >= 26)) / fl_diff.size
    to_changed = float(np.count_nonzero(to_diff >= 26)) / to_diff.size
    fl_mad = float(fl_diff.mean())
    to_mad = float(to_diff.mean())
    if fl_changed >= 0.24 and to_changed >= 0.26 and (fl_mad >= 16.0 or to_mad >= 18.0):
        return 1
    if (fl_changed <= 0.14 and to_changed <= 0.16 and fl_mad <= 12.0 and to_mad <= 13.0) or (
        to_changed <= 0.13 and fl_changed <= 0.34
    ):
        return 0
    return -1


def bench_uncertain(bench, watch_slots=None) -> bool:
    """判断关注的备战格中是否存在未认清（-1）；未传 watch_slots 时检查全部 10 格。"""
    if watch_slots is None:
        return -1 in bench
    n = len(bench)
    return any(bench[i - 1] == -1 for i in watch_slots if 1 <= i <= n)


class OccupancyDetector:
    """格位占有检测器抽象接口。后续接入轻量本地 ONNX 小模型时只需实现 detect()。"""

    name: str = "base"

    def detect(self, gray, *, frame=None, bench_bg=None, dx=0, gear_dx=None):
        raise NotImplementedError


class BadgeStructureDetector(OccupancyDetector):
    """基于 2D 阶位徽章完整结构（亮圆角框 + 深色内底 + 居中罗马数字 I~VI）的通用判格引擎。"""

    name: str = "badge_structure_v1"

    def __init__(
        self,
        *,
        accept_score: float = 0.56,
        uncertain_score: float = 0.48,
        max_moat: float = 75.0,
        min_glyph_contrast: float = 68.0,
        min_border_contrast: float = 28.0,
    ):
        self.accept_score = float(accept_score)
        self.uncertain_score = float(uncertain_score)
        self.max_moat = float(max_moat)
        self.min_glyph_contrast = float(min_glyph_contrast)
        self.min_border_contrast = float(min_border_contrast)

    def match_badge(self, roi_gray, roi_bgr=None):
        """在局部搜索窗内定位并验证 2D 阶位徽章，返回 (score, tier, moat, glyph_con, border_con)。"""
        if roi_gray.size == 0 or roi_gray.shape[0] < _BADGE_H or roi_gray.shape[1] < _BADGE_W:
            return 0.0, "", 255.0, 0.0, 0.0
        # 1) 极速初筛：真实 29×31 暗底徽章至少包含 ~550 个 <=85 的暗像素，无暗区直接跳过。
        if cv.countNonZero(cv.inRange(roi_gray, 0, 85)) < 200:
            return 0.0, "", 255.0, 0.0, 0.0
        # 2) 使用 HSV 明度通道 V=max(B,G,R)，使 IV 蓝/V 金/VI 橙红/III 翠绿边框均呈高对比亮框。
        if roi_bgr is not None and roi_bgr.ndim == 3 and roi_bgr.shape[:2] == roi_gray.shape:
            roi_v = cv.max(cv.max(roi_bgr[:, :, 0], roi_bgr[:, :, 1]), roi_bgr[:, :, 2])
        else:
            roi_v = roi_gray
        h, w = roi_v.shape
        small = cv.resize(roi_v, (w >> 1, h >> 1), interpolation=cv.INTER_AREA)
        if small.shape[0] < _COARSE_TEMPLATE.shape[0] or small.shape[1] < _COARSE_TEMPLATE.shape[1]:
            return 0.0, "", 255.0, 0.0, 0.0
        res_c = cv.matchTemplate(small, _COARSE_TEMPLATE, cv.TM_CCOEFF_NORMED)
        _, mx_c, _, loc_c = cv.minMaxLoc(res_c)
        if mx_c < 0.34:
            return float(mx_c), "", 255.0, 0.0, 0.0
        # 3) 仅在粗定位附近 7×7 像素内运行 6 阶全尺寸模板精匹配（uint8 AVX2 加速）。
        cx, cy = loc_c[0] << 1, loc_c[1] << 1
        x1 = max(0, cx - 3)
        y1 = max(0, cy - 3)
        x2 = min(w, x1 + _BADGE_W + 6)
        y2 = min(h, y1 + _BADGE_H + 6)
        if x2 - x1 < _BADGE_W:
            x1 = max(0, w - _BADGE_W)
            x2 = x1 + _BADGE_W
        if y2 - y1 < _BADGE_H:
            y1 = max(0, h - _BADGE_H)
            y2 = y1 + _BADGE_H
        win_v = roi_v[y1:y2, x1:x2]
        best_sc, best_tier, best_loc = -1.0, "", (0, 0)
        for tier, tmpl in _FULL_TEMPLATES.items():
            res = cv.matchTemplate(win_v, tmpl, cv.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv.minMaxLoc(res)
            if mx > best_sc:
                best_sc, best_tier, best_loc = float(mx), tier, loc
        if best_sc < self.uncertain_score:
            return best_sc, best_tier, 255.0, 0.0, 0.0
        fx, fy = x1 + best_loc[0], y1 + best_loc[1]
        sub_v = roi_v[fy:fy + _BADGE_H, fx:fx + _BADGE_W]
        sub_g = roi_gray[fy:fy + _BADGE_H, fx:fx + _BADGE_W]
        inner_g = sub_g[3:30, 3:28].ravel()
        moat = float(np.partition(inner_g, inner_g.size * 35 // 100)[inner_g.size * 35 // 100])
        glyph_v = sub_v[7:26, 6:25].ravel()
        glyph_hi = float(np.partition(glyph_v, glyph_v.size * 92 // 100)[glyph_v.size * 92 // 100])
        border_v = sub_v.ravel()[_BORDER_IDX]
        border_hi = float(np.partition(border_v, border_v.size * 55 // 100)[border_v.size * 55 // 100])
        return best_sc, best_tier, moat, glyph_hi - moat, border_hi - moat

    def classify_badge(self, roi_gray, roi_bgr=None) -> int:
        sc, _, moat, gcon, bcon = self.match_badge(roi_gray, roi_bgr)
        if (
            sc >= self.accept_score
            and moat <= self.max_moat
            and gcon >= self.min_glyph_contrast
            and bcon >= self.min_border_contrast
        ):
            return 1
        if (
            sc >= self.uncertain_score
            and moat <= self.max_moat - 5.0
            and gcon >= self.min_glyph_contrast + 4.0
            and bcon >= self.min_border_contrast
        ):
            return -1
        return 0

    def _safe_cut(self, arr, x1, y1, x2, y2):
        cx1 = max(BAND[0], int(x1))
        cx2 = min(BAND[2], int(x2))
        cy1 = max(BAND[1], int(y1))
        cy2 = min(BAND[3], int(y2))
        if cx2 <= cx1 or cy2 <= cy1:
            return arr[0:0, 0:0]
        return cut(arr, cx1, cy1, cx2, cy2)

    def _detect_bench(self, gray, *, frame=None, bench_bg=None, dx=0, dy=0):
        result = []
        by = int(dy)
        for idx, x in enumerate(bench_coords(dx)):
            roi_g = self._safe_cut(gray, x - 66, 542 + by, x - 4, 588 + by)
            roi_bgr = self._safe_cut(frame, x - 66, 542 + by, x - 4, 588 + by) if frame is not None else None
            badge = self.classify_badge(roi_g, roi_bgr)
            floor = self._safe_cut(gray, x - 25, 646 + by, x + 25, 695 + by)
            floor_std = cv.meanStdDev(floor)[1].item() if floor.size else 0.0
            if badge == 1:
                # 轻度校验脚下有实体反差（全部真实干员 floor_std>=32，平地空位仅防极端背景巧合）
                if floor_std >= 14.0 or (floor.size and cv.countNonZero(cv.Canny(floor, 50, 110)) >= 220):
                    result.append(1)
                    continue
            if frame is not None and bench_bg and idx in bench_bg:
                ref_val = _bench_with_ref(frame, gray, x, bench_bg[idx], dy=by)
                if ref_val is not None:
                    result.append(ref_val)
                    continue
            if floor.size and cv.countNonZero(cv.inRange(floor, 220, 255)) >= 250:
                # 精锐合成瞬间的强白/金光会冲淡肩标和脚下轮廓，判 -1 等闪光散去，绝不误判为空位。
                result.append(-1)
            elif badge == -1 and floor_std >= 14.0:
                result.append(-1)
            else:
                result.append(0)
        return tuple(result)

    def _detect_gear(self, gray, *, frame=None, dx=0, dy=0):
        result = []
        by = int(dy)
        gy1 = max(BAND[1], 442 + by)
        gy2 = max(gy1 + 36, 488 + by)
        for x in gear_coords(dx):
            roi_g = self._safe_cut(gray, x - 72, gy1, x - 6, gy2)
            roi_bgr = self._safe_cut(frame, x - 72, gy1, x - 6, gy2) if frame is not None else None
            result.append(self.classify_badge(roi_g, roi_bgr))
        return tuple(result)

    def detect(self, gray, *, frame=None, bench_bg=None, dx=0, gear_dx=None, dy=0):
        x1 = max(BAND[0], 270 + int(dx))
        x2 = min(BAND[2], 1298 + int(dx))
        by = int(dy)
        strip = cut(gray, x1, max(BAND[1], 709 + by), x2, min(BAND[3], 742 + by))
        variation = np.abs(np.diff(strip.mean(axis=1)))
        min_edge = 2.5 if bench_bg else 4.0
        if np.count_nonzero(variation > min_edge) < 3:
            return (-1,) * 10, (-1,) * 5
        gdx = int(dx) if gear_dx is None else int(gear_dx)
        return (
            self._detect_bench(gray, frame=frame, bench_bg=bench_bg, dx=dx, dy=by),
            self._detect_gear(gray, frame=frame, dx=gdx, dy=by),
        )


_DEFAULT_DETECTOR: OccupancyDetector = BadgeStructureDetector()


def get_default_detector() -> OccupancyDetector:
    return _DEFAULT_DETECTOR


def set_default_detector(detector: OccupancyDetector) -> OccupancyDetector:
    global _DEFAULT_DETECTOR
    if not isinstance(detector, OccupancyDetector) and not callable(getattr(detector, "detect", None)):
        raise TypeError("格位检测器必须实现 detect() 接口")
    _DEFAULT_DETECTOR = detector
    return _DEFAULT_DETECTOR
