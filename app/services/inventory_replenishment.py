#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 库存预警补货净缺口计算、一键转采购申请与定时缺货汇总提醒服务。
#
# 设计约束：
# - 统一复用现有仓储与采购口径（_material_alert_status_values、
#   _purchase_completed_receipts_subquery、build_purchase_request_execution），
#   避免多套缺口公式漂移。
# - 所有新配置写入既有 SystemSetting 键值表，零表结构变更。
# - 定时外发严格服从 inventory_alert_enabled 总开关、external_operations_paused
#   封存暂停门禁与 _wechat_share_wecom_webhook_allowed 防 SSRF 校验。
# - 预警转出的采购申请恒为 pending（待审批草稿），不越权自动审批或下推采购单。
from __future__ import annotations

from core.settings import get_system_setting, inventory_alert_enabled, set_system_setting
from core.wecom import _wechat_share_wecom_webhook, _wechat_share_wecom_webhook_allowed
from models import (
    Material, Notification, PurchaseOrder, PurchaseOrderItem, PurchaseRequest, PurchaseRequestItem,
    Supplier, Warehouse,
)
from services.purchase_execution import (
    _purchase_completed_receipts_subquery, _purchase_pending_draft_receipts_subquery,
    _purchase_pending_receipt_line_expr, build_purchase_request_execution,
)
from services.device_quantities import check_device_quantity
from services.stock_primitives import _material_alert_status_values, get_warehouse_stock_quantities
from utils import parse_date_value, parse_float_value
from datetime import date, datetime
import json
import logging
import re
from urllib.parse import urlparse

import requests
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from db import db
from services.runtime_status import external_operations_paused
from services.warehouse_material_scope import get_warehouse_scoped_material_ids
from utils import (
    inventory_alert_status_label,
    round_money_product,
    round_to_2_decimals,
)

logger = logging.getLogger(__name__)

DIGEST_ENABLED_KEY = 'low_stock_digest_enabled'
DIGEST_TIME_KEY = 'low_stock_digest_time'
DIGEST_EXCLUDE_IN_TRANSIT_KEY = 'low_stock_digest_exclude_in_transit'
DIGEST_WECOM_WEBHOOK_KEY = 'low_stock_wecom_webhook'
DIGEST_REUSE_SHARE_WECOM_KEY = 'low_stock_reuse_share_wecom'
DIGEST_LAST_STATUS_KEY = 'low_stock_digest_last_status'

_TIME_PATTERN = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')
_NO_PROXY = {'http': None, 'https': None}


def parse_digest_time(raw_time, default='09:00'):
    """校验并解析 HH:MM 格式的每日提醒时间，返回 (hour, minute)。"""
    text = str(raw_time if raw_time is not None else default).strip()
    if not text:
        text = default
    match = _TIME_PATTERN.match(text)
    if not match:
        raise ValueError('提醒时间格式须为 HH:MM（例如 09:00）')
    return int(match.group(1)), int(match.group(2))


def get_low_stock_digest_config():
    """读取定时缺货提醒配置（存 SystemSetting，免迁移）。"""

    enabled = str(get_system_setting(DIGEST_ENABLED_KEY, '1') or '1').strip() == '1'
    raw_time = str(get_system_setting(DIGEST_TIME_KEY, '09:00') or '09:00').strip()
    try:
        hour, minute = parse_digest_time(raw_time)
        time_str = f'{hour:02d}:{minute:02d}'
    except ValueError:
        hour, minute = 9, 0
        time_str = '09:00'
    exclude_in_transit = str(
        get_system_setting(DIGEST_EXCLUDE_IN_TRANSIT_KEY, '1') or '1'
    ).strip() == '1'
    wecom_webhook = str(get_system_setting(DIGEST_WECOM_WEBHOOK_KEY, '') or '').strip()
    reuse_share_wecom = str(
        get_system_setting(DIGEST_REUSE_SHARE_WECOM_KEY, '1') or '1'
    ).strip() == '1'
    share_webhook = _wechat_share_wecom_webhook()
    effective_webhook = wecom_webhook or (share_webhook if reuse_share_wecom else '')
    return {
        'enabled': enabled,
        'time': time_str,
        'hour': hour,
        'minute': minute,
        'exclude_in_transit': exclude_in_transit,
        'wecom_webhook': wecom_webhook,
        'reuse_share_wecom': reuse_share_wecom,
        'share_wecom_configured': bool(share_webhook),
        'effective_wecom_configured': bool(effective_webhook),
        'effective_wecom_source': (
            'dedicated' if wecom_webhook
            else ('shared' if (reuse_share_wecom and share_webhook) else 'none')
        ),
    }


