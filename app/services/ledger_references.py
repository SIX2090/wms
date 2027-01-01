"""库存流水引用的来源单、业务日期与详情链接。"""
from collections import defaultdict

from flask import url_for
from sqlalchemy.orm import joinedload, selectinload

from db import db
from models import (
    InOrderItem, Material, OutOrderItem,
    AdjustmentOrder, AfterSaleOutOrder, InOrder, InventoryCheck, InventoryCheckScan,
    OpeningStock, OutOrder, ProductionRequisition, SalesOrder, StockTransaction, SubcontractIssue,
    SubcontractOrder, SubcontractReceive, TransferOrder,
)
from services.document_contracts import line_terms, production_terms


REPORT_REFERENCE_LINKS = {
    'in_order': {'model': InOrder, 'number': 'order_no', 'endpoint': 'in_order_detail'},
    'out_order': {'model': OutOrder, 'number': 'order_no', 'endpoint': 'out_order_detail'},
    'after_sale_out_order': {'model': AfterSaleOutOrder, 'number': 'order_no', 'endpoint': 'after_sale_out_detail'},
    'check': {'model': InventoryCheck, 'number': 'check_no', 'endpoint': 'check_detail'},
    'inventory_check': {'model': InventoryCheck, 'number': 'check_no', 'endpoint': 'check_detail'},
    'inventory_check_scan': {'model': InventoryCheckScan, 'number': 'check_no', 'endpoint': None},
    'transfer': {'model': TransferOrder, 'number': 'transfer_no', 'endpoint': 'transfer_detail'},
    'adjustment': {'model': AdjustmentOrder, 'number': 'adjustment_no', 'endpoint': 'adjustment_detail'},
    'subcontract': {'model': SubcontractOrder, 'number': 'order_no', 'endpoint': 'subcontract_detail'},
    'subcontract_issue': {'model': SubcontractIssue, 'number': 'issue_no', 'endpoint': 'subcontract_issue_detail_fragment'},
    'subcontract_receive': {'model': SubcontractReceive, 'number': 'receive_no', 'endpoint': 'subcontract_receive_detail_fragment'},
    'requisition': {'model': ProductionRequisition, 'number': 'req_no', 'endpoint': 'requisition_detail'},
}


def ledger_reference_label(transaction, documents, out_order_labels, fallback):
    """按本批次已加载的来源单据显示业务类型，保留各端原有的缺失来源兜底。"""
    kind, key = transaction.reference_type, transaction.reference_id
    if kind == 'out_order':
        return out_order_labels.get(key, '出库单')
    if kind == 'in_order' and getattr(documents.get((kind, key)), 'business_type', None) == '其他入库':
        return '其他入库单'
    return fallback


def _ledger_document_date_getters():
    """reference_type -> 来源单据 model（这些模型都带 `date` 单据日期字段）。

    BUG-2026-09-24-001：台账明细的「日期」列必须显示**单据日期**而非流水创建时间
    （created_at）。补录/批量导入/迁移时单据日期与流水时间常不一致——例如 8 月的单
    9 月才录入，台账若显示 created_at 会把历史单据错排到录入当天，对账对不上。
    映射直接复用 REPORT_REFERENCE_LINKS 的 model（避免另起一套映射又漏改一处），
    并补两个 REPORT_REFERENCE_LINKS 未含但流水会出现的类型：期初单、销售单。
    """
    getters = {k: v['model'] for k, v in REPORT_REFERENCE_LINKS.items()}
    getters['opening_stock'] = OpeningStock
    getters['sales'] = SalesOrder
    return getters


def _ledger_document_date_map(transactions):
    """流水 -> 单据日期（date 对象），返回 {txn_id: date}（BUG-2026-09-24-001）。

    无来源单据（reference_type/reference_id 缺失或查不到）的流水不入 map，
    调用方退回 transaction.created_at.date() 兜底——与日期显示口径一致：
    有单据用单据日期、无单据用流水时间。
    批量查询：按 reference_type 分组 + ``id.in_(...)`` 一次取回，与
    _ledger_source_warehouse_map / _ledger_contract_no_map 同款范式，
    台账上限 5 万行时避免逐行回查。
    """
    result = {}
    by_type = {}
    for t in transactions:
        if not t.reference_type or not t.reference_id:
            continue
        if (t.reference_type == 'opening_stock' and t.reference_id == t.material_id
                and getattr(t, 'remark', None) == '新增物料初始库存'):
            continue
        by_type.setdefault(t.reference_type, []).append(t)
    if not by_type:
        return result
    getters = _ledger_document_date_getters()
    for ref_type, txns in by_type.items():
        model = getters.get(ref_type)
        if not model:
            continue
        ids = list({t.reference_id for t in txns})
        doc_map = {}
        for d in model.query.filter(model.id.in_(ids)).all():
            doc_map[d.id] = d
        for t in txns:
            doc = doc_map.get(t.reference_id)
            if ref_type == 'opening_stock' and doc is not None and getattr(doc, 'material_id', None) != t.material_id:
                continue
            if doc is not None and getattr(doc, 'date', None) is not None:
                result[t.id] = doc.date
    return result


