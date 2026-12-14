"""Resolve sales returns against completed shipment lines and their contracts."""
from services.sales_report_analytics import sales_quantity
from collections import defaultdict
from itertools import islice
from math import isfinite

from sqlalchemy.orm import aliased, joinedload

from db import db
from models import Customer, DocumentPushLine, InOrder, InOrderItem, OutOrder, OutOrderItem, SalesOrder, SalesOrderItem
from services.device_quantities import check_device_quantity
from utils import STOCK_COMPARE_EPSILON, round_money_product


RETURN_KIND = 'sales_return'
SHIPMENT_KIND = 'sales_out'


def sales_return_order_line(row):
    """Only a persisted outbound line association identifies a sales order line."""
    shipment = row.out_order
    sales_line = row.source_sales_order_item
    if sales_line:
        sales_order = sales_line.sales_order
        head_id = getattr(shipment, 'source_sales_order_id', None)
        if (not sales_order or sales_line.material_id != row.material_id
                or (head_id and sales_order.id != head_id)):
            raise ValueError('原销售订单明细归属不一致，请核对原出库单')
    elif (row.source_sales_order_item_id or shipment.source_sales_order_id
          or shipment.purpose == '选单生成销售出库'):
        raise ValueError('原出库缺少可核对的销售订单明细，请核对原业务凭证')
    return sales_line


def sales_return_terms(row):
    """Take the original outbound terms and follow its explicit sales association."""
    shipment = row.out_order
    sales_line = sales_return_order_line(row)
    sales_order = sales_line.sales_order if sales_line else None
    for source in (row, sales_line, shipment, sales_order):
        if source is None:
            continue
        contract_no = (source.contract_no or '').strip()
        contract = source.contract
        if contract:
            if contract_no and contract_no != contract.contract_no:
                raise ValueError('原出库合同编号与合同档案不一致，请先核对')
            contract_no = contract.contract_no
        elif source.contract_id:
            raise ValueError('原出库关联的合同档案待核对')
        if contract_no:
            if row.price is None or not isfinite(row.price) or row.price < 0:
                raise ValueError('原出库单价待核对')
            project = source.project_name or (contract.project_name if contract else '')
            return sales_line, source.contract_id, contract_no, project, row.price
    raise ValueError('原销售出库明细缺少合同编号，请先核对合同')


def sales_return_customer(row, sales_line):
    if sales_line and sales_line.sales_order:
        return sales_line.sales_order.customer_id
    customer = (row.out_order.customer or '').strip()
    customers = Customer.query.filter(db.or_(db.func.trim(Customer.code) == customer,
                                             db.func.trim(Customer.name) == customer)).limit(2).all() if customer else []
    if len(customers) != 1:
        raise ValueError('无法确定原出库客户，请先核对客户档案')
    return customers[0].id


def statement_return_links(items):
    """Batch-load exact return-to-shipment links, including links with a missing source."""
    result = defaultdict(list)
    order_ids = sorted({item.in_order_id for item in items})
    for offset in range(0, len(order_ids), 500):
        links = (db.session.query(DocumentPushLine, OutOrderItem).outerjoin(
            OutOrderItem, OutOrderItem.id == DocumentPushLine.source_item_id,
        ).options(joinedload(OutOrderItem.out_order),
                  joinedload(OutOrderItem.source_sales_order_item).joinedload(
                      SalesOrderItem.sales_order).joinedload(SalesOrder.customer))
            .filter(DocumentPushLine.source_document_type == SHIPMENT_KIND,
                    DocumentPushLine.target_document_type == RETURN_KIND,
                    DocumentPushLine.status == 'active',
                    DocumentPushLine.target_document_id.in_(order_ids[offset:offset + 500])))
        for link, source in links:
            result[link.target_document_id, link.target_item_id].append((link, source))
    return result


