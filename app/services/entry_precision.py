"""Preview only submitted business numbers. The caller validates devices and owns the transaction."""
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json

from flask import current_app, jsonify, request, session
from itsdangerous import BadData, URLSafeTimedSerializer

from utils import round_to_2_decimals


_FIELDS = {
    'quantity': '数量', 'actual_stock': '实盘数量', 'scrap_quantity': '报废数量',
    'price': '单价', 'estimated_price': '预估单价', 'amount': '金额', 'unit_cost': '单位成本',
    'safety_stock': '安全库存', 'min_stock': '最低库存', 'max_stock': '最高库存', 'stock': '期初数量',
}


def review_import_decimals(sheet, columns, *, material_price=False):
    """Use the actual worksheet and column mapping. Do not change raw equipment inputs."""
    if 'code' in columns and 'quantity' in columns:
        from services.device_import_quantities import import_quantity_error
        error = import_quantity_error(sheet, dict(columns, material_code=columns['code']), sheet.title)
        if error:
            return jsonify(status='error', msg=error), 400
    rows = sheet.iter_rows(min_row=2, values_only=True)
    if material_price:
        from core.settings import price_dimension_enabled
        if price_dimension_enabled() and 'material_code' in columns:
            from models import Material
            code_idx = columns['material_code']
            rows = [list(row) for row in rows]
            price_idx = columns.get('price')
            if price_idx is None:
                price_idx = sheet.max_column
                columns = dict(columns, price=price_idx)
            missing = [row for row in rows if code_idx < len(row) and row[code_idx] is not None and
                       (price_idx >= len(row) or row[price_idx] in (None, ''))]
            codes = sorted({str(row[code_idx]).strip() for row in missing})
            prices = {}
            for i in range(0, len(codes), 500):
                prices.update(dict(Material.query.with_entities(Material.code, Material.price)
                                   .filter(Material.code.in_(codes[i:i + 500])).all()))
            for row in missing:
                row.extend([None] * (price_idx + 1 - len(row)))
                row[price_idx] = prices.get(str(row[code_idx]).strip())
    return _review(sheet.title, rows, 2, columns)


def review_copy_decimals(items, *, priced):
    from services.device_quantities import check_device_quantity
    columns = {'quantity': 1}
    if priced:
        columns['price'] = 2
    rows = []
    for item in items:
        try:
            check_device_quantity(item.material, item.quantity, serialized=bool(getattr(item, 'box_no', None)))
        except ValueError as error:
            return jsonify(status='error', msg=str(error)), 400
        if round_to_2_decimals(item.quantity or 0) <= 0:
            return jsonify(status='error', msg='复制数量按两位小数计算后必须大于零'), 400
        rows.append((item.material_id, item.quantity, item.price if priced else None))
    return _review('复制新单', rows, 1, columns, action='复制')


def review_alert_thresholds(materials, payload):
    """Validate both original threshold fields for every selected material."""
    from services.device_quantities import check_device_quantity
    row = [[m.id for m in materials]]
    for name in ('min_stock', 'safety_stock'):
        value = payload.get(name)
        if isinstance(value, list):
            value = value[0] if value else None
        if value is not None and str(value).strip():
            for material in materials:
                check_device_quantity(material, value)
        row.append(value)
    return _review('预警设置', [row], 1, {'min_stock': 1, 'safety_stock': 2}, action='保存')


def review_alert_quantities(items):
    """Resolve equipment from the catalog before previewing the original quantities."""
    from models import Material
    from services.device_quantities import check_device_quantity
    from sqlalchemy.orm import joinedload

    if not items or len(items) > 200:
        return None  # 由原服务报告空单和行数限制。
    try:
        rows = [(int(row.get('material_id') or row.get('id') or 0), row.get('quantity')) for row in items]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('物料标识无效，请重新选择') from exc
    if any(mid <= 0 or mid > 2**63 - 1 for mid, _ in rows):
        raise ValueError('物料标识无效，请重新选择')
    materials = Material.query.options(joinedload(Material.unit), joinedload(Material.category)).filter(
        Material.id.in_([mid for mid, _ in rows])).all()
    lookup = {m.id: m for m in materials}
    for mid, qty in rows:
        if mid in lookup:
            check_device_quantity(lookup[mid], qty)
    return _review('预警补货', rows, 1, {'quantity': 1}, action='生成申请')


