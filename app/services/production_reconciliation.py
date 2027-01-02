# -*- coding: utf-8 -*-
"""生产齐套试算、物料反查 BOM 与委外核销汇总服务（零 DDL、只读核算）。

业务口径参考台湾鼎捷 ERP（易飞 / T100《BOM 物料清单》《工单齐套模拟》《委外加工核销》）：
1. BOM 齐套试算：可用库存 = max(0, 仓库当前库存 − 销售订单已确认未发占用 − 同仓工单计划待领)，
   最大可产齐套数 = min(floor(可用库存 / 单套用量))；
2. 委外核销：按已完成收货数量（含不良报废）结合办单时保存的 BOM 用量折算理论耗料；
   依据缺失时仅列实发与退料，不推算实际在手余料；
3. 委外余料退回：复用其他入库单（purpose 含原委外单号前缀）追溯已退回余料。
"""
from __future__ import annotations

from collections import OrderedDict
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import math


def _to_dec(value) -> Decimal:
    try:
        v = float(value or 0)
        if not math.isfinite(v):
            return Decimal(0)
        return Decimal(str(v))
    except (TypeError, ValueError):
        return Decimal(0)


def _round2(value: Decimal) -> float:
    return float(value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def _ordinary_kit(bom, warehouse, sets):
    from sqlalchemy.orm import selectinload
    from models import BOM, BOMItem, Material
    from services.work_order_branch import _pending_work_quantities
    active = BOM.query.filter_by(status='active').options(
        selectinload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
        selectinload(BOM.items).joinedload(BOMItem.unit)).all()
    return calculate_bom_kitting(bom, warehouse, sets, active_boms=active,
                                 work_order_plans=_pending_work_quantities(warehouse.id))


def calculate_bom_kitting(bom, warehouse, sets=1.0, *, active_boms=(), work_order_plans=None):
    """计算指定 BOM 在目标仓库按目标套数生产时的齐套、缺料与最大可产套数。"""
    from services.stock_primitives import get_committed_quantities, get_warehouse_stock_quantities

    sets_dec = _to_dec(sets)
    if sets_dec <= 0:
        raise ValueError('生产套数必须大于 0')
    if warehouse is None:
        raise ValueError('请选择有效的领料仓库')

    stock_map = get_warehouse_stock_quantities(warehouse) or {}
    committed_map = get_committed_quantities(warehouse.id) or {}
    planned = work_order_plans or {}

    # 同一仓的半成品只能用一次。先核对版本、单位、环路，再试算，不写库存。
    by_code = {}
    for candidate in active_boms:
        by_code.setdefault(candidate.product_code.strip(), []).append(candidate)
    edges = {}
    def prepare(node, stack):
        if node.id in stack or len(stack) >= 8:
            raise ValueError(f'BOM {node.bom_no} 存在循环或超过 8 层，请核对')
        if not node.items:
            raise ValueError(f'BOM {node.bom_no} 没有明细')
        lines = []
        for item in node.items:
            mat = item.material
            if not mat or mat.status == 'inactive':
                raise ValueError(f'BOM {node.bom_no} 存在无效或停用物料')
            if item.unit and item.unit != mat.unit:
                raise ValueError(f'物料 {mat.code} 用量单位与库存单位不符')
            qty, scrap = _to_dec(item.quantity), _to_dec(item.scrap_rate)
            if qty <= 0 or qty != qty.quantize(Decimal('0.01')) or not 0 <= scrap < 1:
                raise ValueError(f'物料 {mat.code} 用量须为正且最多两位小数，请核对用量和损耗')
            code = mat.code.strip()
            options = by_code.get(code, [])
            options = [c for c in options if c.parent_bom_id == node.id] or options
            if len(options) > 1:
                raise ValueError(f'物料 {code} 有多份启用 BOM，请明确选择子件版本')
            child = options[0] if options else None
            if child:
                prepare(child, stack | {node.id})
            lines.append((item, qty * (1 + scrap), child))
        edges[node.id] = lines
    prepare(bom, set())

    def available_qty(mid):
        return max(Decimal(0), _to_dec(stock_map.get(mid)) - _to_dec(committed_map.get(mid))
                   - _to_dec(planned.get(mid)))

    def plan(count):
        result = OrderedDict()
        def expand(node, multiplier):
            for item, usage, child in edges[node.id]:
                mid = item.material_id
                previous = result.get(mid, (item, Decimal(0)))[1]
                required = multiplier * usage
                if child:
                    taken = min(required, max(Decimal(0), available_qty(mid) - previous))
                    if taken < required:
                        expand(child, required - taken)
                    required = taken
                if required:
                    result[mid] = (item, previous + required)
        expand(bom, count)
        return result

    grouped = plan(sets_dec)
    rows = []
    min_sets = None
    shortage_count = 0
    for mid, (item, required) in grouped.items():
        mat = item.material
        if required != required.quantize(Decimal('0.01')):
            raise ValueError(f'物料 {mat.code} 按套数计算的用量超过两位小数，请核对')
        per_set = required / sets_dec
        wh_stock = _to_dec(stock_map.get(mid, 0))
        committed = _to_dec(committed_map.get(mid, 0))
        available = available_qty(mid)
        shortage = max(Decimal(0), required - available)
        if shortage > Decimal('0.000001'):
            shortage_count += 1
        max_for_item = int((available / per_set).to_integral_value(rounding=ROUND_DOWN))
        min_sets = max_for_item if min_sets is None else min(min_sets, max_for_item)
        rows.append({
            'material_id': mid,
            'material_code': mat.code,
            'material_name': mat.name,
            'spec': mat.spec or '',
            'unit': item.unit.name if item.unit else (mat.unit.name if mat.unit else ''),
            'usage': (item.usage or '').strip(),
            'inactive': False,
            'per_set_qty': _round2(per_set),
            'required_qty': _round2(required),
            'warehouse_stock': _round2(wh_stock),
            'committed_qty': _round2(committed),
            'work_order_qty': _round2(_to_dec(planned.get(mid))),
            'available_stock': _round2(available),
            'shortage_qty': _round2(shortage),
            'max_sets': max_for_item,
            'kitted': shortage <= Decimal('0.000001'),
        })

    if len(edges) > 1:
        # 现货用完后才耗用下阶零件，不能用本批平均用量线性外推。
        lo, hi = 0, 1
        def feasible(count):
            return all(q <= available_qty(mid) for mid, (_, q) in plan(count).items())
        while feasible(hi):
            lo, hi = hi, hi * 2
        while hi - lo > 1:
            mid_count = (lo + hi) // 2
            if feasible(mid_count):
                lo = mid_count
            else:
                hi = mid_count
        min_sets = lo

    return {
        'bom_id': bom.id,
        'bom_no': bom.bom_no,
        'product_code': bom.product_code,
        'product_name': bom.product_name,
        'version': bom.version,
        'warehouse_id': warehouse.id,
        'warehouse_name': warehouse.name,
        'sets': _round2(sets_dec),
        'max_producible_sets': min_sets if min_sets is not None else 0,
        'is_kitted': bool(rows) and shortage_count == 0,
        'shortage_count': shortage_count,
        'total_material_count': len(rows),
        'items': rows,
    }


def find_boms_using_material(*, material_id=None, keyword='', limit=100):
    """反查引用指定物料（ID 或编码/名称关键词）的全部 BOM 明细（Where-Used）。"""
    from sqlalchemy.orm import joinedload
    from db import db
    from models import BOM, BOMItem, Material, Unit

    query = (
        BOMItem.query
        .join(BOM, BOMItem.bom_id == BOM.id)
        .join(Material, BOMItem.material_id == Material.id)
        .outerjoin(Unit, BOMItem.unit_id == Unit.id)
        .options(
            joinedload(BOMItem.bom),
            joinedload(BOMItem.material).joinedload(Material.unit),
            joinedload(BOMItem.unit),
        )
    )
    if material_id:
        query = query.filter(BOMItem.material_id == int(material_id))
    else:
        kw = (keyword or '').strip()
        if not kw:
            return []
        query = query.filter(db.or_(
            Material.code.icontains(kw, autoescape=True),
            Material.name.icontains(kw, autoescape=True),
            Material.spec.icontains(kw, autoescape=True),
        ))

    items = (
        query.order_by(BOM.status.asc(), BOM.bom_no.asc(), BOMItem.id.asc())
        .limit(max(1, min(int(limit or 100), 300)))
        .all()
    )
    rows = []
    for item in items:
        bom = item.bom
        mat = item.material
        unit_name = (
            (item.unit.name if item.unit else '')
            or (mat.unit.name if mat and mat.unit else '')
        )
        rows.append({
            'bom_id': bom.id,
            'bom_no': bom.bom_no,
            'product_code': bom.product_code,
            'product_name': bom.product_name,
            'version': bom.version or '',
            'bom_status': bom.status or 'active',
            'material_id': mat.id if mat else item.material_id,
            'material_code': mat.code if mat else '',
            'material_name': mat.name if mat else '',
            'spec': (mat.spec or '') if mat else '',
            'quantity': _round2(_to_dec(item.quantity)),
            'unit': unit_name,
            'usage': item.usage or '',
            'detail_url': f'/bom/{bom.id}',
        })
    return rows


def freeze_subcontract_bom(product_lines, bom_nodes, default_bom_by_code):
    """Capture per-product unit requirements before the first BOM issue draft."""
    from services.work_order_service import build_work_order_material_snapshot

    basis = {}
    for product in product_lines:
        bom_id = product.get('bom_id') or default_bom_by_code.get(product['material_code'])
        if not bom_id:
            continue
        expanded = build_work_order_material_snapshot(bom_id, bom_nodes, 1, retain_factor=True)
        if not expanded['lines'] or expanded['cycle_detected'] or expanded['max_depth_reached']:
            continue
        basis[str(product['material_id'])] = {
            'bom_id': bom_id, 'bom_no': bom_nodes[bom_id]['bom_no'], 'lines': expanded['lines'],
        }
    return basis


def build_subcontract_reconciliation(order):
    """构建委外订单详情页「委外核销汇总」（产品收货/报废/加工费 + 原材料实发/BOM耗料/余料）。"""
    from sqlalchemy.orm import joinedload, selectinload
    from models import InOrder, InOrderItem, Material

    # 1. 产品级计划、已收、待收、报废、加工费汇总
    product_map = OrderedDict()
    for item in (order.items or ()):
        mid = item.material_id
        if not mid:
            continue
        mat = item.material
        unit_name = (
            (item.unit.name if getattr(item, 'unit', None) else '')
            or (mat.unit.name if mat and getattr(mat, 'unit', None) else '')
        )
        entry = product_map.get(mid)
        if entry is None:
            product_map[mid] = {
                'material_id': mid,
                'code': mat.code if mat else '',
                'name': mat.name if mat else '',
                'spec': (mat.spec or '') if mat else '',
                'unit': unit_name,
                'planned_qty': _to_dec(item.quantity),
                'received_qty': Decimal(0),
                'pending_receive_qty': Decimal(0),
                'scrap_qty': Decimal(0),
                'processing_amount': Decimal(0),
                'bom': None,
            }
        else:
            entry['planned_qty'] += _to_dec(item.quantity)

    for rec in (order.receive_orders or ()):
        for ritem in (rec.items or ()):
            mid = ritem.material_id
            if not mid:
                continue
            entry = product_map.get(mid)
            if entry is None:
                mat = ritem.material
                entry = {
                    'material_id': mid,
                    'code': mat.code if mat else '',
                    'name': mat.name if mat else '',
                    'spec': (mat.spec or '') if mat else '',
                    'unit': mat.unit.name if mat and getattr(mat, 'unit', None) else '',
                    'planned_qty': Decimal(0),
                    'received_qty': Decimal(0),
                    'pending_receive_qty': Decimal(0),
                    'scrap_qty': Decimal(0),
                    'processing_amount': Decimal(0),
                    'bom': None,
                }
                product_map[mid] = entry
            qty = _to_dec(ritem.quantity)
            scrap = _to_dec(getattr(ritem, 'scrap_quantity', 0))
            amt = _to_dec(getattr(ritem, 'amount', 0))
            if rec.status == 'completed':
                entry['received_qty'] += qty
                entry['scrap_qty'] += scrap
                entry['processing_amount'] += amt
            elif rec.status == 'pending':
                entry['pending_receive_qty'] += qty

    bom_basis = getattr(order, 'bom_snapshot', None) or {}
    snapshot_ids = {line['material_id'] for bom in bom_basis.values() for line in bom['lines'] if line['material_id']}
    materials_by_id = {
        mat.id: mat for mat in Material.query.filter(Material.id.in_(snapshot_ids)).all()
    } if snapshot_ids else {}

    products = []
    bom_complete = bool(product_map)
    for entry in product_map.values():
        bom = bom_basis.get(str(entry['material_id']))
        entry['bom'] = bom
        if bom is None:
            bom_complete = False
        remaining = max(Decimal(0), entry['planned_qty'] - entry['received_qty'])
        products.append({
            'material_id': entry['material_id'],
            'code': entry['code'],
            'name': entry['name'],
            'spec': entry['spec'],
            'unit': entry['unit'],
            'planned_qty': _round2(entry['planned_qty']),
            'received_qty': _round2(entry['received_qty']),
            'pending_receive_qty': _round2(entry['pending_receive_qty']),
            'remaining_qty': _round2(remaining),
            'scrap_qty': _round2(entry['scrap_qty']),
            'processing_amount': _round2(entry['processing_amount']),
            'bom_id': bom['bom_id'] if bom else None,
            'bom_no': bom['bom_no'] if bom else '',
        })

    # 2. 原材料实发汇总 + 理论耗料（仅对已配置启用 BOM 的委外产品折算）
    mat_map = OrderedDict()

    def _ensure_mat(mat_obj, mid, unit_obj=None):
        row = mat_map.get(mid)
        if row is None:
            unit_name = (
                (unit_obj.name if unit_obj else '')
                or (mat_obj.unit.name if mat_obj and getattr(mat_obj, 'unit', None) else '')
            )
            row = {
                'material_id': mid,
                'code': mat_obj.code if mat_obj else '',
                'name': mat_obj.name if mat_obj else '',
                'spec': (mat_obj.spec or '') if mat_obj else '',
                'unit': unit_name,
                'issued_qty': Decimal(0),
                'pending_issued_qty': Decimal(0),
                'theoretical_consumed_qty': Decimal(0),
                'has_theoretical': False,
                'returned_qty': Decimal(0),
                'pending_returned_qty': Decimal(0),
            }
            mat_map[mid] = row
        return row

    for issue in (order.issue_orders or ()):
        for iitem in (issue.items or ()):
            if not iitem.material_id:
                continue
            row = _ensure_mat(iitem.material, iitem.material_id, getattr(iitem, 'unit', None))
            qty = _to_dec(iitem.quantity)
            if issue.status == 'completed':
                row['issued_qty'] += qty
            elif issue.status == 'pending':
                row['pending_issued_qty'] += qty

    # 按已完成委外收货量（含报废）× BOM 折算理论耗料
    for entry in product_map.values():
        bom = entry['bom']
        if bom is None:
            continue
        consumed_sets = entry['received_qty'] + entry['scrap_qty']
        for line in bom['lines']:
            material_id = line['material_id']
            if not material_id:
                continue
            row = _ensure_mat(materials_by_id.get(material_id), material_id)
            row['has_theoretical'] = True
            row['theoretical_consumed_qty'] += consumed_sets * _to_dec(line['per_unit_qty'])

    # 发料来源优先，旧凭证按完整单号边界识别，同一退料单只取一次。
    from services.subcontract_returns import _returns
    related_return_orders = (
        _returns(order)
        .options(selectinload(InOrder.items).joinedload(InOrderItem.material))
        .order_by(InOrder.date.desc(), InOrder.id.desc())
        .all()
    )
    for ret_ord in related_return_orders:
        if ret_ord.status == 'completed':
            for ritem in (ret_ord.items or ()):
                if not ritem.material_id:
                    continue
                row = _ensure_mat(ritem.material, ritem.material_id)
                row['returned_qty'] += _to_dec(ritem.quantity)
        elif ret_ord.status == 'pending':
            for ritem in (ret_ord.items or ()):
                if not ritem.material_id:
                    continue
                row = _ensure_mat(ritem.material, ritem.material_id)
                row['pending_returned_qty'] = row.get('pending_returned_qty', Decimal(0)) + _to_dec(ritem.quantity)

    materials = []
    for row in mat_map.values():
        # 仅当整单所有委外产品均有启用 BOM 或该子件确有理论耗料时展示理论余料，否则仅按实发-已退展示未核销发料量
        if bom_complete:
            theo = _round2(row['theoretical_consumed_qty'])
            vendor_rem = _round2(row['issued_qty'] - row['theoretical_consumed_qty'] - row['returned_qty'])
        elif row['has_theoretical']:
            theo = _round2(row['theoretical_consumed_qty'])
            vendor_rem = _round2(row['issued_qty'] - row['theoretical_consumed_qty'] - row['returned_qty'])
        else:
            theo = None
            vendor_rem = _round2(row['issued_qty'] - row['returned_qty'])
        materials.append({
            'material_id': row['material_id'],
            'code': row['code'],
            'name': row['name'],
            'spec': row['spec'],
            'unit': row['unit'],
            'issued_qty': _round2(row['issued_qty']),
            'pending_issued_qty': _round2(row['pending_issued_qty']),
            'theoretical_consumed_qty': theo,
            'returned_qty': _round2(row['returned_qty']),
            'vendor_remaining_qty': vendor_rem,
            'vendor_remaining_verified': bom_complete,
        })

    has_completed_issue = any(iss.status == 'completed' for iss in (order.issue_orders or ()))
    summary = {
        'planned_total': _round2(sum((_to_dec(p['planned_qty']) for p in products), Decimal(0))),
        'received_total': _round2(sum((_to_dec(p['received_qty']) for p in products), Decimal(0))),
        'remaining_total': _round2(sum((_to_dec(p['remaining_qty']) for p in products), Decimal(0))),
        'scrap_total': _round2(sum((_to_dec(p['scrap_qty']) for p in products), Decimal(0))),
        'processing_amount_total': _round2(sum((_to_dec(p['processing_amount']) for p in products), Decimal(0))),
        'issued_material_count': len([m for m in materials if m['issued_qty'] > 0]),
        'bom_complete': bom_complete,
        'can_create_return_draft': has_completed_issue,
    }
    return {
        'products': products,
        'materials': materials,
        'related_return_orders': related_return_orders,
        'summary': summary,
    }
