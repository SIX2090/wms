"""库存原语的同事务行级凭证。数量采用过账后的基础量，明细和快照不再做单位或精度转换。"""
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal

from sqlalchemy import inspect

from db import db
from models import (AdjustmentOrderItem, AfterSaleOutOrderItem, InOrderItem, Material, OpeningStock,
                    OutOrderItem, ProductionRequisitionItem, StockTransaction, SubcontractIssueItem,
                    SubcontractReceiveItem, TransferOrder, TransferOrderItem)
from models.inventory import StockTransactionTrace as Trace
from services.stock_trace_sources import _allocations, _number, _posting_context, _terms


_LINES = {
    'in_order': (InOrderItem, 'in_order'), 'out_order': (OutOrderItem, 'out_order'),
    'requisition': (ProductionRequisitionItem, 'requisition'),
    'after_sale_out_order': (AfterSaleOutOrderItem, 'after_sale_out_order'),
    'subcontract_issue': (SubcontractIssueItem, 'issue'), 'subcontract_receive': (SubcontractReceiveItem, 'receive'),
    'adjustment': (AdjustmentOrderItem, 'adjustment_order'), 'transfer': (TransferOrderItem, 'transfer_order'),
}


def _delete_opening_movements(ids):
    """期初沿用物理删除规则，包含未启用外键的隔离库。"""
    Trace.query.filter(Trace.transaction_id.in_(ids)).delete(synchronize_session=False)
    return StockTransaction.query.filter(StockTransaction.id.in_(ids)).delete(synchronize_session=False)


def _binding(txn, row):
    kind = txn.reference_type
    state = inspect(row)
    if state.pending:
        db.session.flush()
    if state.session is not db.session() or not state.persistent:
        raise ValueError('过账明细未保存，请重新核对单据')
    if kind == 'material_initial' and isinstance(row, Material):
        if txn.reference_id == row.id == txn.material_id:
            return row, None
    elif kind == 'opening_stock' and isinstance(row, OpeningStock):
        if row.id == txn.reference_id and row.material_id == txn.material_id:
            return row.doc, row.id
    elif kind in _LINES:
        row_model, parent = _LINES[kind]
        if isinstance(row, row_model):
            doc = getattr(row, parent)
            if doc and doc.id == txn.reference_id and row.material_id == txn.material_id:
                return doc, row.id
        elif isinstance(row, StockTransaction) and kind == 'transfer':
            # 高精度历史调拨经仓库服务逐腿证明，旧版冲回也使用 transfer_in/out 类型。
            if (row.reference_type == kind and row.reference_id == txn.reference_id
                    and row.material_id == txn.material_id and row.warehouse_id == txn.warehouse_id
                    and row.quantity == -txn.quantity):
                return db.session.get(TransferOrder, row.reference_id), None
        elif (txn.transaction_type.startswith('revert_') and row.id == txn.reference_id
              and isinstance(row, getattr(row_model, parent).property.mapper.class_)):
            # 高精度整单回冲在原库存服务内已按物料汇总。只能用真实映射拆回各行。
            return row, None
    raise ValueError('过账明细与单据、物料不一致，请核对原单')


def _event(txn, doc, row):
    if txn.transaction_type.startswith('revert_') or isinstance(row, StockTransaction):
        return 'reversal'
    if txn.transaction_type in ('add_in_item', 'adjust_in_item', 'delete_in_item'):
        return 'correction'
    if txn.reference_type == 'material_initial':
        return 'post'
    history = StockTransaction.query.filter_by(reference_type=txn.reference_type, reference_id=txn.reference_id)
    if txn.reference_type == 'opening_stock':
        return 'correction' if history.filter_by(material_id=txn.material_id).first() else 'post'
    context = _posting_context(doc)
    if 'event' not in context:
        previous = history.filter(StockTransaction.transaction_type.startswith('revert_')).first()
        context['event'] = 'repost' if previous else 'post'
    return context['event']