def _report_detail_url(endpoint, doc_id):
    if not endpoint or not doc_id:
        return ''
    try:
        return url_for(endpoint, id=doc_id)
    except Exception:
        return ''


def _report_reference_info(reference_type, reference_id, fallback_no='', opening_lines=None, warehouse_id=None, material_id=None, source_remark=None, documents=None):
    if reference_type == 'material_initial':
        material = (documents.get(('material_initial', reference_id)) if documents is not None else
                    db.session.get(Material, reference_id) if reference_id else None)
        label = f'物料初始库存 {material.code}' if material and (not material_id or material.id == material_id) else '物料初始库存'
        return label, ''
    if reference_type == 'opening_stock':
        if source_remark == '新增物料初始库存' and (material_id is None or material_id == reference_id):
            return '历史建账记录（来源待核对）', ''
        fallback = f'期初记录 #{reference_id}' if reference_id else '期初库存'
        line = (opening_lines.get(reference_id) if opening_lines is not None
                else db.session.get(OpeningStock, reference_id) if reference_id else None)
        doc = line.doc if line else None
        if (not doc or (material_id and line.material_id != material_id) or
                (warehouse_id and line.warehouse_id and line.warehouse_id != warehouse_id) or
                (warehouse_id and not line.warehouse_id and doc.warehouse_id and doc.warehouse_id != warehouse_id)):
            return fallback, ''
        return doc.doc_no or fallback, _report_detail_url('opening_stock_doc_detail', doc.id)
    config = REPORT_REFERENCE_LINKS.get(reference_type or '')
    fallback_no = fallback_no or ''
    if not config or not reference_id:
        return fallback_no, ''

    doc = (documents.get((reference_type, reference_id)) if documents is not None
           else db.session.get(config['model'], reference_id))
    if not doc:
        return fallback_no, ''

    number = getattr(doc, config['number'], None) or fallback_no or f'{reference_type}-{reference_id}'
    if reference_type == 'adjustment' and doc.status == 'deleted':
        return str(number), ''
    return str(number), _report_detail_url(config['endpoint'], doc.id)


def _ledger_out_order_labels(transactions):
    """Batch-load actual outbound business types for web and native ledgers."""
    ids = {t.reference_id for t in transactions
           if t.reference_type == 'out_order' and t.reference_id}
    if not ids:
        return {}
    rows = OutOrder.query.with_entities(OutOrder.id, OutOrder.business_type).filter(
        OutOrder.id.in_(ids)).all()
    labels = {'销售出库', '其他出库', '领料单', '采购退货出库'}
    return {order_id: business_type if business_type in labels else '出库单'
            for order_id, business_type in rows}


def _ledger_contract_no_getters():
    """reference_type -> (单据头 model, 明细行 model, 明细行外键字段名)。

    FEAT-2026-09-24-001：台账明细要显示每笔流水的合同编号（入库是哪张合同、
    出库是哪张合同）。只有入库单与领料单带合同：两者**单据头与明细行都有**
    contract_no（明细行在下推/复制时从采购单行 / 销售单行继承，
    in_order.py:684/715、out_order.py:215/239）——一张单多物料时各行的合同
    可能不同，故必须按行取、不能只取单据头。
    其余单据（调拨/盘点/调整/委外/售后出库）模型本身没有合同字段，
    刻意不列入——给不存在的字段硬取会退化成恒空列，反而误导。
    """
    return {
        'in_order': (InOrder, InOrderItem, 'in_order_id'),
        'out_order': (OutOrder, OutOrderItem, 'out_order_id'),
    }


