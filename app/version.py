"""卫戍协议小助手版本号与发布元数据。"""
from __future__ import annotations

import re

APP_VERSION = "2.1.10"
# SHELL_VERSION 仅在打包的底层二进制依赖（Python / RapidOCR / ONNXRuntime / OpenCV）变动时递增。
# 日常策略/识别/界面修复保持相同 SHELL_VERSION，用户可通过 <1MB 热更新包原地升级。
SHELL_VERSION = 2

REPO_SLUG = "Hidden-Player/stronghold-protocol-assistant"
RELEASES_PAGE = f"https://github.com/{REPO_SLUG}/releases/latest"
MANIFEST_RAW_URL = f"https://github.com/{REPO_SLUG}/releases/latest/download/update_manifest.json"


def parse_version(text: str) -> tuple[int, ...]:
    """将 'v2.1.0' / '2.1.0' 等版本号解析为可比较的整数元组。"""
    nums = [int(x) for x in re.findall(r"\d+", str(text or ""))]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    return parse_version(candidate) > parse_version(current)
