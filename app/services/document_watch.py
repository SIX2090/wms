"""待处理单据聚合和导航。"""

from datetime import date, datetime

from flask import url_for

from models import (
    AdjustmentOrder, AfterSaleOutOrder, BOM, InOrder, InventoryCheck, MrpRun,
    OpeningStockDoc, OutOrder, ProductionRequisition, PurchaseOrder, PurchaseRequest,
    SalesOrder, SalesQuotation, SalesShipment, SubcontractIssue, SubcontractOrder,
    SubcontractReceive, TransferOrder, WorkOrder,
)
from services.document_filters import _document_status_terms


def _document_nav_related(obj, relation_name, field_name='name'):
    related = getattr(obj, relation_name, None)
    return getattr(related, field_name, '') if related else ''


def _document_nav_value(obj, getter):
    if not getter:
        return ''
    if callable(getter):
        return getter(obj)
    return getattr(obj, getter, '')


def _document_nav_material_terms(item):
    terms = []
    for detail in getattr(item, 'items', []) or []:
        material = getattr(detail, 'material', None)
        if material:
            terms.extend([
                getattr(material, 'code', ''),
                getattr(material, 'name', ''),
                getattr(material, 'spec', ''),
            ])
        terms.extend([
            getattr(detail, 'material_code', ''),
            getattr(detail, 'material_name', ''),
            getattr(detail, 'spec', ''),
        ])
    return terms


PENDING_DOCUMENT_MODULES = [
    {
        'key': 'in_order',
        'label': '入库单',
        'model': InOrder,
        'number': 'order_no',
        'date': 'date',
        'status': ('pending',),
        'detail_endpoint': 'in_order_detail',
        'title': lambda item: _document_nav_related(item, 'supplier') or item.purpose or item.warehouse or '',
        'search': ['order_no', 'purpose', 'warehouse', 'remark', lambda item: _document_nav_related(item, 'supplier')],
        'action': '待审核/待完成',
        'icon': 'bi-box-arrow-in-down',
    },
    {
        'key': 'out_order',
        'label': '领料单',
        'model': OutOrder,
        'number': 'order_no',
        'date': 'date',
        'status': ('pending',),
        'detail_endpoint': 'out_order_detail',
        'title': lambda item: _document_nav_related(item, 'department') or item.customer or item.purpose or item.business_type or '',
        'search': ['order_no', 'customer', 'business_type', 'warehouse', 'purpose', 'remark', lambda item: _document_nav_related(item, 'department')],
        'action': '待审核/待完成',
        'icon': 'bi-box-arrow-up',
    },
    {
        'key': 'after_sale_out',
        'label': '售后出库单',
        'model': AfterSaleOutOrder,
        'number': 'order_no',
        'date': 'date',
        'status': ('pending',),
        'detail_endpoint': 'after_sale_out_detail',
        'title': lambda item: item.customer or item.reason or '',
        'search': ['order_no', 'customer', 'contact', 'phone', 'reason', 'remark'],
        'action': '待完成',
        'icon': 'bi-box-arrow-up',
    },
    {
        'key': 'purchase_request',
        'label': '采购申请',
        'model': PurchaseRequest,
        'number': 'request_no',
        'date': 'date',
        'status': ('pending', 'approved'),
        'detail_endpoint': 'purchase_request_detail',
        'title': lambda item: item.applicant or item.department or item.reason or '',
        'search': ['request_no', 'applicant', 'department', 'urgency', 'reason', 'remark'],
        'action': lambda item: '待审批' if item.status == 'pending' else '待采购/待完成',
        'icon': 'bi-cart-plus',
    },
    {
        'key': 'transfer',
        'label': '调拨单',
        'model': TransferOrder,
        'number': 'transfer_no',
        'date': 'date',
        'status': ('pending',),
        'detail_endpoint': 'transfer_detail',
        'title': lambda item: f'{item.from_location or ""} → {item.to_location or ""}'.strip(' →'),
        'search': ['transfer_no', 'from_location', 'to_location', 'remark'],
        'action': '待处理',
        'icon': 'bi-arrow-left-right',
    },
    {
        'key': 'adjustment',
        'label': '库存调整单',
        'model': AdjustmentOrder,
        'number': 'adjustment_no',
        'date': 'date',
        'status': ('pending',),
        'detail_endpoint': 'adjustment_detail',
        'title': lambda item: item.adjustment_type or item.source_type or '',
        'search': ['adjustment_no', 'adjustment_type', 'source_type', 'remark'],
        'action': '待处理',
        'icon': 'bi-sliders',
    },
    {
        'key': 'check',
        'label': '盘点单',
        'model': InventoryCheck,
        'number': 'check_no',
        'date': 'date',
        'status': ('pending',),
        'detail_endpoint': 'check_detail',
        'title': lambda item: item.remark or '',
        'search': ['check_no', 'remark'],
        'action': '待盘点',
        'icon': 'bi-clipboard-check',
    },
    {
        'key': 'requisition',
        'label': '工单领料单',
        'model': ProductionRequisition,
        'number': 'req_no',
        'date': 'date',
        'status': ('pending',),
        'detail_endpoint': 'requisition_detail',
        'title': lambda item: item.production_order or item.purpose or '',
        'search': ['req_no', 'production_order', 'purpose', 'remark'],
        'action': '待工单领料',
        'icon': 'bi-file-earmark-text',
    },
    {
        'key': 'subcontract',
        'label': '委外加工单',
        'model': SubcontractOrder,
        'number': 'order_no',
        'date': 'date',
        'status': ('pending', 'processing'),
        'detail_endpoint': 'subcontract_detail',
        'title': lambda item: _document_nav_related(item, 'supplier') or item.contact or '',
        'search': ['order_no', 'contact', 'phone', 'remark', lambda item: _document_nav_related(item, 'supplier')],
        'action': lambda item: '待发料' if item.status == 'pending' else '加工中',
        'icon': 'bi-truck',
    },
]


