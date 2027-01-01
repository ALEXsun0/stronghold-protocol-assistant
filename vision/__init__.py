"""商店、整备区和装备栏的只读识别。图像为 BGR，格号从 0 开始。"""
import re
from time import perf_counter
import cv2 as cv
import numpy as np

from contracts import Scene

from .cache import Templates
from . import probe
from .features import (bench_elite_hints, buttons, changed, choice_replaced, detail_has_e2_emblem,
                       full_refresh_landed, gear_changed, inspect_frame, is_confirm_patch,
                       is_zero, motion, price_changed, shop_disabled_buttons, slot_changed,
                       empty_shop, rising, money_changed, ui_scale_100_candidates)
from .geometry import (CARD, HEIGHT, WIDTH, active_viewport, aspect_hint, band, bench_y_offset,
                       cal_tag, compute_affine, cut, detect_active_viewport, detect_bench_dx,
                       detect_gear_dx, extract_bench_ref, free_offset, get_bench_slot_offsets,
                       get_shop_calibration, native, native_board, native_left, native_right,
                       native_shop, native_top, normalize, point, refresh_button, screen_part,
                       set_bench_slot_offsets, set_shop_calibration, shop_card_affine,
                       shop_name_dy, shop_right_affine, shop_toggle, upgrade_button,
                       viewport_affine)
from .occupancy import BadgeStructureDetector, OccupancyDetector, bench_uncertain, get_default_detector
from .recognition import _known_catalog, reader
from .prefetch import Prefetch

__all__ = ["Vision", "OccupancyDetector", "BadgeStructureDetector", "active_viewport",
           "aspect_hint", "band", "bench_y_offset", "compute_affine", "detect_active_viewport",
           "free_offset", "get_bench_slot_offsets", "get_shop_calibration", "native",
           "native_board", "native_right", "native_shop", "native_top", "point",
           "refresh_button", "set_bench_slot_offsets", "set_shop_calibration",
           "shop_card_affine", "shop_name_dy", "shop_right_affine", "shop_toggle",
           "upgrade_button", "viewport_affine"]

_ROMAN_LEVEL = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
_NO_STACK_BONDS = frozenset({"独行", "调和", "协防干员", "绝技"})


def _build_synergy_ring_kernels():
    k, y0, cy, r = 76, 75, 113.0, 25.0
    ky, kx = np.mgrid[0:k, 0:k]
    kdx = kx - k / 2.0
    kdy = ky - (cy - y0)
    kd = np.hypot(kdx, kdy)
    ring_m = (kd >= r - 2.0) & (kd <= r + 2.0)
    kux = np.where(ring_m, kdx / (kd + 1e-6), 0.0).astype(np.float32)
    kuy = np.where(ring_m, kdy / (kd + 1e-6), 0.0).astype(np.float32)
    return k, y0, ring_m.astype(np.float32), kux, kuy, float(ring_m.sum())


_SYN_RING = _build_synergy_ring_kernels()


def _detect_synergy_xs(full_image):
    """自动对齐顶部盟约圆环网格：兼容 8+ 个左对齐横滚、奇数个居中(1/3/5/7)与偶数个居中(2/4/6)。"""
    default_xs = [532.5 + idx * 94.5 for idx in range(7)]
    h, w = full_image.shape[:2]
    k, y0, ring_m, kux, kuy, ring_cnt = _SYN_RING
    x1, y1 = native_top((w, h), 470, y0)
    x2, y2 = native_top((w, h), 1200, y0 + k)
    if x2 <= x1 + 20 or y2 <= y1 + 10:
        return default_xs
    band = cv.resize(full_image[y1:y2, x1:x2, :3], (730, k), interpolation=cv.INTER_AREA)
    gray = cv.cvtColor(band, cv.COLOR_BGR2GRAY).astype(np.float32)
    if float(gray.std()) < 5.0:
        return default_xs
    gx = cv.Sobel(gray, cv.CV_32F, 1, 0, ksize=3)
    gy = cv.Sobel(gray, cv.CV_32F, 0, 1, ksize=3)
    r_signed = (cv.matchTemplate(gx, kux, cv.TM_CCORR)[0] + cv.matchTemplate(gy, kuy, cv.TM_CCORR)[0]) / ring_cnt
    r_mag = cv.matchTemplate(np.hypot(gx, gy), ring_m, cv.TM_CCORR)[0] / ring_cnt
    resp = np.abs(r_signed) * 0.6 + np.maximum(0.0, r_mag - float(np.median(r_mag))) * 0.4
    med = float(np.median(resp))
    peak = float(resp.max())
    if peak - med < 12.0:
        return default_xs
    thr = med + max(18.0, (peak - med) * 0.25)
    best_score, best_xs = -1.0, default_xs
    # 居中的实际锚点会随界面宽度漂移，按整排圆环找相位；横滚时最多可见七格。
    layouts = [(840 - (n - 1) * 94.5 / 2, n) for n in range(1, 8)] + [(532.5, 7)]
    for base, count in layouts:
        scores = []
        for shift in range(-18, 19):
            xs = [base + shift + idx * 94.5 for idx in range(count)]
            # 空位略扣分，防止 1/3/5 格被更长的同相网格吞掉。
            score = sum(max(0.0, float(resp[round(cx - 508)]) - thr)
                        for cx in xs) - count * (thr - med) * .15
            scores.append((score, shift))
        peak_score = max(scores)[0]
        if peak_score > max(0, best_score):
            # 粗环两边可能出现对称双峰，取近似并列的峰中心。
            offset = np.mean([shift for score, shift in scores if score >= peak_score * .97])
            best_xs = [base + float(offset) + idx * 94.5 for idx in range(count)]
            best_score = peak_score
    return best_xs if best_score > 0.0 else default_xs


def _stack_crop(crop, *, retry=False):
    """避开数字两侧的圆环亮边。只在宽框失败且字迹确实很窄时单独复读个位。"""
    if not crop.size:
        return crop
    h = crop.shape[0]
    core = cv.cvtColor(crop, cv.COLOR_BGR2GRAY)[round(h*.20):round(h*.80)]
    cols = np.flatnonzero((core > 165).sum(axis=0) >= max(2, round(h*.08)))
    if cols.size and np.max(core) >= 210:
        span = cols[-1] + 1 - cols[0]
        pad = round(h * .25)
        if span <= h*.60 and retry:
            single = _prep(crop[:, max(0, cols[0]-pad):cols[-1]+1+pad])
            return cv.resize(single, None, fx=.65, fy=1, interpolation=cv.INTER_AREA)
        if span > h*.60 and not retry:
            # 数字旁的圆弧偶被看作 1（20 → 201），完整保留亮字和留白。
            return _prep(crop[:, max(0, cols[0]-pad):cols[-1]+1+pad])
    return _prep(crop)


def _number(pair, limit, min_score=0.94):
    text, score = pair
    cleaned = str(text or "").strip().strip(".·•, ")
    if score >= min_score and 0 < len(cleaned) <= limit and cleaned.isascii() and cleaned.isdecimal():
        return int(cleaned)
    return None


def _choice_retry_crops(tight, wide):
    # 金色边框在灰度图中和 0 一样亮。绿减红后只保留青绿笔画，
    # 四周补白，避免单个数字占满识别框被当成字母或裁断；无真实青绿信号时跳过二值化防付费卡噪点被拉成 0。
    if tight.ndim == 3 and tight.shape[2] >= 3 and int(tight[:, :, 1].max()) >= 120:
        jade = cv.subtract(tight[:, :, 1], tight[:, :, 2])
        thr, mask = cv.threshold(jade, 0, 255, cv.THRESH_BINARY_INV | cv.THRESH_OTSU)
        if thr >= 25:
            pad = round(mask.shape[0] / 4)
            mask = cv.copyMakeBorder(mask, pad, pad, pad, pad, cv.BORDER_CONSTANT, value=255)
            yield cv.cvtColor(mask, cv.COLOR_GRAY2BGR)
    # 宽框灰度二值化会把付费卡的金边变成高分 0，宽框只读原色。
    yield wide


