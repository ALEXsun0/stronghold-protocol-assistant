"""游戏窗口、截图与输入。只有显式调用才访问桌面，无窗口钩子、后台操作或自动抢前台。"""
from __future__ import annotations

import threading
from operator import index
from time import perf_counter_ns, sleep

import numpy as np

from contracts import HOTKEY_VKS
from .native import Client, Dib, WindowStopped, _F8, _F9, _MOUSE_LEFT, winapi

__all__ = ["GameWindow", "WindowStopped", "enable_dpi", "grab_game_window", "hotkeys", "benchmark"]

_commands = threading.Lock()
_dpi_guard = threading.Lock()
_dpi_ok = False


def enable_dpi() -> bool:
    """在创建 Tk 或其他窗口之前调用。无安全的像素坐标映射时禁用实机。"""
    global _dpi_ok
    with _dpi_guard:
        if not _dpi_ok:
            _dpi_ok = winapi().set_dpi()
        return _dpi_ok


def _int(value):
    if isinstance(value, bool):
        raise ValueError("坐标和次数必须是整数。")
    return index(value)


def _rect(rect, client):
    if rect is None:
        return 0, 0, client.width, client.height
    x0, y0, x1, y1 = map(_int, rect)
    if not (0 <= x0 < x1 <= client.width and 0 <= y0 < y1 <= client.height):
        raise ValueError("截图范围超出游戏客户区。")
    return x0, y0, x1, y1


class _CaptureError(WindowStopped):
    pass


_HOTKEY_NAMES = {vk: name for name, vk in HOTKEY_VKS.items()}


def _validate_hotkeys(start, halt):
    if start == halt or start not in _HOTKEY_NAMES or halt not in _HOTKEY_NAMES:
        raise ValueError("启动键和急停键须为两个不同的功能键。")


def _check_stop(api, stop_vk):
    if api.pressed(stop_vk):
        raise WindowStopped(f"已按 {_HOTKEY_NAMES[stop_vk]} 停止。")


