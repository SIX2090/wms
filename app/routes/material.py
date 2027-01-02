#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 物料（material）域路由。
#
# 批量拆分模式：与供应商域、分类域一致，采用「register_material_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 material_list），与 app.py 内
# 原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / db / utils / sqlalchemy），不导入 app，避免循环导入。
# - 模型和服务使用各自的实现，应用自定义行为由路由注册时传入。
# - 日志统一使用 current_app.logger 替代 app.logger。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import hashlib
import io
import json
import math
from pathlib import Path

from flask import current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from db import db
from utils import require_role

from core.audit import log_operation
from core.responses import api_error
from core.settings import (
    export_max_rows, import_max_rows, inventory_alert_enabled, material_code_editable,
    price_dimension_enabled,
)
from models import (
    BOM, BOMItem, InOrderItem, InventoryCheckItem, Material, MaterialCategory, MaterialImage,
    OutOrderItem, PurchaseRequestItem, SubcontractItem, Supplier, Unit,
)
from services.device_quantities import requires_whole_quantity
from services.master_filters import build_category_tree_rows
from services.material_copy import (
    _material_similarity_key, generate_material_copy_code, generate_material_copy_name,
    is_material_code_reserved_by_alias, material_name_spec_exists,
)
from services.scan_identity import _reference_key
from services.material_lookup import (
    _material_dedupe_expr, _material_dedupe_key, material_selectable_filter,
)
from services.material_merge_preview import (
    _material_merge_check_pair, material_merge_preview as _preview,
)
from services.material_payloads import serialize_material_with_stock
from services.mobile_lines import parse_bounded_number
from services.operation_history import log_audit
from services.stock_predicates import _material_low_stock_filter
from services.stock_primitives import (
    _acquire_order_write_lock, get_default_warehouse, get_warehouse_stock_quantities,
    get_warehouse_stock_quantities_for_materials,
)
from services.warehouse_validation import validate_inventory_warehouse
from utils import (
    normalize_stock_quantity, parse_date_value, parse_int_value,
    round_to_2_decimals, sanitize_text_input, save_upload_image, serialize_material,
    serialize_supplier, serialize_unit, validate_excel_extension, validate_excel_size,
)


# BUG-2026-09-18-002：统一「最低库存 / 安全库存」写入口径，与批量设置
# routes/inventory_alert.py 及 Excel 导入对齐。
#   - 显式把安全库存填得比最低库存还低（reorder_point>0 且 < min_stock）→ 报错；
#   - 安全库存未填（=0）但设了最低库存 → 自动提到最低库存（与批量 update_min-only、
#     导入 clamp 同口径）。
# 目的：保证 safety_stock=max(reorder_point,min_stock) 不小于 min_stock，避免用户填的
# 安全库存被 max() 静默吞掉、danger 档（低于安全库存）消失。
# 返回 (resolved_reorder_point, error_msg)；error_msg 为 None 表示通过。
def _resolve_alert_thresholds(min_stock, reorder_point):
    if reorder_point < min_stock:
        if reorder_point > 0:
            return reorder_point, '安全库存不能低于最低库存'
        reorder_point = min_stock
    return reorder_point, None


def _parse_optional_fk(raw_val, label, model):
    """严格解析可选外键正整数 ID；非法文本或非正整数返回友好错误，不做 minimum 夹紧。"""
    raw_str = (raw_val or '').strip()
    if not raw_str:
        return None, None
    try:
        parsed = int(raw_str)
    except (TypeError, ValueError):
        return None, f'{label}参数格式无效'
    if parsed < 1 or parsed >= 2**63:
        return None, f'{label}参数格式无效'
    if db.session.get(model, parsed) is None:
        return None, f'所选{label}不存在，请刷新页面后重试'
    return parsed, None


def _material_edit_revision(material):
    """Fingerprint fields replaced by the archive editor, independent of stock movements."""
    fields = ('id', 'code', 'name', 'status', 'category_id', 'unit_id', 'supplier_id',
              'brand', 'spec', 'storage_location', 'purpose', 'supply_type', 'lead_time_days',
              'min_stock', 'max_stock', 'reorder_point', 'expiry_date', 'alert_days', 'price', 'remark')
    values = [getattr(material, field) for field in fields]
    return hashlib.sha256(json.dumps(values, default=str).encode()).hexdigest()


# no-test:reason=纯 Excel 模板生成辅助函数（无参无失败分支），已由 test_p2_3_both_material_template_endpoints_identical_http 与 verify_inventory_threshold_naming.py 覆盖
def build_material_import_template_stream():
    """单一物料导入模板生成入口（/material/download_template 与 /export/template/material 共用）。

    表头叫法遵循 Material 模型 docstring 的「库存阈值命名约定」：
    reorder_point 对外一律叫「安全库存」，min_stock 对外一律叫「最低库存」。
    """
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = '物料导入模板'
    headers = ['物料编码', '物料名称', '品牌', '规格', '库位', '单位', '分类', '供应商', '单价', '供应属性', '提前期(天)']
    example = ['MAT-001', '示例物料', 'ABB', '示例规格', 'A-01-01', '个', '原材料', '示例供应商', 0, '外购', 0]
    if inventory_alert_enabled():
        headers.extend(['最低库存', '安全库存'])
        example.extend([0, 0])
    ws.append(headers)
    ws.append(example)
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


_SUPPLY_TYPE_ALIASES = {
    '': None,
    'auto': None,
    '自动': None,
    '自动推导': None,
    '默认': None,
    'purchase': 'purchase',
    '外购': 'purchase',
    '采购': 'purchase',
    'manufacture': 'manufacture',
    '自制': 'manufacture',
    '生产': 'manufacture',
    '自产': 'manufacture',
    'subcontract': 'subcontract',
    '委外': 'subcontract',
    '外协': 'subcontract',
    '委外加工': 'subcontract',
}

_SUPPLY_TYPE_LABELS = {
    'purchase': '外购',
    'manufacture': '自制',
    'subcontract': '委外',
}


def _normalize_supply_type(raw):
    text = str(raw or '').strip()
    if not text:
        return None, None
    key = text.lower()
    if key in _SUPPLY_TYPE_ALIASES:
        return _SUPPLY_TYPE_ALIASES[key], None
    return None, '供应属性仅支持：自动推导（留空）、外购、自制、委外'


def _supply_type_label(val):
    key = str(val or '').strip().lower()
    return _SUPPLY_TYPE_LABELS.get(key, '自动')


def _parse_lead_time_days(raw):
    if raw is None:
        return 0, None
    if isinstance(raw, bool):
        return None, '提前期(天)必须是 0 至 3650 的整数'
    if isinstance(raw, int):
        if 0 <= raw <= 3650:
            return int(raw), None
        return None, '提前期(天)必须是 0 至 3650 的整数'
    text = str(raw).strip()
    if not text:
        return 0, None
    try:
        num = float(text)
    except (TypeError, ValueError):
        return None, '提前期(天)必须是 0 至 3650 的整数'
    if not math.isfinite(num) or num < 0 or num > 3650 or int(num) != num:
        return None, '提前期(天)必须是 0 至 3650 的整数'
    return int(num), None


