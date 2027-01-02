"""按过账行保留单头、合同工程及真实上游凭证，禁止按同料同量推断来源。"""
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import inspect
from sqlalchemy.orm import joinedload

from db import db
from models import (DocumentPushLine, InOrderItem, InventoryCheck, InventoryCheckScan,
                    OutOrderItem, ProductionRequisition, ProjectBOMRevision, PurchaseOrderItem,
                    PurchaseRequestItem, SalesOrderItem,
                    SubcontractIssueItem, WorkOrder)
from services.document_contracts import line_terms, production_terms
from services.query_batches import iter_id_batches


_NUMBER = {
    'transfer': 'transfer_no', 'adjustment': 'adjustment_no', 'requisition': 'req_no',
    'subcontract_issue': 'issue_no', 'subcontract_receive': 'receive_no', 'opening_stock': 'doc_no',
    'check': 'check_no', 'inventory_check_scan': 'check_no', 'material_initial': 'code',
    'work_order': 'work_order_no', 'project_bom_revision': 'number', 'purchase_request': 'request_no',
    'bom': 'bom_no',
}
_TARGETS = {'in_order': ('sales_return', 'subcontract_return'),
            'out_order': ('requisition', 'other_out', 'sales_out'), 'after_sale_out_order': ('after_sale_out',)}
_PUSH_ROWS = {
    'sales_out': (OutOrderItem, 'out_order', 'out_order'),
    'subcontract_issue': (SubcontractIssueItem, 'issue', 'subcontract_issue'),
    **{name: (InOrderItem, 'in_order', 'in_order') for name in (
        'purchase_in_order', 'other_in_order', 'sales_return', 'product_in_order')},
}


def _number(kind, doc):
    return str(getattr(doc, _NUMBER.get(kind, 'order_no'), None) or '')


def _source(kind, doc, line_id=None):
    return dict(type=kind, id=doc.id, no=_number(kind, doc), line_id=line_id,
                created_at=doc.created_at.isoformat() if doc.created_at else None)


def _posting_context(doc):
    """同一事务只装载一次整单下推依据。批量办理同一会话中每单独立。"""
    state = inspect(doc)
    session = state.session
    if not session or not state.persistent:
        raise ValueError('过账单据未保存')
    tx = session.get_nested_transaction() or session.get_transaction()
    cached = state.info.get('stock_posting')
    if cached is None or cached[0] is not tx:
        cached = state.info['stock_posting'] = (tx, {})
    return cached[1]


def _push_sources(kind, doc):
    context = _posting_context(doc)
    if 'pushes' not in context:
        result = defaultdict(list)
        pushes = DocumentPushLine.query.filter(
            DocumentPushLine.target_document_type.in_(_TARGETS[kind]),
            DocumentPushLine.target_document_id == doc.id, DocumentPushLine.status == 'active',
        ).order_by(DocumentPushLine.id)
        groups = defaultdict(list)
        for link in pushes:
            if link.target_document_no == doc.order_no and link.source_document_type in _PUSH_ROWS:
                groups[_PUSH_ROWS[link.source_document_type]].append(link)
        for (model, parent, source_kind), links in groups.items():
            rows = {}
            for keys in iter_id_batches(link.source_item_id for link in links):
                query = model.query.options(joinedload(getattr(model, parent))).filter(model.id.in_(keys))
                rows.update((row.id, row) for row in query)
            for link in links:
                row = rows.get(link.source_item_id)
                result[link.target_item_id].append((link, source_kind, row, getattr(row, parent, None)))
        context['pushes'] = result
    return context['pushes']


def _project_sources(doc, revision_id, material_id):
    # 版本和物料有数据库唯一约束。一张总表对应一张工单。
    context = _posting_context(doc)
    key = ('project', revision_id)
    if key not in context:
        revision = db.session.get(ProjectBOMRevision, revision_id)
        if not revision:
            return []
        work = db.session.get(WorkOrder, revision.work_order_id) if revision.work_order_id else None
        context[key] = revision, {item.material_id: item.id for item in revision.items}, work
    revision, lines, work = context[key]
    refs = [_source('project_bom_revision', revision, lines.get(material_id))]
    if work:
        refs.append(_source('work_order', work))
    return refs


def _load_order_sources(kind, doc, item):
    """只对实际有关联的入出库单批量装载上游明细，手工单无需联查。"""
    if not (item.source_sales_order_item_id or getattr(item, 'source_purchase_order_item_id', None)
            or getattr(item, 'source_in_order_item_id', None)):
        return
    context = _posting_context(doc)
    if 'orders' in context:
        return
    model = type(item)
    sales = joinedload(model.source_sales_order_item).joinedload(SalesOrderItem.sales_order)
    purchase = joinedload(InOrderItem.source_purchase_order_item).options(
        joinedload(PurchaseOrderItem.purchase_order),
        joinedload(PurchaseOrderItem.purchase_request_item).joinedload(PurchaseRequestItem.purchase_request))
    if kind == 'out_order':
        purchase = joinedload(OutOrderItem.source_in_order_item).options(joinedload(InOrderItem.in_order), purchase)
    context['orders'] = model.query.options(sales, purchase).filter(getattr(model, kind + '_id') == doc.id).all()


def _purchase_sources(doc, item):
    row = item.source_purchase_order_item
    if not row or row.material_id != item.material_id or not row.purchase_order:
        return []
    refs = [_source('purchase_order', row.purchase_order, row.id)]
    req = row.purchase_request_item
    if req and req.purchase_request and req.material_id == item.material_id:
        refs.append(_source('purchase_request', req.purchase_request, req.id))
        if req.project_bom_revision_id:
            refs.extend(_project_sources(doc, req.project_bom_revision_id, item.material_id))
    return refs


