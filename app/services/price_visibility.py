#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 价格可见性统一策略服务（零 app / flask / db 依赖）。
#
# 设计约束：
# 1. 不导入 app、routes、flask、flask_login 或 db，所有输入（用途、角色、价格开关）由调用方显式传入。
# 2. 严格区分两类合法业务口径，严禁合并为单一布尔值：
#    - OPENING_MAINTENANCE（期初建账/单据编辑页计价维护）：即使关闭全局价格维度，
#      admin 与 warehouse 仍须可在期初维护页录入/调整单价与金额，保证建账不断档；
#      非维护角色即使开启价格维度也不具备期初计价维护资格。
#    - DOCUMENT_QUERY / REPORT_DISPLAY / EXPORT_CSV_EXCEL / PRINT_PREVIEW（查询、报表、导出、打印）：
#      无论角色，一律遵循全局价格开关，关价时必须隐价。
from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import Enum
from typing import Any

OPENING_PRICE_MAINTENANCE_ROLES = frozenset({'admin', 'warehouse'})
DEFAULT_PRICE_KEYS = ('price', 'amount')


class PricePurpose(str, Enum):
    """声明当前价格判定所处的业务用途，防止把维护口径与查询/导出/打印口径混为一谈。"""

    OPENING_MAINTENANCE = 'opening_maintenance'
    DOCUMENT_QUERY = 'document_query'
    REPORT_DISPLAY = 'report_display'
    EXPORT_CSV_EXCEL = 'export_csv_excel'
    PRINT_PREVIEW = 'print_preview'


_GLOBAL_SWITCH_PURPOSES = frozenset({
    PricePurpose.DOCUMENT_QUERY,
    PricePurpose.REPORT_DISPLAY,
    PricePurpose.EXPORT_CSV_EXCEL,
    PricePurpose.PRINT_PREVIEW,
})


def _normalize_role(role: str | None) -> str:
    if not isinstance(role, str):
        return ''
    return role.strip().lower()


def _coerce_purpose(purpose: PricePurpose | str) -> PricePurpose:
    if isinstance(purpose, PricePurpose):
        return purpose
    if isinstance(purpose, str):
        normalized = purpose.strip().lower()
        for member in PricePurpose:
            if member.value == normalized:
                return member
    raise ValueError(f'不支持的价格用途: {purpose!r}')


def can_maintain_opening_price(role: str | None) -> bool:
    """判断角色是否具备期初计价维护资格（仅 admin / warehouse）。"""
    return _normalize_role(role) in OPENING_PRICE_MAINTENANCE_ROLES


def can_expose_price(
    purpose: PricePurpose | str,
    role: str | None = None,
    *,
    price_enabled: bool,
) -> bool:
    """按业务用途、角色与全局价格开关统一裁决是否允许暴露价格。

    - OPENING_MAINTENANCE：仅取决于角色是否为 admin / warehouse，不受全局关价阻断；
    - DOCUMENT_QUERY / REPORT_DISPLAY / EXPORT_CSV_EXCEL / PRINT_PREVIEW：
      所有角色统一遵循 price_enabled，关价一律隐藏；
    - 未知用途抛出 ValueError（fail-closed），避免拼写错误静默泄价。
    """
    resolved = _coerce_purpose(purpose)
    if resolved is PricePurpose.OPENING_MAINTENANCE:
        return can_maintain_opening_price(role)
    if resolved in _GLOBAL_SWITCH_PURPOSES:
        return bool(price_enabled)
    raise ValueError(f'未配置裁决规则的价格用途: {resolved!r}')


def filter_price_keys(
    record: Mapping[str, Any],
    *,
    expose: bool,
    keys: Iterable[str] = DEFAULT_PRICE_KEYS,
) -> dict[str, Any]:
    """按策略结果过滤响应字典中的价格键，返回浅拷贝且不原地修改入参。"""
    result = dict(record)
    if expose:
        return result
    for key in keys:
        result.pop(key, None)
    return result


def mask_price_value(
    value: Any,
    *,
    expose: bool,
    hidden_value: Any = None,
) -> Any:
    """按策略结果返回原始价格值或脱敏占位值（关价默认留空 None，不以 0 冒充真实零元）。"""
    return value if expose else hidden_value


# AI_TASK: AI-C01
# 关价输出子修复 AI-C01-FIX-PRICE-20261216-001，验收见开发台账。
def without_sales_price_fields(payload):
    """销售检查的证据和展示区均包含原单副本，返回新结构，不改变内部校验输入。"""
    if isinstance(payload, (list, tuple)):
        return [without_sales_price_fields(item) for item in payload]
    if not isinstance(payload, Mapping):
        return payload
    hidden = ('price', 'amount', 'tax_rate', 'tax_included_amount', 'total_amount',
              'shipped_amount', 'shipped_amount_known', 'shipped_amount_exact')
    return {key: without_sales_price_fields(value) for key, value in payload.items() if key not in hidden}