def _webhook_is_safe(webhook_url):

    text = str(webhook_url or '').strip()
    if not text:
        return False
    try:
        parsed = urlparse(text)
        safe_netloc = (
            parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
        )
    except ValueError:
        return False
    return bool(safe_netloc and _wechat_share_wecom_webhook_allowed(text))


def save_low_stock_digest_config(form_data):
    """校验并保存定时缺货提醒配置（写入 session，不 commit）。返回变更项名称列表。"""

    enabled = '1' if str(form_data.get(DIGEST_ENABLED_KEY, '')).strip() == '1' else '0'
    raw_time = (form_data.get(DIGEST_TIME_KEY) or '09:00').strip()
    hour, minute = parse_digest_time(raw_time)
    normalized_time = f'{hour:02d}:{minute:02d}'
    exclude_in_transit = (
        '1' if str(form_data.get(DIGEST_EXCLUDE_IN_TRANSIT_KEY, '')).strip() == '1' else '0'
    )
    reuse_share_wecom = (
        '1' if str(form_data.get(DIGEST_REUSE_SHARE_WECOM_KEY, '')).strip() == '1' else '0'
    )
    wecom_webhook = (form_data.get(DIGEST_WECOM_WEBHOOK_KEY) or '').strip()
    if len(wecom_webhook) > 480:
        raise ValueError('缺货提醒企业微信 Webhook 地址过长')
    if wecom_webhook and not _webhook_is_safe(wecom_webhook):
        raise ValueError(
            '缺货提醒企业微信 Webhook 仅允许官方 https://qyapi.weixin.qq.com/cgi-bin/webhook/send 地址'
        )

    updates = [
        (DIGEST_ENABLED_KEY, enabled, '启用每日定时缺货汇总提醒'),
        (DIGEST_TIME_KEY, normalized_time, '每日缺货汇总提醒时间'),
        (DIGEST_EXCLUDE_IN_TRANSIT_KEY, exclude_in_transit, '缺货提醒扣除在途采购与已请购量'),
        (DIGEST_REUSE_SHARE_WECOM_KEY, reuse_share_wecom, '缺货提醒复用微信分享企业微信机器人'),
        (DIGEST_WECOM_WEBHOOK_KEY, wecom_webhook, '缺货提醒独立企业微信机器人 Webhook'),
    ]
    changed = []
    for key, value, label in updates:
        old_val = str(get_system_setting(key, '') or '')
        if old_val != value:
            changed.append(label)
        setting = set_system_setting(key, value)
        setting.remark = label
    return changed


