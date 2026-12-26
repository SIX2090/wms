"""调拨、盘点、BOM 及生产领料表单装配。"""

from datetime import date

from flask import render_template, request, url_for
from flask_login import current_user
from sqlalchemy.orm import joinedload

from core.settings import location_management_enabled, price_dimension_enabled
from db import db
from models import AdjustmentOrder, BOM, InventoryCheckScan, InventoryCheckScanItem, Material, Unit
from services.document_contracts import document_terms
from services.document_line_values import _clean_int
from services.material_lookup import material_selectable_filter
from services.material_payloads import serialize_material_with_stock
from services.order_numbering import generate_order_no
from services.price_visibility import filter_price_keys
from services.stock_primitives import (
    get_active_warehouses, get_default_warehouse, get_warehouse_stock_quantities,
    resolve_inventory_warehouse_id,
)
from services.warehouse_validation import validate_inventory_warehouse
from utils import serialize_material, STOCK_COMPARE_EPSILON


def _material_line_data(item, quantity=None, extra=None):
    material = item.material
    unit = getattr(item, 'unit', None) or (material.unit if material and material.unit else None)
    price = getattr(item, 'price', None)
    if price is None and material:
        price = material.price
    data = {
        'id': item.id,
        'material_id': item.material_id,
        'code': material.code if material else '',
        'name': material.name if material else '',
        'spec': material.spec if material else '', 'storage_location': (getattr(material, 'storage_location', None) or '') if material else '',
        'unit_id': unit.id if unit else '',
        'unit': unit.name if unit else '',
        'stock': float(material.stock or 0) if material else 0,
        'quantity': float(quantity if quantity is not None else (getattr(item, 'quantity', 0) or 0)),
        'price': float(price or 0),
        'amount': float(getattr(item, 'amount', 0) or 0),
        'remark': getattr(item, 'remark', '') or '',
    }
    if extra:
        data.update(extra)
    return filter_price_keys(data, expose=price_dimension_enabled(), keys=(
        'price', 'amount', 'unit_cost', 'total_cost', 'recorded_unit_cost', 'recorded_total_cost',
    ))


def _document_materials_json(warehouse=None, scoped=False, include_inactive=True, include_ids=None, limit=500):
    query = Material.query.options(joinedload(Material.unit))
    if not include_inactive:
        query = query.filter(material_selectable_filter(False))
    ordered = query.order_by(Material.code.asc())
    materials = ordered.limit(limit).all() if limit else ordered.all()
    if include_ids:
        loaded_ids = {m.id for m in materials}
        missing_ids = [mid for mid in set(include_ids) if mid and mid not in loaded_ids]
        if missing_ids:
            extra = Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(missing_ids)).all()
            materials = sorted(materials + extra, key=lambda m: (m.code or ''))
    stock_map = get_warehouse_stock_quantities(warehouse) if warehouse else None
    quantity_only = not price_dimension_enabled()
    rows = [serialize_material_with_stock(material, warehouse, stock_map, quantity_only=quantity_only)
            if warehouse else serialize_material(material, quantity_only=quantity_only)
            for material in materials]
    if scoped and warehouse is None:
        for row in rows:
            row['stock'] = 0
    return rows


def _document_units_json():
    units = Unit.query.order_by(Unit.name.asc()).all()
    return [{'id': unit.id, 'name': unit.name} for unit in units]


def _render_transfer_form(transfer=None):
    can_edit = current_user.role in ('admin', 'warehouse') and (not transfer or transfer.status == 'pending')
    warehouses = get_active_warehouses()
    # BUG-2026-08-02-016：调拨单新建时调出仓库预选默认仓库
    default_warehouse = get_default_warehouse()
    source_warehouse = (transfer.from_warehouse or transfer.from_location) if transfer else request.args.get('from_warehouse', '')
    warehouse = validate_inventory_warehouse(source_warehouse)[0] if source_warehouse else default_warehouse
    warehouse_stock = get_warehouse_stock_quantities(warehouse) if warehouse else {}
    return render_template(
        'document_table_form.html',
        doc_type='transfer',
        icon='bi-arrow-left-right',
        page_title='新增库存调拨单' if transfer is None else ('编辑库存调拨单' if can_edit else '查看库存调拨单'),
        list_url=url_for('transfer_list'),
        save_url=url_for('save_transfer_table'),
        complete_url=url_for('complete_transfer', id=transfer.id if transfer else 0),
        detail_url='/transfer',
        readonly=not can_edit,
        status=transfer.status if transfer else 'pending',
        order_id=transfer.id if transfer else '',
        order_no=transfer.transfer_no if transfer else generate_order_no('TF'),
        order_no_label='调拨单号',
        date_value=(transfer.date if transfer and transfer.date else date.today()).strftime('%Y-%m-%d'),
        header={
            'from_warehouse': transfer.from_warehouse if transfer else (warehouse.name if warehouse else ''),
            'to_warehouse': transfer.to_warehouse if transfer else '',
            'from_location': transfer.from_location if transfer else '',
            'to_location': transfer.to_location if transfer else '',
            'remark': transfer.remark if transfer else '',
        },
        materials=_document_materials_json(
            warehouse, scoped=True,
            include_ids=[item.material_id for item in (transfer.items if transfer else [])],
        ),
        units=_document_units_json(),
        location_management_enabled=location_management_enabled(),
        warehouses=warehouses,
        default_warehouse=default_warehouse if transfer else warehouse,
        boms=[],
        existing_items=[_material_line_data(item, extra={
            'stock': float(warehouse_stock.get(item.material_id, 0)),
            'price': item.price, 'amount': item.amount,
        }) for item in (transfer.items if transfer else [])],
        can_complete=bool(transfer and transfer.status == 'pending'),
        can_revert=bool(transfer and transfer.status == 'completed'),
        can_save=can_edit,
        complete_label='完成调拨',
        revert_label='反提交',
        revert_url=url_for('revert_transfer', id=transfer.id if transfer else 0),
    )


