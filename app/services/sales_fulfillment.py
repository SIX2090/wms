"""Sales fulfillment queries and changes against the original document lines."""
from services.sales_report_analytics import sales_quantity
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from db import db
from models import (AfterSaleOutOrder, AfterSaleOutOrderItem, DocumentPushLine, InOrder,
                    InOrderItem, Material, OutOrder, OutOrderItem, SalesOrder, SalesOrderItem, WorkOrder)
from services.query_batches import iter_id_batches
from services.sales_returns import RETURN_KIND
from services.warehouse_identity import warehouse_aliases, warehouse_id_or_legacy_text
from utils import STOCK_COMPARE_EPSILON, round_money_product, round_to_2_decimals


def sales_delivery_identity(item, order):
    """Keep the delivery line snapshot first. Never borrow another contract's project."""
    if order.business_type != '销售出库':
        return {'contract_no': item.contract_no or order.contract_no or '',
                'project_name': item.project_name or order.project_name or ''}
    src = getattr(item, 'source_sales_order_item', None)
    number = project = ''
    for row in (item, src, getattr(src, 'sales_order', None), order):
        if row is None:
            continue
        contract = getattr(row, 'contract', None)
        key = getattr(row, 'contract_no', None) or getattr(contract, 'contract_no', None)
        if not key:
            continue
        number = number or key
        if number == key:
            project = (getattr(row, 'project_name', None)
                       or (contract and contract.contract_no == key and contract.project_name)
                       or getattr(row, 'project_no', None))
            if project:
                break
    return {'contract_no': number, 'project_name': (project if number else getattr(order, 'project_name', None)) or ''}


def _shipment_lines(order_query):
    return (OutOrderItem.query.join(OutOrder).join(
        SalesOrderItem, SalesOrderItem.id == OutOrderItem.source_sales_order_item_id
    ).filter(OutOrder.business_type == '销售出库', OutOrder.status.in_(('pending', 'completed')),
             SalesOrderItem.material_id == OutOrderItem.material_id,
             SalesOrderItem.sales_order_id.in_(order_query)))


def _order_shipments(order):
    """Use line identity first, and identify older header-only documents for review."""
    rows = (OutOrderItem.query.join(OutOrder).options(joinedload(OutOrderItem.out_order))
            .filter(OutOrder.business_type == '销售出库', OutOrder.status.in_(('pending', 'completed')),
                    or_(OutOrderItem.source_sales_order_item_id.in_([item.id for item in order.items]),
                        OutOrder.source_sales_order_id == order.id,
                        OutOrder.purpose == f'来源销售订单 {order.order_no}')).all())
    by_line = defaultdict(list)
    missing = defaultdict(list)
    own_ids = {item.id for item in order.items}
    for row in rows:
        if row.source_sales_order_item_id in own_ids:
            by_line[row.source_sales_order_item_id].append(row)
        elif not row.source_sales_order_item_id:
            missing[row.material_id].append(row.out_order.order_no)
    return by_line, missing


def _line_delivery(raw, order_date):
    from services.import_headers import parse_import_date
    try:
        due = parse_import_date(raw)
    except ValueError as exc:
        raise ValueError('行交期格式不正确，请使用 YYYY-MM-DD') from exc
    if due and order_date and due < order_date:
        raise ValueError('行交期不能早于订单日期')
    return due


def _amendment_snapshot(order):
    return {
        'delivery_date': order.delivery_date,
        'status': order.status,
        'shipment_status': order.shipment_status,
        'total_amount': order.total_amount,
        'items': [{
            'id': line.id, 'material_id': line.material_id, 'quantity': line.quantity,
            'shipped_quantity': line.shipped_quantity, 'price': line.price, 'delivery_date': line.delivery_date,
            'contract_no': line.contract_no or order.contract_no, 'amount': line.amount,
            'untaxed_amount': line.untaxed_amount, 'tax_amount': line.tax_amount,
        } for line in sorted(order.items, key=lambda item: item.id)],
    }


def _amount_value(line, field):
    value = getattr(line, field)
    if field == 'tax_included_amount' and not value and line.amount is not None:
        value = line.amount
    return Decimal(str(value or 0))


