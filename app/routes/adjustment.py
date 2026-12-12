#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 库存调整（adjustment）域路由。
#
# 批量拆分模式：与销售（sales）域一致，采用「register_adjustment_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 adjustment_list、
# add_adjustment、adjustment_detail、complete_adjustment 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（AdjustmentOrder 模型、AdjustmentOrderItem、Material、Unit、
#   Warehouse、各辅助函数 _get_order_list_filters / _apply_status_date_filters /
#   _status_from_search_keyword / generate_order_no / serialize_material /
#   get_active_warehouses / get_default_warehouse / _serialize_adjustment_item_for_form /
#   _material_row_common / _render_generic_document_print / _fmt_date / _operator_name /
#   api_error / round_to_2_decimals / normalize_stock_quantity / allow_negative_stock /
#   is_stock_sufficient / log_operation / _acquire_order_write_lock /
#   location_management_enabled / add_stock / deduct_stock_atomic /
#   update_location_inventory / _workbook_response / validate_excel_extension /
#   validate_excel_size / _read_import_sheet / _get_excel_cell / _get_excel_number /
#   _order_no_from_row / _parse_excel_date / _find_or_create_material / _import_result 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_adjustment_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from flask import jsonify, render_template, request
from flask_login import current_user, login_required

from db import db
from services.import_validation import InactiveMaterialImportError
from services.stocktake import STOCKTAKE_SOURCES, stocktake_adjustment_history, validate_stocktake_adjustment
from services.web_document_idempotency import web_document_idempotent, stage_document_response
from utils import require_role


_DELETABLE_ADJUSTMENT_STATUSES = ('pending', 'cancelled')


def _adjustment_delete_error(adjustment, *, has_history=None):
    if adjustment.status == 'cancelled':
        return None
    if adjustment.status != 'pending':
        return '只有草稿和已撤回的调整单可以删除'
    if adjustment.source_type in STOCKTAKE_SOURCES:
        return '盘点生成的调整单请在来源盘点单反提交后撤回'
    if has_history is None:
        has_history = stocktake_adjustment_history(adjustment.id)
    if has_history:
        return '这张草稿已有库存流水，须保留原单'
    return None


def _stage_adjustment_deletion(adjustment, reason):
    from services.document_stock_audit import stage_stock_document_snapshot

    stage_stock_document_snapshot(adjustment, deleting=True, operation='delete_adjustment',
                                  reason=reason, reference_type='adjustment', target_name=adjustment.adjustment_no)
    if adjustment.status == 'cancelled':
        # 保留单号、主键、来源仓和明细，供库存流水和历史仓库归属继续引用。
        adjustment.status = 'deleted'
    else:
        for item in adjustment.items:
            db.session.delete(item)
        db.session.delete(adjustment)


