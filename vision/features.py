"""刷新动画和格位的图像证据。未找到可信标记时保持未知。"""
from dataclasses import dataclass

import cv2 as cv
import numpy as np

from .geometry import BENCH, CARD, GEAR, bench_coords, cut, gear_coords, native, native_left, occupied
from .occupancy import bench_uncertain


def gray_button(patch):
    b, g, r, _ = cv.mean(patch)
    # 兼容暗色皮肤（乌萨斯/默认终端）与不同显示器色温下三选一时略带微偏色或偏暗的灰化按钮，仍严格排除彩色激活按钮
    return max(b, g, r) - min(b, g, r) < 18 and 32 < g < 175 and cv.meanStdDev(patch)[1].mean() > 9


def _colored_button(patch, *, min_sat, min_val, min_pixels):
    hsv = cv.cvtColor(patch, cv.COLOR_BGR2HSV)
    mask = (hsv[:, :, 1] >= min_sat) & (hsv[:, :, 2] >= min_val)
    return int(np.count_nonzero(mask)) > min_pixels


def buttons(bgr):
    freeze=cut(bgr,1350,663,1455,696)
    refresh=cut(bgr,1530,663,1635,696)
    # 兼容可露希尔(深蓝+亮黄)、卫戍协议终端(浅天蓝+暖金)、乌萨斯齐心团(墨绿青+深橙)及未来任意彩色皮肤/低饱和显示，
    # 同时要求双键均有明显色度且彼此色相不同，防止单色战场地面误触发。
    f_ok = _colored_button(freeze, min_sat=55, min_val=68, min_pixels=620)
    r_ok = _colored_button(refresh, min_sat=68, min_val=75, min_pixels=850)
    distinct = False
    if f_ok and r_ok:
        fb, fg, fr, _ = cv.mean(freeze)
        rb, rg, rr, _ = cv.mean(refresh)
        distinct = (abs((fb - fr) - (rb - rr)) >= 28.0) or (abs(fg - rg) >= 28.0)
    enabled = f_ok and r_ok and distinct
    return enabled, not enabled and gray_button(freeze) and gray_button(refresh)


def shop_disabled_buttons(bgr):
    """0 金且无 FREE 时：冻结键仍彩色可用、刷新键灰掉不可用（商店仍展开，可用于只读识别/盘点，禁止刷新与买入）。"""
    freeze = cut(bgr, 1350, 663, 1455, 696)
    refresh = cut(bgr, 1530, 663, 1635, 696)
    return (
        _colored_button(freeze, min_sat=55, min_val=68, min_pixels=620)
        and not _colored_button(refresh, min_sat=68, min_val=75, min_pixels=850)
        and gray_button(refresh)
    )


def ui_scale_100_candidates(bgr):
    """当 90% 识别失败时，预筛 100% UI 缩放下明显上移放大的冻结/刷新按钮区域，过滤纯黑/低对比空帧。"""
    f100 = cut(bgr, 1300, 618, 1445, 662)
    r100 = cut(bgr, 1500, 618, 1645, 662)
    if f100.size == 0 or r100.size == 0:
        return ()
    f_std = float(cv.meanStdDev(f100)[1].mean())
    r_std = float(cv.meanStdDev(r100)[1].mean())
    if f_std < 12.0 and r_std < 12.0:
        return ()
    f_norm = cv.resize(f100, (105, 33), interpolation=cv.INTER_AREA)
    r_norm = cv.resize(r100, (105, 33), interpolation=cv.INTER_AREA)
    f_hit = _colored_button(f_norm, min_sat=55, min_val=68, min_pixels=480) or gray_button(f_norm)
    r_hit = _colored_button(r_norm, min_sat=68, min_val=75, min_pixels=640) or gray_button(r_norm)
    if not (f_hit or r_hit):
        return ()
    return (f100, r100)