def _pending_action_label(config, item):
    action = config.get('action') or ''
    return action(item) if callable(action) else action


def _pending_status_label(config, item):
    status = str(getattr(item, 'status', '') or '')
    if status == 'pending':
        if config.get('key') == 'in_order':
            return '草稿'
        if config.get('key') == 'out_order':
            return '未审核/待完成'
        if config.get('key') == 'purchase_request':
            return '待审批'
        return '草稿/待处理'
    if status == 'approved':
        return '已审批'
    if status == 'processing':
        return '处理中'
    return _share_pdf_status_label(status)


def _pending_document_search_text(config, item):
    parts = [
        config.get('label'),
        _document_nav_value(item, config.get('number')),
        _format_document_nav_date(_document_nav_value(item, config.get('date'))),
        getattr(item, 'status', ''),
        _pending_action_label(config, item),
        config.get('title')(item) if callable(config.get('title')) else '',
    ]
    parts.extend(_document_status_terms(getattr(item, 'status', '')))
    for getter in config.get('search', []):
        parts.append(_document_nav_value(item, getter))
    parts.extend(_document_nav_material_terms(item))
    return ' '.join(str(part or '') for part in parts).lower()


def _build_pending_document_rows(module_filter='', status_filter='', search=''):
    rows = []
    search_lower = search.lower()
    for config in PENDING_DOCUMENT_MODULES:
        if module_filter and config['key'] != module_filter:
            continue
        model = config['model']
        query = model.query.filter(model.status.in_(config['status']))
        if status_filter:
            query = query.filter(model.status == status_filter)
        query = query.order_by(model.created_at.desc(), model.id.desc())
        for item in query.all():
            if search_lower and search_lower not in _pending_document_search_text(config, item):
                continue
            item_date = _document_nav_value(item, config.get('date'))
            rows.append({
                'id': item.id,
                'module_key': config['key'],
                'module_label': config['label'],
                'icon': config.get('icon') or 'bi-file-earmark-text',
                'number': _document_nav_value(item, config.get('number')),
                'date': item_date,
                'date_text': _format_document_nav_date(item_date),
                'title': config.get('title')(item) if callable(config.get('title')) else '',
                'status': item.status,
                'status_label': _pending_status_label(config, item),
                'action_label': _pending_action_label(config, item),
                'created_at': item.created_at,
                'detail_url': url_for(config['detail_endpoint'], id=item.id),
            })
    rows.sort(key=lambda row: (row['created_at'] or datetime.min, row['id']), reverse=True)
    return rows