def _is_choice_zeros(frame, active, *, fast=True, image=None, origin=(0, 0), size=None, diag=None):
    """快慢扫描共用同一规则。只复读轮廓不确定的槽，任何明确的非零读数都否决整组。"""
    slots = [i for i in range(3, 6) if active[i]]
    if not slots:
        return False
    missed = [i for i in slots
              if not is_zero(cut(frame, CARD[i]+27, 747, CARD[i]+60, 781))
              and not is_zero(cut(frame, CARD[i]+22, 742, CARD[i]+65, 786))]
    if not missed:
        return True

    def fail(indices, reason):
        if diag is not None:
            diag["choice_fail_detail"] = reason
            diag["choice_failed_slots"] = [i+1 for i in indices]
        return False

    def crop(i, left, top, right, bottom):
        rect = CARD[i]+left, top, CARD[i]+right, bottom
        if image is not None and size is not None:
            return _prep(_native_rect(image, origin, size, *rect))
        return _prep(cut(frame, *rect))

    tight = {i: crop(i, 29, 751, 54, 777) for i in missed}
    empty = [i for i in missed if not tight[i].size]
    if empty:
        return fail(empty, "zero_unread")
    batch = list(tight.items())
    conflicts = set()
    for attempt in range(2):
        pairs = reader().batch([c for _, c in batch])
        confirmed = set()
        for (i, _), (text, score) in zip(batch, pairs):
            token = str(text or "").strip().strip(".·•, ")
            if any(d.isdigit() and d != "0" for d in token):
                if score >= .85:
                    return fail([i], "nonzero")
                conflicts.add(i)
            elif score >= .85 and token in ("0", "O", "o"):
                confirmed.add(i)
        if len(pairs) != len(batch):
            return fail(missed, "zero_unread")
        missed = [i for i in missed if i not in confirmed or i in conflicts]
        if not missed:
            return True
        if not attempt:
            batch = [(i, c) for i in missed for c in
                     _choice_retry_crops(tight[i], crop(i, 22, 742, 65, 786))]
    return fail(missed, "zero_unread")


def _read_card_prices(image, origin, size, wanted):
    """鲁棒读取命中目标卡的价格（0~9 单数字）：先走标准紧框，仅对漏读槽补跑宽框与金色/灰度二值化复读。"""
    prices = [None] * 6
    if not wanted:
        return prices
    r = reader()
    prim_crops = [_prep(_native_rect(image, origin, size, CARD[i] + 29, 751, CARD[i] + 54, 777)) for i in wanted]
    digits = r.batch(prim_crops)
    missed = []
    for idx_in_w, (slot, pair) in enumerate(zip(wanted, digits)):
        v = _number(pair, 1, min_score=0.90)
        if v is not None:
            prices[slot] = v
        else:
            missed.append((slot, prim_crops[idx_in_w]))
    if not missed:
        return prices
    # 仅对漏读槽补读：1) 宽框 2) 稍高框 3) 特宽框(应对 1080p/缩放偏位) 4) 对比度增强 5) 金色/灰度 Otsu 反色
    retry_crops = []
    retry_map = []
    for slot, up in missed:
        cx = CARD[slot]
        cands = [
            _prep(_native_rect(image, origin, size, cx + 18, 742, cx + 64, 786)),
            _prep(_native_rect(image, origin, size, cx + 22, 738, cx + 60, 774)),
            _prep(_native_rect(image, origin, size, cx + 14, 736, cx + 68, 790)),
        ]
        if up is not None and getattr(up, "size", 0) > 0:
            cands.append(cv.convertScaleAbs(up, alpha=1.28, beta=-18))
            if up.ndim == 3 and up.shape[2] >= 3:
                rg = np.maximum(up[:, :, 1], up[:, :, 2])
                _, bw_rg = cv.threshold(rg, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)
                cands.append(cv.cvtColor(255 - bw_rg, cv.COLOR_GRAY2BGR))
            gray = cv.cvtColor(up, cv.COLOR_BGR2GRAY) if up.ndim == 3 else up
            _, bw_g = cv.threshold(gray, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)
            cands.append(cv.cvtColor(255 - bw_g, cv.COLOR_GRAY2BGR))
        for c in cands:
            if c is not None and getattr(c, "size", 0) > 0:
                retry_crops.append(c)
                retry_map.append(slot)
    if retry_crops:
        for slot, pair in zip(retry_map, r.batch(retry_crops)):
            if prices[slot] is not None:
                continue
            v = _number(pair, 1, min_score=0.86)
            if v is not None:
                prices[slot] = v
            elif str(pair[0] or "").strip() in ("O", "o") and pair[1] >= 0.88:
                prices[slot] = 0
    return prices


def _detect_ui_scale_100(frame) -> bool:
    """仅在 90% 识别失败且画面存在按钮候选时，用 OCR 核实 100% UI 缩放上移位是否出现「冻结 / 刷新」文字。"""
    cands = ui_scale_100_candidates(frame)
    if not cands:
        return False
    pairs = reader().batch([_prep(c) for c in cands])
    return any(
        score >= 0.85 and ("冻结" in str(text or "") or "刷新" in str(text or ""))
        for text, score in pairs
    )


def _native_rect(image, origin, size, left, top, right, bottom, *, mapper=None):
    ox, oy = origin
    fn = mapper or native
    x1, y1 = fn(size, left, top)
    x2, y2 = fn(size, right, bottom)
    # 偏位框完全在局部截图左侧或上方时，负数切片终点会误取整片无关内容。
    return image[max(0, y1 - oy):max(0, y2 - oy), max(0, x1 - ox):max(0, x2 - ox), :3]


def _native_right_rect(image, origin, size, left, top, right, bottom):
    return _native_rect(image, origin, size, left, top, right, bottom, mapper=native_right)


def _native_top_rect(image, origin, size, left, top, right, bottom):
    return _native_rect(image, origin, size, left, top, right, bottom, mapper=native_top)


def _native_board_rect(image, origin, size, left, top, right, bottom):
    return _native_rect(image, origin, size, left, top, right, bottom, mapper=native_board)


def _native_left_rect(image, origin, size, left, top, right, bottom):
    return _native_rect(image, origin, size, left, top, right, bottom, mapper=native_left)


def _slot_y_band(skin="light", name_dy=0.0):
    """按皮肤与手动校位偏移返回卡名主识别纵带 (y1, y2)。
    默认深色终端皮肤（skin=='dark'）卡名偏下且上方带小行绿色英文副标题，主纵带取 943..975 避开英文行并包全中文底笔。
    """
    if abs(float(name_dy)) >= 0.5:
        dy = round(float(name_dy))
        return max(900, 933 + dy), min(1002, 965 + dy)
    if skin == "dark":
        return 943, 975
    return 933, 965


def _native_slot(image, origin, size, slot, y1=933, y2=965):
    x = CARD[slot]
    return _native_rect(image, origin, size, x - 50, y1, x + 72, y2)


def _prep(crop, target_h=46):
    """独立低分辨率放大辅助（不经过 reader() 属性查询，避免干扰单测 Mock）。"""
    if crop is None or not hasattr(crop, "shape") or crop.size == 0:
        return crop
    h = crop.shape[0]
    if 0 < h < target_h - 4:
        scale = float(target_h) / h
        return cv.resize(crop, None, fx=scale, fy=scale, interpolation=cv.INTER_CUBIC)
    return crop