def _has_hollow_zero(mask):
    contours, links = cv.findContours(mask, cv.RETR_CCOMP, cv.CHAIN_APPROX_SIMPLE)
    if links is None:
        return False
    hier = links[0]
    for contour, link in zip(contours, hier):
        child = link[2]
        if child < 0:
            continue
        # 仅允许单一内孔（排除 8 这类双内孔数字）
        if hier[child][0] >= 0 or hier[child][1] >= 0:
            continue
        ox, oy, ow, oh = cv.boundingRect(contour)
        if not (7 <= ow <= 26 and 12 <= oh <= 34 and 1.15 <= oh / max(1, ow) <= 2.65):
            continue
        # 外轮廓与内孔均必须具备凸椭圆高饱满度（严格排除 4 的凹角与断腰 8 的葫芦凹陷）
        outer_area = float(cv.contourArea(contour))
        outer_hull = float(cv.contourArea(cv.convexHull(contour)))
        if outer_hull <= 0 or (outer_area / outer_hull) < 0.90:
            continue
        hole = contours[child]
        hx, hy, hw, hh = cv.boundingRect(hole)
        area = float(cv.contourArea(hole))
        if area < 14:
            continue
        hole_hull = float(cv.contourArea(cv.convexHull(hole)))
        if hole_hull <= 0 or (area / hole_hull) < 0.90:
            continue
        # 0 的内孔严格居中且纵高占比大（排除 6 下偏孔、9 上偏孔、4 三角孔）
        rel_cx = ((hx + hw * 0.5) - ox) / max(ow, 1)
        rel_cy = ((hy + hh * 0.5) - oy) / max(oh, 1)
        if not (0.42 <= rel_cx <= 0.58 and 0.42 <= rel_cy <= 0.58 and hh >= oh * 0.44 and hw >= ow * 0.22):
            continue
        # 严格校验外接框上下对称 + 左右对称（彻底拒掉全部字体/字号的 4/6/9）
        roi = mask[oy:oy + oh, ox:ox + ow] > 0
        tb_inter = int(np.logical_and(roi, roi[::-1, :]).sum())
        tb_union = int(np.logical_or(roi, roi[::-1, :]).sum())
        lr_inter = int(np.logical_and(roi, roi[:, ::-1]).sum())
        lr_union = int(np.logical_or(roi, roi[:, ::-1]).sum())
        if tb_inter / max(1, tb_union) < 0.76 or lr_inter / max(1, lr_union) < 0.76:
            continue
        # 数学铁律：真 0 是外凸单峰椭圆（中腰宽度 >= 上下峰宽），任何 8（无论是否断笔、何种字体阈值）中腰外轮廓必窄于上下环！
        outer_m = np.zeros((oh, ow), np.uint8)
        cv.drawContours(outer_m, [contour - np.array([[[ox, oy]]])], -1, 255, -1)
        out_w = outer_m.sum(axis=1) / 255.0
        q1, q2 = oh // 3, (2 * oh) // 3
        up_max = float(out_w[:max(1, q1)].max())
        lo_max = float(out_w[min(oh - 1, q2):].max())
        mid_min = float(out_w[max(0, q1):max(q1 + 1, q2)].min())
        if mid_min < max(up_max, lo_max) * 0.96:
            continue
        # 检验内孔中段同样无葫芦收腰
        hole_m = np.zeros((oh, ow), np.uint8)
        cv.drawContours(hole_m, [hole - np.array([[[ox, oy]]])], -1, 255, -1)
        row_hw = hole_m.sum(axis=1) / 255.0
        nz_rows = np.where(row_hw > 0)[0]
        if len(nz_rows) < 4:
            continue
        hq1, hq2 = len(nz_rows) // 3, (2 * len(nz_rows)) // 3
        h_up = float(row_hw[nz_rows[:max(1, hq1)]].max())
        h_lo = float(row_hw[nz_rows[min(len(nz_rows) - 1, hq2):]].max())
        h_mid_min = float(row_hw[nz_rows[hq1:max(hq1 + 1, hq2 + 1)]].min())
        if h_mid_min < max(h_up, h_lo) * 0.88:
            continue
        fill = float(cv.countNonZero(mask[oy:oy + oh, ox:ox + ow])) / max(1, ow * oh)
        if 0.35 <= fill <= 0.85:
            return True
    return False


def is_zero(price):
    # 三选一/二选一零费标：先查青色，再兜底高对比亮字（兼容不同皮肤的 0 费字色），均严格要求空心内孔。
    cyan = cv.inRange(price, (110, 144, 0), (255, 255, 129))
    if _has_hollow_zero(cyan):
        return True
    # 乌萨斯金卡的绿字边缘较暗。用绿红差剔除金光，保留机械师 0 的抗锯齿边缘。
    green = price[:, :, 1]
    jade = (green >= 140) & (cv.subtract(green, price[:, :, 2]) >= 40)
    if _has_hollow_zero(jade.astype(np.uint8)):
        return True
    gray = cv.cvtColor(price, cv.COLOR_BGR2GRAY)
    p50 = float(np.median(gray))
    p95 = float(np.percentile(gray, 95))
    if p95 >= 155 and p95 - p50 >= 55:
        bright = cv.inRange(gray, max(140, int(p50 + (p95 - p50) * 0.50)), 255)
        if _has_hollow_zero(bright):
            return True
    return False