def get_low_stock_digest_status():
    """读取最近一次缺货提醒执行摘要。"""

    raw = str(get_system_setting(DIGEST_LAST_STATUS_KEY, '') or '').strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _save_digest_status(status_payload):

    compact = {
        'run_at': str(status_payload.get('run_at') or ''),
        'trigger': str(status_payload.get('trigger') or 'scheduler')[:20],
        'status': str(status_payload.get('status') or '')[:32],
        'shortage_count': int(status_payload.get('shortage_count') or 0),
        'low_count': int(status_payload.get('low_count') or 0),
        'danger_count': int(status_payload.get('danger_count') or 0),
        'wecom_status': str(status_payload.get('wecom_status') or '')[:32],
        'msg': str(status_payload.get('msg') or '')[:140],
    }
    encoded = json.dumps(compact, ensure_ascii=False, separators=(',', ':'))
    if len(encoded) > 490:
        compact['msg'] = compact['msg'][:60]
        encoded = json.dumps(compact, ensure_ascii=False, separators=(',', ':'))
    setting = set_system_setting(DIGEST_LAST_STATUS_KEY, encoded)
    setting.remark = '最近一次每日缺货汇总提醒运行摘要'


def unplaced_request_quantities(id_filter, warehouse):
    """未下推申请只统计本仓，未分仓行只参与全局汇总。"""
    pr_by_mat = {}
    pr_query = (
        PurchaseRequest.query.options(joinedload(PurchaseRequest.items))
        .filter(PurchaseRequest.status.in_(('pending', 'approved')))
        .order_by(PurchaseRequest.id.asc())
    )
    if id_filter is not None:
        pr_query = pr_query.filter(PurchaseRequest.items.any(PurchaseRequestItem.material_id.in_(id_filter)))
    if warehouse is not None:
        pr_query = pr_query.filter(PurchaseRequest.items.any(PurchaseRequestItem.project_warehouse_id == warehouse.id))
    for req in pr_query.all():
        valid_items = [
            it for it in (req.items or [])
            if it.material_id and (id_filter is None or int(it.material_id) in id_filter)
        ]
        if not valid_items:
            continue
        execution = build_purchase_request_execution(valid_items, req)
        for it in valid_items:
            # 先逐单分摊历史未标来源行的下推数量，再按仓筛选，避免同料多行重复抵扣。
            if warehouse is not None and it.project_warehouse_id != warehouse.id:
                continue
            rem = round_to_2_decimals(
                (execution.get(it.id) or {}).get('remaining_to_order', 0)
            )
            if rem > 0:
                mid = int(it.material_id)
                pr_by_mat[mid] = round_to_2_decimals(pr_by_mat.get(mid, 0) + rem)
    return pr_by_mat


def get_material_in_transit_quantities(material_ids=None, *, warehouse=None):
    """汇总物料的在途采购量（未完成收货 PO）与未转单请购量（待审/已审 PR）。

    返回 ``{material_id: {'po_qty': float, 'pr_qty': float, 'total': float}}``。
    """

    id_filter = None
    if material_ids is not None:
        id_filter = sorted({int(mid) for mid in material_ids if mid})
        if not id_filter:
            return {}

    po_by_mat = {}
    if warehouse is not None:
        # 单仓只认明确承诺到该仓的未收数量，未指定仓的供应不推定归属。
        from services.purchase_followup import purchase_followup_supply
        if id_filter is None:
            id_filter = [mid for mid, in db.session.query(Material.id)]
        confirmed, _ = purchase_followup_supply(id_filter, warehouse)
        for plan in confirmed:
            mid = plan['material_id']
            po_by_mat[mid] = round_to_2_decimals(po_by_mat.get(mid, 0) + plan['quantity'])
    else:
        open_orders = select(PurchaseOrder.id).where(PurchaseOrder.status.in_(('pending', 'partial')))
        receipts = _purchase_completed_receipts_subquery(order_ids=open_orders, deduct_returns=True)
        drafts = _purchase_pending_draft_receipts_subquery(order_ids=open_orders)
        remaining = _purchase_pending_receipt_line_expr(
            receipts.c.received_quantity + receipts.c.terminated_quantity,
            drafts.c.draft_quantity, receipts.c.returned_quantity)
        po_query = (db.session.query(PurchaseOrderItem.material_id, func.sum(remaining))
                    .outerjoin(receipts, receipts.c.item_id == PurchaseOrderItem.id)
                    .outerjoin(drafts, drafts.c.item_id == PurchaseOrderItem.id)
                    .filter(PurchaseOrderItem.purchase_order_id.in_(open_orders),
                            PurchaseOrderItem.material_id.isnot(None)))
        if id_filter is not None:
            po_query = po_query.filter(PurchaseOrderItem.material_id.in_(id_filter))
        for mid, qty in po_query.group_by(PurchaseOrderItem.material_id).all():
            if qty and qty > 0:
                po_by_mat[mid] = round_to_2_decimals(qty)

    pr_by_mat = unplaced_request_quantities(id_filter, warehouse)
    all_ids = set(po_by_mat.keys()) | set(pr_by_mat.keys())
    result = {}
    for mid in all_ids:
        po_q = round_to_2_decimals(po_by_mat.get(mid, 0))
        pr_q = round_to_2_decimals(pr_by_mat.get(mid, 0))
        result[mid] = {
            'po_qty': po_q,
            'pr_qty': pr_q,
            'total': round_to_2_decimals(po_q + pr_q),
        }
    return result


