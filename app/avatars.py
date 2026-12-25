"""开源合规的本地干员头像缓存。仓库不内置任何官方立绘，按需缓存到 local/avatars/，离线自动用 SVG 徽章兜底。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from html import escape
from pathlib import Path
import threading
import urllib.parse
import urllib.request

from app.rules import strip_elite
from app.service import LOCAL

AVATAR_DIR = LOCAL / "avatars"
GEAR_ICON_DIR = LOCAL / "gear_icons"
HOT_OPERATORS = (
    "诗怀雅", "黍", "逻各斯", "锏", "空弦", "阿米娅",
    "锡人", "山", "可露希尔", "老鲤", "荒芜拉普兰德", "历阵锐枪芬",
    "耀骑士临光", "遥", "帕拉斯", "缪尔赛思",
)
HOT_GEAR = (
    "谢拉格不融冰", "变形同构体", "维式重锤", "不屈弹射器",
    "精准狙击镜", "可靠怀表", "天马之耀", "叙拉古正装",
    "源石溶剂", "拟态物质", "信标", "盟约之币",
)
_PRTS_GEAR_FILE_OVERRIDES = {
    "盟约之币": "图标_卫戍协议资金.png",
}

_PALETTE = (
    ("#0E7490", "#CFFAFE"),
    ("#1D4ED8", "#DBEAFE"),
    ("#6D28D9", "#EDE9FE"),
    ("#047857", "#D1FAE5"),
    ("#B45309", "#FEF3C7"),
    ("#BE123C", "#FFE4E6"),
    ("#334155", "#E2E8F0"),
    ("#0F766E", "#CCFBF1"),
)


def prts_avatar_url(name: str) -> str:
    """按 PRTS Wiki（MediaWiki）标准 MD5 路径生成干员头像公开地址。"""
    clean = name.strip().replace(" ", "_")
    filename = f"头像_{clean}.png"
    digest = hashlib.md5(filename.encode("utf-8")).hexdigest()
    return f"https://media.prts.wiki/{digest[0]}/{digest[:2]}/{urllib.parse.quote(filename)}"


def prts_gear_url(name: str) -> str:
    """按 PRTS Wiki 标准 MD5 路径生成卫戍协议装备图标公开地址。"""
    base, _ = strip_elite(name)
    clean = base.strip().replace(" ", "_")
    filename = _PRTS_GEAR_FILE_OVERRIDES.get(clean) or f"卫戍协议_道具_{clean}.png"
    digest = hashlib.md5(filename.encode("utf-8")).hexdigest()
    return f"https://media.prts.wiki/{digest[0]}/{digest[:2]}/{urllib.parse.quote(filename)}"


def fallback_gear_svg(name: str) -> bytes:
    """离线或尚未拉取到装备图标时的战术装备六角徽章 SVG。"""
    base, is_elite = strip_elite(name)
    clean = (base or "?").strip()
    idx = int(hashlib.md5(clean.encode("utf-8")).hexdigest()[:8], 16) % len(_PALETTE)
    bg, fg = _PALETTE[idx]
    badge = escape(clean[:2] if clean.isascii() else clean[:1])
    sub = escape(clean[:6])
    ring = "#F59E0B" if is_elite else fg
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        f'<rect width="96" height="96" rx="14" fill="{bg}"/>'
        f'<polygon points="48,10 80,26 80,62 48,78 16,62 16,26" fill="#000" fill-opacity="0.18" '
        f'stroke="{ring}" stroke-opacity="0.55" stroke-width="2.5"/>'
        f'<text x="48" y="53" text-anchor="middle" font-family="Microsoft YaHei UI,sans-serif" '
        f'font-size="30" font-weight="700" fill="{fg}">{badge}</text>'
        f'<text x="48" y="86" text-anchor="middle" font-family="Microsoft YaHei UI,sans-serif" '
        f'font-size="12" font-weight="600" fill="{fg}" fill-opacity="0.92">{sub}</text>'
        f'</svg>'
    )
    return svg.encode("utf-8")


def fallback_svg(name: str) -> bytes:
    """离线或尚未拉取到图时的精致罗德岛风干员徽章 SVG。"""
    clean = (name or "?").strip()
    idx = int(hashlib.md5(clean.encode("utf-8")).hexdigest()[:8], 16) % len(_PALETTE)
    bg, fg = _PALETTE[idx]
    badge = escape(clean[:2] if clean.isascii() else clean[:1])
    sub = escape(clean[:6])
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        f'<rect width="96" height="96" rx="14" fill="{bg}"/>'
        f'<path d="M0 70 L96 42 L96 96 L0 96 Z" fill="#000" fill-opacity="0.14"/>'
        f'<path d="M74 0 L96 0 L96 22 Z" fill="{fg}" fill-opacity="0.32"/>'
        f'<text x="48" y="54" text-anchor="middle" font-family="Microsoft YaHei UI,sans-serif" '
        f'font-size="34" font-weight="700" fill="{fg}">{badge}</text>'
        f'<text x="48" y="81" text-anchor="middle" font-family="Microsoft YaHei UI,sans-serif" '
        f'font-size="13" font-weight="600" fill="{fg}" fill-opacity="0.92">{sub}</text>'
        f'</svg>'
    )
    return svg.encode("utf-8")


class AvatarStore:
    def __init__(self, folder=None, *, offline=False, timeout=4.0,
                 url_fn=prts_avatar_url, fallback_fn=fallback_svg, strip_prefix=False):
        self.folder = Path(folder) if folder is not None else AVATAR_DIR
        self.offline = bool(offline)
        self.timeout = float(timeout)
        self._url_fn = url_fn
        self._fallback_fn = fallback_fn
        self._strip_prefix = bool(strip_prefix)
        self._guard = threading.Lock()
        self._locks = {}
        self._missed = set()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="avatar")

    def _norm(self, name: str) -> str:
        clean = (name or "").strip()
        if self._strip_prefix:
            clean, _ = strip_elite(clean)
        return clean

    def _path(self, name: str) -> Path:
        key = hashlib.sha256(self._norm(name).encode("utf-8")).hexdigest()[:20]
        return self.folder / f"{key}.png"

    def _lock_for(self, name: str) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(name)
            if lock is None:
                lock = threading.Lock()
                self._locks[name] = lock
            return lock

    def has_cached(self, name: str) -> bool:
        try:
            p = self._path(name)
            return p.is_file() and p.stat().st_size > 256
        except OSError:
            return False

    def cached_count(self) -> int:
        try:
            if not self.folder.exists():
                return 0
            return sum(1 for p in self.folder.glob("*.png") if p.stat().st_size > 256)
        except OSError:
            return 0

    def _fetch(self, name: str) -> bytes | None:
        if self.offline or name in self._missed:
            return None
        url = self._url_fn(name)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "GarrisonProtocolHelper/0.2 (LocalAvatarCache)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    self._missed.add(name)
                    return None
                ctype = resp.headers.get("Content-Type", "")
                if "image" not in ctype:
                    self._missed.add(name)
                    return None
                data = resp.read(512 * 1024)
                if len(data) < 256 or not data.startswith(b"\x89PNG"):
                    self._missed.add(name)
                    return None
                self.folder.mkdir(parents=True, exist_ok=True)
                tmp = self._path(name).with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(self._path(name))
                return data
        except OSError:
            return None

    def get(self, name: str, *, allow_fetch=True) -> tuple[bytes, str]:
        raw = (name or "").strip()
        clean = self._norm(raw)
        if not clean:
            return self._fallback_fn("?"), "image/svg+xml"
        path = self._path(clean)
        try:
            if path.is_file() and path.stat().st_size > 256:
                return path.read_bytes(), "image/png"
        except OSError:
            pass
        if allow_fetch and not self.offline:
            with self._lock_for(clean):
                try:
                    if path.is_file() and path.stat().st_size > 256:
                        return path.read_bytes(), "image/png"
                except OSError:
                    pass
                data = self._fetch(clean)
                if data is not None:
                    return data, "image/png"
        return self._fallback_fn(raw), "image/svg+xml"

    def prefetch(self, names=HOT_OPERATORS):
        """后台预热热门图标到本地缓存，绝不阻塞界面启动。"""
        if self.offline:
            return
        for name in names:
            clean = self._norm(name)
            if clean and not self.has_cached(clean) and clean not in self._missed:
                self._pool.submit(self.get, clean, allow_fetch=True)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)


def make_gear_icon_store(folder=None, *, offline=False, timeout=4.0) -> AvatarStore:
    return AvatarStore(
        folder if folder is not None else GEAR_ICON_DIR,
        offline=offline,
        timeout=timeout,
        url_fn=prts_gear_url,
        fallback_fn=fallback_gear_svg,
        strip_prefix=True,
    )