def _posted_line_terms(kind, lines):
    """流水无行 ID。只用本次过账中能按物料、原始数量唯一还原的合同和工程。"""
    result = {}
    if not lines:
        return result
    inbound = kind == 'in_order'
    reversal = 'revert_in' if inbound else 'revert_out'
    normal = {'in', 'add_in_item'} if inbound else {'out'}
    closed = set()
    adjusted = set()
    posted = defaultdict(list)
    # 同一单据的行可能跨页，按单据批量取流水，不能按本页行序配对。
    rows = StockTransaction.query.with_entities(
        StockTransaction.id, StockTransaction.reference_id, StockTransaction.material_id,
        StockTransaction.transaction_type, StockTransaction.quantity,
    ).filter(StockTransaction.reference_type == kind,
             StockTransaction.reference_id.in_({key[0] for key in lines})).order_by(StockTransaction.id.desc())
    for txn_id, doc_id, material_id, txn_type, qty in rows:
        if doc_id in closed:
            continue
        if txn_type == reversal:
            closed.add(doc_id)
        elif txn_type in normal:
            posted[doc_id, material_id, qty if inbound else -qty].append(txn_id)
        elif txn_type != 'delete_in_item':
            # 更正流水只记录差额，无法由当前行倒推更正前归属。
            adjusted.add((doc_id, material_id))
    for key, pairs in lines.items():
        ids = posted.get(key, ())
        if key[:2] not in adjusted and len(ids) == len(pairs) and len(set(pairs)) == 1:
            for txn_id in ids:
                result[txn_id] = pairs[0]
    return result


def ledger_contract_terms(transactions):
    """按页加载来源单，按流水返回成对的合同编号和工程名称。"""
    groups = {}
    for t in transactions:
        if t.reference_id is not None and t.reference_type in REPORT_REFERENCE_LINKS:
            groups.setdefault(t.reference_type, set()).add(t.reference_id)

    documents = {}
    terms = {}
    by_requisition = {}
    page_keys = {(t.reference_type, t.reference_id, t.material_id) for t in transactions}
    getters = _ledger_contract_no_getters()
    for kind, ids in groups.items():
        model = REPORT_REFERENCE_LINKS[kind]['model']
        query = model.query.filter(model.id.in_(ids))
        if kind in getters:
            item_model = getters[kind][1]
            query = query.options(
                joinedload(model.contract), selectinload(model.items).joinedload(item_model.contract),
            )
        lines = defaultdict(list)
        for doc in query.all():
            documents[kind, doc.id] = doc
            if kind == 'requisition':
                by_requisition[doc.id] = production_terms(doc)[1:]
            elif kind in getters:
                for item in doc.items:
                    if (kind, doc.id, item.material_id) not in page_keys:
                        continue
                    _, number, project = line_terms(item, doc)
                    # 入库行的空串表示已清空，只有历史 NULL 才能继承表头。
                    if kind == 'in_order':
                        if item.contract_no == '':
                            number = ''
                        if item.project_name == '':
                            project = ''
                    pair = (number.strip(), project.strip())
                    lines[doc.id, item.material_id, item.quantity].append(pair)
        if kind in getters:
            terms.update(_posted_line_terms(kind, lines))

    for t in transactions:
        if t.reference_type == 'requisition' and t.reference_id in by_requisition:
            terms[t.id] = by_requisition[t.reference_id]
    return documents, terms


def _ledger_contract_no_map(transactions):
    """流水 -> 合同编号，返回 {txn_id: 合同编号}（FEAT-2026-09-24-001）。

    流水只关联单据和物料；同物料有多个行合同时保留歧义，禁止择一归属。
    """
    result = {}
    by_type = {}
    for t in transactions:
        if not t.reference_type or not t.reference_id:
            continue
        by_type.setdefault(t.reference_type, []).append(t)
    if not by_type:
        return result
    getters = _ledger_contract_no_getters()
    for ref_type, txns in by_type.items():
        entry = getters.get(ref_type)
        if not entry:
            continue
        doc_model, item_model, fk_field = entry
        ids = list({t.reference_id for t in txns})
        doc_map = {}
        for d in doc_model.query.filter(doc_model.id.in_(ids)).all():
            doc_map[d.id] = (d.contract_no or '').strip()
        item_map = {}
        for it in item_model.query.filter(getattr(item_model, fk_field).in_(ids)).all():
            order_id = getattr(it, fk_field)
            number = (it.contract_no if it.contract_no is not None else doc_map.get(order_id, '')).strip()
            item_map.setdefault((order_id, it.material_id), set()).add(number)
        for t in txns:
            values = item_map.get((t.reference_id, t.material_id), {doc_map.get(t.reference_id, '')})
            result[t.id] = next(iter(values)) if len(values) == 1 else '多合同／归属待核（见原单明细）'
    return result