def scope_statement_return_customer(query, customer_id, unique_names):
    """Narrow the scans to plausible return-header or source customers without duplicating rows."""
    if not customer_id:
        return query
    returned_line, shipped_line = aliased(SalesOrderItem), aliased(SalesOrderItem)
    return_sale, shipment_sale = aliased(SalesOrder), aliased(SalesOrder)
    order_candidate = db.session.query(return_sale.id).outerjoin(
        returned_line, returned_line.id == InOrderItem.source_sales_order_item_id,
    ).filter(return_sale.customer_id == customer_id, db.or_(
        return_sale.id == InOrder.source_sales_order_id,
        return_sale.id == returned_line.sales_order_id,
        return_sale.order_no == db.func.trim(InOrder.source_sales_order_no),
    )).correlate(InOrder, InOrderItem).exists()
    shipment_candidate = db.session.query(DocumentPushLine.id).join(
        OutOrderItem, OutOrderItem.id == DocumentPushLine.source_item_id,
    ).join(OutOrder, OutOrder.id == OutOrderItem.out_order_id).outerjoin(
        shipped_line, shipped_line.id == OutOrderItem.source_sales_order_item_id,
    ).outerjoin(shipment_sale, shipment_sale.id == shipped_line.sales_order_id).filter(
        DocumentPushLine.target_document_id == InOrder.id,
        DocumentPushLine.target_item_id == InOrderItem.id,
        DocumentPushLine.target_document_type == RETURN_KIND,
        DocumentPushLine.source_document_type == SHIPMENT_KIND,
        DocumentPushLine.status == 'active',
        db.or_(shipment_sale.customer_id == customer_id,
               db.and_(OutOrderItem.source_sales_order_item_id.is_(None),
                       OutOrder.source_sales_order_id.is_(None),
                       db.func.trim(OutOrder.customer).in_(unique_names))),
    ).correlate(InOrder, InOrderItem).exists()
    return query.filter(db.or_(InOrder.customer_id == customer_id, order_candidate, shipment_candidate))


def iter_statement_return_sources(query):
    """Resolve bounded batches while retaining the query's stable row order."""
    items = iter(query.yield_per(500))
    while batch := list(islice(items, 500)):
        links = statement_return_links(batch)
        for item in batch:
            yield item, links.get((item.in_order_id, item.id), ())


def statement_return_source(item, links):
    """Resolve the reporting customer without treating the return header as source evidence."""
    order = item.in_order
    line = item.source_sales_order_item
    sale = line.sales_order if line else None
    header_sale = order.source_sales_order
    header_number = (order.source_sales_order_no or '').strip()
    if not header_sale and not sale and header_number:
        header_sale = SalesOrder.query.filter_by(order_no=header_number).one_or_none()
    party = sale.customer if sale else (header_sale.customer if header_sale else None)
    reason = ''
    if (item.source_sales_order_item_id and (not sale or line.material_id != item.material_id)
            or order.source_sales_order_id and (not sale or sale.id != order.source_sales_order_id)
            or header_number and (not sale or sale.order_no != header_number)):
        reason = '退货来源订单明细缺失或归属不一致'
    if len(links) > 1:
        reason = '退货关联多条原出库明细'
    elif links:
        link, source = links[0]
        shipment = source.out_order if source else None
        if (not shipment or shipment.id != link.source_document_id or shipment.order_no != link.source_document_no
                or link.target_document_no != order.order_no or shipment.status != 'completed'
                or shipment.business_type != '销售出库' or source.material_id != item.material_id):
            reason = '原出库明细缺失、未完成或关联不一致'
        else:
            try:
                source_line = sales_return_order_line(source)
                party = db.session.get(Customer, sales_return_customer(source, source_line))
                if (source_line.id if source_line else None) != item.source_sales_order_item_id:
                    reason = '原出库与退货的来源订单明细不一致'
            except ValueError as error:
                reason = str(error)
    if not party:
        reason = reason or '退货缺少可核对的来源客户'
    elif order.customer_id and order.customer_id != party.id:
        reason = reason or '退货单客户与来源客户不一致'
    if not reason and len(links) == 1:
        try:
            _, contract_id, contract_no, project, price = sales_return_terms(links[0][1])
        except ValueError as error:
            reason = str(error)
        else:
            if ((item.contract_no or '').strip() != contract_no or item.contract_id != contract_id
                    or (item.project_name or '').strip() != (project or '').strip()):
                reason = '退货合同或工程与来源不一致'
            elif (item.price is None or item.amount is None
                  or not isfinite(item.price) or not isfinite(item.amount)
                  or abs(item.price - price) > STOCK_COMPARE_EPSILON
                  or abs(item.amount - round_money_product(item.quantity, price)) > STOCK_COMPARE_EPSILON):
                reason = '退货单价或金额与原出库不一致'
    return line, sale, party, reason


