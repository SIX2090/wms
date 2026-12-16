#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 移动端出库（生产领料 / 其他出库）微信扫码确认核心服务层。
# 独立模块，避免侵入 app/app.py 造成行号偏移。
from __future__ import annotations

import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import io
import ipaddress
import os
import secrets
from urllib.parse import urlparse

from flask import current_app, has_app_context
from db import db

PICKER_DEVICE_COOKIE_NAME = 'wms_picker_device'
PICKER_DEVICE_COOKIE_MAX_AGE = 365 * 24 * 3600

MOBILE_OUTBOUND_ALLOWED_TYPES = ('领料单', '其他出库')
MOBILE_OUTBOUND_PREFIX_MAP = {
    '领料单': 'OU',
    '其他出库': 'OO',
}
MOBILE_OUTBOUND_TYPE_ALIASES = {
    '': '领料单',
    '领料单': '领料单',
    '生产领料': '领料单',
    'android扫码出库': '领料单',
    'requisition': '领料单',
    'out': '领料单',
    '其他出库': '其他出库',
    '其他': '其他出库',
    'other_out': '其他出库',
    'other': '其他出库',
}
MOBILE_OTHER_OUT_PURPOSES = ('破损报损', '遗失', '样品/外借', '辅助耗材', '其他出库')

REQUISITION_DIRECT_REASONS = ('未带手机', '手脏不便操作', '拒绝扫码', '网络异常', '其他原因')
OTHER_OUT_DIRECT_REASONS = ('破损报损', '遗失核销', '无外部领用人', '未带手机', '拒绝扫码', '其他原因')

OUTBOUND_QR_SETTING_GROUP_KEY = 'mobile_outbound_qr'
OUTBOUND_QR_SETTING_DEFINITIONS = (
    {
        'key': 'mobile_outbound_qr_confirm_enabled',
        'label': '手机端出库启用微信扫码确认',
        'type': 'bool',
        'default': '1',
        'remark': '开启后，手机 App 出库（生产领料/其他出库）默认展示「生成扫码确认」主按钮，由领料/领用人微信扫码确认完成出库。',
    },
    {
        'key': 'mobile_outbound_allow_direct_fallback',
        'label': '允许手机端生产领料应急直接出库',
        'type': 'bool',
        'default': '1',
        'remark': '开启后，遇到领料人未带手机、手脏或拒绝扫码等情况，仓管可走二级入口填写原因直接出库；关闭后手机端生产领料强制扫码确认。',
    },
    {
        'key': 'mobile_other_out_allow_direct',
        'label': '允许手机端其他出库直接出库',
        'type': 'bool',
        'default': '1',
        'remark': '开启后，手机端其他出库（如破损报损、遗失核销等无外部领用人场景）可直接填写原因出库，同时仍支持自愿走微信扫码确认。',
    },
    {
        'key': 'mobile_outbound_qr_ttl_seconds',
        'label': '手机出库确认二维码有效期（秒）',
        'type': 'int',
        'default': '300',
        'min': 60,
        'max': 1800,
        'remark': '领料/领用人微信扫码确认二维码的有效时长，默认 300 秒（5 分钟），允许范围 60~1800 秒。',
    },
    {
        'key': 'wms_public_url',
        'label': '手机扫码确认外部访问地址',
        'type': 'text',
        'default': '',
        'remark': '如 https://wms.example.com 或 http://10.1.0.9:8080；留空时仅允许本机或局域网受信任地址生成确认二维码，防止伪造 Host 钓鱼。',
    },
)


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256((raw or '').encode('utf-8')).hexdigest()


def _parse_device_label(user_agent: str) -> str:
    ua = (user_agent or '').strip()
    if not ua:
        return '未知设备'
    is_wechat = 'MicroMessenger' in ua
    if 'iPhone' in ua:
        platform = 'iPhone'
    elif 'iPad' in ua:
        platform = 'iPad'
    elif 'HarmonyOS' in ua:
        platform = 'HarmonyOS'
    elif 'Android' in ua:
        platform = 'Android'
    else:
        platform = '移动端'
    return f'{platform} / 微信' if is_wechat else platform