def compute_replenishment_items(
    materials=None,
    warehouse=None,
    warehouse_quantities=None,
    scoped_material_ids=None,
    only_alert=True,
    only_net_shortage=False,
    include_inactive=False,
    in_transit_map=None,
):
    """计算库存预警物料的在途覆盖情况与建议补货量（净缺口）。"""

    if materials is None:
        query = Material.query.options(
            joinedload(Material.category),
            joinedload(Material.supplier),
            joinedload(Material.unit),
        )
        if not include_inactive:
            query = query.filter(
                db.or_(Material.status.is_(None), Material.status != 'inactive')
            )
        materials = query.order_by(Material.code.asc(), Material.id.asc()).all()

    if warehouse is not None and warehouse_quantities is None:
        warehouse_quantities = get_warehouse_stock_quantities(warehouse)
    if warehouse is not None and scoped_material_ids is None:
        scoped_material_ids = get_warehouse_scoped_material_ids(warehouse, warehouse_quantities=warehouse_quantities)

    if in_transit_map is None:
        in_transit_map = get_material_in_transit_quantities([m.id for m in materials], warehouse=warehouse)

    items = []
    for material in materials:
        is_inactive = getattr(material, 'status', None) == 'inactive'
        if is_inactive and not include_inactive:
            continue
        if warehouse_quantities is not None:
            if scoped_material_ids is not None and material.id not in scoped_material_ids:
                continue
            stock, min_stock, safety_stock, alert_status = _material_alert_status_values(
                material, stock=warehouse_quantities.get(material.id, 0)
            )
        else:
            stock, min_stock, safety_stock, alert_status = _material_alert_status_values(material)

        if only_alert and alert_status not in ('low', 'danger'):
            continue

        transit = in_transit_map.get(material.id) or {}
        po_qty = round_to_2_decimals(transit.get('po_qty', 0))
        pr_qty = round_to_2_decimals(transit.get('pr_qty', 0))
        in_transit_total = round_to_2_decimals(po_qty + pr_qty)
        target_stock = round_to_2_decimals(max(safety_stock or 0, min_stock or 0))
        if is_inactive or target_stock <= 0:
            suggested_qty = 0.0
        else:
            raw_gap = target_stock - (stock or 0) - in_transit_total
            suggested_qty = round_to_2_decimals(raw_gap) if raw_gap > 0 else 0.0
        covered_by_in_transit = (
            alert_status in ('low', 'danger')
            and not is_inactive
            and suggested_qty <= 0
            and in_transit_total > 0
        )

        if only_net_shortage and suggested_qty <= 0:
            continue

        items.append({
            'id': material.id,
            'code': material.code,
            'name': material.name,
            'spec': material.spec or '',
            'category': material.category.name if material.category else '',
            'supplier_id': material.supplier_id,
            'supplier': material.supplier.name if material.supplier else '',
            'unit_id': material.unit_id,
            'unit_name': material.unit.name if material.unit else '',
            'price': round_to_2_decimals(material.price or 0),
            'stock': round_to_2_decimals(stock or 0),
            'min_stock': round_to_2_decimals(min_stock or 0),
            'safety_stock': round_to_2_decimals(safety_stock or 0),
            'target_stock': target_stock,
            'in_transit_po_qty': po_qty,
            'pending_pr_qty': pr_qty,
            'in_transit_total': in_transit_total,
            'suggested_qty': suggested_qty,
            'covered_by_in_transit': covered_by_in_transit,
            'is_inactive': is_inactive,
            'status': alert_status,
            'status_label': inventory_alert_status_label(alert_status, stock, min_stock, safety_stock),
        })

    rank = {'low': 0, 'danger': 1, 'normal': 2, 'disabled': 3}
    items.sort(
        key=lambda row: (
            rank.get(row['status'], 9),
            -float(row['suggested_qty'] or 0),
            row['code'] or '',
        )
    )
    return items