# no-test:reason=单据关联查询由 test_check_shipment_return 的实库校验覆盖
def sales_return_links(order):
    return DocumentPushLine.query.filter_by(
        source_document_type=SHIPMENT_KIND, target_document_type=RETURN_KIND,
        target_document_id=order.id, target_document_no=order.order_no, status='active',
    )


# no-test:reason=分批退货的实库聚合由 test_check_shipment_return 覆盖
def returned_by_shipment(shipment_id, *, exclude_return_id=None, reserve_pending=False, reserve_devices=False):
    query = db.session.query(DocumentPushLine.source_item_id, db.func.sum(InOrderItem.quantity)).join(
        InOrder, db.and_(InOrder.id == DocumentPushLine.target_document_id,
                         InOrder.order_no == DocumentPushLine.target_document_no),
    ).join(InOrderItem, db.and_(InOrderItem.id == DocumentPushLine.target_item_id,
                               InOrderItem.in_order_id == InOrder.id)).filter(
        DocumentPushLine.source_document_type == SHIPMENT_KIND,
        DocumentPushLine.target_document_type == RETURN_KIND,
        DocumentPushLine.source_document_id == shipment_id, DocumentPushLine.status == 'active',
        InOrder.business_type == '销售退货入库',
    )
    if reserve_pending:
        query = query.filter(InOrder.status.in_(('pending', 'completed')))
    elif reserve_devices:
        # A pending per-device return owns that shipment row until deletion/reselection.
        device_line = db.session.query(OutOrderItem.id).filter(
            OutOrderItem.out_order_id == shipment_id,
            db.or_(OutOrderItem.sales_equipment_id.isnot(None),
                   db.func.trim(OutOrderItem.box_no) != ''),
        )
        query = query.filter(db.or_(InOrder.status == 'completed', db.and_(
            InOrder.status == 'pending', DocumentPushLine.source_item_id.in_(device_line))))
    else:
        query = query.filter(InOrder.status == 'completed')
    if exclude_return_id is not None:
        query = query.filter(InOrder.id != exclude_return_id)
    return dict(query.group_by(DocumentPushLine.source_item_id).all())