def review_paste_decimals(content, *, priced=True):
    """Match the existing code,quantity[,price] text append endpoints."""
    columns = {'quantity': 1}
    if priced:
        columns['price'] = 2
    from models import Material
    from sqlalchemy.orm import joinedload
    from services.device_quantities import device_line_error
    rows = [line.replace('\t', ',').split(',') for line in content.splitlines()]
    codes = sorted({row[0].strip() for row in rows if len(row) > 1})
    lookup = {}
    for index in range(0, len(codes), 500):
        query = Material.query.options(joinedload(Material.unit), joinedload(Material.category))
        lookup.update((m.code, m) for m in query.filter(Material.code.in_(codes[index:index + 500])))
    for number, row in enumerate(rows, 1):
        if len(row) > 1 and row[0].strip() in lookup:
            material = lookup[row[0].strip()]
            error = device_line_error(material, row[1].strip(), number, code=material.code, name=material.name,
                                      serialized=len(row) > 6 and bool(row[6].strip()))
            if error:
                return jsonify(status='error', msg=error), 400
    return _review('粘贴明细', rows, 1, columns)


def review_mobile_decimals(label, rows, columns, *, action='提交'):
    """移动端/扫码入口复用的超两位小数核验（设备整台与空值校验由调用方先行完成）。"""
    return _review(label, rows, 1, columns, action=action, mobile=True)


def _review(label, rows, start, columns, *, action='导入', mobile=False):
    fields = [(columns[key], key) for key in _FIELDS if columns.get(key) is not None]
    if not fields:
        return None
    changes = []
    identity = sha256(json.dumps([request.path, label, fields], ensure_ascii=False).encode())
    for number, row in enumerate(rows, start):
        identity.update(json.dumps(row, default=str, ensure_ascii=False).encode())
        for index, key in fields:
            title = _FIELDS[key]
            if index >= len(row) or row[index] is None:
                continue
            value = str(row[index]).strip()
            try:
                original = Decimal(value)
            except InvalidOperation:
                continue  # Invalid cells still go through the importer's field validation.
            if not original.is_finite() or original.adjusted() > 18:
                continue
            if key == 'actual_stock' and original < 0:
                continue  # 交由盘点导入按原值标记无效行，不能预览成有效的零库存。
            rounded = round_to_2_decimals(value)
            if key == 'safety_stock' and columns.get('min_stock') is not None:
                index_min = columns['min_stock']
                if index_min < len(row) and row[index_min] is not None:
                    rounded = max(rounded, round_to_2_decimals(row[index_min]))
            if original == Decimal(str(rounded)):
                continue
            if original > 0 and not rounded and key in ('quantity', 'stock'):
                return jsonify(status='error', msg=f'第 {number} 行{title} {value} 四舍五入到两位为 0.00，请核对后再{action}'), 400
            changes.append(f'第 {number} 行{title} {value} → {rounded:.2f}')
    if not changes:
        return None
    confirmation = request.headers.get('X-WMS-Decimal-Confirmation') or request.form.get('decimal_confirmation')
    if mobile:
        # 移动端 JSON 请求的数量行不含仓库、物料等上下文。只签发摘要，回执重放由入口先行处理。
        context = [request.method, request.args.to_dict(flat=False), request.get_json(silent=True),
                   session.get('_user_id'), request.headers.get('Authorization')]
        identity.update(json.dumps(context, sort_keys=True, ensure_ascii=False).encode())
        signer = URLSafeTimedSerializer(current_app.secret_key, salt='wms-mobile-decimal-review')
        if confirmation:
            try:
                if signer.loads(confirmation, max_age=600) == identity.hexdigest():
                    return None
            except BadData:
                confirmation = None  # 无效或过期时重新展示本次原值和舍入结果。
        fingerprint = signer.dumps(identity.hexdigest())
    else:
        fingerprint = identity.hexdigest()
        if confirmation == fingerprint:
            return None
    rule = '按两位小数和最低库存调整' if 'safety_stock' in columns else '四舍五入到两位'
    msg = f'「{label}」有 {len(changes)} 处将{rule}，确认后才{action}。'
    response = jsonify(status='error', success=False, code='DECIMAL_REVIEW', confirmation=fingerprint, action=action,
                       msg=msg + '\n' + '\n'.join(changes))
    response.headers['X-WMS-Decimal-Review'] = '1'
    return response, 409