def _stocktake_sources(doc, item):
    if not doc.source_id or doc.source_type not in ('check', 'check_scan'):
        return []
    context = _posting_context(doc)
    if 'stocktake' not in context:
        scan = doc.source_type == 'check_scan'
        check = db.session.get(InventoryCheckScan if scan else InventoryCheck, doc.source_id)
        if not check:
            return []
        # 只留采用的实盘明细。是否已盘沿用盘点行模型，账面与汇总差额仍由盘点服务计算。
        groups = defaultdict(list)
        for row in sorted(check.items, key=lambda record: record.id):
            if row.material_id and (scan or row.has_actual_count):
                groups[row.material_id].append(row)
        context['stocktake'] = ('inventory_check_scan' if scan else 'check'), check, groups
    kind, check, groups = context['stocktake']
    # 多卡板只产生一份差异。各卡板是核对依据，不是独立的盘盈盘亏。
    return [_source(kind, check, row.id) for row in groups.get(item.material_id, ())] or [_source(kind, check)]


def _business_sources(kind, doc, row):
    refs = []
    if kind == 'in_order':
        if row.source_purchase_order_item_id:
            refs.extend(_purchase_sources(doc, row))
        elif doc.source_purchase_order:
            refs.append(_source('purchase_order', doc.source_purchase_order))
        if doc.source_project_requisition_id:
            context = _posting_context(doc)
            if 'req' not in context:
                context['req'] = db.session.get(ProductionRequisition, doc.source_project_requisition_id)
            req = context['req']
            if req and (not doc.source_work_order_id or req.work_order_id == doc.source_work_order_id):
                refs.append(_source('requisition', req))
                if req.project_bom_revision_id:
                    refs.extend(_project_sources(doc, req.project_bom_revision_id, row.material_id))
        if doc.source_work_order:
            refs.append(_source('work_order', doc.source_work_order))
    if kind == 'out_order':
        source = row.source_in_order_item
        if source and source.material_id == row.material_id and source.in_order_id == doc.source_in_order_id:
            refs.append(_source('in_order', source.in_order, source.id))
            refs.extend(_purchase_sources(doc, source))
        elif not row.source_in_order_item_id and doc.source_in_order:
            refs.append(_source('in_order', doc.source_in_order))
    if kind in ('in_order', 'out_order'):
        sales = row.source_sales_order_item
        if sales and sales.sales_order and sales.material_id == row.material_id:
            refs.append(_source('sales_order', sales.sales_order, sales.id))
        elif not row.source_sales_order_item_id and doc.source_sales_order:
            refs.append(_source('sales_order', doc.source_sales_order))
    if kind == 'after_sale_out_order':
        if doc.source_out_order:
            refs.append(_source('out_order', doc.source_out_order))
        if doc.source_sales_order:
            refs.append(_source('sales_order', doc.source_sales_order))
    if kind == 'requisition':
        if doc.work_order:
            refs.append(_source('work_order', doc.work_order))
        if doc.project_bom_revision_id:
            refs.extend(_project_sources(doc, doc.project_bom_revision_id, row.material_id))
        elif doc.bom:
            refs.append(_source('bom', doc.bom))
    if kind in ('subcontract_issue', 'subcontract_receive') and doc.subcontract_order:
        refs.append(_source('subcontract', doc.subcontract_order))
    if kind == 'adjustment':
        refs = _stocktake_sources(doc, row)
    return [ref for pos, ref in enumerate(refs) if ref not in refs[:pos]]


def _terms(kind, doc, row):
    if kind == 'requisition':
        context = _posting_context(doc)
        if 'terms' not in context:
            context['terms'] = production_terms(doc)[1:]
        return context['terms']
    if kind not in ('in_order', 'out_order', 'after_sale_out_order'):
        return None, None
    if kind in ('in_order', 'out_order'):
        _load_order_sources(kind, doc, row)
    _, number, name = line_terms(row, doc)
    if kind == 'out_order' and row.source_in_order_item_id and not (number or name):
        source = row.source_in_order_item
        if source and source.material_id == row.material_id and source.in_order_id == doc.source_in_order_id:
            number, name = _terms('in_order', source.in_order, source)
    if kind == 'in_order' and row.source_purchase_order_item_id and not (number or name):
        purchase = row.source_purchase_order_item
        if purchase and purchase.material_id == row.material_id:
            _, number, name = line_terms(purchase, purchase.purchase_order)
    # 仅入库行空串表示明确清空。出库和售后遵循原有 line_terms 成对继承规则。
    if kind == 'in_order':
        return ('' if row.contract_no == '' else number, '' if row.project_name == '' else name)
    return number, name


def _allocations(kind, doc, row, quantity):
    """有多个发料来源的同一退料行按原下推占用拆分，不能重复计算实收量。"""
    refs = _business_sources(kind, doc, row)
    links = _push_sources(kind, doc).get(row.id, ()) if kind in _TARGETS else ()
    if not links:
        return [(quantity, refs)]
    splits = []
    for link, source_kind, source_line, source in links:
        if (not source or source.id != link.source_document_id or _number(source_kind, source) != link.source_document_no
                or (kind != 'after_sale_out_order' and source_line.material_id != row.material_id)):
            raise ValueError('下推来源行与过账凭证不一致，请刷新核对原单')
        qty = quantity if len(links) == 1 else Decimal(str(link.pushed_quantity)).copy_sign(quantity)
        upstream = [_source(source_kind, source, source_line.id)]
        if source_kind == 'subcontract_issue' and source.subcontract_order:
            upstream.append(_source('subcontract', source.subcontract_order))
        splits.append((qty, upstream + [r for r in refs if r not in upstream]))
    if sum(qty for qty, _ in splits) != quantity:
        raise ValueError('多来源分摊数量与实际过账数量不一致')
    return splits
