"""移动端单据和物料的展示对象。"""

from flask import jsonify

from core.settings import location_management_enabled, price_dimension_enabled
from models import LocationInventory, Material
from services.mobile_lines import parse_bounded_number
from services.stock_primitives import get_warehouse_stock_quantities
from services.warehouse_identity import bin_warehouse_condition, warehouse_aliases
from services.warehouse_validation import validate_inventory_warehouse
from utils import format_quantity, round_to_2_decimals


def build_material_locations_map(material_ids, wh_obj=None, legacy_location_names=None):
    """BUG-2026-09-10-004：批量预取库位分布 {material_id: [{'location', 'quantity'}, ...]}。

    列表接口（/api/material/search、/api/material/all）逐物料查 LocationInventory
    是 N+1（100 条上限即 100 次库位查询）；改为一次 IN 查询后按物料分组。
    过滤与排序口径和逐物料路径严格一致：非零库存、数量降序、库位升序，
    有仓库上下文按仓库过滤（R2：与该仓账面 stock 口径一致）。
    IN 分批（每批 500）兼容变量数受限的数据库。

    BUG-2026-09-12-003：新增 legacy_location_names 参数（仓库名/编码列表）。
    传入时额外纳入 warehouse_id 为 NULL 且 location 等于该仓库名/编码的历史行，
    与 get_warehouse_stock_quantities 的口径保持一致——否则会出现
    「汇总库存 70 但库位明细只列 50」的不一致，违反 R2 第 3 条（汇总=明细）。
    不传时保持原有精确匹配行为（search/all 调用点不受影响）。
    """
    locations_map = {}
    ids = [mid for mid in (material_ids or []) if mid is not None]
    if not ids:
        return locations_map
    legacy_names = [n for n in (legacy_location_names or []) if (n or '').strip()]
    if wh_obj is not None and legacy_names:
        legacy_names = set(legacy_names).intersection(warehouse_aliases(wh_obj))
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        query = LocationInventory.query.filter(
            LocationInventory.material_id.in_(chunk),
            LocationInventory.quantity != 0,
        )
        if wh_obj is not None:
            if legacy_names:
                # 优先精确归属；OR 兼容历史脏数据（warehouse_id 为 NULL 但
                # location 写的是本仓库名/编码）——与 get_warehouse_stock_quantities 同口径
                query = query.filter(bin_warehouse_condition(LocationInventory, wh_obj.id, legacy_names))
            else:
                query = query.filter(LocationInventory.warehouse_id == wh_obj.id)
        rows = query.order_by(
            LocationInventory.material_id.asc(),
            LocationInventory.quantity.desc(),
            LocationInventory.location.asc(),
        ).all()
        for row in rows:
            locations_map.setdefault(row.material_id, []).append({
                'location': row.location,
                'quantity': float(format_quantity(row.quantity or 0) or 0),
            })
    return locations_map


def api_material_payload(material, warehouse=None, warehouse_stock_map=None, locations_map=None):
    # BUG-2026-09-03-004：物料展示支持仓库上下文——Android 扫码/查询在已选仓库时
    # 显示该仓库账面库存，而非全局 Material.stock（多仓库下会误导"库存充足/不足"
    # 判断与盘点清点）。调用方传 Warehouse 对象或仓库名/编码；未传保持全局展示。
    # BUG-2026-09-10-004：列表接口可传入预取的 warehouse_stock_map / locations_map
    # 消除 N+1；不传（如单物料 /api/material/info）保持原逐物料行为。
    wh_obj = warehouse
    if wh_obj is not None and not hasattr(wh_obj, 'name'):
        wh_obj, _wh_err = validate_inventory_warehouse(str(wh_obj or '').strip() or None)
    if wh_obj is not None:
        stock_map = warehouse_stock_map if warehouse_stock_map is not None \
            else get_warehouse_stock_quantities(wh_obj)
        stock = stock_map.get(material.id) or 0
    else:
        stock = material.stock or 0
    warehouse_code = getattr(material, 'warehouse', '') or ''
    location_code = ''
    locations = []
    if location_management_enabled():
        # BUG-2026-09-10-003：库位分布——手机端查库存需要回答「货在哪个库位、
        # 各多少」，原 location_code 只给数量最多的一个库位不够用。
        # 有仓库上下文时按仓库过滤（与该仓账面 stock 口径一致），
        # 零库存库位不展示；location_code 保持原语义（数量最多的库位）向后兼容。
        if locations_map is not None:
            # BUG-2026-09-10-004：调用方批量预取（分组时已按数量降序/库位升序）。
            locations = locations_map.get(material.id, [])
            location_code = locations[0]['location'] if locations else ''
        else:
            loc_query = LocationInventory.query.filter_by(material_id=material.id)
            if wh_obj is not None:
                loc_query = loc_query.filter(LocationInventory.warehouse_id == wh_obj.id)
            loc_rows = loc_query.filter(LocationInventory.quantity != 0).order_by(
                LocationInventory.quantity.desc(),
                LocationInventory.location.asc()
            ).all()
            locations = [
                {'location': row.location, 'quantity': float(format_quantity(row.quantity or 0) or 0)}
                for row in loc_rows
            ]
            location_code = loc_rows[0].location if loc_rows else ''
    return {
        'id': material.id,
        'code': material.code or '',
        'name': material.name or '',
        'status': material.status or 'active',
        'brand': material.brand or '',
        'spec': material.spec or '',
        'storage_location': getattr(material, 'storage_location', None) or '',
        'supply_type': getattr(material, 'supply_type', None) or '',
        'lead_time_days': int(getattr(material, 'lead_time_days', 0) or 0),
        'unit': material.unit.name if material.unit else '',
        'unit_id': material.unit.id if material.unit else None,
        **({'price': float(material.price or 0)} if price_dimension_enabled() else {}),
        'stock': float(format_quantity(stock) or 0),
        # BUG-2026-09-10-003：补最低库存/补货点——Android 查库存「库存充足/不足」
        # 徽标按 stock > min_stock 判断，此前 payload 不下发该字段导致恒按 0 比较，
        # 退化为"大于 0 即充足"，现场误导。
        'min_stock': float(material.min_stock or 0),
        'reorder_point': float(material.reorder_point or 0),
        'warehouse_code': warehouse_code,
        'location_code': location_code,
        'locations': locations,
    }