def sales_production_dependencies(order):
    """Sales callers already hold the current sales order write lock."""
    from services.work_order_service import sales_work_reservations

    ids = [line.id for line in order.items]
    jobs = WorkOrder.query.filter(or_(
        WorkOrder.source_sales_order_id == order.id,
        WorkOrder.source_sales_order_item_id.in_(ids),
    )).all()
    return jobs, sales_work_reservations(order.items, jobs)


def amend_confirmed_sale(order, delivery_date, requested, price_enabled, *, line_dates=None):
    """Amend in the caller's locked transaction and return the audit snapshots."""

    if order.status != 'confirmed' or order.shipment_status in ('shipped', 'closed'):
        raise ValueError('只可变更仍有待发货的已确认销售订单')
    if not order.items:
        raise ValueError('销售订单没有明细，请先核对原单')
    by_line, missing = _order_shipments(order)
    original = _amendment_snapshot(order)
    lines = {item.id: item for item in order.items}
    line_dates = line_dates or {}
    if set(requested) - lines.keys() or set(line_dates) - requested.keys():
        raise ValueError('销售订单明细已变化，请刷新后核对')
    if delivery_date != order.delivery_date and delivery_date and order.date and delivery_date < order.date:
        raise ValueError('交付日期不能早于销售订单日期')
    jobs, reserved = sales_production_dependencies(order)
    planned = []
    for line_id, (quantity, price) in requested.items():
        line = lines[line_id]
        from services.device_quantities import check_device_quantity
        check_device_quantity(line.material, quantity)
        if quantity != line.quantity:
            quantity = round_to_2_decimals(quantity)
            if quantity <= 0:
                raise ValueError('变更数量四舍五入到两位后必须大于零')
        if price is not None and price != line.price:
            price = round_to_2_decimals(price)
        change_price = price is not None and price != float(line.price or 0)
        if change_price and not price_enabled:
            raise ValueError('当前未启用销售价格变更')
        due = _line_delivery(line_dates[line_id], order.date) if line_id in line_dates else line.delivery_date
        if quantity == line.quantity and not change_price and due == line.delivery_date:
            continue
        work_qty = reserved.get(line_id, 0)
        if any(job.source_sales_order_item_id not in lines for job in jobs):
            raise ValueError('关联工单缺少可靠的销售来源行，请先核对')
        if work_qty > STOCK_COMPARE_EPSILON and quantity + STOCK_COMPARE_EPSILON < (line.shipped_quantity or 0) + work_qty:
            raise ValueError(f'明细 #{line_id} 尚有工单占用 {work_qty:g}，不能减至 {quantity:g}')
        if change_price and line.shipped_quantity and work_qty > STOCK_COMPARE_EPSILON:
            raise ValueError(f'明细 #{line_id} 已部分发货且仍有工单占用，不能拆行改价')
        if missing[line.material_id]:
            raise ValueError(f'历史出库明细缺少来源行，请核对单据 {"、".join(sorted(set(missing[line.material_id])))}')
        related = by_line[line_id]
        if any(row.material_id != line.material_id for row in related):
            raise ValueError(f'明细 #{line_id} 的原出库物料不一致，请先核对')
        shipped = sales_quantity(sum(row.quantity for row in related if row.out_order.status == 'completed'))
        if abs(shipped - (line.shipped_quantity or 0)) > STOCK_COMPARE_EPSILON:
            raise ValueError(f'明细 #{line_id} 的实发量与原出库不一致，请先核对')
        if shipped - quantity > STOCK_COMPARE_EPSILON:
            raise ValueError(f'明细 #{line_id} 已实发 {shipped:g}，新数量不能低于已实发量')
        drafts = defaultdict(float)
        for row in related:
            if row.out_order.status == 'pending':
                drafts[row.out_order.order_no] += row.quantity
        held = sales_quantity(sum(drafts.values()))
        if drafts and (change_price or shipped + held - quantity > STOCK_COMPARE_EPSILON):
            documents = '、'.join(f'{number}（{qty:g}）' for number, qty in sorted(drafts.items()))
            raise ValueError(f'明细 #{line_id} 的出库草稿占用 {held:g}，请先处理 {documents}')
        if change_price and quantity - shipped <= STOCK_COMPARE_EPSILON:
            raise ValueError(f'明细 #{line_id} 没有可改价的未发数量')
        if quantity <= STOCK_COMPARE_EPSILON and not shipped:
            raise ValueError(f'明细 #{line_id} 变更后的数量必须大于零')
        if due != line.delivery_date and shipped >= quantity:
            raise ValueError(f'明细 #{line_id} 已无待发量，不能变更行交期')
        planned.append((line, quantity, price if change_price else None, shipped, due))
    if not planned and delivery_date == order.delivery_date:
        raise ValueError('交付日期、数量及单价均无变更')

    order.delivery_date = delivery_date
    totals = {'total_amount': 'tax_included_amount', 'untaxed_amount': 'untaxed_amount', 'tax_amount': 'tax_amount'}
    for line, quantity, price, shipped, due in planned:
        previous = {field: _amount_value(line, field) for field in totals.values()}
        updated = [line]
        if price is not None and shipped:
            future = SalesOrderItem(
                sales_order=order, material_id=line.material_id, delivery_date=due,
                quantity=sales_quantity(quantity - shipped), shipped_quantity=0, price=price,
                tax_rate=line.tax_rate, batch_no=line.batch_no, serial_no=line.serial_no,
                remark=line.remark, contract_id=line.contract_id, contract_no=line.contract_no,
                project_name=line.project_name,
            )
            db.session.add(future)
            updated.append(future)
            line.quantity = shipped
        else:
            line.delivery_date = due
            if line.quantity == quantity and price is None:
                continue
            line.quantity = quantity
            if price is not None:
                line.price = price
        for item in updated:
            for key, value in _sales_edit_financial_values(item.quantity, item.price, item.tax_rate).items():
                setattr(item, key, value)
        for header, field in totals.items():
            current = getattr(order, header)
            if current is not None:
                setattr(order, header, Decimal(str(current)) - previous[field]
                        + sum(_amount_value(item, field) for item in updated))
    if planned:
        recalculate_sales_order(order, recalculate_amounts=False)
    return original, _amendment_snapshot(order)


