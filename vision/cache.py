"""本机小图缓存。离线检查传 None，杜绝把参考图写入项目。"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from time import time_ns

import cv2 as cv
import numpy as np

from .geometry import native


_WRITER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cache")


def _save(path, gray):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        encoded = cv.imencode(".png", gray)[1]
        with path.open("xb") as f:
            f.write(encoded)
    except (OSError, cv.error):
        # 不覆盖已有小图。缓存失败不影响本次核对。
        return False
    return True


class Templates:
    def __init__(self, folder):
        self.path = Path(folder) if folder is not None else None
        self.data = {}
        self.gear_data = {}
        # 仅驻留内存的非目标卡名条缓存（不落盘、不污染 self.data），彻底消除单目标缺模板时的 6 卡全量 OCR。
        self.known = OrderedDict()
        self._last_ambiguous = set()

    def get(self, key):
        if key not in self.data:
            value = None
            if self.path:
                try:
                    # 仅匹配精确键名 + 纯数字时间戳后缀（<key>-<ns>.png），严防默认键误加载带 -dark / -<cal_tag> 后缀的旧缓存！
                    prefix = key + "-"
                    matches = [
                        f for f in self.path.glob(prefix + "*.png")
                        if f.stem[len(prefix):].isdigit()
                    ]
                    if matches:
                        file = max(matches)
                        if file.stat().st_size < 1024*1024:
                            value = cv.imdecode(np.fromfile(file,dtype=np.uint8), cv.IMREAD_GRAYSCALE)
                except (OSError, ValueError, cv.error):
                    pass
            self.data[key] = value
        return self.data[key]

    def store(self, key, gray):
        self.data[key] = gray.copy()
        if self.path:
            _WRITER.submit(_save, self.path / f"{key}-{time_ns()}.png", self.data[key])

    @staticmethod
    def key(name, size=None, skin="light", cal_tag=""):
        ident = sha256(name.encode("utf-8")).hexdigest()
        if not size:
            return "manual-" + ident
        suffix = f"-{skin}" if skin and skin != "light" else ""
        ct = f"-{cal_tag}" if cal_tag else ""
        return f"name-{size[0]}x{size[1]}{suffix}{ct}-" + ident

    def remember(self, name, image):
        if not name or min(image.shape[:2]) < 6 or max(image.shape[:2]) > 640:
            raise ValueError("请在名字或金币周围留一点空白，框选一小块清晰画面")
        gray = cv.cvtColor(image,cv.COLOR_BGR2GRAY)
        if cv.meanStdDev(gray)[1].item()<12:
            raise ValueError("框选区域看不清，请重新框选")
        self.store(self.key(name),gray)

    def coins(self, image):
        icon = self.get(self.key("地面金币"))
        if icon is None or cv.meanStdDev(icon)[1].item()<12:
            return ()
        size = image.shape[1::-1]
        x,y = native(size,235,440)
        r,b = native(size,1305,702)
        gray = cv.cvtColor(image[y:b,x:r],cv.COLOR_BGR2GRAY)
        h,w = icon.shape
        if h>gray.shape[0] or w>gray.shape[1]:
            return ()
        scores=cv.matchTemplate(gray,icon,cv.TM_CCOEFF_NORMED)
        ys,xs=np.where((scores>0.96) & (scores==cv.dilate(scores,None)))
        if len(xs)>20:
            return ()
        return tuple((x+int(u)+w//2,y+int(v)+h//2) for u,v in zip(xs,ys))

    def match(self, signature, size, targets, fast, *, cal_tag=""):
        # 自动缓存覆盖整行文字，两侧留白，不在更长姓名中搜索单字。
        # 手选模板仅用于预判，稳定画面仍需 OCR。买前还会单槽核对。
        complete = bool(targets)
        found = [""]*6
        ambiguous = set()
        skin = getattr(signature, "skin", "light")
        strips = signature.sliding if fast and signature.sliding else signature.strips
        for name in targets:
            template = self.get(self.key(name, size, skin, cal_tag))
            if template is None or template.shape != (32,128) or float(template.std()) < 2.0:
                complete=False
                if not fast:
                    continue
                template=self.get(self.key(name))
                if template is None or float(template.std()) < 2.0:
                    continue
                w,h=round(template.shape[1]*1680/size[0]),round(template.shape[0]*1004/size[1])
                if not (6<=w<=140 and 6<=h<=40):
                    continue
                template=cv.resize(template,(w,h))
            for i,(slot,active) in enumerate(zip(strips,signature.active)):
                if not active:
                    continue
                confidence = cv.matchTemplate(slot,template,cv.TM_CCOEFF_NORMED).max()
                if confidence >= 0.93:
                    if found[i] and found[i]!=name:
                        complete=False
                        ambiguous.add(i)
                    found[i]=name
                elif confidence >= 0.82:
                    complete=False
                    ambiguous.add(i)
        self._last_ambiguous = ambiguous
        return found, complete

    @staticmethod
    def _ink_count(gray):
        sub = gray[:, :108]
        bg = float(np.median(sub))
        return float(np.count_nonzero(np.abs(sub.astype(np.int16) - int(bg)) > 50))

    @staticmethod
    def _known_bucket(size, skin, cal_tag=""):
        if not cal_tag:
            return size if not skin or skin == "light" else (size, skin)
        return (size, skin or "light", cal_tag)

    def match_known(self, signature, size, slots, exclude=(), *, cal_tag=""):
        """严格比对已见过的非目标卡名条（仅驻留内存），跳过重复 OCR；遇近似或目标排除项一律交回 OCR。"""
        skin = getattr(signature, "skin", "light")
        pool = self.known.get(self._known_bucket(size, skin, cal_tag))
        if not pool or not slots:
            return {}
        excl = set(exclude)
        hits = {}
        for i in slots:
            if i in self._last_ambiguous or not signature.active[i]:
                continue
            strip = signature.strips[i]
            slot_ink = self._ink_count(strip[4:36, 6:134])
            matched = None
            for name, (tpl, tpl_ink) in pool.items():
                if name in excl:
                    continue
                if tpl_ink > 0 and abs(slot_ink - tpl_ink) > max(48.0, tpl_ink * 0.28):
                    continue
                res = cv.matchTemplate(strip, tpl, cv.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv.minMaxLoc(res)
                if max_val < 0.965:
                    continue
                mx, my = max_loc
                sub = strip[my:my + 32, mx:mx + 128]
                if sub.shape != (32, 128):
                    continue
                if float(cv.absdiff(sub, tpl).mean()) > 7.5:
                    continue
                ink_ncc = float(cv.matchTemplate(sub[:, :108], tpl[:, :108], cv.TM_CCOEFF_NORMED)[0, 0])
                if ink_ncc >= 0.96:
                    matched = name
                    break
            if matched is not None:
                hits[i] = matched
                pool.move_to_end(matched, last=False)
        return hits

    def learn_known(self, signature, size, targets, cards, *, cal_tag=""):
        """将已通过正式 OCR 读清的非目标卡名条记住在内存 LRU 中，加速后续刷新。"""
        skin = getattr(signature, "skin", "light")
        bucket = self._known_bucket(size, skin, cal_tag)
        pool = self.known.get(bucket)
        if pool is None:
            pool = OrderedDict()
            self.known[bucket] = pool
        self.known.move_to_end(bucket, last=True)
        while len(self.known) > 8:
            self.known.popitem(last=False)
        tset = set(targets)
        for strip, name in zip(signature.strips, cards):
            if not name or name == "确认购买" or name in tset:
                continue
            if name in pool:
                pool.move_to_end(name, last=False)
                continue
            tpl = strip[4:36, 6:134].copy()
            if tpl.shape != (32, 128):
                continue
            ink = self._ink_count(tpl)
            if ink < 20.0:
                continue
            pool[name] = (tpl, ink)
            pool.move_to_end(name, last=False)
            while len(pool) > 180:
                pool.popitem(last=True)

    def learn(self, signature, size, targets, cards, *, cal_tag=""):
        skin = getattr(signature, "skin", "light")
        for strip, name in zip(signature.strips,cards):
            if name and name in targets and name!="确认购买":
                key = self.key(name, size, skin, cal_tag)
                existing = self.get(key)
                if existing is None or existing.shape != (32, 128):
                    self.store(key, strip[4:36, 6:134])
                else:
                    # 若已有旧模板与本次正式 OCR 刚确认的新条带不匹配（例如换过皮肤/字体微变），自动刷新自愈！
                    conf = float(cv.matchTemplate(strip, existing, cv.TM_CCOEFF_NORMED).max())
                    if conf < 0.93:
                        self.store(key, strip[4:36, 6:134])

    @staticmethod
    def _gear_key(name):
        return "gear4-" + sha256(name.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _patch_score(patch, tpl, *, min_std=15.0):
        if patch is None or tpl is None or patch.ndim != 3 or tpl.ndim != 3:
            return 0.0, 255.0, 255.0, None
        ph, pw = patch.shape[:2]
        th, tw = tpl.shape[:2]
        if ph < th or pw < tw:
            return 0.0, 255.0, 255.0, None
        res = cv.matchTemplate(patch, tpl, cv.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv.minMaxLoc(res)
        mx, my = max_loc
        sub = patch[my:my + th, mx:mx + tw]
        if cv.meanStdDev(sub)[1].mean() < min_std:
            return 0.0, 255.0, 255.0, None
        diff = cv.absdiff(sub, tpl)
        mad = float(diff.mean())
        ch_mad = float(diff.reshape(-1, 3).mean(axis=0).max())
        return float(max_val), mad, ch_mad, sub

    @staticmethod
    def _gear_score(patch, tpl):
        if patch is None or tpl is None or patch.shape != (38, 34, 3) or tpl.shape != (30, 26, 3):
            return 0.0, 255.0, 255.0
        ncc, mad, ch_mad, _ = Templates._patch_score(patch, tpl, min_std=15.0)
        return ncc, mad, ch_mad

    @staticmethod
    def _pack_gear_entry(dome, bdg):
        canvas = np.zeros((30, 42, 3), dtype=np.uint8)
        canvas[:, :26] = dome
        if bdg is not None and bdg.shape == (18, 16, 3):
            canvas[6:24, 26:42] = bdg
        return canvas

    @staticmethod
    def _unpack_gear_entry(img):
        if img is None:
            return None
        if img.shape == (30, 42, 3):
            dome = img[:, :26]
            bdg = img[6:24, 26:42]
            has_bdg = cv.meanStdDev(bdg)[1].mean() >= 10.0
            return (dome, bdg if has_bdg else None)
        if img.shape == (30, 26, 3):
            return (img, None)
        return None

    def _gear_templates(self, name):
        key = self._gear_key(name)
        if key not in self.gear_data:
            variants = []
            if self.path:
                try:
                    files = sorted(self.path.glob(key + "-*.png"), reverse=True)
                except OSError:
                    files = []
                for file in files:
                    if len(variants) >= 16:
                        break
                    try:
                        if file.stat().st_size >= 1024 * 1024:
                            continue
                        img = cv.imdecode(np.fromfile(file, dtype=np.uint8), cv.IMREAD_COLOR)
                        entry = self._unpack_gear_entry(img)
                        if entry is not None and cv.meanStdDev(entry[0])[1].mean() >= 15.0:
                            variants.append(entry)
                    except (OSError, cv.error):
                        pass
            self.gear_data[key] = variants
        return self.gear_data[key]

    @staticmethod
    def _is_warm_gold(sub):
        if sub is None:
            return False
        b, g, r = sub.reshape(-1, 3).mean(axis=0)
        return (r - b) >= 18.0 and (g - b) >= 10.0

    def match_gear(self, patches, gear_flags, name="盟约之币", badges=()):
        found = [""] * 5
        if not patches or len(patches) != 5:
            return tuple(found)
        variants = self._gear_templates(name)
        if not variants:
            return tuple(found)
        has_badges = bool(badges and len(badges) == 5)
        for i, flag in enumerate(gear_flags):
            if flag != 1:
                continue
            patch = patches[i]
            badge = badges[i] if has_badges else None
            for dome_tpl, bdg_tpl in variants:
                bdg_strong = False
                if bdg_tpl is not None and badge is not None:
                    bncc, bmad, bch, _ = self._patch_score(badge, bdg_tpl, min_std=10.0)
                    if not (bncc >= 0.86 and bmad <= 20.0 and bch <= 24.0):
                        continue
                    bdg_strong = (bncc >= 0.92 and bmad <= 14.0 and bch <= 18.0)
                dncc, dmad, dch, sub = self._patch_score(patch, dome_tpl, min_std=15.0)
                if dncc >= 0.85 and dmad <= 22.0 and dch <= 26.0:
                    found[i] = name
                    break
                if (name in ("盟约之币", "拟态物质") and bdg_strong and self._is_warm_gold(sub)
                        and dncc >= 0.75 and dmad <= 30.0 and dch <= 36.0):
                    found[i] = name
                    break
        return tuple(found)

    def learn_gear(self, patch, name="盟约之币", badge=None):
        if patch is None or patch.shape != (38, 34, 3):
            return False
        dome = patch[4:-4, 4:-4].copy()
        if cv.meanStdDev(dome)[1].mean() < 15.0:
            return False
        bdg = None
        if badge is not None and badge.shape == (24, 22, 3):
            cand = badge[3:-3, 3:-3].copy()
            if cv.meanStdDev(cand)[1].mean() >= 10.0:
                bdg = cand
        variants = self._gear_templates(name)
        for existing_dome, existing_bdg in variants:
            dncc, dmad, dch, _ = self._patch_score(patch, existing_dome, min_std=15.0)
            if dncc >= 0.94 and dmad <= 12.0 and dch <= 15.0:
                if existing_bdg is None or badge is None:
                    return False
                bncc, bmad, _, _ = self._patch_score(badge, existing_bdg, min_std=10.0)
                if bncc >= 0.93 and bmad <= 12.0:
                    return False
        variants.insert(0, (dome, bdg))
        del variants[16:]
        if self.path:
            key = self._gear_key(name)
            packed = self._pack_gear_entry(dome, bdg)
            _WRITER.submit(_save, self.path / f"{key}-{time_ns()}-{len(variants)}.png", packed)
        return True
