#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""移动端入库（采购入库 / 其他入库含生产退料）业务规范与备注构造服务。"""

DEFAULT_OTHER_IN_PURPOSES = ('生产退料', '盘盈补录', '样品归还', '其他入库')

_PURCHASE_ALIASES = frozenset({'', 'purchase', 'purchase_in', '采购', '采购入库'})
_OTHER_IN_ALIASES = frozenset({'other', 'other_in', '其他', '其他入库', '生产退料', 'production_return'})
_PRODUCT_IN_ALIASES = frozenset({'product', 'product_in', '产品', '产品入库'})
_FORBIDDEN_SALES_RETURN_ALIASES = frozenset({'sales_return', '销售退货', '销售退货入库'})


def normalize_mobile_inbound_business_type(raw_type):
    """归一化移动端入库业务类型，返回 (business_type, order_prefix, error)。

    支持采购入库（IN）、其他入库/生产退料（OI），并保留产品入库（PI）向后兼容；
    明确拒绝销售退货入库，避免绕过电脑端销售退货可退余量校验。
    """
    raw = str(raw_type or '').strip()
    lower = raw.lower()
    if lower in _FORBIDDEN_SALES_RETURN_ALIASES or raw in _FORBIDDEN_SALES_RETURN_ALIASES:
        return None, None, '移动端不支持销售退货入库，请在电脑端操作以校验可退余量'
    if lower in _OTHER_IN_ALIASES or raw in _OTHER_IN_ALIASES:
        return '其他入库', 'OI', None
    if lower in _PRODUCT_IN_ALIASES or raw in _PRODUCT_IN_ALIASES:
        return '产品入库', 'PI', None
    if lower in _PURCHASE_ALIASES or raw in _PURCHASE_ALIASES:
        return '采购入库', 'IN', None
    return None, None, '不支持的入库业务类型，移动端仅支持采购入库或其他入库'


def resolve_mobile_inbound_purpose(business_type, raw_purpose):
    """按业务类型解析移动端入库用途，保留非空自定义输入并对齐默认口径。"""
    text = str(raw_purpose or '').strip()[:100]
    if text:
        return text
    if business_type == '其他入库':
        return '生产退料'
    return 'Android扫码入库'


def compose_other_in_remark(raw_remark, *, department_name='', returner_name=''):
    """把退料/交料部门、退料/交料人与手工备注合并写入 InOrder.remark（不改表结构）。"""
    remark_text = str(raw_remark or '').strip()
    dept_text = str(department_name or '').strip()
    person_text = str(returner_name or '').strip()

    tags = []
    if dept_text and f'退料部门：{dept_text}' not in remark_text:
        tags.append(f'退料部门：{dept_text}')
    if person_text and f'退料人：{person_text}' not in remark_text:
        tags.append(f'退料人：{person_text}')

    prefix = '；'.join(tags)
    if prefix and remark_text:
        merged = f'{prefix}｜{remark_text}'
    elif prefix:
        merged = prefix
    elif remark_text:
        merged = remark_text
    else:
        merged = 'Android原生端提交'
    return merged[:500]
