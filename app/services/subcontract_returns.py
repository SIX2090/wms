"""委外余料按已发明细占用。调用方持有单据写锁并负责提交或回滚。"""
from collections import defaultdict
from decimal import Decimal
from uuid import uuid4

from sqlalchemy.orm import selectinload

from db import db
from models import DocumentPushLine, InOrder, SubcontractIssue, SubcontractOrder

_PREFIX = '委外余料退回：原委外单 '
_TARGET = 'subcontract_return'


def _links():
    return DocumentPushLine.query.filter_by(source_document_type='subcontract_issue',
                                            target_document_type=_TARGET, status='active')


def _returns(parent, pending=False):
    # 旧单只读识别，禁止给历史记录补写来源。
    text = _PREFIX + parent.order_no
    ids = (_links().join(SubcontractIssue, SubcontractIssue.id == DocumentPushLine.source_document_id)
           .filter(SubcontractIssue.subcontract_order_id == parent.id)
           .with_entities(DocumentPushLine.target_document_id))
    return InOrder.query.filter(
        InOrder.status.in_(('pending',) if pending else ('pending', 'completed')),
        db.or_(InOrder.id.in_(ids), db.and_(
               ~InOrder.id.in_(_links().with_entities(DocumentPushLine.target_document_id)),
               InOrder.business_type == '其他入库',
               db.or_(InOrder.purpose == text, InOrder.purpose.startswith(text + ' ', autoescape=True)))))


def _pending_error(parent):
    draft = _returns(parent, pending=True).first()
    if draft:
        return f'委外单 {parent.order_no} 有待办退料单 {draft.order_no}，请先办理或删除草稿'


def _reversal_error(parent, issue):
    link = _links().filter_by(source_document_id=issue.id).first()
    if link:
        return f'发料单已关联退料单 {link.target_document_no}，请先按顺序撤回并删除退料草稿'
    legacy = _returns(parent).filter(~InOrder.id.in_(_links().with_entities(DocumentPushLine.target_document_id))).first()
    if legacy:
        return f'存在未明确发料来源的退料单 {legacy.order_no}，请先核实'
    receipt = next((r for r in parent.receive_orders if r.status in ('pending', 'completed')), None)
    if receipt:
        return f'委外单已关联收货单 {receipt.receive_no}，请先核实收货再撤回发料'


def _return_error(order, *, parent=None, editing=False):
    from services.document_detail import _release_document_push_lines
    from flask_login import current_user

    links = _links().filter_by(target_document_id=order.id).all()
    if parent is None and not links:
        if (order.purpose or '').startswith(_PREFIX):
            return '委外退料缺少原发料关联，请核对原凭证，不能按普通入库办理'
        return None
    if links:
        issues = {row.id: row for row in SubcontractIssue.query.filter(
            SubcontractIssue.id.in_({link.source_document_id for link in links})).all()}
        for link in links:
            source = issues.get(link.source_document_id)
            if (not source or source.status != 'completed' or source.issue_no != link.source_document_no
                    or order.order_no != link.target_document_no or not source.subcontract_order_id):
                return '退料单与原发料单不一致，请核对'
            if parent is None:
                parent = db.session.get(SubcontractOrder, source.subcontract_order_id)
            if not parent or parent.id != source.subcontract_order_id:
                return '退料来源委外单不一致，请核对'
    if (parent.status == 'cancelled' or order.business_type != '其他入库'
            or order.supplier_id != parent.supplier_id or order.purpose != _PREFIX + parent.order_no
            or not order.items or any(i.is_customer_supplied for i in order.items)):
        return '委外退料须保留原委外单、供应商、退料用途和有效明细'
    available = {}
    sources = {}
    totals = defaultdict(Decimal)
    for issue in SubcontractIssue.query.options(selectinload(SubcontractIssue.items)).filter_by(
            subcontract_order_id=parent.id, status='completed').order_by(SubcontractIssue.id):
        for row in sorted(issue.items, key=lambda r: r.id):
            sources[row.id] = (issue, row.material_id)
            available[row.id] = Decimal(str(row.quantity))
            totals[row.material_id] += available[row.id]
    for other in _returns(parent).filter(InOrder.id != order.id).options(selectinload(InOrder.items)):
        for item in other.items:
            totals[item.material_id] -= Decimal(str(item.quantity))
    if sources:
        for other in _links().filter(DocumentPushLine.source_item_id.in_(sources.keys()),
                                     DocumentPushLine.target_document_id != order.id):
            available[other.source_item_id] -= Decimal(str(other.pushed_quantity))
    free = available.copy()
    allocations = []
    for item in order.items:
        mid = item.material_id
        remaining = Decimal(str(item.quantity))
        if remaining <= 0 or remaining > totals[mid]:
            return f'委外退料物料 {mid} 数量不合法，剩余可退 {max(0, totals[mid]):g}'
        totals[mid] -= remaining
        for key, (source, source_mid) in sources.items():
            if mid != source_mid or available[key] <= 0:
                continue
            qty = min(remaining, available[key])
            allocations.append((source, key, item.id, qty))
            remaining -= qty
            available[key] -= qty
            if not remaining:
                break
        if remaining:
            return '委外退料超过实际发料可退余量'
    if editing:
        _release_document_push_lines(_TARGET, order.id, '委外退料调整')
        for source, key, item_id, qty in allocations:
            db.session.add(DocumentPushLine(
                source_document_type='subcontract_issue', source_document_id=source.id,
                source_document_no=source.issue_no, source_item_id=key, pushed_quantity=float(qty),
                target_document_type=_TARGET, target_document_id=order.id, target_document_no=order.order_no,
                target_item_id=item_id, request_id=uuid4().hex, created_by=current_user.id))
    else:
        # 办理只复核原占用，不能因其他草稿已释放而自动换来源。
        held = defaultdict(Decimal)
        for link in links:
            key = link.source_item_id
            qty = Decimal(str(link.pushed_quantity))
            if (key not in sources or sources[key][0].id != link.source_document_id
                    or qty <= 0 or qty > free[key]):
                return '委外退料发料明细或数量已变化，请重新核对'
            free[key] -= qty
            held[link.target_item_id, sources[key][1]] += qty
        if held != {(i.id, i.material_id): Decimal(str(i.quantity)) for i in order.items}:
            return '委外退料明细已变化，请重新核对'
    return None
