"""货拉拉发货选单与锁内复查。历史重号只提示核对，不推定归属。"""
import hmac
import json
import re
from collections import Counter

from flask import current_app
from flask_login import current_user

from core.settings import _shipment_freight_enabled
from db import db
from models import HllWaybill, SalesShipment
from services.hll_import import ACTIVE, KNOWN, _scope
from services.shipment_identity import HLL_NAMES, _carrier_shipments, _shipment_number as _hll_number


def _hll_shipments():
    return _carrier_shipments(HLL_NAMES)


def _hll_notices(rows):
    """只读提示当前页发货，按全部登记查重，只展示本企业的同步状态。"""
    candidates = {row.id: (row.waybill.strip().upper(), row.hll_scope) for row in rows
                  if (row.waybill or '').strip() and (row.carrier or '').strip() in HLL_NAMES}
    if not candidates:
        return {}
    number = _hll_number()
    numbers = {n for n, _ in candidates.values()}
    duplicates = {n for n, in _hll_shipments().with_entities(number).filter(
        number.in_(numbers)).group_by(number).having(db.func.count(SalesShipment.id) > 1)}
    scope = _scope()
    owned = {n for n, owner in candidates.values() if scope and owner == scope and re.fullmatch(r'[0-9]{19}', n)}
    inactive = {}
    if owned:
        records = db.session.query(HllWaybill.waybill, HllWaybill.status).filter(
            HllWaybill.scope == scope, HllWaybill.waybill.in_(owned), HllWaybill.status.notin_(ACTIVE))
        inactive = {n: status if status in KNOWN else '未识别' for n, status in records}
    notices = {}
    for key, (n, owner) in candidates.items():
        warnings = ['重复登记风险 · 待核对'] if n in duplicates else []
        if scope and owner != scope:
            warnings.append('企业归属待核对')
        elif n in inactive:
            warnings.append(f'货拉拉{inactive[n]} · 待核对')
        if warnings:
            notices[key] = '，'.join(warnings)
    return notices


def _hll_version(bill, *, scope=None, number=None):
    # 含列值和原文，排除批次、同步时间、待核对标记等非业务内容。
    if bill:
        details = {k: v for k, v in bill.details.items() if not k.startswith('_')}
        content = [current_user.id, bill.scope, bill.id, bill.waybill, bill.status, bill.pickup, bill.finished,
                   bill.vehicle, bill.plate, bill.origin, bill.recipient, bill.destination, bill.phone,
                   bill.employee, bill.distance, bill.paid, details]
    else:
        content = [current_user.id, scope, None, number]
    content.append(_shipment_freight_enabled())
    raw = json.dumps(content, sort_keys=True, default=str, ensure_ascii=False).encode()
    return hmac.digest(current_app.secret_key.encode(), b'hll-shipment:' + raw, 'sha256').hex()


def _hll_snapshot(scope, number):
    bills = HllWaybill.query.filter_by(waybill=number).populate_existing()
    current = bills.filter_by(scope=scope).first() if scope else None
    if not current and bills.first():
        raise ValueError('货拉拉企业或订单不符，请核对当前企业及单号')
    if current and current.status not in ACTIVE:
        status = current.status if current.status in KNOWN else '未识别'
        raise ValueError(f'货拉拉订单状态为「{status}」，暂不能关联，请核对平台订单')
    return current


def _hll_selection(waybill):
    """单笔选单只读本地已同步信息。未同步时也绑定当时的企业、单号及空快照。"""
    number = waybill.strip().upper()
    if not re.fullmatch(r'(?=.*[0-9])[A-Z0-9][A-Z0-9_-]{5,99}', number):
        raise ValueError('请核对货拉拉订单号')
    scope = _scope() or None
    current = _hll_snapshot(scope, number)
    return dict(waybill=number, version=_hll_version(current, scope=scope, number=number))


def _hll_guard(row, data, *, new_link):
    """发货已 flush，持有 SQLite 写锁，任何冲突由调用方整体回滚。"""
    if not new_link and not data.hll_version:
        original = Counter((n.source_id, n.number, n.customer) for n in row.notes)
        proposed = Counter((n.source_id, n.number, n.customer) for n in data.notes)
        if not proposed - original:
            return None  # 允许维护原单签回，但新增送货单须重新核对状态。
    number = row.waybill.strip().upper()
    if row.hll_scope and row.hll_scope != _scope():
        return '货拉拉企业已变化，请核对原登记归属，不能将原发货关联到其他企业'
    if _hll_shipments().filter(_hll_number() == number, SalesShipment.id != row.id).first():
        return '该货拉拉订单已有发货记录，请按单号核对原登记及企业归属'
    try:
        current = _hll_snapshot(row.hll_scope, number)
    except ValueError as exc:
        return str(exc)
    if data.hll_id and (not current or data.hll_id != current.id):
        return '货拉拉企业或订单不符，请核对当前企业及单号'
    if data.hll_version and not hmac.compare_digest(
            data.hll_version, _hll_version(current, scope=row.hll_scope, number=number)):
        return '该货拉拉订单或登录账号已变化，请核对最新运费、地址及运输状态后重新保存'
    return None
