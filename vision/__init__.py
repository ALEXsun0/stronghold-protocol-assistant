"""商店、整备区和装备栏的只读识别。图像为 BGR，格号从 0 开始。"""
import re
import cv2 as cv
import numpy as np

from contracts import Scene

from .cache import Templates
from . import probe
from .features import (bench_elite_hints, buttons, changed, choice_replaced, detail_has_e2_emblem,
                       full_refresh_landed, gear_changed, inspect_frame, is_confirm_patch,
                       is_zero, motion, price_changed, shop_disabled_buttons, slot_changed,
                       empty_shop, rising, money_changed)
from .geometry import (CARD, active_viewport, band, compute_affine, cut, detect_active_viewport,
                       detect_bench_dx, detect_gear_dx, extract_bench_ref, get_shop_calibration,
                       native, normalize, point, refresh_button, screen_part, set_shop_calibration,
                       shop_toggle, upgrade_button)
from .occupancy import BadgeStructureDetector, OccupancyDetector, bench_uncertain, get_default_detector
from .recognition import reader
from .prefetch import Prefetch

__all__ = ["Vision", "OccupancyDetector", "BadgeStructureDetector", "active_viewport", "band",
           "compute_affine", "detect_active_viewport", "get_shop_calibration", "native", "point",
           "refresh_button", "set_shop_calibration", "shop_toggle", "upgrade_button"]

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
    x1, y1 = native((w, h), 470, y0)
    x2, y2 = native((w, h), 1200, y0 + k)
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
    for base, count in ((532.5, 7), (556.5, 7), (603.75, 6)):
        for shift in range(-2, 3):
            xs = [base + shift + idx * 94.5 for idx in range(count)]
            score = sum(
                max(0.0, float(resp[int(round(cx - 508))]) - thr)
                for cx in xs
                if 0 <= int(round(cx - 508)) < len(resp)
            )
            if score > best_score:
                best_score, best_xs = score, xs
    return best_xs if best_score > 0.0 else default_xs


def _number(pair, limit):
    text,score=pair
    if score>=0.94 and 0<len(text)<=limit and text.isascii() and text.isdecimal():
        return int(text)
    return None


def _native_rect(image, origin, size, left, top, right, bottom):
    ox, oy = origin
    x1, y1 = native(size, left, top)
    x2, y2 = native(size, right, bottom)
    return image[max(0, y1 - oy):min(image.shape[0], y2 - oy),
                 max(0, x1 - ox):min(image.shape[1], x2 - ox), :3]