def _is_upgrade_slot_batch(image, origin, size, slots):
    """检测 1~3 本右移至 1/2 号槽的「升级 / 已满级」按钮：兼容可露希尔(895..932)与默认罗德岛皮肤(914..952)双高度 + LEVEL 兜底。"""
    if not slots:
        return set()
    crops = []
    for i in slots:
        cx = CARD[i]
        crops.append(_prep(_native_rect(image, origin, size, cx - 46, 895, cx + 48, 932)))
        crops.append(_prep(_native_rect(image, origin, size, cx - 46, 914, cx + 48, 952)))
        crops.append(_prep(_native_rect(image, origin, size, cx - 42, 792, cx + 42, 868)))
    pairs = reader().batch(crops)
    found = set()
    for idx, slot in enumerate(slots):
        w1, s1 = pairs[idx * 3]
        w2, s2 = pairs[idx * 3 + 1]
        lv, slv = pairs[idx * 3 + 2]
        if (s1 >= 0.80 and ("升" in w1 or "满" in w1)) or (s2 >= 0.80 and ("升" in w2 or "满" in w2)):
            found.add(slot)
            continue
        clean_lv = str(lv or "").strip().upper().replace(" ", "")
        if slv >= 0.85 and ("LEVEL" in clean_lv or clean_lv in _ROMAN_LEVEL):
            found.add(slot)
    return found


def _right_readers(size):
    """先按右侧校位读，坐标确实不同才回到原生视口。只用于识别，不改点击位置。"""
    yield _native_right_rect
    if shop_right_affine(size) != viewport_affine(size):
        yield _native_board_rect


_MONEY_RECT = (1558, 746, 1612, 780)
_MONEY_WIDE = (1552, 738, 1624, 786)


def _money_key(image, origin, size):
    # 宽框包含全部复读区域。即使校偏的主框始终空白，原生余额变化也会使缓存失效。
    patches = [rect(image, origin, size, *_MONEY_WIDE) for rect in _right_readers(size)]
    return (size, origin, shop_right_affine(size), viewport_affine(size),
            tuple((patch.shape, patch.tobytes()) for patch in patches))


def _read_money(image, origin, size):
    for rect in _right_readers(size):
        val = _money_at(image, origin, size, rect)
        if val is not None:
            return val
    return None


def _money_at(image, origin, size, rect):
    r = reader()
    patch = rect(image, origin, size, *_MONEY_RECT)
    if not patch.size:
        return None
    up = _prep(patch)
    raw = r.batch([up])[0]
    val = _number(raw, 4, min_score=0.92)
    if val is not None:
        return val
    if raw[0] in ("O", "o") and raw[1] >= 0.85:
        return 0
    # 复读候选：1) 金色通道(max(R,G)) Otsu 反色（不抹掉默认皮肤偏暗金字） 2) 稍宽框 3) 右移避开菱形金币图标框 4) 常规灰度二值化
    cands = []
    if up.ndim == 3 and up.shape[2] >= 3:
        rg = np.maximum(up[:, :, 1], up[:, :, 2])
        _, bw_rg = cv.threshold(rg, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)
        cands.append(cv.cvtColor(255 - bw_rg, cv.COLOR_GRAY2BGR))
    gray = cv.cvtColor(up, cv.COLOR_BGR2GRAY) if up.ndim == 3 else up
    if float(cv.mean(gray)[0]) > 130.0:
        _, bw_g = cv.threshold(gray, 115, 255, cv.THRESH_BINARY)
        inv_g = bw_g
    else:
        _, bw_g = cv.threshold(gray, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)
        inv_g = 255 - bw_g
    cands.append(cv.cvtColor(inv_g, cv.COLOR_GRAY2BGR))
    wide_p = rect(image, origin, size, *_MONEY_WIDE)
    if wide_p.size > 0:
        cands.append(_prep(wide_p))
    right_p = rect(image, origin, size, 1564, 744, 1620, 782)
    if right_p.size > 0:
        cands.append(_prep(right_p))
    retries = r.batch(cands)
    for pair in retries:
        v = _number(pair, 4, min_score=0.90)
        if v is not None:
            return v
        if pair[0] in ("O", "o") and pair[1] >= 0.85:
            return 0
    if raw[0] in ("0", "O", "o") and raw[1] >= 0.55 and any(
        p[0] in ("0", "O", "o") and p[1] >= 0.40 for p in retries
    ):
        return 0
    return None