def is_confirm_patch(patch_bgr):
    """兼容可露希尔/终端(亮青绿)与乌萨斯(浅白青)的「确认购买」遮罩层，排除蓝灰不可购压暗底色。"""
    b, g, r = patch_bgr[:, :, 0].astype(np.int16), patch_bgr[:, :, 1].astype(np.int16), patch_bgr[:, :, 2].astype(np.int16)
    # 旧亮青层需有明显色差，避免 (121,145,112) 这类压暗的整块灰绿也被放行。
    cyan = (b >= 120) & (g >= 140) & (r <= 115) & ((b - r >= 20) | (g - r >= 40))
    if np.count_nonzero(cyan) > 2000:
        return True
    pale_mint = (g >= 180) & (b >= 165) & (g >= b - 3) & ((g - r) >= 24)
    if np.count_nonzero(pale_mint) > 2200:
        return True
    # 确认动画刚出现时，灰青色竖光只贯穿名条右缘。整块蓝灰底和零散白字均不算。
    edge = (g >= 120) & (b >= 95) & (g >= b - 3) & (g - r >= 16)
    right = edge[:, -25:]
    lit = np.count_nonzero(right)
    return bool(lit >= 150 and np.count_nonzero(right.any(axis=1)) >= 30
                and np.count_nonzero(edge[:, :-25]) < lit)