def unassigned_shipment_returns(shipment):
    """Identify completed historical returns that may occupy each shipment row."""
    rows = tuple(shipment.items)
    material_ids = {row.material_id for row in rows}
    if not material_ids:
        return {}
    source_lines = {row.id: row.source_sales_order_item for row in rows}
    sales_line_ids = {line.id for line in source_lines.values() if line}
    sales_order_ids = {line.sales_order_id for line in source_lines.values() if line}
    if shipment.source_sales_order_id:
        sales_order_ids.add(shipment.source_sales_order_id)
    order_numbers = dict(db.session.query(SalesOrder.id, SalesOrder.order_no)
                         .filter(SalesOrder.id.in_(sales_order_ids)))
    explicit_link = DocumentPushLine.query.filter(
        DocumentPushLine.source_document_type == SHIPMENT_KIND,
        DocumentPushLine.source_document_id == shipment.id,
        DocumentPushLine.target_document_type == RETURN_KIND,
        DocumentPushLine.target_document_id == InOrder.id,
        DocumentPushLine.target_item_id == InOrderItem.id,
        DocumentPushLine.status == 'active',
    ).exists()
    historical = (InOrderItem.query.join(InOrder)
        .options(joinedload(InOrderItem.in_order), joinedload(InOrderItem.source_sales_order_item))
        .filter(InOrder.status == 'completed', InOrder.business_type == '销售退货入库',
                db.or_(explicit_link, db.and_(InOrderItem.material_id.in_(material_ids), db.or_(
                    InOrderItem.source_sales_order_item_id.in_(sales_line_ids),
                    InOrder.source_sales_order_id.in_(sales_order_ids),
                    db.func.trim(InOrder.source_sales_order_no).in_(order_numbers.values()),
                ))))
        .order_by(InOrder.order_no, InOrderItem.id).all())
    links_by_item = statement_return_links(historical)
    blockers = defaultdict(set)
    for item in historical:
        order = item.in_order
        links = links_by_item.get((order.id, item.id), ())
        if len(links) == 1:
            link, outbound = links[0]
            original = outbound.out_order if outbound else None
            if (original and original.status == 'completed' and original.business_type == '销售出库'
                    and original.id == link.source_document_id and original.order_no == link.source_document_no
                    and link.target_document_no == order.order_no and outbound.material_id == item.material_id):
                try:
                    line = sales_return_order_line(outbound)
                except ValueError:
                    pass
                else:
                    if ((not item.source_sales_order_item_id or
                         (line and line.id == item.source_sales_order_item_id))
                            and (not order.source_sales_order_id or
                                 (line and line.sales_order_id == order.source_sales_order_id))
                            and (not (order.source_sales_order_no or '').strip() or
                                 (line and line.sales_order.order_no == order.source_sales_order_no.strip()))):
                        continue
        for row in rows:
            line = source_lines[row.id]
            explicit = any(link.source_document_id == shipment.id and link.source_item_id == row.id
                           for link, _ in links)
            same_line = line and item.source_sales_order_item_id == line.id
            retained_line = item.source_sales_order_item
            header_number = (order.source_sales_order_no or '').strip()
            header_matches = line and (order.source_sales_order_id == line.sales_order_id
                                       or (header_number and order_numbers.get(line.sales_order_id) == header_number))
            header_only = (header_matches and (not retained_line or retained_line.material_id != item.material_id
                                               or retained_line.sales_order_id != line.sales_order_id))
            if explicit or (item.material_id == row.material_id and (same_line or header_only)):
                blockers[row.id].add(order.order_no)
    return {row_id: sorted(numbers) for row_id, numbers in blockers.items()}


def _customer_label(customer):
    return f'{customer.name}（{customer.code}）' if customer else '未登记'


def exchange_return_error(order, items, customer_id):
    """Sales exchanges must retain the verified customer of each returned row."""
    if order.status != 'completed' or order.business_type != '销售退货入库':
        return f'原退货单 {order.order_no} 未完成或类型不符'
    links_by_item = statement_return_links(items)
    for item in items:
        links = links_by_item.get((order.id, item.id), ())
        _, _, source_customer, reason = statement_return_source(item, links)
        if not links:
            reason = reason or '缺少原出库明细'
        if reason or not source_customer or source_customer.id != customer_id:
            recorded = order.customer
            actual = db.session.get(Customer, customer_id) if customer_id else None
            return (f'原退货单 {order.order_no} 待核：{reason or "补发客户与来源客户不一致"}。'
                    f'退货客户 {_customer_label(recorded)}，来源客户 {_customer_label(source_customer)}，'
                    f'补发客户 {_customer_label(actual)}')
    return ''


def unassigned_return_message(numbers):
    shown = '、'.join(numbers[:5])
    if len(numbers) > 5:
        shown += f'等 {len(numbers)} 张'
    return f'原销售订单行存在未核对到具体出库的历史退货（{shown}），请先核对历史记录'


