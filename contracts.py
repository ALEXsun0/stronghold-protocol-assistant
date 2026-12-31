"""所有面向图像的格号从 0 开始，界面与账本用 1 到 10。"""
from dataclasses import dataclass

# 只允许不输入文字的单键。配置校验与 Windows 轮询共用同一张表。
HOTKEY_VKS = {
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    "HOME": 0x24, "END": 0x23, "INSERT": 0x2D, "PAUSE": 0x13,
    "PAGEUP": 0x21, "PAGEDOWN": 0x22,
}


@dataclass
class Scene:
    kind: str = 'unknown'
    free: float = 0.0
    enabled: bool = False
    cards: tuple[str, ...] = ('',) * 6
    prices: tuple[int | None, ...] = (None,) * 6
    money: int | None = None
    bench: tuple[int, ...] = (-1,) * 10
    gear: tuple[int, ...] = (-1,) * 5
    equipment: tuple[str, ...] = ('',) * 5
    signature: object = None
    aligned: bool = False
    pending: bool | None = None
    coins: tuple[tuple[int, int], ...] = ()
