"""开局一键盘点：依次点开待部署区干员和装备格读取详情，绝不发送 D/X 或点击商店卡。"""
from __future__ import annotations

import time

from .rules import Pause

_SKIP_WORDS = {"确认购买", "待识别", "待核对", "空位", "—", ""}


def _normal_shop(scene):
    sig = getattr(scene, "signature", None)
    cards_ok = (any(sig.active) and all(sig.at_base)) if (hasattr(sig, "active") and hasattr(sig, "at_base")) else scene.aligned
    return (scene.kind == "shop" and cards_ok
            and "确认购买" not in scene.cards)


def audit_board(window, vision, geom, *, operators=(), items=(), notify=None,
                clock=time.perf_counter, sleep=time.sleep):
    """在前台依次点开已占用的待部署格和装备格读取名字，再恢复商店展开。"""
    notify = notify or (lambda **kw: None)
    size = window.size()
    op_set = set(operators)
    item_set = set(items)

    def wait(seconds):
        end = clock() + seconds
        while (left := end - clock()) > 0:
            window.check()
            sleep(min(left, 0.015))
        window.check()

    def ensure_shop_open(timeout=1.4):
        img = window.grab()
        scene = vision.scan(img, fast=True)
        if scene.kind == "shop" and not scene.aligned:
            scene = vision.scan(img, fast=False)
        if scene.kind == "choice":
            raise Pause("当前处于免费三选一界面，请先选完再盘点。")
        if "确认购买" in scene.cards:
            raise Pause("当前有确认购买弹窗，请先取消再盘点。")
        if _normal_shop(scene) and not vision.detail(img):
            return img, scene
        if vision.shop_collapsed(img):
            window.click(*geom.shop_toggle(size))
            end = clock() + timeout
            while clock() < end:
                wait(0.03)
                img = window.grab()
                scene = vision.scan(img, fast=True)
                if scene.kind == "shop" and not scene.aligned:
                    scene = vision.scan(img, fast=False)
                if _normal_shop(scene) and not vision.detail(img):
                    return img, scene
        if _normal_shop(scene):
            return img, scene
        raise Pause("未检测到展开的普通商店，请确认游戏停留在备战商店画面后再盘点。")

    def close_detail(click_pos):
        img = window.grab()
        if vision.shop_collapsed(img):
            window.click(*geom.shop_toggle(size))
            end = clock() + 1.2
            while clock() < end:
                wait(0.03)
                img = window.grab()
                scene = vision.scan(img, fast=True)
                if _normal_shop(scene) and not vision.detail(img):
                    return
        elif vision.detail(img):
            window.click(*click_pos)
            end = clock() + 0.7
            while clock() < end:
                wait(0.03)
                img = window.grab()
                if not vision.detail(img):
                    return
        # 兜底：若商店展开了但旧详情仍开着，再点原格关闭一次。
        img = window.grab()
        if _normal_shop(vision.scan(img, fast=True)) and vision.detail(img):
            window.click(*click_pos)
            wait(0.08)

    def read_point(pos, kind, old_name):
        window.click(*pos)
        end = clock() + 0.85
        prior = ""
        streak = 0
        has_elite_det = callable(getattr(vision, "detail_is_elite", None))
        while clock() < end:
            wait(0.03)
            img = window.grab()
            name = vision.detail(img).strip()
            if name in _SKIP_WORDS or (old_name and name == old_name):
                prior, streak = "", 0
                continue
            if name == prior:
                streak += 1
            else:
                prior, streak = name, 1
            if streak >= 2:
                if kind == "gear" and name in op_set and name not in item_set:
                    return None, None
                if kind == "bench" and name in item_set and name not in op_set:
                    return None, None
                is_el = vision.detail_is_elite(img) if (kind == "bench" and has_elite_det) else None
                return name, is_el
        return "", None

    base_img, _ = ensure_shop_open()
    wait(0.04)
    base_img = window.grab()
    scene = vision.scan(base_img, balance=True)
    if not _normal_shop(scene):
        raise Pause("盘点前商店画面未停稳，请重试。")
    hints = vision.elite_hints(base_img)

    bench_results = []
    for i, occupied in enumerate(scene.bench):
        if occupied == 0:
            bench_results.append({"slot": i + 1, "state": "empty", "name": "", "tier": "normal"})
        elif occupied == 1:
            bench_results.append({"slot": i + 1, "state": "occupied", "name": "", "tier": hints[i]})
        else:
            bench_results.append({"slot": i + 1, "state": "unknown", "name": "", "tier": "unsure"})

    gear_results = ["" if v == 0 else ("待核对" if v == 1 else "待识别") for v in scene.gear]

    def pt(kind, idx):
        dx = int(getattr(vision, "bench_dx", 0) or 0)
        if kind == "gear":
            gdx = getattr(vision, "gear_dx", None)
            use_dx = dx if gdx is None else int(gdx)
            if use_dx:
                return geom.point(size, kind, idx, dx=use_dx)
            return geom.point(size, kind, idx)
        if dx and kind in ("bench", "bench_drag"):
            return geom.point(size, kind, idx, dx=dx)
        return geom.point(size, kind, idx)

    # 1. 依次点开有人的待部署干员格
    for i, entry in enumerate(bench_results):
        if entry["state"] != "occupied":
            continue
        notify(status=f"正在盘点干员 {i + 1} 号格…")
        before_img, _ = ensure_shop_open()
        old_name = vision.detail(before_img).strip()
        pos = pt("bench", i)
        found, is_elite = read_point(pos, "bench", old_name)
        close_detail(pos)
        if found:
            entry["name"] = found
            if is_elite is True:
                entry["tier"] = "elite"
            elif is_elite is False:
                entry["tier"] = "normal"
            elif callable(getattr(vision, "detail_is_elite", None)):
                # 详情面板明确识别出精二徽标但等级未读清（None）时绝不误降级为普通：仅当外围金光提示明确为精锐才标精锐，否则保守标 unsure！
                entry["tier"] = "elite" if entry["tier"] == "elite" else "unsure"
        else:
            entry["state"] = "unknown"
            entry["tier"] = "unsure"

    # 2. 依次点开有物品的装备格
    for i, occupied in enumerate(scene.gear):
        if occupied != 1:
            continue
        notify(status=f"正在盘点装备 {i + 1} 号格…")
        before_img, _ = ensure_shop_open()
        old_name = vision.detail(before_img).strip()
        pos = pt("gear", i)
        found, _ = read_point(pos, "gear", old_name)
        close_detail(pos)
        if found is None:
            # 若下排高个干员帽子挡住了装备格下半部，改点装备格偏上位置重试一次。
            before_img, _ = ensure_shop_open()
            old_name = vision.detail(before_img).strip()
            alt_pos = (pos[0], max(1, pos[1] - round(42 * size[1] / getattr(geom, "HEIGHT", 1004))))
            found, _ = read_point(alt_pos, "gear", old_name)
            close_detail(alt_pos)
        gear_results[i] = found if found else "待核对"

    # 结束前尽量保持商店处于展开状态，方便用户直接核对或开跑。
    try:
        ensure_shop_open(timeout=1.0)
    except Pause:
        pass

    return {
        "image": base_img,
        "scene": scene,
        "bench": bench_results,
        "gear": gear_results,
    }
