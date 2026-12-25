"""现代本地桌面界面（零额外大依赖，通过本机 127.0.0.1 服务 + 独立窗口运行）。"""
from .server import WebAppServer
from .launcher import launch_desktop_window

__all__ = ["WebAppServer", "launch_desktop_window"]
