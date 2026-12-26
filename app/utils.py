#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
工具函数模块
包含：通用工具函数、序列化函数、库存操作函数、权限装饰器等
"""

import json
import os
import re
import shutil
import uuid
import html.parser
import logging
import math
from datetime import datetime, date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import wraps

from flask import request, jsonify, current_app, has_app_context, redirect, url_for, flash
from flask_login import current_user

from db import db


# ==================== 数值处理 ====================
def format_file_size(size):
    """格式化文件大小"""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size < 1024:
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} TB"


def format_quantity(value, min_decimals=0):
    """Read-only quantity display: up to four decimals, optional minimum precision.

    Four decimal places retain the existing opening-stock input step (0.0001).
    This formatter must not be used to change stored quantities or stock checks.
    """
    if value is None or value == '':
        return ''
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return ''
        rounded = number.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return ''
    text = format(rounded, 'f').rstrip('0').rstrip('.') if rounded else '0'
    if min_decimals:
        integer, _, fraction = text.partition('.')
        return integer + '.' + fraction.ljust(min_decimals, '0')
    return text


def inventory_alert_status_label(status, stock, min_stock, safety_stock):
    """Describe the exact comparison without changing the warning band."""
    if status == 'low':
        return '等于最低库存' if stock == min_stock else '低于最低库存'
    if status == 'danger':
        return '等于安全库存' if stock == safety_stock else '低于安全库存'
    return '未启用预警' if status == 'disabled' else '正常'


def round_to_2_decimals(value):
    """将数值四舍五入到2位小数（ROUND_HALF_UP，符合财务习惯）。

    F4.1: 原实现 ``round(fval * 100) / 100`` 有两处偏差：
      1) Python 内置 round 为银行家舍入（half-to-even），1.005 会变 1.00；
      2) ``fval * 100`` 引入二进制浮点误差（如 1.005*100 = 100.49999…）。
    改用 Decimal(str(fval)) + ROUND_HALF_UP，按十进制字面精确舍入：
      round_to_2_decimals(1.005) == 1.01，round_to_2_decimals(1234.565) == 1234.57。

    P0-BUGFIX: 拒绝 NaN/Infinity。float('nan') 不抛异常但会污染
    Material.stock，导致该物料库存永久失效。非有限值统一返回 0.0。
    """
    if value is None:
        return 0.0
    try:
        fval = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(fval):
        return 0.0
    # str(fval) 取 float 的最短十进制表示，避免 fval*100 的二进制误差
    return float(Decimal(str(fval)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def round_money_product(quantity, price):
    """先乘精确十进制输入，再按既有 HALF_UP 口径舍入到分。

    不接收无法表示或无法保留分值的结果；不回写历史金额。
    """
    left = Decimal(str(quantity))
    right = Decimal(str(price))
    if not left.is_finite() or not right.is_finite():
        raise ValueError('金额数量或单价不是有限数值')
    for value in (left, right):
        converted = float(value)
        if not math.isfinite(converted) or Decimal(str(converted)) != value:
            raise ValueError('金额数量或单价超出可精确处理范围')
    with localcontext() as context:
        context.prec = max(80, len(left.as_tuple().digits) + len(right.as_tuple().digits) + 4)
        amount = left * right
        if not math.isfinite(float(amount)):
            raise ValueError('金额超出可精确处理范围')
        context.prec = max(context.prec, amount.adjusted() + 4)
        rounded = amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        result = float(rounded)
        if not math.isfinite(result) or Decimal(str(result)) != rounded:
            raise ValueError('金额超出可精确处理范围')
        return result


STOCK_COMPARE_EPSILON = 1e-6


def normalize_stock_quantity(value):
    """Normalize stock quantities to the business precision used by the UI."""
    normalized = round_to_2_decimals(value)
    return 0.0 if abs(normalized) < STOCK_COMPARE_EPSILON else normalized


def is_stock_sufficient(current_stock, required_quantity):
    """Compare stock values at two-decimal business precision."""
    current = normalize_stock_quantity(current_stock)
    required = normalize_stock_quantity(required_quantity)
    return current + STOCK_COMPARE_EPSILON >= required


def parse_float_value(value, default=0):
    """安全地解析浮点数值。

    P0-BUGFIX: 用 math.isfinite 拦截 NaN/Infinity。
    float('nan') 不抛异常，且 nan <= 0 为 False，会绕过上游
    `if quantity <= 0` 校验进入库存，导致 Material.stock 被污染为 NaN。

    BUG-2026-09-16-015：`default=None` 时不得崩溃。
    调用方用 `parse_float_value(x, None)` 表示"解析不出来就给我 None，
    我自己报错"（期初导入/批量保存的"数量必填且必须合法"校验）。
    但原实现的无条件 `float(default)` 在 default=None 时抛 TypeError，
    被上层 except Exception 兜成 500「服务器内部错误」——用户只是把数量
    填成了非数字/负数/留空，却拿到 500，真实原因（哪一行、哪里错）全丢。
    现在 default 为 None 时直接返回 None，让调用方走自己的友好报错分支；
    非 None 的 default 行为完全不变（存量调用方零影响）。
    """
    try:
        if value is None or value == '':
            return float(default) if default is not None else None
        result = float(value)
        if not math.isfinite(result) or result < 0:
            return float(default) if default is not None else None
        return result
    except (TypeError, ValueError):
        return float(default) if default is not None else None


def parse_non_negative_price(value, default=0.0, field_label='单价', item_label='', strict=True):
    """解析非负单价：空值走 default，0 合法，负数一律返回错误文案。

    返回 ``(parsed_float_or_default, error_message_or_None)``。
    - 无论 ``strict`` 取何值，任何负数值均明确报错，绝不静默回退默认值；
    - ``strict=True``（默认）时，非数字文本、bool 及 NaN/Infinity 均明确报错；
    - ``strict=False`` 时，对非数字文本/非有限正数沿用既有 ``default`` 回退口径，
      供常规已知单价编辑路径兼容既有历史契约。
    """
    prefix = item_label or ''
    fallback = float(default) if default is not None else None
    if value is None or (isinstance(value, str) and not value.strip()):
        return fallback, None
    if isinstance(value, bool):
        if strict:
            return None, f'{prefix}{field_label}格式不正确'
        return fallback, None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        if strict:
            return None, f'{prefix}{field_label}格式不正确'
        return fallback, None
    if parsed < 0:
        return None, f'{prefix}{field_label}不能小于0'
    if not math.isfinite(parsed):
        if strict:
            return None, f'{prefix}{field_label}格式不正确'
        return fallback, None
    return parsed, None


def parse_int_value(value, default=0, minimum=None, maximum=None):
    """安全地解析整型数值。

    系统设置或表单中的整型字段（如 ``alert_days``、``limit``、``window_hours``、
    标签模板的 ``cols``/``rows`` 等）可能传入空串、非数字字符串或 None，
    直接 ``int()`` 会抛 ``ValueError``/``TypeError`` 导致 500。这里统一兜底，
    解析失败或越界时回落到 ``default``，并对 ``minimum``/``maximum`` 做夹紧。
    """
    try:
        if value is None or value == '':
            parsed = None if default is None else int(default)
        else:
            parsed = int(value)
    except (TypeError, ValueError):
        parsed = None if default is None else int(default)
    if parsed is None:
        return None
    if minimum is not None and parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


def parse_date_value(value, default=None):
    """安全地解析日期值"""
    if not value:
        return default
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value), '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return default


# ==================== 序列化函数 ====================
def serialize_unit(unit):
    if not unit:
        return None
    return {
        'id': unit.id,
        'code': unit.code or '',
        'name': unit.name,
    }


def serialize_supplier(supplier):
    if not supplier:
        return None
    return {
        'id': supplier.id,
        'code': supplier.code or '',
        'name': supplier.name,
        'contact': supplier.contact or '',
        'phone': supplier.phone or '',
        'address': supplier.address or '',
    }


def serialize_customer(customer):
    if not customer:
        return None
    return {
        'id': customer.id,
        'code': customer.code or '',
        'name': customer.name,
        'contact': customer.contact or '',
        'phone': customer.phone or '',
        'address': customer.address or '',
    }


def serialize_material(material, *, quantity_only=False):
    if not material:
        return None
    
    unit_obj = None
    try:
        unit_rel = getattr(material, 'unit', None)
        if unit_rel is not None:
            unit_obj = serialize_unit(unit_rel)
    except Exception:
        unit_obj = None
    
    return {
        'id': material.id or 0,
        'code': material.code or '',
        'name': material.name or '',
        'brand': material.brand or '',
        'spec': material.spec or '',
        'storage_location': getattr(material, 'storage_location', None) or '',
        'purpose': material.purpose or '',
        'supply_type': getattr(material, 'supply_type', None) or '',
        'lead_time_days': int(getattr(material, 'lead_time_days', 0) or 0),
        **({} if quantity_only else {'price': float(material.price or 0)}),
        'stock': float(format_quantity(material.stock or 0) or 0),
        'unit': unit_obj,
    }


def serialize_material_legacy(material):
    if not material:
        return None
    return {
        'id': material.id,
        'code': material.code,
        'name': material.name,
        'brand': material.brand or '',
        'spec': material.spec or '',
        'storage_location': getattr(material, 'storage_location', None) or '',
        'purpose': material.purpose or '',
        'supply_type': getattr(material, 'supply_type', None) or '',
        'lead_time_days': int(getattr(material, 'lead_time_days', 0) or 0),
        'price': material.price or 0,
        'stock': float(format_quantity(material.stock or 0) or 0),
        'unit': material.unit.name if material.unit else '',
    }


def serialize_bom_item(item):
    return {
        'id': item.id,
        'material_id': item.material_id,
        'material_code': item.material.code if item.material else '',
        'material_name': item.material.name if item.material else '',
        'material_spec': item.material.spec if item.material else '',
        'quantity': item.quantity or 0,
        'unit_id': item.unit_id,
        'unit_cost': item.unit_cost or 0,
        'total_cost': item.total_cost or 0,
        'scrap_rate': float(getattr(item, 'scrap_rate', 0) or 0),
        'usage': item.usage or '',
        'remark': item.remark or '',
    }


def serialize_bom(bom):
    return {
        'id': bom.id,
        'bom_no': bom.bom_no,
        'product_code': bom.product_code,
        'product_name': bom.product_name,
        'version': bom.version,
        'status': bom.status,
        'level': bom.level or 1,
        'total_cost': bom.total_cost or 0,
        'created_at': bom.created_at.strftime('%Y-%m-%d %H:%M') if bom.created_at else '',
        'remark': bom.remark or '',
        'materials': [serialize_bom_item(item) for item in bom.items],
    }


# ==================== 库存操作 ====================
def check_stock_sufficient(material, required_quantity):
    """检查库存是否充足，返回(是否充足, 当前库存, 错误信息)"""
    if not material:
        return False, 0, '物料不存在'
    current_stock = normalize_stock_quantity(material.stock or 0)
    required_quantity = normalize_stock_quantity(required_quantity)
    if not is_stock_sufficient(current_stock, required_quantity):
        return False, current_stock, f'物料 {material.code} 库存不足，当前库存：{current_stock:.2f}，需要：{required_quantity:.2f}'
    return True, current_stock, ''


# ==================== 订单工具 ====================
def recalculate_order_total(order):
    if not order:
        return 0
    from sqlalchemy import inspect
    state = inspect(order, raiseerr=False)
    if state is not None and state.persistent:
        state.session.flush()
        state.session.expire(order, ['items'])
    total = sum((item.amount or 0) for item in order.items)
    order.total_amount = total
    return total


# ==================== 打印模板工具 ====================
# 服务端 Excel 导入使用 openpyxl。
ALLOWED_EXCEL_EXTENSIONS = {'.xlsx'}


def validate_excel_extension(filename):
    """校验上传文件扩展名是否为 Excel。

    返回 (is_valid, error_msg)。校验失败时 error_msg 为中文提示，
    成功时 error_msg 为空字符串。统一在所有 Excel 导入路由调用，
    避免恶意文件（如 .html/.svg）触发解析异常或被 openpyxl 误处理。
    """
    if not filename:
        return False, '请选择要导入的文件'
    ext = os.path.splitext(filename)[1].lower()
    if ext == '.xls':
        return False, '旧版 .xls 文件请用 Excel 或 WPS 另存为 .xlsx 后重新导入'
    if ext not in ALLOWED_EXCEL_EXTENSIONS:
        return False, f'仅支持 .xlsx 格式，当前文件类型：{ext or "未知"}'
    return True, ''


# m-03：Excel 导入全局大小上限（5MB）。
# 业务导入文件通常 < 1MB；超过 5MB 多为误传或恶意上传，
# 提前拒绝可避免 openpyxl 把整份文件读入内存导致 OOM/超时。
MAX_EXCEL_IMPORT_BYTES = 5 * 1024 * 1024  # 5MB


def validate_excel_size(file_storage):
    """校验上传 Excel 文件大小是否在 5MB 以内。

    参数 file_storage 支持 Flask FileStorage（有 .stream 或 .read()）或
    普通文件对象（有 .seek/.tell）。返回 (is_valid, error_msg)。
    不会消费流：先记当前位置再 seek(0,2) 取 size，最后 seek 回原位置。
    """
    if file_storage is None:
        return True, ''
    # Flask FileStorage：优先用 content_length 头
    content_length = getattr(file_storage, 'content_length', None) or 0
    if content_length:
        try:
            if int(content_length) > MAX_EXCEL_IMPORT_BYTES:
                return False, f'文件过大（{int(content_length) // 1024 // 1024}MB），Excel 导入上限为 5MB'
        except (TypeError, ValueError):
            pass
    # 兜底：直接读取文件指针大小
    try:
        if hasattr(file_storage, 'stream'):
            stream = file_storage.stream
            pos = stream.tell() if hasattr(stream, 'tell') else None
            stream.seek(0, 2)  # seek to end
            size = stream.tell()
            if pos is not None and hasattr(stream, 'seek'):
                stream.seek(pos)
            if size > MAX_EXCEL_IMPORT_BYTES:
                return False, f'文件过大（{size // 1024 // 1024}MB），Excel 导入上限为 5MB'
        elif hasattr(file_storage, 'seek') and hasattr(file_storage, 'tell'):
            pos = file_storage.tell()
            file_storage.seek(0, 2)
            size = file_storage.tell()
            file_storage.seek(pos)
            if size > MAX_EXCEL_IMPORT_BYTES:
                return False, f'文件过大（{size // 1024 // 1024}MB），Excel 导入上限为 5MB'
    except Exception:
        # 读流失败不阻断业务，由后置读取逻辑自然报错
        return True, ''
    return True, ''


# ==================== 打印 HTML 模板净化 ====================
# 用户自定义 HTML 打印模板经 SandboxedEnvironment 渲染后，仍可能包含 <script>、
# <iframe>、on* 事件属性等危险内容（管理员账号被攻破时会触发存储型 XSS）。
# 由于 wheelhouse 无 bleach/nh3，这里用标准库 html.parser 实现白名单净化器。

# 不需要闭合的标签（HTML void elements）
_VOID_TAGS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}

# 必须连同内容一起丢弃的危险标签
_DANGEROUS_PRINT_TAGS = {'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form',
                         'input', 'button', 'textarea', 'select', 'option', 'link', 'meta',
                         'base', 'svg', 'math', 'frame', 'frameset', 'noscript', 'template'}

# 允许的标签白名单（打印模板常用排版/表格/图片标签）
_ALLOWED_PRINT_TAGS = {
    'a', 'abbr', 'address', 'article', 'aside', 'b', 'blockquote', 'br', 'caption',
    'center', 'cite', 'code', 'col', 'colgroup', 'dd', 'del', 'details', 'dfn',
    'div', 'dl', 'dt', 'em', 'figcaption', 'figure', 'font', 'footer', 'h1', 'h2',
    'h3', 'h4', 'h5', 'h6', 'header', 'hr', 'i', 'img', 'ins', 'kbd', 'li', 'main',
    'mark', 'nav', 'ol', 'p', 'pre', 'q', 's', 'section', 'small', 'span', 'strong',
    'sub', 'summary', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'time',
    'tr', 'u', 'ul', 'var', 'wbr',
}

# 允许的属性白名单（按标签不区分，统一过滤）
_ALLOWED_PRINT_ATTRS = {
    'align', 'alt', 'bgcolor', 'border', 'cellpadding', 'cellspacing', 'class',
    'color', 'colspan', 'datetime', 'face', 'height', 'href', 'id', 'lang', 'rel',
    'rowspan', 'size', 'span', 'src', 'style', 'target', 'title', 'valign', 'width',
    'nowrap', 'scope', 'headers',
}


def _has_dangerous_protocol(value: str) -> bool:
    """检查 URL 属性值是否包含 javascript:/vbscript:/data: 等危险协议。"""
    # PC-P2-02：清除全部 ASCII 控制字符与空白（含内嵌换行/制表符），防 java\nscript: 绕过
    stripped = re.sub(r'[\x00-\x20]+', '', value or '').lower()
    for proto in ('javascript:', 'vbscript:', 'data:', 'file:'):
        if stripped.startswith(proto):
            return True
    return False


def _sanitize_excel_cell(value):
    """防 Excel 公式注入（PC-P2-01）：以 =/+/-/@/Tab/CR 开头的文本前缀单引号，纯数字字符串原样保留。"""
    if not isinstance(value, str) or not value:
        return value
    first = value[0]
    if first in ('=', '+', '-', '@', '\t', '\r'):
        if first in ('+', '-'):
            try:
                float(value)
                return value
            except ValueError:
                pass
        return "'" + value
    return value


def _escape_attr(value: str) -> str:
    """转义属性值中的双引号和 &，防止属性注入。"""
    return (value or '').replace('&', '&amp;').replace('"', '&quot;').replace('<', '&lt;').replace('>', '&gt;')


def _escape_text(text: str) -> str:
    """转义文本节点中的特殊字符。"""
    return (text or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


class _PrintHtmlSanitizer(html.parser.HTMLParser):
    """白名单方式净化 HTML，移除 script/iframe 等危险标签及 on* 事件属性。"""

    def __init__(self):
        # Python 3.10- 兼容：convert_charrefs=True 默认即 True
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._skip_depth = 0  # 正在被丢弃的标签嵌套层数

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self._skip_depth > 0:
            # 已在丢弃栈中，自闭合标签不增加深度，普通标签才+1
            if tag not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if tag in _DANGEROUS_PRINT_TAGS:
            if tag not in _VOID_TAGS:
                self._skip_depth = 1
            return
        if tag not in _ALLOWED_PRINT_TAGS:
            return  # 非白名单标签：丢弃标签本身但保留其内容
        safe_attrs = self._filter_attrs(tag, attrs)
        attr_str = ''.join(f' {k}="{_escape_attr(v)}"' for k, v in safe_attrs)
        if tag in _VOID_TAGS:
            self._out.append(f'<{tag}{attr_str} />' if tag == 'img' else f'<{tag}{attr_str}>')
        else:
            self._out.append(f'<{tag}{attr_str}>')

    def handle_startendtag(self, tag, attrs):
        # <img .../> 等自闭合形式
        tag = tag.lower()
        if self._skip_depth > 0 or tag in _DANGEROUS_PRINT_TAGS or tag not in _ALLOWED_PRINT_TAGS:
            return
        safe_attrs = self._filter_attrs(tag, attrs)
        attr_str = ''.join(f' {k}="{_escape_attr(v)}"' for k, v in safe_attrs)
        self._out.append(f'<{tag}{attr_str} />')

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._skip_depth > 0:
            if tag not in _VOID_TAGS:
                self._skip_depth -= 1
            return
        if tag in _ALLOWED_PRINT_TAGS and tag not in _VOID_TAGS:
            self._out.append(f'</{tag}>')

    def handle_data(self, data):
        if self._skip_depth > 0:
            return
        # 文本数据需要 HTML 转义，防止标签注入
        self._out.append(_escape_text(data))

    def handle_entityref(self, name):
        if self._skip_depth > 0:
            return
        self._out.append(f'&{name};')

    def handle_charref(self, name):
        if self._skip_depth > 0:
            return
        self._out.append(f'&#{name};')

    def _filter_attrs(self, tag, attrs):
        safe = []
        for k, v in attrs:
            k_lower = (k or '').lower()
            v_str = v or ''
            # 阻断 on* 事件属性
            if k_lower.startswith('on'):
                continue
            # 阻断 javascript:/vbscript:/data: 等危险协议
            if k_lower in ('href', 'src') and _has_dangerous_protocol(v_str):
                continue
            if k_lower not in _ALLOWED_PRINT_ATTRS:
                continue
            safe.append((k_lower, v_str))
        return safe

    def get_output(self) -> str:
        return ''.join(self._out)


def sanitize_print_html(html_content):
    """净化用户自定义 HTML 打印模板渲染后的内容。

    使用白名单方式过滤标签和属性：
    - 移除 script/style/iframe/form/svg 等危险标签及其内容
    - 移除 on* 事件属性
    - 移除 javascript:/vbscript:/data: 协议的 href/src
    - 非白名单标签丢弃标签本身但保留其内部文本

    用于在 |safe 输出前对 _render_html_print_content 的结果做防御性净化，
    防止管理员账号被攻破后通过打印模板注入存储型 XSS。
    """
    if not html_content:
        return ''
    try:
        parser = _PrintHtmlSanitizer()
        parser.feed(html_content)
        parser.close()
        return parser.get_output()
    except Exception as e:
        try:
            current_app.logger.error(f'打印模板HTML净化失败: {e}')
        except Exception:
            pass
        # 净化失败时只返回固定安全提示，不输出未净化的 HTML。
        return '<div style="color:#b91c1c;border:1px solid #fecaca;padding:12px;">打印模板内容净化失败，请检查模板后重试</div>'


def get_default_print_template(model):
    return model.query.filter_by(is_default=True).order_by(model.updated_at.desc()).first() or \
        model.query.order_by(model.updated_at.desc()).first()


def resolve_print_template(model, template_id):
    """返回指定 id 的打印模板；未指定或不存在时返回默认模板。"""
    if template_id:
        template = model.query.get(template_id)
        if template:
            return template
    return get_default_print_template(model)


def save_print_template_file(file_storage, prefix, static_folder):
    if not file_storage or not file_storage.filename:
        return ''

    # 严格限制打印模板文件扩展名为 Excel，避免上传 HTML 触发存储型 XSS
    ext = os.path.splitext(file_storage.filename)[1].lower()
    if ext not in ('.xlsx', '.xls'):
        ext = '.xlsx'
    filename = f'{prefix}_{uuid.uuid4().hex}{ext}'
    relative_dir = os.path.join('uploads', 'print_templates')
    absolute_dir = os.path.join(static_folder, relative_dir)
    os.makedirs(absolute_dir, exist_ok=True)

    absolute_path = os.path.join(absolute_dir, filename)
    try:
        file_storage.save(absolute_path)
    except Exception:
        from print_template_files import _discard_unreferenced_template_file
        _discard_unreferenced_template_file(
            f'/static/uploads/print_templates/{filename}', static_folder)
        raise
    from flask import url_for
    return url_for('static', filename=f'uploads/print_templates/{filename}')


# ==================== 图片上传 ====================
ALLOWED_IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png', 'gif', 'webp'}


def migrate_legacy_material_images(upload_folder=None):
    upload_root = upload_folder
    if upload_root is None:
        upload_root = current_app.config.get('UPLOAD_FOLDER')
    if not upload_root:
        return 0
    static_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads')
    legacy_dir = os.path.abspath(os.path.join('uploads', 'material_images'))
    target_dir = os.path.join(static_root, 'material_images')
    if os.path.abspath(upload_root) != os.path.abspath(static_root):
        target_dir = os.path.join(upload_root, 'material_images')
    if not os.path.isdir(legacy_dir):
        return 0
    os.makedirs(target_dir, exist_ok=True)
    copied = 0
    for source_path in os.scandir(legacy_dir):
        if not source_path.is_file():
            continue
        target_path = os.path.join(target_dir, source_path.name)
        if os.path.exists(target_path):
            continue
        try:
            shutil.copy2(source_path.path, target_path)
            copied += 1
        except OSError:
            logger = current_app.logger if has_app_context() else logging.getLogger(__name__)
            logger.exception('Failed to migrate legacy material image: %s', source_path.name)
    return copied


def save_upload_image(file_storage, subfolder='', upload_folder=None):
    """Validate and save an uploaded image under the configured upload folder.

    除了扩展名白名单，还要校验文件实际内容是否为图片：
    - 用 Pillow 打开并 ``verify()``，失败则拒绝（防 .html/.svg 伪装成 .png）。
    - 读取首部 magic bytes 兜底，避免 Pillow 未安装时仍能挡掉明显非图片。
    """
    if not file_storage or not file_storage.filename:
        return None, None

    ext = os.path.splitext(file_storage.filename)[1].lower().lstrip('.')
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return None, '仅支持 JPG、PNG、GIF、WEBP 格式图片'

    # 读取内容做实际校验；file_storage.stream 在 save() 后会指向末尾，必须先读出来
    file_bytes = file_storage.read()
    if not file_bytes:
        return None, '上传文件为空'

    # 1) magic bytes 兜底校验：挡掉完全不是图片的内容
    if not _looks_like_image(file_bytes):
        return None, '文件内容不是有效图片'

    # 2) Pillow verify()：内容确实是可解码图片，防止伪装上传
    try:
        from PIL import Image as _PILImage
    except Exception:
        # Pillow 未安装时回退到 magic bytes 校验（已在上面完成）
        _PILImage = None
    if _PILImage is not None:
        import io as _io
        try:
            image = _PILImage.open(_io.BytesIO(file_bytes))
            image.verify()
        except Exception as exc:
            return None, f'图片内容校验失败：{exc}'
        # verify() 后再次打开用于保存（verify 会破坏文件对象状态）
        try:
            image = _PILImage.open(_io.BytesIO(file_bytes))
            image.load()
        except Exception as exc:
            return None, f'图片解码失败：{exc}'

    upload_root = upload_folder or current_app.config.get('UPLOAD_FOLDER', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads'))
    save_dir = os.path.join(upload_root, subfolder) if subfolder else upload_root
    os.makedirs(save_dir, exist_ok=True)

    filename = f"{uuid.uuid4().hex}.{ext}"
    save_path = os.path.join(save_dir, filename)
    # 此时 file_storage 的指针已被 read() 推到末尾，直接 save() 会写出空文件；
    # 改为把已读取的字节写回去，确保落盘内容与校验通过的内容一致。
    with open(save_path, 'wb') as f:
        f.write(file_bytes)

    relative_parts = ['uploads']
    if subfolder:
        relative_parts.append(subfolder.replace('\\', '/').strip('/'))
    relative_parts.append(filename)
    return '/'.join(relative_parts), None


# 物料档案：每个物料最多归档 MAX_MATERIAL_IMAGES 张图片（手机/电脑统一上限）
MAX_MATERIAL_IMAGES = 5


def sync_material_primary_image(material):
    """把 material.image 同步为 material_image 表的首图（主图），作为 Web 列表缩略图。

    手机端上传/删除与电脑端新增/编辑后都应调用，保证 Material.image（Web 主图）
    与 MaterialImage 多图集合保持一致。MaterialImage 为空时置 None。
    """
    from models.master_data import MaterialImage
    first = (
        MaterialImage.query.filter_by(material_id=material.id)
        .order_by(MaterialImage.sort_order.asc(), MaterialImage.id.asc())
        .first()
    )
    material.image = first.image if first else None
    return material.image


# 常见图片格式的 magic bytes 前缀，用于在不依赖 Pillow 时也能挡掉伪装上传
_IMAGE_MAGIC_PREFIXES = (
    b'\xff\xd8\xff',              # JPEG: SOI + marker
    b'\x89PNG\r\n\x1a\n',         # PNG
    b'GIF87a',                    # GIF87a
    b'GIF89a',                    # GIF89a
    b'RIFF',                      # WEBP 以 RIFF 开头，后面跟长度和 WEBP 标识
)


def _looks_like_image(data: bytes) -> bool:
    """检查字节流首部是否匹配已知图片格式 magic bytes。"""
    if not data:
        return False
    if data.startswith(b'BM') and len(data) >= 14:
        return True
    for prefix in _IMAGE_MAGIC_PREFIXES:
        if data.startswith(prefix):
            # WEBP 需进一步确认 'WEBP' 标识在偏移 8 处
            if prefix == b'RIFF':
                return data[8:12] == b'WEBP'
            return True
    return False


def is_valid_image_bytes(data: bytes) -> bool:
    """校验上传字节流是否为真实可解码图片（魔数 + Pillow verify 双校验）。"""
    if not data or not _looks_like_image(data):
        return False
    try:
        import io as _io
        from PIL import Image as _PILImage
    except ImportError:
        return True
    try:
        with _PILImage.open(_io.BytesIO(data)) as img:
            img.verify()
        return True
    except Exception:
        return False


# ==================== 权限装饰器 ====================
# AI-WMS-FINANCE-ROLE：财务（finance）是只读角色。
#
# 业务背景：WMS 主要由仓管一人做单，财务/采购/生产/销售只需要"能看到记录"——
# 看报表、查单据、导 Excel，不参与任何录入。此前系统只有 warehouse / purchase /
# production / sales 等业务角色，财务只能借仓管账号登录，等于把出入库权限一起交出去了。
#
# 只读角色的实现分三层，缺一不可：
#   1) require_role：只读角色发起的 GET/HEAD 等安全方法放行，使其能浏览业务数据；
#      管理类页面（用户、系统设置、AI 后台、打印运维）仍拒绝。
#   2) before_request（app.py 的 enforce_read_only_role）：只读角色的
#      POST/PUT/PATCH/DELETE 一律 403。这一层是兜底——系统里有一批写路由
#      只挂了 @login_required、没有任何角色校验（如 /opening_stock/import 能改库存），
#      单靠 require_role 白名单根本挡不住。
#   3) 只读语义的 POST（查询、导出）进白名单，不影响财务正常查数。
# AI-WMS-FINANCE-ROLE：财务只读角色（可在 require_role 中放行业务 GET，且受管理页前缀拒绝与全局写闸保护）。
READ_ONLY_ROLES = frozenset({'finance'})

# PC-P0-03（2026-11-26 用户拍板）：viewer / user 纳入全局非 GET 写闸，堵住仅挂 @login_required
# 的业务写路由敞口；但不并入 READ_ONLY_ROLES，避免在 require_role 中错误放宽其对 /purchase_order、
# /material 等页面的 GET 浏览权限，也不抢断自带角色/能力/灰度审计的 AI 与媒体门禁。
WRITE_RESTRICTED_ROLES = frozenset({'viewer', 'user'})

WRITE_RESTRICTED_SELF_GATED_ENDPOINTS = frozenset({
    'ai.chat_clear',
    'ai.conversation_create',
    'edit_my_profile',
    'ai_document_job_retry',
    'mobile_recognize_material',
    'mobile_asr',
    'api_document_ocr',
    'api_document_ocr_excel',
    'api_supplier_evaluation',
    'ai_replenishment_suggestions',
    'ai_inventory_health',
    'api_recommend_location',
    'api_demand_forecast',
})

# 可由管理员分配给账号的角色全集。
# AI-WMS-FINANCE-ROLE：此前这份白名单在 add_user / edit_user 里各硬编码一份，
# 新增角色很容易只改一处、漏另一处（财务就会卡在"用户角色不合法"）。
# 收到这里统一管理，READ_ONLY_ROLES 必须是它的子集。
ASSIGNABLE_ROLES = frozenset({
    'admin', 'warehouse', 'purchase', 'production', 'sales', 'finance', 'user', 'viewer',
})

# 只读角色仍可调用的 POST 端点：语义上是查询/导出，不落库、不改库存。
# 用 endpoint 名（不是 URL）匹配，避免动态参数路由的匹配歧义。
READ_ONLY_ALLOWED_POST_ENDPOINTS = frozenset({
    'api_query_search',        # 库存模糊查询（表单 POST）
    'material_search_api',     # 物料搜索（GET/POST 双支持）
    'batch_export_in_order',   # 入库单批量导出 Excel（出库单导出是 GET，无需白名单）
})

# 只读角色连"看"都不该看的页面前缀：账号、系统设置、AI 后台、打印运维、导入入口。
# 这些页面要么含账号与密钥信息，要么属于仓管的运维/录入动作。
# 匹配规则见 read_only_path_denied：精确前缀（/user）命中其子路径 /user/xxx；
# 带尾斜杠的段前缀（/ai/）命中该段下任意路径。
READ_ONLY_DENIED_PREFIXES = (
    '/user',            # 用户管理
    '/system_settings', # 系统设置
    '/system_status',   # 系统状态（仅管理员）
    '/backup',          # 数据备份
    '/approval',        # 审批中心
    '/operation_audit', # 操作审计
    '/wechat_share',    # 微信分享配置
    '/admin',           # 管理控制台
    '/batch_import',    # 批量导入（写入口）
    '/material/add',    # 新增物料仅用于建档，列表与详情仍可查询
    '/opening_stock',   # 期初库存（写入口）
    '/print_routing',   # 打印路由（运维）
    '/print_queue',     # 打印队列（运维）
    '/print_alerts',    # 打印告警（运维）
    '/print_fill',      # 打印填充（运维）
    '/ai/',             # AI 后台
    '/api/ai/',         # AI API
)

READ_ONLY_DENY_MSG = '当前账号为只读权限，不能新增、修改或删除数据'

# 这些端点在只读角色被拒时要放行，否则登录后连退出、刷新 CSRF 或改自己的密码都做不到。
# 2026-12-07 用户拍板（AUD-021）：保留系统内所有已登录用户在线编辑与新建/上传 Excel 打印模板；
# 「设为默认模板」与「删除模板」收归 admin / warehouse，已从此白名单移除。
READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS = frozenset({
    'static', 'login', 'logout', 'change_own_password', 'api_csrf_refresh', 'index', 'favicon',
    'print_templates', 'download_builtin_print_template', 'create_blank_print_template',
    'upload_print_template', 'download_print_template', 'print_template_name_action',
    'in_order_print_template_list', 'add_in_order_print_template',
    'out_order_print_template_list', 'add_out_order_print_template',
    'global_print_template_editor_page', 'global_print_template_grid_read',
    'global_print_template_grid_write', 'global_print_template_preview_data',
    'in_order_print_template_editor_page', 'in_order_print_template_grid_read',
    'in_order_print_template_grid_write', 'in_order_print_template_preview_data',
    'out_order_print_template_editor_page', 'out_order_print_template_grid_read',
    'out_order_print_template_grid_write', 'out_order_print_template_preview_data',
})


def is_read_only_role(role=None):
    """判断角色是否为只读角色；不传参时取当前登录用户角色。"""
    if role is None:
        if not getattr(current_user, 'is_authenticated', False):
            return False
        role = getattr(current_user, 'role', None)
    return role in READ_ONLY_ROLES


def read_only_path_denied(path=None):
    """只读角色是否被禁止访问该路径（即便只是 GET 浏览）。

    BUG（AI-WMS-FINANCE-ROLE）：前缀匹配曾用 prefix.rstrip('/') + '/' 判断，
    '/system_settings' 会被误判为不属于 '/system' 前缀（下划线不是斜杠），
    导致系统设置页对财务敞口。改为：精确前缀命中自身与子路径；段前缀
    （带尾斜杠）命中段下任意路径。
    """
    path = request.path if path is None else path
    if not path:
        return False
    if (path == request.path and request.method in {'GET', 'HEAD'} and request.endpoint in {
        'opening_stock_list', 'opening_stock_doc_detail', 'document_opening_stock_print_options',
        'document_opening_stock_print_preview', 'document_opening_stock_print_file',
        'doc_print_excel_opening_stock',
    }):
        return False
    for prefix in READ_ONLY_DENIED_PREFIXES:
        if path == prefix:
            return True
        if prefix.endswith('/'):
            # 段前缀：/ai/ 命中 /ai/xxx
            if path.startswith(prefix):
                return True
        else:
            # 精确前缀：/user 命中 /user、/user/2/edit
            if path.startswith(prefix + '/'):
                return True
    return False


def require_role(*roles):
    """Require one of the allowed business roles on the server side."""
    allowed = set(roles or ())

    def wants_json_response():
        if request.is_json or request.path.startswith(('/api/', '/mobile/api/', '/report/api/')):
            return True
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return True
        best = request.accept_mimetypes.best_match(['application/json', 'text/html'])
        return best == 'application/json' and request.accept_mimetypes[best] >= request.accept_mimetypes['text/html']

    def deny(msg):
        if wants_json_response():
            return jsonify({'status': 'error', 'msg': msg}), 403
        if (request.method == 'GET' and request.endpoint == 'in_order_add_page'
                and request.path == '/in_order/add' and current_user.role == 'purchase'):
            from flask import render_template
            return render_template('purchase_in_order_access_denied.html'), 403
        flash(msg, 'danger')
        return redirect(url_for('index'))

    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                if current_app.config.get('LOGIN_DISABLED'):
                    return f(*args, **kwargs)
                if wants_json_response():
                    return jsonify({'status': 'error', 'msg': '请先登录'}), 401
                return redirect(url_for('login', next=request.full_path if request.query_string else request.path))
            if current_user.role != 'admin':
                if is_read_only_role(current_user.role):
                    # AI-WMS-FINANCE-ROLE：只读角色靠"能不能写"来划边界，
                    # 业务页（单据、库存、报表）一律可看；但仅管理员专属端点
                    # （@require_role('admin')）和运维/系统/AI 后台路径仍一律拒绝，
                    # 写操作由 before_request 兜底。
                    if allowed == {'admin'}:
                        return deny('当前账号没有权限访问该页面')
                    if (request.endpoint or '') not in READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS and read_only_path_denied():
                        return deny('当前账号没有权限访问该页面')
                elif current_user.role not in allowed:
                    return deny('当前账号没有权限执行此操作')
            from request_input import validate_document_json_input
            error = validate_document_json_input()
            if error is not None:
                return error
            from services.document_edit_guard import guarded_document_write
            return guarded_document_write(f, *args, **kwargs)
        decorated_function._required_roles = frozenset(allowed)
        return decorated_function
    return decorator


# ==================== Jinja2 过滤器 ====================
def currency_cn(value):
    """Format amounts for display without relying on corrupted legacy literals."""
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return '0.00'


def from_json_filter(value):
    """Deserialize a JSON string for templates."""
    if not value:
        return {}
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return {}


def to_json_filter(value):
    """Serialize a value to JSON for templates."""
    return json.dumps(value, ensure_ascii=False)


def range_filter(n):
    """Expose Python range behavior to templates."""
    return list(range(int(n)))


def add_filter(a, b):
    """Add two values for templates."""
    return int(a) + int(b)


# ==================== 打印页临时令牌（PRINT-ROUTING-F01-P3） ====================

PRINT_TOKEN_MAX_AGE = 600  # 打印令牌有效期：10 分钟（claim 后代理立即使用）


def _print_token_serializer():
    """打印令牌序列化器（绑定应用 SECRET_KEY，独立盐防混用）。"""
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(current_app.secret_key, salt='wms-print-token')


def generate_print_token(job_id, workstation_id):
    """为指定打印任务签发短时效打印令牌（ptoken）。

    Windows 打印代理认领任务后，用带 ptoken 的打印 URL 打开浏览器打印页，
    打印页据此免登录渲染（10 分钟内有效），代理无需保存任何账号密码。
    """
    return _print_token_serializer().dumps({'jid': job_id, 'ws': workstation_id})


def verify_print_token(token):
    """校验打印令牌；有效返回 payload dict，无效/过期返回 None。"""
    if not token:
        return None
    try:
        return _print_token_serializer().loads(token, max_age=PRINT_TOKEN_MAX_AGE)
    except Exception:
        return None


def _print_token_job_matches(payload, job_type, view_kwargs, query_args):
    """校验 ptoken 绑定的打印任务与本次请求的目标单据一致（BUG-2026-08-24-002）。

    最小授权：ptoken 只能打开其签发时所绑定打印任务对应的那一份单据打印页，
    防止一个泄露的 ptoken 在 10 分钟有效期内枚举任意单据打印页。

    - job_type 为 None（路由未声明绑定）时保持原行为：token 有效即放行；
    - in_order / out_order / material_archive：PrintJob.target_id 必须等于
      路径参数 id / material_id；
    - label：PrintJob.target_ids（逗号分隔）必须与查询参数 ids 的物料集合
      完全一致（无序、按可解析数字比对）。
    job 不存在、类型不符或单据不匹配一律返回 False。
    """
    if job_type is None:
        return True
    from models.print import PrintJob
    job = PrintJob.query.get(payload.get('jid'))
    if job is None or job.job_type != job_type:
        return False
    if job_type == 'label':
        job_ids = {int(x) for x in (job.target_ids or '').split(',') if x.strip().isdigit()}
        req_ids = {int(x) for x in query_args.get('ids', '').split(',') if x.strip().isdigit()}
        return job_ids == req_ids
    id_param = 'material_id' if job_type == 'material_archive' else 'id'
    return job.target_id is not None and job.target_id == view_kwargs.get(id_param)


def print_token_or_login_required(f=None, *, job_type=None, roles=None):
    """打印页鉴权装饰器：Web 会话已登录（且满足可选角色要求）或 ptoken 有效且绑定单据一致。

    - 浏览器（工作站守护页 iframe）：走原 @login_required 会话（不做绑定校验）；
      若路由显式声明 ``roles``，则按与 ``@require_role`` 一致的角色矩阵鉴权，
      避免无单据查阅权限的账号绕过详情页直访打印页（D-08）。
    - Windows 打印代理拉起的浏览器：URL 带 ?ptoken=（短时效，服务端签发），
      且按 job_type 校验 ptoken 绑定的 PrintJob 目标单据与请求路径一致
      （BUG-2026-08-24-002），其余情况跳转登录页。
    """
    allowed = set(roles) if roles is not None else None

    def _wants_json_response():
        if request.is_json or request.path.startswith(('/api/', '/mobile/api/', '/report/api/')):
            return True
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return True
        best = request.accept_mimetypes.best_match(['application/json', 'text/html'])
        return best == 'application/json' and request.accept_mimetypes[best] >= request.accept_mimetypes['text/html']

    def _deny(msg):
        if _wants_json_response():
            return jsonify({'status': 'error', 'msg': msg}), 403
        flash(msg, 'danger')
        return redirect(url_for('index'))

    def decorator(func):  # no-test:reason=装饰器工厂内部函数，能力由 test_print_token_or_login_required 覆盖
        @wraps(func)
        def decorated_function(*args, **kwargs):  # no-test:reason=装饰器内部函数，能力由 test_print_token_or_login_required 覆盖
            if current_user.is_authenticated:
                if allowed is not None and current_user.role != 'admin':
                    if is_read_only_role(current_user.role):
                        if allowed == {'admin'}:
                            return _deny('当前账号没有权限访问该页面')
                        if (request.endpoint or '') not in READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS and read_only_path_denied():
                            return _deny('当前账号没有权限访问该页面')
                    elif current_user.role not in allowed:
                        return _deny('当前账号没有权限执行此操作')
                return func(*args, **kwargs)
            payload = verify_print_token(request.args.get('ptoken', ''))
            if payload and _print_token_job_matches(payload, job_type, kwargs, request.args):
                return func(*args, **kwargs)
            return current_app.login_manager.unauthorized()
        if allowed is not None:
            decorated_function._required_roles = frozenset(allowed)
        return decorated_function
    if f is None:
        return decorator
    return decorator(f)


def compute_master_edit_revision(record, fields):
    """计算基础资料编辑页乐观锁指纹，防止多人并发编辑静默覆盖。"""
    import hashlib
    import json
    values = [getattr(record, field, None) for field in fields]
    return hashlib.sha256(json.dumps(values, default=str).encode('utf-8')).hexdigest()


def check_master_edit_revision(record, fields):
    """核对请求携带的基础资料乐观锁指纹（支持表单 edit_revision 与头 X-WMS-Edit-Revision）。

    返回 (ok: bool, err_msg: str | None)：
    - 仅当客户端显式提交了 edit_revision 键或头时强制校验，兼容不带版本号的历史调用；
    - 显式传空值或版本不匹配均返回 False，调用方应返回 HTTP 409。
    """
    has_form_key = 'edit_revision' in request.form
    has_header = 'X-WMS-Edit-Revision' in request.headers
    json_body = request.get_json(silent=True) if request.is_json else None
    has_json_key = isinstance(json_body, dict) and 'edit_revision' in json_body
    if not (has_form_key or has_header or has_json_key):
        return True, None
    submitted = (
        request.form.get('edit_revision')
        if has_form_key else (
            json_body.get('edit_revision') if has_json_key else request.headers.get('X-WMS-Edit-Revision')
        )
    )
    expected = compute_master_edit_revision(record, fields)
    if not submitted or str(submitted).strip() != expected:
        return False, '档案版本已变化，请刷新页面核对最新内容后再保存'
    return True, None


def check_purchase_request_self_approval(request_order, actor):
    """审批流开关启用时，阻止非管理员角色自审本人提交的采购申请。"""
    from core.settings import get_system_setting
    if str(get_system_setting('approval_flow_enabled', '0') or '').strip() != '1':
        return True, None
    if actor is None or getattr(actor, 'role', None) == 'admin':
        return True, None
    actor_id = getattr(actor, 'id', None)
    op_id = getattr(request_order, 'operator_id', None)
    if actor_id is not None and op_id is not None and int(actor_id) == int(op_id):
        return False, '不能审批自己提交的采购申请单，请由管理员或其他同事审批'
    return True, None


def sanitize_text_input(value, max_len=500):
    """净化用户输入文本：去除 NUL / 控制字符 / HTML 尖括号及 javascript: 协议前缀。"""
    if value is None:
        return ''
    value = str(value).replace('\x00', '')
    value = ''.join(
        ch for ch in value
        if ch == '\n' or ch == '\t' or ch == '\r' or ord(ch) >= 32
    )
    value = value.replace('<', '').replace('>', '')
    value = re.sub(r'(?i)\bjavascript\s*:', '', value)
    value = value[:max_len].strip()
    return value
