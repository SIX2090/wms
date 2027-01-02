"""启用 BOM 的只读查询、版本选择与父子件索引。"""


def load_active_bom_graph(*, for_work_order=False, include_source=False):
    """工单需保留可选版本。MRP 和委外只接收唯一默认 ID，多版本均不猜选。"""
    from models import BOM, BOMItem, Material
    from sqlalchemy.orm import joinedload

    boms = (
        BOM.query.options(
            joinedload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
            joinedload(BOM.items).joinedload(BOMItem.unit),
        )
        .filter(BOM.status == 'active')
        .order_by(BOM.id.asc())
        .all()
    )
    children_by_parent_code = {}
    active_bom_by_code = {}
    for b in boms:
        pcode = (b.product_code or '').strip()
        if pcode:
            info = active_bom_by_code.setdefault(pcode, {'options': []})
            info['options'].append({'id': b.id, 'bom_no': b.bom_no, 'version': b.version})
            info['id'] = b.id if len(info['options']) == 1 else None
            info['bom_no'] = b.bom_no if info['id'] else None
        if b.parent_bom_id and pcode:
            pair = (b.parent_bom_id, pcode)
            children_by_parent_code[pair] = None if pair in children_by_parent_code else b.id

    bom_nodes = {}
    for b in boms:
        node_items = []
        for it in (b.items or ()):
            mat = it.material
            mcode = (mat.code if mat else '') or ''
            unit_name = (it.unit.name if it.unit else (mat.unit.name if mat and mat.unit else '')) or ''
            node_items.append({
                **({'bom_item_id': it.id} if include_source else {}),
                'material_id': it.material_id,
                'material_code': mcode,
                'material_name': (mat.name if mat else '') or '',
                'spec': (mat.spec if mat else '') or '',
                'unit_id': it.unit_id or (mat.unit_id if mat else None),
                'unit': unit_name,
                'quantity': float(it.quantity or 0),
                'scrap_rate': float(getattr(it, 'scrap_rate', 0) or 0),
                'child_bom_id': children_by_parent_code.get((b.id, mcode)),
            })
        bom_nodes[b.id] = {
            'id': b.id,
            'bom_no': b.bom_no,
            'product_code': (b.product_code or '').strip(),
            'items': node_items,
        }
        if not for_work_order:
            bom_nodes[b.id]['version'] = b.version
    if for_work_order:
        return bom_nodes, active_bom_by_code
    return bom_nodes, {code: info['id'] for code, info in active_bom_by_code.items()}