def _build_check_batch_meta(check):
    """构建盘点批次（PC 盘点单）的进度与回查元数据（INV-BATCH-001-D）。

    批次语义（INV-BATCH-001-A/C）：仓库下最新 pending 的 InventoryCheck 即批次，
    手机扫码盘点自动挂靠到该批次的明细行（counted_by/counted_at 记录谁在何时盘
    了什么），Web 完成盘点单即批次关闭统一生成调整草稿。本函数供盘点单详情页
    展示批次进度：
    - 冻结账面时点（frozen_at：首笔明细写入时设置，此后差异 = 实盘 − 冻结账面，
      不随期间出入库漂移）；
    - 已盘物料数（该物料各行均已盘）与差异统计；
    - 挂入的扫码盘点单（InventoryCheckScan.check_id == check.id）留痕列表，
      含单号/日期/盘点人/时间/条数。
    仅当 check 为既有单据时返回 dict；新建空单返回 None（不展示批次区块）。
    """
    if check is None:
        return None
    active_rows = [it for it in (check.items or []) if it.material_id]
    distinct_materials = len({it.material_id for it in active_rows})
    uncounted_materials = {it.material_id for it in active_rows
                           if not it.has_actual_count}
    from services.stocktake import stocktake_display_values
    displayed = stocktake_display_values(active_rows)
    diff_material_count = sum(abs(row['difference'] or 0) > STOCK_COMPARE_EPSILON for row in displayed.values())

    try:
        all_scans = (InventoryCheckScan.query
                     .filter_by(check_id=check.id)
                     .filter(db.or_(InventoryCheckScan.status.is_(None),
                                    InventoryCheckScan.status != 'void'))
                     .order_by(InventoryCheckScan.created_at.desc())
                     .all())
    except Exception:
        all_scans = []
    scan_count = len(all_scans)
    scans = []
    for scan in all_scans[:20]:
        item_count = 0
        try:
            item_count = (InventoryCheckScanItem.query
                          .filter_by(check_scan_id=scan.id).count())
        except Exception:
            pass
        scans.append({
            'check_no': scan.check_no or '',
            'date': scan.date.strftime('%Y-%m-%d') if scan.date else '',
            'operator': scan.operator.username if scan.operator else '',
            'created_at': scan.created_at.strftime('%Y-%m-%d %H:%M') if scan.created_at else '',
            'item_count': item_count,
        })
    return {
        'frozen': bool(getattr(check, 'frozen_at', None)),
        'frozen_at': check.frozen_at.strftime('%Y-%m-%d %H:%M') if getattr(check, 'frozen_at', None) else '',
        'row_count': len(active_rows),
        'material_count': distinct_materials,
        'counted_count': distinct_materials - len(uncounted_materials),
        'uncounted_count': len(uncounted_materials),
        'diff_material_count': diff_material_count,
        'scan_count': scan_count,
        'scans': scans,
    }