def create_purchase_request_from_alert(
    items_payload,
    operator_id,
    applicant='',
    department='',
    urgency='normal',
    expected_date_raw='',
    reason='',
    warehouse_name='',
    warehouse_id=None,
    commit=True,
    *, generate_order_no, log_operation,
):
    """由库存预警明细创建 pending 态采购申请单（绝不自动审批/下单）。"""

    if not isinstance(items_payload, list) or not items_payload:
        raise ValueError('请至少选择一个需要补货的物料')
    if len(items_payload) > 200:
        raise ValueError('单次一键生成最多支持 200 条物料明细')

    urgency = str(urgency or 'normal').strip() or 'normal'
    if urgency not in {'normal', 'urgent', 'emergency'}:
        urgency = 'normal'

    expected_date = None
    if str(expected_date_raw or '').strip():
        expected_date = parse_date_value(str(expected_date_raw).strip())
        if not expected_date:
            raise ValueError('期望交期格式不正确，请重新选择日期')

    if warehouse_id is None and warehouse_name:
        # 旧页面只传仓名，只有唯一匹配的启用仓可以归仓。
        matches = Warehouse.query.filter_by(name=warehouse_name, status='active').limit(2).all()
        if len(matches) == 1:
            warehouse_id = matches[0].id
    if warehouse_id:
        warehouse = db.session.get(Warehouse, warehouse_id)
        if not warehouse or warehouse.status != 'active' or (warehouse_name and warehouse_name != warehouse.name):
            raise ValueError('补货仓库已变化，请刷新后重试')
        warehouse_name = warehouse.name

    normalized_rows = []
    seen_ids = set()
    for idx, row in enumerate(items_payload, start=1):
        if not isinstance(row, dict):
            raise ValueError(f'第 {idx} 行明细格式不正确')
        try:
            material_id = int(row.get('material_id') or row.get('id') or 0)
        except (TypeError, ValueError):
            material_id = 0
        if material_id <= 0:
            raise ValueError(f'第 {idx} 行缺少有效物料标识')
        if material_id in seen_ids:
            raise ValueError('提交明细包含重复物料，请合并后重试')
        seen_ids.add(material_id)

        qty = round_to_2_decimals(parse_float_value(row.get('quantity'), 0))
        if qty <= 0:
            raise ValueError(f'第 {idx} 行申请数量必须大于 0')
        if qty > 100000000:
            raise ValueError(f'第 {idx} 行申请数量超出合理范围')

        supplier_id = row.get('supplier_id')
        if supplier_id in ('', None, 'null', 'None'):
            supplier_id = None
        else:
            try:
                supplier_id = int(supplier_id)
                if supplier_id <= 0:
                    supplier_id = None
            except (TypeError, ValueError):
                supplier_id = None

        row_remark = str(row.get('remark') or '').strip()[:200]
        normalized_rows.append({
            'material_id': material_id,
            'quantity': qty,
            'raw_quantity': row.get('quantity'),
            'supplier_id': supplier_id,
            'remark': row_remark,
        })

    materials = (
        Material.query.options(joinedload(Material.unit), joinedload(Material.supplier))
        .filter(Material.id.in_(list(seen_ids)))
        .all()
    )
    material_map = {m.id: m for m in materials}
    missing = [mid for mid in seen_ids if mid not in material_map]
    if missing:
        raise ValueError('所选部分物料不存在或已被删除，请刷新页面后重试')

    inactive_codes = [
        m.code for m in materials if getattr(m, 'status', None) == 'inactive'
    ]
    if inactive_codes:
        raise ValueError(
            f'包含已停用物料（{"、".join(inactive_codes[:5])}），不能发起采购申请'
        )

    for row in normalized_rows:
        check_device_quantity(material_map[row['material_id']], row['raw_quantity'])

    supplier_ids = {
        r['supplier_id'] for r in normalized_rows if r['supplier_id']
    }
    supplier_map = (
        {s.id: s for s in Supplier.query.filter(Supplier.id.in_(supplier_ids)).all()}
        if supplier_ids else {}
    )

    default_reason = (
        f'库存预警一键补货（{warehouse_name}）' if warehouse_name else '库存预警一键补货'
    )
    final_reason = (str(reason or '').strip() or default_reason)[:200]

    request_no = generate_order_no('PR')
    request_order = PurchaseRequest(
        request_no=request_no,
        date=date.today(),
        applicant=str(applicant or '').strip()[:50],
        department=str(department or '').strip()[:50],
        urgency=urgency,
        expected_date=expected_date,
        reason=final_reason,
        remark=f'来源于库存预警页（{warehouse_name or "全部仓库"}）',
        status='pending',
        operator_id=operator_id,
        total_amount=0,
    )
    db.session.add(request_order)
    db.session.flush()

    total_amount = 0.0
    for row in normalized_rows:
        material = material_map[row['material_id']]
        supplier = (
            supplier_map.get(row['supplier_id'])
            if row['supplier_id'] else material.supplier
        )
        est_price = round_to_2_decimals(material.price or 0)
        est_amount = round_money_product(row['quantity'], est_price)
        total_amount = round_to_2_decimals(total_amount + est_amount)
        item = PurchaseRequestItem(
            purchase_request_id=request_order.id,
            project_warehouse_id=warehouse_id or None,
            material_id=material.id,
            material_code=material.code,
            material_name=material.name,
            spec=material.spec or '',
            unit_id=material.unit_id,
            quantity=row['quantity'],
            estimated_price=est_price,
            estimated_amount=est_amount,
            supplier_id=supplier.id if supplier else None,
            supplier_name=supplier.name if supplier else '',
            remark=row['remark'],
        )
        db.session.add(item)

    request_order.total_amount = total_amount
    db.session.flush()
    log_operation(
        '库存预警一键转采购申请',
        f'生成待审采购申请单 {request_order.request_no}，共 {len(normalized_rows)} 项物料',
        'purchase_request', request_order.id, commit=False,
    )
    if commit:
        db.session.commit()
    return request_order