# no-test:reason=路由注册辅助函数，能力由 material_* 各路由测试覆盖
def register_material_routes(
    app, *,
    MAX_REASONABLE_PRICE,
    MAX_REASONABLE_STOCK,
    _save_material_image_from_url,
    _search_material_images_online,
    ensure_material_dedupe_unique_index,
    find_material_dedupe_conflicts,
    merge_material_duplicates,
):
    from services.material_form_policy import material_page_uses_strict_scripts

    @app.context_processor
    def material_page_script_context():  # no-test:reason=六页面正常及嵌入响应的CSP/导航实际渲染覆盖
        return {'strict_material_scripts': material_page_uses_strict_scripts()}

    @app.route('/material')
    @require_role('warehouse')
    @login_required
    def material_list():
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        # per_page 必须有下限保护，传入 0 或负数会让 paginate 抛 ValueError 导致接口 500
        per_page = max(1, per_page)
        per_page = per_page if per_page in [10, 20, 50, 100, 200] else 20
        # BUG-2026-10-17-016：中文输入法下搜索常带全角数字/字母（１２１００１），
        # LIKE 匹配不到半角编码；NFKC 归一化后再查，避免"明明有物料搜不到"。
        import unicodedata
        search = unicodedata.normalize('NFKC', request.args.get('search', '') or '').strip()
        category_id = request.args.get('category_id', type=int) or 0
        # 树节点只用于浏览。新搜索默认跨分类，旧链接仍支持显式分类查询。
        if search and category_id and request.args.get('search_scope') == 'all':
            filters = {key: request.args[key] for key in (
                'search', 'status', 'stock_filter', 'location_filter', 'per_page',
                'sort', 'order', 'embedded') if key in request.args}
            return redirect(url_for('material_list', **filters))
        stock_filter = (request.args.get('stock_filter') or '').strip()
        if not inventory_alert_enabled() and stock_filter in {'low', 'normal'}:
            stock_filter = ''
        location_filter = (request.args.get('location_filter') or '').strip()
        if location_filter not in ('filled', 'empty'):
            location_filter = ''
        # 停用筛（2026-09-25）：默认只看启用，避免已被停用的重复物料继续占位干扰；
        # 需要清理时切到「停用 / 全部」即可找回并重新启用。
        status_filter = (request.args.get('status') or 'active').strip()
        if status_filter not in ('active', 'inactive', 'all'):
            status_filter = 'active'
        # BUG-F02-01 修复：默认按 code 升序，与其他基础资料一致
        sort_by = request.args.get('sort', 'code')
        sort_order = request.args.get('order', 'asc')
        allowed_sorts = {'code', 'name', 'brand', 'spec', 'storage_location', 'category_id', 'supplier_id', 'stock', 'price', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'code'
        if sort_order not in ('asc', 'desc'):
            sort_order = 'asc'
        all_categories = MaterialCategory.query.order_by(MaterialCategory.code.asc(), MaterialCategory.name.asc(), MaterialCategory.id.asc()).all()
        category_rows = build_category_tree_rows(all_categories)
        category_descendants = {}
        for row in reversed(category_rows):
            cat = row['category']
            ids = [cat.id]
            for child in all_categories:
                if child.parent_id == cat.id:
                    ids.extend(category_descendants.get(child.id, [child.id]))
            category_descendants[cat.id] = sorted(set(ids))

        query = Material.query.options(joinedload(Material.category), joinedload(Material.unit), joinedload(Material.supplier))
        if search:
            query = query.filter(
                db.or_(
                    Material.code.contains(search, autoescape=True),
                    Material.name.contains(search, autoescape=True),
                    Material.brand.contains(search, autoescape=True),
                    Material.spec.contains(search, autoescape=True),
                    Material.storage_location.contains(search, autoescape=True)
                )
            )
        if category_id:
            query = query.filter(Material.category_id.in_(category_descendants.get(category_id, [category_id])))
        if stock_filter == 'low':
            query = query.filter(_material_low_stock_filter())
        elif stock_filter == 'negative':
            query = query.filter(Material.stock < 0)
        if location_filter == 'filled':
            query = query.filter(
                Material.storage_location.isnot(None),
                db.func.trim(Material.storage_location) != '',
            )
        elif location_filter == 'empty':
            query = query.filter(
                db.or_(
                    Material.storage_location.is_(None),
                    db.func.trim(Material.storage_location) == '',
                )
            )
        if status_filter == 'active':
            query = query.filter(material_selectable_filter())
        elif status_filter == 'inactive':
            query = query.filter(Material.status == status_filter)
        sort_column = getattr(Material, sort_by, Material.created_at)
        if sort_order == 'asc':
            query = query.order_by(sort_column.asc())
        else:
            query = query.order_by(sort_column.desc())
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        materials = pagination.items
        units = Unit.query.order_by(Unit.code.asc(), Unit.name.asc()).all()
        suppliers = Supplier.query.order_by(Supplier.code.asc(), Supplier.name.asc()).all()
        return render_template('material.html', materials=materials,
                             categories=all_categories, category_rows=category_rows, units=units, suppliers=suppliers,
                             pagination=pagination, sort_by=sort_by, sort_order=sort_order, per_page=per_page,
                             stock_filter=stock_filter, location_filter=location_filter,
                             category_id=category_id, status_filter=status_filter)

    @app.route('/material/api/list')
    @login_required
    def material_api_list():
        """物料列表API - 支持分页，按需加载关联数据优化性能"""
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 100, type=int)
        # per_page 必须有下限保护，传入 0 或负数会让 paginate 抛 ValueError 导致接口 500
        per_page = max(1, min(per_page, 500))  # 限制最大每页数量
        
        # 性能优化：仅需基础字段时不 JOIN 关联表
        include_relations = request.args.get('include_relations', '0') in ('1', 'true', 'yes')

        # 2026-09-25：下拉数据源默认排除停用物料（历史单据要显示时传 include_inactive=1）
        _sf = material_selectable_filter(
            (request.args.get('include_inactive') or '').strip() in ('1', 'true', 'yes'))
        _q = Material.query
        if _sf is not None:
            _q = _q.filter(_sf)
        
        # 按需加载关联数据，避免不必要的 JOIN
        if include_relations:
            _q = _q.options(
                joinedload(Material.category),
                joinedload(Material.unit),
                joinedload(Material.supplier)
            )
        
        pagination = _q.paginate(page=page, per_page=per_page, error_out=False)
        return jsonify({
            'materials': [{
                'id': m.id,
                'code': m.code,
                'name': m.name,
                'brand': m.brand or '',
                'spec': m.spec,
                'storage_location': m.storage_location or '',
            } for m in pagination.items],
            'total': pagination.total,
            'page': page,
            'per_page': per_page,
            'pages': pagination.pages
        })

    @app.route('/material/api/by_codes')
    @login_required
    def material_api_by_codes():
        """Resolve a bounded batch of exact material codes for document paste imports."""
        warehouse_name = (request.args.get('warehouse') or '').strip()
        warehouse = None
        stock_map = None
        if warehouse_name:
            warehouse, error = validate_inventory_warehouse(warehouse_name)
            if error:
                return api_error(error)
        codes = request.args.getlist('code')
        if not codes or len(codes) > 200 or any(not code.strip() or len(code) > 100 for code in codes):
            return jsonify(status='error', msg='请提供1至200个有效物料编码，每个不超过100字符'), 400
        lower_codes = list(dict.fromkeys(code.strip().lower() for code in codes))
        query = Material.query.filter(db.func.lower(Material.code).in_(lower_codes))
        selectable = material_selectable_filter(False)
        if selectable is not None:
            query = query.filter(selectable)
        rows = query.options(joinedload(Material.unit), joinedload(Material.category)).order_by(Material.code).all()
        if warehouse is not None:
            stock_map = get_warehouse_stock_quantities_for_materials(warehouse, [m.id for m in rows])
        quantity_only = not price_dimension_enabled() or request.args.get('quantity_only') == '1'
        data = [
            dict(serialize_material_with_stock(m, warehouse, stock_map, quantity_only=quantity_only),
                 whole_quantity=requires_whole_quantity(m)) for m in rows
        ]
        return jsonify(status='success', data=data, total=len(rows), page=1, page_size=len(codes), total_pages=1)

    @app.route('/material/api/all')
    @login_required
    def material_api_all():
        """分页返回物料完整数据，避免旧接口静默截断。"""
        warehouse_name = (request.args.get('warehouse') or '').strip()
        warehouse = None
        stock_map = None
        if warehouse_name:
            warehouse, error = validate_inventory_warehouse(warehouse_name)
            if error:
                return api_error(error)
        page = max(1, request.args.get('page', 1, type=int) or 1)
        per_page = request.args.get('per_page', 2000, type=int) or 2000
        per_page = min(max(1, per_page), 2000)
        # 2026-09-25：默认排除停用物料（历史单据要连停用一起显示时传 include_inactive=1）
        _sf = material_selectable_filter(
            (request.args.get('include_inactive') or '').strip() in ('1', 'true', 'yes'))
        _q = Material.query
        if _sf is not None:
            _q = _q.filter(_sf)
        pagination = _q.options(joinedload(Material.unit)).order_by(
            Material.code.asc()
        ).paginate(page=page, per_page=per_page, error_out=False)
        if warehouse is not None:
            stock_map = get_warehouse_stock_quantities_for_materials(
                warehouse, [m.id for m in pagination.items]
            )
        quantity_only = not price_dimension_enabled() or request.args.get('quantity_only') == '1'
        return jsonify({
            'status': 'success',
            'materials': [
                serialize_material_with_stock(m, warehouse, stock_map, quantity_only=quantity_only)
                if warehouse else serialize_material(m, quantity_only=quantity_only)
                for m in pagination.items
            ],
            'total': pagination.total,
            'page': pagination.page,
            'per_page': pagination.per_page,
            'pages': pagination.pages,
            'truncated': pagination.page < pagination.pages,
            'next_page': pagination.next_num if pagination.has_next else None,
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/material/add', methods=['GET', 'POST'])
    @require_role('warehouse')
    @login_required
    def add_material():
        from utils import sync_material_primary_image
        # P1-7③（2026-09-25）：建账（③流水 + ②库位账、①不动）经专用入口
        from services.warehouse_stock_service import apply_opening_balance
        if request.method == 'GET':
            # Add new
            categories = MaterialCategory.query.all()
            units = Unit.query.all()
            suppliers = Supplier.query.all()
            return render_template('material_add.html',
                                 categories=categories,
                                 units=[serialize_unit(unit) for unit in units],
                                 suppliers=[serialize_supplier(supplier) for supplier in suppliers])

        # POST
        # BUG-2026-07-29-002/009 + BUG-2026-11-27-002:
        # 先校验原始去除首尾空白后的长度，再走 sanitize_text_input，避免截断后长度校验失效，
        # 且 purpose/remark 落库时必须使用净化后的变量。
        raw_code = (request.form.get('code') or '').strip()
        raw_name = (request.form.get('name') or '').strip()
        raw_spec = (request.form.get('spec') or '').strip()
        raw_brand = (request.form.get('brand') or '').strip()
        raw_storage_location = (request.form.get('storage_location') or '').strip()
        raw_purpose = (request.form.get('purpose') or '').strip()
        raw_remark = (request.form.get('remark') or '').strip()

        if len(raw_code) > 50:
            return api_error('物料编码不能超过 50 个字符')
        code = sanitize_text_input(raw_code, max_len=50)
        if not code:
            return api_error('请输入物料编码')

        if len(raw_name) > 100:
            return api_error(f'物料名称不能超过 100 个字符（当前 {len(raw_name)}）')
        name = sanitize_text_input(raw_name, max_len=100)
        if not name:
            return api_error('请输入物料名称')

        if Material.query.filter_by(code=code).first() or is_material_code_reserved_by_alias(code):
            return api_error('物料编码已存在或属于已合并物料的历史编码别名，禁止重复使用')

        # BUG-F02-02 修复：物料主数据长度截断防护
        # 防止 DB 静默截断（DB 列宽：code=50/name=100/brand=100/spec=100/storage_location=100/purpose=200/remark=500）
        if len(raw_brand) > 100:
            return api_error('品牌不能超过 100 个字符')
        if len(raw_spec) > 100:
            return api_error(f'物料规格不能超过 100 个字符（当前 {len(raw_spec)}）')
        if len(raw_storage_location) > 100:
            return api_error(f'库位不能超过 100 个字符（当前 {len(raw_storage_location)}）')
        if len(raw_purpose) > 200:
            return api_error(f'用途不能超过 200 个字符（当前 {len(raw_purpose)}）')
        if len(raw_remark) > 500:
            return api_error(f'备注不能超过 500 个字符（当前 {len(raw_remark)}）')

        spec = sanitize_text_input(raw_spec, max_len=100)
        brand = sanitize_text_input(raw_brand, max_len=100)
        storage_location = sanitize_text_input(raw_storage_location, max_len=100)
        purpose = sanitize_text_input(raw_purpose, max_len=200)
        remark = sanitize_text_input(raw_remark, max_len=500)
        if material_name_spec_exists(name, spec, brand):
            return api_error('施耐德订货号重复，请选择已有物料' if _reference_key(brand, spec) else '物料名称、规格和品牌不能同时重复（比较时忽略空格与大小写）')

        # BUG-2026-07-29-005: 库存/价格上限收紧至 99999999.99（拒绝 12 位以上大数）
        initial_stock = parse_bounded_number(request.form.get('stock'), 0, maximum=MAX_REASONABLE_STOCK)
        if initial_stock is None:
            return api_error(f'初始库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
        # Use the same business-precision quantity for total, transaction and location ledgers.
        initial_stock = normalize_stock_quantity(initial_stock)
        initial_price = parse_bounded_number(request.form.get('price'), 0, maximum=MAX_REASONABLE_PRICE)
        if initial_price is None:
            return api_error(f'参考价格必须是 0 至 {MAX_REASONABLE_PRICE:,.2f} 的有限数字')

        expiry_date = (request.form.get('expiry_date') or '').strip()
        expiry_date_parsed = parse_date_value(expiry_date)
        if expiry_date and (not expiry_date_parsed or expiry_date_parsed.isoformat() != expiry_date):
            return api_error('有效期必须是有效日期，格式为 YYYY-MM-DD')
        max_stock_val = parse_bounded_number(request.form.get('max_stock'), 0, maximum=MAX_REASONABLE_STOCK)
        if max_stock_val is None:
            return api_error(f'最高库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')

        # BUG-2026-09-18-002：安全库存不得小于最低库存（与批量设置/导入同口径），
        # 否则 safety_stock=max(reorder_point,min_stock) 会把用户填的安全库存静默吞掉。
        min_stock_val = parse_bounded_number(request.form.get('min_stock'), 0, maximum=MAX_REASONABLE_STOCK)
        if min_stock_val is None:
            return api_error(f'最低库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
        reorder_raw = request.form.get('reorder_point')
        if reorder_raw is None or (isinstance(reorder_raw, str) and not reorder_raw.strip()):
            reorder_raw = request.form.get('safety_stock')
        reorder_point_val = parse_bounded_number(reorder_raw, 0, maximum=MAX_REASONABLE_STOCK)
        if reorder_point_val is None:
            return api_error(f'安全库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
        reorder_point_val, threshold_err = _resolve_alert_thresholds(min_stock_val, reorder_point_val)
        if threshold_err:
            return api_error(threshold_err)

        cat_id, cat_err = _parse_optional_fk(request.form.get('category_id'), '物料分类', MaterialCategory)
        if cat_err:
            return api_error(cat_err)
        unit_id_val, unit_err = _parse_optional_fk(request.form.get('unit_id'), '计量单位', Unit)
        if unit_err:
            return api_error(unit_err)
        sup_id, sup_err = _parse_optional_fk(request.form.get('supplier_id'), '默认供应商', Supplier)
        if sup_err:
            return api_error(sup_err)
        supply_type_val, supply_type_err = _normalize_supply_type(request.form.get('supply_type'))
        if supply_type_err:
            return api_error(supply_type_err)
        lead_time_val, lead_time_err = _parse_lead_time_days(request.form.get('lead_time_days'))
        if lead_time_err:
            return api_error(lead_time_err)

        # 所有字段校验通过后再保存图片，避免校验失败留下磁盘孤儿文件
        image_file = request.files.get('image')
        image_path = None
        if image_file and image_file.filename:
            image_path, image_error = save_upload_image(image_file, subfolder='material_images')
            if image_error:
                return jsonify({'status': 'error', 'msg': image_error}), 400

        def _cleanup_upload_file(rel_path):
            if not rel_path:
                return
            try:
                upload_root = current_app.config.get('UPLOAD_FOLDER') or str(Path(current_app.static_folder) / 'uploads')
                root = (Path(upload_root) / 'material_images').resolve()
                filename = Path(rel_path).name
                target = (root / filename).resolve()
                if target.parent == root:
                    target.unlink(missing_ok=True)
            except OSError:
                pass

        material = Material(
            code=code, name=name, category_id=cat_id, unit_id=unit_id_val,
            supplier_id=sup_id, brand=brand or None, spec=spec,
            storage_location=storage_location or None, stock=initial_stock, purpose=purpose or None,
            supply_type=supply_type_val, lead_time_days=lead_time_val,
            min_stock=round_to_2_decimals(min_stock_val),
            max_stock=round_to_2_decimals(max_stock_val),
            reorder_point=round_to_2_decimals(reorder_point_val),
            expiry_date=expiry_date_parsed,
            alert_days=parse_int_value(request.form.get('alert_days'), 30, minimum=1, maximum=3650),
            price=round_to_2_decimals(initial_price),
            remark=remark or None,
            image=image_path
        )
        db.session.add(material)
        # BUG-2026-08-16-003：初始库存审计流水、库位账与物料在同一事务提交，
        # 消除原"先 commit 物料、再 commit 流水"双提交窗口（中间失败会留下
        # 库存已涨、流水缺失的不一致状态）。
        try:
            db.session.flush()
            # 统一多图：新增物料上传的图片写入 material_image 表（与手机端同目录/同表），
            # 并同步 Material.image 为该图作为 Web 列表主图。
            if image_path:
                db.session.add(MaterialImage(material_id=material.id, image=image_path, sort_order=0))
                sync_material_primary_image(material)
            # BUG-2026-08-04-009 / AUD-015: 新增物料带初始库存时必须归属有效启用仓库，
            # 严禁在无显式仓库且无默认仓库时落入 warehouse_id=NULL 孤儿流水。
            if initial_stock and initial_stock > 0:
                raw_init_wh = (request.form.get('warehouse') or '').strip()
                raw_init_wh_id = request.form.get('warehouse_id')
                if raw_init_wh or raw_init_wh_id not in (None, ''):
                    _target_wh, _wh_err = validate_inventory_warehouse(raw_init_wh, raw_init_wh_id)
                    if _wh_err or _target_wh is None:
                        db.session.rollback()
                        _cleanup_upload_file(image_path)
                        return api_error(_wh_err or '请选择有效的启用仓库后再填写初始库存')
                else:
                    _target_wh = get_default_warehouse()
                    if _target_wh is None or (_target_wh.status or 'active') != 'active':
                        db.session.rollback()
                        _cleanup_upload_file(image_path)
                        return api_error('请先在仓库管理中设置启用默认仓库（或在新增时指定仓库）后再填写初始库存')
                _loc = _target_wh.name
                # P1-7③（2026-09-25）：建账收敛到专用入口 apply_opening_balance。
                ok_open, msg_open = apply_opening_balance(
                    material,
                    initial_stock,
                    warehouse=_target_wh,
                    location=_loc,
                    reference_type='material_initial',
                    reference_id=material.id, line=material,
                    remark='新增物料初始库存',
                )
                if not ok_open:
                    db.session.rollback()
                    _cleanup_upload_file(image_path)
                    return api_error(f'初始库存写入库位账失败：{msg_open}')
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            _cleanup_upload_file(image_path)
            current_app.logger.error(f'物料创建失败: {e}')
            return jsonify({'status': 'error', 'msg': '物料创建失败，编码可能已存在'}), 500
        from services.options_cache import invalidate_options_pool
        invalidate_options_pool('material')
        # BUG-2026-08-16-012：物料新增写结构化变更审计（new_data）
        log_audit(
            'add_material', 'material', material.id,
            target_name=f'{material.code} {material.name}',
            new_data={
                'code': material.code,
                'name': material.name,
                'spec': material.spec or '',
                'brand': material.brand or '',
                'storage_location': material.storage_location or '',
                'category_id': material.category_id,
                'unit_id': material.unit_id,
                'supplier_id': material.supplier_id,
                'price': material.price or 0,
                'stock': material.stock or 0,
                'supply_type': material.supply_type or '',
                'lead_time_days': int(material.lead_time_days or 0),
                'remark': material.remark or '',
            },
        )
        current_app.logger.info(f'物料创建成功：{material.code}')
        return jsonify({'status': 'success', 'msg': '物料新增成功'})

    @app.route('/material/<int:id>', methods=['GET'])
    @login_required
    def get_material(id):
        """Return a material record as JSON."""
        material = db.session.get(Material, id)
        if not material:
            return api_error('物料不存在')

        return jsonify({
            'status': 'success',
            'material': {
                'id': material.id,
                'edit_revision': _material_edit_revision(material),
                'code': material.code,
                'name': material.name,
                'category_id': material.category_id,
                'unit_id': material.unit_id,
                'supplier_id': material.supplier_id,
                'brand': material.brand or '',
                'spec': material.spec or '',
                'storage_location': material.storage_location or '',
                'purpose': material.purpose or '',
                'supply_type': material.supply_type or '',
                'lead_time_days': int(material.lead_time_days or 0),
                'min_stock': material.min_stock or 0,
                'max_stock': material.max_stock or 0,
                'reorder_point': material.reorder_point or 0,
                'expiry_date': material.expiry_date.strftime('%Y-%m-%d') if material.expiry_date else '',
                'alert_days': material.alert_days or 30,
                **({'price': material.price or 0}
                   if current_user.role in ('admin', 'warehouse') or price_dimension_enabled() else {}),
                'remark': material.remark or '',
                'image': material.image or ''
            }
        })

    @app.route('/material/<int:id>/image_candidates')
    @require_role('warehouse')
    @login_required
    def material_image_candidates(id):
        from flask_login import current_user
        from rate_limit import is_rate_limited, record_failure
        rate_key = f'material_image_candidates:{getattr(current_user, "id", "anon")}'
        if is_rate_limited(rate_key, 20, 60):
            return jsonify({'status': 'error', 'msg': '网上找图过于频繁，请稍后再试'}), 429
        record_failure(rate_key, 60)
        material = Material.query.options(joinedload(Material.category)).get_or_404(id)
        try:
            candidates, query = _search_material_images_online(material)
        except Exception as exc:
            current_app.logger.warning('Material image search failed: %s', exc)
            return jsonify({'status': 'error', 'msg': '网上找图失败，请稍后重试或手动上传图片'}), 502
        return jsonify({
            'status': 'success',
            'query': query,
            'candidates': candidates,
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/material/<int:id>/image_select', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def material_image_select(id):
        material = Material.query.get_or_404(id)
        from request_input import MaterialImageInput, json_object_body
        try:
            image_url = MaterialImageInput.model_validate(json_object_body()).image_url.strip()
        except (ValueError, TypeError):
            return jsonify({'status': 'error', 'msg': '图片参数格式不正确，请选择图片地址'}), 400
        if not image_url:
            return jsonify({'status': 'error', 'msg': '请选择图片'}), 400

        try:
            image_path, error = _save_material_image_from_url(material, image_url)
        except Exception as exc:
            current_app.logger.warning('Material image download failed: %s', type(exc).__name__)
            return jsonify({'status': 'error', 'msg': '下载图片失败，请稍后重试或手动上传图片'}), 502
        if error:
            return jsonify({'status': 'error', 'msg': error}), 400

        from utils import MAX_MATERIAL_IMAGES
        from utils import sync_material_primary_image
        saved = False
        try:
            material, locked = _acquire_order_write_lock(Material, id, ('active', 'inactive', None, ''))
            if not locked:
                return jsonify(status='error', msg='物料正在更新，请稍后重试'), 409
            images = MaterialImage.query.filter_by(material_id=id).order_by(MaterialImage.sort_order, MaterialImage.id).all()
            if len(images) >= MAX_MATERIAL_IMAGES:
                return jsonify(status='error', msg=f'每个物料最多保存 {MAX_MATERIAL_IMAGES} 张图片，请先移除一张'), 400
            for order, image in enumerate(images, start=1):
                image.sort_order = order
            db.session.add(MaterialImage(material_id=id, image=image_path, sort_order=0))
            db.session.flush()
            sync_material_primary_image(material)
            db.session.commit()
            saved = True
            log_operation('网上找图绑定物料图片', f'{material.code} {material.name}', 'material', material.id)
            return jsonify({
                'status': 'success',
                'msg': '图片已保存',
                'image': image_path,
                'image_url': url_for('static', filename=image_path),
            })
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error('Material image bind failed: %s', exc)
            return jsonify({'status': 'error', 'msg': '保存物料图片失败'}), 500
        finally:
            if not saved:
                # The downloader creates a fresh UUID file for this request.
                root = (Path(current_app.static_folder) / 'uploads/material_images').resolve()
                target = (Path(current_app.static_folder) / image_path).resolve()
                if target.parent == root:
                    try:
                        target.unlink(missing_ok=True)
                    except OSError:
                        current_app.logger.warning('未能清理本次未绑定的物料图片')


    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/material/<int:id>/copy', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def copy_material(id):
        """Return a material draft for user review before creating a new record."""
        try:
            source = db.session.get(Material, id)
            if not source:
                return jsonify({'status': 'error', 'msg': '物料不存在'}), 404

            # 生成新的物料编码
            try:
                suggested_code = generate_material_copy_code(source)
                suggested_name = generate_material_copy_name(source.name, source.spec or '')
            except ValueError as e:
                current_app.logger.error(f'生成复制物料草稿失败: {e}')
                return jsonify({'status': 'error', 'msg': str(e) or '生成复制草稿失败，请稍后重试'}), 400

            return jsonify({
                'status': 'success',
                'material': {
                    'source_id': source.id,
                    'code': '',
                    'suggested_code': suggested_code,
                    'name': suggested_name,
                    'source_name': source.name,
                    'category_id': source.category_id,
                    'unit_id': source.unit_id,
                    'supplier_id': source.supplier_id,
                    'brand': source.brand or '',
                    'spec': source.spec or '',
                    'storage_location': source.storage_location or '',
                    'purpose': source.purpose or '',
                    'supply_type': source.supply_type or '',
                    'lead_time_days': int(source.lead_time_days or 0),
                    'min_stock': source.min_stock or 0,
                    'max_stock': source.max_stock or 0,
                    'reorder_point': source.reorder_point or 0,
                    'expiry_date': source.expiry_date.strftime('%Y-%m-%d') if source.expiry_date else '',
                    'alert_days': source.alert_days or 30,
                    **({'price': source.price or 0} if price_dimension_enabled() else {}),
                    'remark': source.remark or '',
                }
            })
        except Exception as e:
            current_app.logger.error(f'复制物料失败: {e}')
            return jsonify({'status': 'error', 'msg': '复制物料失败，请稍后重试'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/material/edit/<int:id>', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def edit_material(id):
        """Update a material record."""
        from utils import MAX_MATERIAL_IMAGES, sync_material_primary_image
        material = db.session.get(Material, id)
        if not material:
            return api_error('物料不存在')

        material, locked = _acquire_order_write_lock(Material, id, ('active', 'inactive', None, ''))
        if not locked or request.form.get('edit_revision') != _material_edit_revision(material):
            db.session.rollback()
            return api_error('档案版本已变化或缺失，请保留输入并重新打开物料后核对', 409)

        def _reject(msg, status_code=400):
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': msg}), status_code

        raw_code = (request.form.get('code') or '').strip()
        raw_name = (request.form.get('name') or '').strip()
        raw_spec = (request.form.get('spec') or '').strip()
        raw_brand = (request.form.get('brand') or '').strip()
        raw_purpose = (request.form.get('purpose') or '').strip()
        raw_remark = (request.form.get('remark') or '').strip()

        if not raw_code:
            return _reject('请输入物料编码')
        if not raw_name:
            return _reject('请输入物料名称')
        # BUG-F02-02 + BUG-2026-11-27-002：先检查原始长度再净化，确保与新增一致且无写锁残留
        if len(raw_code) > 50:
            return _reject(f'物料编码不能超过 50 个字符（当前 {len(raw_code)}）')
        if len(raw_name) > 100:
            return _reject(f'物料名称不能超过 100 个字符（当前 {len(raw_name)}）')
        if len(raw_brand) > 100:
            return _reject('品牌不能超过 100 个字符')
        if len(raw_spec) > 100:
            return _reject(f'物料规格不能超过 100 个字符（当前 {len(raw_spec)}）')
        if len(raw_purpose) > 200:
            return _reject(f'用途不能超过 200 个字符（当前 {len(raw_purpose)}）')
        if 'storage_location' in request.form:
            raw_storage_location = (request.form.get('storage_location') or '').strip()
            if len(raw_storage_location) > 100:
                return _reject(f'库位不能超过 100 个字符（当前 {len(raw_storage_location)}）')
            new_storage_location = sanitize_text_input(raw_storage_location, max_len=100) or None
        else:
            new_storage_location = material.storage_location
        if len(raw_remark) > 500:
            return _reject(f'备注不能超过 500 个字符（当前 {len(raw_remark)}）')

        new_code = sanitize_text_input(raw_code, max_len=50)
        new_name = sanitize_text_input(raw_name, max_len=100)
        if not new_code:
            return _reject('请输入物料编码')
        if not new_name:
            return _reject('请输入物料名称')
        new_spec = sanitize_text_input(raw_spec, max_len=100)
        new_brand = sanitize_text_input(raw_brand, max_len=100)
        new_purpose = sanitize_text_input(raw_purpose, max_len=200)
        new_remark = sanitize_text_input(raw_remark, max_len=500)

        existing = Material.query.filter_by(code=new_code).first()
        if existing and existing.id != id:
            return _reject('物料编码已存在')

        if material_name_spec_exists(new_name, new_spec, new_brand, exclude_id=id):
            return _reject('施耐德订货号重复，请选择已有物料' if _reference_key(new_brand, new_spec) else '物料名称、规格和品牌不能同时重复（比较时忽略空格与大小写）')

        # 停用状态（2026-09-25）：与 Warehouse/Department/Contract 同口径，只允许
        # active/inactive；普通编辑表单不提交状态时保留当前值。
        new_status = (request.form.get('status') or material.status or 'active').strip()
        if new_status not in ('active', 'inactive'):
            return _reject('物料状态只能是启用或停用')

        expiry_date = (request.form.get('expiry_date') or '').strip()
        expiry_date_parsed = parse_date_value(expiry_date)
        if expiry_date and (not expiry_date_parsed or expiry_date_parsed.isoformat() != expiry_date):
            return _reject('有效期必须是有效日期，格式为 YYYY-MM-DD')
        max_stock_val = parse_bounded_number(request.form.get('max_stock'), 0, maximum=MAX_REASONABLE_STOCK)
        if max_stock_val is None:
            return _reject(f'最高库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')

        old_code = material.code
        old_name = material.name
        old_spec = material.spec  # BUG-2026-08-04-005: 赋值前捕获旧规格，否则 spec_changed 永为 False
        # BUG-2026-08-16-012：修改前捕获完整旧值，供结构化变更审计（含单价/角色等敏感字段）
        _audit_old = {
            'code': material.code, 'name': material.name, 'spec': material.spec or '',
            'brand': material.brand or '', 'storage_location': material.storage_location or '',
            'category_id': material.category_id,
            'unit_id': material.unit_id, 'supplier_id': material.supplier_id,
            'supply_type': material.supply_type or '',
            'lead_time_days': int(material.lead_time_days or 0),
            'price': material.price or 0, 'min_stock': material.min_stock or 0,
            'max_stock': material.max_stock or 0, 'remark': material.remark or '',
        }
        code_changed = (old_code != new_code)
        name_changed = (old_name != new_name)
        spec_changed = (old_spec != new_spec)  # 必须在 material.spec = new_spec 之前比较
        if code_changed and not material_code_editable():
            return _reject('系统参数已禁止修改物料编码')

        cat_id, cat_err = _parse_optional_fk(request.form.get('category_id'), '物料分类', MaterialCategory)
        if cat_err:
            return _reject(cat_err)
        unit_id_val, unit_err = _parse_optional_fk(request.form.get('unit_id'), '计量单位', Unit)
        if unit_err:
            return _reject(unit_err)
        sup_id, sup_err = _parse_optional_fk(request.form.get('supplier_id'), '默认供应商', Supplier)
        if sup_err:
            return _reject(sup_err)

        alert_enabled = inventory_alert_enabled()
        min_stock_val = None
        reorder_point_val = None
        if alert_enabled:
            # BUG-2026-09-18-002：同新增——安全库存不得小于最低库存。
            min_stock_val = parse_bounded_number(request.form.get('min_stock'), 0, maximum=MAX_REASONABLE_STOCK)
            if min_stock_val is None:
                return _reject(f'最低库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
            reorder_point_val = parse_bounded_number(request.form.get('reorder_point'), 0, maximum=MAX_REASONABLE_STOCK)
            if reorder_point_val is None:
                return _reject(f'安全库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
            reorder_point_val, threshold_err = _resolve_alert_thresholds(min_stock_val, reorder_point_val)
            if threshold_err:
                return _reject(threshold_err)

        # BUG-2026-08-04-007: 编辑物料价格上限必须与新增一致（MAX_REASONABLE_PRICE），
        # 原来用 MAX_TRANSACTION_PRICE（1 万亿）可绕过新增时的 99999999.99 上限。
        parsed_price = parse_bounded_number(request.form.get('price'), 0, maximum=MAX_REASONABLE_PRICE)
        if parsed_price is None:
            return _reject(f'参考价格必须是 0 至 {MAX_REASONABLE_PRICE:,.2f} 的有限数字')

        if 'supply_type' in request.form:
            supply_type_val, supply_type_err = _normalize_supply_type(request.form.get('supply_type'))
            if supply_type_err:
                return _reject(supply_type_err)
        else:
            supply_type_val = material.supply_type

        if 'lead_time_days' in request.form:
            lead_time_val, lead_time_err = _parse_lead_time_days(request.form.get('lead_time_days'))
            if lead_time_err:
                return _reject(lead_time_err)
        else:
            lead_time_val = int(material.lead_time_days or 0)

        # 所有字段与阈值校验通过后再处理图片上传与上限检查，避免孤儿文件与突破 5 张上限
        image_file = request.files.get('image')
        new_image_path = None
        current_img_count = 0
        if image_file and image_file.filename:
            current_img_count = MaterialImage.query.filter_by(material_id=id).count()
            if current_img_count >= MAX_MATERIAL_IMAGES:
                return _reject(f'每个物料最多保存 {MAX_MATERIAL_IMAGES} 张图片，请先移除一张')
            new_image_path, image_error = save_upload_image(image_file, subfolder='material_images')
            if image_error:
                return _reject(image_error)

        material.code = new_code
        material.name = new_name
        material.category_id = cat_id
        from services.packing import _unit_locked
        if _unit_locked(material, unit_id_val):
            return _reject('已有包装或业务记录，不能变更基本单位')
        material.unit_id = unit_id_val
        material.supplier_id = sup_id
        material.brand = new_brand or None
        material.spec = new_spec
        material.storage_location = new_storage_location
        material.status = new_status
        material.purpose = new_purpose or None
        material.supply_type = supply_type_val
        material.lead_time_days = lead_time_val
        material.max_stock = round_to_2_decimals(max_stock_val)
        if alert_enabled:
            material.min_stock = round_to_2_decimals(min_stock_val)
            material.reorder_point = round_to_2_decimals(reorder_point_val)
            material.alert_days = parse_int_value(request.form.get('alert_days'), 30, minimum=1, maximum=3650)
        material.expiry_date = expiry_date_parsed
        if 'price' in request.form and parsed_price != material.price:
            material.price = round_to_2_decimals(parsed_price)
        material.remark = new_remark or None

        # 级联更新所有关联单据
        cascade_info = []
        # BUG-2026-08-04-005: spec_changed 已在赋值前计算，此处不再重复比较

        if code_changed or name_changed or spec_changed:
            # 1. 更新采购申请明细
            pr_items = PurchaseRequestItem.query.filter_by(material_id=id).all()
            for item in pr_items:
                if code_changed and hasattr(item, 'material_code'):
                    item.material_code = new_code
                if name_changed and hasattr(item, 'material_name'):
                    item.material_name = new_name
                if spec_changed and hasattr(item, 'spec'):
                    item.spec = new_spec
            if pr_items:
                cascade_info.append(f'采购申请 {len(pr_items)} 条')

            # 2. 更新BOM
            bom_records = BOM.query.filter_by(product_code=old_code if code_changed else new_code).all()
            for bom in bom_records:
                if code_changed and hasattr(bom, 'product_code'):
                    bom.product_code = new_code
                if name_changed and hasattr(bom, 'product_name'):
                    bom.product_name = new_name
            if bom_records:
                cascade_info.append(f'BOM {len(bom_records)} 条')

            # 3~7 项均只统计关联条数用于提示（无冗余字段需同步）。
            # BUG-2026-09-05-001/R6：数据库与代码不同步（如库存盘点域缺
            # counted_by 列）时整段查询会抛 OperationalError，把"改个物料名称"
            # 打成 500。统计失败只记日志并跳过该项提示，不阻断保存。
            def _append_related_count(model, label):
                try:
                    n = model.query.filter_by(material_id=id).count()
                except Exception as _count_exc:
                    current_app.logger.warning(
                        '物料编辑级联统计跳过（%s，视为无关联）: %s', label, _count_exc)
                    return 0
                if n:
                    cascade_info.append(f'{label} {n} 条（仅关联，无冗余字段）')
                return n

            # 3. 入库单明细（InOrderItem 仅持有 material_id 外键，无需冗余同步）
            _append_related_count(InOrderItem, '入库单')
            # 4. 领料单明细（OutOrderItem 无冗余 code/name/spec 字段）
            _append_related_count(OutOrderItem, '领料单')
            # 5. 盘点单明细（InventoryCheckItem 无冗余字段）
            _append_related_count(InventoryCheckItem, '盘点单')
            # 6. 委外加工明细（SubcontractItem 无冗余字段）
            _append_related_count(SubcontractItem, '委外单')
            # 7. BOM子项明细（BOMItem 无冗余字段）
            _append_related_count(BOMItem, 'BOM子项')

        # 统一多图：新图片写入 material_image 并同步主图，纳入同一事务原子提交
        if new_image_path:
            db.session.add(MaterialImage(material_id=id, image=new_image_path, sort_order=current_img_count))
            db.session.flush()
            sync_material_primary_image(material)

        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            if new_image_path:
                try:
                    upload_root = current_app.config.get('UPLOAD_FOLDER') or str(Path(current_app.static_folder) / 'uploads')
                    root = (Path(upload_root) / 'material_images').resolve()
                    target = (root / Path(new_image_path).name).resolve()
                    if target.parent == root:
                        target.unlink(missing_ok=True)
                except OSError:
                    pass
            current_app.logger.error(f'物料更新失败: {e}')
            return jsonify({'status': 'error', 'msg': '物料更新失败'}), 500
        # BUG-2026-08-16-012：物料编辑写结构化变更审计（old_data + new_data，含单价变化）
        log_audit(
            'edit_material', 'material', id,
            target_name=f'{material.code} {material.name}',
            old_data=_audit_old,
            new_data={
                'code': material.code, 'name': material.name, 'spec': material.spec or '',
                'brand': material.brand or '', 'storage_location': material.storage_location or '',
                'category_id': material.category_id,
                'unit_id': material.unit_id, 'supplier_id': material.supplier_id,
                'supply_type': material.supply_type or '',
                'lead_time_days': int(material.lead_time_days or 0),
                'price': material.price or 0, 'min_stock': material.min_stock or 0,
                'max_stock': material.max_stock or 0, 'remark': material.remark or '',
            },
        )

        # BUG-2026-11-12-001：编辑改的是 code/name/spec/brand 文本，行数与
        # 最大 id 不变，options_api 的表指纹探测感知不到这一类写入；这里在
        # 全部提交成功后显式失效物料候选池，让全系统筛选下拉立即按新名称/
        # 新规格命中，不再等 300 秒 TTL。新增/删除/停启用/导入/合并均会改变
        # 行数或最大 id，已由 _entity_pool_signature 自动探测，无需再手工失效。
        from services.options_cache import invalidate_options_pool
        invalidate_options_pool('material')

        msg = '物料更新成功'
        if cascade_info:
            msg += f'，已同步更新：{"、".join(cascade_info)}'
        if code_changed:
            msg += '。请换用新编码的物料标签，撤下仍带旧编码的标签。'
        return jsonify({'status': 'success', 'msg': msg})

    @app.route('/material/batch_edit', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_edit_material():
        """批量修改选中物料的品牌、分类、单位、库位或最低库存（仅主数据，不动库存三账）。"""
        import math
        from typing import Annotated, Any
        from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
        from sqlalchemy.exc import IntegrityError

        class BatchEditMaterialUpdates(BaseModel):
            model_config = ConfigDict(extra='forbid')

            brand: str | None = None
            category_id: Any = None
            unit_id: Any = None
            storage_location: str | None = None
            min_stock: Any = None

            @field_validator('brand', 'storage_location', mode='before')
            @classmethod
            def ensure_str_or_none(cls, value):
                if value is not None and not isinstance(value, str):
                    raise ValueError('文本字段格式无效')
                return value

        class BatchEditMaterialRequest(BaseModel):
            model_config = ConfigDict(extra='forbid')

            ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1, max_length=200)
            updates: BatchEditMaterialUpdates

            @field_validator('ids', mode='before')
            @classmethod
            def parse_material_ids(cls, value):
                if not isinstance(value, list):
                    return value
                parsed = []
                for item in value:
                    if isinstance(item, bool):
                        raise ValueError('物料ID格式无效')
                    if isinstance(item, str) and item.isascii() and item.isdecimal():
                        parsed.append(int(item))
                    else:
                        parsed.append(item)
                return parsed

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return api_error('请提交有效的 JSON 参数')
        try:
            req = BatchEditMaterialRequest.model_validate(payload)
        except ValidationError:
            return api_error('参数校验失败：请选择 1 至 200 条物料，并仅提交允许修改的字段')

        fields = set(req.updates.model_fields_set)
        if not fields:
            return api_error('请至少勾选一个要批量修改的字段')

        unique_ids = list(dict.fromkeys(req.ids))
        resolved = {}
        field_label_map = {
            'brand': '品牌',
            'category_id': '分类',
            'unit_id': '单位',
            'storage_location': '库位',
            'min_stock': '最低库存',
        }

        if 'brand' in fields:
            raw_brand = req.updates.brand or ''
            if len(raw_brand.strip()) > 100:
                return api_error('品牌不能超过 100 个字符')
            resolved['brand'] = sanitize_text_input(raw_brand, max_len=100) or None

        if 'storage_location' in fields:
            raw_loc = req.updates.storage_location or ''
            if len(raw_loc.strip()) > 100:
                return api_error('库位不能超过 100 个字符')
            resolved['storage_location'] = sanitize_text_input(raw_loc, max_len=100) or None

        for fk_field, model_cls, label in (
            ('category_id', MaterialCategory, '物料分类'),
            ('unit_id', Unit, '计量单位'),
        ):
            if fk_field not in fields:
                continue
            raw_fk = getattr(req.updates, fk_field)
            if isinstance(raw_fk, bool):
                return api_error(f'{label}参数格式无效')
            if raw_fk is None or (isinstance(raw_fk, str) and not raw_fk.strip()):
                resolved[fk_field] = None
            elif isinstance(raw_fk, int):
                if raw_fk < 1 or raw_fk >= 2**63:
                    return api_error(f'{label}参数格式无效')
                if db.session.get(model_cls, raw_fk) is None:
                    return api_error(f'所选{label}不存在，请刷新页面后重试')
                resolved[fk_field] = raw_fk
            elif isinstance(raw_fk, str):
                fk_id, fk_err = _parse_optional_fk(raw_fk, label, model_cls)
                if fk_err:
                    return api_error(fk_err)
                resolved[fk_field] = fk_id
            else:
                return api_error(f'{label}参数格式无效')

        if 'min_stock' in fields:
            raw_min = req.updates.min_stock
            if isinstance(raw_min, bool) or raw_min is None or (isinstance(raw_min, str) and not raw_min.strip()):
                return api_error('请输入有效的最低库存（大于等于 0 的数字）')
            try:
                parsed_min = float(raw_min)
            except (TypeError, ValueError):
                return api_error('请输入有效的最低库存（大于等于 0 的数字）')
            if not math.isfinite(parsed_min) or parsed_min < 0 or parsed_min > MAX_REASONABLE_STOCK:
                return api_error(f'最低库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
            resolved['min_stock'] = round_to_2_decimals(parsed_min)

        materials = (
            Material.query.filter(Material.id.in_(unique_ids))
            .order_by(Material.code.asc(), Material.id.asc())
            .all()
        )
        found_ids = {m.id for m in materials}
        missing_ids = [mid for mid in unique_ids if mid not in found_ids]
        if missing_ids:
            return api_error(f'部分选中的物料不存在或已被删除（共 {len(missing_ids)} 条），请刷新列表后重试', 404)

        if 'brand' in fields:
            new_brand = resolved['brand']
            batch_id_set = {m.id for m in materials}
            seen_keys = {}
            for m in materials:
                key = (
                    _material_dedupe_key(m.name),
                    _material_dedupe_key(m.spec),
                    _material_dedupe_key(new_brand),
                )
                if key in seen_keys:
                    prev = seen_keys[key]
                    return api_error(
                        f'批量修改品牌冲突：物料 {prev.code} 与 {m.code} 名称、规格相同，'
                        f'修改为同一品牌“{new_brand or "无品牌"}”会导致重复物料，本次未修改任何物料'
                    )
                seen_keys[key] = m
                dup = Material.query.filter(
                    _material_dedupe_expr(Material.name) == key[0],
                    _material_dedupe_expr(Material.spec) == key[1],
                    _material_dedupe_expr(Material.brand) == key[2],
                    ~Material.id.in_(batch_id_set),
                ).order_by(Material.id.asc()).first()
                if dup is not None:
                    return api_error(
                        f'批量修改品牌冲突：物料 {m.code} 修改品牌后将与已有物料 {dup.code}（{dup.name}）'
                        f'的名称、规格、品牌完全重复，本次未修改任何物料'
                    )

        old_snapshots = []
        new_snapshots = []
        for m in materials:
            old_item = {'id': m.id, 'code': m.code}
            new_item = {'id': m.id, 'code': m.code}
            if 'brand' in fields:
                old_item['brand'] = m.brand or ''
                m.brand = resolved['brand']
                new_item['brand'] = m.brand or ''
            if 'category_id' in fields:
                old_item['category_id'] = m.category_id
                m.category_id = resolved['category_id']
                new_item['category_id'] = m.category_id
            if 'unit_id' in fields:
                old_item['unit_id'] = m.unit_id
                from services.packing import _unit_locked
                if _unit_locked(m, resolved['unit_id']):
                    db.session.rollback()
                    return api_error('已有包装或业务记录，不能批量变更基本单位')
                m.unit_id = resolved['unit_id']
                new_item['unit_id'] = m.unit_id
            if 'storage_location' in fields:
                old_item['storage_location'] = m.storage_location or ''
                m.storage_location = resolved['storage_location']
                new_item['storage_location'] = m.storage_location or ''
            if 'min_stock' in fields:
                old_item['min_stock'] = m.min_stock or 0
                old_item['reorder_point'] = m.reorder_point or 0
                m.min_stock = resolved['min_stock']
                if (m.reorder_point or 0) < resolved['min_stock']:
                    m.reorder_point = resolved['min_stock']
                new_item['min_stock'] = m.min_stock
                new_item['reorder_point'] = m.reorder_point
            old_snapshots.append(old_item)
            new_snapshots.append(new_item)

        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return api_error('批量修改失败：存在名称、规格、品牌重复的物料，本次未修改任何物料')
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            current_app.logger.error(f'批量修改物料失败: {e}')
            return jsonify({'status': 'error', 'msg': '批量修改物料失败，请稍后重试'}), 500

        ordered_fields = [f for f in ('brand', 'category_id', 'unit_id', 'storage_location', 'min_stock') if f in fields]
        field_labels = '、'.join(field_label_map[f] for f in ordered_fields)
        log_audit(
            'batch_edit_material',
            'material',
            materials[0].id,
            target_name=f'批量修改物料 {len(materials)} 条（{field_labels}）',
            old_data=old_snapshots,
            new_data={'fields': ordered_fields, 'updates': resolved, 'items': new_snapshots},
        )
        log_operation(
            '批量修改物料',
            f'批量修改 {len(materials)} 条物料（{field_labels}）',
            'material',
        )
        from services.options_cache import invalidate_options_pool
        invalidate_options_pool('material')

        return jsonify({
            'status': 'success',
            'msg': f'已批量修改 {len(materials)} 条物料（{field_labels}）',
            'updated_count': len(materials),
            'updated_fields': ordered_fields,
            'codes': [m.code for m in materials[:20]],
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/material/delete_all', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_all_materials():
        """Disable destructive bulk material deletion in production."""
        return jsonify({'status': 'error', 'msg': '线上系统已禁用删除全部物料，请走停机维护流程'}), 403

    @app.route('/material/<int:id>/set_status', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def set_material_status(id):
        """停用 / 启用物料（2026-09-25）。

        停用只挡「新建单据时还能不能选到它」，**不删数据、不动库存、不影响历史
        单据与报表** —— 停用一个物料绝不能让它的历史数据凭空消失，否则账就对不上。
        与 Warehouse/Department/Contract 同一套 active/inactive 口径。
        """
        # A8：新增 POST 路由必须走 pydantic 输入模型（范式见 routes/category.py:143）
        from pydantic import BaseModel, Field

        class SetMaterialStatusRequest(BaseModel):
            status: str = Field(..., description='目标状态：active / inactive')

        material = db.session.get(Material, id)
        if not material:
            return jsonify({'status': 'error', 'msg': '物料不存在'}), 404
        # 同时接受 JSON body、表单与 query（列表页按钮走 form，脚本可能走 query）
        payload = request.get_json(silent=True) or dict(request.form) or {}
        if 'status' not in payload:
            payload = {'status': request.args.get('status') or ''}
        try:
            req = SetMaterialStatusRequest.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            return jsonify({'status': 'error', 'msg': f'参数校验失败：{exc}'}), 400
        new_status = (req.status or '').strip()
        if new_status not in ('active', 'inactive'):
            return jsonify({'status': 'error', 'msg': '物料状态只能是启用或停用'}), 400
        old_status = material.status or 'active'
        _label = '启用' if new_status == 'active' else '停用'
        if old_status == new_status:
            return jsonify({'status': 'success',
                            'msg': f'物料 {material.code} 已经是{_label}状态'})
        material.status = new_status
        try:
            db.session.commit()
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': f'状态更新失败，请稍后重试或联系管理员'}), 500
        from services.options_cache import invalidate_options_pool
        invalidate_options_pool('material')
        log_audit('update', 'material', material.id,
                  f'物料状态：{old_status} → {new_status}',
                  old_data={'status': old_status}, new_data={'status': new_status})
        return jsonify({'status': 'success', 'msg': f'已{_label}物料 {material.code}',
                        'new_status': new_status})

    @app.route('/material/merge_candidates')
    @require_role('warehouse')
    @login_required
    def material_merge_candidates():
        """MATERIAL-MERGE-HUMAN-001: 人工搜索候选；包含停用档案，不判定可合并性。"""
        from sqlalchemy import or_

        page = max(1, request.args.get('page', 1, type=int))
        keyword = (request.args.get('kw') or '').strip()[:200]
        query = Material.query.options(joinedload(Material.unit))
        source_id = request.args.get('source_id', type=int)
        if source_id:
            query = query.filter(Material.id != source_id)
        if keyword:
            query = query.filter(or_(*(column.contains(keyword, autoescape=True)
                                      for column in (Material.code, Material.name, Material.spec, Material.brand, Material.storage_location))))
        rows = query.order_by(Material.code, Material.id).paginate(page=page, per_page=20, error_out=False)
        return jsonify(status='success', data=[{
            'id': row.id, 'code': row.code, 'name': row.name, 'spec': row.spec or '',
            'brand': row.brand or '', 'storage_location': row.storage_location or '',
            'unit': row.unit.name if row.unit else '',
            'status': row.status or 'active',
        } for row in rows.items], page=rows.page, page_size=20, total=rows.total, total_pages=rows.pages)

    @app.route('/material/merge_preview', methods=['GET', 'POST'])
    @require_role('warehouse')
    @login_required
    def material_merge_preview():
        """合并前的影响面预览（只读）：把「会改多少张单据」摆出来再让人点头。

        合并是不可逆的数据变更 —— 历史单据上显示的物料编号会变成保留的那一个，
        所以必须先预览、后执行，绝不许一键合并。
        """
        # A8：新增 POST 路由必须走 pydantic 输入模型（范式见 routes/category.py:143）
        from pydantic import BaseModel, Field

        class MergePreviewRequest(BaseModel):
            source_code: str = Field(..., description='被合并掉的物料编码')
            target_code: str = Field(..., description='保留下来的物料编码')
            manual_review: bool = Field(False, description='人工合并窗口查看差异，不代表执行合并')
            keep_alias: bool = Field(True, description='预览合并后保留旧编码别名的选项')

        if request.method == 'POST':
            payload = request.get_json(silent=True) or dict(request.form)
        else:
            payload = request.args
        try:
            req = MergePreviewRequest.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            return jsonify({'status': 'error', 'msg': f'参数校验失败：{exc}'}), 400
        source_code = (req.source_code or '').strip()
        target_code = (req.target_code or '').strip()
        if not source_code or not target_code:
            return jsonify({'status': 'error',
                            'msg': '请同时提供被合并的物料编码与保留的物料编码'}), 400
        source = Material.query.filter_by(code=source_code).first()
        target = Material.query.filter_by(code=target_code).first()
        if not source:
            return jsonify({'status': 'error', 'msg': f'找不到物料编码 {source_code}'}), 404
        if not target:
            return jsonify({'status': 'error', 'msg': f'找不到物料编码 {target_code}'}), 404
        try:
            data = _preview(target.id, source.id, allow_identity_difference=req.manual_review)
            from services.material_merge_preview import issue_merge_preview
            data = issue_merge_preview(data, req.keep_alias)
        except ValueError as exc:
            return jsonify({'status': 'error', 'msg': str(exc)}), 400
        return jsonify({'status': 'success', 'data': data})

    @app.route('/material/<int:id>/merge', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def merge_material(id):
        """把本物料合并进另一个物料 —— 一个物料只保留一个物料编号。

        与「停用」的区别：停用后档案与编号仍在库里，仍是一物两码；合并会
        把单据、流水、库位账全部改指并删除被并掉的档案，库里只剩一个编号。
        被并掉的编码会转存为物料别名，扫码/搜索旧编码仍能命中。
        """
        # A8：新增 POST 路由必须走 pydantic 输入模型（范式见 routes/category.py:143）
        from pydantic import BaseModel, Field

        class MergeMaterialRequest(BaseModel):
            target_code: str = Field(..., description='保留下来的物料编码')
            keep_alias: bool = Field(True, description='是否把被并掉的编码转为物料别名')
            confirm: bool = Field(False, description='已看过预览并确认合并')
            identity_confirmed: bool = Field(False, description='人工判定两份档案属于同一物料')
            preview_token: str = Field('', max_length=4096, description='本次合并预览的确认凭证')
            admin_password: str = Field('', max_length=1024, repr=False)

        source = db.session.get(Material, id)
        if not source:
            return jsonify({'status': 'error', 'msg': '物料不存在'}), 404
        payload = request.get_json(silent=True) or dict(request.form) or {}
        try:
            req = MergeMaterialRequest.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            return jsonify({'status': 'error', 'msg': '参数校验失败，请核对合并参数'}), 400
        target = Material.query.filter_by(code=(req.target_code or '').strip()).first()
        if not target:
            return jsonify(
                {'status': 'error',
                 'msg': f'找不到要保留的物料编码 {req.target_code}'}), 404
        # 强制两步：先预览拿到影响面，再带 confirm=1 执行。避免一键误并。
        if not req.confirm:
            try:
                data = _preview(target.id, source.id, allow_identity_difference=req.identity_confirmed)
                from services.material_merge_preview import issue_merge_preview
                data = issue_merge_preview(data, req.keep_alias)
            except ValueError as exc:
                return jsonify({'status': 'error', 'msg': str(exc)}), 400
            return jsonify({'status': 'preview', 'msg': '请先确认合并影响', 'data': data})
        from services.material_delete_authorization import authorize_material_removal
        denied = authorize_material_removal(req.admin_password)
        if denied:
            return denied
        try:
            from services.material_merge_preview import require_merge_preview, MergePreviewChanged
            from sqlalchemy.exc import OperationalError
            # Preserve the existing unit/identity rejection before taking any write lock.
            _material_merge_check_pair(target.id, source.id, req.identity_confirmed)
            require_merge_preview(req.preview_token, target.id, source.id, req.keep_alias, req.identity_confirmed)
            stats = merge_material_duplicates(target.id, source.id, keep_alias=req.keep_alias, identity_confirmed=req.identity_confirmed)
            if stats.get('ledger_regressed'):
                raise ValueError('合并后库存校验不通过，已撤销本次合并，请核对库存。')
            db.session.commit()
        except MergePreviewChanged as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except OperationalError:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '数据库暂忙，请稍后重新预览并确认。'}), 503
        except ValueError as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 400
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            app.logger.exception('合并物料失败')
            return jsonify({'status': 'error', 'msg': f'合并失败：{str(exc)}'}), 500
        from services.options_cache import invalidate_options_pool
        invalidate_options_pool('material')
        log_audit('merge', 'material', target.id,
                  f'合并物料：{stats.get("source_code")} → {target.code}',
                  old_data={'source_id': stats.get('source_id'),
                            'source_code': stats.get('source_code')},
                  new_data={'target_id': target.id, 'target_code': target.code,
                            'stats': {k: v for k, v in stats.items()
                                      if k not in ('ledger_detail',)}})
        _rows = stats.get('total_rows') or sum(
            (stats.get('tables') or {}).values())
        _msg = (f'已把 {stats.get("source_code")} 合并进 {target.code}，'
                f'改指 {_rows} 行，库存 {stats.get("stock_after")}')
        if stats.get('alias'):
            _msg += f'；旧编码 {stats["alias"]} 已转为别名'
        if not stats.get('ledger_ok'):
            # 合并前就对不上的存量账：说清楚，别假装一切正常
            _d = stats.get('ledger_detail') or {}
            _msg += (f'\n注意：该物料三账本来就不平（①={_d.get("one")} '
                     f'③Σ={_d.get("three")}），与本次合并无关，请另行核对')
        # 每合并掉一组就试着补建一次判重唯一索引：存量全部清完的那一刻，
        # 数据库层的一物一码硬保证就自动生效了。
        try:
            _ok, _conflicts = ensure_material_dedupe_unique_index()
            if _ok:
                _msg += '\n已启用数据库级「一物一码」唯一约束'
            else:
                _left = _conflicts or find_material_dedupe_conflicts(limit=50)
                if _left:
                    _msg += f'\n库里还有 {len(_left)} 组重复物料未合并'
        except Exception as exc:  # noqa: BLE001
            app.logger.warning('合并后补建判重唯一索引失败：%s', exc)
        return jsonify({'status': 'success', 'msg': _msg, 'data': stats})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/material/fix_empty_fields', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def fix_empty_fields():
        """使用已有基础资料修复空分类/单位，缺少必要资料时整批拒绝。"""
        count = 0
        try:
            materials = Material.query.filter(
                db.or_(Material.unit_id.is_(None), Material.unit_id == 0,
                       Material.category_id.is_(None), Material.category_id == 0)
            ).all()
            payload = request.get_json(silent=True) if request.is_json else request.form
            if not isinstance(payload, dict):
                return jsonify(status='error', msg='请选择有效的单位和分类'), 400
            # Older callers omit both keys and use only the named defaults.
            targets = {}
            for key, model, name in [('unit_id', Unit, '个'), ('category_id', MaterialCategory, '默认分类')]:
                if key not in payload:
                    targets[key] = model.query.filter_by(name=name).first()
                else:
                    value = str(payload[key])
                    targets[key] = db.session.get(model, int(value)) if value.isascii() and value.isdigit() and len(value) <= 18 else None
                    if value and targets[key] is None:
                        return jsonify(status='error', msg='所选资料无效，请刷新核对'), 400
            default_unit, default_cat = targets['unit_id'], targets['category_id']
            missing = []
            if not default_unit and any(not m.unit_id for m in materials):
                missing.append('计量单位“个”')
            if not default_cat and any(not m.category_id for m in materials):
                missing.append('物料分类“默认分类”')
            if missing:
                return jsonify({'status': 'error', 'msg': '无法修复：请为缺失字段选择有效资料（' + '、'.join(missing) + '），尚未修改物料'}), 400
            for m in materials:
                if not m.unit_id or m.unit_id == 0:
                    m.unit_id = default_unit.id if default_unit else None
                if not m.category_id or m.category_id == 0:
                    m.category_id = default_cat.id if default_cat else None
                count += 1
            db.session.commit()
            if count > 0:
                log_audit(
                    'fix_empty_fields', 'material', 0,
                    target_name=f'批量修复物料空字段 {count} 条',
                    new_data={
                        'count': count,
                        'unit_id': default_unit.id if default_unit else None,
                        'category_id': default_cat.id if default_cat else None,
                    },
                )
                log_operation('修复物料空字段', f'修复 {count} 条物料的空分类/单位', 'material', 0)
            return jsonify({'status': 'success', 'msg': f'已修复 {count} 条物料的空字段'})
        except Exception:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '修复失败'}), 500

    @app.route('/material/delete', methods=['POST'])
    @require_role('admin')
    @login_required
    def delete_material():
        import json
        from typing import Annotated
        from pydantic import BaseModel, Field, ValidationError, field_validator
        from services.material_delete import delete_unused_materials

        class DeleteMaterialsInput(BaseModel):
            ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1, max_length=1000)
            admin_password: str = Field('', max_length=1024, repr=False)

            @field_validator('ids', mode='before')
            @classmethod
            def parse_material_ids(cls, value):
                if not isinstance(value, list):
                    return value
                return [int(item) if isinstance(item, str) and item.isascii() and item.isdecimal()
                        else item for item in value]

        try:
            payload = request.get_json(silent=True) if request.is_json else {
                'ids': json.loads(request.form.get('ids', '[]')),
                'admin_password': request.form.get('admin_password', '')}
            req = DeleteMaterialsInput.model_validate(payload)
        except (ValidationError, json.JSONDecodeError, TypeError, ValueError):
            return api_error('请选择要删除的物料，物料ID须为正整数（每次最多1000条）')
        from services.material_delete_authorization import authorize_material_removal
        denied = authorize_material_removal(req.admin_password)
        if denied:
            return denied
        try:
            result, snapshots = delete_unused_materials(req.ids)
        except Exception:
            db.session.rollback()
            current_app.logger.exception('物料清理检查或提交失败，本次未删除任何物料')
            return api_error('物料引用或库存检查失败，本次未删除任何物料，请稍后重试', 503)

        deleted = result['deleted_count']
        skipped = result['skipped_count']
        failed = result['failed_count']
        message = f'物料清理完成，成功 {deleted} 条，保留 {skipped} 条，失败 {failed} 条'
        log_operation('删除物料', message, 'material')
        if snapshots:
            from services.options_cache import invalidate_options_pool
            invalidate_options_pool('material')
            log_audit('delete_material', 'material', snapshots[0]['id'],
                      target_name=f'删除物料 {deleted} 条', old_data=snapshots,
                      reason=f'成功 {deleted} 条，保留 {skipped} 条，失败 {failed} 条')
        if deleted == 0:
            reasons = '；'.join(item['code'] + '：' + item['reason'] for item in result['items'][:5])
            return jsonify(status='error', msg='删除失败，没有物料被删除；' + reasons, data=result), 400
        return jsonify(status='success', msg=message, data=result)

    @app.route('/material/download_template')
    @login_required
    def download_material_template():
        output = build_material_import_template_stream()
        return send_file(output, download_name='material_import_template.xlsx', as_attachment=True)

    @app.route('/material/export')
    @require_role('warehouse', 'finance')
    @login_required
    def export_material():
        from openpyxl import Workbook
        include_price = price_dimension_enabled()
        wb = Workbook()
        ws = wb.active
        ws.title = '物料数据'
        headers = ['物料编码', '物料名称', '品牌', '规格', '库位', '单位', '分类', '供应商', '当前库存']
        if include_price:
            headers.append('单价')
        if inventory_alert_enabled():
            headers.extend(['最低库存', '安全库存'])
        headers.extend(['供应属性', '提前期(天)'])
        ws.append(headers)
        import unicodedata
        search = unicodedata.normalize('NFKC', request.args.get('search', '') or '').strip()
        stock_filter = (request.args.get('stock_filter') or '').strip()
        if not inventory_alert_enabled() and stock_filter in {'low', 'normal'}:
            stock_filter = ''
        location_filter = (request.args.get('location_filter') or '').strip()
        if location_filter not in ('filled', 'empty'):
            location_filter = ''
        status_filter = (request.args.get('status') or 'active').strip()
        if status_filter not in ('active', 'inactive', 'all'):
            status_filter = 'active'
        sort_by = request.args.get('sort', 'code')
        sort_order = request.args.get('order', 'asc')
        allowed_sorts = {'code', 'name', 'brand', 'spec', 'storage_location', 'category_id', 'supplier_id', 'stock', 'price', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'code'
        if sort_order not in ('asc', 'desc'):
            sort_order = 'asc'
        # BUG-2026-09-05-004：导出此前完全不读 category_id——分类树筛选后
        # 点导出（app.js buildCurrentFilteredUrl 会把 category_id 拼进 URL）
        # 得到的却是全量物料，页面与导出结果不一致（BUG-2026-08-29-003 同根因
        # 「页面筛选条件未被导出接口接收」在物料域的消费点）。此处逐字镜像
        # material_list 的分类子树展开逻辑，保证页导一致。
        category_id = request.args.get('category_id', type=int) or 0
        if search and request.args.get('search_scope') == 'all':
            category_id = 0
        query = Material.query.options(joinedload(Material.category), joinedload(Material.unit), joinedload(Material.supplier))
        if search:
            query = query.filter(
                db.or_(
                    Material.code.contains(search, autoescape=True),
                    Material.name.contains(search, autoescape=True),
                    Material.brand.contains(search, autoescape=True),
                    Material.spec.contains(search, autoescape=True),
                    Material.storage_location.contains(search, autoescape=True)
                )
            )
        if category_id:
            all_categories = MaterialCategory.query.all()
            category_rows = build_category_tree_rows(all_categories)
            category_descendants = {}
            for row in reversed(category_rows):
                cat = row['category']
                ids = [cat.id]
                for child in all_categories:
                    if child.parent_id == cat.id:
                        ids.extend(category_descendants.get(child.id, [child.id]))
                category_descendants[cat.id] = sorted(set(ids))
            query = query.filter(Material.category_id.in_(category_descendants.get(category_id, [category_id])))
        if stock_filter == 'low':
            query = query.filter(_material_low_stock_filter())
        elif stock_filter == 'negative':
            query = query.filter(Material.stock < 0)
        if location_filter == 'filled':
            query = query.filter(
                Material.storage_location.isnot(None),
                db.func.trim(Material.storage_location) != '',
            )
        elif location_filter == 'empty':
            query = query.filter(
                db.or_(
                    Material.storage_location.is_(None),
                    db.func.trim(Material.storage_location) == '',
                )
            )
        if status_filter == 'active':
            query = query.filter(material_selectable_filter())
        elif status_filter == 'inactive':
            query = query.filter(Material.status == status_filter)
        sort_column = getattr(Material, sort_by, Material.created_at)
        query = query.order_by(sort_column.asc() if sort_order == 'asc' else sort_column.desc())
        max_rows = export_max_rows()
        total_rows = query.count()
        if total_rows > max_rows:
            flash(f'当前筛选结果 {total_rows} 条，超过系统参数设置的导出上限 {max_rows} 条，请缩小筛选范围后再导出。', 'warning')
            return redirect(url_for('material_list', search=search, stock_filter=stock_filter, location_filter=location_filter or None, category_id=category_id, status=status_filter, sort=sort_by, order=sort_order))
        from utils import _sanitize_excel_cell
        for m in query.all():
            row = [m.code, m.name, m.brand or '', m.spec or '', m.storage_location or '', m.unit.name if m.unit else '', m.category.name if m.category else '', m.supplier.name if m.supplier else '', m.stock or 0]
            if include_price:
                row.append(m.price or 0)
            if inventory_alert_enabled():
                safety_stock = max(m.reorder_point or 0, m.min_stock or 0)
                row.extend([m.min_stock or 0, safety_stock])
            row.extend([_supply_type_label(getattr(m, 'supply_type', None)), int(getattr(m, 'lead_time_days', 0) or 0)])
            ws.append([_sanitize_excel_cell(v) for v in row])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='materials.xlsx', as_attachment=True)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/material/import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def import_material():
        from zipfile import BadZipFile
        file = request.files.get('file')
        if not file:
            if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error('请选择要导入的物料文件')
            flash('请选择要导入的物料文件', 'danger')
            return redirect(url_for('material_list'))
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_ext_msg)
            flash(_ext_msg, 'danger')
            return redirect(url_for('material_list'))
        # m-03：限制 Excel 上传 ≤ 5MB，避免大文件读入内存导致 OOM/超时
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_size_msg)
            flash(_size_msg, 'danger')
            return redirect(url_for('material_list'))
        try:
            from openpyxl import load_workbook
            from openpyxl.utils.exceptions import InvalidFileException
            try:
                wb = load_workbook(file)
            except (BadZipFile, InvalidFileException):
                msg = '文件不是有效的 .xlsx 表格；旧版 .xls 请用 Excel 另存为 .xlsx 后重新导入'
                if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(msg)
                flash(msg, 'danger')
                return redirect(url_for('material_list'))
            ws = wb.active
            header_row = [str(cell).strip() if cell else '' for cell in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
            aliases = {
                'code': ('物料编码', '物料代码', '存货编码', '商品编码', '材料编码', '编码', '代码'),
                'name': ('物料名称', '物料名字', '存货名称', '商品名称', '名称', '名字'),
                'brand': ('品牌', '物料品牌', 'brand'), 'spec': ('规格', '规格型号', '物料规格', '型号规格'),
                'storage_location': ('库位', '存放库位', '货位', '存放位置', '默认库位', 'storage_location'),
                'unit': ('单位', '计量单位', '库存单位', '单位名称', '单位编码', '单位代码', '计量单位名称', '计量单位编码'),
                'category': ('分类', '类别', '物料分类', '分类名称', '分类编码', '分类代码', '类别名称', '类别编码', '物料分类编码', '物料分类名称'),
                'supplier': ('供应商', '供应商名称', '供应商编码', '供应商代码'),
                'price': ('单价', '参考单价', '参考价', '参考价格', '价格'),
                'supply_type': ('供应属性', '物料属性', '供应类型', 'supply_type'),
                'lead_time_days': ('提前期(天)', '提前期', '采购提前期', 'lead_time_days'),
                'safety_stock': ('安全库存', '再订购点', '再订货点'),
                'min_stock': ('最低库存', '最小库存'),
            }
            fields = {label: field for field, labels in aliases.items() for label in labels}
            col_map = {}
            for idx, label in enumerate(header_row):
                field = fields.get(label.lower())
                if field:
                    if field in col_map:
                        msg = f'重复表头：{label} 与 {header_row[col_map[field]]} 映射到同一字段'
                        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                            return api_error(msg)
                        flash(msg, 'danger')
                        return redirect(url_for('material_list'))
                    col_map[field] = idx
            if 'code' not in col_map or 'name' not in col_map:
                if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(f'Excel表头缺少必要列（物料编码、物料名称）。检测到的表头：{", ".join(header_row)}')
                flash(f'Excel表头缺少必要列（物料编码、物料名称）。检测到的表头：{", ".join(header_row)}', 'danger')
                return redirect(url_for('material_list'))
            data_rows = max((ws.max_row or 1) - 1, 0)
            max_rows = import_max_rows()
            if data_rows > max_rows:
                msg = f'本次导入 {data_rows} 行，超过系统参数设置的导入上限 {max_rows} 行，请拆分文件后再导入'
                if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(msg)
                flash(msg, 'danger')
                return redirect(url_for('material_list'))
            count = skip = 0
            skip_details = []
            codes, keys, similar = set(), set(), {}

            def _remember(code, name, spec, brand):
                codes.add(code)
                keys.add(tuple(map(_material_dedupe_key, (name, spec, brand))))
                keys.add(_reference_key(brand, spec))
                bucket = similar.setdefault((_material_similarity_key(name), _material_similarity_key(spec)), [])
                if len(bucket) < 3:
                    bucket.append(f"{code}（{name} {spec or '（空规格）'}）")

            for existing in Material.query.with_entities(
                    Material.code, Material.name, Material.spec, Material.brand):
                _remember(*existing)

            similar_notes = []
            from services.entry_precision import review_import_decimals
            columns = col_map if inventory_alert_enabled() else {
                k: v for k, v in col_map.items() if k not in ('min_stock', 'safety_stock')}
            review = review_import_decimals(ws, columns)
            if review is not None:
                return review
            warnings = []
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                # BUG-2026-08-04-008: 导入物料走 sanitize_text_input + 长度/价格校验，
                # 与 add_material 保持一致，防止 XSS/NUL、DB 列宽溢出、天价物料进入系统。
                # 长度校验在 sanitize_text_input 之前检查原始值，避免静默截断导致数据不符。
                cells = {field: row[idx] for field, idx in col_map.items()
                         if idx < len(row) and row[idx] is not None}
                raw_code = str(cells.get('code', '')).strip()
                raw_name = str(cells.get('name', '')).strip()
                if not raw_code or not raw_name:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：编码或名称为空')
                    continue
                if len(raw_code) > 50:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：编码不能超过50个字符')
                    continue
                if len(raw_name) > 100:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：名称不能超过100个字符')
                    continue
                code = sanitize_text_input(raw_code, max_len=50)
                name = sanitize_text_input(raw_name, max_len=100)
                if code in codes:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：编码{code}已存在')
                    continue
                raw_spec = str(cells.get('spec', '')).strip()
                raw_brand = str(cells.get('brand', '')).strip()
                raw_storage_location = str(cells.get('storage_location', '')).strip()
                if len(raw_spec) > 100:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：规格不能超过100个字符')
                    continue
                if len(raw_brand) > 100:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：品牌不能超过100个字符')
                    continue
                if len(raw_storage_location) > 100:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：库位不能超过100个字符')
                    continue
                spec = sanitize_text_input(raw_spec, max_len=100)
                brand = sanitize_text_input(raw_brand, max_len=100)
                storage_location = sanitize_text_input(raw_storage_location, max_len=100)
                # BUG-2026-08-04-008: 价格校验与 add_material 一致（0 至 MAX_REASONABLE_PRICE）。
                # 注意 parse_bounded_number 内部 parse_float_value 会把负数静默转 0，
                # 因此先显式检查原始值是否为负，负数行跳过并告知用户。
                raw_price = cells.get('price', 0)
                try:
                    _price_check = float(raw_price)
                except (ValueError, TypeError):
                    _price_check = math.nan
                if _price_check < 0 or _price_check > MAX_REASONABLE_PRICE or not math.isfinite(_price_check):
                    skip += 1
                    skip_details.append(f'第{row_idx}行：参考价格必须是 0 至 {MAX_REASONABLE_PRICE:,.2f} 的有限数字')
                    continue
                price_val = round_to_2_decimals(_price_check)
                raw_supply_type = cells.get('supply_type')
                supply_type_val, supply_type_err = _normalize_supply_type(raw_supply_type)
                if supply_type_err:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：{supply_type_err}')
                    continue
                raw_lead_time = cells.get('lead_time_days')
                lead_time_val, lead_time_err = _parse_lead_time_days(raw_lead_time)
                if lead_time_err:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：{lead_time_err}')
                    continue
                # 物料判重（2026-09-25）：Excel 导入此前**只查 code 重复**，完全没做
                # 「名称+规格+品牌」判重 —— 全库 8 个建物料入口里它是最常用的批量口子，
                # 生产库 6 条疑似一物多码中 4 条由此进来（created_at 相差 0~3 毫秒）。
                # 命中即跳过并告知行号，与既有 skip_details 机制一致（不中断整批导入）。
                if (ref := _reference_key(brand, spec)) and ref in keys or tuple(map(_material_dedupe_key, (name, spec, brand))) in keys:
                    skip += 1
                    skip_details.append(
                        f'第{row_idx}行：名称「{name}」+规格「{spec or "（空）"}」'
                        f'+品牌「{brand or "（空）"}」与已存在物料重复'
                        f'（比较时忽略空格与大小写）')
                    continue
                min_stock_val = 0
                safety_stock_val = 0
                if inventory_alert_enabled():
                    raw_min = cells.get('min_stock')
                    if raw_min is not None and str(raw_min).strip() != '':
                        try:
                            _min_check = float(raw_min)
                        except (ValueError, TypeError):
                            _min_check = math.nan
                        if not math.isfinite(_min_check) or _min_check < 0 or _min_check > MAX_REASONABLE_STOCK:
                            skip += 1
                            skip_details.append(f'第{row_idx}行：最低库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
                            continue
                        min_stock_val = round_to_2_decimals(_min_check)
                    raw_safety = cells.get('safety_stock')
                    if raw_safety is not None and str(raw_safety).strip() != '':
                        try:
                            _safety_check = float(raw_safety)
                        except (ValueError, TypeError):
                            _safety_check = math.nan
                        if not math.isfinite(_safety_check) or _safety_check < 0 or _safety_check > MAX_REASONABLE_STOCK:
                            skip += 1
                            skip_details.append(f'第{row_idx}行：安全库存必须是 0 至 {MAX_REASONABLE_STOCK:,.2f} 的有限数字')
                            continue
                        safety_stock_val = round_to_2_decimals(_safety_check)
                    else:
                        safety_stock_val = min_stock_val
                    if safety_stock_val < min_stock_val:
                        safety_stock_val = min_stock_val
                raw_unit_name = str(cells.get('unit', '')).strip()
                raw_cat_name = str(cells.get('category', '')).strip()
                raw_sup_name = str(cells.get('supplier', '')).strip()

                unit_name = sanitize_text_input(raw_unit_name, max_len=50)
                cat_name = sanitize_text_input(raw_cat_name, max_len=50)
                sup_name = sanitize_text_input(raw_sup_name, max_len=100)

                unit = None
                if unit_name:
                    by_code = header_row[col_map['unit']].endswith(('编码', '代码'))
                    if by_code:
                        unit = Unit.query.filter_by(code=unit_name).first()
                    else:
                        unit = Unit.query.filter_by(name=unit_name).first() or Unit.query.filter_by(code=unit_name).first()
                        if not unit:
                            unit = Unit.query.filter(db.func.lower(Unit.name) == db.func.lower(unit_name)).first()
                    if not unit:
                        unit = Unit.query.filter(db.func.lower(Unit.code) == db.func.lower(unit_name)).first()
                category = None
                if cat_name:
                    by_code = header_row[col_map['category']].endswith(('编码', '代码'))
                    if by_code:
                        category = MaterialCategory.query.filter_by(code=cat_name).first()
                    else:
                        category = MaterialCategory.query.filter_by(name=cat_name).first() or MaterialCategory.query.filter_by(code=cat_name).first()
                        if not category:
                            category = MaterialCategory.query.filter(db.func.lower(MaterialCategory.name) == db.func.lower(cat_name)).first()
                    if not category:
                        category = MaterialCategory.query.filter(db.func.lower(MaterialCategory.code) == db.func.lower(cat_name)).first()
                supplier = None
                if sup_name:
                    by_code = header_row[col_map['supplier']].endswith(('编码', '代码'))
                    if by_code:
                        supplier = Supplier.query.filter_by(code=sup_name).first()
                    else:
                        supplier = Supplier.query.filter_by(name=sup_name).first() or Supplier.query.filter_by(code=sup_name).first()
                        if not supplier:
                            supplier = Supplier.query.filter(db.func.lower(Supplier.name) == db.func.lower(sup_name)).first()
                    if not supplier:
                        supplier = Supplier.query.filter(db.func.lower(Supplier.code) == db.func.lower(sup_name)).first()

                # 先校验所有待自动创建基础资料的列宽上限，再 flush，防止本行被跳过时留下孤儿基础资料
                if unit_name and not unit and (len(raw_unit_name) > 20 or len(unit_name) > 20):
                    skip += 1
                    skip_details.append(f'第{row_idx}行：单位名称不能超过20个字符')
                    continue
                if cat_name and not category and (len(raw_cat_name) > 50 or len(cat_name) > 50):
                    skip += 1
                    skip_details.append(f'第{row_idx}行：分类名称不能超过50个字符')
                    continue
                if sup_name and not supplier and (len(raw_sup_name) > 50 or len(sup_name) > 50):
                    skip += 1
                    skip_details.append(f'第{row_idx}行：供应商名称/编码不能超过50个字符')
                    continue

                if unit_name and not unit:
                    unit = Unit(code=unit_name, name=unit_name)
                    db.session.add(unit)
                    db.session.flush()
                    warnings.append(f'自动创建单位：{unit_name}')
                if cat_name and not category:
                    category = MaterialCategory(code=cat_name, name=cat_name)
                    db.session.add(category)
                    db.session.flush()
                    warnings.append(f'自动创建分类：{cat_name}')
                if sup_name and not supplier:
                    supplier = Supplier(code=sup_name, name=sup_name)
                    db.session.add(supplier)
                    db.session.flush()
                    warnings.append(f'自动创建供应商：{sup_name}')
                material = Material(
                    code=code,
                    name=name,
                    brand=brand or None,
                    spec=spec,
                    storage_location=storage_location or None,
                    stock=0,
                    price=price_val,
                    supply_type=supply_type_val,
                    lead_time_days=lead_time_val,
                    min_stock=min_stock_val,
                    reorder_point=safety_stock_val,
                    unit_id=unit.id if unit else None,
                    category_id=category.id if category else None,
                    supplier_id=supplier.id if supplier else None
                )
                db.session.add(material)
                matches = similar.get((_material_similarity_key(name), _material_similarity_key(spec)))
                if matches and len(similar_notes) < 5:
                    similar_notes.append(f"第{row_idx}行疑似与 {'、'.join(matches)} 重复，已导入，请人工核对")
                _remember(code, name, spec, brand)
                count += 1
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error(f'导入失败，请稍后重试或联系管理员')
                flash(f'导入失败，请稍后重试或联系管理员', 'danger')
                return redirect(url_for('material_list'))
            if count > 0:
                from services.options_cache import invalidate_options_pool
                invalidate_options_pool('material')
                log_audit(
                    'import_material', 'material', 0,
                    target_name=f'批量导入物料 {count} 条',
                    new_data={
                        'count': count,
                        'skip': skip,
                        'filename': sanitize_text_input(file.filename or '', max_len=100),
                    },
                )
                log_operation('导入物料', f'批量导入物料成功 {count} 条，跳过 {skip} 条', 'material', 0)
            msg = f'物料导入成功，共导入 {count} 条'
            if skip:
                msg += f'，跳过 {skip} 条'
            if skip_details:
                warnings.append(f'跳过详情：{"; ".join(skip_details[:20])}')
            if similar_notes:
                warnings.append('疑似重复：' + '；'.join(similar_notes))
            if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                resp = {'status': 'success', 'msg': msg, 'count': count}
                if warnings:
                    resp['warnings'] = '；'.join(warnings)
                return jsonify(resp)
            flash(msg, 'success')
            for w in warnings:
                flash(w, 'warning')
        except Exception as e:
            db.session.rollback()
            if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(f'物料导入失败，请稍后重试或联系管理员')
            flash('物料导入失败，请稍后重试', 'danger')
        return redirect(url_for('material_list'))

    @app.route('/material/location_import/template')
    @login_required
    def download_material_location_template():
        from services.material_location_import import build_material_location_template_stream

        output = build_material_location_template_stream()
        return send_file(output, download_name='material_location_import_template.xlsx', as_attachment=True)

    @app.route('/material/location_import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def import_material_locations():
        from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
        from services.material_location_import import (
            apply_material_location_import_plan,
            parse_and_plan_material_location_import,
        )

        class MaterialLocationImportOptions(BaseModel):
            model_config = ConfigDict(extra='ignore')
            dry_run: bool = False
            allow_clear: bool = False

            @field_validator('dry_run', 'allow_clear', mode='before')
            @classmethod
            def parse_flag(cls, value):
                if isinstance(value, bool):
                    return value
                text = str(value or '').strip().lower()
                if text in ('', '0', 'false', 'no', 'off'):
                    return False
                if text in ('1', 'true', 'yes', 'on'):
                    return True
                raise ValueError('无效的布尔选项')

        try:
            opts = MaterialLocationImportOptions(
                dry_run=request.form.get('dry_run', False),
                allow_clear=request.form.get('allow_clear', False),
            )
        except ValidationError:
            return api_error('导入参数格式不正确')

        file = request.files.get('file')
        if not file or not file.filename:
            return api_error('请选择要导入的库位 Excel 文件')
        ext_ok, ext_msg = validate_excel_extension(file.filename)
        if not ext_ok:
            return api_error(ext_msg)
        size_ok, size_msg = validate_excel_size(file)
        if not size_ok:
            return api_error(size_msg)

        plan, parse_err = parse_and_plan_material_location_import(
            file,
            max_rows=import_max_rows(),
            allow_clear=opts.allow_clear,
        )
        if parse_err:
            return api_error(parse_err)

        if opts.dry_run:
            return jsonify({
                'status': 'success',
                'dry_run': True,
                'allow_clear': opts.allow_clear,
                'total_rows': plan['total_rows'],
                'updatable_count': plan['updatable_count'],
                'assign_count': plan['assign_count'],
                'change_count': plan['change_count'],
                'clear_count': plan['clear_count'],
                'unchanged_count': plan['unchanged_count'],
                'skipped_count': plan['skipped_count'],
                'duplicate_count': plan['duplicate_count'],
                'truncated': plan['truncated'],
                'rows': plan['rows'],
            })

        try:
            outcome = apply_material_location_import_plan(plan)
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            current_app.logger.error('批量导入物料库位失败: %s', exc)
            return jsonify({'status': 'error', 'msg': '库位导入失败，请稍后重试或联系管理员'}), 500

        updated = outcome['updated_count']
        if updated > 0:
            filename = sanitize_text_input(file.filename or '', max_len=100)
            log_audit(
                'import_material_location',
                'material',
                outcome['new_snapshots'][0]['id'],
                target_name=f'批量导入物料库位 {updated} 条',
                old_data=outcome['old_snapshots'][:200],
                new_data={
                    'filename': filename,
                    'allow_clear': opts.allow_clear,
                    'updated_count': updated,
                    'assign_count': outcome['assign_count'],
                    'change_count': outcome['change_count'],
                    'clear_count': outcome['clear_count'],
                    'unchanged_count': plan['unchanged_count'],
                    'skipped_count': plan['skipped_count'],
                    'items': outcome['new_snapshots'][:200],
                },
            )
            log_operation(
                '批量导入库位',
                f'批量更新 {updated} 条物料存放库位（新增 {outcome["assign_count"]}，变更 {outcome["change_count"]}，清空 {outcome["clear_count"]}，未变化 {plan["unchanged_count"]}，跳过 {plan["skipped_count"]}）',
                'material',
            )
            from services.options_cache import invalidate_options_pool
            invalidate_options_pool('material')

        parts = [f'共更新 {updated} 条物料库位']
        detail_parts = []
        if outcome['assign_count']:
            detail_parts.append(f'新增 {outcome["assign_count"]} 条')
        if outcome['change_count']:
            detail_parts.append(f'变更 {outcome["change_count"]} 条')
        if outcome['clear_count']:
            detail_parts.append(f'清空 {outcome["clear_count"]} 条')
        if detail_parts:
            parts[0] += f'（{"、".join(detail_parts)}）'
        if plan['unchanged_count']:
            parts.append(f'未变化 {plan["unchanged_count"]} 条')
        if plan['skipped_count']:
            parts.append(f'跳过 {plan["skipped_count"]} 条')
        resp = {
            'status': 'success',
            'msg': '，'.join(parts),
            'updated_count': updated,
            'assign_count': outcome['assign_count'],
            'change_count': outcome['change_count'],
            'clear_count': outcome['clear_count'],
            'unchanged_count': plan['unchanged_count'],
            'skipped_count': plan['skipped_count'],
        }
        if plan['skip_details']:
            resp['errors'] = plan['skip_details'][:50]
        return jsonify(resp)

    @app.route('/material/print_label')
    @login_required
    def material_print_label_not_implemented():
        code = (request.args.get('code') or '').strip()
        if code:
            material = Material.query.filter_by(code=code).first_or_404()
            return redirect(url_for('print_batch_labels', ids=material.id))
        return redirect(url_for('print_batch_labels'))
