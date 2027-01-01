"""所有位置以客户区为准。十格干员、五格装备、六槽商店各自编号。"""
from hashlib import sha256
import json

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

# 可选持久化商店手动校位（解决任意全屏/UI缩放/异形屏边距导致的绿框偏位）、单格备战微调与实测黑边视口缓存
_SHOP_CAL: dict | None = None
_BENCH_SLOT_DX: tuple[int, ...] = (0,) * 10
_DETECTED_VP: dict[tuple[int, int], tuple[int, int, int, int]] = {}
_VIEWPORT_BOTTOM_ANCHORED: dict[tuple[int, int], bool] = {}
_CANON_SY_OVER_SX = (9.0 / 16.0) * (WIDTH / HEIGHT)  # 0.941235...


def set_bench_slot_offsets(offsets) -> tuple[int, ...]:
    """设置 10 个备战格的独立水平微调偏移（逻辑像素，范围 -60..+60，默认全 0；严格禁止相邻两格重叠）。"""
    global _BENCH_SLOT_DX
    if not offsets or not isinstance(offsets, (list, tuple)):
        _BENCH_SLOT_DX = (0,) * 10
        return _BENCH_SLOT_DX
    out = []
    for i in range(10):
        try:
            v = int(round(float(offsets[i]))) if i < len(offsets) else 0
        except (TypeError, ValueError):
            v = 0
        out.append(max(-60, min(60, v)))
    # 防止相邻两格单格微调后物理间距过近/串读徽章（标准间距约 105px，徽章扫描窗宽 70px，保底至少保留 75px 间距）
    for i in range(9):
        gap = (BENCH[i + 1] + out[i + 1]) - (BENCH[i] + out[i])
        if gap < 75:
            raise ValueError(f"第 {i + 1} 号与第 {i + 2} 号备战格微调后间距过近（{gap}px < 75px），请减小偏移量避免两格重叠。")
    _BENCH_SLOT_DX = tuple(out)
    return _BENCH_SLOT_DX


def get_bench_slot_offsets() -> tuple[int, ...]:
    return _BENCH_SLOT_DX


def aspect_hint(size) -> str:
    """对非 16:9（尤其是 16:10 笔电 2560×1600 / 1920×1200）给出实测最稳的 16:9 分辨率切换提示。"""
    try:
        w, h = int(size[0]), int(size[1])
    except (TypeError, ValueError, IndexError):
        return ""
    if w <= 0 or h <= 0:
        return ""
    ratio = w / h
    if 1.30 <= ratio < 1.65:
        rec_h = round(w * 9 / 16)
        return (
            f"检测到 16:10/非16:9 画面（{w}×{h}），3D 备战格与 UI 容易偏差；"
            f"最稳方案：游戏设置里改选 16:9 分辨率（如 {w}×{rec_h} 或 1920×1080 窗口化）即可免校位精准识别"
        )
    return ""


def set_shop_calibration(cal: dict | None):
    """设置或清除持久化的商店 2/3 点手动校位参数（按分辨率自动生效，换分辨率时自动忽略）。"""
    global _SHOP_CAL
    if not cal or not isinstance(cal, dict):
        _SHOP_CAL = None
        return None
    try:
        w, h = int(cal["w"]), int(cal["h"])
        x1, y1 = float(cal["x1"]), float(cal["y1"])
        x6, y6 = float(cal["x6"]), float(cal["y6"])
        if w < 320 or h < 240 or (x6 - x1) < 100.0:
            _SHOP_CAL = None
            return None
        rx = float(cal["rx"]) if cal.get("rx") is not None else None
        ry = float(cal["ry"]) if cal.get("ry") is not None else None
        base_name_y = float(cal["base_name_y"]) if cal.get("base_name_y") is not None else None
        free_dx = float(cal["free_dx"]) if cal.get("free_dx") is not None else 0.0
        free_dy = float(cal["free_dy"]) if cal.get("free_dy") is not None else 0.0
        _SHOP_CAL = {
            "w": w, "h": h, "x1": x1, "y1": y1, "x6": x6, "y6": y6,
            "rx": rx, "ry": ry,
        }
        if base_name_y is not None:
            _SHOP_CAL["base_name_y"] = base_name_y
        if abs(free_dx) >= 0.1:
            _SHOP_CAL["free_dx"] = max(-140.0, min(140.0, free_dx))
        if abs(free_dy) >= 0.1:
            _SHOP_CAL["free_dy"] = max(-90.0, min(90.0, free_dy))
        return dict(_SHOP_CAL)
    except (KeyError, TypeError, ValueError):
        _SHOP_CAL = None
        return None