def build_low_stock_wecom_markdown(items, summary, public_url=''):
    """构造企业微信群机器人缺货汇总 Markdown 报文（严格控制在 4096 字节内）。"""
    today_text = date.today().strftime('%Y-%m-%d')
    low_count = int(summary.get('low_count') or 0)
    danger_count = int(summary.get('danger_count') or 0)
    total_count = int(summary.get('shortage_count') or len(items))
    exclude_in_transit = bool(summary.get('exclude_in_transit', True))
    mode_label = '已扣在途采购/已请购净缺口' if exclude_in_transit else '全部预警物料'

    lines = [
        f'### 【WMS 每日缺货补货提醒】{today_text}',
        f'> 需关注物料：**{total_count}** 项（最低库存红警 <font color="warning">{low_count}</font> 项，安全库存预警 {danger_count} 项）',
        f'> 计算口径：{mode_label}',
        '',
    ]
    for idx, item in enumerate(items[:15], start=1):
        tag = '🔴' if item['status'] == 'low' else '🟠'
        transit_text = (
            f'，在途 {item["in_transit_total"]:g}' if item.get('in_transit_total', 0) > 0 else ''
        )
        suggest_text = (
            f'，建议补货 **{item["suggested_qty"]:g}**' if item.get('suggested_qty', 0) > 0 else ''
        )
        name_safe = str(item.get('name') or '').replace('\n', ' ')[:24]
        code_safe = str(item.get('code') or '').replace('\n', ' ')[:20]
        lines.append(
            f'{idx}. {tag} `{code_safe}` {name_safe}｜现存 {item["stock"]:g} / 安全 {item["target_stock"]:g}{transit_text}{suggest_text}'
        )
    if total_count > 15:
        lines.append(f'> ……其余 {total_count - 15} 项请登录系统查看并一键转采购申请')

    clean_url = str(public_url or '').strip().rstrip('/')
    if clean_url:
        lines.append('')
        lines.append(f'[👉 打开库存预警页一键转采购申请]({clean_url}/alert?only_net_shortage=1)')

    content = '\n'.join(lines)
    # 企业微信 markdown content 上限 4096 字节，超限时安全截断
    while len(content.encode('utf-8')) > 3950 and len(lines) > 6:
        lines.pop(-2 if clean_url else -1)
        content = '\n'.join(lines)
    return content


