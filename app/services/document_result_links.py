"""绑定办理结果的目标单据，在读取时核对同一份对象，再交给原页面。"""

import hashlib
import json
from urllib.parse import parse_qsl, urlencode, urlsplit

from flask import Response, abort, jsonify, request, url_for


_LINK_FIELDS = ('redirect_url', 'detail_url', 'edit_url', 'url')
_CHILD_FIELDS = ('work_orders', 'child_work_orders', 'created')
_NUMBER_FIELDS = {
    'WorkOrder': 'work_order_no', 'ProductionRequisition': 'req_no', 'OpeningStockDoc': 'doc_no',
    'PurchaseRequest': 'request_no', 'SubcontractIssue': 'issue_no',
    'SubcontractReceive': 'receive_no',
    'TransferOrder': 'transfer_no', 'InventoryCheck': 'check_no', 'AdjustmentOrder': 'adjustment_no',
}


def _result_marker(identity):
    """只比对创建身份。状态、数量和编辑时间均可正常变化。"""
    return hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()


def _bind_result_links(endpoint, payload, targets):
    """在原事务内绑定链接。已验证的旧回执重放时只更新返回副本。"""
    action = endpoint.partition(':')[2]
    if (not endpoint.startswith('web:') or targets is None or
            action in ('copy_in_order_to_out', 'sales_quote_action', 'save_sales_quote')):
        return

    if action == 'create_requisition_from_bom' and targets and not payload.get('redirect_url'):
        # 旧回执只存编号。仅在调用方确认其与保存的身份完全相符后生成地址。
        payload['redirect_url'] = url_for('requisition_detail', id=targets[0][1])

    rows = [(0, payload)]
    for field in _CHILD_FIELDS:
        children = payload.get(field)
        if isinstance(children, list):
            rows.extend((i, row) for i, row in enumerate(children) if isinstance(row, dict))

    for index, row in rows:
        for field in _LINK_FIELDS:
            url = row.get(field)
            if not url:
                continue
            if field == 'redirect_url' and action == 'create_work_order_from_sales' and len(row.get('work_orders') or []) > 1:
                continue  # 多张工单返回列表
            target = targets[index] if index < len(targets) else None
            marker = _result_marker(target) if target else 'unverified'
            parts = urlsplit(url)
            args = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != 'from_result']
            args.append(('from_result', marker))
            row[field] = parts._replace(query=urlencode(args)).geturl()


def _stale_result():
    message = '原单据已删除或关联已变化，请从来源单核对下推记录。未办理任何单据。'
    if request.headers.get('X-WMS-Sheet'):
        response = jsonify(status='error', msg=message)
    else:
        response = Response(message, content_type='text/plain; charset=utf-8')
    response.status_code = 409
    response.cache_control.no_store = True
    abort(response)


def _document_marker(doc):
    if not doc.created_at:
        return None
    model = type(doc).__name__
    number = getattr(doc, _NUMBER_FIELDS.get(model, 'order_no'))
    return _result_marker([model, doc.id, number, doc.created_at.isoformat()])


def _related_marker(doc):
    """已完成单也可能反提交后删除，关联入口始终标明原单身份。"""
    return _document_marker(doc) or 'unverified'


def _read_result(query, doc_id=None):
    """普通列表仍走原查询。对结果链接，实际读取的对象必须与当时创建的一致。"""
    refs = request.args.getlist('from_result')
    if not refs:
        return query.get_or_404(doc_id) if doc_id is not None else query.first_or_404()
    doc = query.get(doc_id) if doc_id is not None else query.first()
    if doc is not None and refs == [_document_marker(doc)]:
        return doc
    _stale_result()