def check_shipment_return(order, *, posting=False):
    """Caller owns the write transaction. Lock the shared shipment before counting."""
    links = sales_return_links(order).all()
    target_links = {link.target_item_id: link for link in links}
    if not links or len(links) != len(order.items) or {item.id for item in order.items} != set(target_links):
        return False, '销售退货明细必须关联已完成的原销售出库和合同，请从原出库发起'
    source_ids = {link.source_document_id for link in links}
    if len(source_ids) != 1:
        return False, '同一张退货单必须对应同一张原销售出库单'
    shipment_id = next(iter(source_ids))
    shipment = OutOrder.query.filter_by(id=shipment_id).with_for_update().populate_existing().one_or_none()
    if not shipment or shipment.status != 'completed' or shipment.business_type != '销售出库':
        return False, '原销售出库单不存在或未完成'
    rows = {row.id: row for row in shipment.items}
    # 建稿、改稿预占全部明细。办理时在原出库锁内以实际已退为限，避免旧的
    # 两张超额普通草稿相互卡死。逐台设备仍由绑定草稿独占。
    already_returned = returned_by_shipment(
        shipment_id, exclude_return_id=order.id, reserve_pending=not posting, reserve_devices=posting,
    )
    blockers = unassigned_shipment_returns(shipment)
    requested = {}
    for item in order.items:
        link = target_links[item.id]
        row = rows.get(link.source_item_id)
        if not row or link.source_document_no != shipment.order_no or item.material_id != row.material_id:
            return False, '退货物料与原销售出库明细不一致'
        try:
            sales_line, contract_id, contract_no, _, unit_price = sales_return_terms(row)
            customer_id = sales_return_customer(row, sales_line)
            check_device_quantity(row.material, item.quantity, serialized=bool(row.sales_equipment_id or row.box_no))
        except ValueError as error:
            return False, str(error)
        if item.box_no and item.box_no != row.box_no:
            return False, '退货箱号与原销售单明细不一致，请回原单核对'
        if order.customer_id != customer_id:
            return False, '退货客户与原销售出库客户不一致'
        if item.contract_no != contract_no or item.contract_id != contract_id:
            return False, '退货合同与原销售出库明细不一致'
        if item.source_sales_order_item_id != (sales_line.id if sales_line else None):
            return False, '退货来源销售订单行与原出库不一致'
        if row.id in blockers:
            return False, unassigned_return_message(blockers[row.id])
        if item.price != unit_price or item.amount != round_money_product(item.quantity, unit_price):
            return False, '退货单价和金额必须与原出库明细一致'
        requested[row.id] = requested.get(row.id, 0) + item.quantity
        remaining = sales_quantity((row.quantity or 0) - (already_returned.get(row.id) or 0))
        if (not isfinite(item.quantity) or item.quantity <= 0
                or abs(item.quantity - sales_quantity(item.quantity)) > STOCK_COMPARE_EPSILON
                or sales_quantity(requested[row.id]) > remaining):
            if row.box_no:
                return False, f'销售单 {shipment.order_no} 箱号 {row.box_no} 已退或被草稿占用，请核对原退货单'
            return False, f'原出库明细可退数量为 {remaining:g}，请核对退货数量'
    return True, ''


def has_completed_shipment_return(shipment):
    return any(quantity > 0 for quantity in returned_by_shipment(shipment.id).values())


def sales_return_report_rows(orders):
    """Share source and amount eligibility across sales overview reports."""
    from services.reconciliation_reports import sales_statement_currency

    items = [item for order in orders for item in order.items]
    links_by_item = statement_return_links(items)
    for item in items:
        links = links_by_item.get((item.in_order_id, item.id), ())
        _, sale, party, reason = statement_return_source(item, links)
        currency = sales_statement_currency(sale.currency if sale else None)
        yield item, sale, party, currency, bool(reason or not links or not currency)