def _render_check_form(check=None):
    can_edit = current_user.role in ('admin', 'warehouse')
    linked = (AdjustmentOrder.query.filter_by(source_type='check', source_id=check.id)
              .filter(AdjustmentOrder.status.is_distinct_from('deleted'))
              .order_by(AdjustmentOrder.id).all()) if check else []
    warehouse = validate_inventory_warehouse(check.warehouse)[0] if check and check.warehouse else get_default_warehouse()
    if not check and request.args.get('warehouse_id'):
        warehouse = validate_inventory_warehouse(warehouse_id=request.args.get('warehouse_id'))[0]
    materials = _document_materials_json(
        warehouse, scoped=True,
        include_ids=[item.material_id for item in (check.items if check else [])],
    )
    warehouse_stock = {material['id']: material['stock'] for material in materials}
    return render_template(
        'document_table_form.html',
        doc_type='check',
        location_management_enabled=location_management_enabled(),
        icon='bi-clipboard-check',
        page_title='新增库存盘点单' if check is None else ('编辑库存盘点单' if can_edit and check.status == 'pending' else '查看库存盘点单'),
        list_url=url_for('check_list',
                         warehouse_id=warehouse.id if check and warehouse else None,
                         embedded='1' if request.args.get('embedded') == '1' else None),
        save_url=url_for('save_check_table'),
        complete_url=url_for('complete_check', id=check.id if check else 0),
        detail_url='/check',
        linked_adjustments=linked,
        readonly=not can_edit or bool(check and check.status != 'pending'),
        status=check.status if check else 'pending',
        order_id=check.id if check else '',
        order_no=check.check_no if check else generate_order_no('CK'),
        order_no_label='盘点单号',
        date_value=(check.date if check and check.date else date.today()).strftime('%Y-%m-%d'),
        # BUG-2026-08-02-014：盘点单表头带仓库字段，供 document_table_form 渲染并回填
        header={
            'remark': check.remark if check else '',
            'warehouse': getattr(check, 'warehouse', '') if check else '',
            'warehouse_id': resolve_inventory_warehouse_id(check.warehouse) if check else (warehouse.id if warehouse else None),
        },
        materials=materials,
        units=_document_units_json(),
        warehouses=get_active_warehouses(),
        default_warehouse=warehouse if not check else get_default_warehouse(),
        boms=[],
        existing_items=[
            _material_line_data(item, extra={
                'stock': float(warehouse_stock.get(item.material_id, 0) or 0),
                'system_stock': float(item.system_stock or 0),
                'actual_stock': float(item.actual_stock or 0),
                'area': item.area or '',
                'difference': float(item.difference or 0),
                'reason': item.reason or '',
                # INV-BATCH-001-D：行级盘点归属回查（谁在何时盘了这行）
                'counted_by_name': item.counted_by_user.username if getattr(item, 'counted_by_user', None) else '',
                'counted_at': item.counted_at.strftime('%Y-%m-%d %H:%M') if getattr(item, 'counted_at', None) else '',
            }) for item in (check.items if check else [])
        ],
        # INV-BATCH-001-D：批次进度与回查元数据（新建空单为 None，模板不渲染区块）
        batch_meta=_build_check_batch_meta(check),
        can_complete=can_edit and bool(check and check.status == 'pending'),
        can_revert=can_edit and bool(check and check.status == 'completed'),
        can_save=can_edit and not bool(check and check.status != 'pending'),
        complete_label='完成盘点',
        revert_label='撤销盘点完成',
        revert_url=url_for('revert_check', id=check.id if check else 0),
    )


def _render_bom_form(bom=None):
    return render_template(
        'document_table_form.html',
        doc_type='bom',
        icon='bi-diagram-3',
        page_title='新增BOM' if bom is None else ('编辑BOM' if getattr(current_user, 'role', '') in ('admin', 'production') else '查看BOM'),
        list_url=url_for('bom_list'),
        save_url=url_for('save_bom_table'),
        complete_url='',
        detail_url='/bom',
        readonly=getattr(current_user, 'role', '') not in ('admin', 'production'),
        status=bom.status if bom else 'active',
        order_id=bom.id if bom else '',
        order_no=bom.bom_no if bom else generate_order_no('BOM'),
        order_no_label='BOM编号',
        date_value=date.today().strftime('%Y-%m-%d'),
        header={
            'product_code': bom.product_code if bom else '',
            'product_name': bom.product_name if bom else '',
            'version': bom.version if bom else 'V1.0',
            'status': bom.status if bom else 'active',
            'remark': (bom.remark or '') if bom else '',
        },
        materials=_document_materials_json(
            include_ids=[item.material_id for item in (bom.items if bom else [])],
        ),
        units=_document_units_json(),
        warehouses=[],
        boms=[],
        existing_items=[
            _material_line_data(item, extra={
                'price': float(item.unit_cost if item.unit_cost is not None else (item.material.price if item.material else 0) or 0),
                'unit_cost': float(item.unit_cost if item.unit_cost is not None else (item.material.price if item.material else 0) or 0),
                'line_id': str(item.id),
                'recorded_unit_cost': item.unit_cost,
                'recorded_total_cost': item.total_cost,
                'total_cost': float(item.total_cost or 0),
                'scrap_rate': float(getattr(item, 'scrap_rate', 0) or 0),
                'usage': item.usage or '',
            }) for item in (bom.items if bom else [])
        ],
        can_complete=False,
        can_revert=False,
        can_save=getattr(current_user, 'role', '') in ('admin', 'production'),
        complete_label='',
        revert_label='',
        revert_url='',
    )