def _stripe_polarity(letters):
    """判定卡名条属于浅底深字('light')还是深底亮字('dark')。"""
    flat = letters.ravel()
    n = flat.size
    if n < 20:
        return "light", 0.0, 0.0, 0.0
    p02 = float(np.partition(flat, max(0, n // 50))[max(0, n // 50)])
    p50 = float(np.partition(flat, n // 2)[n // 2])
    p98 = float(np.partition(flat, min(n - 1, n - 1 - n // 50))[min(n - 1, n - 1 - n // 50)])
    if (p98 - p50) > (p50 - p02) and (p98 - p50) >= 40.0:
        return "dark", p02, p50, p98
    return "light", p02, p50, p98


def stripe_position(name, *, y_base=928, calibrated=False):
    # 通过文字笔画的重心测量条带高度，自动适配「浅底深字(可露希尔)」与「深底白字/彩字(默认罗德岛终端/乌萨斯)」。
    # 默认罗德岛终端皮肤卡名重心在 y≈955..960（比可露希尔低约 8~10px，且上方 y≈931..941 有小行英文副标题）；
    # 乌萨斯皮肤卡名重心在 y≈949.5（底边 y=961..964 有亮色装饰线）。
    letters_dark=name[6:32,6:97]
    pol, p02, p50, p98 = _stripe_polarity(letters_dark)
    if pol == "dark":
        lo_d = 940.0 if calibrated else 944.0
        hi_d = 958.5 if calibrated else 955.5
        hi_ext = 968.5 if calibrated else 965.5
        # 1) 优先检验常规深底区（乌萨斯等，y=934..960）
        if p98 >= 135.0 and (p98 - p50) >= 42.0:
            thresh = max(int(p50 + (p98 - p50) * 0.48), int(p50 + 28))
            ink = cv.inRange(letters_dark, min(255, thresh), 255)
            moment = cv.moments(ink, binaryImage=True)
            if moment["m00"] >= 40:
                centroid = moment["m01"] / moment["m00"] + (y_base + 6)
                if lo_d <= centroid <= hi_d:
                    return True
        # 2) 兼容默认罗德岛终端深底皮肤（避开 y=931..940 绿色英文行，完整扫描至 y=974）
        end_row = min(name.shape[0], 46)
        start_row = 12 if end_row >= 42 else 6
        letters_ext = name[start_row:end_row, 6:97]
        if letters_ext.size < 20:
            return False
        _, _, ep50, ep98 = _stripe_polarity(letters_ext)
        if ep98 < 135.0 or (ep98 - ep50) < 42.0:
            return False
        ethresh = max(int(ep50 + (ep98 - ep50) * 0.48), int(ep50 + 28))
        eink = cv.inRange(letters_ext, min(255, ethresh), 255)
        emoment = cv.moments(eink, binaryImage=True)
        if emoment["m00"] < 40:
            return False
        ecentroid = emoment["m01"] / emoment["m00"] + (y_base + start_row)
        return lo_d <= ecentroid <= hi_ext
    letters=name[6:37,6:97]
    brightness=cv.mean(letters)[0]
    flat=letters.ravel()
    paper=int(np.partition(flat,flat.size*9//10)[flat.size*9//10])
    # 满装备或金币不足时商店内不可购卡片会整体压暗（底色约 135，高于退场淡出约 115），按底色自适应取墨迹阈值。
    if paper<122:
        return False
    thresh=min(175 if brightness>237 else 135,max(1,int(paper*0.68)))
    ink=cv.inRange(letters,0,thresh)
    moment=cv.moments(ink,binaryImage=True)
    if moment["m00"]<40:
        return False
    centroid=moment["m01"]/moment["m00"]+(y_base+6)
    # 放宽手动校位误差容限（默认 ±5.5px，开启手动校位时放宽至 ±7.5px），仍受底边残影与连续帧静止双重硬锁保护
    tol = 7.5 if calibrated else 5.5
    return abs(centroid-949.5)<=tol


@dataclass(slots=True, eq=False)
class Signature:
    name_motion: np.ndarray
    pictures: np.ndarray
    gear_icons: tuple
    active: tuple
    strips: tuple
    at_base: tuple
    sliding: tuple
    costs: tuple
    money_strip: np.ndarray
    offsets: tuple | None = None
    gear_patches: tuple = ()
    gear_badges: tuple = ()
    skin: str = "light"


def inspect_frame(frame, *, bench_bg=None, bench_dx=0, gear_dx=None, bench_dy=0, name_dy=0.0, detector=None, watch_slots=None, calibrated=False):
    gray=cv.cvtColor(frame,cv.COLOR_BGR2GRAY)
    gdx = bench_dx if gear_dx is None else gear_dx
    bdy = int(bench_dy)
    ndy = max(-24, min(32, int(round(float(name_dy)))))
    bench,gear=occupied(gray, frame=frame, bench_bg=bench_bg, dx=bench_dx, gear_dx=gdx, dy=bdy, detector=detector)
    sy1 = max(890, min(960, 928 + ndy))
    sy2 = sy1 + 40
    strips=tuple(cut(gray,x-60,sy1,x+80,sy2) for x in CARD)
    ext_strips=tuple(cut(gray,x-60,sy1,x+80,min(1004,sy1+50)) for x in CARD)
    mats=[cut(gray,x-60,810,x+60,916) for x in CARD]
    lows=[cut(gray,x-60,min(996,sy2),x+80,1004) for x in CARD]

    def _is_occupied_card(mat, name_ext, low):
        mat_m = cv.mean(mat)[0]
        if mat_m > 125:
            return True
        letters = name_ext[6:min(name_ext.shape[0], 46), 6:97]
        pol, _, p50, p98 = _stripe_polarity(letters)
        # 浅底深字卡（可露希尔/含压暗）或深底白字卡（默认终端/乌萨斯，含压暗），排除乌萨斯空槽暗灰双头鹰占位图（p98<=112 无白字）
        # 以及 1 本最左空黑区停着白色鼠标指针（mat_m<50 且 low_p98<58，无卡体无底边）。
        low_p98 = float(np.percentile(low, 98)) if low.size else 0.0
        # 金色三选一的双头鹰海报也能亮到 108。鹰翼在上方，名条中下部没有深字或白字。
        if (90 <= mat_m and 110 <= p50 <= 145 and p98 - p50 < 22 and low_p98 < 105
                and np.count_nonzero(letters[16:26] < p50 - 35) < 12):
            return False
        if mat_m > 105:
            return True
        if p98 >= 118 and p50 >= 112:
            return True
        if pol == "dark" and p98 >= 125 and (p98 - p50) >= 40 and (mat_m >= 50 or low_p98 >= 58):
            return True
        if mat_m > 58 and (p98 >= 125 or cv.mean(name_ext)[0] > 110 or low_p98 >= 122):
            return True
        return False

    occupied_cards=tuple(_is_occupied_card(mat, name_ext, low) for mat, name_ext, low in zip(mats, ext_strips, lows))
    polarities = [
        _stripe_polarity(name_ext[6:min(name_ext.shape[0], 46), 6:97])[0]
        for name_ext, used in zip(ext_strips, occupied_cards) if used
    ]
    skin = "dark" if (polarities and polarities.count("dark") > len(polarities) // 2) else "light"
    def settled_card(x, name_ext):
        # 购买确认层会覆盖卡名条并改变文字重心与底边颜色，优先放行以便控制器立刻识别「确认购买」并触发快速取消自愈。
        if is_confirm_patch(cut(frame, x-60, sy1, x+80, sy2)):
            return True
        # 若用户通过手动校位指定了卡名垂直偏移 ndy，换算回标准 928 基准校验停稳。
        if not stripe_position(name_ext, y_base=928, calibrated=calibrated):
            return False
        bot_mean = cv.mean(cut(gray, x-60, 1000, x+80, 1004))[0]
        # 手动校位偏上时卡片浅色底缘可能落入 1000..1004，放宽至 <168（纯白卡名上滑残影 >185 仍被严格拦截）
        return bot_mean < (168 if calibrated else 145)
    at_base=tuple(not used or settled_card(x,name_ext)
                  for x,name_ext,used in zip(CARD,ext_strips,occupied_cards))
    # 缩小只用于快速对比，姓名识别和终检单独用原图。
    masks=[cv.resize(mat,(18,16),interpolation=cv.INTER_AREA) for mat in mats]
    # 装备变化检测和免点采样均收紧到上半核心区（避开下方备战区干员头饰与阶位牌），并同步采左上角阶位牌。
    g_xs = gear_coords(gdx)
    gy_ico1, gy_ico2 = max(440, 526 + bdy), max(480, 566 + bdy)
    gy_bdg1, gy_bdg2 = max(440, 450 + bdy), max(468, 478 + bdy)
    gear_icons=tuple(cv.resize(cut(gray,x-18,gy_ico1,x+22,gy_ico2),(24,24),interpolation=cv.INTER_AREA)
                     for x in g_xs)
    gear_patches=(tuple(cv.resize(cut(frame,x-18,gy_ico1,x+22,gy_ico2),(34,38),interpolation=cv.INTER_AREA).copy()
                        for x in g_xs) if any(v==1 for v in gear) else ())
    gear_badges=(tuple(cv.resize(cut(frame,x-58,gy_bdg1,x-33,gy_bdg2),(22,24),interpolation=cv.INTER_AREA).copy()
                       for x in g_xs) if any(v==1 for v in gear) else ())
    # 仅取卡名文字区参与静止判定，避开卡片右下角持续旋转的四角星特效；深底默认皮肤同步覆盖到 974 避免漏掉中文字底行。
    motion_strips=[
        (es[10:min(es.shape[0], 46), 6:98] if skin == "dark" and es.shape[0] >= 46 else s[4:37, 6:98])
        for s, es in zip(strips, ext_strips)
    ]
    sig=Signature(
        cv.resize(np.vstack(motion_strips),(420//6,120),interpolation=cv.INTER_AREA),
        np.vstack(masks),gear_icons,occupied_cards,
        tuple(a.copy() for a in strips),at_base,
        () if all(at_base) else tuple(cut(gray,x-60,928,x+80,1004).copy() for x in CARD),
        tuple(cut(gray,x+29,751,x+54,777).copy() for x in CARD),
        cut(gray,1559,750,1612,776).copy(),
        gear_patches=gear_patches,
        gear_badges=gear_badges,
        skin=skin,
    )
    aligned=any(occupied_cards) and all(at_base) and not bench_uncertain(bench, watch_slots)
    return sig, aligned, bench, gear


def _name_metrics(a_nm, b_nm):
    fa=a_nm.reshape(6,-1).astype(np.float32)
    fb=b_nm.reshape(6,-1).astype(np.float32)
    ma,mb=fa.mean(axis=1),fb.mean(axis=1)
    ca,cb=fa-ma[:,None],fb-mb[:,None]
    denom=np.linalg.norm(ca,axis=1)*np.linalg.norm(cb,axis=1)
    flat_same=np.where(np.abs(ma-mb)<5.0,1.0,0.0)
    ncc=np.where(denom>1e-3,(ca*cb).sum(axis=1)/np.maximum(denom,1e-3),flat_same)
    return ncc,ma,mb


def _change_metrics(old, new):
    """静止判断和换卡判断共用同一份亮度、文字、立绘证据。"""
    ncc,ma,mb=_name_metrics(old.name_motion,new.name_motion)
    oa=np.asarray(old.active,dtype=bool)
    na=np.asarray(new.active,dtype=bool)
    both = oa & na
    delta = (new.pictures.astype(np.float32) - old.pictures).reshape(6, -1)
    pic = np.abs(delta).mean(axis=1)
    # 悬停时立绘也可整块升亮；去掉均匀亮差后仍有大变化才是换图。
    texture = np.abs(delta - delta.mean(axis=1, keepdims=True)).mean(axis=1)
    replaced = both & (pic > 18) & (texture > 18)
    diff = np.abs(ma - mb)
    drop = (np.minimum(ma, mb) < 155) & (diff > 22)
    huge = diff > 55
    # 金光会抬高背景，笔画相对变淡。真实淡出则暗帧的笔画对比度也跟着降低。
    # 先统计大幅变化的全部槽位，再逐张核验。四张以上不豁免，即使文字完全一致。
    dark = old.skin == new.skin == "dark"
    varying = both & (diff > 22)
    glow_cnt = np.count_nonzero(varying)
    if dark and glow_cnt >= 4:
        drop |= varying
    # 其他槽立绘大幅变化时也不豁免，防止压暗恰好抵消该槽名条上的金光。
    elif dark and 1 <= glow_cnt <= 3 and not np.any(both & (pic > 18)):
        sa = old.name_motion.reshape(6, -1).std(axis=1)
        sb = new.name_motion.reshape(6, -1).std(axis=1)
        contrast_ok = np.where(ma < mb, sa >= .90 * sb, sb >= .90 * sa)
        # 深底名条 938..974 被压成 20 行。前 12 行覆盖乌萨斯文字，避开底部流光装饰线。
        # 实拍锡人整条相关度仅 .921，但文字区 .973。整条明显换字时仍按原判定拦截。
        ink_a = old.name_motion.reshape(6, 20, -1)[:, :12]
        ink_b = new.name_motion.reshape(6, 20, -1)[:, :12]
        ink_ncc, _, _ = _name_metrics(ink_a, ink_b)
        glow = (both & (drop | huge) & (ncc >= .88) & (ink_ncc >= .93) & (pic <= 8) & contrast_ok
                & (np.maximum(ma, mb) >= 145) & np.asarray(old.at_base) & np.asarray(new.at_base))
        ncc = np.where(glow, ink_ncc, ncc)
        drop &= ~glow
        huge &= ~glow
    names = (oa != na) | (both & ((ncc < .88) | drop | huge))
    picture_change = np.count_nonzero(both & (pic > 18)) >= 3
    changed = names.any() or replaced.any() or picture_change
    # 深底半透皮肤略放宽，避免背景粒子透光造成轻微抖动。
    tolerance = .072 if "dark" in (old.skin, new.skin) else .055
    structure = np.maximum(0.0, 1.0 - ncc) / tolerance
    brightness = np.where(drop, diff / 10.0, np.where(huge, diff / 20.0, 0.0))
    scores = np.where(both, np.maximum(structure, brightness), 0.0)
    scores[(oa != na) | replaced] = 10.0
    # 暗底整店淡出时，立绘可能已达判变线而名条仍未过线，不能同时报静止。
    if dark and picture_change:
        scores[both] = np.maximum(scores[both], pic[both] / 18.0)
    return names, bool(changed), float(scores.max())


def _name_changed_mask(old, new):
    return _change_metrics(old, new)[0]


def motion(a, b):
    if a.signature is None or b.signature is None or a.kind!=b.kind:
        return float("inf")
    return _change_metrics(a.signature, b.signature)[2]


def changed(a, b):
    if a.signature is None or b.signature is None:
        return False
    old,new=a.signature,b.signature
    if old.active!=new.active:
        return True
    return _change_metrics(old, new)[1]


def full_refresh_landed(a, b):
    """判定新卡已完整落稳（兜底漏捕 83ms 上滑帧的情况，兼容 1~3 本 4~5 卡与 4~6 本 6 卡商店）。

    要求真实 Signature、至少 4 槽有卡且全部落稳在底线，且至少 3 槽（4 卡店至少 2 槽）同时满足：
    空槽补满，或名条结构显著变化（NCC<0.84 且 pic_d>14，或深色低对比卡 NCC<0.72 且 pic_d>8）。
    """
    if a is None or b is None:
        return False
    old, new = a.signature, b.signature
    if not (isinstance(old, Signature) and isinstance(new, Signature)):
        return False
    new_active_cnt = sum(1 for v in new.active if v)
    if not (b.kind == "shop" and b.enabled and b.aligned and new_active_cnt >= 4 and all(new.at_base)):
        return False
    pic_d = cv.absdiff(old.pictures, new.pictures).reshape(6, -1).mean(axis=1)
    ncc, _, _ = _name_metrics(old.name_motion, new.name_motion)
    replaced = 0
    for i in range(6):
        if not old.active[i] and new.active[i]:
            replaced += 1
        elif old.active[i] and new.active[i] and (
            (ncc[i] < 0.84 and pic_d[i] > 14.0) or (ncc[i] < 0.72 and pic_d[i] > 8.0)
        ):
            replaced += 1
    need = 3 if new_active_cnt >= 5 else 2
    return replaced >= need


def choice_replaced(a, b):
    """判定免费三选一（3~5 号槽）确实切换成了全新一组选卡（连锁精锐合成），而非同一组三选一退场变暗。"""
    if a is None or b is None:
        return False
    old, new = a.signature, b.signature
    if not (isinstance(old, Signature) and isinstance(new, Signature)):
        return False
    if not (b.kind == "choice" and b.aligned):
        return False
    pic_d = cv.absdiff(old.pictures, new.pictures).reshape(6, -1).mean(axis=1)
    ncc, _, _ = _name_metrics(old.name_motion, new.name_motion)
    replaced = 0
    for i in (3, 4, 5):
        if not old.active[i] and new.active[i]:
            replaced += 1
        elif old.active[i] and new.active[i] and ncc[i] < 0.85 and pic_d[i] > 14.0:
            replaced += 1
    return replaced >= 2


def gear_changed(a, b, slot):
    if a.gear[slot]!=b.gear[slot]:
        return True
    if b.gear[slot]==0:
        return False
    if a.signature is None or b.signature is None:
        return True
    before,after = a.signature.gear_icons[slot],b.signature.gear_icons[slot]
    # 忽略图标下沿的干员头饰。对齐取样横向抖动后仍有明显差异才算换件。
    before, after = before[:20], after[:20]
    if cv.mean(cv.absdiff(before,after))[0]>16.0:
        if min(cv.mean(cv.absdiff(before[:,1:], after[:,:-1]))[0],
               cv.mean(cv.absdiff(before[:,:-1], after[:,1:]))[0]) > 16.0:
            return True
    ab,bb = a.signature.gear_badges,b.signature.gear_badges
    if len(ab)==5 and len(bb)==5:
        # 同一角标微移时边缘像素一增一减，整体颜色基本不变。保留单通道真变色检测。
        return any(abs(x-y) > 32 for x,y in zip(cv.mean(ab[slot])[:3], cv.mean(bb[slot])[:3]))
    return False


def slot_changed(a,b,i):
    """买后只看选中的那张。旁边卡片的变化不能证明本次购买。"""
    left,right=a.signature,b.signature
    if left is None or right is None or not 0<=i<6:
        return False
    if not left.active[i]:
        return False
    if not right.active[i]:
        return True
    section=slice(i*16,(i+1)*16)
    pict=cv.mean(cv.absdiff(left.pictures[section],right.pictures[section]))[0]
    return bool(pict>18 and _name_changed_mask(left,right)[i])


def price_changed(a,b,i):
    """买前同格检验，价格区动了或看不清都不能点。"""
    left,right=a.signature,b.signature
    if left is None or right is None or not 0<=i<6:
        return True
    if not left.active[i] or not right.active[i]:
        return True
    return cv.mean(cv.absdiff(left.costs[i],right.costs[i]))[0]>10.0


def empty_shop(scene, *, watch_slots=None):
    # 绝不把空白退场帧当作刷新完成。仅供买走最后一张后的落位核验。
    sig=scene.signature
    return (scene.kind=="shop" and scene.enabled and sig is not None
            and not any(sig.active) and not bench_uncertain(scene.bench, watch_slots))


def _low_offset(strip):
    # 兼容浅底深字与深底白字卡片上滑检测：低位姓名应有两条底色留白夹住一行高对比笔画。
    area=strip[:,6:97]
    pol, _, p50, p98 = _stripe_polarity(area[13:] if area.shape[0] > 20 else area)
    if pol == "dark":
        if p98 < 130.0 or (p98 - p50) < 45.0:
            return None
        stroke_th = max(125.0, p50 + (p98 - p50) * 0.45)
        bg_th = p50 + (p98 - p50) * 0.30
        ink = (area > stroke_th).sum(axis=1)
        bg = (area < bg_th).sum(axis=1)
        best = (11, None)
        for dy in range(6, 40):
            first = 13 + dy
            last = first + 18
            if last > area.shape[0] - 2 or bg[first - 4] < 75 or bg[last + 1] < 75:
                continue
            row = ink[first:last]
            count = np.count_nonzero((row > 2) & (row < 78))
            if count >= 12 and count >= best[0]:
                best = (count, dy)
        return best[1]
    light_level=cv.minMaxLoc(area)[1]
    if light_level<118 or cv.mean(strip[-4:])[0]<max(35,light_level*0.18):
        return None
    dark=(area<light_level*0.56).sum(axis=1)
    light=(area>light_level*0.66).sum(axis=1)
    best=(11,None)
    for dy in range(6,40):
        first=13+dy
        last=first+18
        if light[first-4]<75 or light[last+1]<75:
            continue
        row=dark[first:last]
        count=np.count_nonzero((row>2)&(row<78))
        if count>=12 and count>=best[0]:
            best=(count,dy)
    return best[1]


def rising(scene):
    sig=scene.signature
    if sig is None or not sig.sliding or scene.aligned:
        return False
    if sig.offsets is None:
        sig.offsets=tuple(_low_offset(strip) if active else None
                          for active,strip in zip(sig.active,sig.sliding))
    return sum(d is not None for d in sig.offsets)>=2


def money_changed(a,b):
    if a.signature is None or b.signature is None:
        return True
    delta=cv.absdiff(a.signature.money_strip,b.signature.money_strip)
    return cv.countNonZero(cv.inRange(delta,35,255))>=14


def bench_elite_hints(frame, *, dx=0, dy=0):
    """根据待部署区干员肩侧的高饱和亮金光晕粗筛精锐（'elite' / 'unsure' / 'normal'），排除沙漠黄沙地砖误报。"""
    hints = []
    by = int(dy)
    y1, y2 = max(440, 590 + by), min(1004, 650 + by)
    for x in bench_coords(dx):
        left = cut(frame, x - 42, y1, x - 16, y2)
        right = cut(frame, x + 16, y1, x + 42, y2)
        gold = 0
        for patch in (left, right):
            hsv = cv.cvtColor(patch, cv.COLOR_BGR2HSV)
            # 沙漠/峡谷黄沙地砖饱和度较低（S<=145），仅统计精锐专属的高饱和亮金光晕（S>=165, V>=220）
            gold += cv.countNonZero(cv.inRange(hsv, (18, 165, 220), (35, 255, 255)))
        if gold >= 450:
            hints.append("elite")
        elif gold >= 220:
            hints.append("unsure")
        else:
            hints.append("normal")
    return tuple(hints)


def detail_has_e2_emblem(full_image):
    """通过左侧干员详情面板中固定的 2D 精英化双翼徽标判定是否具有精英 2 图标（需再配合等级 >= 20 区分高阶普通 LV1 与精锐 LV50+）。

    实测（720p/1080p/1440p，不受地图、皮肤与干员发色干扰）：
    - 精英 1（单 V 翼）：white≈100..105, span_y≈13..14, top<=8, bot<=58；
    - 精英 2（双翼+星芒）：white≈174..230, span_y≈19..21, top>=22, bot>=85。
    """
    if full_image is None or getattr(full_image, "ndim", 0) != 3 or full_image.shape[2] < 3:
        return None
    h, w = full_image.shape[:2]
    if w < 160 or h < 120:
        return None
    try:
        x1, y1 = native_left((w, h), 72, 315)
        x2, y2 = native_left((w, h), 116, 358)
    except ValueError:
        x1, y1 = round(72 * w / 1680), round(315 * h / 1004)
        x2, y2 = round(116 * w / 1680), round(358 * h / 1004)
    if x2 <= x1 + 4 or y2 <= y1 + 4:
        return None
    patch = cv.resize(full_image[y1:y2, x1:x2, :3], (44, 43), interpolation=cv.INTER_AREA)
    hsv = cv.cvtColor(patch, cv.COLOR_BGR2HSV)
    white = (hsv[:, :, 2] >= 180) & (hsv[:, :, 1] <= 60)
    cnt = int(np.count_nonzero(white))
    ys = np.where(white.sum(axis=1) >= 4)[0]
    span_y = int(ys[-1] - ys[0] + 1) if len(ys) >= 2 else 0
    top_w = int(np.count_nonzero(white[:18, :]))
    bot_w = int(np.count_nonzero(white[24:, :]))
    if cnt >= 140 and span_y >= 17 and top_w >= 14 and bot_w >= 70:
        return True
    # 双翼在过场变暗时可能只剩下半部。弱双翼、空白或残缺都交给上层补帧，
    # 只有清楚的单翼才可直接判普通，不能拿调低阈值后的图直接认精锐。
    dim = (hsv[:, :, 2] >= 140) & (hsv[:, :, 1] <= 60)
    dim_ys = np.flatnonzero(dim.sum(axis=1) >= 4)
    # 单翼应在徽标中段，左右都有翼尖。整条黑遮挡也不能当空白背景。
    dark = hsv[:, :, 2] < 8
    if (cnt >= 60 and 11 <= span_y <= 16 and 16 <= ys[0] and ys[-1] <= 32
            and dim_ys[-1] - dim_ys[0] < 16
            and white[:, :16].sum() >= 10 and white[:, 26:].sum() >= 10
            and not dark.all(axis=1).any() and not dark.all(axis=0).any()):
        return False
    return None


detail_is_elite = detail_has_e2_emblem