def _snapshot(txn, doc, line_id, event):
    material = db.session.get(Material, txn.material_id)
    return dict(transaction=txn, event=event, document_type=txn.reference_type,
                document_id=doc.id if doc else None, document_no=_number(txn.reference_type, doc),
                document_created_at=getattr(doc, 'created_at', None), document_date=getattr(doc, 'date', None),
                business_type=getattr(doc, 'business_type', None), line_id=line_id, unit_id=material.unit_id)


def _prior_parts(txn, doc, line_id):
    """调用方已锁定凭证。同一事务整单一次装载，按行和原仓、库位分开核销。"""
    from core.settings import location_management_enabled
    context = _posting_context(doc) if doc else {}
    by_line = line_id is not None
    key = ('prior', txn.reference_id, by_line)
    if key not in context:
        by_bin = by_line and txn.reference_type != 'opening_stock' and location_management_enabled()
        grouped = defaultdict(list)
        legacy = set()
        missing_history = True
        rows = db.session.query(StockTransaction, Trace).outerjoin(
            Trace, Trace.transaction_id == StockTransaction.id).filter(
            StockTransaction.reference_type == txn.reference_type, StockTransaction.reference_id == txn.reference_id,
        ).order_by(StockTransaction.id, Trace.id).with_for_update()
        for movement, part in rows:
            # 无原始流水的历史入库单可能先增一行再减另一行。更正只能证明本次差额，
            # 不能据此认定历史整单已经逐行过账。存在原过账或反提交时仍执行原有严格上限。
            if not (txn.reference_type == 'in_order' and part and part.event == 'correction'):
                missing_history = False
            # 整单反提交结束一个周期。旧周期的缺证不能放宽重办后的逐行可冲量。
            if movement.transaction_type.startswith('revert_') or (part and part.event == 'reversal'):
                legacy.clear()
            elif not part:
                legacy.add(movement.material_id)
            if not part:
                continue
            if (part.document_type != txn.reference_type or part.document_id != getattr(doc, 'id', None)
                    or part.document_created_at != getattr(doc, 'created_at', None)):
                raise ValueError('原过账凭证身份不一致，请核对原单')
            grouped[movement.material_id, movement.warehouse_id, movement.location if by_bin else None,
                    part.line_id if by_line else None].append(part)
        context[key] = grouped, by_bin, legacy, missing_history
    grouped, by_bin, legacy, missing_history = context[key]
    bucket = (txn.material_id, txn.warehouse_id, txn.location if by_bin else None, line_id)
    unresolved = txn.material_id in legacy or missing_history
    return grouped[bucket], unresolved


def _signed_sources(sources, quantity):
    # 只对直接业务来源标明本次基础量。盘点卡板是并列的核对依据，不逐卡重复计差异。
    if not sources or sources[0]['type'] in ('check', 'inventory_check_scan'):
        return sources
    return [dict(sources[0], quantity=float(quantity)), *sources[1:]]


def _offsets(snapshot, prior, quantity, unresolved, original=None):
    """同一原行分次过账时先冲较早的未结量。回冲明细沿用原行当时的归属。"""
    used = defaultdict(Decimal)
    for part in prior:
        if part.original_trace_id:
            used[part.original_trace_id] += abs(Decimal(str(part.quantity)))
    remaining = abs(quantity)
    offsets = []
    for part in prior:
        if (part.original_trace_id or part.event == 'reversal' or (part.quantity > 0) == (quantity > 0)
                or (original and part.transaction_id != original.id)):
            continue
        available = abs(Decimal(str(part.quantity))) - used[part.id]
        if available < 0:
            raise ValueError('历史冲回数量超过过账数量，请先核对原流水')
        if not available:
            continue
        qty = min(available, remaining)
        values = dict(snapshot, line_id=part.line_id, unit_id=part.unit_id,
                      original_transaction_id=part.transaction_id, original_trace_id=part.id,
                      quantity=float(qty.copy_sign(quantity)), contract_no=part.contract_no,
                      project_name=part.project_name, source_type=part.source_type, source_id=part.source_id,
                      source_no=part.source_no, source_created_at=part.source_created_at,
                      source_line_id=part.source_line_id, sources=_signed_sources(part.sources, qty.copy_sign(quantity)),
                      reason=part.reason)
        values['packing'] = part.packing
        offsets.append(Trace(**values))
        remaining -= qty
        if not remaining:
            return offsets
    if not unresolved:
        raise ValueError('本次冲回数量超过原流水可冲量，请核对原单')
    # 历史单允许保持原服务已经证明的整单回冲。无法证明行对应关系时不补造历史映射。
    offsets.append(Trace(**snapshot, quantity=float(remaining.copy_sign(quantity)), sources=[],
                         original_transaction_id=original.id if original else None,
                         reason='原过账缺少行级依据，无法核对原流水明细'))
    return offsets