def _safe_confirm_csrf_token(token_hash: str, secret_key: str) -> str:
    key = (secret_key or 'wms-pick-confirm-fallback').encode('utf-8')
    msg = f'pick-confirm:{token_hash}'.encode('utf-8')
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def register_outbound_qr_system_settings() -> list[str]:
    """幂等向 SYSTEM_SETTING_GROUPS 与 SYSTEM_SETTING_DEFINITIONS 注册 4 项手机出库扫码确认配置。"""
    from core import settings as settings_mod

    existing_group = next(
        (g for g in settings_mod.SYSTEM_SETTING_GROUPS if g.get('key') == OUTBOUND_QR_SETTING_GROUP_KEY),
        None,
    )
    if existing_group is None:
        settings_mod.SYSTEM_SETTING_GROUPS.append({
            'key': OUTBOUND_QR_SETTING_GROUP_KEY,
            'title': '手机出库扫码确认',
            'description': '控制手机端生产领料与其他出库的微信扫码确认、应急直接出库通道与二维码有效期。',
            'settings': [dict(item) for item in OUTBOUND_QR_SETTING_DEFINITIONS],
        })
    registered_keys = []
    for item in OUTBOUND_QR_SETTING_DEFINITIONS:
        key = item['key']
        if key not in settings_mod.SYSTEM_SETTING_DEFINITIONS:
            settings_mod.SYSTEM_SETTING_DEFINITIONS[key] = dict(item)
        registered_keys.append(key)
    return registered_keys


def get_outbound_qr_config() -> dict:
    """读取手机出库扫码确认的 4 项开关与有效期配置。"""
    from core.settings import get_system_setting

    qr_enabled = get_system_setting('mobile_outbound_qr_confirm_enabled', '1') == '1'
    allow_req_direct = get_system_setting('mobile_outbound_allow_direct_fallback', '1') == '1'
    allow_other_direct = get_system_setting('mobile_other_out_allow_direct', '1') == '1'
    raw_ttl = (get_system_setting('mobile_outbound_qr_ttl_seconds', '300') or '300').strip()
    try:
        ttl = int(raw_ttl)
    except (TypeError, ValueError):
        ttl = 300
    ttl = max(60, min(1800, ttl))
    return {
        'outbound_qr_confirm_enabled': qr_enabled,
        'outbound_allow_direct_fallback': allow_req_direct,
        'other_out_allow_direct': allow_other_direct,
        'outbound_qr_ttl_seconds': ttl,
    }


MOBILE_OUTBOUND_FORBIDDEN_TYPES = {
    '销售出库',
    'sale',
    'sales',
    'sale_out',
    'sales_out',
    'sales_outbound',
    'sales_order',
    '采购退货出库',
    '采购退货',
    'purchase_return',
    'purchase_return_out',
    'purchase_return_outbound',
    'return_out',
}


def normalize_mobile_outbound_type(
    raw_type: str | None,
    *,
    allow_legacy_fallback: bool = False,
) -> tuple[str | None, str | None]:
    """严格白名单归一化手机端出库业务类型：仅允许 领料单 / 其他出库（含历史合法别名）。

    任何销售出库/采购退货出库（含英文变体）无论是否开启历史兼容一律拦截；
    allow_legacy_fallback=True 仅用于兼容存量 /api/outbound 历史直传非禁止标签。
    """
    cleaned = (raw_type or '').strip()
    lowered = cleaned.lower()
    if cleaned in MOBILE_OUTBOUND_FORBIDDEN_TYPES or lowered in MOBILE_OUTBOUND_FORBIDDEN_TYPES:
        return None, f'手机端仅支持「领料单」和「其他出库」，不支持「{cleaned}」'
    normalized = MOBILE_OUTBOUND_TYPE_ALIASES.get(lowered) or MOBILE_OUTBOUND_TYPE_ALIASES.get(cleaned)
    if normalized in MOBILE_OUTBOUND_ALLOWED_TYPES:
        return normalized, None
    if allow_legacy_fallback:
        return '领料单', None
    return None, f'手机端仅支持「领料单」和「其他出库」，不支持「{cleaned}」'


def validate_direct_fallback_reason(business_type: str, reason: str | None, detail: str | None = '') -> tuple[str | None, str | None]:
    """校验未扫码应急/直接出库原因；选「其他原因」时必须填写补充说明。"""
    allowed = OTHER_OUT_DIRECT_REASONS if business_type == '其他出库' else REQUISITION_DIRECT_REASONS
    cleaned_reason = (reason or '').strip()
    cleaned_detail = (detail or '').strip()
    if not cleaned_reason:
        return None, '请选择直接出库原因'
    if cleaned_reason not in allowed:
        # 兼容前端直接拼接成 "其他原因：xxx"
        if cleaned_reason.startswith('其他原因：') or cleaned_reason.startswith('其他原因:'):
            sep = '：' if '：' in cleaned_reason else ':'
            suffix = cleaned_reason.split(sep, 1)[1].strip()
            if not suffix:
                return None, '选择「其他原因」时必须填写具体说明'
            return f'其他原因：{suffix}'[:200], None
        return None, f'不支持的直接出库原因：{cleaned_reason}'
    if cleaned_reason == '其他原因':
        if not cleaned_detail:
            return None, '选择「其他原因」时必须填写具体说明'
        return f'其他原因：{cleaned_detail}'[:200], None
    if cleaned_detail:
        return f'{cleaned_reason}（{cleaned_detail}）'[:200], None
    return cleaned_reason[:200], None


