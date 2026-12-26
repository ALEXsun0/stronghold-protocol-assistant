"""所有位置以客户区为准。十格干员、五格装备、六槽商店各自编号。"""
import cv2 as cv
import numpy as np

WIDTH, HEIGHT = 1680, 1004
CARD = (415, 605, 795, 985, 1175, 1365)
BENCH = (310, 415, 522, 626, 735, 840, 945, 1050, 1155, 1260)
# 拖拽装备时商店自动收起、镜头会拉近并下移，对应 10 个备战干员格的投放中心。
BENCH_DRAG = (217, 343, 469, 595, 721, 847, 972, 1098, 1223, 1349)
GEAR = BENCH[4:9]
ROWS = {"card": (CARD, 853), "bench": (BENCH, 674), "gear": (GEAR, 568), "bench_drag": (BENCH_DRAG, 844)}
BENCH_LEFT_REF = 244
SHOP_TOGGLE = (1565, 933)
UPGRADE_BUTTON = (242, 855)
REFRESH_BUTTON = (1580, 675)
# 覆盖装备数量标记、整备区（含左移新地图木板左缘）、按钮、价格、卡面和名字，无需截整个战场。
BAND = (140, 440, 1668, 1004)


def active_viewport(size):
    """返回客户区内的有效游戏画布 (x_off, y_off, active_w, active_h)。
    - 16:9 与 1680×1004 (1.62 <= w/h <= 1.81)：满铺客户区，完全兼容既有坐标；
    - 21:9 超宽屏 (1.81 < w/h <= 2.60，如 3440×1440 / 2560×1080)：剥离左右黑边，取居中 16:9 有效视口；
    - 16:10 笔电屏 (1.45 <= w/h < 1.62，如 2560×1600 / 1920×1200)：剥离上下黑边，取居中 16:9 有效视口。
    """
    w, h = int(size[0]), int(size[1])
    if min(w, h) <= 0:
        raise ValueError(f"游戏画面尺寸无效（{w}×{h}）")
    ratio = w / h
    if 1.62 <= ratio <= 1.81:
        return 0, 0, w, h
    if 1.81 < ratio <= 2.60:
        aw = max(1, round(h * 16 / 9))
        return max(0, (w - aw) // 2), 0, min(w, aw), h
    if 1.45 <= ratio < 1.62:
        ah = max(1, round(w * 9 / 16))
        return 0, max(0, (h - ah) // 2), w, min(h, ah)
    raise ValueError(
        f"当前游戏窗口分辨率 {w}×{h}（比例 {ratio:.2f}）不受支持，请使用官方 PC 端 16∶9 / 16∶10 / 21∶9 游戏画面"
    )


def bench_coords(dx=0):
    return tuple(x + dx for x in BENCH) if dx else BENCH


def gear_coords(dx=0):
    return tuple(x + dx for x in GEAR) if dx else GEAR


def _detect_bench_dx_from_badges(frame):
    """利用在场备战干员的 2D 阶位徽章直接量取精确水平偏移 dx（±1px，彻底免疫雪地冰缘、木板反光与新地图地砖差异）。"""
    from .occupancy import _FULL_TEMPLATES, get_default_detector

    det = get_default_detector()
    if not hasattr(det, "match_badge"):
        return None
    gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
    deltas = []
    for bx in BENCH:
        # 搜索窗 [bx-125, bx-2] 覆盖 dx∈[-75, +17]，严格隔离左右相邻 105px 槽位，绝不跨格串位。
        sx1, sx2 = max(BAND[0], bx - 125), min(BAND[2], bx - 2)
        roi_g = cut(gray, sx1, 542, sx2, 588)
        roi_c = cut(frame, sx1, 542, sx2, 588)
        sc, tier, moat, gcon, bcon = det.match_badge(roi_g, roi_c)
        if sc >= 0.60 and tier and moat <= 75.0 and gcon >= 68.0 and bcon >= 28.0:
            roi_v = cv.max(cv.max(roi_c[:, :, 0], roi_c[:, :, 1]), roi_c[:, :, 2])
            res = cv.matchTemplate(roi_v, _FULL_TEMPLATES[tier], cv.TM_CCOEFF_NORMED)
            _, _, _, loc = cv.minMaxLoc(res)
            delta = (sx1 + loc[0]) - (bx - 50)
            if -75 <= delta <= 17:
                deltas.append(delta)
    if len(deltas) < 2:
        return None
    med = float(np.median(deltas))
    inliers = [d for d in deltas if abs(d - med) <= 7]
    if len(inliers) < 2:
        return None
    dx = round(float(np.median(inliers)))
    return 0 if abs(dx) <= 6 else max(-85, min(20, dx))


def _detect_bench_dx_from_seams(frame, min_diff):
    """利用 10 块独立冰砖/石块中心与 9 条砖缝的周期明暗差求中位数相位（不依赖最左单边冰崖，免疫 1 号格站人）。"""
    band_tile = cut(frame, 140, 692, 1380, 720)
    if band_tile.size == 0 or band_tile.shape[1] < 1220:
        return None
    gt = cv.cvtColor(band_tile, cv.COLOR_BGR2GRAY).mean(axis=0)
    seams_base = [(BENCH[i] + BENCH[i + 1]) // 2 for i in range(9)]
    best_sdx, best_diff = 0, -1e9
    for cand in range(-75, 16):
        s_vals = [float(gt[sx + cand - 143:sx + cand - 136].mean()) for sx in seams_base]
        m_vals = [float(gt[bx + cand - 155:bx + cand - 124].mean()) for bx in BENCH]
        diff = float(np.median(m_vals) - np.median(s_vals))
        if diff > best_diff:
            best_diff, best_sdx = diff, cand
    if best_diff >= min_diff:
        return 0 if abs(best_sdx) <= 8 else max(-85, min(20, best_sdx))
    return None


def detect_bench_dx(frame):
    """自动量取待部署区水平偏移 dx：优先 2D 干员徽章直测，再依次按独立砖缝周期、木板前缘、木板横纹与蓝门兜底。"""
    # 0) 只要备战席有 >=2 名干员，直接以 2D 阶位徽章中位数锁定精确 dx（±1px，彻底杜绝雪地右置 Boss 图冰缘误判为 -31）。
    badge_dx = _detect_bench_dx_from_badges(frame)
    if badge_dx is not None:
        return badge_dx
    # 1) 空备战席的雪地/冰块/独立石砖图：强周期砖缝（diff>=35）优先于单边前缘梯度，避免冰崖斜面偏 10+ 像素。
    seam_dx = _detect_bench_dx_from_seams(frame, 35.0)
    if seam_dx is not None:
        return seam_dx
    # 2) 连续木板前缘梯度（沙漠/常规木板图）。
    lip = cut(frame, 140, 706, 360, 724)
    if lip.size == 0 or lip.shape[1] < 200:
        return 0
    g = cv.cvtColor(lip, cv.COLOR_BGR2GRAY).mean(axis=0)
    grad = np.convolve(np.diff(g), np.array([1.0, 2.0, 3.0, 2.0, 1.0]) / 9.0, mode="same")
    # 实测各图仅出现标准(0)或整体左移(-40~-55)，限定搜索窗 idx 25..125 (dx∈[-78,+22])，避免把冰砖间黑缝误算成 +66。
    idx = int(np.argmax(grad[25:125]) + 25)
    peak = float(grad[idx])
    contrast = float(g[idx + 8:idx + 35].mean() - g[max(0, idx - 32):idx - 4].mean())
    if peak >= 6.0 and contrast >= 22.0:
        dx = (idx + 141) - BENCH_LEFT_REF
        return 0 if abs(dx) <= 8 else max(-85, min(20, dx))
    # 3) 回退：利用木板中段自身 32px 垂直条纹模板，在全宽匹配 1074px 木板区间（无视左侧沙岩同亮度背景）。
    strip = cut(frame, 140, 706, 1360, 738)
    if strip.size >= 32 * 1200 and strip.shape[1] >= 1200:
        gray = cv.cvtColor(strip, cv.COLOR_BGR2GRAY).astype(np.float32)
        prof = np.median(gray[:, 310:910], axis=1, keepdims=True)
        p0 = prof - prof.mean()
        pnorm = float(np.linalg.norm(p0))
        if pnorm >= 12.0:
            g0 = gray - gray.mean(axis=0, keepdims=True)
            corr = (p0 * g0).sum(axis=0) / (pnorm * (np.linalg.norm(g0, axis=0) + 1e-6))
            mad = np.abs(gray - prof).mean(axis=0)
            score = ((corr >= 0.72) & (mad <= 26.0)).astype(np.float32)
            best_dx, best_val = 0, -1e9
            for cand in range(-85, 22):
                left = 104 + cand
                right = left + 1074
                if left < 2 or right > score.size - 2:
                    continue
                inside = float(score[left:right].mean())
                if inside < 0.82:
                    continue
                out_l = float(score[max(0, left - 60):left].mean())
                out_r = float(score[right:min(score.size, right + 60)].mean())
                val = inside * 2.0 - out_l - out_r
                if val > best_val:
                    best_val, best_dx = val, cand
            if best_val >= 0.85:
                return 0 if abs(best_dx) <= 8 else max(-85, min(20, best_dx))
    # 4) 回退：弱石砖缝（diff>=28）。
    seam_dx_soft = _detect_bench_dx_from_seams(frame, 28.0)
    if seam_dx_soft is not None:
        return seam_dx_soft
    # 5) 回退：标准图左侧蓝门（535+dx）或右侧镜像 Boss 蓝门（1054+dx）兜底。
    for x1, x2, ref_cx in ((380, 640, 535.0), (900, 1160, 1054.0)):
        pbox = cut(frame, x1, 440, x2, 505)
        if pbox.size > 0:
            b = pbox[:, :, 0].astype(np.int16)
            gr = pbox[:, :, 1].astype(np.int16)
            r = pbox[:, :, 2].astype(np.int16)
            cmask = (b >= 190) & (gr >= 140) & ((b - r) >= 80)
            if int(np.count_nonzero(cmask)) >= 450:
                cx = float(np.where(cmask)[1].mean()) + float(x1)
                dx_box = round(cx - ref_cx)
                return 0 if abs(dx_box) <= 8 else max(-85, min(20, dx_box))
    return 0


def detect_gear_dx(frame, bench_dx=0):
    """检测联机 Boss 右侧镜像图（蓝门在右侧、5 格装备栏左移 3 格至待部署 2~6 号格上方，实测精准偏移 -304px）。"""
    def _cyan_portal(x1, x2):
        # 仅采样蓝门上半区 y=440..505（高于装备图标区 y=515..575），并校验跨度排除 31×33 的 IV 阶蓝色装备角标。
        patch = cut(frame, x1, 440, x2, 505)
        if patch.size == 0:
            return 0, 0, 0
        b = patch[:, :, 0].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        r = patch[:, :, 2].astype(np.int16)
        m = (b >= 190) & (g >= 140) & ((b - r) >= 80)
        cnt = int(np.count_nonzero(m))
        if cnt < 50:
            return cnt, 0, 0
        xs = np.where(m.any(axis=0))[0]
        ys = np.where(m.any(axis=1))[0]
        span_x = int(xs[-1] - xs[0] + 1) if len(xs) >= 2 else 0
        span_y = int(ys[-1] - ys[0] + 1) if len(ys) >= 2 else 0
        return cnt, span_x, span_y

    right_cyan, r_sx, r_sy = _cyan_portal(900, 1160)
    if right_cyan >= 500 and r_sx >= 48 and r_sy >= 40:
        left_cyan, _, _ = _cyan_portal(380, 640)
        if right_cyan > left_cyan * 2.5:
            return int(bench_dx) - 304
    return int(bench_dx)


def native(size, x, y):
    ox, oy, aw, ah = active_viewport(size)
    return ox + round(x * aw / WIDTH), oy + round(y * ah / HEIGHT)


def shop_toggle(size):
    """右下角“收起 / 展开”按钮中心点，用于点开详情导致商店收起时恢复展开。"""
    return native(size, *SHOP_TOGGLE)


def upgrade_button(size):
    """左下角商店“升级”按钮中心点（5 本升 6 本双击用）。"""
    return native(size, *UPGRADE_BUTTON)


def refresh_button(size):
    """右下角商店“刷新”按钮中心点（默认点击刷新，彻底免疫中文输入法与改键影响）。"""
    return native(size, *REFRESH_BUTTON)


def band(size):
    a, b, c, d = BAND
    return *native(size, a, b), *native(size, c, d)


def point(size, kind, slot, *, dx=0):
    row, y = ROWS[kind]
    if not isinstance(slot, int) or slot < 0 or slot >= len(row):
        raise ValueError("格号不在当前区域内")
    x = row[slot]
    if dx:
        if kind in ("bench", "gear"):
            x += int(dx)
        elif kind == "bench_drag":
            # 拖装备时商店收起、镜头拉近并向屏幕中心重汇聚：左端偏移约 0.70*dx，右端随透视展开至 -0.20*dx。
            x += round(int(dx) * (0.70 - 0.10 * slot))
    return native(size, x, y)


def resize(arr, wh):
    if arr.shape[1::-1] == wh:
        return arr
    return cv.resize(arr, wh, interpolation=cv.INTER_AREA if arr.shape[1] > wh[0] else cv.INTER_LINEAR)


def normalize(image, origin=(0, 0), size=None):
    if image.ndim != 3 or image.shape[2] not in (3, 4):
        raise ValueError("请使用完整的彩色游戏截图")
    size = tuple(size) if size is not None else image.shape[1::-1]
    active_viewport(size)
    x0, y0 = origin
    left, top, right, bottom = band(size)
    if x0 > left or y0 > top or image.shape[1]+x0 < right or image.shape[0]+y0 < bottom:
        raise ValueError("截图未包含完整的商店、装备和待部署区")
    crop = image[top-y0:bottom-y0, left-x0:right-x0, :3]
    return resize(crop, (BAND[2]-BAND[0],BAND[3]-BAND[1]))


def cut(frame, x1, y1, x2, y2):
    return frame[y1-BAND[1]:y2-BAND[1], x1-BAND[0]:x2-BAND[0]]


def screen_part(image, x1, y1, x2, y2):
    size = image.shape[1::-1]
    left, top = native(size, x1, y1)
    right, bottom = native(size, x2, y2)
    return resize(image[top:bottom, left:right, :3], (x2-x1, y2-y1))


def extract_bench_ref(frame, idx, *, dx=0):
    """提取指定备战格（0..9）的干净空地板与躯干区 BGR 参考底样。"""
    x = BENCH[idx] + int(dx)
    return (
        cut(frame, x - 25, 646, x + 25, 695).copy(),
        cut(frame, x - 16, 608, x + 16, 652).copy(),
    )


def occupied(gray, *, frame=None, bench_bg=None, dx=0, gear_dx=None, detector=None):
    """委托给可替换的格位占有检测引擎（默认 2D 阶位徽章结构识别）。"""
    from .occupancy import get_default_detector
    det = detector if detector is not None else get_default_detector()
    return det.detect(gray, frame=frame, bench_bg=bench_bg, dx=dx, gear_dx=gear_dx)
