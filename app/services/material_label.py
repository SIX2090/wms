"""One material QR identity for printed labels, H5 and Android scanners."""
import base64
import io
import os
from urllib.parse import parse_qs, urlencode, urlsplit

from flask import request


def material_scan_code(value):
    """Accept legacy plain codes and our material-detail URLs without fetching them."""
    value = (value or '').strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ('http', 'https') and parsed.netloc and parsed.path == '/mobile/material':
            values = parse_qs(parsed.query).get('code', [])
            return values[0] if len(values) == 1 else ''
    except ValueError:
        pass
    return value


def material_label_qr(code, base_url=None):
    """Embed the PNG so signed print pages do not need login-only image endpoints."""
    import qrcode
    base = (base_url or os.environ.get('WMS_PUBLIC_URL') or request.url_root).rstrip('/')
    parsed = urlsplit(base)
    if (parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.query or parsed.fragment
            or parsed.username or parsed.password or parsed.path):
        raise ValueError('WMS_PUBLIC_URL 必须是可访问的 HTTP/HTTPS 系统地址')
    target = base + '/mobile/material?' + urlencode({'code': code})
    image = qrcode.make(target, box_size=8, border=4)
    output = io.BytesIO()
    image.save(output, format='PNG')
    return {'qrcode': target, 'qrcode_png': base64.b64encode(output.getvalue()).decode('ascii')}


def _resolve_warehouse_ref(warehouse_ref):
    """将仓库对象、仓库 ID 或仓库名解析为可用于仓库级流水聚合的对象或文本。"""
    if warehouse_ref is None:
        return None
    if hasattr(warehouse_ref, 'id') and hasattr(warehouse_ref, 'name'):
        return warehouse_ref
    raw = str(warehouse_ref).strip()
    if not raw or raw == '0':
        return None
    from models import Warehouse
    if raw.isdigit():
        found = Warehouse.query.filter_by(id=int(raw)).first()
        if found is not None:
            return found
    found = Warehouse.query.filter((Warehouse.name == raw) | (Warehouse.code == raw)).first()
    return found if found is not None else raw


def resolve_label_material_stocks(materials, warehouse=None, warehouse_by_material=None):
    """按仓库级流水口径解析标签打印展示库存（R2 / A11，绝不裸读 Material.stock 总账）。

    - 显式传入 warehouse（对象/ID/名称）：严格返回该仓库的流水库存，多仓互不串仓；
    - 传入 warehouse_by_material（如入库单明细按来源单仓库分组）：按各自仓库精确聚合；
    - 未指定仓库（物料列表跨仓打印）：按 StockTransaction 汇总全部仓库流水之和（汇总=各仓之和）。
    """
    from collections import defaultdict
    from db import db
    from models import StockTransaction
    from services.stock_primitives import get_warehouse_stock_quantities_for_materials

    material_ids = sorted({m.id for m in (materials or ()) if getattr(m, 'id', None) is not None})
    if not material_ids:
        return {}

    resolved_wh = _resolve_warehouse_ref(warehouse)
    if resolved_wh is not None:
        wh_stocks = get_warehouse_stock_quantities_for_materials(resolved_wh, material_ids=material_ids)
        return {mid: float(wh_stocks.get(mid, 0.0) or 0.0) for mid in material_ids}

    if warehouse_by_material:
        grouped = defaultdict(list)
        unresolved = []
        for mid in material_ids:
            ref = _resolve_warehouse_ref(warehouse_by_material.get(mid))
            if ref is not None:
                grouped[ref].append(mid)
            else:
                unresolved.append(mid)
        result = {}
        for wh_obj, mids in grouped.items():
            wh_stocks = get_warehouse_stock_quantities_for_materials(wh_obj, material_ids=mids)
            for mid in mids:
                result[mid] = float(wh_stocks.get(mid, 0.0) or 0.0)
        if unresolved:
            rows = (
                db.session.query(
                    StockTransaction.material_id,
                    db.func.coalesce(db.func.sum(StockTransaction.quantity), 0.0),
                )
                .filter(StockTransaction.material_id.in_(unresolved))
                .group_by(StockTransaction.material_id)
                .all()
            )
            agg = {mid: float(qty or 0.0) for mid, qty in rows}
            for mid in unresolved:
                result[mid] = agg.get(mid, 0.0)
        return result

    rows = (
        db.session.query(
            StockTransaction.material_id,
            db.func.coalesce(db.func.sum(StockTransaction.quantity), 0.0),
        )
        .filter(StockTransaction.material_id.in_(material_ids))
        .group_by(StockTransaction.material_id)
        .all()
    )
    agg = {mid: float(qty or 0.0) for mid, qty in rows}
    return {mid: agg.get(mid, 0.0) for mid in material_ids}