def _line_parts(txn, row, quantity):
    doc, line_id = _binding(txn, row)
    event = _event(txn, doc, row)
    snapshot = _snapshot(txn, doc, line_id, event)
    if getattr(row, 'packing', None):
        snapshot['packing'] = {k: row.packing[k] for k in ('id', 'quantity', 'unit', 'base', 'label', 'ratio')}
    if txn.reference_type == 'opening_stock' and doc is None:
        snapshot['document_date'] = row.date
    if event == 'reversal' or (event == 'correction' and quantity < 0):
        prior, unresolved = _prior_parts(txn, doc, line_id)
        offsets = _offsets(snapshot, prior, quantity, unresolved, row if isinstance(row, StockTransaction) else None)
        prior.extend(offsets)
        return offsets
    if doc:
        _posting_context(doc).pop(('prior', txn.reference_id, line_id is not None), None)
    number, project = _terms(txn.reference_type, doc, row)
    parts = []
    for qty, sources in _allocations(txn.reference_type, doc, row, quantity):
        source = sources[0] if sources else {}
        created = source.get('created_at')
        parts.append(Trace(**snapshot, contract_no=number, project_name=project,
                           quantity=float(qty), source_type=source.get('type'), source_id=source.get('id'),
                           source_line_id=source.get('line_id'), source_no=source.get('no'),
                           source_created_at=datetime.fromisoformat(created) if created else None,
                           sources=_signed_sources(sources, qty)))
    return parts


@contextmanager
def _out_order_trace_batch(order):
    """只合并本单的追溯行。真实扣减、流水和三账校验仍逐行执行。"""
    context = _posting_context(order)
    parts = context['out_order_batch'] = []
    try:
        yield
    finally:
        del context['out_order_batch']
    if parts:
        # 关闭逐行核账时，也先取得本事务真实写入的流水 ID。失败由整单调用方回滚。
        db.session.flush()
        table = Trace.__table__
        keys = [c.name for c in table.columns if c.name not in ('id', 'transaction_id')]
        rows = [dict({key: getattr(p, key) for key in keys}, transaction_id=p.transaction.id) for p in parts]
        db.session.execute(table.insert(), rows)


def _stage_movement(txn, line):
    """line 为实际 ORM 行，或 {实际行: 带符号基础量}。仅内部库存服务可以传入。"""
    if line is not None:
        total = Decimal(str(txn.quantity))
        rows = line.items() if isinstance(line, dict) else [(line, total)]
        parts = []
        for row, raw in rows:
            quantity = Decimal(str(raw))
            if not quantity.is_finite() or quantity * total <= 0:
                raise ValueError('过账分摊数量无效或方向错误')
            parts.extend(_line_parts(txn, row, quantity))
        if sum(Decimal(str(p.quantity)) for p in parts) != total:
            raise ValueError('分摊数量合计与流水数量不一致')
        batch = (_posting_context(line.out_order).get('out_order_batch')
                 if isinstance(line, OutOrderItem) and txn.transaction_type == 'out' else None)
        if batch is None:
            db.session.add_all(parts)
        else:
            batch.extend(parts)
    db.session.add(txn)