def sales_dispatch_snapshot(warehouse, *, stock=None, material_ids=None, line_dispatch=None):
    """按草稿和交期返回本仓现存、各单可用量和该单之前的占用需求。

    传入 material_ids 时仅扫描相关物料的分仓库存与需求，避免选单页触发整仓历史流水全表扫描。
    如传入 line_dispatch，按原销售明细 ID 写入（含本行草稿的分配量、截至本行的累计需求）。
    订单与物料共享的下推上限仍通过第二个返回值提供，不能用作每行的默认数量。
    """
    scoped_ids = sorted({int(mid) for mid in material_ids if mid is not None}) if material_ids is not None else None
    if stock is None:
        from services.stock_primitives import (
            get_warehouse_stock_quantities, get_warehouse_stock_quantities_for_materials,
        )
        if scoped_ids is not None:
            stock = get_warehouse_stock_quantities_for_materials(warehouse, material_ids=scoped_ids)
        else:
            stock = get_warehouse_stock_quantities(warehouse)
    remaining = SalesOrderItem.quantity - db.func.coalesce(SalesOrderItem.shipped_quantity, 0)
    due = db.func.coalesce(SalesOrderItem.delivery_date, SalesOrder.delivery_date)
    demands_q = (db.session.query(SalesOrder.id, SalesOrderItem.material_id, SalesOrderItem.id, remaining)
                 .join(SalesOrderItem).filter(SalesOrder.status == 'confirmed',
                      SalesOrder.shipment_status.in_(('pending', 'partial')), remaining > 0,
                      warehouse_id_or_legacy_text(SalesOrder, warehouse)))
    # 分配按物料独立计算。同一物料的所有订单和待办必须在同一批内，保留交期顺序。
    def material_rows(query):
        if scoped_ids is None:
            return query.all()
        return [row for ids in iter_id_batches(scoped_ids)
                for row in query.filter(SalesOrderItem.material_id.in_(ids)).all()]

    demands = material_rows(demands_q.order_by(due.asc().nullslast(), SalesOrder.id, SalesOrderItem.id))
    pending_q = (db.session.query(SalesOrderItem.id, db.func.sum(OutOrderItem.quantity))
                 .select_from(OutOrderItem).join(OutOrder, OutOrder.id == OutOrderItem.out_order_id)
                 .join(SalesOrderItem, SalesOrderItem.id == OutOrderItem.source_sales_order_item_id)
                 .filter(OutOrder.status == 'pending', OutOrder.business_type == '销售出库',
                         OutOrder.warehouse.in_(warehouse_aliases(warehouse)),
                         OutOrderItem.material_id == SalesOrderItem.material_id))
    pending = dict(material_rows(pending_q.group_by(SalesOrderItem.id)))
    held = {lid: min(qty, max(0, pending.get(lid, 0))) for _, _, lid, qty in demands}
    reserved, own = defaultdict(float), defaultdict(float)
    covered = {}
    for oid, mid, lid, _ in demands:
        if line_dispatch is not None:
            # 草稿先占。历史草稿总量超过现存时，同一份实物也只能分给一行。
            covered[lid] = min(held[lid], max(0, stock.get(mid, 0) - reserved[mid]))
        reserved[mid] += held[lid]
        own[oid, mid] += held[lid]
    available, ahead = {}, {}
    # 按来源行分配，再还原原有的（订单、物料）接口。较晚行不能抢占中间交期。
    allocated = defaultdict(float)
    for oid, mid, lid, qty in demands:
        key = oid, mid
        ahead.setdefault(key, sales_quantity(reserved[mid] - own[key]))
        free = max(0, stock.get(mid, 0) - reserved[mid])
        available[key] = sales_quantity(min(max(0, stock.get(mid, 0)), own[key] + allocated[key] + free))
        unheld = max(0, qty - held[lid])
        granted = min(free, unheld)
        allocated[key] += granted
        reserved[mid] += unheld
        if line_dispatch is not None:
            line_dispatch[lid] = sales_quantity(covered[lid] + granted), sales_quantity(reserved[mid])
    return stock, available, ahead


