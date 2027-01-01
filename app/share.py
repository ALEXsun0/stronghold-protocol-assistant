"""策略配置安全分享（导出 / 导入）：仅同步策略与目标，绝不覆盖本机锁格、校位与快捷键。"""
from __future__ import annotations

from copy import deepcopy
import json

from .rules import DEFAULT, settings, strip_elite

SHARE_SCHEMA = "garrison-share-v1"
MAX_SHARE_BYTES = 64 * 1024

# 仅允许分享的纯策略与目标字段；绝不包含本机棋盘状态、校位、热键、常用名单或路径。
SHARE_FIELDS = (
    "strategy",
    "targets",
    "earn_targets",
    "earn_mode",
    "speed_mode",
    "refresh_mode",
    "use_coin_gear",
    "use_mimic_gear",
    "keep",
    "clear_gear",
    "buy_gear_enabled",
    "buy_gear_min_money",
    "buy_keep",
    "balance",
    "low",
    "high",
    "collect",
    "skip_coins",
    "limit",
    "stop_money",
    "stop_elites",
    "stop_bond_999",
    "bond_caps",
    "auto_upgrade_6",
    "upgrade_buffer",
    "vision_warmup",
    "beacon_enabled",
    "beacon_targets",
    "beacon_min_money",
    "beacon_max_stock",
    "beacon_hold_without",
)


def export_share_config(cfg, *, app_version: str = "") -> dict:
    """将当前配置中的策略与目标部分导出为可复制分享的 JSON 字典。"""
    clean = settings(cfg)
    payload = {}
    for key in SHARE_FIELDS:
        val = deepcopy(clean[key])
        if key == "beacon_targets":
            for row in val:
                row["sent"] = 0
        payload[key] = val
    return {
        "schema": SHARE_SCHEMA,
        "app_version": str(app_version or ""),
        "config": payload,
    }


def import_share_config(
    current_cfg,
    raw_payload,
    *,
    valid_operators=None,
    valid_items=None,
) -> tuple[dict, dict]:
    """校验并合并分享配置到当前配置，完整保留本机格位、精锐锁、装备仓、校位与快捷键。"""
    if isinstance(raw_payload, (bytes, bytearray)):
        if len(raw_payload) > MAX_SHARE_BYTES:
            raise ValueError("分享配置体积过大（上限 64 KB）。")
        raw_payload = raw_payload.decode("utf-8")
    if isinstance(raw_payload, str):
        text = raw_payload.strip()
        if not text:
            raise ValueError("请先粘贴要导入的策略配置内容。")
        if len(text.encode("utf-8")) > MAX_SHARE_BYTES:
            raise ValueError("分享配置体积过大（上限 64 KB）。")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"策略配置 JSON 格式不正确（第 {exc.lineno} 行）。") from exc
    elif isinstance(raw_payload, dict):
        encoded = json.dumps(raw_payload, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_SHARE_BYTES:
            raise ValueError("分享配置体积过大（上限 64 KB）。")
        data = raw_payload
    else:
        raise ValueError("策略配置格式无效，请粘贴完整的 JSON 分享码。")

    if not isinstance(data, dict):
        raise ValueError("策略配置顶层必须是 JSON 对象。")
    if data.get("schema") != SHARE_SCHEMA:
        raise ValueError("不支持的分享配置格式（需要 garrison-share-v1）。")
    incoming = data.get("config")
    if not isinstance(incoming, dict):
        raise ValueError("分享配置缺少 config 字段。")

    op_set = set(valid_operators) if valid_operators else None
    item_set = set(valid_items) if valid_items else None

    if op_set is not None:
        for field in ("targets", "earn_targets", "beacon_targets"):
            rows = incoming.get(field)
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        nm = str(row.get("name", "")).strip()
                        if nm and nm not in op_set:
                            raise ValueError(f"分享配置包含当前图鉴未收录的干员「{nm}」。")

    if item_set is not None:
        keep_raw = incoming.get("keep")
        if isinstance(keep_raw, dict):
            for k in keep_raw:
                base, _ = strip_elite(k)
                if base and base not in item_set and str(k).strip() not in item_set:
                    raise ValueError(f"分享配置包含当前图鉴未收录的装备「{k}」。")

    base_cfg = settings(current_cfg)
    merged = deepcopy(base_cfg)
    applied_fields = []
    ignored_fields = []
    for key, val in incoming.items():
        if key in SHARE_FIELDS and key in DEFAULT:
            copied = deepcopy(val)
            if key == "beacon_targets" and isinstance(copied, list):
                for row in copied:
                    if isinstance(row, dict):
                        row["sent"] = 0
            merged[key] = copied
            applied_fields.append(key)
        else:
            ignored_fields.append(str(key))

    validated = settings(merged)
    report = {
        "applied_count": len(applied_fields),
        "ignored_fields": sorted(set(ignored_fields)),
        "strategy": validated.get("strategy") or "",
        "targets_enabled": sum(1 for r in validated["targets"] if r.get("enabled")),
        "keep_total": sum(validated["keep"].values()),
    }
    return validated, report