def render_qr_png_base64(content: str, *, size: int = 280) -> str:
    """复用 qrcode 库按整数 box_size 生成锐利二维码 PNG 并返回 Base64 字符串。"""
    import qrcode

    text = (content or '').strip()
    if not text:
        raise ValueError('二维码内容不能为空')
    target_size = max(120, min(600, int(size or 280)))
    border = 2
    qr = qrcode.QRCode(
        version=None,
        box_size=10,
        border=border,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
    )
    qr.add_data(text)
    qr.make(fit=True)
    total_modules = qr.modules_count + border * 2
    qr.box_size = max(4, -(-target_size // total_modules))
    img = qr.make_image(fill_color='black', back_color='white')
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


def _is_trusted_fallback_host(hostname: str | None) -> bool:
    host = (hostname or '').strip().lower()
    if not host:
        return False
    if host in ('localhost', '127.0.0.1', '::1'):
        return True
    if has_app_context():
        server_name = (current_app.config.get('SERVER_NAME') or '').strip().lower()
        if server_name:
            configured_host = server_name.split(':', 1)[0]
            if host == configured_host:
                return True
    try:
        ip_obj = ipaddress.ip_address(host)
        return bool(ip_obj.is_private or ip_obj.is_loopback)
    except ValueError:
        return False


def resolve_public_confirm_base_url(request_root: str) -> str:
    """解析微信扫码确认链接基地址：WMS_PUBLIC_URL 环境变量 > 系统设置 > 受信任请求根地址。"""
    from core.settings import get_system_setting

    explicit_candidates = (
        (os.environ.get('WMS_PUBLIC_URL') or '').strip(),
        (get_system_setting('wms_public_url', '') or '').strip(),
    )
    for raw in explicit_candidates:
        if not raw:
            continue
        parsed = urlparse(raw)
        if parsed.scheme in ('http', 'https') and parsed.netloc:
            return raw.rstrip('/')

    fallback = (request_root or '').strip()
    parsed_fb = urlparse(fallback)
    if parsed_fb.scheme in ('http', 'https') and parsed_fb.netloc and _is_trusted_fallback_host(parsed_fb.hostname):
        return fallback.rstrip('/')
    raise ValueError('当前访问域名未配置为受信任地址，请管理员在系统设置中填写「手机扫码确认外部访问地址」或配置 WMS_PUBLIC_URL')


def resolve_picker_device_binding(raw_cookie_token: str | None):
    """根据微信浏览器 Cookie 令牌查询活跃的员工设备绑定；员工被删则视为失效。"""
    from models.documents import PickerDeviceBinding
    from models.master_data import Employee

    raw = (raw_cookie_token or '').strip()
    if not raw or len(raw) > 256:
        return None
    token_hash = _sha256_hex(raw)
    binding = PickerDeviceBinding.query.filter_by(
        device_token_hash=token_hash,
        is_active=True,
    ).first()
    if binding is None:
        return None
    emp = db.session.get(Employee, binding.employee_id)
    if emp is None:
        return None
    return binding


def evaluate_wechat_confirm_identity(token_record, binding, *, accept_mismatch: bool = False) -> dict:
    """落实 6 种首次当面绑定与后续识别规则，返回统一判定结果。"""
    from models.master_data import Employee

    preset_emp = (
        db.session.get(Employee, token_record.preset_employee_id)
        if token_record.preset_employee_id else None
    )
    bound_emp = (
        db.session.get(Employee, binding.employee_id)
        if binding is not None else None
    )
    if binding is not None and bound_emp is None:
        binding = None

    # 场景 ⑤：未绑定手机 + 仓管未选领用人 -> 阻断乱选
    if binding is None and preset_emp is None:
        return {
            'allowed': False,
            'mode': 'blocked_unbound',
            'needs_mismatch_ack': False,
            'will_bind': False,
            'employee': None,
            'employee_name': '',
            'department_id': None,
            'department_name': '',
            'preset_name': token_record.preset_picker_name or '',
            'bound_name': '',
            'message': '本机尚未绑定领料人身份，请让仓管在 App 选择您的姓名后重新扫码完成首次绑定。',
        }

    # 场景 ① / ⑥：未绑定（或换新机）+ 仓管已选领用人 -> 首次当面绑定
    if binding is None and preset_emp is not None:
        return {
            'allowed': True,
            'mode': 'first_bind',
            'needs_mismatch_ack': False,
            'will_bind': True,
            'employee': preset_emp,
            'employee_name': preset_emp.name,
            'department_id': preset_emp.department_id,
            'department_name': preset_emp.department.name if preset_emp.department else '',
            'preset_name': preset_emp.name,
            'bound_name': '',
            'message': '首次扫码确认后，将自动绑定本机微信，下次领料可直接免选姓名 2 秒确认。',
        }

    # 场景 ②：已绑定手机 + 仓管未选领用人 -> 自动认人
    if binding is not None and preset_emp is None:
        return {
            'allowed': True,
            'mode': 'auto_recognized',
            'needs_mismatch_ack': False,
            'will_bind': False,
            'employee': bound_emp,
            'employee_name': bound_emp.name,
            'department_id': bound_emp.department_id,
            'department_name': bound_emp.department.name if bound_emp.department else '',
            'preset_name': '',
            'bound_name': bound_emp.name,
            'message': f'已自动识别本机绑定人员：{bound_emp.name}',
        }

    # 场景 ③：已绑定手机 + 仓管已选同一人 -> 一致通过
    if bound_emp.id == preset_emp.id:
        return {
            'allowed': True,
            'mode': 'matched',
            'needs_mismatch_ack': False,
            'will_bind': False,
            'employee': bound_emp,
            'employee_name': bound_emp.name,
            'department_id': bound_emp.department_id,
            'department_name': bound_emp.department.name if bound_emp.department else '',
            'preset_name': preset_emp.name,
            'bound_name': bound_emp.name,
            'message': f'领用人身份核对一致：{bound_emp.name}',
        }

    # 场景 ④：已绑定手机（如李四）+ 仓管预设他人（如张三）-> 警示并要求显式勾选确认
    return {
        'allowed': bool(accept_mismatch),
        'mode': 'mismatch',
        'needs_mismatch_ack': True,
        'will_bind': False,
        'employee': bound_emp,
        'employee_name': bound_emp.name,
        'department_id': bound_emp.department_id,
        'department_name': bound_emp.department.name if bound_emp.department else '',
        'preset_name': preset_emp.name,
        'bound_name': bound_emp.name,
        'message': (
            f'本单预设领用人为【{preset_emp.name}】，但当前手机已绑定【{bound_emp.name}】。'
            f'请勾选下方确认框按【{bound_emp.name}】本人实际领用确认，或交由【{preset_emp.name}】本人扫码。'
        ),
    }


def load_out_order_confirm_map(order_ids: list[int] | set[int]) -> dict[int, dict]:
    """批量加载出库单最新确认状态映射，避免列表页 N+1 查询。"""
    from models.documents import OutOrder, OutboundConfirmToken

    clean_ids = sorted({int(oid) for oid in (order_ids or []) if oid})
    if not clean_ids:
        return {}
    order_status_map = {
        oid: status
        for oid, status in db.session.query(OutOrder.id, OutOrder.status).filter(OutOrder.id.in_(clean_ids)).all()
    }
    rows = (
        OutboundConfirmToken.query
        .filter(OutboundConfirmToken.out_order_id.in_(clean_ids))
        .order_by(OutboundConfirmToken.id.desc())
        .all()
    )
    now = datetime.now()
    result: dict[int, dict] = {}
    for row in rows:
        if row.out_order_id in result:
            continue
        effective_status = row.status
        order_status = order_status_map.get(row.out_order_id, '')
        if row.confirm_mode == 'wechat_qr' and row.status == 'pending' and row.expires_at and row.expires_at < now:
            effective_status = 'expired'
        if effective_status == 'reverted' or (effective_status == 'confirmed' and order_status != 'completed'):
            category = 'reverted'
            label = '原确认已反提交'
            badge = 'secondary'
        elif row.confirm_mode == 'wechat_qr' and effective_status == 'confirmed':
            category = 'wechat_confirmed'
            label = '微信已确认'
            badge = 'success'
        elif row.confirm_mode == 'direct_fallback' and effective_status == 'confirmed':
            category = 'direct_fallback'
            label = '未扫码直出'
            badge = 'warning'
        elif row.confirm_mode == 'wechat_qr' and effective_status == 'pending':
            category = 'qr_pending'
            label = '待扫码确认'
            badge = 'info'
        elif row.confirm_mode == 'wechat_qr' and effective_status == 'expired':
            category = 'qr_pending'
            label = '待扫码（已过期）'
            badge = 'secondary'
        else:
            category = 'qr_cancelled'
            label = '扫码已取消'
            badge = 'secondary'
        result[row.out_order_id] = {
            'id': row.id,
            'confirm_mode': row.confirm_mode,
            'status': effective_status,
            'category': category,
            'label': label,
            'badge': badge,
            'confirmed_by': row.confirmed_by or '',
            'confirmed_at': row.confirmed_at.strftime('%Y-%m-%d %H:%M:%S') if row.confirmed_at else '',
            'preset_picker_name': row.preset_picker_name or '',
            'fallback_reason': row.fallback_reason or '',
            'client_ip': row.client_ip or '',
        }
    return result


def create_direct_fallback_record(
    order,
    *,
    user_id: int,
    fallback_reason: str,
    preset_employee_id: int | None = None,
    preset_picker_name: str | None = None,
    client_ip: str | None = None,
    user_agent: str | None = None,
):
    """为移动端未扫码应急/直接出库写入统一留痕记录（不修改 out_order 表结构）。"""
    from models.documents import OutboundConfirmToken

    now = datetime.now()
    synthetic_key = f'direct:{order.id}:{secrets.token_hex(12)}'
    record = OutboundConfirmToken(
        out_order_id=order.id,
        token_hash=_sha256_hex(synthetic_key),
        confirm_mode='direct_fallback',
        status='confirmed',
        preset_employee_id=preset_employee_id,
        preset_picker_name=(preset_picker_name or order.picker or '')[:50] or None,
        confirmed_employee_id=preset_employee_id,
        confirmed_by=(order.picker or preset_picker_name or '')[:50] or None,
        confirmed_department_id=order.department_id,
        fallback_reason=(fallback_reason or '')[:200] or None,
        client_ip=(client_ip or '')[:64] or None,
        user_agent=(user_agent or '')[:300] or None,
        created_by=user_id,
        expires_at=now,
        confirmed_at=now,
        created_at=now,
    )
    db.session.add(record)
    return record


def create_qr_token_for_order(
    order,
    *,
    user_id: int,
    ttl_seconds: int,
    preset_employee_id: int | None = None,
    preset_picker_name: str | None = None,
) -> tuple[object, str]:
    """为 pending 出库单生成高熵一次性扫码令牌（仅存 SHA-256 哈希，返回模型与明文令牌）。"""
    from models.documents import OutboundConfirmToken

    now = datetime.now()
    plaintext = secrets.token_urlsafe(24)
    record = OutboundConfirmToken(
        out_order_id=order.id,
        token_hash=_sha256_hex(plaintext),
        confirm_mode='wechat_qr',
        status='pending',
        preset_employee_id=preset_employee_id,
        preset_picker_name=(preset_picker_name or '')[:50] or None,
        created_by=user_id,
        expires_at=now + timedelta(seconds=max(60, min(1800, int(ttl_seconds or 300)))),
        created_at=now,
    )
    db.session.add(record)
    return record, plaintext


def bind_picker_device_for_employee(
    employee,
    *,
    bound_by_user_id: int,
    first_bound_order_id: int,
    user_agent: str = '',
) -> tuple[object, str]:
    """为员工创建新的微信浏览器设备绑定并返回 (binding, plaintext_cookie_token)。

    采用单员工新绑顶替旧绑策略：同一事务内先停用该员工旧活跃设备，防止淘汰旧机继续免选领料。
    """
    from models.documents import PickerDeviceBinding

    now = datetime.now()
    PickerDeviceBinding.query.filter_by(
        employee_id=employee.id,
        is_active=True,
    ).update({'is_active': False}, synchronize_session=False)
    plaintext_cookie = secrets.token_urlsafe(32)
    binding = PickerDeviceBinding(
        device_token_hash=_sha256_hex(plaintext_cookie),
        employee_id=employee.id,
        employee_name=employee.name[:50],
        department_id=employee.department_id,
        bound_by_user_id=bound_by_user_id,
        first_bound_order_id=first_bound_order_id,
        device_label=_parse_device_label(user_agent)[:120],
        is_active=True,
        last_confirmed_at=now,
        created_at=now,
    )
    db.session.add(binding)
    db.session.flush()
    return binding, plaintext_cookie
