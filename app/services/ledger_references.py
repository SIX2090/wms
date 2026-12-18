"""库存流水引用的来源单、业务日期与详情链接。"""
from models import (
    AdjustmentOrder, AfterSaleOutOrder, InOrder, InventoryCheck, InventoryCheckScan,
    OpeningStock, OutOrder, ProductionRequisition, SalesOrder, SubcontractIssue,
    SubcontractOrder, SubcontractReceive, TransferOrder,
)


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
