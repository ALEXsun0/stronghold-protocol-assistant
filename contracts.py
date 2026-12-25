"""所有面向图像的格号从 0 开始，界面与账本用 1 到 10。"""
from dataclasses import dataclass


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
