"""仅限 Windows 的底层适配。导入本模块不会查窗口、截图或发送输入。"""
from __future__ import annotations

import ctypes as c
import os
import threading
from ctypes import wintypes as w
from dataclasses import dataclass

import numpy as np


class WindowStopped(RuntimeError):
    """屏幕状态不安全或系统调用失败，此轮必须退出。"""


@dataclass(frozen=True)
class Client:
    hwnd: int
    pid: int
    left: int
    top: int
    width: int
    height: int


class _BitmapHeader(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("width", w.LONG), ("height", w.LONG),
        ("planes", w.WORD), ("depth", w.WORD), ("compression", w.DWORD),
        ("size_image", w.DWORD), ("xppm", w.LONG), ("yppm", w.LONG),
        ("colors", w.DWORD), ("important", w.DWORD),
    ]


class _BitmapInfo(c.Structure):
    _fields_ = [("header", _BitmapHeader), ("rgb", w.DWORD)]


class _Mouse(c.Structure):
    _fields_ = [
        ("x", w.LONG), ("y", w.LONG), ("data", w.DWORD),
        ("flags", w.DWORD), ("time", w.DWORD), ("extra", c.c_size_t),
    ]


class _Keyboard(c.Structure):
    _fields_ = [
        ("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
        ("time", w.DWORD), ("extra", c.c_size_t),
    ]


class _Hardware(c.Structure):
    _fields_ = [("msg", w.DWORD), ("low", w.WORD), ("high", w.WORD)]


class _InputData(c.Union):
    _fields_ = [("mouse", _Mouse), ("keyboard", _Keyboard), ("hardware", _Hardware)]


class _Input(c.Structure):
    _fields_ = [("type", w.DWORD), ("data", _InputData)]


_MOUSE_LEFT = 0x01
_F8, _F9 = 0x77, 0x78
_ENUM_PROC = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
_GAME_TITLE = "明日方舟"
_GAME_CLASS = "UnityWndClass"
_TITLE_CAPACITY = 128
_TITLE_PADDING = " \t\r\n\u00a0\u3000\u200b\u200c\u200d\u2060\ufeff"
_HIDDEN_GAME_HINT = "当前桌面未找到可见的明日方舟窗口。游戏被系统隐藏，请切到游戏所在的虚拟桌面并还原窗口。"
_PERMISSION_HINT = "请确认游戏仍在运行。若只有游戏以管理员身份运行，请尝试用普通权限重新打开游戏"
_EMULATOR_HINTS = ("mumu", "雷电", "ldplayer", "bluestacks", "蓝叠", "夜神", "nox", "逍遥", "memu", "gameloop", "模拟器")
_IGNORED_OVERLAY_CLASSES = frozenset({
    "Progman", "WorkerW", "IME", "MSCTFIME UI", "CicMarshalWndClass",
})
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000
_GWL_EXSTYLE = -20
_LWA_ALPHA = 0x00000002
_PW_CLIENT_RENDER_FULL = 0x00000001 | 0x00000002


def _game_title_matches(title):
    # 只容忍首尾空白和零宽字符。缓冲区填满可能截断了后缀，不视为游戏。
    return len(title) < _TITLE_CAPACITY - 1 and title.strip(_TITLE_PADDING) == _GAME_TITLE


def _require(value, description):
    if not value:
        code = c.get_last_error() if hasattr(c, "get_last_error") else 0
        raise WindowStopped(f"{description}（Windows 错误号 {code}），已停止。")
    return value


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = list(args), result
    return fn


def _optional(dll, name, result, *args):
    return _bind(dll, name, result, *args) if hasattr(dll, name) else None


class WinAPI:
    """带完整句柄签名的 Win32 封装，测试时由模拟对象替换。"""

    def __init__(self):
        if os.name != "nt" or c.sizeof(c.c_void_p) != 8:
            raise WindowStopped("实机功能需要 64 位 Windows 和 64 位 Python。")
        if c.sizeof(_Input) != 40 or c.sizeof(_BitmapHeader) != 40:
            raise WindowStopped("系统输入或截图所用的数据结构不兼容。")
        u = c.WinDLL("user32", use_last_error=True)
        g = c.WinDLL("gdi32", use_last_error=True)
        dwm = c.WinDLL("dwmapi", use_last_error=True)
        self.dpi_context = _optional(u, "SetProcessDpiAwarenessContext", w.BOOL, w.HANDLE)
        self.dpi_legacy = _bind(u, "SetProcessDPIAware", w.BOOL)
        self.dpi_thread = _optional(u, "GetThreadDpiAwarenessContext", w.HANDLE)
        self.dpi_level = _optional(u, "GetAwarenessFromDpiAwarenessContext", c.c_int, w.HANDLE)
        self.foreground = _bind(u, "GetForegroundWindow", w.HWND)
        self.last_title = _bind(u, "GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
        self.class_name = _bind(u, "GetClassNameW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
        self.enum_windows = _bind(u, "EnumWindows", w.BOOL, _ENUM_PROC, w.LPARAM)
        self.print_window = _bind(u, "PrintWindow", w.BOOL, w.HWND, w.HDC, w.UINT)
        self.pid = _bind(u, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
        self.iconic = _bind(u, "IsIconic", w.BOOL, w.HWND)
        self.visible = _bind(u, "IsWindowVisible", w.BOOL, w.HWND)
        self.bounds = _bind(u, "GetClientRect", w.BOOL, w.HWND, c.POINTER(w.RECT))
        self.screen = _bind(u, "ClientToScreen", w.BOOL, w.HWND, c.POINTER(w.POINT))
        self.previous = _bind(u, "GetWindow", w.HWND, w.HWND, w.UINT)
        self.outer = _bind(u, "GetWindowRect", w.BOOL, w.HWND, c.POINTER(w.RECT))
        self.ex_style = (
            _optional(u, "GetWindowLongPtrW", c.c_ssize_t, w.HWND, c.c_int)
            or _optional(u, "GetWindowLongW", c.c_long, w.HWND, c.c_int)
        )
        self.layered_attr = _optional(
            u, "GetLayeredWindowAttributes", w.BOOL,
            w.HWND, c.POINTER(w.DWORD), c.POINTER(c.c_ubyte), c.POINTER(w.DWORD),
        )
        self.dwm_attr = _bind(dwm, "DwmGetWindowAttribute", w.LONG, w.HWND,
                              w.DWORD, c.c_void_p, w.DWORD)
        self.monitor = _bind(u, "MonitorFromPoint", w.HANDLE, w.POINT, w.DWORD)
        self.window_at = _bind(u, "WindowFromPoint", w.HWND, w.POINT)
        self.ancestor = _bind(u, "GetAncestor", w.HWND, w.HWND, w.UINT)
        self.get_dc = _bind(u, "GetDC", w.HDC, w.HWND)
        self.release_dc = _bind(u, "ReleaseDC", c.c_int, w.HWND, w.HDC)
        self.create_dc = _bind(g, "CreateCompatibleDC", w.HDC, w.HDC)
        self.delete_dc = _bind(g, "DeleteDC", w.BOOL, w.HDC)
        self.create_dib = _bind(g, "CreateDIBSection", w.HBITMAP, w.HDC,
                                c.POINTER(_BitmapInfo), w.UINT, c.POINTER(c.c_void_p),
                                w.HANDLE, w.DWORD)
        self.select = _bind(g, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)
        self.delete = _bind(g, "DeleteObject", w.BOOL, w.HGDIOBJ)
        self.blit = _bind(g, "BitBlt", w.BOOL, w.HDC, c.c_int, c.c_int, c.c_int,
                          c.c_int, w.HDC, c.c_int, c.c_int, w.DWORD)
        self.flush = _bind(g, "GdiFlush", w.BOOL)
        self.state = _bind(u, "GetAsyncKeyState", w.SHORT, c.c_int)
        self.cursor = _bind(u, "SetCursorPos", w.BOOL, c.c_int, c.c_int)
        self.get_cursor = _bind(u, "GetCursorPos", w.BOOL, c.POINTER(w.POINT))
        self.map_key = _bind(u, "MapVirtualKeyW", w.UINT, w.UINT, w.UINT)
        self.send = _bind(u, "SendInput", w.UINT, w.UINT, c.POINTER(_Input), c.c_int)

    def set_dpi(self):
        # PER_MONITOR_AWARE_V2，若主进程已启用相同级别则直接兼容。
        if self.dpi_context and self.dpi_context(w.HANDLE(-4)):
            return True
        if self.dpi_thread and self.dpi_level:
            if self.dpi_level(self.dpi_thread()) == 2:
                return True
        if self.dpi_context and self.dpi_context(w.HANDLE(-3)):
            return True
        if self.dpi_context:
            return False
        return bool(self.dpi_legacy())

    def inspect(self):
        hwnd = self.foreground()
        if not hwnd or self.iconic(hwnd) or not self.visible(hwnd) or not _game_title_matches(self._window_text(hwnd)):
            raise WindowStopped("明日方舟不在前台，已停止。请切到游戏所在的虚拟桌面，还原最小化的窗口并切到最前面。")
        if self._window_class(hwnd) != _GAME_CLASS:
            raise WindowStopped("当前前台是启动器或其他窗口，不是明日方舟游戏本体，已停止。")
        if hasattr(self, "dwm_attr") and self._cloaked(hwnd):
            raise WindowStopped(_HIDDEN_GAME_HINT)
        client = self._read_client(hwnd)
        left, top = client.left, client.top
        right, bottom = left + client.width, top + client.height
        if right <= left or bottom <= top:
            raise WindowStopped("明日方舟画面尺寸无效。")
        # 多屏无边框全屏窗口边缘偶有 1~2px 探出相邻异高显示器缝隙，内缩 2px 校验四角，避免副屏误报“画面未完整在屏内”。
        pad_x = 2 if (right - left) >= 12 else 0
        pad_y = 2 if (bottom - top) >= 12 else 0
        for x in (left + pad_x, right - 1 - pad_x):
            for y in (top + pad_y, bottom - 1 - pad_y):
                if not self.monitor(w.POINT(x, y), 0):
                    raise WindowStopped("游戏画面没有完整显示在屏幕内。")
        self._uncovered(hwnd, left, top, right, bottom)
        self.confirm_target(hwnd, (left + right) // 2, (top + bottom) // 2)
        return client

    def _read_client(self, hwnd):
        pid = w.DWORD()
        _require(self.pid(hwnd, c.byref(pid)) and pid.value, "无法确认游戏进程。" + _PERMISSION_HINT)
        bounds, point = w.RECT(), w.POINT()
        _require(self.bounds(hwnd, c.byref(bounds)), "无法确认游戏画面大小。" + _PERMISSION_HINT)
        _require(self.screen(hwnd, c.byref(point)), "无法确认游戏画面位置。" + _PERMISSION_HINT)
        return Client(hwnd, pid.value, point.x, point.y, bounds.right, bounds.bottom)

    def _window_text(self, hwnd):
        title = c.create_unicode_buffer(_TITLE_CAPACITY)
        self.last_title(hwnd, title, len(title))
        return title.value

    def _window_class(self, hwnd):
        cls = c.create_unicode_buffer(128)
        self.class_name(hwnd, cls, len(cls))
        return cls.value

    def _cloaked(self, hwnd):
        hidden = w.DWORD()
        return self.dwm_attr(hwnd, 14, c.byref(hidden), c.sizeof(hidden)) == 0 and bool(hidden.value)

    def find_game(self):
        """只读查找正在运行的明日方舟游戏本体窗口，不要求在前台或无遮挡。"""
        candidates = []
        emulator_seen = False
        cloaked_game_seen = False

        @_ENUM_PROC
        def collect(hwnd, _lparam):
            nonlocal emulator_seen, cloaked_game_seen
            if not self.visible(hwnd):
                return True
            title = self._window_text(hwnd)
            cls = self._window_class(hwnd)
            if cls == _GAME_CLASS and _game_title_matches(title):
                if self._cloaked(hwnd):
                    cloaked_game_seen = True
                else:
                    candidates.append(hwnd)
                return True
            low = title.lower()
            if any(k in low for k in _EMULATOR_HINTS) or (_GAME_TITLE in title and cls != _GAME_CLASS):
                if not self._cloaked(hwnd):
                    emulator_seen = True
            return True

        _require(self.enum_windows(collect, 0), "无法枚举系统窗口")
        if not candidates:
            if cloaked_game_seen:
                raise WindowStopped(_HIDDEN_GAME_HINT)
            if emulator_seen:
                raise WindowStopped(
                    "未找到官方 PC 桌面端《明日方舟》窗口（检测到安卓模拟器或启动器窗口：当前仅支持鹰角官方 PC 端，暂不支持 MuMu/雷电等模拟器）。"
                )
            raise WindowStopped("未找到正在运行的官方 PC 端《明日方舟》游戏窗口，请打开游戏本体，确认在同一虚拟桌面且未最小化（暂不支持安卓模拟器）。")
        if len(candidates) > 1:
            raise WindowStopped("检测到多个明日方舟游戏窗口，无法确认要读取哪一个。")
        hwnd = candidates[0]
        if self.iconic(hwnd):
            raise WindowStopped("明日方舟窗口已最小化，请先还原窗口（不用切到最前面）。")
        client = self._read_client(hwnd)
        if client.width < 640 or client.height < 360:
            raise WindowStopped("明日方舟画面尺寸无效，请保持游戏窗口展开。")
        return client

    def _is_transparent_overlay(self, hwnd, rect, left, top, right, bottom):
        """放行 Win11 不可见/鼠标穿透悬浮层（N/A卡监控、GameBar、输入法浮窗、极细阴影边缘），杜绝无窗口时的假遮挡。"""
        # 1) 仅擦到 1~2px 阴影或自动隐藏任务栏边缘，不构成真实遮挡
        ov_w = min(rect.right, right) - max(rect.left, left)
        ov_h = min(rect.bottom, bottom) - max(rect.top, top)
        if ov_w <= 2 or ov_h <= 2:
            return True
        cls_name = ""
        if callable(getattr(self, "class_name", None)):
            try:
                cls_name = self._window_class(hwnd)
            except Exception:
                cls_name = ""
        ex_fn = getattr(self, "ex_style", None)
        if callable(ex_fn):
            try:
                ex = int(ex_fn(hwnd, _GWL_EXSTYLE) or 0)
            except Exception:
                ex = 0
            # 2) 鼠标穿透的分层悬浮层：必须明确查出半透明 alpha<200，或是已知显卡内嵌穿透覆层（CEF-OSC-WIDGET/NvContainerWindowClass），
            # 严防仅设色键(LWA_COLORKEY)或透明度查询失败的实心穿透窗遮住游戏识别区被放行（P1-02）！
            if (ex & _WS_EX_TRANSPARENT) and (ex & _WS_EX_LAYERED):
                la_fn = getattr(self, "layered_attr", None)
                alpha_verified_translucent = False
                if callable(la_fn):
                    key, alpha, flags = w.DWORD(0), c.c_ubyte(255), w.DWORD(0)
                    try:
                        if la_fn(hwnd, c.byref(key), c.byref(alpha), c.byref(flags)):
                            if (flags.value & _LWA_ALPHA) and alpha.value < 200:
                                alpha_verified_translucent = True
                    except Exception:
                        pass
                if alpha_verified_translucent or cls_name in {"CEF-OSC-WIDGET", "NvContainerWindowClass"}:
                    return True
            # 3) 完全透明的分层窗（alpha <= 8）
            if ex & _WS_EX_LAYERED:
                la_fn = getattr(self, "layered_attr", None)
                if callable(la_fn):
                    key, alpha, flags = w.DWORD(0), c.c_ubyte(255), w.DWORD(0)
                    try:
                        if la_fn(hwnd, c.byref(key), c.byref(alpha), c.byref(flags)):
                            if (flags.value & _LWA_ALPHA) and alpha.value <= 8:
                                return True
                    except Exception:
                        pass
        # 4) 已知无害不可见桌面壳 / 输入法隐形窗口类（不再按类名盲放行 UWP/CoreWindow/NativeHWNDHost 等实心窗口，P1-03）
        if cls_name in _IGNORED_OVERLAY_CLASSES:
            return True
        # 5) 仅放行停在屏幕最右上角纯空白区（x>=86%, y<=22%，尺寸≤120×120）的迷你悬浮球（如迅雷球），
        # 严格避开左侧详情面板、顶部中央盟约条（奇迹/投资人/远见）及全部下半屏商店/备战/按钮区（P1-02）！
        win_w = max(0, rect.right - rect.left)
        win_h = max(0, rect.bottom - rect.top)
        game_w = max(1, right - left)
        game_h = max(1, bottom - top)
        if (win_w <= 120 and win_h <= 120 and (win_w * win_h) <= 12000
                and rect.left >= left + int(game_w * 0.86)
                and rect.bottom <= top + int(game_h * 0.22)):
            return True
        return False

    def _uncovered(self, hwnd, left, top, right, bottom):
        # 检查位于游戏之上的可见顶层窗口。跳过透明穿透悬浮层；真被实心窗口遮挡时明确报出窗口名。
        seen = {hwnd}
        while (hwnd := self.previous(hwnd, 3)):  # GW_HWNDPREV
            if hwnd in seen or len(seen) >= 1024:
                raise WindowStopped("窗口顺序正在变化，无法确认游戏无遮挡。")
            seen.add(hwnd)
            if not self.visible(hwnd) or self.iconic(hwnd):
                continue
            rect = w.RECT()
            _require(self.outer(hwnd, c.byref(rect)), "无法确认上层窗口范围")
            if (rect.right <= left or rect.left >= right or rect.bottom <= top
                    or rect.top >= bottom or rect.left >= rect.right or rect.top >= rect.bottom):
                continue
            # DWMWA_CLOAKED 指示系统实际隐藏的窗口。
            hidden = w.DWORD()
            if self.dwm_attr(hwnd, 14, c.byref(hidden), c.sizeof(hidden)) == 0 and hidden.value:
                continue
            if self._is_transparent_overlay(hwnd, rect, left, top, right, bottom):
                continue
            label = ""
            if callable(getattr(self, "last_title", None)):
                try:
                    label = self._window_text(hwnd).strip()
                except Exception:
                    label = ""
            if not label and callable(getattr(self, "class_name", None)):
                try:
                    cls = self._window_class(hwnd).strip()
                    label = "任务栏" if cls in {"Shell_TrayWnd", "Shell_SecondaryTrayWnd"} else cls
                except Exception:
                    label = ""
            if label:
                raise WindowStopped(f"有其他窗口（{label}）挡住了游戏画面，已停止。")
            raise WindowStopped("有其他窗口挡住了游戏画面，已停止。")

    def confirm_target(self, hwnd, x, y):
        at = self.window_at(w.POINT(x, y))
        if not at or self.ancestor(at, 2) != hwnd or self.foreground() != hwnd:
            raise WindowStopped("鼠标目标被遮挡或游戏已切出，已停止。")

    def pressed(self, vk):
        return bool(self.state(vk) & 0x8000)

    def move(self, x, y):
        _require(self.cursor(x, y), "无法定位鼠标")
        # Windows 多屏异 DPI 缩放（如主屏 150% + 副屏 100%）下，首次跨屏 SetCursorPos 常被按旧屏 DPI 映射偏移；
        # 若首跳未落到目标像素附近，立即补发最多 2 次 SetCursorPos 让光标在目标屏 DPI 空间精准归位。
        pos = w.POINT()
        for _ in range(2):
            if self.get_cursor(c.byref(pos)) and abs(pos.x - x) <= 2 and abs(pos.y - y) <= 2:
                break
            _require(self.cursor(x, y), "无法定位鼠标")
        self.confirm_cursor(x, y)

    def confirm_cursor(self, x, y):
        pos = w.POINT()
        _require(self.get_cursor(c.byref(pos)), "无法复核鼠标位置")
        if abs(pos.x - x) > 2 or abs(pos.y - y) > 2:
            raise WindowStopped("鼠标位置发生变化，已取消点击。")

    def emit(self, vk, down):
        event = _Input()
        if vk == _MOUSE_LEFT:
            event.type = 0
            event.data.mouse.flags = 0x0002 if down else 0x0004
        else:
            event.type = 1
            event.data.keyboard.vk = vk
            event.data.keyboard.scan = self.map_key(vk, 0)
            event.data.keyboard.flags = 0 if down else 0x0002
        _require(self.send(1, c.byref(event), c.sizeof(event)) == 1, "游戏输入发送失败。" + _PERMISSION_HINT)


_api = None
_api_lock = threading.Lock()


def winapi():
    global _api
    with _api_lock:
        if _api is None:
            _api = WinAPI()
        return _api


class Dib:
    """一个线程内按原生截图宽高复用。输出为独立的 BGR 数组。"""

    SRCCOPY = 0x00CC0020

    def __init__(self, api, source, width, height):
        self.api = api
        self.width, self.height = width, height
        self.dc = self.dib = self.old = self.pixels = None
        try:
            self.dc = _require(api.create_dc(source), "创建截图画布失败")
            info = _BitmapInfo()
            h = info.header
            h.size, h.width, h.height = c.sizeof(_BitmapHeader), width, -height
            h.planes, h.depth = 1, 32
            bits = c.c_void_p()
            self.dib = _require(api.create_dib(source, c.byref(info), 0,
                                               c.byref(bits), None, 0), "创建截图缓存失败")
            _require(bits.value, "截图缓存为空")
            old = api.select(self.dc, self.dib)
            if not old or old == c.c_void_p(-1).value:
                raise WindowStopped("绑定截图缓存失败。")
            self.old = old
            raw = (c.c_ubyte * (width * height * 4)).from_address(bits.value)
            self.pixels = np.ctypeslib.as_array(raw).reshape(height, width, 4)
        except BaseException:
            self.close()
            raise

    def copy(self, source, x, y):
        _require(self.api.blit(self.dc, 0, 0, self.width, self.height,
                               source, x, y, self.SRCCOPY), "截取游戏画面失败")
        _require(self.api.flush(), "等待截图完成失败")
        import cv2
        return cv2.cvtColor(self.pixels, cv2.COLOR_BGRA2BGR)

    def copy_window(self, hwnd):
        """使用 PrintWindow 直接读取单个窗口客户区，避免截取遮在上面的其他窗口。"""
        _require(self.api.print_window(hwnd, self.dc, _PW_CLIENT_RENDER_FULL),
                 "直接读取游戏窗口画面失败。" + _PERMISSION_HINT)
        _require(self.api.flush(), "等待窗口截图完成失败")
        import cv2
        bgr = cv2.cvtColor(self.pixels, cv2.COLOR_BGRA2BGR)
        if not np.any(bgr):
            raise WindowStopped("直接读取游戏窗口得到黑屏，请确认游戏未最小化且画面正常显示。")
        return bgr

    def close(self):
        self.pixels = None
        if self.dc and self.old:
            self.api.select(self.dc, self.old)
            self.old = None
        if self.dib:
            self.api.delete(self.dib)
            self.dib = None
        if self.dc:
            self.api.delete_dc(self.dc)
            self.dc = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
