"""一次按流水取证。保持流水、凭证行、上游分摊三个不同的粒度。"""
from collections import defaultdict
from decimal import Decimal

from flask import has_request_context, url_for
from flask_login import current_user
from sqlalchemy import inspect, or_

from core.auth import get_bearer_user
from db import db
from models.inventory import StockTransactionTrace as Trace
from services.document_result_links import _related_marker, _result_marker
from services.purchase_order_access import can_read_purchase_order


_EVENTS = {'post': '过账', 'repost': '重办', 'correction': '更正', 'reversal': '冲回'}
_LINKS = {
    'in_order': ('InOrder', 'in_order_detail'), 'out_order': ('OutOrder', 'out_order_detail'),
    'opening_stock': ('OpeningStockDoc', 'opening_stock_doc_detail'),
    'purchase_order': ('PurchaseOrder', 'purchase_order_detail'),
    'purchase_request': ('PurchaseRequest', 'purchase_request_detail'),
    'sales_order': ('SalesOrder', 'sales_order_detail'), 'work_order': ('WorkOrder', 'work_order_detail'),
    'requisition': ('ProductionRequisition', 'requisition_detail'),
    'subcontract': ('SubcontractOrder', 'subcontract_detail'),
    'subcontract_issue': ('SubcontractIssue', 'subcontract_issue_detail_fragment'),
    'subcontract_receive': ('SubcontractReceive', 'subcontract_receive_detail_fragment'),
    'transfer': ('TransferOrder', 'transfer_detail'), 'check': ('InventoryCheck', 'check_detail'),
    'adjustment': ('AdjustmentOrder', 'adjustment_detail'), 'after_sale_out_order': ('AfterSaleOutOrder', 'after_sale_out_detail')
}


def _available():
    # 仅检查当前连接，不能跨库缓存升级状态，更不能在报表读取时建表。
    return inspect(db.session.connection()).has_table(Trace.__tablename__)


def _traces(transactions):
    ids = {t.id for t in transactions if t.id}
    parts, related = defaultdict(list), defaultdict(set)
    if ids and _available():
        for row in Trace.query.filter(or_(Trace.transaction_id.in_(ids),
                                         Trace.original_transaction_id.in_(ids))).order_by(Trace.id):
            if row.transaction_id in ids:
                parts[row.transaction_id].append(row)
            if row.original_transaction_id in ids:
                related[row.original_transaction_id].add(row.transaction_id)
    return parts, related


def _actor():
    if not has_request_context():
        return None
    return current_user if current_user.is_authenticated else get_bearer_user()


def _sources(part, actor):
    result = []
    for data in part.sources or ():
        kind = data.get('type')
        if kind == 'purchase_order' and not can_read_purchase_order(actor):
            continue
        if kind in ('work_order', 'project_bom_revision', 'bom') and getattr(actor, 'role', None) not in (
                'admin', 'warehouse', 'production', 'finance', 'sales'):
            continue
        source = {key: data.get(key) for key in ('type', 'no', 'id', 'line_id', 'quantity') if key in data}
        # 用快照身份生成受保护链接。原单已删除、重新编号或主键复用时目标页面拒绝旧链接。
        if kind in _LINKS and data.get('created_at') and data.get('id') and data.get('no') and actor:
            name, endpoint = _LINKS[kind]
            token = _result_marker([name, data['id'], data['no'], data['created_at']])
            source['url'] = url_for(endpoint, id=data['id'], from_result=token)
        result.append(source)
    return result


def _unique(values):
    return ' / '.join(dict.fromkeys(value for value in values if value))


def _render(parts, actor, related=()):
    lines, descriptions, reasons, links = [], [], [], set()
    for part in parts:
        sources = _sources(part, actor)
        if sources and sources[0].get('url'):
            links.add(sources[0]['url'])
        lines.append(dict(transaction_id=part.transaction_id, line_id=part.line_id, event=part.event,
                          quantity=part.quantity, contract_no=part.contract_no or '',
                          project_name=part.project_name or '', sources=sources,
                          original_transaction_id=part.original_transaction_id))
        text = f"流水#{part.transaction_id} {_EVENTS.get(part.event, part.event)}"
        if part.line_id:
            text += f' 行#{part.line_id}'
        text += f' {Decimal(str(part.quantity)):+f}'
        if getattr(part, 'packing', None):
            info = part.packing
            text += f" {info['base']} · 原行 {info['quantity']:g} {info['unit']}（{info['label']}）"
        if len(parts) > 1:
            text += ' ' + ' '.join(filter(None, (part.contract_no, part.project_name)))
        if part.original_transaction_id:
            text += f' 对应原流水#{part.original_transaction_id}'
        for src in sources:
            if src.get('no'):
                label = {'project_bom_revision': '总表版本', 'work_order': '工单', 'bom': '产品BOM',
                         'purchase_order': '采购', 'purchase_request': '请购'}.get(src['type'], '')
                text += ' ← ' + label + str(src['no'])
                if src.get('line_id'):
                    text += f" 行#{src['line_id']}"
                if src.get('quantity') is not None:
                    text += f" ×{src['quantity']}"
        if part.reason:
            reasons.append(part.reason)
        descriptions.append(text)
    note = ' ｜ '.join(descriptions)
    if related:
        note += ' · 后续流水 ' + '、'.join(f'#{i}' for i in sorted(related))
    if reasons:
        note += ' · 来源待核（' + _unique(reasons) + '）'
    return dict(trace_status='来源待核' if reasons else '直接关联', trace_lines=lines, trace_text=note,
                related_transaction_ids=sorted(related), trace_link=next(iter(links)) if len(links) == 1 else '',
                contract_no=_unique(p.contract_no for p in parts), project_name=_unique(p.project_name for p in parts))