def _render_requisition_form(requisition=None):
    can_edit = current_user.role in ('admin', 'production', 'warehouse') and (not requisition or requisition.status == 'pending')
    boms = BOM.query.order_by(BOM.bom_no.asc()).all()
    # UI-REQUISITION-CONTINUE-001-F01（2026-10-19）：连续录单——完成领料后可
    # 「完成并新增」，列表页把本单表头作为 query 参数带到新建页，这里白名单
    # 回填，避免操作员重复选仓库/填工单。仅在新建（requisition is None）时生效，
    # 编辑/查看既有单据一律以数据库记录为准，不受 query 参数影响。
    prefill = {
        'warehouse_id': '',
        'bom_id': '',
        'production_order': '',
        'purpose': '',
        'picker': '',
        'warehouse': '',
        'location': '',
        'remark': '',
    }
    if requisition is None:
        prefill['warehouse_id'] = _clean_int(request.args.get('warehouse_id')) or ''
        prefill['bom_id'] = _clean_int(request.args.get('bom_id')) or ''
        prefill['production_order'] = (request.args.get('production_order') or '').strip()[:50]
        prefill['purpose'] = (request.args.get('purpose') or '').strip()[:200]
        prefill['picker'] = (request.args.get('picker') or '').strip()[:50]
        prefill['warehouse'] = (request.args.get('warehouse') or '').strip()[:100]
        prefill['location'] = (request.args.get('location') or '').strip()[:100]
        prefill['remark'] = (request.args.get('remark') or '').strip()[:500]
    if requisition:
        warehouse = validate_inventory_warehouse(requisition.warehouse)[0]
    elif prefill['warehouse_id']:
        warehouse = validate_inventory_warehouse(warehouse_id=prefill['warehouse_id'])[0]
    else:
        warehouse = validate_inventory_warehouse(prefill['warehouse'])[0] if prefill['warehouse'] else get_default_warehouse()
    warehouse_stock = get_warehouse_stock_quantities(warehouse) if warehouse else {}
    return render_template(
        'document_table_form.html',
        doc_type='requisition',
        project_terms=document_terms(requisition) if requisition else None,
        icon='bi-file-earmark-text',
        page_title='新增工单领料单' if requisition is None else ('编辑工单领料单' if can_edit else '查看工单领料单'),
        list_url=url_for('requisition_list'),
        save_url=url_for('save_requisition_table'),
        complete_url=url_for('complete_requisition', id=requisition.id if requisition else 0),
        detail_url='/requisition',
        readonly=not can_edit,
        status=requisition.status if requisition else 'pending',
        order_id=requisition.id if requisition else '',
        order_no=requisition.req_no if requisition else generate_order_no('REQ'),
        order_no_label='工单领料单号',
        date_value=(requisition.date if requisition and requisition.date else date.today()).strftime('%Y-%m-%d'),
        header={
            'bom_id': requisition.bom_id if requisition else prefill['bom_id'],
            'production_order': requisition.production_order if requisition else prefill['production_order'],
            'purpose': requisition.purpose if requisition else prefill['purpose'],
            'picker': requisition.picker if requisition else prefill['picker'],
            # BUG-2026-08-05-008：工单领料单表头带仓库字段
            'warehouse': requisition.warehouse if requisition else prefill['warehouse'],
            'warehouse_id': '' if requisition else prefill['warehouse_id'],
            'location': requisition.location if requisition else prefill['location'],
            'remark': requisition.remark if requisition else prefill['remark'],
            'work_order_id': getattr(requisition, 'work_order_id', None) if requisition else None,
            'requisition_kind': (getattr(requisition, 'requisition_kind', None) or 'standard') if requisition else 'standard',
            'over_issue_reason': (getattr(requisition, 'over_issue_reason', None) or '') if requisition else '',
        },
        materials=_document_materials_json(
            warehouse, scoped=True, include_inactive=bool(requisition),
            include_ids=[item.material_id for item in (requisition.items if requisition else [])],
        ),
        units=_document_units_json(),
        warehouses=get_active_warehouses(),
        default_warehouse=get_default_warehouse(),
        location_management_enabled=location_management_enabled(),
        boms=boms,
        existing_items=[_material_line_data(item, extra={'stock': float(warehouse_stock.get(item.material_id, 0))}) for item in (requisition.items if requisition else [])],
        can_complete=bool(requisition and requisition.status == 'pending'),
        can_revert=bool(requisition and requisition.status == 'completed'),
        can_save=can_edit,
        complete_label='完成工单领料',
        revert_label='反提交',
        revert_url=url_for('revert_requisition', id=requisition.id if requisition else 0),
    )