def get_shop_calibration() -> dict | None:
    return dict(_SHOP_CAL) if _SHOP_CAL is not None else None


def _shop_cal_for(size) -> dict | None:
    if _SHOP_CAL is None:
        return None
    w, h = int(size[0]), int(size[1])
    if _SHOP_CAL["w"] == w and _SHOP_CAL["h"] == h:
        return _SHOP_CAL
    return None


def clear_detected_viewports():
    _DETECTED_VP.clear()
    _VIEWPORT_BOTTOM_ANCHORED.clear()


def detect_active_viewport(image, size=None):
    """按实际图像边缘像素检测有效 2D 商店视口：
    - 16:9 与 1680×1004 (1.62 <= w/h <= 1.81)：满铺客户区；
    - 16:10 与 3:2 (1.30 <= w/h < 1.62)：若有真实上下黑边则居中剥离黑边；
      若满屏无黑边（明日方舟 Unity 实机默认排版），2D 商店栏紧贴屏幕底边按 16:9 高度锚定 (0, H - W*9/16, W, W*9/16)；
    - 21:9 超宽屏 (1.81 < w/h <= 2.60)：居中 16:9 有效视口。
    """
    if size is None:
        size = image.shape[1::-1]
    w, h = int(size[0]), int(size[1])
    if min(w, h) <= 0:
        raise ValueError(f"游戏画面尺寸无效（{w}×{h}）")
    ratio = w / h
    if 1.62 <= ratio <= 1.81:
        vp = (0, 0, w, h)
        _DETECTED_VP[(w, h)] = vp
        _VIEWPORT_BOTTOM_ANCHORED[(w, h)] = False
        return vp
    if 1.30 <= ratio < 1.62:
        ah = max(1, round(w * 9 / 16))
        bar_h = max(0, (h - ah) // 2)
        has_bars = False
        if image is not None and image.ndim >= 3 and image.shape[0] == h and image.shape[1] == w and bar_h >= 8:
            top_b = image[:bar_h - 2, :, :3]
            bot_b = image[h - bar_h + 2:, :, :3]
            if (float(top_b.mean()) < 12.0 and float(bot_b.mean()) < 12.0
                    and float(np.percentile(top_b, 95)) < 25.0
                    and float(np.percentile(bot_b, 95)) < 25.0):
                has_bars = True
        if has_bars:
            vp = (0, bar_h, w, min(h, ah))
            _VIEWPORT_BOTTOM_ANCHORED[(w, h)] = False
        else:
            vp = (0, max(0, h - ah), w, min(h, ah))
            _VIEWPORT_BOTTOM_ANCHORED[(w, h)] = True
        _DETECTED_VP[(w, h)] = vp
        return vp
    if 1.81 < ratio <= 2.60:
        aw = max(1, round(h * 16 / 9))
        bar_w = max(0, (w - aw) // 2)
        vp = (bar_w, 0, min(w, aw), h)
        _DETECTED_VP[(w, h)] = vp
        _VIEWPORT_BOTTOM_ANCHORED[(w, h)] = False
        return vp
    raise ValueError(
        f"当前游戏窗口分辨率 {w}×{h}（比例 {ratio:.2f}）不受支持，请使用官方 PC 端 16∶9 / 16∶10 / 3∶2 / 21∶9 游戏画面"
    )


def active_viewport(size):
    """返回客户区内的有效 2D 商店画布 (x_off, y_off, active_w, active_h)。"""
    w, h = int(size[0]), int(size[1])
    if min(w, h) <= 0:
        raise ValueError(f"游戏画面尺寸无效（{w}×{h}）")
    ratio = w / h
    if 1.62 <= ratio <= 1.81:
        return 0, 0, w, h
    if (w, h) in _DETECTED_VP:
        return _DETECTED_VP[(w, h)]
    if 1.81 < ratio <= 2.60:
        aw = max(1, round(h * 16 / 9))
        return max(0, (w - aw) // 2), 0, min(w, aw), h
    if 1.30 <= ratio < 1.62:
        ah = max(1, round(w * 9 / 16))
        return 0, max(0, h - ah), w, min(h, ah)
    raise ValueError(
        f"当前游戏窗口分辨率 {w}×{h}（比例 {ratio:.2f}）不受支持，请使用官方 PC 端 16∶9 / 16∶10 / 3∶2 / 21∶9 游戏画面"
    )


def bench_y_offset(size) -> int:
    """16:10 / 3:2 满屏无黑边时，2D 商店贴底锚定而 3D 战场备战席略微偏上；返回逻辑坐标 Y 补偿值（16:9 恒为 0）。"""
    w, h = int(size[0]), int(size[1])
    if h <= 0:
        return 0
    ratio = w / h
    if not (1.30 <= ratio < 1.62):
        return 0
    _, vy, _, vh = active_viewport(size)
    if vy <= 0 or not _VIEWPORT_BOTTOM_ANCHORED.get((w, h), True):
        return 0
    return max(-55, min(0, -round(0.333 * vy * HEIGHT / max(1, vh))))


def viewport_affine(size):
    """区域 1（3D 战场：10 格备战席 + 5 格装备区）：始终按原生游戏视口计算，彻底解耦 2D 商店 UI 缩放！"""
    vx, vy, vw, vh = active_viewport(size)
    return float(vx), float(vy), vw / float(WIDTH), vh / float(HEIGHT)


def shop_card_affine(size):
    """区域 2（底部居中 2D 商店 6 卡槽 + 价格 + 升级钮）：按第 1/6 张卡名独立计算正方形等比仿射。"""
    cal = _shop_cal_for(size)
    if cal is not None:
        sx = (cal["x6"] - cal["x1"]) / float(CARD[5] - CARD[0])
        ox = cal["x1"] - float(CARD[0]) * sx
        sy = sx * _CANON_SY_OVER_SX
        py_name = (cal["y1"] + cal["y6"]) * 0.5
        base_y = float(cal.get("base_name_y") or 948.0)
        oy = py_name - base_y * sy
        return ox, oy, sx, sy
    return viewport_affine(size)


def shop_right_affine(size):
    """区域 3（右下角独立锚定组：冻结 / 刷新 / FREE / 金币余额 / 收起）：
    若手动点了刷新键 (rx, ry)，横竖双向完全锚定到刷新键中心，绝不因 UI 缩放或屏幕比例与左侧卡槽打架！
    """
    cal = _shop_cal_for(size)
    if cal is not None:
        ox_c, oy_c, sx, sy = shop_card_affine(size)
        if cal.get("rx") is not None and cal.get("ry") is not None:
            ox_r = float(cal["rx"]) - float(REFRESH_BUTTON[0]) * sx
            oy_r = float(cal["ry"]) - float(REFRESH_BUTTON[1]) * sy
            return ox_r, oy_r, sx, sy
        # 微调卡名高度或轻微点偏不应平移整组右侧控件。显式刷新锚点优先。
        viewport = viewport_affine(size)
        if abs(sx / viewport[2] - 1.0) <= 0.04 + 1e-9:
            return viewport
        return ox_c, oy_c, sx, sy
    return viewport_affine(size)


def free_offset(size) -> tuple[float, float]:
    """返回 FREE 免费刷新框的独立微调偏移 (dx, dy)（逻辑像素，默认 0, 0）。"""
    cal = _shop_cal_for(size)
    if cal is None:
        return 0.0, 0.0
    return float(cal.get("free_dx") or 0.0), float(cal.get("free_dy") or 0.0)


def cal_tag(size) -> str:
    """返回当前分辨率下激活商店校位的稳定短指纹（未校位时返回空串，保证默认路径零键名变化）。"""
    cal = _shop_cal_for(size)
    if cal is None:
        return ""
    raw = json.dumps(cal, sort_keys=True, separators=(",", ":"))
    return "c" + sha256(raw.encode("utf-8")).hexdigest()[:8]


def compute_affine(size):
    """兼容旧调用方：默认返回 2D 商店卡槽仿射参数（未校位时与 viewport_affine 完全相同）。"""
    return shop_card_affine(size)


def shop_name_dy(size) -> float:
    """3 区解耦后卡名直接由 shop_card_affine 精准锚定，无需再对卡名叠加垂直补差。"""
    return 0.0


def bench_coords(dx=0):
    off = int(dx)
    if not off and not any(_BENCH_SLOT_DX):
        return BENCH
    return tuple(BENCH[i] + off + _BENCH_SLOT_DX[i] for i in range(10))


def gear_coords(dx=0):
    return tuple(x + dx for x in GEAR) if dx else GEAR


def _detect_bench_dx_from_badges(frame, dy=0):
    """利用在场备战干员的 2D 阶位徽章直接量取精确水平偏移 dx（±1px，彻底免疫雪地冰缘、木板反光与新地图地砖差异）。"""
    from .occupancy import _FULL_TEMPLATES, get_default_detector

    det = get_default_detector()
    if not hasattr(det, "match_badge"):
        return None
    gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
    y1, y2 = max(BAND[1], 542 + int(dy)), min(BAND[3], 588 + int(dy))
    deltas = []
    for bx in BENCH:
        # 搜索窗 [bx-125, bx-2] 覆盖 dx∈[-75, +17]，严格隔离左右相邻 105px 槽位，绝不跨格串位。
        sx1, sx2 = max(BAND[0], bx - 125), min(BAND[2], bx - 2)
        roi_g = cut(gray, sx1, y1, sx2, y2)
        roi_c = cut(frame, sx1, y1, sx2, y2)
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


def _detect_bench_dx_from_seams(frame, min_diff, dy=0):
    """利用 10 块独立冰砖/石块中心与 9 条砖缝的周期明暗差求中位数相位（不依赖最左单边冰崖，免疫 1 号格站人）。"""
    band_tile = cut(frame, 140, max(BAND[1], 692 + int(dy)), 1380, min(BAND[3], 720 + int(dy)))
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


def detect_bench_dx(frame, dy=0):
    """自动量取待部署区水平偏移 dx：优先 2D 干员徽章直测，再依次按独立砖缝周期、木板前缘、木板横纹与蓝门兜底。"""
    # 0) 只要备战席有 >=2 名干员，直接以 2D 阶位徽章中位数锁定精确 dx（±1px，彻底杜绝雪地右置 Boss 图冰缘误判为 -31）。
    badge_dx = _detect_bench_dx_from_badges(frame, dy=dy)
    if badge_dx is not None:
        return badge_dx
    # 1) 空备战席的雪地/冰块/独立石砖图：强周期砖缝（diff>=35）优先于单边前缘梯度，避免冰崖斜面偏 10+ 像素。
    seam_dx = _detect_bench_dx_from_seams(frame, 35.0, dy=dy)
    if seam_dx is not None:
        return seam_dx
    # 2) 连续木板前缘梯度（沙漠/常规木板图）。
    lip = cut(frame, 140, max(BAND[1], 706 + int(dy)), 360, min(BAND[3], 724 + int(dy)))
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
    strip = cut(frame, 140, max(BAND[1], 706 + int(dy)), 1360, min(BAND[3], 738 + int(dy)))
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
    seam_dx_soft = _detect_bench_dx_from_seams(frame, 28.0, dy=dy)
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
    # 900p 下镜像蓝门抗锯齿后约 470~500 像素（非镜像图杂色 ≤240），与 detect_bench_dx 保持同一档门限。
    if right_cyan >= 440 and r_sx >= 48 and r_sy >= 40:
        left_cyan, l_sx, l_sy = _cyan_portal(380, 640)
        # 详情生命条虽有两千多个青色像素，高度却只有约 31，不能压过右侧真门。
        left_portal = l_sx >= 42 and l_sy >= 40
        if not left_portal or right_cyan > left_cyan * 2.5:
            return int(bench_dx) - 304
    return int(bench_dx)


def native_board(size, x, y):
    """3D 战场（备战席/装备区）专用坐标映射：绝不受 2D 商店校位缩放影响。"""
    ox, oy, sx, sy = viewport_affine(size)
    return round(ox + x * sx), round(oy + y * sy)


def native_left(size, x, y):
    """左侧锚定 UI（如点击备战/装备后弹出的左侧详情名、精英化徽标与等级）专用坐标映射：
    宽于 16:9 的窗口（如 1918×1009 带标题栏最大化窗口、21:9 带鱼屏）下，左侧详情贴着窗口左边缘 x=0，
    不再叠加居中 16:9 战场的水平左边距 ox；标准 16:9 下 ox=0，与 native_board 1 像素不差。
    """
    ox, oy, sx, sy = viewport_affine(size)
    w, h = int(size[0]), int(size[1])
    if h > 0 and (w / h) > 1.79 and ox > 0:
        return round(x * sx), round(oy + y * sy)
    return round(ox + x * sx), round(oy + y * sy)


def native_top(size, x, y):
    """顶部锚定 UI（如顶部盟约层数条）专用坐标映射：16:10 满屏贴底商店时顶部条仍贴屏幕 y=0，不再被推下 160px。"""
    w, h = int(size[0]), int(size[1])
    ox, oy, sx, sy = viewport_affine(size)
    if h > 0 and (1.30 <= (w / h) < 1.62) and _VIEWPORT_BOTTOM_ANCHORED.get((w, h), False):
        return round(ox + x * sx), round(y * sy)
    return round(ox + x * sx), round(oy + y * sy)


def native_shop(size, x, y):
    """2D 商店 6 卡槽专用坐标映射。"""
    ox, oy, sx, sy = shop_card_affine(size)
    return round(ox + x * sx), round(oy + y * sy)


def native_right(size, x, y):
    """2D 右下角组（冻结/刷新/FREE/金币/收起）专用坐标映射。"""
    ox, oy, sx, sy = shop_right_affine(size)
    return round(ox + x * sx), round(oy + y * sy)


def native(size, x, y):
    return native_shop(size, x, y)


def shop_toggle(size):
    """右下角“收起 / 展开”按钮中心点，用于点开详情导致商店收起时恢复展开。"""
    return native_right(size, *SHOP_TOGGLE)


def upgrade_button(size):
    """左下角商店“升级”按钮中心点（5 本升 6 本双击用）。"""
    return native_shop(size, *UPGRADE_BUTTON)


def refresh_button(size):
    """右下角商店“刷新”按钮中心点（默认点击刷新，彻底免疫中文输入法与改键影响）。"""
    cal = _shop_cal_for(size)
    if cal is not None and cal.get("rx") is not None and cal.get("ry") is not None:
        return round(float(cal["rx"])), round(float(cal["ry"]))
    return native_right(size, *REFRESH_BUTTON)


def band(size):
    a, b, c, d = BAND
    if _shop_cal_for(size) is None:
        x1, y1 = native(size, a, b)
        x2, y2 = native(size, c, d)
        return x1, y1, x2, y2
    # 3 区解耦开启时，截取覆盖「3D 备战/装备 + 2D 商店卡槽 + 2D 右下角组」的最小外接矩形
    w, h = int(size[0]), int(size[1])
    fdx, fdy = free_offset(size)
    pts = [
        native_board(size, a, b), native_board(size, c, d),
        native_shop(size, 140, 740), native_shop(size, 1520, 1004),
        native_right(size, 1330, min(615, 620 + fdy)),
        native_right(size, max(1668, 1635 + fdx), 795),
    ]
    x1 = max(0, min(w - 2, min(p[0] for p in pts)))
    y1 = max(0, min(h - 2, min(p[1] for p in pts)))
    x2 = max(x1 + 1, min(w, max(p[0] for p in pts)))
    y2 = max(y1 + 1, min(h, max(p[1] for p in pts)))
    return x1, y1, x2, y2


def point(size, kind, slot, *, dx=0):
    row, y = ROWS[kind]
    if not isinstance(slot, int) or slot < 0 or slot >= len(row):
        raise ValueError("格号不在当前区域内")
    x = row[slot]
    slot_dx = _BENCH_SLOT_DX[slot] if kind in ("bench", "bench_drag") else 0
    if dx or slot_dx:
        if kind == "bench":
            x += int(dx) + slot_dx
        elif kind == "gear":
            x += int(dx)
        elif kind == "bench_drag":
            # 拖装备时商店收起、镜头拉近并向屏幕中心重汇聚：左端偏移约 0.70*dx，右端随透视展开至 -0.20*dx。
            x += round(int(dx) * (0.70 - 0.10 * slot)) + round(_BENCH_SLOT_DX[slot] * 0.75)
    if kind in ("bench", "gear"):
        return native_board(size, x, y + bench_y_offset(size))
    if kind == "bench_drag":
        return native_board(size, x, y)
    return native_shop(size, x, y)


def resize(arr, wh):
    if arr.shape[1::-1] == wh:
        return arr
    return cv.resize(arr, wh, interpolation=cv.INTER_AREA if arr.shape[1] > wh[0] else cv.INTER_LINEAR)


def _sample_affine_rect(image, origin, aff, lx1, ly1, lx2, ly2):
    """按指定仿射参数从 image 中安全采样逻辑区域 [lx1:lx2, ly1:ly2] 并归一化为精确目标尺寸（越界自动零填充）。"""
    ox_a, oy_a, sx, sy = aff
    x0, y0 = origin
    raw_l, raw_t = round(ox_a + lx1 * sx), round(oy_a + ly1 * sy)
    raw_r, raw_b = round(ox_a + lx2 * sx), round(oy_a + ly2 * sy)
    bw, bh = max(2, raw_r - raw_l), max(2, raw_b - raw_t)
    canvas = np.zeros((bh, bw, 3), dtype=image.dtype)
    src_x1 = max(0, raw_l - x0)
    src_y1 = max(0, raw_t - y0)
    src_x2 = min(image.shape[1], raw_r - x0)
    src_y2 = min(image.shape[0], raw_b - y0)
    if src_x2 > src_x1 and src_y2 > src_y1:
        dst_x1 = src_x1 - (raw_l - x0)
        dst_y1 = src_y1 - (raw_t - y0)
        canvas[dst_y1:dst_y1 + (src_y2 - src_y1), dst_x1:dst_x1 + (src_x2 - src_x1)] = image[src_y1:src_y2, src_x1:src_x2, :3]
    return resize(canvas, (int(lx2 - lx1), int(ly2 - ly1)))


def normalize(image, origin=(0, 0), size=None):
    if image.ndim != 3 or image.shape[2] not in (3, 4):
        raise ValueError("请使用完整的彩色游戏截图")
    full_frame = (origin == (0, 0) and (size is None or tuple(size) == image.shape[1::-1]))
    size = tuple(size) if size is not None else image.shape[1::-1]
    if _shop_cal_for(size) is not None:
        if full_frame:
            try:
                detect_active_viewport(image, size)
            except ValueError:
                pass
        # 3 区独立合成到标准 BAND(140..1668, 440..1004) 画布：
        # 1) 底布用 3D 战场原画视口（备战席 1..10 & 装备栏 1..5 绝不被 2D 商店校位缩放拉坏！）
        a, b, c, d = BAND
        out = _sample_affine_rect(image, origin, viewport_affine(size), a, b, c, d)
        # 2) 底部 6 张商店卡槽 + 价格 + 升级区 (x=140..1520, y=730..1004) 用商店卡槽独立仿射（顶部多留 12px 保护 0 费标志）
        card_aff = shop_card_affine(size)
        out[730 - b:1004 - b, 140 - a:1520 - a] = _sample_affine_rect(image, origin, card_aff, 140, 730, 1520, 1004)
        # 3) 右下角独立锚定组：冻结/刷新/FREE (x=1330..1668, y=620..712) 与金币区 (x=1520..1668, y=712..792)
        right_aff = shop_right_affine(size)
        out[620 - b:712 - b, 1330 - a:1668 - a] = _sample_affine_rect(image, origin, right_aff, 1330, 620, 1668, 712)
        out[712 - b:792 - b, 1520 - a:1668 - a] = _sample_affine_rect(image, origin, right_aff, 1520, 712, 1668, 792)
        fdx, fdy = free_offset(size)
        if abs(fdx) >= 0.5 or abs(fdy) >= 0.5:
            # 整块平移完整 FREE 宽胶囊区（覆盖紧框 1536..1595,632..655 与宽框 1518..1642,620..664），保证模板学习/匹配与 OCR 像素完全一致！
            out[620 - b:664 - b, 1518 - a:1642 - a] = _sample_affine_rect(
                image, origin, right_aff, 1518 + fdx, 620 + fdy, 1642 + fdx, 664 + fdy
            )
        return out
    if full_frame:
        detect_active_viewport(image, size)
    else:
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


def extract_bench_ref(frame, idx, *, dx=0, dy=0):
    """提取指定备战格（0..9）的干净空地板与躯干区 BGR 参考底样。"""
    x = bench_coords(dx)[idx]
    by = int(dy)
    return (
        cut(frame, x - 25, max(BAND[1], 646 + by), x + 25, min(BAND[3], 695 + by)).copy(),
        cut(frame, x - 16, max(BAND[1], 608 + by), x + 16, min(BAND[3], 652 + by)).copy(),
    )


def occupied(gray, *, frame=None, bench_bg=None, dx=0, gear_dx=None, dy=0, detector=None):
    """委托给可替换的格位占有检测引擎（默认 2D 阶位徽章结构识别）。"""
    from .occupancy import get_default_detector
    det = detector if detector is not None else get_default_detector()
    if dy:
        try:
            return det.detect(gray, frame=frame, bench_bg=bench_bg, dx=dx, gear_dx=gear_dx, dy=dy)
        except TypeError:
            pass
    return det.detect(gray, frame=frame, bench_bg=bench_bg, dx=dx, gear_dx=gear_dx)