class Vision:
    motion = staticmethod(motion)
    money_changed = staticmethod(money_changed)
    slot_changed = staticmethod(slot_changed)
    price_changed = staticmethod(price_changed)
    empty_shop = staticmethod(empty_shop)
    rising = staticmethod(rising)
    changed = staticmethod(changed)
    full_refresh_landed = staticmethod(full_refresh_landed)
    choice_replaced = staticmethod(choice_replaced)
    gear_changed = staticmethod(gear_changed)

    def __init__(self, cache_dir=None, *, detector=None):
        self.templates=Templates(cache_dir)
        self.prefetch=Prefetch()
        self._last_money=None
        self._last_choice_names = None
        # 每格独立的本局地图空地板底样与水平木板偏移（只驻留本局内存，跨地图自动对齐，可手动锁定）
        self.bench_bg={}
        self.bench_dx=0
        self.gear_dx=0
        self.manual_dx=False
        self._dx_synced=False
        self._upgrade_slot=None
        self.last_diag={}
        self.detector=detector if detector is not None else get_default_detector()

    def set_detector(self, detector):
        """热替换格位占有检测引擎（默认 2D 徽章结构引擎，未来可无缝接入轻量本地小模型）。"""
        if not callable(getattr(detector, "detect", None)):
            raise TypeError("格位检测器必须实现 detect() 接口")
        self.detector = detector
        return detector

    @staticmethod
    def _can_sync_dx(frame, dy=0):
        """仅在底板未被遮挡且未弹出「确认购买/左侧详情暗幕」的干净画面上才允许刷新地图水平偏移 dx。"""
        gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
        by = int(dy)
        strip = cut(gray, 270, max(440, 709 + by), 1210, min(1004, 742 + by))
        if strip.size == 0 or np.count_nonzero(np.abs(np.diff(strip.mean(axis=1))) > 4.0) < 3:
            return False
        # 左侧详情的生命条比蓝门边框密得多，且在“收起”按钮仍可见时就已出现。
        b, g, r = cv.split(cut(frame, 437, 463, 548, 499))
        blue = (b >= 190) & (g >= 140) & (cv.subtract(b, r) >= 80)
        if np.count_nonzero(blue.sum(axis=1) >= 60) >= 16:
            return False
        for x in CARD:
            if is_confirm_patch(cut(frame, x - 60, 928, x + 80, 968)):
                return False
        return True

    def _sync_bench_dx(self, frame, dy=0):
        if self.manual_dx:
            return self.bench_dx
        dx = detect_bench_dx(frame, dy=dy)
        if abs(dx - self.bench_dx) > 12:
            self.bench_bg.clear()
        self.bench_dx = dx
        self.gear_dx = detect_gear_dx(frame, dx)
        self._dx_synced = True
        return dx

    def dx_state(self):
        return {
            "manual": bool(self.manual_dx),
            "bench_dx": int(self.bench_dx),
            "gear_dx": int(self.gear_dx),
        }

    def set_manual_dx(self, bench_dx, gear_dx=None):
        """手动锁定本局备战席与装备栏水平偏移（锁定期间自动量距不会覆盖）。"""
        bdx = max(-140, min(140, int(round(float(bench_dx)))))
        gdx = bdx if gear_dx is None else max(-480, min(220, int(round(float(gear_dx)))))
        if abs(bdx - self.bench_dx) > 6:
            self.bench_bg.clear()
        self.bench_dx = bdx
        self.gear_dx = gdx
        self.manual_dx = True
        self._dx_synced = True
        return self.dx_state()

    def clear_manual_dx(self):
        """解除手动锁定，恢复全自动跨地图偏移与镜像识别。"""
        self.manual_dx = False
        self._dx_synced = False
        self.bench_dx = 0
        self.gear_dx = 0
        self.bench_bg.clear()
        return self.dx_state()

    def learn_bench_empty(self, image, slots, *, origin=(0, 0), size=None):
        """将当前画面中指定空位（1..10）的地板与躯干背景记为本局参考底样，并同步对齐当前地图木板水平偏移。"""
        size = tuple(size) if size is not None else image.shape[1::-1]
        frame = normalize(image, origin, size)
        bdy = bench_y_offset(size)
        dx = self._sync_bench_dx(frame, dy=bdy)
        learned = []
        for slot in slots:
            idx = int(slot) - 1
            if 0 <= idx < 10:
                self.bench_bg[idx] = extract_bench_ref(frame, idx, dx=dx, dy=bdy)
                learned.append(int(slot))
        return sorted(set(learned))

    def clear_bench_bg(self, *, keep_manual=True):
        self.bench_bg.clear()
        if not (keep_manual and self.manual_dx):
            self.bench_dx = 0
            self.gear_dx = 0
            self.manual_dx = False
            self._dx_synced = False

    def bench_bg_slots(self):
        return sorted(idx + 1 for idx in self.bench_bg)

    def warmup(self):
        self.prefetch.warmup()

    def remember(self, name, crop):
        self.templates.remember(name,crop)

    def learn_gear(self, scene, slot, name="盟约之币"):
        sig = getattr(scene, "signature", None)
        patches = getattr(sig, "gear_patches", ()) if sig is not None else ()
        badges = getattr(sig, "gear_badges", ()) if sig is not None else ()
        if not (0 <= slot < len(patches)) or scene.gear[slot] != 1:
            return False
        badge = badges[slot] if slot < len(badges) else None
        return self.templates.learn_gear(patches[slot], name, badge=badge)

    def coin_points(self, image):
        return self.templates.coins(image)

    def read_slot(self, full_image, slot):
        return reader().read_slot(full_image,slot)

    def read_price(self, full_image, slot):
        size = full_image.shape[1::-1]
        return _read_card_prices(full_image, (0, 0), size, [slot])[slot]

    def detail(self, full_image):
        return reader().detail(full_image)

    def detail_is_elite(self, full_image):
        """结合「精英 2 双翼徽标 + 等级 ≥ 20」精准判定精锐：排除低阶普通（精英 1 LV55）与高阶普通（精英 2 LV1）。"""
        emblem = detail_has_e2_emblem(full_image)
        if emblem is not True:
            return emblem
        size = full_image.shape[1::-1]
        lv_crop = _prep(_native_left_rect(full_image, (0, 0), size, 132, 318, 196, 362), 68)
        if lv_crop.size == 0:
            return None
        wide = _prep(_native_left_rect(full_image, (0, 0), size, 132, 318, 204, 362), 68)
        gray = cv.cvtColor(lv_crop, cv.COLOR_BGR2GRAY)
        ink = cv.threshold(gray, 200, 255, cv.THRESH_BINARY_INV)[1]
        # 右侧留白与白字反色分开复核，不把夹杂字符的数字拼成等级。
        normal = elite = 0.0
        for text, score in reader().batch([lv_crop, wide, cv.cvtColor(ink, cv.COLOR_GRAY2BGR)]):
            match = re.fullmatch(r"(?:LV\.?\s*)?([1-9][0-9]?)", str(text).strip(), re.I)
            if match:
                level = int(match[1])
                if level == 1:
                    normal = max(normal, score)
                elif 20 <= level <= 90:
                    elite = max(elite, score)
        if elite >= .65 and normal >= .65:
            return None
        if elite >= .85:
            return True
        # LV 1 的笔画仅占左侧约四分之一。右边仍有明显白字时不能按普通放行。
        if normal >= .65 and np.mean(ink[:, ink.shape[1] // 3:] == 0) < .03:
            if normal >= .85:
                return False
            # 缩放后的细“1”容易断笔。仅有弱 1 且没有高等级读数时，
            # 保留完整右侧，检查较暗笔画，再以更高置信度复核。
            if not elite:
                retry = cv.threshold(gray, 180, 255, cv.THRESH_BINARY_INV)[1]
                split = retry.shape[1] // 3
                if np.any(retry[:, :split] == 0) and np.mean(retry[:, split:] == 0) < .03:
                    text, score = reader().batch([cv.cvtColor(retry, cv.COLOR_GRAY2BGR)])[0]
                    if score >= .95 and re.fullmatch(r"(?:LV\.?\s*)?1", str(text).strip(), re.I):
                        return False
        return None

    def elite_hints(self, image, *, origin=(0, 0), size=None):
        size = tuple(size) if size is not None else image.shape[1::-1]
        frame = normalize(image, origin, size)
        bdy = bench_y_offset(size)
        dx = self._sync_bench_dx(frame, dy=bdy)
        return bench_elite_hints(frame, dx=dx, dy=bdy)

    def shop_collapsed(self, full_image, *, origin=(0, 0), size=None):
        # 兼容可露希尔（左对齐“展开▾”）与乌萨斯/终端（右对齐“◀展开”）。
        size = size or full_image.shape[1::-1]
        for rect in _right_readers(size):
            for box in ((1515, 915, 1615, 955), (1515, 918, 1588, 952)):
                crop = rect(full_image, origin, size, *box)
                if not crop.size:
                    continue
                word, score = reader().batch([_prep(crop)])[0]
                if score >= .85 and word:
                    # 明确的“收起”不能被另一处文字覆盖。
                    if "收起" in word:
                        return False
                    if "展开" in word:
                        return True
                    break
        return False

    def shop_tier(self, full_image):
        """读取商店本数（1..6）和当前升级费用（兼容 4~6 本最左侧与 1~3 本右移的升级按钮，以及可露希尔/默认罗德岛双高度）。"""
        size = full_image.shape[1::-1]
        for cx in (242, 432, 622):
            lvl_c1 = _prep(_native_rect(full_image, (0, 0), size, cx - 27, 822, cx + 28, 860))
            lvl_c2 = _prep(_native_rect(full_image, (0, 0), size, cx - 37, 815, cx + 40, 862))
            cost_c = _prep(_native_rect(full_image, (0, 0), size, cx - 24, 745, cx + 24, 782))
            word_c1 = _prep(_native_rect(full_image, (0, 0), size, cx - 46, 895, cx + 48, 932))
            res = reader().batch([lvl_c1, lvl_c2, cost_c, word_c1])
            level = None
            for txt, sc in (res[0], res[1]):
                clean = txt.strip().upper().replace("1", "I")
                if clean in _ROMAN_LEVEL and sc >= 0.82:
                    level = _ROMAN_LEVEL[clean]
                    break
            wtxt, wsc = res[3]
            word_hit_max = wsc >= 0.82 and ("满" in wtxt or "MAX" in wtxt.upper())
            word_hit_up = wsc >= 0.82 and "升" in wtxt
            if level is None and not word_hit_max and not word_hit_up:
                word_c2 = _prep(_native_rect(full_image, (0, 0), size, cx - 46, 914, cx + 48, 952))
                wtxt2, wsc2 = reader().batch([word_c2])[0]
                word_hit_max = wsc2 >= 0.82 and ("满" in wtxt2 or "MAX" in wtxt2.upper())
                word_hit_up = wsc2 >= 0.82 and "升" in wtxt2
            if level is None and word_hit_max:
                level = 6
            if level is None and not word_hit_up:
                continue
            cost = None
            if level is None or level < 6:
                c_txt, c_sc = res[2]
                if c_sc >= 0.90 and 0 < len(c_txt) <= 2 and c_txt.isascii() and c_txt.isdecimal():
                    cost = int(c_txt)
            if level is not None or cost is not None:
                return level, cost
        return None, None

    def synergies(self, full_image, valid_bonds=None):
        """读取画面顶部可见盟约条的当前层数（自动适配 ≤7 个居中与 8+ 个左对齐横滚，横滚被挤出画面者不强猜）。"""
        size = full_image.shape[1::-1]
        xs = _detect_synergy_xs(full_image)
        num_crops = []
        name_crops = []
        for cx in xs:
            cx_i = round(cx)
            num_crops.append(_stack_crop(_native_top_rect(full_image, (0, 0), size, cx_i - 28, 123, cx_i + 28, 146)))
            name_crops.append(_native_top_rect(full_image, (0, 0), size, cx_i - 40, 143, cx_i + 40, 169))
        r = reader()
        pairs = r.batch(num_crops + name_crops)
        n = len(xs)
        nums, names = pairs[:n], pairs[n:]
        allowed = set(valid_bonds) if valid_bonds else None

        def _parse_stack(nt, ns):
            ct = nt.strip()
            if ns >= 0.85 and ct in ("O", "o"):
                return 0
            if ns >= 0.88 and 0 < len(ct) <= 4 and ct.isascii() and ct.isdecimal():
                return int(ct)
            return None

        found = {}
        retry_idx = []
        for idx, ((nt, ns), (bt, bs)) in enumerate(zip(nums, names)):
            # 顶部盟约名左侧偶被高台/地面干员阶位标（I/II/III/IV/V/VI）压到，剥离首尾 ASCII 杂字防止“V远见”漏识。
            bname = re.sub(r"^[A-Za-z0-9\s]+|[A-Za-z0-9\s]+$", "", bt.strip())
            if not bname or bs < 0.85 or bname in _NO_STACK_BONDS:
                continue
            if allowed is not None and bname not in allowed:
                continue
            val = _parse_stack(nt, ns)
            if val is not None:
                found[bname] = val
            else:
                retry_idx.append((idx, bname))
        if retry_idx:
            # 复读仍保留整串数字，避免把 265 裁成 65。
            retry = [_stack_crop(_native_top_rect(full_image, (0, 0), size,
                                                   round(xs[idx]) - 30, 123, round(xs[idx]) + 30, 146), retry=True)
                     for idx, _ in retry_idx]
            for (_, bname), (nt2, ns2) in zip(retry_idx, r.batch(retry)):
                val2 = _parse_stack(nt2, ns2)
                if val2 is not None:
                    found[bname] = val2
        return found

    @staticmethod
    def _is_free_word(word, score):
        if score < 0.90:
            return False
        cleaned = str(word or "").strip().upper().replace(" ", "").strip("()[]【】<>|·•.,;:'\"")
        if cleaned == "FREE":
            return True
        # 兼容不同皮肤/分辨率下将右侧「x1 / ×1 / x2」一并裁入 FREE 框的情况（仍严格拒判无乘号的 FREE1 / FRE）
        return bool(re.fullmatch(r"FREE[X×*]\d{1,2}", cleaned))

    @staticmethod
    def _is_free_capsule_word(word, score):
        """宽胶囊兜底匹配：兼容 FREE x1/x2、左侧 F 轻裁成 REE x1 以及右侧独立 x1/x2 次数标（严格拒判 FREE1 / FRE）。"""
        if Vision._is_free_word(word, score):
            return True
        cleaned = str(word or "").strip().upper().replace(" ", "").strip("()[]【】<>|·•.,;:'\"")
        if not cleaned:
            return False
        if score >= 0.84 and re.fullmatch(r"F?REE[X×*]\d{1,2}", cleaned):
            return True
        if score >= 0.88 and re.fullmatch(r"[X×]\d{1,2}", cleaned):
            return True
        return False

    def _free(self, frame, size, fast, skin="light", raw_image=None, origin=(0, 0), cal_sig=""):
        # 优先看标准紧框（模板 0.1ms 极速匹配）；若因皮肤/缩放/16:10 偏移导致紧框未命中，
        # 不再提前短路，继续对扩大后的完整「FREE x1/x2」胶囊框做模板与 OCR 兜底复读。
        # 模板键严格绑定校位指纹 cal_sig，且宽框模板与 OCR 严格同源（均已应用 free_offset），彻底杜绝假 FREE！
        patch = cut(frame, 1536, 632, 1595, 655)
        bg_bgr = np.median(patch.reshape(-1, 3), axis=0).astype(np.int16)
        dist = np.abs(patch.astype(np.int16) - bg_bgr).max(axis=2)
        strokes = int(np.count_nonzero(dist >= 44))
        tight_ok = 45 <= strokes <= 1100
        gray = cv.cvtColor(patch, cv.COLOR_BGR2GRAY)
        suffix = f"-{skin}" if skin and skin != "light" else ""
        ct = f"-{cal_sig}" if cal_sig else ""
        key = f"free-{size[0]}x{size[1]}{suffix}{ct}"
        if tight_ok:
            template = self.templates.get(key)
            if template is not None and template.shape == gray.shape:
                # 完整扫描(fast=False，刷新前实检)仅放行逐像素完全一致的静态原帧；
                # 任何哪怕低对比度文字变化都强制重跑 OCR 核实 FREE 仍在场，彻底封死假 FREE 刷新（P0-06）！
                if np.array_equal(gray, template):
                    return 1.0
                if fast:
                    score = float(cv.matchTemplate(gray, template, cv.TM_CCOEFF_NORMED)[0, 0])
                    diff = cv.absdiff(gray, template)
                    if score >= 0.90 and float(diff.mean()) <= 4.0 and int(np.count_nonzero(diff >= 18)) <= 10 and int(diff.max()) <= 24:
                        return score
        # 宽胶囊快速模板通道（frame 已在 normalize() 中对 1518..1642, 620..664 同步应用 free_offset，与 OCR 完全同源）
        # fast=False 仅放行逐像素 0 差原帧，任何像素变化均走实时 OCR 复核；fast=True 叠加严格像素差硬门禁！
        wide_frame = cut(frame, 1518, 622, 1642, 662)
        wide_gray = cv.cvtColor(wide_frame, cv.COLOR_BGR2GRAY) if wide_frame.size > 0 else None
        wide_key = f"free-wide-{size[0]}x{size[1]}{suffix}{ct}"
        if wide_gray is not None:
            w_tmpl = self.templates.get(wide_key) if self.templates.path is not None else self.templates.data.get(wide_key)
            if w_tmpl is not None and w_tmpl.shape == wide_gray.shape:
                if np.array_equal(wide_gray, w_tmpl):
                    return 1.0
                if fast:
                    w_bg = np.median(wide_frame.reshape(-1, 3), axis=0).astype(np.int16)
                    w_strokes = int(np.count_nonzero(np.abs(wide_frame.astype(np.int16) - w_bg).max(axis=2) >= 44))
                    if 45 <= w_strokes <= 2600:
                        w_score = float(cv.matchTemplate(wide_gray, w_tmpl, cv.TM_CCOEFF_NORMED)[0, 0])
                        w_diff = cv.absdiff(wide_gray, w_tmpl)
                        if (
                            w_score >= 0.95
                            and float(w_diff.mean()) <= 3.0
                            and int(np.count_nonzero(w_diff >= 12)) <= 8
                            and int(w_diff.max()) <= 18
                        ):
                            return w_score
        if fast:
            return 0.0
        if tight_ok:
            word, score = reader().batch([patch])[0]
            if self._is_free_word(word, score):
                self.templates.store(key, gray)
                return score
        # 宽框兜底（即使紧框笔画漏裁也照常执行！覆盖完整「FREE x1 / x2」胶囊及右侧独立「x1 / x2」次数标）
        cands = []
        if tight_ok:
            cands.append((_prep(patch), False))
        fdx, fdy = free_offset(size)
        if raw_image is not None:
            wide_raw = _native_right_rect(raw_image, origin, size, 1518 + fdx, 620 + fdy, 1642 + fdx, 664 + fdy)
            xbadge_raw = _native_right_rect(raw_image, origin, size, 1574 + fdx, 624 + fdy, 1642 + fdx, 660 + fdy)
        else:
            wide_raw = wide_frame
            xbadge_raw = cut(frame, 1574, 624, 1642, 660)
        if wide_raw is not None and wide_raw.size > 0:
            w_bg2 = np.median(wide_raw.reshape(-1, 3), axis=0).astype(np.int16)
            w_st2 = int(np.count_nonzero(np.abs(wide_raw.astype(np.int16) - w_bg2).max(axis=2) >= 40))
            if w_st2 >= 40:
                wide_up = _prep(wide_raw)
                cands.append((wide_up, True))
                cands.append((cv.convertScaleAbs(wide_up, alpha=1.22, beta=-14), True))
                if xbadge_raw is not None and xbadge_raw.size > 0:
                    cands.append((_prep(xbadge_raw), True))
        if cands:
            pairs = reader().batch([c for c, _ in cands])
            for (_, allow_cap), (w2, s2) in zip(cands, pairs):
                matched = self._is_free_capsule_word(w2, s2) if allow_cap else self._is_free_word(w2, s2)
                if matched:
                    if wide_gray is not None:
                        self.templates.store(wide_key, wide_gray)
                    elif tight_ok:
                        self.templates.store(key, gray)
                    return max(0.92, s2)
        return 0.0

    def scan(self, image, *, origin=(0,0), size=None, targets=(), fast=False, balance=False, watch_slots=None, skip_free_check=False):
        size=tuple(size) if size is not None else image.shape[1::-1]
        frame=normalize(image,origin,size)
        vp = active_viewport(size)
        bdy = bench_y_offset(size)
        ndy = shop_name_dy(size)
        enabled,gray_pair=buttons(frame)
        shop_disabled=(not enabled and not gray_pair and shop_disabled_buttons(frame))
        cand_dx, cand_gdx, syncing = self.bench_dx, self.gear_dx, False
        if (enabled or gray_pair or shop_disabled) and not self.manual_dx:
            if (not fast or not self._dx_synced) and self._can_sync_dx(frame, dy=bdy):
                cand_dx = detect_bench_dx(frame, dy=bdy)
                cand_gdx = detect_gear_dx(frame, cand_dx)
                # 仅首次定位或确实要换坐标时读“展开”，包括镜像图约 304px 的跳变。
                # 三选一首次出现也需要临时定位，但不写回商店坐标。
                syncing = not gray_pair and (not self._dx_synced or
                                             (cand_dx, cand_gdx) != (self.bench_dx, self.gear_dx))
                if syncing and self.shop_collapsed(image, origin=origin, size=size):
                    cand_dx, cand_gdx, syncing = self.bench_dx, self.gear_dx, False
        cal = get_shop_calibration()
        cal_active = cal is not None and (
            int(cal.get("w", 0)) == int(size[0])
            and int(cal.get("h", 0)) == int(size[1])
        )
        ctag = cal_tag(size) if cal_active else ""
        sig,aligned,bench,gear=inspect_frame(
            frame,
            bench_bg=self.bench_bg if self.bench_bg else None,
            bench_dx=cand_dx,
            gear_dx=cand_gdx,
            bench_dy=bdy,
            name_dy=ndy,
            detector=self.detector,
            watch_slots=watch_slots,
            calibrated=cal_active,
        )
        name_y1, name_y2 = _slot_y_band(sig.skin, ndy)
        diag = {
            "client_size": [int(size[0]), int(size[1])],
            "viewport": [int(v) for v in vp],
            "ratio": round(size[0] / size[1], 3) if size[1] else 0.0,
            "buttons_enabled": bool(enabled),
            "buttons_gray": bool(gray_pair),
            "buttons_shop_disabled": bool(shop_disabled),
            "free_raw": False,
            "active": list(sig.active),
            "at_base": list(sig.at_base),
            "skin": sig.skin,
            "name_y_band": [int(name_y1), int(name_y2)],
            "bench_dy": int(bdy),
            "unread_slots": [],
            "ui_scale_suspected_100": False,
            "fail_reason": "",
        }
        scene=Scene(signature=sig,aligned=aligned,bench=bench,gear=gear,enabled=enabled)
        try:
            return self._scan_finalize(
                scene, sig, frame, image, origin, size, enabled, gray_pair, shop_disabled,
                syncing, aligned, bench, gear, cand_dx, cand_gdx, cal_active, ctag,
                ndy, name_y1, name_y2, targets, fast, balance, watch_slots, skip_free_check, diag,
            )
        finally:
            # 原子替换整个诊断字典，避免 HTTP 排障线程并发读取时碰到字典原地变更。
            self.last_diag = diag

    def _scan_finalize(
        self, scene, sig, frame, image, origin, size, enabled, gray_pair, shop_disabled,
        syncing, aligned, bench, gear, cand_dx, cand_gdx, cal_active, ctag,
        ndy, name_y1, name_y2, targets, fast, balance, watch_slots, skip_free_check, diag,
    ):
        if enabled or shop_disabled:
            if shop_disabled and any(sig.active) and all(
                is_zero(cut(frame, CARD[i] + 27, 747, CARD[i] + 60, 781))
                for i, act in enumerate(sig.active) if act
            ):
                scene.aligned=False
                return scene
            scene.kind="shop"
            # _can_sync_dx 已排除确认层与详情。任何一槽还在移动，都不能写入下帧要用的坐标。
            if syncing and aligned and all(sig.at_base) and bench.count(-1) <= 1:
                if abs(cand_dx - self.bench_dx) > 12:
                    self.bench_bg.clear()
                self.bench_dx = cand_dx
                self.gear_dx = cand_gdx
                self._dx_synced = True
            # 跳过检测不等于确认免费。独立预览、盘点默认仍读真实标记。
            scene.free = 0.0
            if enabled and not skip_free_check:
                started = perf_counter()
                scene.free = self._free(frame, size, fast, skin=sig.skin, raw_image=image, origin=origin, cal_sig=ctag)
                diag["free_ms"] = (perf_counter() - started) * 1000
            elif enabled:
                diag["free_skipped"] = True
            diag["free_raw"] = bool(scene.free >= 0.90)
            if sig.gear_patches:
                eq = list(self.templates.match_gear(sig.gear_patches, gear, name="盟约之币", badges=sig.gear_badges))
                for gname in ("信标", "拟态物质"):
                    if any(f == 1 and not n for f, n in zip(gear, eq)):
                        g_eq = self.templates.match_gear(sig.gear_patches, gear, name=gname, badges=sig.gear_badges)
                        for idx in range(5):
                            if not eq[idx] and g_eq[idx]:
                                eq[idx] = g_eq[idx]
                scene.equipment = tuple(eq)
        elif gray_pair:
            upgrade_slots = [i for i in (0, 1) if sig.active[i]]
            if (sig.active[2] or len(upgrade_slots) > 1
                    or sig.active[3:] not in ((True, True, True), (False, True, True))):
                lit = "、".join(str(i+1) for i, active in enumerate(sig.active) if active) or "无"
                diag["choice_fail_detail"] = "layout"
                diag["fail_reason"] = (
                    f"已看到灰色冻结和刷新键，但卡槽分布不符合三选一或二选一（亮起槽位：{lit}）。"
                    "请检查游戏 UI 缩放是否为 90%，以及卡槽是否被浮窗遮挡。"
                )
            elif not _is_choice_zeros(frame, sig.active, fast=fast, image=image, origin=origin,
                                      size=size, diag=diag):
                slots = "、".join(map(str, diag["choice_failed_slots"]))
                why = "读到非零费用" if diag["choice_fail_detail"] == "nonzero" else "0 费标未读清"
                diag["fail_reason"] = f"已看到灰色冻结和刷新键，三选一第 {slots} 槽{why}，已暂停选卡。"
            elif upgrade_slots:
                u = upgrade_slots[0]
                # 不凭旧槽号或画面明暗猜升级钮，两种扫描都要求当前帧有证据。
                if u not in _is_upgrade_slot_batch(image, origin, size, upgrade_slots):
                    diag["choice_fail_detail"] = "upgrade"
                    diag["choice_failed_slots"] = [u+1]
                    diag["fail_reason"] = f"已看到灰色冻结和刷新键，无法确认左侧第 {u+1} 槽是升级按钮，已暂停选卡。"
                else:
                    self._upgrade_slot = u
                    sig.active = (False, False, False, *sig.active[3:])
                    sig.at_base = (True, True, True, *sig.at_base[3:])
                    scene.aligned = any(sig.active) and all(sig.at_base) and not bench_uncertain(scene.bench, watch_slots)
            if diag["fail_reason"]:
                scene.aligned = False
                return scene
            scene.kind = "choice"
            scene.prices = tuple(0 if v else None for v in sig.active)
        else:
            scene.aligned=False
            if not fast and not cal_active and _detect_ui_scale_100(frame):
                diag["ui_scale_suspected_100"] = True
                diag["fail_reason"] = (
                    f"检测到游戏内 UI 缩放疑似为 100%（冻结 / 刷新按钮整体上移放大，当前窗口 {size[0]}×{size[1]}）："
                    "请打开游戏「设置 → 画面 → UI 缩放」调为 90% 后再试；若不便改动，也可点「商店校位」手动对齐。"
                )
            else:
                diag["fail_reason"] = (
                    f"未检测到游戏内「冻结 / 刷新」按钮（当前窗口 {size[0]}×{size[1]}）："
                    "请先确认①游戏内设置→画面→UI 缩放已调为 90%；②官方 PC 端已展开备战商店且未被华硕桌宠等浮窗遮挡；"
                    "③若使用非 16:9 或自定义分辨率，请点「商店校位」对齐绿框。"
                )
            return scene

        active=[i for i,v in enumerate(sig.active) if v]
        if gray_pair:
            # 三选一必须读完整名，不能使用滑动中的目标模板代替姓名。
            cards, cached = [""] * 6, False
        else:
            self._last_choice_names = None
            cards,cached=self.templates.match(sig,size,targets,fast,cal_tag=ctag)
        confirm=[i for i in active if is_confirm_patch(cut(frame,CARD[i]-60,max(890,928+round(ndy)),CARD[i]+80,min(1004,968+round(ndy))))]
        for i in confirm:
            cards[i]="确认购买"
        early=None
        choice_key = None
        if gray_pair and scene.aligned and not confirm:
            # 同一帧反复核验时仅复用逐像素一致的卡名，价格、灰键、格位始终重验。
            choice_key = (size, ctag, sig.skin, sig.active, tuple(
                _native_slot(image, origin, size, i, 933, 979).tobytes() for i in active))
            if self._last_choice_names and self._last_choice_names[0] == choice_key:
                cards = list(self._last_choice_names[1])
                cached = True
        if targets and not cached and scene.kind=="shop" and len(active)==6 and not confirm:
            if fast and rising(scene):
                self.prefetch.submit(frame,sig.offsets)
            if scene.aligned:
                early=self.prefetch.peek(sig)
        # 冷启动时免费选卡没有模板，必须补读卡名。普通商店仍走快速路径。
        if fast and scene.kind == "shop":
            if (not scene.aligned
                    and self._upgrade_slot in (0, 1)
                    and sig.active[self._upgrade_slot]
                    and not sig.at_base[self._upgrade_slot]):
                u = self._upgrade_slot
                sig.active = tuple(False if idx <= u else v for idx, v in enumerate(sig.active))
                sig.at_base = tuple(True if idx <= u else v for idx, v in enumerate(sig.at_base))
                scene.aligned = any(sig.active) and all(sig.at_base) and not bench_uncertain(scene.bench, watch_slots)
            scene.cards=tuple(early or cards)
            if self._upgrade_slot in (0, 1) and scene.cards[self._upgrade_slot]:
                self._upgrade_slot = None
            return scene
        self.prefetch.invalidate()
        # 免费三选一必须读全。普通商店绝不因「目标模板表齐全」就直接跳过空槽（防止旧模板偏移导致 6 卡全空漏买目标！）：
        # 先用内存熟卡表消掉已见非目标（0ms 零 OCR），仅对仍为空的生面孔/偏移槽补跑 OCR 并自动刷新模板。
        if scene.kind == "shop" and self._upgrade_slot in (0, 1) and cards[self._upgrade_slot]:
            self._upgrade_slot = None
        if not cached or confirm or any(not cards[i] for i in active):
            if early:
                names=early
                self.prefetch.used+=1
                for i,name in zip(active,names):
                    if i not in confirm:
                        cards[i]=name
            else:
                if scene.kind=="shop" and targets and not confirm:
                    need_ocr=[i for i in active if not cards[i]]
                    if need_ocr:
                        known_hits=self.templates.match_known(sig,size,need_ocr,exclude=targets,cal_tag=ctag)
                        for i,kname in known_hits.items():
                            cards[i]=kname
                    to_read=[i for i in active if not cards[i]]
                else:
                    to_read=[i for i in active if i not in confirm]
                if to_read:
                    names=reader().names([_native_slot(image,origin,size,i,name_y1,name_y2) for i in to_read])
                    for i,name in zip(to_read,names):
                        cards[i]=name
            # 有卡却未读清，不能当作没有目标直接刷新。只补读失败的卡，
            # 缓存完整且正常未命中的快路径不受影响；深色皮肤同步兼容默认罗德岛终端(943..975)与乌萨斯(933..965)双高度。
            known = _known_catalog()
            unclear = [i for i in active if not cards[i]]
            if unclear and not confirm and scene.kind == "shop":
                if sig.skin == "dark":
                    ry1, ry2 = max(900, 933 + round(ndy)), min(1002, 965 + round(ndy))
                    crops = [_native_slot(image, origin, size, i, ry1, ry2) for i in unclear]
                else:
                    crops = [cv.convertScaleAbs(_native_slot(image, origin, size, i, name_y1, name_y2),
                                                alpha=1.15, beta=-12) for i in unclear]
                for i, name in zip(unclear, reader().names(crops)):
                    if name:
                        cards[i] = name
                # 浅色底短名（实拍「渡桥」）会被背景装饰干扰。只对仍为空的稳帧槽
                # 补读完整名条，黑白正反两次均高置信且与词库全名相符才采纳。
                if sig.skin == "light" and scene.aligned and known:
                    for i in unclear:
                        if cards[i]:
                            continue
                        raw = _native_slot(image, origin, size, i, name_y1, name_y2)
                        if not raw.size:
                            continue
                        gray = cv.cvtColor(raw, cv.COLOR_BGR2GRAY)
                        bw = cv.threshold(gray, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)[1]
                        pair = reader().batch([_prep(cv.cvtColor(x, cv.COLOR_GRAY2BGR)) for x in (bw, 255-bw)])
                        if len(pair) == 2:
                            (a, ca), (b, cb) = pair
                            if a == b and a in known and min(ca, cb) >= .95:
                                cards[i] = a
            if sig.skin == "dark" and not confirm and scene.kind in ("shop", "choice"):
                dark_retry = [
                    i for i in active
                    if not cards[i] or (known and len(cards[i]) >= 2 and cards[i] not in known)
                ]
                if dark_retry:
                    for ay1, ay2, boost in ((933, 965, False), (947, 979, True)):
                        if not dark_retry:
                            break
                        ay1s, ay2s = max(900, ay1 + round(ndy)), min(1002, ay2 + round(ndy))
                        rcrops = [
                            cv.convertScaleAbs(_native_slot(image, origin, size, i, ay1s, ay2s), alpha=1.18, beta=-14)
                            if boost else _native_slot(image, origin, size, i, ay1s, ay2s)
                            for i in dark_retry
                        ]
                        still = []
                        for i, aname in zip(dark_retry, reader().names(rcrops)):
                            if aname and (not known or aname in known):
                                cards[i] = aname
                            elif aname and not cards[i]:
                                cards[i] = aname
                                still.append(i)
                            else:
                                still.append(i)
                        dark_retry = still
                    # 深色皮肤（如乌萨斯斜纹红黑底）下生僻字白字（如「青枳」）仍未读出时，
                    # 仅对剩余空槽做一次 Otsu 白字反黑二值化复读（不影响任何已读清卡槽）。
                    still_empty = [i for i in dark_retry if not cards[i]]
                    if still_empty:
                        bin_crops = []
                        for i in still_empty:
                            raw_c = _native_slot(image, origin, size, i, max(900, 933 + round(ndy)), min(1002, 965 + round(ndy)))
                            g_c = cv.cvtColor(raw_c, cv.COLOR_BGR2GRAY) if raw_c.ndim == 3 else raw_c
                            _, bw = cv.threshold(g_c, 0, 255, cv.THRESH_BINARY + cv.THRESH_OTSU)
                            bin_crops.append(cv.cvtColor(255 - bw, cv.COLOR_GRAY2BGR))
                        for i, bname in zip(still_empty, reader().names(bin_crops)):
                            if bname and (not known or bname in known):
                                cards[i] = bname
            # 1~3 本商店只有 4~5 张卡，升级按钮会右移占据 1 号或 2 号槽（钱够升级时快捷键标 [G] 也可能被 OCR 读成 'G'）；识别为「升级」按钮时不误判为卡槽。
            if scene.kind == "shop" and not confirm:
                low_unclear = [
                    i for i in active
                    if i in (0, 1) and (not cards[i] or cards[i] in ("G", "g", "升", "升级", "满", "已满级") or not sig.at_base[i])
                ]
                if low_unclear:
                    ignored = _is_upgrade_slot_batch(image, origin, size, low_unclear)
                    if ignored:
                        max_u = max(ignored)
                        self._upgrade_slot = max_u
                        # 1 本商店升级按钮在 2 号槽时，其左侧 1 号槽必为空背景（即使停着鼠标光标也绝不可能是卡槽）。
                        drop_slots = set(ignored) | set(range(max_u))
                        for idx in drop_slots:
                            cards[idx] = ""
                        active = [i for i in active if i not in drop_slots]
                        sig.active = tuple(False if idx in drop_slots else v for idx, v in enumerate(sig.active))
                        sig.at_base = tuple(True if idx in drop_slots else v for idx, v in enumerate(sig.at_base))
                        scene.aligned = any(sig.active) and all(sig.at_base) and not bench_uncertain(scene.bench, watch_slots)
            if scene.kind == "shop" and self._upgrade_slot in (0, 1) and cards[self._upgrade_slot]:
                self._upgrade_slot = None
            unread = [i + 1 for i in active if not cards[i]]
            if unread:
                scene.kind="unknown"
                scene.aligned=False
                scene.enabled=False
                scene.free=0.0
                diag["unread_slots"] = unread
                if gray_pair:
                    diag["choice_fail_detail"] = "names"
                    diag["choice_failed_slots"] = unread
                if not fast and not gray_pair and not cal_active and len(unread) >= 3 and _detect_ui_scale_100(frame):
                    diag["ui_scale_suspected_100"] = True
                    diag["fail_reason"] = (
                        f"检测到游戏内 UI 缩放疑似为 100%（冻结 / 刷新按钮上移且第 {'、'.join(str(x) for x in unread)} 槽卡名错位，"
                        f"当前窗口 {size[0]}×{size[1]}）：请在游戏「设置 → 画面 → UI 缩放」调为 90%，或点「商店校位」手动对齐。"
                    )
                else:
                    diag["fail_reason"] = (
                        f"商店第 {'、'.join(str(x) for x in unread)} 槽卡名未能读清"
                        f"（窗口 {size[0]}×{size[1]}，请点「商店校位」或「查看识别框」核对绿框是否套在卡名上）"
                    )
            elif not all(sig.at_base):
                bad_base = [i + 1 for i, ok in enumerate(sig.at_base) if not ok]
                if not fast and not gray_pair and not cal_active and len(bad_base) >= 3 and _detect_ui_scale_100(frame):
                    diag["ui_scale_suspected_100"] = True
                    diag["fail_reason"] = (
                        f"检测到游戏内 UI 缩放疑似为 100%（商店卡槽整体错位，当前窗口 {size[0]}×{size[1]}）："
                        "请在游戏「设置 → 画面 → UI 缩放」调为 90%，或点「商店校位」手动对齐。"
                    )
                else:
                    diag["fail_reason"] = (
                        f"商店第 {'、'.join(str(x) for x in bad_base)} 槽卡片尚未停稳或位置偏移"
                        f"（窗口 {size[0]}×{size[1]}，请点「商店校位」检查绿框位置）"
                    )
            if scene.aligned and not confirm:
                self.templates.learn(sig,size,targets,cards,cal_tag=ctag)
                if scene.kind=="shop" and targets:
                    self.templates.learn_known(sig,size,targets,cards,cal_tag=ctag)
        scene.cards=tuple(cards)
        if choice_key is not None and scene.kind == "choice":
            self._last_choice_names = (choice_key, scene.cards)
        if scene.kind=="shop":
            # 仅命中目标才需要价格。只读预览（没有 targets）显示所有价格。
            wanted=[i for i in active if not targets or cards[i] in targets]
            scene.prices=tuple(_read_card_prices(image,origin,size,wanted))
        if balance:
            key = _money_key(image, origin, size)
            if self._last_money is not None and self._last_money[0]==key:
                scene.money=self._last_money[1]
            else:
                scene.money=_read_money(image,origin,size)
                self._last_money=(key,scene.money) if scene.money is not None else None
        diag["money"] = scene.money
        return scene