def send_low_stock_wecom_markdown(webhook_url, markdown_content):
    """发送企业微信机器人 Markdown 消息，返回 (status, code, msg)。"""
    webhook_url = str(webhook_url or '').strip()
    if not webhook_url:
        return 'not_configured', 'wecom_not_configured', '未配置企业微信机器人 Webhook'
    if external_operations_paused():
        return 'paused', 'external_operations_paused', '当前部署已暂停外部发送，仅记录站内提醒'
    if not _webhook_is_safe(webhook_url):
        return 'failed', 'invalid_wecom_webhook', '企业微信 Webhook 地址不在官方白名单内'
    try:
        resp = requests.post(
            webhook_url,
            json={'msgtype': 'markdown', 'markdown': {'content': markdown_content}},
            timeout=10,
            proxies=_NO_PROXY,
            allow_redirects=False,
        )
    except requests.Timeout:
        return 'failed', 'wecom_timeout', '企业微信推送超时'
    except requests.RequestException as exc:
        logger.warning('缺货提醒企业微信推送网络异常: %s', exc)
        return 'failed', 'wecom_offline', '企业微信推送网络异常'

    try:
        body = resp.json() if resp.content else {}
    except ValueError:
        body = {}
    if resp.status_code == 200 and isinstance(body, dict) and body.get('errcode') == 0:
        return 'sent', 'ok', '企业微信群机器人推送成功'
    errcode = body.get('errcode') if isinstance(body, dict) else resp.status_code
    errmsg = body.get('errmsg') if isinstance(body, dict) else f'HTTP {resp.status_code}'
    return 'failed', f'wecom_{errcode}', f'企业微信返回失败（{errmsg}）'