def _identity(part, doc, url):
    if (doc is None or not part.document_created_at or doc.id != part.document_id or
            getattr(doc, 'created_at', None) != part.document_created_at or getattr(doc, 'status', '') == 'deleted'):
        return ''
    from services.stock_trace_sources import _number
    if _number(part.document_type, doc) != part.document_no:
        return ''
    if part.document_type in _LINKS and has_request_context():
        return url_for(_LINKS[part.document_type][1], id=doc.id, from_result=_related_marker(doc))
    return url


def _ledger_view(transactions, documents, terms, inferred, parts, related):
    actor = _actor()
    result = {}
    for txn in transactions:
        entries = parts.get(txn.id)
        if entries:
            data = _render(entries, actor, related[txn.id])
            first = entries[0]
            if txn.reference_type != 'material_initial':
                data['reference_no'] = first.document_no or ''
            doc = documents.get((txn.reference_type, txn.reference_id))
            if txn.reference_type == 'opening_stock':
                doc = doc.doc if doc and doc.material_id == txn.material_id else None
            data['reference_url'] = _identity(first, doc, '')
            if first.business_type and txn.reference_type in ('in_order', 'out_order'):
                data['trace_business_type'] = first.business_type
        else:
            number, project = terms.get(txn.id, ('', ''))
            line = inferred.get(txn.id)
            if line is not None:
                status, note = '历史推定', f'历史推定 · 原单行#{line}'
            else:
                reason = ('历史同料行或更正、冲回缺少唯一依据' if txn.reference_type in ('in_order', 'out_order')
                          else '历史记录无过账行凭据')
                status, note = '来源待核', f'来源待核（{reason}）'
            data = dict(contract_no=number, project_name=project,
                        trace_text=f'流水#{txn.id} {note}', trace_status=status,
                        trace_lines=[], related_transaction_ids=sorted(related[txn.id]))
        result[txn.id] = dict(transaction_id=txn.id, **data)
    return result


def _detail_rows(kind, items, make_row):
    """按凭证原行反查，不将历史反提和重办累加到当前单据数量。"""
    mapping = defaultdict(list)
    hidden = defaultdict(set)
    actor = _actor()
    ids = {it.id for it in items}
    if ids and _available():
        query = Trace.query.filter(Trace.document_type == kind, Trace.line_id.in_(ids),
                                   Trace.document_id.in_({getattr(it, kind + '_id') for it in items}))
        for part in query.order_by(Trace.id):
            key = part.document_id, part.document_no, part.document_created_at, part.line_id
            mapping[key].append(part)
            if not can_read_purchase_order(actor):
                for source in part.sources or ():
                    if source.get('type') == 'purchase_order' and source.get('no'):
                        hidden[part.document_id].add(source['no'])
    rows = []
    for item in items:
        row = make_row(item)
        if row is None:
            continue
        doc = getattr(item, kind)
        parts = mapping.get((doc.id, doc.order_no, doc.created_at, item.id))
        if parts and doc.created_at:
            data = _render(parts, actor)
            # 重新办理后，当前单据只取最后一轮的合同工程，旧轮凭据仍可查。
            row.update(data, contract_no=parts[-1].contract_no or '', project_name=parts[-1].project_name or '',
                       order_url=_identity(parts[-1], doc, row['order_url']))
        else:
            row['trace_text'] = ('来源待核（历史无唯一行凭据）' if doc.status == 'completed' else '尚未过账')
        if not can_read_purchase_order(actor):
            # 选单生成的表头备注可能列出其他页的多个采购单号。
            if row['remark'].startswith(('由采购单', '由采购订单')):
                row['remark'] = '采购来源受限'
            for number in hidden[doc.id]:
                for field in ('remark', 'item_remark'):
                    row[field] = row.get(field, '').replace(number, '采购来源受限')
        rows.append(row)
    return rows


def _mobile_trace(row):
    return {k: row[k] for k in ('contract_no', 'project_name', 'transaction_id', 'trace_status', 'trace_link',
                                 'trace_lines', 'trace_text', 'related_transaction_ids', 'reference_url') if k in row}
