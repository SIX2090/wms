"""Resolve sales returns against completed shipment lines and their contracts."""
from math import isfinite

from db import db
from models import Customer, DocumentPushLine, InOrder, InOrderItem, OutOrder, OutOrderItem
from utils import STOCK_COMPARE_EPSILON, normalize_stock_quantity, round_money_product


RETURN_KIND = 'sales_return'
SHIPMENT_KIND = 'sales_out'


def sales_return_terms(row):
    """Use the resolved outbound line before falling back to its source order."""
    shipment = row.out_order
    sales_line = row.source_sales_order_item
    sales_order = sales_line.sales_order if sales_line else shipment.source_sales_order
    if row.source_sales_order_item_id and (not sales_line or not sales_order or sales_line.material_id != row.material_id):
        raise ValueError('原销售订单明细待核对')
    if not sales_line and sales_order:
        candidates = [item for item in sales_order.items if item.material_id == row.material_id]
        if len(candidates) != 1:
            raise ValueError('原销售订单明细无法唯一确定')
        sales_line = candidates[0]
    if not sales_order and (shipment.source_sales_order_id or shipment.purpose == '选单生成销售出库'):
        raise ValueError('原销售订单待核对')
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


# no-test:reason=单据关联查询由 test_check_shipment_return 的实库校验覆盖
def sales_return_links(order):
    return DocumentPushLine.query.filter_by(
        source_document_type=SHIPMENT_KIND, target_document_type=RETURN_KIND,
        target_document_id=order.id, target_document_no=order.order_no, status='active',
    )


# no-test:reason=分批退货的实库聚合由 test_check_shipment_return 覆盖
def returned_by_shipment(shipment_id, *, exclude_return_id=None):
    query = db.session.query(DocumentPushLine.source_item_id, db.func.sum(InOrderItem.quantity)).join(
        InOrder, db.and_(InOrder.id == DocumentPushLine.target_document_id,
                         InOrder.order_no == DocumentPushLine.target_document_no),
    ).join(InOrderItem, db.and_(InOrderItem.id == DocumentPushLine.target_item_id,
                               InOrderItem.in_order_id == InOrder.id)).filter(
        DocumentPushLine.source_document_type == SHIPMENT_KIND,
        DocumentPushLine.target_document_type == RETURN_KIND,
        DocumentPushLine.source_document_id == shipment_id, DocumentPushLine.status == 'active',
        InOrder.business_type == '销售退货入库', InOrder.status == 'completed',
    )
    if exclude_return_id is not None:
        query = query.filter(InOrder.id != exclude_return_id)
    return dict(query.group_by(DocumentPushLine.source_item_id).all())


def check_shipment_return(order):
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
    already_returned = returned_by_shipment(shipment_id, exclude_return_id=order.id)
    requested = {}
    for item in order.items:
        link = target_links[item.id]
        row = rows.get(link.source_item_id)
        if not row or link.source_document_no != shipment.order_no or item.material_id != row.material_id:
            return False, '退货物料与原销售出库明细不一致'
        try:
            sales_line, contract_id, contract_no, _, unit_price = sales_return_terms(row)
            customer_id = sales_return_customer(row, sales_line)
        except ValueError as error:
            return False, str(error)
        if order.customer_id != customer_id:
            return False, '退货客户与原销售出库客户不一致'
        if item.contract_no != contract_no or item.contract_id != contract_id:
            return False, '退货合同与原销售出库明细不一致'
        if item.source_sales_order_item_id != (sales_line.id if sales_line else None):
            return False, '退货来源销售订单行与原出库不一致'
        if sales_line and _has_unassigned_return(sales_line.id):
            return False, '原销售订单行存在未核对到具体出库的历史退货，请先核对历史记录'
        if item.price != unit_price or item.amount != round_money_product(item.quantity, unit_price):
            return False, '退货单价和金额必须与原出库明细一致'
        requested[row.id] = requested.get(row.id, 0) + item.quantity
        remaining = normalize_stock_quantity((row.quantity or 0) - (already_returned.get(row.id) or 0))
        if (not isfinite(item.quantity) or item.quantity <= 0
                or abs(item.quantity - normalize_stock_quantity(item.quantity)) > STOCK_COMPARE_EPSILON
                or normalize_stock_quantity(requested[row.id]) > remaining):
            return False, f'原出库明细可退数量为 {remaining:g}，请核对退货数量'
    return True, ''


def _has_unassigned_return(sales_line_id):
    assigned = db.session.query(DocumentPushLine.id).filter(
        DocumentPushLine.target_document_type == RETURN_KIND,
        DocumentPushLine.target_document_id == InOrder.id,
        DocumentPushLine.target_document_no == InOrder.order_no,
        DocumentPushLine.target_item_id == InOrderItem.id,
        DocumentPushLine.status == 'active',
    ).exists()
    return InOrderItem.query.join(InOrder).filter(
        InOrderItem.source_sales_order_item_id == sales_line_id,
        InOrder.status == 'completed', InOrder.business_type == '销售退货入库', ~assigned,
    ).first() is not None


def has_completed_shipment_return(shipment):
    return any(quantity > 0 for quantity in returned_by_shipment(shipment.id).values())
