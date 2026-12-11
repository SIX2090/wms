"""Create explicit line links for positive historical sales report fixtures."""


def associate_return(wms, inbound, outbound, *, actor_id, sale_line=None, contract='HT-FIXTURE', project=''):
    wms.db.session.flush()
    returned, = inbound.items
    shipped, = (item for item in outbound.items if item.material_id == returned.material_id)
    shipped.contract_no = returned.contract_no = contract
    shipped.project_name = returned.project_name = project
    if sale_line is not None:
        inbound.source_sales_order_id = sale_line.sales_order_id
        shipped.source_sales_order_item_id = returned.source_sales_order_item_id = sale_line.id
    wms.db.session.add(wms.DocumentPushLine(
        source_document_type='sales_out', source_document_id=outbound.id, source_document_no=outbound.order_no,
        source_item_id=shipped.id, target_document_type='sales_return', target_document_id=inbound.id,
        target_document_no=inbound.order_no, target_item_id=returned.id, pushed_quantity=returned.quantity,
        created_by=actor_id, request_id=f'fixture-{inbound.order_no}', status='active',
    ))