def sales_warehouse_availability(warehouse, material_ids, *, order=None, stock=None, committed=None, dispatch=None):
    """Compute per-material quantities in the chosen warehouse, with an optional own order."""
    from services.stock_primitives import get_committed_quantities, get_warehouse_stock_quantities

    if stock is None:
        stock = get_warehouse_stock_quantities(warehouse)
    if committed is None:
        committed = get_committed_quantities(warehouse.id)
    active = (order is not None and order.status == 'confirmed' and order.shipment_status in ('pending', 'partial')
            and (order.warehouse_id == warehouse.id or
                 (not order.warehouse_id and (order.warehouse or '').strip() in warehouse_aliases(warehouse))))
    if active and dispatch is None:
        _, dispatch, _ = sales_dispatch_snapshot(warehouse, stock=stock)
    result = {}
    for material_id in material_ids:
        physical = sales_quantity(stock.get(material_id, 0))
        available = (dispatch[(order.id, material_id)] if active and (order.id, material_id) in dispatch
                     else sales_quantity(physical - committed.get(material_id, 0)))
        result[material_id] = {
            'physical': physical,
            'other_committed': max(0, sales_quantity(physical - available)),
            'available': available,
        }
    return result


def contract_fulfillment_rows(query, warehouse, *, contract='', project='', material='', unresolved=False):
    """Return line-level fulfillment. The warehouse filter applies to the source order."""
    order_ids = query.with_entities(SalesOrder.id).order_by(None)
    lines = (SalesOrderItem.query.filter(SalesOrderItem.sales_order_id.in_(order_ids)).options(
        joinedload(SalesOrderItem.sales_order).joinedload(SalesOrder.customer),
        joinedload(SalesOrderItem.sales_order).joinedload(SalesOrder.contract),
        joinedload(SalesOrderItem.contract),
        joinedload(SalesOrderItem.material).joinedload(Material.unit),
    ).order_by(SalesOrderItem.sales_order_id.desc(), SalesOrderItem.id).all())
    totals = defaultdict(lambda: defaultdict(float))
    references = defaultdict(lambda: defaultdict(set))
    for row in _shipment_lines(order_ids).options(joinedload(OutOrderItem.out_order)):
        key = 'shipped' if row.out_order.status == 'completed' else 'held'
        totals[row.source_sales_order_item_id][key] += row.quantity
        if key == 'shipped':
            totals[row.source_sales_order_item_id]['shipped_amount'] += row.amount or 0
        references[row.source_sales_order_item_id][key].add(
            (row.out_order.id, row.out_order.order_no, row.out_order.warehouse))

    return_rows = (InOrderItem.query.join(InOrder).options(joinedload(InOrderItem.in_order))
                   .join(SalesOrderItem, SalesOrderItem.id == InOrderItem.source_sales_order_item_id)
                   .filter(InOrder.business_type.in_(('销售退货入库', '销售退货')), InOrder.status == 'completed',
                           SalesOrderItem.sales_order_id.in_(order_ids)).all())
    from services.reconciliation_reports import sales_statement_currency
    from services.sales_returns import statement_return_links, statement_return_source

    links_by_item = statement_return_links(return_rows)
    return_ids = {}
    for row in return_rows:
        _, _, _, reason = statement_return_source(row, links_by_item.get((row.in_order_id, row.id), ()))
        if reason:
            references[row.source_sales_order_item_id]['unlinked_return'].add(
                (row.in_order_id, row.in_order.order_no, row.in_order.warehouse))
            continue
        return_ids[row.id] = row.source_sales_order_item_id
        totals[row.source_sales_order_item_id]['returned'] += row.quantity
        totals[row.source_sales_order_item_id]['returned_amount'] += row.amount or 0
        references[row.source_sales_order_item_id]['returned'].add(
            (row.in_order.id, row.in_order.order_no, row.in_order.warehouse))
    if return_ids:
        replacements = (db.session.query(DocumentPushLine.source_item_id, DocumentPushLine.pushed_quantity,
                                         AfterSaleOutOrderItem.id, AfterSaleOutOrder)
            .select_from(DocumentPushLine)
            .join(InOrderItem, InOrderItem.id == DocumentPushLine.source_item_id)
            .join(InOrder, db.and_(InOrder.id == InOrderItem.in_order_id,
                                  InOrder.id == DocumentPushLine.source_document_id,
                                  InOrder.order_no == DocumentPushLine.source_document_no))
            .join(AfterSaleOutOrder, db.and_(AfterSaleOutOrder.id == DocumentPushLine.target_document_id,
                                           AfterSaleOutOrder.order_no == DocumentPushLine.target_document_no))
            .join(AfterSaleOutOrderItem, db.and_(AfterSaleOutOrderItem.id == DocumentPushLine.target_item_id,
                  AfterSaleOutOrderItem.after_sale_out_order_id == AfterSaleOutOrder.id))
            .join(SalesOrderItem, SalesOrderItem.id == InOrderItem.source_sales_order_item_id)
            .filter(DocumentPushLine.source_document_type == RETURN_KIND,
                    DocumentPushLine.target_document_type == 'after_sale_out',
                    DocumentPushLine.status == 'active', AfterSaleOutOrder.status == 'completed',
                    InOrder.business_type == '销售退货入库', InOrder.status == 'completed',
                    DocumentPushLine.source_item_id.in_(return_ids)).distinct())
        for source_id, quantity, _, document in replacements:
            line_id = return_ids[source_id]
            totals[line_id]['replacement'] += quantity
            references[line_id]['replacement'].add((document.id, document.order_no, document.warehouse))

    legacy_refs = defaultdict(set)
    for model, row_model, parent_id, source_id, kind, types in (
        (OutOrder, OutOrderItem, OutOrderItem.out_order_id, OutOrderItem.source_sales_order_item_id,
         'unlinked_out', ('销售出库',)),
        (InOrder, InOrderItem, InOrderItem.in_order_id, InOrderItem.source_sales_order_item_id,
         'unlinked_return', ('销售退货入库', '销售退货')),
    ):
        documents = (db.session.query(model.id, model.source_sales_order_id, model.order_no, model.warehouse,
                                      row_model.material_id).join(row_model, parent_id == model.id)
                     .filter(model.source_sales_order_id.in_(order_ids), model.business_type.in_(types),
                             model.status.in_(('pending', 'completed')), source_id.is_(None)).distinct())
        for identity, order_id, number, actual_warehouse, material_id in documents:
            legacy_refs[order_id, material_id, kind].add((identity, number, actual_warehouse))

    from services.document_contracts import line_terms
    rows = []
    for line in lines:
        order = line.sales_order
        cid, number, name = line_terms(line, order)
        anchor = line.contract if line.contract_id else order.contract
        item = line.material
        item_text = f'{item.code} {item.name}' if item else ''
        if contract.casefold() not in number.casefold() or project.casefold() not in name.casefold():
            continue
        if material.casefold() not in item_text.casefold():
            continue
        amounts = {key: (round_to_2_decimals if key.endswith('_amount') else sales_quantity)(totals[line.id][key])
                   for key in ('shipped', 'held', 'returned', 'replacement', 'shipped_amount', 'returned_amount')}
        pending = max(0, sales_quantity(line.quantity - amounts['shipped']))
        closed = order.shipment_status == 'closed'
        currency = sales_statement_currency(order.currency)
        review = [] if currency else ['币别待核']
        if not number or (cid and (not anchor or number != anchor.contract_no or name != anchor.project_name)):
            review.append('合同归属待核')
        if abs(amounts['shipped'] - (line.shipped_quantity or 0)) > STOCK_COMPARE_EPSILON:
            review.append('实发回写与来源出库差异')
        if amounts['returned'] > amounts['shipped']:
            review.append('实退超过已关联实发，请核对历史来源')
        for kind in ('unlinked_out', 'unlinked_return'):
            missing = legacy_refs.get((order.id, line.material_id, kind))
            if missing:
                references[line.id][kind].update(missing)
        if references[line.id].keys() & {'unlinked_out', 'unlinked_return'}:
            review.append('关联单据缺少来源行，数量待核')
        if unresolved and not review:
            continue
        rows.append({
            'order_id': order.id, 'line_id': line.id, 'order_no': order.order_no, 'date': order.date,
            'delivery_date': line.delivery_date or order.delivery_date, 'warehouse': warehouse.name, 'contract': number,
            'project': name, 'customer': order.customer.name if order.customer else '',
            'customer_id': order.customer_id, 'material': item_text,
            'unit': item.unit.name if item and item.unit else '',
            'unit_id': item.unit_id if item else None,
            'currency': currency, 'ordered': line.quantity,
            'ordered_amount': float(line.tax_included_amount if line.tax_included_amount is not None else (line.amount or 0)),
            **amounts,
            'net': sales_quantity(amounts['shipped'] - amounts['returned']),
            'pending': 0 if closed else pending, 'closed_balance': pending if closed else 0,
            'review': '；'.join(review), 'references': references[line.id],
        })
    return rows


