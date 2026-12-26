"""单物料库存台账，按业务日期分期，按带符号流水逐笔结存。"""
from datetime import date, datetime, time

from sqlalchemy.orm import joinedload

from db import db
from models import Material, OpeningStock, StockTransaction
from services.ledger_references import (
    REPORT_REFERENCE_LINKS, _ledger_contract_no_map, _ledger_document_date_map,
    _ledger_out_order_labels, _report_reference_info, ledger_reference_label,
)
from services.report_catalog import REFERENCE_TYPE_LABELS
from services.report_columns import _ledger_columns
from services.report_filters import _safe_float, _warehouse_scoped_txn_condition
from services.stock_primitives import ReportFilterError, _filter_txn_list_by_warehouse_scope


def _collect_ledger_rows(filters, *, row_limit):
    # BUG-2026-08-02-014：AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        return []
    query = StockTransaction.query.options(
        joinedload(StockTransaction.material),
        joinedload(StockTransaction.operator)
    )
    # BUG-2026-08-27-001/002/003：仓库口径统一走 _warehouse_scoped_txn_condition——
    # 多仓库 IN(仓库名/编码/库位名) 并放行空 location 流水，单仓库不过滤；
    # 空 location 流水随后按来源单据仓库归属过滤。
    # C-2026-08-27：condition 优先 warehouse_id 外键精确命中（B 治本），
    # 未回填行退回 location 兜底；wid 传给 Python 侧归属过滤。
    loc_names, warehouse_condition, wid = _warehouse_scoped_txn_condition(filters)
    if warehouse_condition is not None:
        query = query.filter(warehouse_condition)
    if filters.get('material_id'):
        query = query.filter(StockTransaction.material_id == filters['material_id'])
    elif filters.get('material_code'):
        query = query.join(StockTransaction.material).filter(Material.code == filters['material_code'])

    # 先取全历史以建立期初。显示上限只作用于按业务日期和实际归属筛出的期间明细。
    from decimal import Decimal
    from services.stock_report_flow import is_opening_transaction, stock_report_flow
    rows = []
    opening_balances = {}
    period_opening = {}
    material_map = {}
    start_date = filters.get('start_date')
    end_date = filters.get('end_date')
    last_id = 0
    batch_size = 500
    more = True
    while more:
        batch = query.filter(StockTransaction.id > last_id).order_by(StockTransaction.id).limit(batch_size).all()
        # 仅以 SQL 原始批次判定末页，来源归属和日期过滤可能筛空整批。
        more = len(batch) == batch_size
        if not batch:
            break
        last_id = batch[-1].id
        batch = _filter_txn_list_by_warehouse_scope(
            batch, loc_names, wid, verify_transfer_scope=set(loc_names) | {filters.get('warehouse'), filters.get('warehouse_code')},
            end_date=end_date)
        dates = _ledger_document_date_map(batch)
        period = []
        for transaction in batch:
            txn_date = dates.get(transaction.id) or (transaction.created_at or datetime.min).date()
            if not transaction.material or (end_date and txn_date > end_date):
                continue
            mid = transaction.material_id
            material_map[mid] = transaction.material
            if start_date and txn_date < start_date:
                opening_balances[mid] = opening_balances.get(mid, Decimal(0)) + Decimal(str(transaction.quantity))
            else:
                period.append((transaction, txn_date))
        if len(rows) + len(period) > row_limit:
            raise ReportFilterError('期间台账流水超过显示上限，请缩小业务日期范围')
        transactions = [t for t, day in period]
        contract_no_map = _ledger_contract_no_map(transactions)
        out_order_labels = _ledger_out_order_labels(transactions)
        documents = {}
        groups = {}
        for t in transactions:
            groups.setdefault(t.reference_type, set()).add(t.reference_id)
        for kind, ids in groups.items():
            config = REPORT_REFERENCE_LINKS.get(kind)
            if config:
                model = config['model']
                documents.update(((kind, doc.id), doc) for doc in model.query.filter(model.id.in_(ids)).all())
        opening_ids = groups.get('opening_stock', set())
        opening_lines = {line.id: line for line in OpeningStock.query.options(joinedload(OpeningStock.doc))
                         .filter(OpeningStock.id.in_(opening_ids)).all()} if opening_ids else {}
        for transaction, txn_date in period:
            material = transaction.material
            material_id = transaction.material_id
            if transaction.reference_type == 'material_initial':
                documents[('material_initial', material_id)] = material
            quantity = _safe_float(transaction.quantity)
            is_opening = is_opening_transaction(transaction)
            incoming, outgoing = stock_report_flow(transaction, original_document_known=transaction.id in dates)
            reference_no, reference_url = _report_reference_info(
                transaction.reference_type, transaction.reference_id,
                f"{transaction.reference_type or 'txn'}-{transaction.reference_id or transaction.id}",
                opening_lines=opening_lines, warehouse_id=wid, material_id=material_id,
                source_remark=transaction.remark, documents=documents)
            rows.append({
                'date': txn_date.isoformat() if txn_date else '',
                'reference_type': (ledger_reference_label(
                    transaction, documents, out_order_labels,
                    REFERENCE_TYPE_LABELS.get(transaction.reference_type, transaction.reference_type or '库存流水'))
                                   + ('（反提交冲销）' if (transaction.transaction_type or '').startswith('revert_')
                                      else ('（入库更正）' if transaction.transaction_type in ('adjust_in_item', 'delete_in_item', 'add_in_item') else ''))),
                'reference_no': reference_no,
                'reference_url': reference_url,
                # FEAT-2026-09-24-001：来源单据的合同编号；无合同单据（调拨/盘点/调整/
                # 委外/期初等）为空串，页面留空而非显示 "-"，避免与「未填」混淆。
                'contract_no': contract_no_map.get(transaction.id, ''),
                'opening_quantity': quantity if is_opening else 0.0,
                'in_quantity': float(incoming) if not is_opening else 0.0,
                'out_quantity': float(outgoing) if not is_opening else 0.0,
                'balance_quantity': 0,
                'material_id': material_id,
                'material_code': material.code or '',
                'material_name': material.name or '',
                'spec': material.spec or '',
                'quantity': _safe_float(transaction.quantity),
                'amount': _safe_float(transaction.quantity) * _safe_float(material.price),
                'operator': transaction.operator.username if transaction.operator else '',
                'location': transaction.location or '',
                'remark': transaction.remark or '',
                # WMS-AUDIT-2026-08-29 (1): 仅用于排序的临时字段，返回前移除
                '_ts': transaction.created_at or datetime.min,
                '_txn_id': transaction.id or 0,
            })
    rows.sort(key=lambda row: (row['date'], row['material_code'], row['_ts'], row['_txn_id']))
    balances = dict(opening_balances)
    period_in = {}
    period_out = {}
    for row in rows:
        mid = row['material_id']
        quantity = Decimal(str(row['quantity']))
        balances[mid] = balances.get(mid, Decimal(0)) + quantity
        row['balance_quantity'] = float(balances[mid])
        if row['opening_quantity']:
            period_opening[mid] = period_opening.get(mid, Decimal(0)) + quantity
        else:
            period_in[mid] = period_in.get(mid, Decimal(0)) + Decimal(str(row['in_quantity']))
            period_out[mid] = period_out.get(mid, Decimal(0)) + Decimal(str(row['out_quantity']))

    def _ledger_marker_row(mid, marker_date, ref_label, opening, in_qty, out_qty, balance, remark, ts, txn_id):
        material = material_map[mid]
        return {
            'date': marker_date.isoformat() if marker_date else '',
            'reference_type': ref_label,
            'reference_no': '',
            'reference_url': '',
            # FEAT-2026-09-24-001：期初/合计行是汇总标记、不对应任何单据，合同编号留空
            'contract_no': '',
            'opening_quantity': opening,
            'in_quantity': in_qty,
            'out_quantity': out_qty,
            'balance_quantity': balance,
            'material_id': mid,
            'material_code': material.code or '',
            'material_name': material.name or '',
            'spec': material.spec or '',
            'quantity': 0.0,
            'amount': 0.0,
            'operator': '',
            'location': '',
            'remark': remark,
            '_ts': ts,
            '_txn_id': txn_id,
        }

    opening_rows = []
    closing_rows = []
    for mid in material_map:
        opening = float(opening_balances.get(mid, 0))
        if start_date:
            opening_rows.append(_ledger_marker_row(
                mid, start_date, '期初结存', opening, 0.0, 0.0, opening,
                '截至开始日期的累计结存',
                datetime.combine(start_date, time.min), -2))
        closing_date = end_date or date.today()
        closing_rows.append(_ledger_marker_row(
            mid, closing_date, '本期合计', float(opening_balances.get(mid, 0) + period_opening.get(mid, 0)),
            float(period_in.get(mid, 0)),
            float(period_out.get(mid, 0)),
            float(balances.get(mid, 0)),
            '期初 + 本期入库 − 本期出库 = 期末结存（期初+本期入库−本期出库 与期末可能存在 ≤0.01 的舍入尾差，属显示口径，非账务错误）',
            datetime.combine(closing_date, time.max), -1))
    rows = opening_rows + rows + closing_rows
    for row in rows:
        row.pop('_ts', None)
        row.pop('_txn_id', None)
        if not filters.get('include_prices', True):
            row.pop('amount', None)  # 只移除行金额，台账 summary.amount 表示期末结存数量。
    return rows


def _build_ledger_report(filters, *, collect_rows):
    # 库存台账必须按单一物料查询，未指定物料时返回空数据并给出提示
    mid = filters.get('material_id')
    code = (filters.get('material_code') or '').strip()
    if not mid and not code:
        return _ledger_columns(), [], {'count': 0, 'quantity': 0, 'amount': 0}
    if mid:
        material = db.session.get(Material, mid)
        if material is None:
            raise ReportFilterError('所选物料不存在，请重新选择物料')
        if code and material.code != code:
            raise ReportFilterError('所选物料与编码不一致，请重新选择物料')
    rows = collect_rows(filters)
    closing = next((r for r in rows if r['reference_type'] == '本期合计'), {})
    summary = {
        'count': sum(r['reference_type'] not in ('期初结存', '本期合计') for r in rows),
        'quantity': round(closing.get('in_quantity', 0) + closing.get('out_quantity', 0), 4),
        'amount': closing.get('balance_quantity', 0),
    }
    return _ledger_columns(), rows, summary