def run_low_stock_digest(force=False, trigger_source='scheduler'):
    """执行一次每日缺货汇总提醒（站内汇总通知 + 可选企业微信群推送）。"""
    import os

    now_text = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if not inventory_alert_enabled():
        return {
            'status': 'skipped',
            'reason': 'inventory_alert_disabled',
            'msg': '库存预警总开关未启用，已跳过缺货提醒',
            'shortage_count': 0,
            'wecom_status': 'skipped',
        }

    cfg = get_low_stock_digest_config()
    if not force and not cfg['enabled']:
        return {
            'status': 'skipped',
            'reason': 'digest_disabled',
            'msg': '每日定时缺货汇总提醒未启用',
            'shortage_count': 0,
            'wecom_status': 'skipped',
        }

    today_start = datetime.combine(date.today(), datetime.min.time())
    if not force:
        existing = Notification.query.filter(
            Notification.type == 'low_stock_digest',
            Notification.target_id == 0,
            Notification.created_at >= today_start,
        ).first()
        if existing:
            return {
                'status': 'skipped',
                'reason': 'already_sent_today',
                'msg': '今日缺货汇总提醒已发送，跳过重复提醒',
                'shortage_count': 0,
                'wecom_status': 'skipped',
            }

    items = compute_replenishment_items(
        only_alert=True,
        only_net_shortage=cfg['exclude_in_transit'],
        include_inactive=False,
    )
    low_count = sum(1 for row in items if row['status'] == 'low')
    danger_count = sum(1 for row in items if row['status'] == 'danger')
    shortage_count = len(items)

    if shortage_count == 0:
        result = {
            'status': 'no_shortage',
            'run_at': now_text,
            'trigger': trigger_source,
            'shortage_count': 0,
            'low_count': 0,
            'danger_count': 0,
            'wecom_status': 'skipped',
            'msg': '当前无需要补货的缺货物料',
        }
        try:
            _save_digest_status(result)
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            logger.error('保存缺货提醒空结果状态失败: %s', exc)
        return result

    top_samples = '、'.join(
        f"{row['code']}({row['name']} 缺{row['suggested_qty']:g})"
        if row['suggested_qty'] > 0
        else f"{row['code']}({row['name']} 现存{row['stock']:g})"
        for row in items[:10]
    )
    more_suffix = f' 等共 {shortage_count} 项' if shortage_count > 10 else ''
    title = f'每日缺货补货提醒：{shortage_count} 项物料待关注（红警 {low_count} / 预警 {danger_count}）'
    content = (
        f'截至 {now_text}，共发现 {shortage_count} 项待补货物料（最低库存红警 {low_count} 项，'
        f'安全库存预警 {danger_count} 项；'
        f'{"已扣除在途采购与已请购量" if cfg["exclude_in_transit"] else "含在途未扣减"}）：'
        f'{top_samples}{more_suffix}。请前往「库存预警」页勾选并一键转采购申请。'
    )

    notification = Notification(
        type='low_stock_digest',
        target_id=0,
        title=title[:200],
        content=content,
        is_read=False,
    )
    db.session.add(notification)

    effective_webhook = cfg['wecom_webhook'] or (
        _wechat_share_wecom_webhook() if cfg['reuse_share_wecom'] else ''
    )
    wecom_status = 'not_configured'
    wecom_msg = '已生成站内汇总通知（未配置企业微信机器人）'
    if effective_webhook:
        public_url = os.environ.get('WMS_PUBLIC_URL', '').strip()
        markdown = build_low_stock_wecom_markdown(
            items,
            {
                'shortage_count': shortage_count,
                'low_count': low_count,
                'danger_count': danger_count,
                'exclude_in_transit': cfg['exclude_in_transit'],
            },
            public_url=public_url,
        )
        wecom_status, _code, wecom_msg = send_low_stock_wecom_markdown(
            effective_webhook, markdown
        )

    final_msg = f'站内汇总通知已生成（{shortage_count} 项）；{wecom_msg}'
    result = {
        'status': 'sent',
        'run_at': now_text,
        'trigger': trigger_source,
        'shortage_count': shortage_count,
        'low_count': low_count,
        'danger_count': danger_count,
        'wecom_status': wecom_status,
        'msg': final_msg,
    }
    try:
        _save_digest_status(result)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.error('保存每日缺货汇总提醒失败: %s', exc, exc_info=True)
        raise
    result['notification_id'] = notification.id
    return result