# no-test:reason=路由注册辅助函数，能力由 adjustment_* 各路由测试覆盖
def register_adjustment_routes(app):
    @app.route('/adjustment')
    @login_required
    def adjustment_list():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (AdjustmentOrder, AdjustmentOrderItem, Material,
                         _apply_status_date_filters, _get_order_list_filters,
                         _status_from_search_keyword, _warehouse_document_match_clause,
                         get_default_warehouse, get_warehouse_query_options, resolve_request_warehouse)
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed', 'cancelled'))
        adjustment_type = (request.args.get('adjustment_type') or '').strip()
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = request.args.get('per_page', default=20, type=int)
        if per_page not in (20, 50, 100, 200):
            per_page = 20
        allowed_sorts = {'adjustment_no', 'date', 'adjustment_type', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = AdjustmentOrder.query.options(
            joinedload(AdjustmentOrder.operator),
            selectinload(AdjustmentOrder.items).joinedload(AdjustmentOrderItem.material).joinedload(Material.unit)
        ).filter(AdjustmentOrder.status.is_distinct_from('deleted'))
        query = _apply_status_date_filters(query, AdjustmentOrder, status_filter, date_start, date_end)
        warehouse, warehouse_error = resolve_request_warehouse(request.args, include_inactive=True)
        if warehouse:
            # BUG-2026-09-22-014：兼容仓库名/编码两种历史写法（R6 同根因收敛）
            query = query.filter(
                _warehouse_document_match_clause(AdjustmentOrder.warehouse, warehouse))
        elif warehouse_error:
            query = query.filter(db.false())
        if adjustment_type in ('surplus', 'loss'):
            query = query.filter(AdjustmentOrder.adjustment_type == adjustment_type)
        if search:
            search_like = f'%{search}%'
            status_from_search = 'cancelled' if search == '已撤回' else _status_from_search_keyword(search, ('pending', 'completed', 'cancelled'))
            conditions = [
                AdjustmentOrder.adjustment_no.like(search_like),
                AdjustmentOrder.remark.like(search_like),
                AdjustmentOrderItem.reason.like(search_like),
                AdjustmentOrderItem.location.like(search_like),
                Material.code.like(search_like),
                Material.name.like(search_like),
                Material.spec.like(search_like),
            ]
            if status_from_search:
                conditions.append(AdjustmentOrder.status == status_from_search)
            query = query.outerjoin(AdjustmentOrderItem, AdjustmentOrderItem.adjustment_order_id == AdjustmentOrder.id).outerjoin(
                Material, AdjustmentOrderItem.material_id == Material.id
            ).filter(db.or_(*conditions)).distinct()
        sort_col = getattr(AdjustmentOrder, sort_by, AdjustmentOrder.created_at)
        pagination = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).paginate(page=page, per_page=per_page, error_out=False)
        adjustments = pagination.items
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
            'adjustment_type': adjustment_type,
            'warehouse_id': warehouse.id if warehouse else '',
        }
        from app import StockTransaction
        posted_ids = {row.reference_id for row in db.session.query(StockTransaction.reference_id).filter(
            StockTransaction.reference_type == 'adjustment',
            StockTransaction.reference_id.in_([order.id for order in adjustments])).distinct()}
        deletable_ids = {order.id for order in adjustments
                         if _adjustment_delete_error(order, has_history=order.id in posted_ids) is None}
        return render_template('adjustment.html', adjustments=adjustments, pagination=pagination, filters=filters, sort_by=sort_by, sort_order=sort_order, per_page=per_page, warehouses=get_warehouse_query_options(), default_warehouse=get_default_warehouse(), deletable_ids=deletable_ids)

    @app.route('/adjustment/add', methods=['GET'])
    @login_required
    @require_role('warehouse')
    def adjustment_add_page():
        """库存调整表格编辑页面"""
        from datetime import date
        from sqlalchemy.orm import joinedload
        from app import (Material, Unit, generate_order_no, get_active_warehouses,
                         get_default_warehouse, location_management_enabled,
                         serialize_material_without_stock)
        adjustment_no = generate_order_no('ADJ')
        materials = Material.query.options(joinedload(Material.unit)).order_by(Material.code.asc()).limit(500).all()
        # BUG-2026-10-17-015-F07：新增调整单尚未选仓，按用户决定不展示库存。
        materials_json = [serialize_material_without_stock(m) for m in materials]
        units = Unit.query.order_by(Unit.name.asc()).all()
        units_json = [{'id': u.id, 'name': u.name} for u in units]
        # BUG-2026-08-02-015：调整单仓库必填，仅列出启用仓库并预选默认仓库
        warehouses = get_active_warehouses()

        return render_template('adjustment_add.html',
                             adjustment=None,
                             order_id='',
                             adjustment_no=adjustment_no,
                             adjustment_date=date.today().strftime('%Y-%m-%d'),
                             selected_type='surplus',
                             remark='',
                             materials=materials_json,
                             units=units_json,
                             warehouses=warehouses,
                             default_warehouse=get_default_warehouse(),
                             existing_items=[],
                             readonly=current_user.role not in ('admin', 'warehouse'),
                             location_management_enabled=location_management_enabled(),
                             page_title='新增库存调整单')

    @app.route('/adjustment/<int:id>')
    @login_required
    def adjustment_detail(id):
        """库存调整单详情和草稿编辑页面"""
        from datetime import date
        from sqlalchemy.orm import joinedload, selectinload
        from app import (AdjustmentOrder, AdjustmentOrderItem, Material, Unit,
                         _serialize_adjustment_item_for_form, get_active_warehouses,
                         get_default_warehouse, get_warehouse_stock_quantities,
                         location_management_enabled, resolve_inventory_warehouse_id,
                         serialize_material_with_stock, validate_inventory_warehouse)
        adjustment = AdjustmentOrder.query.options(
            joinedload(AdjustmentOrder.operator),
            selectinload(AdjustmentOrder.items).joinedload(AdjustmentOrderItem.material).joinedload(Material.unit),
            selectinload(AdjustmentOrder.items).joinedload(AdjustmentOrderItem.unit)
        ).filter(AdjustmentOrder.id == id, AdjustmentOrder.status.is_distinct_from('deleted')).first_or_404()
        materials = Material.query.options(joinedload(Material.unit)).order_by(Material.code.asc()).limit(500).all()
        # BUG-2026-10-17-015-F07：编辑页按调整单仓库口径展示库存。
        adj_warehouse, _wh_err = validate_inventory_warehouse(adjustment.warehouse or '')
        adj_stock_map = get_warehouse_stock_quantities(adj_warehouse) if adj_warehouse else {}
        materials_json = [serialize_material_with_stock(m, adj_warehouse, adj_stock_map) for m in materials]
        units = Unit.query.order_by(Unit.name.asc()).all()
        units_json = [{'id': u.id, 'name': u.name} for u in units]
        # BUG-2026-08-02-015：调整单仓库必填，仅列出启用仓库并预选默认仓库
        warehouses = get_active_warehouses()
        source_locked = adjustment.source_type in STOCKTAKE_SOURCES
        from app import InventoryCheck, InventoryCheckScan
        source_check = None
        source_scan = None
        if adjustment.source_id and adjustment.source_type == 'check':
            source_check = db.session.get(InventoryCheck, adjustment.source_id)
        elif adjustment.source_id and adjustment.source_type == 'check_scan':
            source_scan = db.session.get(InventoryCheckScan, adjustment.source_id)
            if source_scan and source_scan.check_id:
                source_check = db.session.get(InventoryCheck, source_scan.check_id)
        readonly = adjustment.status != 'pending' or source_locked or current_user.role not in ('admin', 'warehouse')

        return render_template('adjustment_add.html',
                             adjustment=adjustment,
                             adjustment_warehouse_id=resolve_inventory_warehouse_id(adjustment.warehouse),
                             order_id=adjustment.id,
                             adjustment_no=adjustment.adjustment_no,
                             adjustment_date=(adjustment.date or date.today()).strftime('%Y-%m-%d'),
                             selected_type=adjustment.adjustment_type,
                             remark=adjustment.remark or '',
                             materials=materials_json,
                             units=units_json,
                             warehouses=warehouses,
                             default_warehouse=get_default_warehouse(),
                             existing_items=[_serialize_adjustment_item_for_form(item, adj_stock_map) for item in adjustment.items],
                             readonly=readonly,
                             source_locked=source_locked, source_check=source_check, source_scan=source_scan,
                             delete_blocked=(current_user.role not in ('admin', 'warehouse')
                                             or _adjustment_delete_error(adjustment) is not None),
                             location_management_enabled=location_management_enabled(),
                             page_title=('查看库存调整单' if readonly else '编辑库存调整单'))

    @app.route('/adjustment/<int:id>/print')
    @login_required
    def print_adjustment(id):
        from sqlalchemy.orm import joinedload, selectinload
        from app import (AdjustmentOrder, AdjustmentOrderItem, Material,
                         _fmt_date, _material_row_common, _operator_name,
                         _render_generic_document_print)
        adjustment = AdjustmentOrder.query.options(
            joinedload(AdjustmentOrder.operator),
            selectinload(AdjustmentOrder.items).joinedload(AdjustmentOrderItem.material).joinedload(Material.unit),
            selectinload(AdjustmentOrder.items).joinedload(AdjustmentOrderItem.unit),
        ).filter(AdjustmentOrder.id == id, AdjustmentOrder.status.is_distinct_from('deleted')).first_or_404()
        type_label = '盘盈增加库存' if adjustment.adjustment_type == 'surplus' else '盘亏减少库存' if adjustment.adjustment_type == 'loss' else adjustment.adjustment_type
        source_labels = {
            'manual': '手工新增',
            'check': '盘点生成',
            'check_scan': '扫码盘点生成',
            'import': 'Excel导入',
        }
        source_label = source_labels.get(adjustment.source_type or 'manual', adjustment.source_type or '手工新增')
        rows = [
            _material_row_common(
                item,
                quantity=abs(item.quantity or 0),
                extra={
                    'location': item.location or '',
                    'direction': '增加' if (item.quantity or 0) > 0 else '减少',
                    'reason': item.reason or '',
                }
            )
            for item in adjustment.items
        ]
        return _render_generic_document_print({
            'title': '库存调整单',
            'subtitle': 'INVENTORY ADJUSTMENT',
            'number_label': '调整单号',
            'number': adjustment.adjustment_no,
            'date_label': '调整日期',
            'date': _fmt_date(adjustment.date),
            'status': '已撤回' if adjustment.status == 'cancelled' else adjustment.status,
            'total_amount': None,
            'info': [
                ('仓库', adjustment.warehouse),
                ('调整类型', type_label),
                ('来源类型', source_label),
                ('制单人', _operator_name(adjustment)),
                ('创建时间', _fmt_date(adjustment.created_at)),
            ],
            'remark': adjustment.remark or '',
            'columns': [
                ('code', '物料编码', ''),
                ('name', '物料名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('location', '库位', ''),
                ('direction', '方向', 'center'),
                ('quantity', '调整数量', 'right'),
                ('reason', '原因', ''),
            ],
            'rows': rows,
            'signatures': ['制单', '审核', '仓库', '财务'],
        })

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/adjustment/add', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_idempotent
    def add_adjustment():
        from datetime import date, datetime
        from flask_login import current_user
        from app import (AdjustmentOrder, AdjustmentOrderItem, Material, allow_negative_stock,
                         api_error, generate_order_no, get_default_warehouse,
                         get_warehouse_stock_quantities, is_stock_sufficient,
                         location_management_enabled, log_operation,
                         normalize_stock_quantity, round_to_2_decimals,
                         validate_inventory_warehouse, _material_stock_unattributed)
        # Support both JSON and form data
        if request.is_json:
            from request_input import AdjustmentSaveInput, json_object_body
            try:
                data = AdjustmentSaveInput.model_validate(json_object_body()).model_dump(exclude_unset=True)
            except (ValueError, TypeError):
                return api_error('调整单参数格式不正确，请检查文本、编号和明细数量')
            order_id = data.get('order_id') or data.get('id')
            adjustment_no = (data.get('adjustment_no') or '').strip()
            adjustment_type = (data.get('adjustment_type') or '').strip()
            date_str = (data.get('date') or '').strip()
            remark = (data.get('remark') or '').strip()
            warehouse = (data.get('warehouse') or '').strip()
            raw_warehouse_id = data.get('warehouse_id')
            items_data = data.get('items', [])
            replace_items = 'items' in data
        else:
            from request_input import AdjustmentSaveInput
            try:
                AdjustmentSaveInput.model_validate(request.form.to_dict())
            except (ValueError, TypeError):
                return api_error('调整单参数格式不正确，请检查文本、编号和明细数量')
            order_id = request.form.get('order_id')
            adjustment_no = (request.form.get('adjustment_no') or '').strip()
            adjustment_type = (request.form.get('adjustment_type') or '').strip()
            date_str = (request.form.get('date') or '').strip()
            remark = (request.form.get('remark') or '').strip()
            warehouse = (request.form.get('warehouse') or '').strip()
            raw_warehouse_id = request.form.get('warehouse_id')
            items_data = []
            material_id = request.form.get('material_id')
            quantity = request.form.get('quantity')
            if any((request.form.get(key) or '').strip() for key in ('material_id', 'quantity', 'location', 'reason')):
                if not (material_id or '').strip():
                    return api_error('第 1 行缺少物料，请补全或清空该行')
                items_data.append({
                    'material_id': material_id,
                    'quantity': quantity,
                    'location': request.form.get('location'),
                    'reason': request.form.get('reason'),
                })
            replace_items = bool(items_data)

        # Validate form rows before replacing any existing detail rows as well.
        if replace_items:
            from request_input import AdjustmentItemInput
            try:
                items_data = [AdjustmentItemInput.model_validate(item).model_dump() for item in items_data]
            except (ValueError, TypeError):
                return api_error('调整明细格式不正确，请检查物料和有限的正数数量')

            for line_no, item in enumerate(items_data, 1):
                if not item.get('material_id') and not (item.get('code') or item.get('material_code') or '').strip():
                    return api_error(f'第 {line_no} 行缺少物料，请补全或清空该行')

        if order_id and order_id not in ('None', '', 'null'):
            try:
                order_id = int(order_id)
            except (TypeError, ValueError):
                order_id = None
        else:
            order_id = None

        try:
            if adjustment_type not in ('surplus', 'loss'):
                return api_error('请选择调整类型')

            # BUG-2026-08-02-013：仓库必填（AGENTS.md 规则），未填写时自动带入默认仓库
            # P1-6：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                if default_wh:
                    warehouse = default_wh.name
            if not warehouse and not raw_warehouse_id:
                return api_error('请选择仓库')
            # INV-AUDIT-005：仓库必须存在且 active
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return api_error(wh_err)
            warehouse = wh_obj.name

            if order_id:
                adjustment = AdjustmentOrder.query.get(order_id)
                if not adjustment:
                    return api_error('库存调整单不存在，请刷新后重试')
                if adjustment.status != 'pending':
                    return api_error('只有草稿状态的调整单可以修改')
                if adjustment.source_type in STOCKTAKE_SOURCES:
                    return api_error('盘点生成的调整单请在来源盘点单更正后重新生成')
                adjustment_no = adjustment.adjustment_no
                same_no_order = AdjustmentOrder.query.filter(
                    AdjustmentOrder.adjustment_no == adjustment_no,
                    AdjustmentOrder.id != order_id
                ).first()
                if same_no_order:
                    return api_error('调整单号已存在，不能重复保存')
            else:
                adjustment_no = generate_order_no('ADJ')
                # Check if adjustment order already exists
                adjustment = AdjustmentOrder.query.filter_by(adjustment_no=adjustment_no).first()
                if adjustment:
                    if adjustment.status != 'pending':
                        return api_error('调整单号已存在，不能重复保存')
                    db.session.rollback()
                    return api_error('调整单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。', 409)
                else:
                    adjustment = AdjustmentOrder(
                        adjustment_no=adjustment_no,
                        adjustment_type=adjustment_type,
                        source_type='manual',
                        status='pending',
                        operator_id=current_user.id,
                        date=date.today()
                    )

            if replace_items and not items_data:
                db.session.rollback()
                return api_error('请至少填写一条调整明细')

            parsed_date = None
            if date_str:
                try:
                    parsed_date = datetime.strptime(date_str, '%Y-%m-%d').date()
                except ValueError:
                    db.session.rollback()
                    return api_error('日期格式不正确')
                if parsed_date > date.today():
                    db.session.rollback()
                    return api_error('调整日期不能晚于今天')

            if order_id and stocktake_adjustment_history(adjustment.id):
                from app import resolve_inventory_warehouse_id
                old_wh_id = resolve_inventory_warehouse_id(adjustment.warehouse)
                if parsed_date is not None and adjustment.date and parsed_date != adjustment.date:
                    db.session.rollback()
                    return api_error('该调整单已有历史过账/反提交流水，不能更改日期；如需修改请新建调整单')
                if (old_wh_id is not None and old_wh_id != wh_obj.id) or (
                    old_wh_id is None and (adjustment.warehouse or '').strip()
                    and (adjustment.warehouse or '').strip() != warehouse
                ):
                    db.session.rollback()
                    return api_error('该调整单已有历史过账/反提交流水，不能更换仓库；如需修改请新建调整单')

            if parsed_date is not None:
                adjustment.date = parsed_date

            adjustment.adjustment_no = adjustment_no
            adjustment.adjustment_type = adjustment_type
            adjustment.remark = remark
            adjustment.warehouse = warehouse
            if not adjustment.operator_id:
                adjustment.operator_id = current_user.id

            from app import LocationInventory, allow_negative_location_stock
            use_location = location_management_enabled()
            wh_stock_map = get_warehouse_stock_quantities(wh_obj)

            def _check_loss_stock_totals(material_map, material_totals, location_totals):
                if adjustment_type != 'loss' or allow_negative_stock():
                    return None
                for mat_id, total_qty in material_totals.items():
                    mat = material_map[mat_id]
                    current_stock = normalize_stock_quantity(wh_stock_map.get(mat_id, 0))
                    if (not is_stock_sufficient(current_stock, total_qty)
                            and _material_stock_unattributed(mat_id)):
                        # stock-truth: reason=无法归属仓库的历史遗留库存兜底，与 deduct_stock_atomic 口径一致
                        current_stock = normalize_stock_quantity(mat.stock or 0)
                    if not is_stock_sufficient(current_stock, total_qty):
                        return f'物料 {mat.code} 库存不足，当前库存：{current_stock:.2f}，待扣减：{total_qty:.2f}'
                if use_location and not allow_negative_location_stock():
                    for (mat_id, loc), total_qty in location_totals.items():
                        mat = material_map[mat_id]
                        loc_row = LocationInventory.query.filter_by(
                            material_id=mat_id, warehouse_id=wh_obj.id, location=loc
                        ).first()
                        loc_qty = normalize_stock_quantity(loc_row.quantity if loc_row else 0)
                        if not is_stock_sufficient(loc_qty, total_qty):
                            return f'物料 {mat.code} 在库位 {loc} 库存不足，当前库位库存：{loc_qty:.2f}，待扣减：{total_qty:.2f}'
                return None

            # Process items if provided.
            if replace_items:
                existing_material_ids = (
                    {row.material_id for row in adjustment.items if row.material_id}
                    if order_id else set()
                )
                prepared_items = []
                material_map = {}
                material_totals = {}
                location_totals = {}
                for item_data in items_data:
                    material = None
                    material_id = item_data.get('material_id')
                    if material_id:
                        try:
                            material = db.session.get(Material, int(material_id))
                        except (TypeError, ValueError):
                            material = None
                    material_code = (item_data.get('code') or item_data.get('material_code') or '').strip()
                    if not material and material_code:
                        material = Material.query.filter_by(code=material_code).first()
                    if not material:
                        db.session.rollback()
                        return api_error(f'物料不存在：{material_code or material_id}')
                    if (material.status or 'active') == 'inactive' and material.id not in existing_material_ids:
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 已停用，不能新增到调整单')
                    from services.device_quantities import check_device_quantity
                    try:
                        check_device_quantity(material, item_data.get('quantity', 0))
                    except ValueError as error:
                        db.session.rollback()
                        return api_error(f'{material.code}：{error}')
                    try:
                        quantity = round_to_2_decimals(item_data.get('quantity', 0))
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 的数量必须是数字')
                    if quantity <= 0:
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 的数量必须大于0')
                    if quantity > 999999:
                        db.session.rollback()
                        return api_error(f'物料 {material.code} 的数量超过合理范围（最大 999999）')

                    location = (item_data.get('location') or '').strip()
                    reason = (item_data.get('reason') or '').strip()

                    # P1-BUGFIX: 开启库位管理时 item 级 location 必填（AGENTS.md 规则二）
                    if use_location and not location:
                        db.session.rollback()
                        return api_error(f'库位管理已启用，物料 {material.code} 请填写库位')

                    material_map[material.id] = material
                    material_totals[material.id] = round_to_2_decimals(
                        material_totals.get(material.id, 0) + quantity)
                    if use_location:
                        location_totals[(material.id, location)] = round_to_2_decimals(
                            location_totals.get((material.id, location), 0) + quantity)
                    prepared_items.append((material, quantity, location, reason))

                stock_error = _check_loss_stock_totals(material_map, material_totals, location_totals)
                if stock_error:
                    db.session.rollback()
                    return api_error(stock_error)

                if not order_id:
                    db.session.add(adjustment)
                db.session.flush()
                # Clear existing items only after all line & stock validations pass.
                AdjustmentOrderItem.query.filter_by(adjustment_order_id=adjustment.id).delete()
                for material, quantity, location, reason in prepared_items:
                    signed_quantity = quantity if adjustment_type == 'surplus' else -quantity
                    db.session.add(AdjustmentOrderItem(
                        adjustment_order_id=adjustment.id,
                        material_id=material.id,
                        location=location or None,
                        quantity=signed_quantity,
                        unit_id=material.unit_id,
                        reason=reason
                    ))
            elif order_id and adjustment.items:
                # 仅修改表头（如切换盘盈/盘亏或换仓）时，同步翻转既有明细正负号并重检库存/库位。
                material_map = {}
                material_totals = {}
                location_totals = {}
                for item in adjustment.items:
                    if not item.material_id:
                        continue
                    mat = item.material or db.session.get(Material, item.material_id)
                    if not mat:
                        db.session.rollback()
                        return api_error(f'明细物料不存在：{item.material_id}')
                    loc = (item.location or '').strip()
                    if use_location and not loc:
                        db.session.rollback()
                        return api_error(f'库位管理已启用，物料 {mat.code} 请填写库位')
                    abs_qty = round_to_2_decimals(abs(item.quantity or 0))
                    if abs_qty <= 0:
                        db.session.rollback()
                        return api_error(f'物料 {mat.code} 的数量必须大于0')
                    material_map[mat.id] = mat
                    material_totals[mat.id] = round_to_2_decimals(
                        material_totals.get(mat.id, 0) + abs_qty)
                    if use_location:
                        location_totals[(mat.id, loc)] = round_to_2_decimals(
                            location_totals.get((mat.id, loc), 0) + abs_qty)
                stock_error = _check_loss_stock_totals(material_map, material_totals, location_totals)
                if stock_error:
                    db.session.rollback()
                    return api_error(stock_error)
                for item in adjustment.items:
                    if not item.material_id:
                        continue
                    abs_qty = round_to_2_decimals(abs(item.quantity or 0))
                    item.quantity = abs_qty if adjustment_type == 'surplus' else -abs_qty
            elif not order_id:
                db.session.add(adjustment)

            db.session.flush()
            stage_document_response({'status': 'success', 'msg': '保存成功', 'id': adjustment.id, 'adjustment_no': adjustment.adjustment_no})
            db.session.commit()

            log_operation('保存库存调整单', f'调整单：{adjustment.adjustment_no}', 'adjustment', adjustment.id)
            return jsonify({'status': 'success', 'msg': '保存成功', 'id': adjustment.id, 'adjustment_no': adjustment.adjustment_no})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'库存调整单保存失败: {e}')
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/adjustment/<int:id>/complete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def complete_adjustment(id):
        from sqlalchemy.orm import selectinload
        from app import (AdjustmentOrder, _acquire_order_write_lock, api_error,
                         location_management_enabled, log_operation)
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta
        adjustment = AdjustmentOrder.query.get_or_404(id)
        if adjustment.status != 'pending':
            return api_error('只有草稿状态的调整单可以完成')
        if not adjustment.items:
            return api_error('调整单没有明细，无法完成')
        if not adjustment.warehouse:
            return api_error('调整单未指定仓库，无法完成')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发重复调整库存
            locked, ok = _acquire_order_write_lock(AdjustmentOrder, id, 'pending', selectinload(AdjustmentOrder.items))
            if not ok:
                return api_error('该调整单已提交，不能重复操作')
            adjustment = locked
            from datetime import date as _today_date
            if adjustment.date and adjustment.date > _today_date.today():
                db.session.rollback()
                return api_error('调整日期不能晚于今天')
            audit_checkpoint = stock_document_audit_checkpoint(adjustment, reference_type='adjustment')
            from app import assert_warehouse_active
            warehouse_ok, warehouse_message = assert_warehouse_active(adjustment.warehouse, allow_empty=False)
            if not warehouse_ok:
                db.session.rollback()
                return api_error(warehouse_message)
            if not adjustment.items:
                db.session.rollback()
                return api_error('调整单没有明细，无法完成')
            from app import validate_inventory_warehouse
            warehouse, error = validate_inventory_warehouse(adjustment.warehouse)
            error = error or validate_stocktake_adjustment(adjustment, warehouse)
            if error:
                db.session.rollback()
                return api_error(error)
            # BUG-2026-08-02-010 修复：开启库位管理时同步库位库存，避免总库存与库位库存之和产生偏差。
            # P1-1 已为 AdjustmentOrder 加 warehouse 字段，loc_key 优先 adjustment.warehouse
            # （单据级仓库），无则回退 item.location（行级库位）。
            use_location = location_management_enabled()
            # P1-BUGFIX: 开启库位管理时 item 级 location 必填（AGENTS.md 规则二），
            # 防止存量草稿或绕过前端校验的请求把仓库名当作库位维度调整。
            if use_location:
                for item in adjustment.items:
                    if not item.material_id:
                        continue
                    if not (item.location or '').strip():
                        db.session.rollback()
                        return api_error(f'库位管理已启用，物料 {item.material.code if item.material else item.material_id} 请填写库位')
            for item in adjustment.items:
                if not item.material_id:
                    continue
                quantity = item.quantity or 0
                # P2-3 收敛：总账+流水+库位账改经单点入口 apply_stock_delta
                # （库位键 location or warehouse、失败即回滚，与原双写语义逐字一致）。
                if quantity > 0:
                    ok, err = apply_stock_delta(
                        item.material, quantity,
                        transaction_type='adjustment_in',
                        reference_type='adjustment',
                        reference_id=adjustment.id,
                        remark=item.reason or adjustment.remark or '',
                        warehouse=adjustment.warehouse,
                        location=item.location,
                    )
                    if not ok:
                        db.session.rollback()
                        return api_error(err)
                elif quantity < 0:
                    ok, err = apply_stock_delta(
                        item.material, quantity,
                        transaction_type='adjustment_out',
                        reference_type='adjustment',
                        reference_id=adjustment.id,
                        remark=item.reason or adjustment.remark or '',
                        warehouse=adjustment.warehouse,
                        location=item.location,
                    )
                    if not ok:
                        db.session.rollback()
                        return api_error(err)

            adjustment.status = 'completed'
            stage_stock_document_snapshot(
                adjustment, deleting=False, operation='complete_adjustment',
                checkpoint=audit_checkpoint, reason='完成库存调整',
                reference_type='adjustment', target_name=adjustment.adjustment_no,
            )
            db.session.commit()
            log_operation('完成库存调整', f'调整单：{adjustment.adjustment_no}', 'adjustment', id)
            return jsonify({'status': 'success', 'msg': '库存调整已完成'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'库存调整完成失败: {e}')
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/adjustment/<int:id>/revert', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def revert_adjustment(id):
        from sqlalchemy.orm import selectinload
        from app import (AdjustmentOrder, _acquire_order_write_lock, api_error,
                         log_operation)
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_adjustment_stock
        adjustment = AdjustmentOrder.query.get_or_404(id)
        if adjustment.status != 'completed':
            return api_error('只有已完成的调整单可以反提交')
        try:
            # 加写锁并重新读取状态，避免多 worker 并发反提交导致库存重复回退
            locked, ok = _acquire_order_write_lock(AdjustmentOrder, id, 'completed', selectinload(AdjustmentOrder.items))
            if not ok:
                return api_error('该调整单已反提交，不能重复操作')
            adjustment = locked
            audit_checkpoint = stock_document_audit_checkpoint(adjustment, reference_type='adjustment')
            # BUG-2026-08-02-010 修复：反提交时对称回退库位库存（与 complete 方向相反）。
            # P2-3 收敛后库位同步由 apply_stock_delta 内部按 location_management_enabled()
            # 自动判定，本函数不再直接使用 use_location。
            recorded_result = _reverse_recorded_adjustment_stock(adjustment)
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                return api_error(recorded_result[1])
            if recorded_result is None:
                from app import StockTransaction, Warehouse, resolve_inventory_warehouse_id
                revert_warehouse = adjustment.warehouse
                txns = (StockTransaction.query.filter_by(reference_type='adjustment', reference_id=adjustment.id)
                        .order_by(StockTransaction.id).all())
                last_reverse = max((row.id for row in txns if (row.transaction_type or '').startswith('revert_')), default=0)
                active_txns = [row for row in txns if row.id > last_reverse and (row.quantity or 0) != 0]
                active_wh_ids = {row.warehouse_id for row in active_txns if row.warehouse_id is not None}
                if len(active_wh_ids) > 1:
                    db.session.rollback()
                    return api_error('历史调整原仓归属冲突，不能安全回冲')
                if len(active_wh_ids) == 1:
                    orig_wh_id = next(iter(active_wh_ids))
                    orig_wh = db.session.get(Warehouse, orig_wh_id)
                    if orig_wh is None:
                        db.session.rollback()
                        return api_error('历史调整原仓记录不存在，不能安全回冲')
                    header_wh_id = resolve_inventory_warehouse_id(adjustment.warehouse)
                    if header_wh_id is not None and header_wh_id != orig_wh.id:
                        db.session.rollback()
                        return api_error('调整单头仓库与原流水归属冲突，不能安全回冲')
                    revert_warehouse = orig_wh.name
                for item in adjustment.items:
                    if not item.material_id:
                        continue
                    quantity = item.quantity or 0
                    # P2-3 收敛：反提交经同一入口，delta 取负（complete +q → revert -q；
                    # complete -q → revert +q），与完成端严格对称。
                    if quantity > 0:
                        ok, err = apply_stock_delta(
                            item.material, -quantity,
                            transaction_type='revert_adjustment_in',
                            reference_type='adjustment',
                            reference_id=adjustment.id,
                            remark=f'反提交库存调整 {adjustment.adjustment_no}',
                            warehouse=revert_warehouse,
                            location=item.location,
                        )
                        if not ok:
                            db.session.rollback()
                            return api_error(err)
                    elif quantity < 0:
                        ok, err = apply_stock_delta(
                            item.material, -quantity,
                            transaction_type='revert_adjustment_out',
                            reference_type='adjustment',
                            reference_id=adjustment.id,
                            remark=f'反提交库存调整 {adjustment.adjustment_no}',
                            warehouse=revert_warehouse,
                            location=item.location,
                        )
                        if not ok:
                            db.session.rollback()
                            return api_error(err)
            adjustment.status = 'pending'
            stage_stock_document_snapshot(
                adjustment, deleting=False, operation='revert_adjustment',
                checkpoint=audit_checkpoint, reason='反提交库存调整',
                reference_type='adjustment', target_name=adjustment.adjustment_no,
            )
            db.session.commit()
            log_operation('反提交库存调整', f'调整单：{adjustment.adjustment_no}', 'adjustment', id)
            return jsonify({'status': 'success', 'msg': '反提交成功，库存已恢复'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'库存调整反提交失败: {e}')
            return api_error('反提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/adjustment/<int:id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_adjustment(id):
        from app import AdjustmentOrder, _acquire_order_write_lock, api_error, log_operation

        adjustment = AdjustmentOrder.query.get_or_404(id)
        if adjustment.status not in _DELETABLE_ADJUSTMENT_STATUSES:
            return api_error('只有草稿和已撤回的调整单可以删除')

        try:
            # 只删除用户选中时的状态，避免并发过账、撤回或重复删除串单。
            locked, ok = _acquire_order_write_lock(AdjustmentOrder, id, adjustment.status)
            if not ok:
                return jsonify({'status': 'error', 'msg': '该调整单状态已变更，请刷新后重试'}), 409
            adjustment = locked
            error = _adjustment_delete_error(adjustment)
            if error:
                db.session.rollback()
                return api_error(error)
            number = adjustment.adjustment_no
            _stage_adjustment_deletion(adjustment, '删除库存调整单')
            db.session.commit()
            log_operation('删除库存调整单', f'调整单：{number}', 'adjustment', id)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'库存调整单删除失败: {e}')
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/adjustment/batch_delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_delete_adjustment():
        from app import AdjustmentOrder, _acquire_order_write_lock, api_error, log_operation

        payload = request.get_json(silent=True) or {}
        ids = payload.get('ids') or request.form.getlist('ids')
        ids = list(dict.fromkeys(int(item_id) for item_id in ids if str(item_id).isdigit()))
        if not ids:
            return api_error('请选择要删除的库存调整单')

        adjustments = AdjustmentOrder.query.filter(AdjustmentOrder.id.in_(ids)).all()
        expected_statuses = {order.id: order.status for order in adjustments}
        for order in adjustments:
            error = _adjustment_delete_error(order)
            if error:
                return api_error(f'{order.adjustment_no}：{error}')

        deleted_count = 0
        skipped = []
        # 逐条加写锁并独立提交，单点失败仅回滚自身，不影响其余单据。
        for adjustment_id in ids:
            adjustment_no = None
            try:
                locked, ok = _acquire_order_write_lock(
                    AdjustmentOrder, adjustment_id, expected_statuses.get(adjustment_id, ()))
                if not ok or locked is None:
                    existing = AdjustmentOrder.query.get(adjustment_id)
                    adjustment_no = existing.adjustment_no if existing else f'ID:{adjustment_id}'
                    skipped.append(f'{adjustment_no}(状态已变更)')
                    db.session.rollback()
                    continue
                adjustment = locked
                adjustment_no = adjustment.adjustment_no
                error = _adjustment_delete_error(adjustment)
                if error:
                    skipped.append(f'{adjustment_no}({error})')
                    db.session.rollback()
                    continue
                _stage_adjustment_deletion(adjustment, '批量删除库存调整单')
                db.session.commit()
                deleted_count += 1
            except Exception:
                db.session.rollback()
                skipped.append(f'{adjustment_no or f"ID:{adjustment_id}"}(错误)')
                app.logger.exception('批量删除库存调整单失败: ID=%s', adjustment_id)

        msg = f'批量删除完成，共删除 {deleted_count} 张库存调整单'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        log_operation('批量删除库存调整单', f'共删除 {deleted_count} 张调整单', 'adjustment')
        return jsonify({'status': 'success', 'msg': msg, 'deleted': deleted_count, 'skipped': skipped})

    @app.route('/adjustment/export')
    @login_required
    def export_adjustment():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (AdjustmentOrder, AdjustmentOrderItem, Material, _apply_status_date_filters,
                         _get_order_list_filters, _status_from_search_keyword,
                         _warehouse_document_match_clause, _workbook_response,
                         resolve_request_warehouse)
        rows = []
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed', 'cancelled'))
        adjustment_type_filter = (request.args.get('adjustment_type') or '').strip()
        allowed_sorts = {'adjustment_no', 'date', 'adjustment_type', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = AdjustmentOrder.query.options(
            selectinload(AdjustmentOrder.items).joinedload(AdjustmentOrderItem.material).joinedload(Material.unit),
            selectinload(AdjustmentOrder.items).joinedload(AdjustmentOrderItem.unit),
        ).filter(AdjustmentOrder.status.is_distinct_from('deleted'))
        query = _apply_status_date_filters(query, AdjustmentOrder, status_filter, date_start, date_end)
        warehouse, warehouse_error = resolve_request_warehouse(request.args, include_inactive=True)
        if warehouse_error:
            from app import api_error
            return api_error(warehouse_error, 400)
        query = query.filter(
            _warehouse_document_match_clause(AdjustmentOrder.warehouse, warehouse))
        if adjustment_type_filter in ('surplus', 'loss'):
            query = query.filter(AdjustmentOrder.adjustment_type == adjustment_type_filter)
        if search:
            search_like = f'%{search}%'
            status_from_search = 'cancelled' if search == '已撤回' else _status_from_search_keyword(search, ('pending', 'completed', 'cancelled'))
            conditions = [
                AdjustmentOrder.adjustment_no.like(search_like),
                AdjustmentOrder.remark.like(search_like),
                AdjustmentOrderItem.reason.like(search_like),
                AdjustmentOrderItem.location.like(search_like),
                Material.code.like(search_like),
                Material.name.like(search_like),
                Material.spec.like(search_like),
            ]
            if status_from_search:
                conditions.append(AdjustmentOrder.status == status_from_search)
            query = query.outerjoin(AdjustmentOrderItem, AdjustmentOrderItem.adjustment_order_id == AdjustmentOrder.id).outerjoin(
                Material, AdjustmentOrderItem.material_id == Material.id
            ).filter(db.or_(*conditions)).distinct()
        sort_col = getattr(AdjustmentOrder, sort_by, AdjustmentOrder.created_at)
        orders = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).all()
        for order in orders:
            order_type = '盘盈' if order.adjustment_type == 'surplus' else '盘亏'
            if order.items:
                for item in order.items:
                    material = item.material
                    unit = item.unit or (material.unit if material and material.unit else None)
                    rows.append([
                        order.adjustment_no,
                        order.date.strftime('%Y-%m-%d') if order.date else '',
                        order_type,
                        order.warehouse or '',
                        material.code if material else '',
                        material.name if material else '',
                        material.spec if material else '',
                        unit.name if unit else '',
                        abs(item.quantity or 0),
                        item.location or '',
                        item.reason or '',
                        '草稿' if order.status == 'pending' else ('已完成' if order.status == 'completed' else ('已撤回' if order.status == 'cancelled' else order.status or '')),
                        order.remark or '',
                    ])
            else:
                rows.append([order.adjustment_no, order.date.strftime('%Y-%m-%d') if order.date else '', order_type, order.warehouse or '', '', '', '', '', 0, '', '', '草稿' if order.status == 'pending' else ('已完成' if order.status == 'completed' else ('已撤回' if order.status == 'cancelled' else order.status or '')), order.remark or ''])
        return _workbook_response(
            'adjustment_orders.xlsx',
            '库存调整',
            ['单据编号', '日期', '调整类型', '仓库', '物料编码', '物料名称', '规格', '单位', '数量', '库位', '原因', '状态', '备注'],
            rows,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/adjustment/import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def import_adjustment():
        from flask_login import current_user
        from app import (AdjustmentOrder, AdjustmentOrderItem, _find_or_create_material,
                         _get_excel_cell, _get_excel_number, _import_result, _order_no_from_row,
                         _parse_excel_date, _read_import_sheet, allow_negative_stock, api_error,
                         get_warehouse_stock_quantities, is_stock_sufficient,
                         location_management_enabled, normalize_stock_quantity,
                         resolve_request_warehouse, round_to_2_decimals,
                         validate_excel_extension, validate_excel_size,
                         validate_inventory_warehouse, _material_stock_unattributed)
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的库存调整文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['单据编号', '调整单号', '订单编号'],
            'date': ['日期'],
            'adjustment_type': ['调整类型', '类型'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量'],
            'warehouse': ['仓库', '仓库名称', '仓库编码'],
            'location': ['库位', '位置', '库位名称', '库位编码'],
            'reason': ['原因'],
            'remark': ['备注'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '调整单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            required = {'adjustment_type', 'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（调整类型、物料编码、数量）。检测到的表头：{", ".join(header_row)}')
            # Check every new draft before any master data or document is written.
            type_aliases = {
                '盘盈': 'surplus', '盘盈增加库存': 'surplus', 'surplus': 'surplus',
                'profit': 'surplus', 'in': 'surplus', 'plus': 'surplus',
                '盘亏': 'loss', '盘亏减少库存': 'loss', 'loss': 'loss',
                'out': 'loss', 'minus': 'loss',
            }
            row_headers = {}
            order_warehouses = {}
            order_types = {}
            warehouses = {}
            existing_orders = {}
            locations_required = location_management_enabled()
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                raw_qty = round_to_2_decimals(_get_excel_number(row, col_map, 'quantity'))
                if (not _get_excel_cell(row, col_map, 'material_code')
                        or raw_qty <= 0):
                    continue
                if raw_qty > 999999:
                    return api_error(f'第{row_idx}行：数量超过合理范围（最大 999999）')
                explicit_no = _get_excel_cell(row, col_map, 'order_no')
                if explicit_no:
                    if explicit_no not in existing_orders:
                        existing_orders[explicit_no] = AdjustmentOrder.query.filter_by(adjustment_no=explicit_no).first() is not None
                    if existing_orders[explicit_no]:
                        continue
                raw_type = _get_excel_cell(row, col_map, 'adjustment_type')
                adjustment_type = type_aliases.get(raw_type.lower())
                if adjustment_type is None:
                    return api_error(f'第{row_idx}行：调整类型无效，请填写盘盈或盘亏')
                warehouse_value = _get_excel_cell(row, col_map, 'warehouse')
                if warehouse_value not in warehouses:
                    warehouse, error = resolve_request_warehouse({'warehouse': warehouse_value})
                    if error:
                        return api_error(f'第{row_idx}行：{error}')
                    warehouses[warehouse_value] = warehouse.name
                warehouse_name = warehouses[warehouse_value]
                if locations_required and not _get_excel_cell(row, col_map, 'location'):
                    return api_error(f'第{row_idx}行：库位管理已开启，请填写库位')
                if explicit_no and explicit_no in order_warehouses and order_warehouses[explicit_no] != warehouse_name:
                    return api_error(f'第{row_idx}行：同一库存调整单的仓库必须一致')
                if explicit_no:
                    if order_types.setdefault(explicit_no, adjustment_type) != adjustment_type:
                        return api_error(f'第{row_idx}行：库存调整单 {explicit_no} 不能混用盘盈和盘亏，请按方向拆单')
                    order_warehouses[explicit_no] = warehouse_name
                row_headers[row_idx] = (warehouse_name, adjustment_type)
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            loss_totals = {}
            wh_stock_cache = {}
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = round_to_2_decimals(_get_excel_number(row, col_map, 'quantity'))
                if not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：物料编码为空或数量不正确')
                    continue
                order_no = _order_no_from_row(row, col_map, 'order_no', 'ADJ')
                order = orders_by_no.get(order_no)
                if not order:
                    if AdjustmentOrder.query.filter_by(adjustment_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：调整单号 {order_no} 已存在')
                        continue
                    warehouse_name, adjustment_type = row_headers[row_idx]
                    order = AdjustmentOrder(
                        adjustment_no=order_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        adjustment_type=adjustment_type,
                        warehouse=warehouse_name,
                        source_type='import',
                        remark=_get_excel_cell(row, col_map, 'remark'),
                        status='pending',
                        operator_id=current_user.id,
                    )
                    db.session.add(order)
                    db.session.flush()
                    orders_by_no[order_no] = order
                    order_count += 1
                material = _find_or_create_material(
                    material_code,
                    _get_excel_cell(row, col_map, 'material_name'),
                    _get_excel_cell(row, col_map, 'spec'),
                    _get_excel_cell(row, col_map, 'unit'),
                    warnings=warnings,
                )
                if order.adjustment_type == 'loss' and not allow_negative_stock():
                    if order.warehouse not in wh_stock_cache:
                        wh_obj, _ = validate_inventory_warehouse(order.warehouse)
                        wh_stock_cache[order.warehouse] = get_warehouse_stock_quantities(wh_obj) if wh_obj else {}
                    key = (order.adjustment_no, material.id)
                    cum_qty = round_to_2_decimals(loss_totals.get(key, 0) + quantity)
                    loss_totals[key] = cum_qty
                    current_stock = normalize_stock_quantity(wh_stock_cache[order.warehouse].get(material.id, 0))
                    if (not is_stock_sufficient(current_stock, cum_qty)
                            and _material_stock_unattributed(material.id)):
                        # stock-truth: reason=无法归属仓库的历史遗留库存兜底，与 deduct_stock_atomic 口径一致
                        current_stock = normalize_stock_quantity(material.stock or 0)
                    if not is_stock_sufficient(current_stock, cum_qty):
                        db.session.rollback()
                        return api_error(f'第{row_idx}行：物料 {material.code} 在 {order.warehouse} 库存不足（当前 {current_stock:.2f}，待盘亏 {cum_qty:.2f}）')
                db.session.add(AdjustmentOrderItem(
                    adjustment_order_id=order.id,
                    material_id=material.id,
                    location=_get_excel_cell(row, col_map, 'location') or None,
                    quantity=quantity if order.adjustment_type == 'surplus' else -quantity,
                    unit_id=material.unit_id,
                    reason=_get_excel_cell(row, col_map, 'reason'),
                ))
                item_count += 1
            db.session.commit()
            return _import_result('库存调整单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'库存调整导入失败: {e}')
            return api_error(f'库存调整导入失败，请稍后重试或联系管理员')