def api_json_success(data=None, message='操作成功'):
    return jsonify({'status': 'success', 'success': True, 'msg': message, 'message': message, 'data': data or {}})


def parse_api_lines(payload):
    lines = payload.get('lines') if isinstance(payload, dict) else None
    if not isinstance(lines, list) or not lines:
        return None, '明细不能为空'

    parsed = []
    for index, line in enumerate(lines, start=1):
        if not isinstance(line, dict):
            return None, f'第 {index} 行格式错误'
        code = (line.get('material_code') or line.get('code') or '').strip()
        if not code:
            return None, f'第 {index} 行缺少物料编码'
        quantity = parse_bounded_number(line.get('quantity'), 0)
        if quantity is None or quantity <= 0:
            return None, f'第 {index} 行数量必须是 0 至 1000000000000 的有限数字'
        material = Material.query.filter_by(code=code).first()
        if not material:
            return None, f'物料不存在：{code}'
        if material.status == 'inactive':
            return None, f'物料 {code} 已停用，不能用于新单据'
        from services.device_quantities import check_device_quantity
        try:
            check_device_quantity(material, line.get('quantity'))
        except ValueError as error:
            return None, f"第 {index} 行 {code} {material.name} 数量 {line.get('quantity')}：{error}"
        quantity = round_to_2_decimals(quantity)
        if quantity <= 0:
            return None, f'第 {index} 行数量四舍五入到两位后必须大于零'
        parsed.append((material, quantity, line))
    return parsed, None


def _in_order_payload(order):
    """Build mobile-friendly inbound order payload."""
    return {
        'id': order.id,
        'order_no': order.order_no,
        'date': order.date.isoformat() if order.date else '',
        'business_type': order.business_type or '',
        'warehouse': order.warehouse or '',
        'status': order.status or '',
        'total_amount': round_to_2_decimals(order.total_amount or 0) if price_dimension_enabled() else None,
        'operator': order.operator.username if order.operator else '',
        'remark': order.remark or '',
        'created_at': order.created_at.isoformat() if order.created_at else '',
        'item_count': len(order.items) if order.items else 0,
    }


def _in_order_detail_payload(order):
    """Build mobile-friendly inbound order detail payload."""
    payload = _in_order_payload(order)
    payload['items'] = [
        {
            'id': item.id,
            'material_code': item.material.code if item.material else '',
            'material_name': item.material.name if item.material else '',
            'material_spec': item.material.spec or '',
            'unit': item.material.unit.name if item.material and item.material.unit else '',
            'quantity': item.quantity or 0,
            'price': round_to_2_decimals(item.price or 0) if price_dimension_enabled() else None,
            'amount': round_to_2_decimals(item.amount or 0) if price_dimension_enabled() else None,
        }
        for item in order.items
    ]
    payload['supplier'] = order.supplier.name if order.supplier else ''
    return payload


def _out_order_payload(order):
    """Build mobile-friendly outbound order payload."""
    from services.out_order_completion import _out_order_party_label
    label = _out_order_party_label(order.business_type)
    department = order.department.name if order.department else ''
    if label == '领料部门':
        party_type = '部门'
        department = department or order.customer or ''
        party = department
    else:
        party_type = label
        party = (order.supplier.name if label == '供应商' and order.supplier else order.customer) or ''
    return {
        'id': order.id,
        'order_no': order.order_no,
        'date': order.date.isoformat() if order.date else '',
        'business_type': order.business_type or '',
        'warehouse': order.warehouse or '',
        'department': department if party_type == '部门' else '',
        'party_type': party_type,
        'party_name': party,
        'status': order.status or '',
        'total_amount': round_to_2_decimals(order.total_amount or 0) if price_dimension_enabled() else None,
        'operator': order.operator.username if order.operator else '',
        'remark': order.remark or '',
        'created_at': order.created_at.isoformat() if order.created_at else '',
        'item_count': len(order.items) if order.items else 0,
    }


def _out_order_detail_payload(order):
    """Build mobile-friendly outbound order detail payload."""
    payload = _out_order_payload(order)
    payload['items'] = [
        {
            'id': item.id,
            'material_code': item.material.code if item.material else '',
            'material_name': item.material.name if item.material else '',
            'material_spec': item.material.spec or '',
            'unit': item.material.unit.name if item.material and item.material.unit else '',
            'quantity': item.quantity or 0,
            'price': round_to_2_decimals(item.price or 0) if price_dimension_enabled() else None,
            'amount': round_to_2_decimals(item.amount or 0) if price_dimension_enabled() else None,
        }
        for item in order.items
    ]
    return payload


MOBILE_API_PAGE_SIZE_MAX = 100
MOBILE_API_PAGE_SIZE_DEFAULT = 20

def _mobile_paginate(query, page, page_size):
    """Return paginated results for mobile API."""
    page = max(1, page or 1)
    page_size = min(max(1, page_size or MOBILE_API_PAGE_SIZE_DEFAULT), MOBILE_API_PAGE_SIZE_MAX)
    total = query.count()
    items = query.offset((page - 1) * page_size).limit(page_size).all()
    return {
        'items': items,
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': max(1, (total + page_size - 1) // page_size) if total > 0 else 0,
    }