def check_replacement_box(original, material_id, box, *, exclude_item_id=None):
    """Check the actual device inside the locked return/push transaction."""
    from models.documents import AfterSaleOutOrderItem, AfterSaleOutOrder
    from services.sales_equipment import sales_equipment_box_key
    key = sales_equipment_box_key(box)
    if not key:
        raise ValueError('请填写实际补发箱号')
    if key == sales_equipment_box_key(original.box_no) and material_id != original.material_id:
        raise ValueError('原机返还不能更换物料，请核对实际补发箱号')
    query = AfterSaleOutOrderItem.query.join(AfterSaleOutOrder).filter(
        AfterSaleOutOrderItem.replacement_box_no.isnot(None),
        AfterSaleOutOrder.status.in_(('pending', 'completed')))
    if original.contract_id:
        query = query.filter(AfterSaleOutOrderItem.contract_id == original.contract_id)
    elif original.contract_no:
        query = query.filter(AfterSaleOutOrderItem.contract_no == original.contract_no)
    else:
        raise ValueError('退货明细缺少合同，请先核对原销售单')
    if key != sales_equipment_box_key(original.box_no):
        dispatched = OutOrderItem.query.join(OutOrder).filter(
            OutOrder.business_type == '销售出库', OutOrder.status.in_(('pending', 'completed')),
            OutOrderItem.box_no.isnot(None),
            OutOrderItem.contract_id == original.contract_id if original.contract_id
            else OutOrderItem.contract_no == original.contract_no)
        if any(sales_equipment_box_key(row.box_no) == key for row in dispatched):
            raise ValueError(f'箱号 {box} 已关联其他销售明细，请核对实际补发设备')
    if exclude_item_id:
        query = query.filter(AfterSaleOutOrderItem.id != exclude_item_id)
    if any(sales_equipment_box_key(row.replacement_box_no) == key for row in query):
        raise ValueError(f'箱号 {box} 已有补发单占用，请先核对原单')


def original_return_boxes(push_links):
    """A missing original box never turns an exchange into an independent issue."""
    from models.documents import AfterSaleOutOrderItem
    links = [link for link in push_links if link.source_document_type == RETURN_KIND
             and link.target_document_type == 'after_sale_out' and link.status == 'active']
    boxes = dict.fromkeys((link.target_item_id for link in links), '待核对')
    if not links:
        return boxes
    by_target = defaultdict(list)
    for link in links:
        by_target[link.target_item_id].append(link)
    origins = defaultdict(list)
    for relation, source in db.session.query(DocumentPushLine, OutOrderItem).join(
            OutOrderItem, OutOrderItem.id == DocumentPushLine.source_item_id).filter(
                DocumentPushLine.source_document_type == SHIPMENT_KIND,
                DocumentPushLine.target_document_type == RETURN_KIND,
                DocumentPushLine.status == 'active',
                DocumentPushLine.target_item_id.in_([link.source_item_id for link in links])):
        origins[relation.target_item_id].append((relation, source))
    for target in AfterSaleOutOrderItem.query.filter(AfterSaleOutOrderItem.id.in_(boxes)):
        if len(by_target[target.id]) != 1:
            continue
        link = by_target[target.id][0]
        returned = db.session.get(InOrderItem, link.source_item_id)
        if not returned or returned.in_order_id != link.source_document_id:
            continue
        receipt = returned.in_order
        exchange = target.after_sale_out_order
        if (not exchange or exchange.id != link.target_document_id or link.target_document_no != exchange.order_no
                or receipt.order_no != link.source_document_no or receipt.business_type != '销售退货入库'
                or receipt.status != 'completed' or not receipt.customer_id or receipt.customer_id != exchange.customer_id):
            continue
        matches = origins[returned.id]
        if len(matches) != 1:
            continue
        relation, source = matches[0]
        shipment = source.out_order
        if (shipment.id != relation.source_document_id or shipment.order_no != relation.source_document_no
                or shipment.status != 'completed' or shipment.business_type != '销售出库'
                or relation.target_document_id != receipt.id or relation.target_document_no != receipt.order_no
                or returned.material_id != source.material_id
                or (returned.source_sales_order_item_id and returned.source_sales_order_item_id != source.source_sales_order_item_id)):
            continue
        try:
            line, contract_id, number, _, _ = sales_return_terms(source)
            if sales_return_customer(source, line) != receipt.customer_id:
                continue
        except ValueError:
            continue
        if any((item.contract_id and item.contract_id != contract_id) or
               (item.contract_no and item.contract_no != number) for item in (returned, target)):
            continue
        if returned.box_no and source.box_no and returned.box_no.strip() != source.box_no.strip():
            continue
        boxes[target.id] = (returned.box_no or source.box_no or '').strip() or '待核对'
    return boxes
