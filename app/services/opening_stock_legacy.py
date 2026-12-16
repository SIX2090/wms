"""Resolve a legacy no-document write without guessing or changing ownership."""
from datetime import date, datetime

from flask_login import current_user

from db import db
from models import Material, OpeningStock, OpeningStockDoc


class _OpeningOwnershipError(ValueError):
    pass


def _parse_opening_stock_date(raw, *, strict=False):
    """解析期初建账日期；strict=True 时对非空非法格式抛 ValueError，否则缺省返回当天。"""
    raw = (raw or '').strip()
    if raw:
        try:
            return datetime.strptime(raw, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            if strict:
                raise ValueError('建账日期格式不正确，请使用 YYYY-MM-DD')
    return date.today()


def _opening_stock_compat_doc(raw_date, generate_order_no_fn):
    """取（或懒创建）期初库存的"兼容单"（ARCH-OS-DOC-01）。"""
    parsed = _parse_opening_stock_date(raw_date) if raw_date else date.today()
    doc_no = f'QSLEGACY{parsed.strftime("%y%m")}'
    doc = OpeningStockDoc.query.filter_by(doc_no=doc_no).with_for_update().first()
    if doc:
        return doc
    doc = OpeningStockDoc(
        doc_no=doc_no,
        date=parsed,
        warehouse_id=None,
        status='active',
        remark='兼容直连写入（不含单据标识的历史保存入口自动归集）',
        operator_id=current_user.id if current_user.is_authenticated else None,
    )
    db.session.add(doc)
    db.session.flush()
    return doc


def _begin_legacy_opening_write():
    # SQLite SELECT FOR UPDATE is a no-op. Obtain its write fence before resolving
    # candidates; preserve an existing idempotency claim/transaction if present.
    if db.engine.dialect.name == 'sqlite':
        connection = db.session.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')


def _resolve_legacy_opening(material, warehouse, raw_date, generate_order_no_fn):
    if hasattr(raw_date, 'isoformat'):
        raw_date = raw_date.isoformat()
    if db.engine.dialect.name != 'sqlite':
        Material.query.filter_by(id=material.id).with_for_update().one()
    rows = OpeningStock.query.filter_by(material_id=material.id, warehouse_id=warehouse.id
        ).order_by(OpeningStock.id).with_for_update().limit(2).all()
    if len(rows) > 1:
        raise _OpeningOwnershipError('同物料同仓库存在多行期初，请定位到明确单据后编辑')
    opening = rows[0] if rows else None
    if opening is not None and opening.doc_id is not None:
        doc = OpeningStockDoc.query.filter_by(id=opening.doc_id).with_for_update().first()
        if doc is None:
            raise _OpeningOwnershipError('原期初单据归属无法核实，请定位到明确单据后编辑')
        # Ordinary documents use their authoritative header date. Historic
        # QSLEGACY clients retain their established per-line date editing.
        effective_date = (_parse_opening_stock_date(raw_date) if raw_date and
                          (doc.doc_no or '').startswith('QSLEGACY') else doc.date)
        return opening, doc, effective_date
    doc = _opening_stock_compat_doc(raw_date, generate_order_no_fn)
    return opening, doc, _parse_opening_stock_date(raw_date) if raw_date else doc.date