class GameWindow:
    """一次运行只绑定一个前台客户区。停止后丢弃整个对象，恢复时重新创建。"""

    def __init__(self, cancel: threading.Event, *, _api=None, fast_input: bool = False,
                 refresh_key: str = "D", sell_key: str = "X",
                 start_vk: int = _F8, stop_vk: int = _F9):
        if _api is None and not enable_dpi():
            raise WindowStopped("系统缩放模式不适合安全定位，请从启动脚本重新打开助手。")
        rk = str(refresh_key or "D").strip().upper()
        sk = str(sell_key or "X").strip().upper()
        if len(rk) != 1 or not ("A" <= rk <= "Z") or len(sk) != 1 or not ("A" <= sk <= "Z") or rk == sk:
            raise ValueError("刷新键与售出键必须是两个不同的单字母按键（A～Z）。")
        _validate_hotkeys(start_vk, stop_vk)
        self._stop_vk = stop_vk
        self._refresh_key = rk
        self._sell_key = sk
        self._api = winapi() if _api is None else _api
        self.cancel = cancel
        self.fast_input = bool(fast_input)
        self._client: Client | None = None
        self._closed = False
        self._stopped = False
        self._guard = threading.RLock()
        self._frame_lock = threading.Lock()
        self._held: set[int] = set()
        self._selection: tuple[int, int] | None = None
        self._local = threading.local()
        self._dibs: set[Dib] = set()
        self.roi_fallbacks = 0

    def _active(self):
        if self._closed or self._stopped or self.cancel.is_set():
            self._stopped = True
            raise WindowStopped("本轮已停止。")

    def _current(self):
        with self._guard:
            self._active()
            try:
                _check_stop(self._api, self._stop_vk)
                here = self._api.inspect()
                self._active()
                if self._client is None:
                    self._client = here
                elif here != self._client:
                    raise WindowStopped("游戏窗口、位置或尺寸已变化，请重新预览。")
                return here
            except Exception:
                self._stopped = True
                self.release_all()
                raise

    def check(self):
        self._current()

    def foreground(self) -> bool:
        try:
            self.check()
            return True
        except (WindowStopped, OSError):
            return False

    def size(self):
        here = self._current()
        return here.width, here.height

    def _capture(self, client, rect):
        # 每个线程只需一块客户区大小的缓冲。窗口尺寸变化由 _current 拦截。
        dib = getattr(self._local, "dib", None)
        try:
            if dib is None:
                source = self._api.get_dc(None)
                if not source:
                    raise _CaptureError("无法取得截图画布。")
                try:
                    dib = Dib(self._api, source, client.width, client.height)
                    self._dibs.add(dib)
                    self._local.dib = dib
                finally:
                    self._api.release_dc(None, source)
            return dib.copy_window(client.hwnd, rect)
        except (OSError, WindowStopped, MemoryError) as exc:
            if dib is not None:
                self._local.dib = None
                self._dibs.discard(dib)
                dib.close()
            raise _CaptureError(f"游戏截图失败，{exc}") from exc

    def grab(self, rect=None) -> np.ndarray:
        """原生客户区左上角为原点，右、下边界不包含在内。返回独立的 BGR 图像。"""
        with self._frame_lock:
            client = self._current()
            region = _rect(rect, client)
            full = _rect(None, client)
            try:
                pixels = self._capture(client, region)
            except _CaptureError:
                if region == full:
                    raise
                self.check()
                self.roi_fallbacks += 1
                x0, y0, x1, y1 = region
                pixels = self._capture(client, full)[y0:y1, x0:x1].copy()
            self.check()
            return pixels

    def _screen_point(self, x, y):
        client = self._current()
        x, y = _int(x), _int(y)
        if not (0 <= x < client.width and 0 <= y < client.height):
            raise WindowStopped("输入位置超出游戏画面，已取消。")
        return client, client.left + x, client.top + y

    def _move(self, x, y):
        with self._guard:
            here, sx, sy = self._screen_point(x, y)
            # 用户手动拖动时，连定位鼠标也可能改变游戏中的部署。
            if any(k not in self._held and self._api.pressed(k)
                   for k in (_MOUSE_LEFT, 0x02, 0x04)):
                raise WindowStopped("检测到手动拖动，未移动鼠标。")
            self._api.confirm_target(here.hwnd, sx, sy)
            self._active()
            self._api.move(sx, sy)
            return sx, sy

    def _down(self, vk, screen_pos=None):
        with self._guard:
            here = self._current()
            if any(self._api.pressed(k) for k in (vk, _MOUSE_LEFT, 0x02, 0x04,
                                                  0x10, 0x11, 0x12, 0x5B, 0x5C)):
                raise WindowStopped("检测到按键冲突，已停止操作。")
            if screen_pos is not None:
                self._api.confirm_cursor(*screen_pos)
                self._api.confirm_target(here.hwnd, *screen_pos)
            _check_stop(self._api, self._stop_vk)
            if self._api.foreground() != here.hwnd:
                raise WindowStopped("已停止或窗口切换，已取消后续操作。")
            self._active()
            self._held.add(vk)
            self._api.emit(vk, True)

    def _up(self, vk):
        # 即使已失焦、关闭或取消，也要无条件松开本助手按下的键。
        with self._guard:
            if vk in self._held:
                self._api.emit(vk, False)
                self._held.remove(vk)

    def release_all(self):
        with self._guard:
            error = None
            for vk in tuple(self._held):
                try:
                    self._up(vk)
                except Exception as exc:
                    error = exc
            if error:
                raise WindowStopped(f"系统未能释放按键，请检查键鼠状态。{error}") from error

    def _hold(self, ms):
        end = perf_counter_ns() + ms * 1_000_000
        while (remaining := end - perf_counter_ns()) > 0:
            # 本机 Python 3.12 的高精度休眠仅影响当前线程，不改系统计时分辨率。
            sleep(min(0.003, remaining / 1_000_000_000))
            self._active()
            _check_stop(self._api, self._stop_vk)
            if self._api.foreground() != self._client.hwnd:
                raise WindowStopped("明日方舟已切出前台，已停止。")

    def _press(self, vk, hold_ms, screen_pos=None):
        try:
            self._down(vk, screen_pos)
            self._hold(hold_ms)
        finally:
            self._up(vk)

    def _command(self, action):
        # 不排队重放旧指令。任何运行中的输入被打断后，丢弃本轮剩余操作。
        if not _commands.acquire(blocking=False):
            raise WindowStopped("另一个键鼠动作尚未完成，已拒绝重复输入。")
        try:
            self.check()
            action()
            self.check()
        except BaseException:
            self._stopped = True
            raise
        finally:
            try:
                self.release_all()
            finally:
                _commands.release()

    def key(self, name: str, hold_ms: int = 32):
        k = str(name or "").strip().upper()
        allowed = {self._refresh_key: ord(self._refresh_key), self._sell_key: ord(self._sell_key)}
        vk = allowed.get(k)
        hold_ms = _int(hold_ms)
        if vk is None or not 1 <= hold_ms <= 1000:
            raise ValueError(f"只接受 {self._refresh_key}、{self._sell_key}，按住时间为 1 到 1000 毫秒。")
        def action():
            # 售出键仅能消费一次最近的单击。移动过鼠标或中间另有按键都不再卖出。
            selection, self._selection = self._selection, None
            if k == self._sell_key:
                if selection is None:
                    raise WindowStopped(f"未单击确认待卖位置，已取消 {self._sell_key}。")
                self._press(vk, hold_ms, selection)
            else:
                self._press(vk, hold_ms)
        self._command(action)

    def click(self, x: int, y: int, count: int = 1):
        count = _int(count)
        if count not in (1, 2):
            raise ValueError("只支持单击或双击。")

        def action():
            self._selection = None
            point = self._move(x, y)
            if self.fast_input:
                # 单击保持 26ms 极速；双击在首击触发左侧详情+确认购买动画期间容易被 Unity 吞掉第二下，
                # 给双击单独留足 34ms 按住 + 96ms 间隔（不影响 D 刷新与单击选中速度）。
                if count == 2:
                    pre_ms, press_ms, gap_ms, tail_ms = 12, 34, 96, 26
                else:
                    pre_ms, press_ms, gap_ms, tail_ms = 10, 26, 68, 25
            else:
                # 稳健档：先停 1 帧让游戏刷新悬停，再留足按住与双击间隔跨过详情加载与合精锐掉帧。
                if count == 2:
                    pre_ms, press_ms, gap_ms, tail_ms = 16, 38, 105, 28
                else:
                    pre_ms, press_ms, gap_ms, tail_ms = 16, 35, 85, 25
            self._hold(pre_ms)
            self._press(_MOUSE_LEFT, press_ms, point)
            if count == 2:
                self._hold(gap_ms)
                self._press(_MOUSE_LEFT, press_ms, point)
                self._hold(tail_ms)
            else:
                self._selection = point
        self._command(action)

    def park(self):
        """将游戏内自定义鼠标光标移至有效游戏画面左下角纯黑无按钮空区（彻底避开左侧四人联机队友头像栏与全部商店/备战格）。"""
        def action():
            self._selection = None
            here = self._current()
            try:
                from vision.geometry import native
                px, py = native((here.width, here.height), 70, 860)
            except Exception:
                px = round(70 * here.width / 1680)
                py = round(860 * here.height / 1004)
            x = max(4, min(here.width - 5, px))
            y = max(4, min(here.height - 5, py))
            if self._api.target_visible(here.hwnd, here.left + x, here.top + y):
                self._move(x, y)
        self._command(action)

    def drag(self, x1: int, y1: int, x2: int, y2: int):
        x1, y1, x2, y2 = map(_int, (x1, y1, x2, y2))

        def action():
            self._selection = None
            if self.fast_input:
                pre_ms, grab_ms, steps, step_ms, drop_ms, tail_ms = 10, 26, 6, 9, 26, 12
            else:
                pre_ms, grab_ms, steps, step_ms, drop_ms, tail_ms = 20, 45, 12, 12, 45, 20
            # 在按下之前检查整条拖动路线，避免拖到一半才发现落点被挡。
            path = [(x1 + round((x2 - x1) * step / steps),
                     y1 + round((y2 - y1) * step / steps)) for step in range(1, steps + 1)]
            here, tx, ty = self._screen_point(x2, y2)
            for x, y in path:
                self._api.confirm_target(here.hwnd, here.left + x, here.top + y)
            start = self._move(x1, y1)
            self._hold(pre_ms)
            self._down(_MOUSE_LEFT, start)
            self._hold(grab_ms)
            for x, y in path:
                self._move(x, y)
                self._hold(step_ms)
            self._hold(drop_ms)
            try:
                # 在调用会触发 release_all() 的 _current() 之前，直接查窗口实况并核对坐标；
                # 一旦窗口移位或光标漂移，先保持左键按住撤回至当前窗口左下角纯黑安全空区，再由外层 finally 释放左键（P1-04）！
                _check_stop(self._api, self._stop_vk)
                cur_drop = self._api.inspect()
                if self._client is not None and cur_drop != self._client:
                    raise WindowStopped("游戏窗口、位置或尺寸已变化，请重新预览。")
                self._api.confirm_cursor(tx, ty)
                self._api.confirm_target(here.hwnd, tx, ty)
            except BaseException:
                try:
                    if self._api.foreground() == here.hwnd:
                        try:
                            cur_now = self._api.inspect()
                        except Exception:
                            cur_now = here
                        from vision.geometry import native
                        px, py = native((cur_now.width, cur_now.height), 70, 860)
                        sx = cur_now.left + max(4, min(cur_now.width - 5, px))
                        sy = cur_now.top + max(4, min(cur_now.height - 5, py))
                        self._api.confirm_target(here.hwnd, sx, sy)
                        self._api.move(sx, sy)
                except Exception:
                    pass
                raise
            self._up(_MOUSE_LEFT)
            self._hold(tail_ms)
        self._command(action)

    def close(self):
        with self._guard:
            self._closed = True
            self._selection = None
        try:
            self.release_all()
        finally:
            with self._frame_lock:
                for buffer in self._dibs:
                    buffer.close()
                self._dibs.clear()
                self._local = threading.local()