def _format_document_nav_date(value):
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, date):
        return value.strftime('%Y-%m-%d')
    return str(value or '')


def _share_pdf_status_label(status):
    return {
        'pending': '草稿',
        'completed': '已完成',
        'approved': '已审核',
        'rejected': '已驳回',
        'cancelled': '已取消',
    }.get(status, status or '-')


DOCUMENT_NAVIGATION_MODULES = {
    'purchase_order': {
        'model': PurchaseOrder, 'number': 'order_no', 'date': 'date',
        'detail_url': '/purchase_order/{id}',
        'title': lambda item: _document_nav_related(item, 'supplier') or '',
        'search': ['remark', 'contract_no', 'project_name'],
    },
    'work_order': {
        'model': WorkOrder, 'number': 'work_order_no', 'date': 'planned_start_date',
        'detail_url': '/work_order/{id}', 'title': lambda item: _document_nav_related(item, 'material'),
        'search': ['contract_no', 'project_name'],
    },
    'mrp': {
        'model': MrpRun, 'number': 'run_no', 'date': 'created_at',
        'detail_url': '/mrp/{id}', 'title': 'scope_type',
    },
    'sales_quote': {
        'model': SalesQuotation, 'number': 'quote_no', 'date': 'date',
        'detail_url': '/sales/quotes/{id}', 'title': lambda item: _document_nav_related(item, 'customer'),
    },
    'sales_shipment': {
        'model': SalesShipment, 'number': 'waybill', 'date': 'shipped_on',
        'detail_url': '/sales/shipments/{id}', 'title': 'carrier', 'search': ['origin', 'remark'],
    },
    'opening_stock': {
        # ARCH-OS-DOC-01：期初库存单据导航（用户要求「首 上下末功能要有」）。
        # model 是单据头（不是明细行）——导航的单位是"单据"，与用户
        # 「我要做几张单」的心智一致。
        'model': OpeningStockDoc,
        'number': 'doc_no',
        'date': 'date',
        # 必须让末段为纯数字：前端 getCurrentRecordId() 用
        # /\/(\d+)(?:\/(?:edit|detail))?\/?$/ 从路径取当前单据 id。
        'detail_url': '/opening_stock/{id}',
        # 用户场景是"很多仓库很多物料很多仓管"，仓库名是第一识别要素；
        # 补备注与明细行数，让用户在导航列表里能判断这是哪张单、多大。
        'title': lambda item: ' | '.join(filter(None, [
            (_document_nav_related(item, 'warehouse') or '未指定仓库'),
            (item.remark or ''),
            f'{len(item.lines)} 行明细',
        ])),
        'search': [
            'doc_no', 'remark',
            lambda item: _document_nav_related(item, 'warehouse'),
        ],
    },
    'in_order': {
        'model': InOrder,
        'number': 'order_no',
        'date': 'date',
        'detail_url': '/in_order/{id}',
        'title': lambda item: _document_nav_related(item, 'supplier') or item.purpose or item.warehouse or '',
        'search': ['order_no', 'purpose', 'warehouse', 'remark', lambda item: _document_nav_related(item, 'supplier')],
    },
    'out_order': {
        'model': OutOrder,
        'number': 'order_no',
        'date': 'date',
        'detail_url': '/out_order/{id}',
        'title': lambda item: _document_nav_related(item, 'department') or item.customer or item.purpose or item.business_type or '',
        'search': ['order_no', 'customer', 'business_type', 'warehouse', 'purpose', 'remark', lambda item: _document_nav_related(item, 'department')],
    },
    'after_sale_out': {
        'model': AfterSaleOutOrder,
        'number': 'order_no',
        'date': 'date',
        'detail_url': '/after_sale_out/{id}',
        'title': lambda item: item.customer or item.reason or '',
        'search': ['order_no', 'customer', 'contact', 'phone', 'reason', 'remark'],
    },
    'purchase_request': {
        'model': PurchaseRequest,
        'number': 'request_no',
        'date': 'date',
        'detail_url': '/purchase_request/{id}',
        'title': lambda item: item.applicant or item.department or item.reason or '',
        'search': ['request_no', 'applicant', 'department', 'urgency', 'reason', 'remark'],
    },
    'transfer': {
        'model': TransferOrder,
        'number': 'transfer_no',
        'date': 'date',
        'detail_url': '/transfer/{id}',
        'title': lambda item: f'{item.from_location or ""} → {item.to_location or ""}'.strip(' →'),
        'search': ['transfer_no', 'from_location', 'to_location', 'remark'],
    },
    'adjustment': {
        'model': AdjustmentOrder,
        'number': 'adjustment_no',
        'date': 'date',
        'detail_url': '/adjustment/{id}',
        'title': lambda item: item.adjustment_type or item.source_type or '',
        'search': ['adjustment_no', 'adjustment_type', 'source_type', 'remark'],
    },
    'check': {
        'model': InventoryCheck,
        'number': 'check_no',
        'date': 'date',
        'detail_url': '/check/{id}',
        'title': lambda item: item.remark or '',
        'search': ['check_no', 'remark'],
    },
    'bom': {
        'model': BOM,
        'number': 'bom_no',
        'date': 'created_at',
        'detail_url': '/bom/{id}',
        'title': lambda item: f'{item.product_code or ""} {item.product_name or ""}'.strip(),
        'search': ['bom_no', 'product_code', 'product_name', 'version', 'remark'],
    },
    'requisition': {
        'model': ProductionRequisition,
        'number': 'req_no',
        'date': 'date',
        'detail_url': '/requisition/{id}',
        'title': lambda item: item.production_order or item.purpose or '',
        'search': ['req_no', 'production_order', 'purpose', 'remark'],
    },
    'subcontract': {
        'model': SubcontractOrder,
        'number': 'order_no',
        'date': 'date',
        'detail_url': '/subcontract/{id}',
        'title': lambda item: _document_nav_related(item, 'supplier') or item.contact or '',
        'search': ['order_no', 'contact', 'phone', 'remark', lambda item: _document_nav_related(item, 'supplier')],
    },
    'subcontract_issue': {
        'model': SubcontractIssue,
        'number': 'issue_no',
        'date': 'date',
        'detail_url': '/subcontract_issue/{id}?full=1',
        'title': lambda item: _document_nav_related(item, 'supplier') or _document_nav_related(item, 'subcontract_order', 'order_no') or '',
        'search': ['issue_no', 'remark', lambda item: _document_nav_related(item, 'supplier'), lambda item: _document_nav_related(item, 'subcontract_order', 'order_no')],
    },
    'subcontract_receive': {
        'model': SubcontractReceive,
        'number': 'receive_no',
        'date': 'date',
        'detail_url': '/subcontract_receive/{id}?full=1',
        'title': lambda item: _document_nav_related(item, 'supplier') or _document_nav_related(item, 'subcontract_order', 'order_no') or '',
        'search': ['receive_no', 'remark', lambda item: _document_nav_related(item, 'supplier'), lambda item: _document_nav_related(item, 'subcontract_order', 'order_no')],
    },
    'sales': {
        'model': SalesOrder,
        'number': 'order_no',
        'date': 'date',
        'detail_url': '/sales/{id}',
        'title': lambda item: _document_nav_related(item, 'customer') or item.warehouse or item.project_no or '',
        'search': [
            'order_no', 'warehouse', 'project_no', 'currency', 'settlement_method', 'remark',
            lambda item: _document_nav_related(item, 'customer'),
            lambda item: _document_nav_related(item, 'salesperson', 'name'),
        ],
    },
}


def _serialize_document_nav_item(item, config):
    item_id = item.id
    number = str(_document_nav_value(item, config['number']) or '')
    item_date = _format_document_nav_date(_document_nav_value(item, config.get('date')))
    title = str(_document_nav_value(item, config.get('title')) or '')
    status = str(getattr(item, 'status', '') or '')
    detail_url = config.get('detail_url', '').format(id=item_id)
    return {
        'id': item_id,
        'no': number,
        'date': item_date,
        'title': title,
        'status': status,
        'url': detail_url,
    }


def _document_nav_matches(item, row, config, keyword):
    if not keyword:
        return True
    parts = [row.get('no'), row.get('date'), row.get('title'), row.get('status'), str(row.get('id'))]
    parts.extend(_document_status_terms(row.get('status')))
    for getter in config.get('search', []):
        parts.append(_document_nav_value(item, getter))
    parts.extend(_document_nav_material_terms(item))
    return keyword in ' '.join(str(part or '') for part in parts).lower()