def _native_slot(image, origin, size, slot):
    x = CARD[slot]
    return _native_rect(image, origin, size, x - 50, 933, x + 72, 965)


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
    def _can_sync_dx(frame):
        """仅在底板未被遮挡且未弹出「确认购买/左侧详情暗幕」的干净画面上才允许刷新地图水平偏移 dx。"""
        gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
        strip = cut(gray, 270, 709, 1210, 742)
        if strip.size == 0 or np.count_nonzero(np.abs(np.diff(strip.mean(axis=1))) > 4.0) < 3:
            return False
        for x in CARD:
            if is_confirm_patch(cut(frame, x - 60, 928, x + 80, 968)):
                return False
        return True

    def _sync_bench_dx(self, frame):
        if self.manual_dx:
            return self.bench_dx
        dx = detect_bench_dx(frame)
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
        dx = self._sync_bench_dx(frame)
        learned = []
        for slot in slots:
            idx = int(slot) - 1
            if 0 <= idx < 10:
                self.bench_bg[idx] = extract_bench_ref(frame, idx, dx=dx)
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

    def detail(self, full_image):
        return reader().detail(full_image)

    def detail_is_elite(self, full_image):
        """结合「精英 2 双翼徽标 + 等级 ≥ 20」精准判定精锐：排除低阶普通（精英 1 LV55）与高阶普通（精英 2 LV1）。"""
        if not detail_has_e2_emblem(full_image):
            return False
        size = full_image.shape[1::-1]
        lv_crop = _native_rect(full_image, (0, 0), size, 132, 318, 196, 362)
        if lv_crop.size == 0:
            return False
        txt, sc = reader().batch([lv_crop])[0]
        digits = "".join(ch for ch in str(txt) if ch.isdigit())
        if not digits or sc < 0.65:
            return False
        return int(digits) >= 20

    def elite_hints(self, image, *, origin=(0, 0), size=None):
        size = tuple(size) if size is not None else image.shape[1::-1]
        frame = normalize(image, origin, size)
        dx = self._sync_bench_dx(frame)
        return bench_elite_hints(frame, dx=dx)

    def shop_collapsed(self, full_image):
        # 兼容可露希尔（左对齐“展开▾”）与乌萨斯/终端（右对齐“◀展开”）。
        size = full_image.shape[1::-1]
        crop = _native_rect(full_image, (0, 0), size, 1515, 915, 1615, 955)
        word, score = reader().batch([crop])[0]
        if "展开" in word and score >= 0.85:
            return True
        if not word or score < 0.85:
            tight = _native_rect(full_image, (0, 0), size, 1515, 918, 1588, 952)
            word2, score2 = reader().batch([tight])[0]
            return "展开" in word2 and score2 >= 0.85
        return False

    def shop_tier(self, full_image):
        """读取商店本数（1..6）和当前升级费用（兼容 4~6 本最左侧与 1~3 本右移的升级按钮）。"""
        size = full_image.shape[1::-1]
        for cx in (242, 432, 622):
            lvl_c1 = _native_rect(full_image, (0, 0), size, cx - 27, 822, cx + 28, 860)
            lvl_c2 = _native_rect(full_image, (0, 0), size, cx - 37, 815, cx + 40, 862)
            cost_c = _native_rect(full_image, (0, 0), size, cx - 24, 745, cx + 24, 782)
            word_c = _native_rect(full_image, (0, 0), size, cx - 46, 895, cx + 48, 932)
            res = reader().batch([lvl_c1, lvl_c2, cost_c, word_c])
            level = None
            for txt, sc in (res[0], res[1]):
                clean = txt.strip().upper().replace("1", "I")
                if clean in _ROMAN_LEVEL and sc >= 0.82:
                    level = _ROMAN_LEVEL[clean]
                    break
            word_txt, word_sc = res[3]
            if level is None and word_sc >= 0.85 and ("满" in word_txt or "MAX" in word_txt.upper()):
                level = 6
            if level is None and not (word_sc >= 0.85 and "升" in word_txt):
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
            num_crops.append(_native_rect(full_image, (0, 0), size, cx_i - 22, 123, cx_i + 22, 146))
            name_crops.append(_native_rect(full_image, (0, 0), size, cx_i - 40, 143, cx_i + 40, 169))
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
            # 单位数（0/7/8）易被两侧圆环弧线干扰，收窄至 cx±13 精准复读一次。
            tight = [
                _native_rect(full_image, (0, 0), size, round(xs[idx]) - 13, 123, round(xs[idx]) + 13, 146)
                for idx, _ in retry_idx
            ]
            for (_, bname), (nt2, ns2) in zip(retry_idx, r.batch(tight)):
                val2 = _parse_stack(nt2, ns2)
                if val2 is not None:
                    found[bname] = val2
        return found

    @staticmethod
    def _is_free_word(word, score):
        if score < 0.90:
            return False
        cleaned = str(word or "").strip().upper().replace(" ", "")
        if cleaned == "FREE":
            return True
        # 兼容不同皮肤/分辨率下将右侧「x1 / ×1 / x2」一并裁入 FREE 框的情况（仍严格拒判无乘号的 FREE1 / FRE）
        return bool(re.fullmatch(r"FREE[X×*]\d{1,2}", cleaned))

    def _free(self, frame, size, fast, skin="light", raw_image=None, origin=(0, 0)):
        # 只看 FREE 标记，按相对背景的色彩/亮度差分筛字迹（不写死绿色，兼容任意换肤字色与等亮彩字），
        # 首次经 OCR 确认后再用模板极速匹配。
        patch=cut(frame,1536,632,1595,655)
        bg_bgr=np.median(patch.reshape(-1,3),axis=0).astype(np.int16)
        dist=np.abs(patch.astype(np.int16)-bg_bgr).max(axis=2)
        strokes=int(np.count_nonzero(dist >= 44))
        if not 45 <= strokes <= 900:
            return 0.0
        gray=cv.cvtColor(patch,cv.COLOR_BGR2GRAY)
        suffix = f"-{skin}" if skin and skin != "light" else ""
        key=f"free-{size[0]}x{size[1]}{suffix}"
        template=self.templates.get(key)
        if template is not None and template.shape==gray.shape:
            score=float(cv.matchTemplate(gray,template,cv.TM_CCOEFF_NORMED)[0,0])
            if score>=0.90:
                return score
            return 0.0
        if fast:
            return 0.0
        word,score=reader().batch([patch])[0]
        if self._is_free_word(word, score):
            self.templates.store(key,gray)
            return score
        # 兜底：部分皮肤或 UI 缩放下 FREE 标记略偏几像素时，扩大原生框（含 FREE x1 整体）复读一次
        if raw_image is not None:
            wide = _native_rect(raw_image, origin, size, 1515, 622, 1635, 662)
            if wide.size > 0 and wide.shape[:2] != patch.shape[:2]:
                w2, s2 = reader().batch([wide])[0]
                if self._is_free_word(w2, s2):
                    self.templates.store(key, gray)
                    return s2
        return 0.0

    def scan(self, image, *, origin=(0,0), size=None, targets=(), fast=False, balance=False, watch_slots=None):
        size=tuple(size) if size is not None else image.shape[1::-1]
        frame=normalize(image,origin,size)
        vp = active_viewport(size)
        enabled,gray_pair=buttons(frame)
        shop_disabled=(not enabled and not gray_pair and shop_disabled_buttons(frame))
        cand_dx, cand_gdx, syncing = self.bench_dx, self.gear_dx, False
        if (enabled or gray_pair or shop_disabled) and not self.manual_dx:
            if (not fast or not self._dx_synced) and self._can_sync_dx(frame):
                cand_dx = detect_bench_dx(frame)
                cand_gdx = detect_gear_dx(frame, cand_dx)
                syncing = True
        sig,aligned,bench,gear=inspect_frame(
            frame,
            bench_bg=self.bench_bg if self.bench_bg else None,
            bench_dx=cand_dx,
            gear_dx=cand_gdx,
            detector=self.detector,
            watch_slots=watch_slots,
        )
        self.last_diag = {
            "client_size": [int(size[0]), int(size[1])],
            "viewport": [int(v) for v in vp],
            "ratio": round(size[0] / size[1], 3) if size[1] else 0.0,
            "buttons_enabled": bool(enabled),
            "buttons_gray": bool(gray_pair),
            "buttons_shop_disabled": bool(shop_disabled),
            "active": list(sig.active),
            "at_base": list(sig.at_base),
            "skin": sig.skin,
            "unread_slots": [],
            "fail_reason": "",
        }
        if syncing and bench.count(-1) <= 1 and any(sig.active) and all(sig.at_base[2:]):
            if abs(cand_dx - self.bench_dx) > 12:
                self.bench_bg.clear()
            self.bench_dx = cand_dx
            self.gear_dx = cand_gdx
            self._dx_synced = True
        scene=Scene(signature=sig,aligned=aligned,bench=bench,gear=gear,enabled=enabled)
        if enabled or shop_disabled:
            if shop_disabled and any(sig.active) and all(
                is_zero(cut(frame, CARD[i] + 27, 747, CARD[i] + 60, 781))
                for i, act in enumerate(sig.active) if act
            ):
                scene.aligned=False
                return scene
            scene.kind="shop"
            scene.free=self._free(frame,size,fast,skin=sig.skin,raw_image=image,origin=origin) if enabled else 0.0
            if sig.gear_patches:
                eq = list(self.templates.match_gear(sig.gear_patches, gear, name="盟约之币", badges=sig.gear_badges))
                for gname in ("信标", "拟态物质"):
                    if any(f == 1 and not n for f, n in zip(gear, eq)):
                        g_eq = self.templates.match_gear(sig.gear_patches, gear, name=gname, badges=sig.gear_badges)
                        for idx in range(5):
                            if not eq[idx] and g_eq[idx]:
                                eq[idx] = g_eq[idx]
                scene.equipment = tuple(eq)
        elif (gray_pair
              and not sig.active[2]
              and (int(sig.active[0]) + int(sig.active[1])) <= 1
              and sig.active[3:] in ((True, True, True), (False, True, True))
              and all(is_zero(cut(frame, CARD[i] + 27, 747, CARD[i] + 60, 781))
                      for i in range(3, 6) if sig.active[i])):
            upgrade_slots = [i for i in (0, 1) if sig.active[i]]
            ok_choice = True
            if upgrade_slots:
                u = upgrade_slots[0]
                if sig.at_base[u]:
                    ok_choice = False
                elif not fast:
                    up_crop = _native_rect(image, origin, size, CARD[u] - 46, 895, CARD[u] + 48, 932)
                    wtxt, wsc = reader().batch([up_crop])[0]
                    ok_choice = wsc >= 0.85 and ("升" in wtxt or "满" in wtxt)
                else:
                    up_band = cv.cvtColor(cut(frame, CARD[u] - 46, 895, CARD[u] + 48, 932), cv.COLOR_BGR2GRAY)
                    ok_choice = float(cv.meanStdDev(up_band)[1].item()) >= 12.0
            if not ok_choice:
                scene.aligned = False
                return scene
            if upgrade_slots:
                sig.active = (False, False, False, *sig.active[3:])
                sig.at_base = (True, True, True, *sig.at_base[3:])
                scene.aligned = any(sig.active) and all(sig.at_base) and not bench_uncertain(scene.bench, watch_slots)
            scene.kind = "choice"
            scene.prices = tuple(0 if v else None for v in sig.active)
        else:
            scene.aligned=False
            self.last_diag["fail_reason"] = (
                f"未检测到游戏内「冻结 / 刷新」按钮（当前窗口 {size[0]}×{size[1]}，"
                "请确认官方 PC 端游戏停留在已展开的卫戍备战商店画面，且未使用安卓模拟器）"
            )
            return scene

        active=[i for i,v in enumerate(sig.active) if v]
        cards,cached=self.templates.match(sig,size,targets,fast)
        confirm=[i for i in active if is_confirm_patch(cut(frame,CARD[i]-60,928,CARD[i]+80,968))]
        for i in confirm:
            cards[i]="确认购买"
        early=None
        if targets and not cached and scene.kind=="shop" and len(active)==6 and not confirm:
            if fast and rising(scene):
                self.prefetch.submit(frame,sig.offsets)
            if scene.aligned:
                early=self.prefetch.peek(sig)
        if fast:
            if (scene.kind == "shop" and not scene.aligned
                    and self._upgrade_slot in (0, 1)
                    and sig.active[self._upgrade_slot]
                    and not sig.at_base[self._upgrade_slot]):
                u = self._upgrade_slot
                sig.active = tuple(False if idx <= u else v for idx, v in enumerate(sig.active))
                sig.at_base = tuple(True if idx <= u else v for idx, v in enumerate(sig.at_base))
                scene.aligned = any(sig.active) and all(sig.at_base) and not bench_uncertain(scene.bench, watch_slots)
            scene.cards=tuple(early or cards)
            return scene
        self.prefetch.invalidate()
        # 免费三选一必须读全。普通商店的缓存不全、命中可疑时，先用已见非目标内存缓存消掉熟卡，只对生面孔跑 OCR。
        if scene.kind=="choice" or not cached or confirm:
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
                        known_hits=self.templates.match_known(sig,size,need_ocr,exclude=targets)
                        for i,kname in known_hits.items():
                            cards[i]=kname
                    to_read=[i for i in active if not cards[i]]
                else:
                    to_read=[i for i in active if i not in confirm]
                if to_read:
                    names=reader().names([_native_slot(image,origin,size,i) for i in to_read])
                    for i,name in zip(to_read,names):
                        cards[i]=name
            # 有卡却未读清，不能当作没有目标直接刷新。只补读失败的卡，
            # 缓存完整且正常未命中的快路径不受影响。
            unclear=[i for i in active if not cards[i]]
            if unclear and not confirm and scene.kind=="shop":
                crops=[cv.convertScaleAbs(_native_slot(image,origin,size,i),
                                          alpha=1.15,beta=-12) for i in unclear]
                for i,name in zip(unclear,reader().names(crops)):
                    cards[i]=name
            # 1~3 本商店只有 4~5 张卡，升级按钮会右移占据 1 号或 2 号槽（钱够升级时快捷键标 [G] 也可能被 OCR 读成 'G'）；识别为「升级」按钮时不误判为卡槽。
            if scene.kind == "shop" and not confirm:
                low_unclear = [
                    i for i in active
                    if i in (0, 1) and (not cards[i] or cards[i] in ("G", "g") or not sig.at_base[i])
                ]
                if low_unclear:
                    up_crops = [_native_rect(image, origin, size, CARD[i] - 46, 895, CARD[i] + 48, 932) for i in low_unclear]
                    up_pairs = reader().batch(up_crops)
                    ignored = {
                        i for i, (wtxt, wsc) in zip(low_unclear, up_pairs)
                        if wsc >= 0.85 and ("升" in wtxt or "满" in wtxt)
                    }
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
            elif scene.kind == "shop" and self._upgrade_slot in (0, 1) and cards[self._upgrade_slot]:
                self._upgrade_slot = None
            unread = [i + 1 for i in active if not cards[i]]
            if unread:
                scene.kind="unknown"
                scene.aligned=False
                scene.enabled=False
                scene.free=0.0
                self.last_diag["unread_slots"] = unread
                self.last_diag["fail_reason"] = (
                    f"商店第 {'、'.join(str(x) for x in unread)} 槽卡名未能读清"
                    f"（窗口 {size[0]}×{size[1]}，请点「查看识别框」核对绿框是否套在卡名上）"
                )
            elif not all(sig.at_base):
                bad_base = [i + 1 for i, ok in enumerate(sig.at_base) if not ok]
                self.last_diag["fail_reason"] = (
                    f"商店第 {'、'.join(str(x) for x in bad_base)} 槽卡片尚未停稳或位置偏移"
                    f"（窗口 {size[0]}×{size[1]}，请点「查看识别框」检查绿框位置）"
                )
            if scene.aligned and not confirm:
                self.templates.learn(sig,size,targets,cards)
                if scene.kind=="shop" and targets:
                    self.templates.learn_known(sig,size,targets,cards)
        scene.cards=tuple(cards)
        if scene.kind=="shop":
            # 仅命中目标才需要价格。只读预览（没有 targets）显示所有价格。
            wanted=[i for i in active if not targets or cards[i] in targets]
            prices=[None]*6
            if wanted:
                digits=reader().batch([_native_rect(image,origin,size,CARD[i]+29,751,CARD[i]+54,777) for i in wanted])
                for i,pair in zip(wanted,digits):
                    prices[i]=_number(pair,1)
            scene.prices=tuple(prices)
        if balance:
            # 略留上下边距（1440p 约 49px 高，贴近 RapidOCR 48px 识别输入），左右贴内框避开右侧圆角装饰。
            patch=_native_rect(image,origin,size,1558,746,1612,780)
            key=patch.tobytes()
            if self._last_money is not None and self._last_money[0]==key:
                scene.money=self._last_money[1]
            else:
                raw_money=reader().batch([patch])[0]
                scene.money=_number(raw_money,4)
                if scene.money is None and raw_money[0] in ("O","o") and raw_money[1]>=0.85:
                    scene.money=0
                if scene.money is None:
                    # 余额为 1 等极细单字时暗底或浅底纹理容易干扰 OCR，按背景明暗自适应二值化复读一次。
                    gray=cv.cvtColor(patch,cv.COLOR_BGR2GRAY)
                    if float(cv.mean(gray)[0]) > 130.0:
                        _,bw=cv.threshold(gray,115,255,cv.THRESH_BINARY)
                        inv=bw
                    else:
                        _,bw=cv.threshold(gray,150,255,cv.THRESH_BINARY)
                        inv=255-bw
                    retry_money=reader().batch([cv.cvtColor(inv,cv.COLOR_GRAY2BGR)])[0]
                    scene.money=_number(retry_money,4)
                    if scene.money is None and (
                        (retry_money[0] in ("O","o") and retry_money[1]>=0.85)
                        or (raw_money[0] in ("0","O","o") and raw_money[1]>=0.55
                            and retry_money[0] in ("0","O","o") and retry_money[1]>=0.40)
                    ):
                        scene.money=0
                self._last_money=(key,scene.money) if scene.money is not None else None
        return scene