def grab_game_window(cancel: threading.Event, *, _api=None, stop_vk=_F9) -> np.ndarray:
    """只读直接抓取明日方舟游戏本体客户区，无需切到前台；绝不发送任何输入。"""
    if _api is None and not enable_dpi():
        raise WindowStopped("系统缩放模式不适合安全定位，请从启动脚本重新打开助手。")
    api = winapi() if _api is None else _api
    if cancel.is_set():
        raise WindowStopped("只读截图已取消。")
    _check_stop(api, stop_vk)
    client = api.find_game()
    source = api.get_dc(None)
    if not source:
        raise WindowStopped("无法取得屏幕截图画布。")
    dib = None
    try:
        dib = Dib(api, source, client.width, client.height)
        frame = dib.copy_window(client.hwnd)
    finally:
        if dib is not None:
            dib.close()
        api.release_dc(None, source)
    if cancel.is_set():
        raise WindowStopped("只读截图已取消。")
    _check_stop(api, stop_vk)
    if api.find_game() != client:
        raise WindowStopped("截图期间游戏窗口位置或尺寸已变化，请重试。")
    return frame


def hotkeys(stop_event, on_toggle, on_stop, start_vk=_F8, stop_vk=_F9, *, key_provider=None):
    """轮询按下沿，不独占或注册系统热键。动态模式把采样键对交给 on_toggle，静态模式沿用无参回调。"""
    api = winapi()
    previous = None
    was_toggle = was_stop = False
    while not stop_event.is_set():
        pair = key_provider() if key_provider else (start_vk, stop_vk)
        start, halt = pair
        if pair != previous:
            _validate_hotkeys(start, halt)
        stop = api.pressed(halt)
        toggle = api.pressed(start)
        if key_provider and pair != key_provider():
            continue  # 读取期间刚完成改键，丢弃旧采样
        if previous is not None:
            if start != previous[0]:
                was_toggle = toggle  # 已按住的新启动键须先松开，避免换键瞬间误启动
            if halt != previous[1]:
                was_stop = False
        previous = pair
        if stop and not was_stop:
            on_stop()
        elif toggle and not was_toggle and not stop:
            # Alt+F4、Ctrl+Home 等系统组合键不应启动任务。急停不受组合键限制。
            if not any(api.pressed(vk) for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
                if key_provider:
                    on_toggle(pair)  # 启动请求必须携带采样时的键对，避免跨保存触发
                else:
                    on_toggle()
        was_toggle, was_stop = toggle, stop
        stop_event.wait(0.008)


def benchmark(window: GameWindow, n: int = 30, *, roi=None) -> dict:
    """只读测速。未指定 roi 时采用历史窄带，运行窄带由调用方传入。"""
    n = _int(n)
    if n < 1:
        raise ValueError("测速次数至少为 1。")
    w, h = window.size()
    if roi is None:
        roi = (round(165 * w / 1680), round(609 * h / 1004),
               round(1645 * w / 1680), h)
    else:
        roi = tuple(map(_int, roi))
    x0, y0, x1, y1 = roi
    if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
        raise ValueError("测速范围超出游戏客户区。")
    full_ns = roi_ns = total = largest = changed = 0
    count = (x1 - x0) * (y1 - y0) * n
    start_fallbacks = window.roi_fallbacks
    window.grab()
    window.grab(roi)
    for i in range(n):
        # 交替测量顺序，避免某一种固定撞上下一帧的同步等待。
        for narrow in ((False, True) if i % 2 == 0 else (True, False)):
            t0 = perf_counter_ns()
            frame = window.grab(roi if narrow else None)
            elapsed = perf_counter_ns() - t0
            if narrow:
                roi_ns += elapsed
                strip = frame
            else:
                full_ns += elapsed
                crop = frame[y0:y1, x0:x1]
        diff = np.abs(crop.astype(np.int16) - strip)
        total += int(diff.sum())
        largest = max(largest, int(diff.max()))
        changed += int(np.any(diff != 0, axis=2).sum())
    return {
        "size": (w, h), "roi": roi, "n": n,
        "full_ms": full_ns / (1_000_000 * n), "roi_ms": roi_ns / (1_000_000 * n),
        "mean_abs_diff": total / (count * 3), "max_abs_diff": largest,
        "changed_pixel_ratio": changed / count,
        "roi_fallbacks": window.roi_fallbacks - start_fallbacks,
        "note": "全图和窄带采自相邻时刻，动画也会造成像素差。耗时包含前台检查和游戏窗口直读，比较前请核对截取范围和回退次数。",
    }