def recalculate_sales_order(order, *, recalculate_amounts=True):
    """重新计算销售订单的金额、税额和发货状态。

    - price 视为含税单价；tax_included_amount = quantity * price
    - untaxed_price = price / (1 + tax_rate)；untaxed_amount = tax_included_amount / (1 + tax_rate)
    - tax_amount = tax_included_amount - untaxed_amount
    - amount 字段保留为含税金额，兼容旧逻辑
    - 仅刷新发货进度时保留已存单头、明细金额和税额（包括 0），仅补算 None
    - 既存单头/明细差异不自动更正；发货金额沿用数量乘单价，未发金额基于保留的单头
    """
    from sqlalchemy import inspect
    state = inspect(order, raiseerr=False)
    if state is not None and state.persistent:
        state.session.flush()
        state.session.expire(order, ['items'])
    total_included = 0
    total_untaxed = 0
    total_tax = 0
    shipped_total_qty = 0
    total_quantity = 0
    shipped_amount = 0
    for item in order.items:
        qty = max(item.quantity or 0, 0)
        price = item.price or 0
        if (recalculate_amounts or item.amount is None or item.tax_included_amount is None
                or item.untaxed_amount is None or item.tax_amount is None or item.untaxed_price is None):
            tax_rate = item.tax_rate if item.tax_rate is not None else 0.13
            if tax_rate < 0:
                tax_rate = 0
            # 历史同义含税字段只补缺失，沿详情/打印的主字段及旧0占位兼容约定。
            stored_included = None
            if not recalculate_amounts:
                stored_included = item.tax_included_amount
                if not stored_included and item.amount is not None:
                    stored_included = item.amount
            included = (float(stored_included) if not recalculate_amounts and stored_included is not None
                        else round_money_product(qty, price))
            untaxed = round_to_2_decimals(included / (1 + tax_rate)) if (1 + tax_rate) > 0 else included
            tax = round_to_2_decimals(included - untaxed)
            untaxed_price = round_to_2_decimals(price / (1 + tax_rate)) if (1 + tax_rate) > 0 and qty > 0 else 0
            if recalculate_amounts or item.untaxed_price is None:
                item.untaxed_price = untaxed_price
            if recalculate_amounts or item.untaxed_amount is None:
                item.untaxed_amount = untaxed
            if recalculate_amounts or item.tax_amount is None:
                item.tax_amount = tax
            if recalculate_amounts or item.tax_included_amount is None:
                item.tax_included_amount = included
            if recalculate_amounts or item.amount is None:
                item.amount = included  # 兼容旧逻辑：amount = 含税金额
        total_included += float(item.tax_included_amount or item.amount or 0)
        total_untaxed += float(item.untaxed_amount or 0)
        total_tax += float(item.tax_amount or 0)
        item.shipped_quantity = min(max(item.shipped_quantity or 0, 0), qty)
        total_quantity += qty
        shipped_total_qty += item.shipped_quantity or 0
        shipped_amount += round_money_product(item.shipped_quantity or 0, price)
    if recalculate_amounts or order.total_amount is None:
        order.total_amount = round_to_2_decimals(total_included)
    if recalculate_amounts or order.untaxed_amount is None:
        order.untaxed_amount = round_to_2_decimals(total_untaxed)
    if recalculate_amounts or order.tax_amount is None:
        order.tax_amount = round_to_2_decimals(total_tax)
    if not recalculate_amounts:
        total_included = float(order.total_amount or 0)
    order.shipped_amount = round_to_2_decimals(shipped_amount)
    order.remaining_amount = round_to_2_decimals(total_included - shipped_amount)
    # SALES-AUDIT-001：partial/shipped 分支同样不得覆盖 cancelled 或人工尾差结案状态，
    # 否则「确认→下推草稿→取消/结案订单→刷新」会让已取消或已结案订单被静默复活
    if order.status == 'closed' and order.shipment_status == 'closed':
        return
    if total_quantity <= 0 or shipped_total_qty <= 0:
        order.shipment_status = 'pending'
        if order.status not in ('draft', 'cancelled'):
            order.status = 'confirmed'
    elif shipped_total_qty + STOCK_COMPARE_EPSILON >= total_quantity:
        order.shipment_status = 'shipped'
        if order.status not in ('draft', 'cancelled'):
            order.status = 'closed'
    else:
        order.shipment_status = 'partial'
        if order.status not in ('draft', 'cancelled'):
            order.status = 'confirmed'


def _sales_edit_financial_values(quantity, price, tax_rate, *, included_amount=None):
    rate = tax_rate if tax_rate is not None else 0.13
    rate = max(rate, 0)
    included = (round_money_product(quantity or 0, price or 0) if included_amount is None
                else float(included_amount))
    untaxed = round_to_2_decimals(included / (1 + rate))
    return {'amount': included, 'tax_included_amount': included, 'untaxed_amount': untaxed,
            'tax_amount': round_to_2_decimals(included - untaxed),
            'untaxed_price': round_to_2_decimals((price or 0) / (1 + rate)) if quantity > 0 else 0}
