#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 领料出库（requisition）域路由。
#
# 批量拆分模式：与合同（contract）域一致，采用「register_requisition_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 requisition_list、
# requisition_detail、save_requisition_table、complete_requisition 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（ProductionRequisition 模型、ProductionRequisitionItem、
#   各辅助函数 _render_requisition_form / _get_order_list_filters /
#   _apply_status_date_filters / api_error / _workbook_response /
#   validate_excel_extension / validate_excel_size / _read_import_sheet /
#   _get_excel_cell / _get_excel_number / _order_no_from_row 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_xxx_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from collections import Counter
from flask import jsonify, render_template, request, send_file
from flask_login import login_required
from pydantic import BaseModel, Field

from db import db
from services.import_validation import InactiveMaterialImportError
from services.web_document_idempotency import (web_document_idempotent,
                                               web_document_command_idempotent, stage_document_response)
from utils import require_role


class RequisitionReturnDraftItem(BaseModel):
    material_id: int = Field(gt=0)
    quantity: float = Field(gt=0, allow_inf_nan=False)


class RequisitionReturnDraftRequest(BaseModel):
    remark: str = ''
    items: list[RequisitionReturnDraftItem] = Field(default_factory=list)


# no-test:reason=路由注册辅助函数，能力由 requisition_* 各路由测试覆盖
def register_requisition_routes(app):
    @app.route('/requisition')
    @login_required
    def requisition_list():
        from app import (BOM, Material, ProductionRequisition,
                         ProductionRequisitionItem, _apply_status_date_filters,
                         _get_order_list_filters, _status_from_search_keyword,
                         get_active_warehouses, get_default_warehouse,
                         location_management_enabled)
        from sqlalchemy.orm import joinedload, selectinload
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'req_no', 'date', 'production_order', 'purpose', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = ProductionRequisition.query.options(
            joinedload(ProductionRequisition.operator),
            joinedload(ProductionRequisition.bom),
            selectinload(ProductionRequisition.items).options(
                joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
                joinedload(ProductionRequisitionItem.unit),
            )
        )
        query = _apply_status_date_filters(query, ProductionRequisition, status_filter, date_start, date_end)
        if search:
            search_like = f'%{search}%'
            status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
            conditions = [
                ProductionRequisition.req_no.like(search_like),
                ProductionRequisition.production_order.like(search_like),
                ProductionRequisition.purpose.like(search_like),
                ProductionRequisition.warehouse.like(search_like),
                ProductionRequisition.remark.like(search_like),
                BOM.bom_no.like(search_like),
                BOM.product_name.like(search_like),
                Material.code.like(search_like),
                Material.name.like(search_like),
                Material.spec.like(search_like),
            ]
            if status_from_search:
                conditions.append(ProductionRequisition.status == status_from_search)
            query = query.outerjoin(BOM, ProductionRequisition.bom_id == BOM.id).outerjoin(
                ProductionRequisitionItem, ProductionRequisitionItem.requisition_id == ProductionRequisition.id
            ).outerjoin(Material, ProductionRequisitionItem.material_id == Material.id).filter(db.or_(*conditions)).distinct()
        sort_col = getattr(ProductionRequisition, sort_by, ProductionRequisition.created_at)
        # F2.16：列表分页（此前全量 .all()），并去掉全量 BOM 下拉（模板改 quick-select）
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = request.args.get('per_page', default=20, type=int)
        if per_page not in (20, 50, 100, 200):
            per_page = 20
        pagination = query.order_by(
            sort_col.asc() if sort_order == 'asc' else sort_col.desc()
        ).paginate(page=page, per_page=per_page, error_out=False)
        requisitions = pagination.items
        filters = {
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
        }
        return render_template('requisition.html', requisitions=requisitions, pagination=pagination, filters=filters, sort_by=sort_by, sort_order=sort_order, per_page=per_page, warehouses=get_active_warehouses(), default_warehouse=get_default_warehouse(), location_management_enabled=location_management_enabled())

    @app.route('/production_requisition/add')
    @app.route('/production_requisition')
    @app.route('/requisition/add', methods=['GET'])
    @login_required
    def requisition_legacy_page():
        from app import _render_requisition_form
        return _render_requisition_form()

    @app.route('/requisition/<int:id>')
    @login_required
    def requisition_detail(id):
        from app import (Material, ProductionRequisition,
                         ProductionRequisitionItem, _render_requisition_form)
        from sqlalchemy.orm import joinedload, selectinload
        requisition = ProductionRequisition.query.options(
            joinedload(ProductionRequisition.operator),
            joinedload(ProductionRequisition.bom),
            selectinload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
            selectinload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.unit)
        ).get_or_404(id)
        return _render_requisition_form(requisition)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/save_table', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_idempotent
    def save_requisition_table():
        from datetime import date
        from flask_login import current_user
        from app import (ProductionRequisition, ProductionRequisitionItem,
                         _clean_int, _material_from_payload, _parse_form_date,
                         allow_negative_stock, api_error,
                         assert_warehouse_active, generate_order_no,
                         get_default_warehouse, get_warehouse_stock_quantities,
                         is_stock_sufficient, validate_inventory_warehouse,
                         location_management_enabled, log_operation,
                         normalize_stock_quantity, parse_float_value,
                         round_to_2_decimals)
        data = request.get_json(silent=True) or {}
        order_id = _clean_int(data.get('order_id'))
        req_no = (data.get('order_no') or data.get('req_no') or '').strip()
        header = data.get('header') or {}
        items_data = data.get('items') or []

        if not items_data:
            return api_error('请至少填写一条工单领料明细')

        # BUG-2026-08-05-008：仓库必填（AGENTS.md 规则），未填写时自动带入默认仓库
        # P1-6：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）
        warehouse = (header.get('warehouse') or data.get('warehouse') or '').strip()
        raw_warehouse_id = header.get('warehouse_id')
        if raw_warehouse_id in (None, ''):
            raw_warehouse_id = data.get('warehouse_id')
        if raw_warehouse_id is not None:
            raw_warehouse_id = str(raw_warehouse_id).strip()
        if not warehouse and not raw_warehouse_id:
            default_wh = get_default_warehouse()
            if default_wh:
                warehouse = default_wh.name
        if not warehouse and not raw_warehouse_id:
            return api_error('请选择仓库')
        if raw_warehouse_id:
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return api_error(wh_err)
            warehouse = wh_obj.name
        # BUG-2026-08-16-016：仓库必须处于启用状态（与其他出入库单据一致）
        wh_ok, wh_msg = assert_warehouse_active(warehouse, allow_empty=False)
        if not wh_ok:
            return api_error(wh_msg)
        # P1-BUGFIX: 库位（开启库位管理时必填，AGENTS.md 规则二）
        location = (header.get('location') or data.get('location') or '').strip()
        # BUG-2026-08-16-016：库位管理启用时库位必填，避免无库位草稿被完成路由卡死
        if location_management_enabled() and not location:
            return api_error('库位管理已启用，请选择库位')

        try:
            warehouse_obj, warehouse_err = validate_inventory_warehouse(warehouse)
            if warehouse_err:
                return api_error(warehouse_err)
            warehouse_stock = get_warehouse_stock_quantities(warehouse_obj)
            required_by_material = {}
            if order_id:
                requisition = db.session.get(ProductionRequisition, order_id)
                if not requisition:
                    return api_error('工单领料单不存在，请刷新后重试')
                req_no = requisition.req_no
                if requisition.status != 'pending':
                    return api_error('只有草稿状态的工单领料单可以修改')
                duplicate = ProductionRequisition.query.filter(
                    ProductionRequisition.req_no == req_no,
                    ProductionRequisition.id != order_id
                ).first()
                if duplicate:
                    return api_error('工单领料单号已存在')
            else:
                req_no = generate_order_no('REQ')
                requisition = ProductionRequisition.query.filter_by(req_no=req_no).first()
                if requisition:
                    if requisition.status != 'pending':
                        return api_error('工单领料单号已存在')
                    db.session.rollback()
                    return api_error('工单领料单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。', 409)
                else:
                    requisition = ProductionRequisition(req_no=req_no, status='pending', operator_id=current_user.id)
                    db.session.add(requisition)

            requisition.req_no = req_no
            parsed_req_date = _parse_form_date(data.get('date'), requisition.date if order_id else date.today())
            if parsed_req_date and parsed_req_date > date.today():
                db.session.rollback()
                return api_error('领料日期不能晚于今天')
            requisition.date = parsed_req_date
            requisition.bom_id = _clean_int(header.get('bom_id'))
            requisition.production_order = (header.get('production_order') or '').strip()
            requisition.purpose = (header.get('purpose') or '').strip()
            requisition.picker = (header.get('picker') or '').strip()
            requisition.warehouse = warehouse
            requisition.location = location
            requisition.remark = (header.get('remark') or '').strip()
            if 'over_issue_reason' in header or 'over_issue_reason' in data:
                raw_over_reason = header.get('over_issue_reason') if 'over_issue_reason' in header else data.get('over_issue_reason')
                requisition.over_issue_reason = (str(raw_over_reason or '').strip()[:200]) or None
            if not requisition.operator_id:
                requisition.operator_id = current_user.id
            db.session.flush()
            existing_material_counts = Counter(item.material_id for item in requisition.items) if order_id else Counter()
            ProductionRequisitionItem.query.filter_by(requisition_id=requisition.id).delete()

            for item_data in items_data:
                material = _material_from_payload(item_data)
                if not material:
                    db.session.rollback()
                    return api_error(f'物料不存在：{item_data.get("code") or ""}')
                if material.status == 'inactive' and not existing_material_counts[material.id]:
                    db.session.rollback()
                    return api_error(f'物料 {material.code} 已停用，不能新增明细')
                if material.status == 'inactive':
                    existing_material_counts[material.id] -= 1
                quantity = round_to_2_decimals(parse_float_value(item_data.get('quantity'), 0))
                if quantity <= 0:
                    db.session.rollback()
                    return api_error(f'物料 {material.code} 的数量必须大于0')
                from services.stock_unit_guard import require_stock_unit
                try:
                    unit_id = require_stock_unit(material, item_data.get('unit_id'))
                except ValueError as error:
                    db.session.rollback()
                    return api_error(str(error))
                current_stock = normalize_stock_quantity(warehouse_stock.get(material.id, 0))
                required = required_by_material.get(material.id, 0) + quantity
                if not allow_negative_stock() and not is_stock_sufficient(current_stock, required):
                    db.session.rollback()
                    return api_error(f'物料 {material.code} 库存不足，当前库存：{current_stock:.2f}')
                required_by_material[material.id] = required
                db.session.add(ProductionRequisitionItem(
                    requisition_id=requisition.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=unit_id,
                    remark=(item_data.get('remark') or '').strip()
                ))

            db.session.flush()
            db.session.expire(requisition, ['items'])
            if getattr(requisition, 'work_order_id', None):
                from services.work_order_sync import check_work_order_requisition_over_issue
                wo_ok, is_over, wo_msg = check_work_order_requisition_over_issue(requisition)
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
                if is_over:
                    requisition.requisition_kind = 'supplement'
            stage_document_response({'status':'success','msg':'保存成功','id':requisition.id,'order_no':requisition.req_no})
            db.session.commit()
            log_operation('保存工单领料单', f'工单领料单：{requisition.req_no}', 'requisition', requisition.id)
            return jsonify({'status': 'success', 'msg': '保存成功', 'id': requisition.id, 'order_no': requisition.req_no})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'保存工单领料单表格失败: {e}')
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/add', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_idempotent
    def add_requisition():
        from flask_login import current_user
        from app import (ProductionRequisition, api_error,
                         assert_warehouse_active, generate_order_no,
                         get_default_warehouse, location_management_enabled,
                         log_operation, validate_inventory_warehouse)
        try:
            bom_id = request.form.get('bom_id')
            production_order = (request.form.get('production_order') or '').strip()
            purpose = (request.form.get('purpose') or '').strip()
            picker = (request.form.get('picker') or '').strip()
            remark = (request.form.get('remark') or '').strip()
            # BUG-2026-08-05-008：仓库必填，未填写时自动带入默认仓库
            # P1-6：同时收 warehouse_id（ID 优先）与 warehouse 名称（旧客户端兜底）
            warehouse = (request.form.get('warehouse') or '').strip()
            raw_warehouse_id = request.form.get('warehouse_id')
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                if default_wh:
                    warehouse = default_wh.name
            if not warehouse and not raw_warehouse_id:
                return api_error('请选择仓库')
            if raw_warehouse_id:
                wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
                if wh_err:
                    return api_error(wh_err)
                warehouse = wh_obj.name
            # BUG-2026-08-16-016：仓库必须处于启用状态（与其他出入库单据一致）
            wh_ok, wh_msg = assert_warehouse_active(warehouse, allow_empty=False)
            if not wh_ok:
                return api_error(wh_msg)
            # P1-BUGFIX: 库位（开启库位管理时必填，AGENTS.md 规则二）
            location = (request.form.get('location') or '').strip()
            # BUG-2026-08-16-016：库位管理启用时库位必填，避免无库位草稿被完成路由卡死
            if location_management_enabled() and not location:
                return api_error('库位管理已启用，请选择库位')

            req_no = generate_order_no('REQ')
            requisition = ProductionRequisition(
                req_no=req_no,
                bom_id=int(bom_id) if bom_id else None,
                production_order=production_order,
                purpose=purpose,
                picker=picker,
                warehouse=warehouse,
                location=location,
                remark=remark,
                status='pending',
                operator_id=current_user.id
            )
            db.session.add(requisition)
            db.session.flush()
            stage_document_response({'status': 'success', 'id': requisition.id, 'msg': '保存成功'})
            db.session.commit()
            log_operation('保存工单领料单', f'工单领料单：{req_no}', 'requisition', requisition.id)
            return jsonify({'status': 'success', 'id': requisition.id, 'msg': '保存成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'保存工单领料单失败: {e}')
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/update', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def update_requisition(id):
        from app import (BOM, ProductionRequisition, allow_negative_stock, api_error,
                         get_default_warehouse, get_warehouse_stock_quantities,
                         is_stock_sufficient, location_management_enabled, log_operation,
                         validate_inventory_warehouse)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'pending':
            return api_error('只有草稿状态的工单领料单可以修改')

        try:
            bom_id_raw = (request.form.get('bom_id') or '').strip()
            resolved_bom_id = None
            if bom_id_raw:
                try:
                    resolved_bom_id = int(bom_id_raw)
                except (TypeError, ValueError):
                    return api_error('BOM 标识格式无效')
                if not db.session.get(BOM, resolved_bom_id):
                    return api_error('所选 BOM 不存在')
            # BUG-2026-08-05-008：仓库必填，未填写时自动带入默认仓库
            # P1-6 / PC-P2-04：统一归一为 wh_obj.name，防止把仓库编码直接写入仓库列
            warehouse = (request.form.get('warehouse') or '').strip()
            raw_warehouse_id = request.form.get('warehouse_id')
            if not warehouse and not raw_warehouse_id:
                default_wh = get_default_warehouse()
                if default_wh:
                    warehouse = default_wh.name
            if not warehouse and not raw_warehouse_id:
                return api_error('请选择仓库')
            wh_obj, wh_err = validate_inventory_warehouse(warehouse, raw_warehouse_id)
            if wh_err:
                return api_error(wh_err)
            warehouse = wh_obj.name
            # P1-BUGFIX: 库位（开启库位管理时必填，AGENTS.md 规则二）
            location = (request.form.get('location') or '').strip()
            if location_management_enabled() and not location:
                return api_error('库位管理已启用，请选择库位')
            # PC-P2-04：换仓后复核目标仓库存是否满足已有明细需求
            if warehouse != (requisition.warehouse or '') and requisition.items and not allow_negative_stock():
                wh_stock = get_warehouse_stock_quantities(wh_obj)
                needed = {}
                materials_by_id = {}
                for item in requisition.items:
                    needed[item.material_id] = needed.get(item.material_id, 0) + float(item.quantity or 0)
                    if item.material:
                        materials_by_id[item.material_id] = item.material
                for mat_id, req_qty in needed.items():
                    avail = float(wh_stock.get(mat_id, 0) or 0)
                    if not is_stock_sufficient(avail, req_qty):
                        mat = materials_by_id.get(mat_id)
                        code = mat.code if mat else str(mat_id)
                        return api_error(f'切换仓库后物料 {code} 库存不足，目标仓库存：{avail:.2f}，本单需求：{req_qty:.2f}')
            requisition.bom_id = resolved_bom_id
            requisition.production_order = (request.form.get('production_order') or '').strip()
            requisition.purpose = (request.form.get('purpose') or '').strip()
            requisition.picker = (request.form.get('picker') or '').strip()
            requisition.warehouse = warehouse
            requisition.location = location
            requisition.remark = (request.form.get('remark') or '').strip()
            db.session.commit()
            log_operation('修改工单领料单', f'工单领料单：{requisition.req_no}', 'requisition', id)
            return jsonify({'status': 'success', 'msg': '保存成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'修改工单领料单失败: {e}')
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/item/add', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def add_requisition_item(id):
        from app import (Material, ProductionRequisition,
                         ProductionRequisitionItem, allow_negative_stock, api_error,
                         get_warehouse_stock_quantities, is_stock_sufficient,
                         parse_float_value, round_to_2_decimals, validate_inventory_warehouse)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'pending':
            return api_error('只有草稿状态的工单领料单可以添加明细')
        try:
            material_code = (request.form.get('material_code') or '').strip()
            quantity = round_to_2_decimals(parse_float_value(request.form.get('quantity'), 1))
            unit_id = request.form.get('unit_id')

            material = Material.query.filter_by(code=material_code).first()
            if not material:
                return api_error('物料编码不存在')
            if material.status == 'inactive':
                return api_error(f'物料 {material.code} 已停用，不能新增明细')
            if quantity <= 0:
                return api_error('工单领料数量必须大于 0')

            from services.stock_unit_guard import require_stock_unit
            try:
                unit_id = require_stock_unit(material, unit_id)
            except ValueError as error:
                return api_error(str(error))
            warehouse_obj, warehouse_err = validate_inventory_warehouse(requisition.warehouse)
            if warehouse_err:
                return api_error(warehouse_err)
            available = get_warehouse_stock_quantities(warehouse_obj).get(material.id, 0)
            required = quantity + sum(
                sibling.quantity or 0 for sibling in requisition.items
                if sibling.material_id == material.id)
            if not allow_negative_stock() and not is_stock_sufficient(available, required):
                return api_error(f'物料 {material.code} 库存不足，当前仓库库存：{available}，本单合计需求：{required}')

            item = ProductionRequisitionItem(
                requisition_id=id,
                material_id=material.id,
                quantity=quantity,
                unit_id=unit_id
            )
            db.session.add(item)
            db.session.flush()
            db.session.expire(requisition, ['items'])
            if getattr(requisition, 'work_order_id', None):
                from services.work_order_sync import check_work_order_requisition_over_issue
                wo_ok, is_over, wo_msg = check_work_order_requisition_over_issue(requisition)
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
                if is_over:
                    requisition.requisition_kind = 'supplement'
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500
            return jsonify({'status': 'success'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/item/<int:item_id>/update', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def update_requisition_item(id, item_id):
        from app import (ProductionRequisition, ProductionRequisitionItem,
                         allow_negative_stock, api_error, get_warehouse_stock_quantities,
                         is_stock_sufficient, parse_float_value, round_to_2_decimals,
                         validate_inventory_warehouse)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'pending':
            return api_error('只有草稿状态的工单领料单可以修改明细')

        item = ProductionRequisitionItem.query.get_or_404(item_id)
        if item.requisition_id != id:
            return api_error('工单领料明细不属于当前工单领料单')

        try:
            quantity = round_to_2_decimals(parse_float_value(request.form.get('quantity'), item.quantity))
            if quantity <= 0:
                return api_error('数量必须大于0')
            from services.stock_unit_guard import require_stock_unit
            try:
                require_stock_unit(item.material, item.unit_id)
            except ValueError as error:
                return api_error(str(error))
            warehouse_obj, warehouse_err = validate_inventory_warehouse(requisition.warehouse)
            if warehouse_err:
                return api_error(warehouse_err)
            warehouse_stock = get_warehouse_stock_quantities(warehouse_obj)
            available = warehouse_stock.get(item.material_id, 0)
            required = quantity + sum(
                sibling.quantity or 0 for sibling in requisition.items
                if sibling.id != item.id and sibling.material_id == item.material_id)
            if not allow_negative_stock() and not is_stock_sufficient(available, required):
                return api_error(f'物料 {item.material.code} 库存不足，当前仓库库存：{available}，本单合计需求：{required}')

            item.quantity = quantity
            db.session.flush()
            db.session.expire(requisition, ['items'])
            if getattr(requisition, 'work_order_id', None):
                from services.work_order_sync import check_work_order_requisition_over_issue
                wo_ok, is_over, wo_msg = check_work_order_requisition_over_issue(requisition)
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
                if is_over:
                    requisition.requisition_kind = 'supplement'
            db.session.commit()
            return jsonify({'status': 'success', 'msg': '修改成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'工单领料明细修改失败: {e}')
            return api_error('修改失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/item/<int:item_id>/delete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def delete_requisition_item(id, item_id):
        from app import (ProductionRequisition, ProductionRequisitionItem,
                         api_error)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'pending':
            return api_error('只有草稿状态的工单领料单可以删除明细')
        item = ProductionRequisitionItem.query.get_or_404(item_id)
        if item.requisition_id != id:
            return api_error('工单领料明细不存在或已被删除')
        db.session.delete(item)
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        return jsonify({'status': 'success'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/batch_delete_items', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def batch_delete_requisition_items(id):
        from app import (ProductionRequisition, ProductionRequisitionItem,
                         api_error)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'pending':
            return api_error('只有草稿状态的工单领料单可以删除明细')

        data = request.get_json(silent=True) or {}
        ids = data.get('ids') or []
        try:
            ids = [int(item_id) for item_id in ids]
        except (TypeError, ValueError):
            return api_error('请选择要删除的明细')
        if not ids:
            return api_error('请选择要删除的明细')

        try:
            ProductionRequisitionItem.query.filter(
                ProductionRequisitionItem.requisition_id == id,
                ProductionRequisitionItem.id.in_(ids)
            ).delete(synchronize_session=False)
            db.session.commit()
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量删除工单领料明细失败: {e}')
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/batch_add_items', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def batch_add_requisition_items(id):
        from app import (Material, ProductionRequisition,
                         ProductionRequisitionItem, allow_negative_stock,
                         api_error, get_warehouse_stock_quantities, is_stock_sufficient, parse_float_value,
                         validate_inventory_warehouse,
                         round_to_2_decimals)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'pending':
            return api_error('只有草稿状态的工单领料单可以添加明细')

        data = request.get_json(silent=True) or {}
        content = (data.get('content') or '').strip()
        if not content:
            return api_error('请输入物料信息')

        added = 0
        errors = []
        try:
            warehouse_obj, warehouse_err = validate_inventory_warehouse(requisition.warehouse)
            if warehouse_err:
                return api_error(warehouse_err)
            warehouse_stock = get_warehouse_stock_quantities(warehouse_obj)
            required_by_material = {}
            for existing in requisition.items:
                required_by_material[existing.material_id] = (
                    required_by_material.get(existing.material_id, 0) + (existing.quantity or 0))
            for line_no, raw_line in enumerate(content.splitlines(), start=1):
                line = raw_line.strip()
                if not line:
                    continue
                parts = [part.strip() for part in line.replace('\t', ',').split(',')]
                material_code = parts[0] if parts else ''
                quantity = round_to_2_decimals(parse_float_value(parts[1] if len(parts) > 1 else None, 0))
                if not material_code or quantity <= 0:
                    errors.append(f'第 {line_no} 行格式不正确')
                    continue
                material = Material.query.filter_by(code=material_code).first()
                if not material:
                    errors.append(f'第 {line_no} 行物料不存在：{material_code}')
                    continue
                if material.status == 'inactive':
                    errors.append(f'第 {line_no} 行物料 {material_code} 已停用')
                    continue
                required = required_by_material.get(material.id, 0) + quantity
                if not allow_negative_stock() and not is_stock_sufficient(warehouse_stock.get(material.id, 0), required):
                    errors.append(f'第 {line_no} 行库存不足：{material_code}')
                    continue
                required_by_material[material.id] = required
                db.session.add(ProductionRequisitionItem(
                    requisition_id=id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=material.unit_id
                ))
                added += 1
            if added == 0:
                return api_error(errors[0] if errors else '未添加任何明细')
            db.session.flush()
            db.session.expire(requisition, ['items'])
            if getattr(requisition, 'work_order_id', None):
                from services.work_order_sync import check_work_order_requisition_over_issue
                wo_ok, is_over, wo_msg = check_work_order_requisition_over_issue(requisition)
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
                if is_over:
                    requisition.requisition_kind = 'supplement'
            db.session.commit()
            msg = f'成功添加 {added} 条'
            if errors:
                msg += '，部分行失败：' + '；'.join(errors[:3])
            return jsonify({'status': 'success', 'msg': msg})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量添加工单领料明细失败: {e}')
            return api_error('添加失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/complete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def complete_requisition(id):
        from sqlalchemy.orm import selectinload
        # P1-7②（2026-09-25）：库存写入改经 apply_stock_delta 单点入口
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta
        from app import (ProductionRequisition, _acquire_order_write_lock,
                         api_error, get_default_warehouse,
                         location_management_enabled, log_operation)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'pending':
            return api_error('当前工单领料单状态不可完结')
        try:
            # 加写锁并重新读取状态，避免多 worker 并发重复扣库存
            locked, ok = _acquire_order_write_lock(ProductionRequisition, id, 'pending', selectinload(ProductionRequisition.items))
            if not ok:
                return api_error('当前工单领料单状态不可完结')
            requisition = locked
            if getattr(requisition, 'work_order_id', None):
                from services.work_order_sync import (
                    check_work_order_allows_execution_change,
                    check_work_order_requisition_over_issue,
                )
                wo_ok, wo_msg = check_work_order_allows_execution_change(requisition.work_order_id, action_label='完成领料')
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
                over_ok, is_over, over_msg = check_work_order_requisition_over_issue(requisition)
                if not over_ok:
                    db.session.rollback()
                    return api_error(over_msg, 400)
                if is_over:
                    requisition.requisition_kind = 'supplement'
            from datetime import date as _today_date
            if requisition.date and requisition.date > _today_date.today():
                db.session.rollback()
                return api_error('领料日期不能晚于今天')
            # BUG-2026-08-05-008：加锁后再做仓库赋值与必填校验，避免锁前修改被 rollback 丢弃
            if not (requisition.warehouse or '').strip():
                default_wh = get_default_warehouse()
                if default_wh:
                    requisition.warehouse = default_wh.name
            if not (requisition.warehouse or '').strip():
                db.session.rollback()
                return api_error('请选择仓库')
            from app import assert_warehouse_active
            warehouse_ok, warehouse_message = assert_warehouse_active(requisition.warehouse, allow_empty=False)
            if not warehouse_ok:
                db.session.rollback()
                return api_error(warehouse_message)
            # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
            if location_management_enabled() and not (requisition.location or '').strip():
                db.session.rollback()
                return api_error('库位管理已启用，请选择库位')
            if not requisition.items:
                db.session.rollback()
                return api_error('请至少添加一条工单领料明细后再完成')
            # P1-7②（2026-09-25）：领料扣减收敛到唯一入口 apply_stock_delta。
            # 纯重构、行为不变：deduct_stock 本就是 deduct_stock_atomic 的薄包装
            # （app.py:4478），入口的库位分支最终也落到
            # deduct_location_inventory_atomic（app.py:4692），原子性未变；
            # 库位键口径 (location or '').strip() or warehouse 与这里原写法逐字一致。
            #
            # 唯一口径差（必须显式补回，否则会把"0 数量明细拒绝整单"放宽为放行）：
            #   apply_stock_delta 对 delta==0 直接成功且不写账，而原
            #   deduct_stock(material, 0) 会走进 deduct_stock_atomic 的
            #   qty<=0 分支返回 (False, '扣减数量必须大于 0')。
            #   因此这里对"物料存在但数量 <= 0"显式拒绝，保持原语义；
            #   material 为空仍交由入口返回 '物料不存在'，与原 deduct_stock 一致。
            from services.stock_unit_guard import require_stock_unit
            for item in requisition.items:
                if item.material:
                    try:
                        item.unit_id = require_stock_unit(item.material, item.unit_id)
                    except ValueError as error:
                        db.session.rollback()
                        return api_error(str(error))
            audit_checkpoint = stock_document_audit_checkpoint(requisition, reference_type='requisition')
            for item in requisition.items:
                qty = item.quantity or 0
                if item.material and qty <= 0:
                    db.session.rollback()
                    return api_error('扣减数量必须大于 0')
                ok, error_msg = apply_stock_delta(
                    item.material, -qty,
                    transaction_type='requisition',
                    reference_type='requisition',
                    reference_id=requisition.id,
                    warehouse=requisition.warehouse,
                    location=requisition.location,
                )
                if not ok:
                    db.session.rollback()
                    return api_error(error_msg or f'物料 {item.material.code} 库存不足')
            requisition.status = 'completed'
            for item in requisition.items:
                item.issued_quantity = float(item.quantity or 0)
            if getattr(requisition, 'work_order_id', None):
                from services.work_order_sync import sync_work_order_execution_from_db
                sync_work_order_execution_from_db(requisition.work_order_id)
            try:
                stage_stock_document_snapshot(
                    requisition, deleting=False, operation='complete_requisition', checkpoint=audit_checkpoint,
                    reference_type='requisition', target_name=requisition.req_no, reason='完成工单领料',
                )
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return api_error('提交失败，请稍后重试')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'工单领料完成失败: {e}')
            return api_error('提交失败，请稍后重试')
        log_operation('工单领料完成', f'工单领料单：{requisition.req_no}', 'requisition', id)
        return jsonify({'status': 'success'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/revert', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def revert_requisition(id):
        """工单领料单撤销"""
        from sqlalchemy.orm import selectinload
        # P1-7②（2026-09-25）：库存写入改经 apply_stock_delta 单点入口
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_stock_delta, _reverse_recorded_order_stock
        from app import (InOrder, ProductionRequisition, _acquire_order_write_lock,
                         api_error, log_operation)
        requisition = ProductionRequisition.query.get_or_404(id)
        if requisition.status != 'completed':
            return api_error('只有已完成的工单领料单可以撤销')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发反提交导致库存重复恢复
            locked, ok = _acquire_order_write_lock(ProductionRequisition, id, 'completed', selectinload(ProductionRequisition.items))
            if not ok:
                return api_error('该工单领料单已撤销，不能重复操作')
            requisition = locked
            has_wo_link = bool(getattr(requisition, 'work_order_id', None))
            has_direct_return = False
            if not has_wo_link and getattr(requisition, 'req_no', None):
                has_direct_return = (
                    InOrder.query.filter(
                        InOrder.purpose == f'生产退料：原领料单 {requisition.req_no}',
                        InOrder.status == 'completed',
                    ).first()
                    is not None
                )
            if has_wo_link:
                from services.work_order_sync import check_work_order_allows_execution_change
                wo_ok, wo_msg = check_work_order_allows_execution_change(requisition.work_order_id, action_label='反提交领料')
                if not wo_ok:
                    db.session.rollback()
                    return api_error(wo_msg, 400)
            if has_wo_link or has_direct_return:
                from services.work_order_sync import check_work_order_requisition_revert_allowed
                rev_ok, rev_msg = check_work_order_requisition_revert_allowed(requisition)
                if not rev_ok:
                    db.session.rollback()
                    return api_error(rev_msg, 400)
            audit_checkpoint = stock_document_audit_checkpoint(requisition, reference_type='requisition')
            # 恢复库存（走 add_stock 写流水+归一化，与 complete_requisition 对称）
            recorded_result = _reverse_recorded_order_stock(requisition)
            if recorded_result is not None and not recorded_result[0]:
                db.session.rollback()
                return api_error(recorded_result[1])
            if recorded_result is None:
                for item in requisition.items:
                    if item.material and (item.quantity or 0) > 0:
                        # P1-7②（2026-09-25）：与 complete 对称，恢复也走唯一入口
                        ok, err = apply_stock_delta(
                            item.material, item.quantity or 0,
                            transaction_type='revert_requisition',
                            reference_type='requisition',
                            reference_id=requisition.id,
                            remark=f'撤销工单领料单 {requisition.req_no}',
                            warehouse=requisition.warehouse,
                            location=requisition.location,
                        )
                        if not ok:
                            db.session.rollback()
                            return api_error(err or '库存恢复失败')

            requisition.status = 'pending'
            for item in requisition.items:
                item.issued_quantity = 0.0
            if getattr(requisition, 'work_order_id', None):
                from services.work_order_sync import sync_work_order_execution_from_db
                sync_work_order_execution_from_db(requisition.work_order_id)
            try:
                stage_stock_document_snapshot(
                    requisition, deleting=False, operation='revert_requisition', checkpoint=audit_checkpoint,
                    reference_type='requisition', target_name=requisition.req_no, reason='撤销工单领料',
                )
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return api_error('撤销失败，请稍后重试')

            log_operation('撤销工单领料单', f'工单领料单：{requisition.req_no}', 'requisition', id)
            return jsonify({'status': 'success', 'msg': '工单领料单已撤销，库存已恢复'})
        except Exception as e:
            db.session.rollback()
            return api_error('撤销失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/<int:id>/delete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def delete_requisition(id):
        from app import (ProductionRequisition, ProductionRequisitionItem,
                         StockTransaction, _acquire_order_write_lock, api_error,
                         log_operation)
        from services.document_stock_audit import stage_stock_document_snapshot
        from sqlalchemy.orm import selectinload
        requisition = ProductionRequisition.query.get_or_404(id)
        # 仅允许删除草稿状态的单据，避免删除已生效单据导致库存丢失
        if requisition.status != 'pending':
            return jsonify({'status': 'error', 'msg': '只能删除草稿状态的工单领料单，已完成的请先反提交'}), 400
        try:
            # P1-BUGFIX: 重新锁定并校验草稿状态，防止并发完成后仍被物理删除
            # （TOCTOU：锁前 status=pending，锁后另一 worker 已 complete 扣库存，本 worker 删除会导致库存丢失）。
            locked, ok = _acquire_order_write_lock(
                ProductionRequisition, id, 'pending',
                selectinload(ProductionRequisition.items),
            )
            if not ok:
                return jsonify({'status': 'error', 'msg': '该工单领料单状态已变更；已完成单请先反提交后再删除'}), 409
            requisition = locked
            stage_stock_document_snapshot(requisition, deleting=True, reference_type='requisition',
                                          target_name=requisition.req_no)
            ProductionRequisitionItem.query.filter_by(requisition_id=id).delete()
            # BUG-2026-09-10-001：已撤销（反提交）的单据可物理删除；同步清理完成与
            # 撤销产生的库存流水，避免库存台账保留指向已删除工单领料单的悬挂引用
            # （与 delete_in_order 对齐）。
            StockTransaction.query.filter_by(
                reference_type='requisition', reference_id=requisition.id
            ).delete(synchronize_session=False)
            db.session.delete(requisition)
            db.session.commit()
            log_operation('删除工单领料单', f'工单领料单：{requisition.req_no}', 'requisition', id)
            return jsonify({'status': 'success'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"删除工单领料单失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/batch_delete', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def batch_delete_requisition():
        from app import (ProductionRequisition, ProductionRequisitionItem,
                         StockTransaction, _acquire_order_write_lock, api_error,
                         log_operation)
        from services.document_stock_audit import stage_stock_document_snapshot
        from sqlalchemy.orm import selectinload
        data = request.get_json(silent=True) or {}
        ids = data.get('ids') or request.form.getlist('ids')
        ids = [int(item_id) for item_id in ids if str(item_id).isdigit()]
        if not ids:
            return api_error('请选择要删除的工单领料单')
        blocked = [
            requisition.req_no for requisition in ProductionRequisition.query.filter(ProductionRequisition.id.in_(ids)).all()
            if requisition.status != 'pending'
        ]
        if blocked:
            return api_error('只能删除草稿工单领料单：' + '、'.join(blocked))
        deleted = []
        try:
            # P1-BUGFIX: 逐张加写锁再校验状态，防止并发完成后仍被物理删除。
            # 与 delete_requisition 对称：锁前批量预筛 + 锁后逐张二次校验。
            # 注意：_acquire_order_write_lock 内部会 rollback 再 BEGIN IMMEDIATE，
            # 因此每张单必须在循环内独立 commit，否则前一张的 delete 会被下一张的 rollback 撤销。
            for rid in ids:
                locked, ok = _acquire_order_write_lock(
                    ProductionRequisition, rid, 'pending',
                    selectinload(ProductionRequisition.items),
                )
                if not ok:
                    db.session.rollback()
                    return api_error(f'工单领料单 {rid} 状态已变更，请刷新后重试')
                requisition = locked
                stage_stock_document_snapshot(requisition, deleting=True, reference_type='requisition',
                                              target_name=requisition.req_no, reason='批量草稿删除')
                ProductionRequisitionItem.query.filter_by(requisition_id=rid).delete()
                # BUG-2026-09-10-001：同步清理该工单领料单完成/撤销产生的库存流水
                StockTransaction.query.filter_by(
                    reference_type='requisition', reference_id=requisition.id
                ).delete(synchronize_session=False)
                db.session.delete(requisition)
                req_no = requisition.req_no
                db.session.commit()
                deleted.append(req_no)
            for req_no in deleted:
                log_operation('批量删除工单领料单', f'工单领料单：{req_no}', 'requisition', None)
            return jsonify({'status': 'success'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"批量删除工单领料单失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500

    @app.route('/requisition/export')
    @login_required
    def export_requisition():
        from sqlalchemy.orm import joinedload, selectinload
        from app import (BOM, Material, ProductionRequisition,
                         ProductionRequisitionItem, _apply_status_date_filters,
                         _get_order_list_filters, _status_from_search_keyword,
                         _workbook_response)
        rows = []
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        allowed_sorts = {'req_no', 'date', 'production_order', 'purpose', 'status', 'created_at'}
        if sort_by not in allowed_sorts:
            sort_by = 'created_at'
        query = ProductionRequisition.query.options(
            joinedload(ProductionRequisition.bom),
            selectinload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
            selectinload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.unit),
        )
        query = _apply_status_date_filters(query, ProductionRequisition, status_filter, date_start, date_end)
        if search:
            search_like = f'%{search}%'
            status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
            conditions = [
                ProductionRequisition.req_no.like(search_like),
                ProductionRequisition.production_order.like(search_like),
                ProductionRequisition.purpose.like(search_like),
                ProductionRequisition.warehouse.like(search_like),
                ProductionRequisition.remark.like(search_like),
                BOM.bom_no.like(search_like),
                BOM.product_name.like(search_like),
                Material.code.like(search_like),
                Material.name.like(search_like),
                Material.spec.like(search_like),
            ]
            if status_from_search:
                conditions.append(ProductionRequisition.status == status_from_search)
            query = query.outerjoin(BOM, ProductionRequisition.bom_id == BOM.id).outerjoin(
                ProductionRequisitionItem, ProductionRequisitionItem.requisition_id == ProductionRequisition.id
            ).outerjoin(Material, ProductionRequisitionItem.material_id == Material.id).filter(db.or_(*conditions)).distinct()
        sort_col = getattr(ProductionRequisition, sort_by, ProductionRequisition.created_at)
        orders = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).all()
        for order in orders:
            if order.items:
                for item in order.items:
                    material = item.material
                    unit = item.unit or (material.unit if material and material.unit else None)
                    rows.append([
                        order.req_no,
                        order.date.strftime('%Y-%m-%d') if order.date else '',
                        order.warehouse or '',
                        order.production_order or '',
                        order.purpose or '',
                        order.bom.bom_no if order.bom else '',
                        material.code if material else '',
                        material.name if material else '',
                        material.spec if material else '',
                        unit.name if unit else '',
                        item.quantity or 0,
                        item.quantity if order.status == 'completed' else 0,
                        '草稿' if order.status == 'pending' else ('已完成' if order.status == 'completed' else (order.status or '')),
                        item.remark or order.remark or '',
                        order.picker or '',
                        order.location or '',
                    ])
            else:
                rows.append([order.req_no, order.date.strftime('%Y-%m-%d') if order.date else '', order.warehouse or '', order.production_order or '', order.purpose or '', order.bom.bom_no if order.bom else '', '', '', '', '', 0, 0, '草稿' if order.status == 'pending' else ('已完成' if order.status == 'completed' else (order.status or '')), order.remark or '', order.picker or '', order.location or ''])
        return _workbook_response(
            'requisitions.xlsx',
            '工单领料',
            ['单据编号', '日期', '仓库', '工单', '用途', 'BOM编号', '物料编码', '物料名称', '规格', '单位', '数量', '已领数量', '状态', '备注', '领料人', '库位'],
            rows,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/requisition/import', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    def import_requisition():
        from flask_login import current_user
        from app import (BOM, ProductionRequisition,
                         ProductionRequisitionItem, _find_or_create_material,
                         _get_excel_cell, _get_excel_number, _import_result,
                         _order_no_from_row, _parse_excel_date,
                         _read_import_sheet, api_error, get_default_warehouse,
                         location_management_enabled, validate_inventory_warehouse,
                         validate_excel_extension,
                         validate_excel_size)
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的工单领料文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        # BUG-2026-10-20-001：显式仓库优先，缺省才带有效默认仓；只生成草稿。
        _default_wh = get_default_warehouse()
        aliases = {
            'order_no': ['单据编号', '工单领料单号', '订单编号'],
            'date': ['日期'],
            'warehouse': ['仓库', '仓库名称', '仓库编码'],
            'warehouse_id': ['仓库ID', 'warehouse_id'],
            'location': ['库位', '库位名称'],
            'production_order': ['工单', '生产令'],
            'picker': ['领料人'],
            'purpose': ['用途'],
            'bom_no': ['BOM编号', 'bom'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量'],
            'remark': ['备注'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            # 「仓库ID」不能被通用「仓库」子串匹配误当成名称列。
            warehouse_columns = [idx for idx, label in enumerate(header_row)
                                 if '仓库' in str(label) and 'id' not in str(label).lower()]
            col_map.pop('warehouse', None)
            if warehouse_columns:
                col_map['warehouse'] = warehouse_columns[0]
            required = {'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（物料编码、数量）。检测到的表头：{", ".join(header_row)}')
            orders_by_no = {}
            order_count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                material_code = _get_excel_cell(row, col_map, 'material_code')
                quantity = _get_excel_number(row, col_map, 'quantity')
                if not material_code or quantity <= 0:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：物料编码为空或数量不正确')
                    continue
                order_no = _order_no_from_row(row, col_map, 'order_no', 'REQ')
                order = orders_by_no.get(order_no)
                if not order and ProductionRequisition.query.filter_by(req_no=order_no).first():
                    skip += 1
                    skip_details.append(f'第{row_idx}行：工单领料单号 {order_no} 已存在')
                    continue
                raw_warehouse = _get_excel_cell(row, col_map, 'warehouse')
                raw_warehouse_id = _get_excel_cell(row, col_map, 'warehouse_id')
                if not raw_warehouse and not raw_warehouse_id:
                    raw_warehouse = order.warehouse if order else (_default_wh.name if _default_wh else '')
                warehouse, warehouse_error = validate_inventory_warehouse(raw_warehouse, raw_warehouse_id)
                location = _get_excel_cell(row, col_map, 'location') or (order.location if order else '')
                error = warehouse_error
                if not error and order and order.warehouse != warehouse.name:
                    error = f'同一工单领料单 {order_no} 的仓库必须一致'
                if not error and location_management_enabled() and not location:
                    error = '库位管理已启用，请填写库位'
                if not error and order and (order.location or '') != location:
                    error = f'同一工单领料单 {order_no} 的库位必须一致'
                if error:
                    db.session.rollback()
                    return api_error(f'第{row_idx}行：{error}，本次导入未保存')
                if not order:
                    bom_no = _get_excel_cell(row, col_map, 'bom_no')
                    bom = BOM.query.filter_by(bom_no=bom_no).first() if bom_no else None
                    order = ProductionRequisition(
                        req_no=order_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        production_order=_get_excel_cell(row, col_map, 'production_order'),
                        picker=_get_excel_cell(row, col_map, 'picker'),
                        purpose=_get_excel_cell(row, col_map, 'purpose'),
                        bom_id=bom.id if bom else None,
                        warehouse=warehouse.name,
                        location=location,
                        remark=_get_excel_cell(row, col_map, 'remark'),
                        status='pending',
                        operator_id=current_user.id,
                    )
                    db.session.add(order)
                    db.session.flush()
                    orders_by_no[order_no] = order
                    order_count += 1
                imported_unit = _get_excel_cell(row, col_map, 'unit').strip()
                material = _find_or_create_material(
                    material_code,
                    _get_excel_cell(row, col_map, 'material_name'),
                    _get_excel_cell(row, col_map, 'spec'),
                    imported_unit,
                    warnings=warnings,
                )
                if imported_unit and (not material.unit or imported_unit not in (material.unit.code, material.unit.name)):
                    expected = material.unit.name if material.unit else '未配置'
                    db.session.rollback()
                    return api_error(f'第{row_idx}行物料 {material_code} 的导入单位「{imported_unit}」与库存单位「{expected}」不一致，本次导入未保存')
                db.session.add(ProductionRequisitionItem(
                    requisition_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=material.unit_id,
                    remark=_get_excel_cell(row, col_map, 'remark'),
                ))
                item_count += 1
            db.session.commit()
            return _import_result('工单领料单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'工单领料导入失败: {e}')
            return api_error(f'工单领料导入失败，请稍后重试或联系管理员')

    @app.route('/requisition/<int:id>/export')
    @login_required
    def export_single_requisition(id):
        from openpyxl import Workbook
        import io
        from app import ProductionRequisition
        from utils import _sanitize_excel_cell
        order = ProductionRequisition.query.get_or_404(id)
        wb = Workbook()
        ws = wb.active
        ws.title = '工单领料单'
        ws.append(['单据编号', '日期', '仓库', '工单', '用途', '物料编码', '物料名称', '规格', '单位', '数量', '备注', '领料人', '库位'])
        if order.items:
            for item in order.items:
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.req_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.warehouse or '',
                    order.production_order or '',
                    order.purpose or '',
                    item.material.code if item.material else '',
                    item.material.name if item.material else '',
                    item.material.spec if item.material else '',
                    item.material.unit.name if item.material and item.material.unit else '',
                    item.quantity or 0,
                    item.remark or '',
                    order.picker or '',
                    order.location or '',
                ]])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name=f'requisition_{order.req_no}.xlsx', as_attachment=True)

    @app.route('/requisition/<int:id>/print')
    @login_required
    def print_single_requisition(id):
        from sqlalchemy.orm import joinedload
        from app import (Material, ProductionRequisition,
                         ProductionRequisitionItem)
        requisition = ProductionRequisition.query.options(
            joinedload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
            joinedload(ProductionRequisition.operator),
            joinedload(ProductionRequisition.bom)
        ).get_or_404(id)
        return render_template('requisition_print.html', requisition=requisition)

    @app.route('/requisition/<int:id>/create_return_draft', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def create_requisition_return_draft(id):
        """从已完成工单领料单生成「生产退料」其他入库草稿（零 DDL，需人工核对数量后完成入账）。"""
        from datetime import date as _date
        from flask_login import current_user
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import (InOrder, InOrderItem, Material, ProductionRequisition,
                         ProductionRequisitionItem, api_error, generate_order_no,
                         log_operation, round_to_2_decimals, validate_inventory_warehouse)
        from services.document_stock_audit import stage_order_audit

        try:
            body = request.get_json(silent=True) or {}
            req_payload = RequisitionReturnDraftRequest(**(body if isinstance(body, dict) else {}))
        except ValidationError as exc:
            return api_error(f'退料参数无效：{exc}')

        order = ProductionRequisition.query.options(
            joinedload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.material)
        ).get_or_404(id)
        if order.status != 'completed':
            return api_error('只有已完成的工单领料单才能生成生产退料入库草稿')
        if not order.items:
            return api_error('原工单领料单没有明细，无法生成退料草稿')

        warehouse, wh_err = validate_inventory_warehouse(order.warehouse or '')
        if wh_err or warehouse is None:
            return api_error(wh_err or '原领料单仓库无效或已停用，无法生成退料草稿')

        issued_by_mat = {}
        mat_obj_map = {}
        for item in order.items:
            qty = float(item.issued_quantity or item.quantity or 0)
            if qty <= 0 or not item.material_id:
                continue
            issued_by_mat[item.material_id] = round_to_2_decimals(issued_by_mat.get(item.material_id, 0.0) + qty)
            if item.material:
                mat_obj_map[item.material_id] = item.material
        if not issued_by_mat:
            return api_error('原工单领料单无可退物料数量')

        # AUD-017：扣除该领料单历史累计已生成退料量（含草稿与已完成），避免反复退料超发
        returned_total_by_mat = {}
        req_return_prefix = f'生产退料：原领料单 {order.req_no}'
        escaped_req_prefix = req_return_prefix.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        existing_req_returns = (
            InOrder.query
            .options(joinedload(InOrder.items))
            .filter(
                InOrder.business_type == '其他入库',
                InOrder.status.in_(('pending', 'completed')),
                db.or_(
                    InOrder.purpose == req_return_prefix,
                    InOrder.purpose.like(f'{escaped_req_prefix} /%', escape='\\'),
                    InOrder.purpose.like(f'{escaped_req_prefix} %', escape='\\'),
                ),
            )
            .all()
        )
        for ret_ord in existing_req_returns:
            for ritem in (ret_ord.items or ()):
                if not ritem.material_id:
                    continue
                returned_total_by_mat[ritem.material_id] = round_to_2_decimals(
                    returned_total_by_mat.get(ritem.material_id, 0.0) + float(ritem.quantity or 0)
                )
        returnable_by_mat = {
            mid: round_to_2_decimals(max(0.0, issued_qty - returned_total_by_mat.get(mid, 0.0)))
            for mid, issued_qty in issued_by_mat.items()
        }

        draft_lines = []
        if req_payload.items:
            requested_sum = {}
            for row in req_payload.items:
                if row.material_id not in issued_by_mat:
                    return api_error('退料明细包含不在原领料单中的物料')
                requested_sum[row.material_id] = round_to_2_decimals(
                    requested_sum.get(row.material_id, 0.0) + float(row.quantity)
                )
            for mid, qty in requested_sum.items():
                max_returnable = returnable_by_mat.get(mid, 0.0)
                if qty > max_returnable + 1e-6:
                    mat = mat_obj_map.get(mid) or db.session.get(Material, mid)
                    code = mat.code if mat else str(mid)
                    already = returned_total_by_mat.get(mid, 0.0)
                    return api_error(
                        f'物料 {code} 退料数量 {qty:.2f} 超过原领料数量/剩余可退数量 {max_returnable:.2f}（原领料 {issued_by_mat[mid]:.2f}，已退含草稿 {already:.2f}）'
                    )
                draft_lines.append((mid, qty))
        else:
            draft_lines = [
                (mid, rem)
                for mid, rem in returnable_by_mat.items()
                if rem > 1e-6
            ]
            if not draft_lines:
                return api_error('原工单领料单已全部生成退料单，无剩余可退数量')

        order_no = generate_order_no('OI')
        purpose_parts = [f'生产退料：原领料单 {order.req_no}']
        if (order.production_order or '').strip():
            purpose_parts.append(f'工单 {order.production_order.strip()}')
        purpose_text = ' / '.join(purpose_parts)[:200]
        remark_text = (req_payload.remark or '').strip() or f'来源工单领料单 {order.req_no}，请核对实退数量后完成入库'

        in_order = InOrder(
            order_no=order_no,
            date=_date.today(),
            business_type='其他入库',
            warehouse=warehouse.name,
            location=(order.location or '').strip(),
            source_work_order_id=order.work_order_id,
            work_order_in_kind='production_return' if order.work_order_id else None,
            purpose=purpose_text,
            remark=remark_text[:200],
            status='pending',
            operator_id=current_user.id,
            total_amount=0.0,
        )
        try:
            db.session.add(in_order)
            db.session.flush()
            total_amount = 0.0
            for mid, qty in draft_lines:
                mat = mat_obj_map.get(mid) or db.session.get(Material, mid)
                price = round_to_2_decimals(float(getattr(mat, 'price', 0) or 0))
                amount = round_to_2_decimals(qty * price)
                total_amount = round_to_2_decimals(total_amount + amount)
                db.session.add(InOrderItem(
                    in_order_id=in_order.id,
                    material_id=mid,
                    quantity=qty,
                    price=price,
                    amount=amount,
                    remark=f'生产退料（原领料单 {order.req_no}）',
                ))
            in_order.total_amount = total_amount
            stage_order_audit(
                'create_requisition_return_draft',
                in_order,
                new={'source_requisition_id': order.id, 'source_req_no': order.req_no, 'line_count': len(draft_lines)},
                reason=purpose_text,
            )
            payload = {
                'status': 'success',
                'msg': f'已生成生产退料入库草稿 {in_order.order_no}，请核对实退数量后人工完成入库',
                'id': in_order.id,
                'order_no': in_order.order_no,
                'redirect_url': f'/in_order/add?order_id={in_order.id}&type=other_in',
            }
            stage_document_response(payload)
            db.session.commit()
            log_operation('生成生产退料草稿', f'原领料单：{order.req_no} → 其他入库单：{in_order.order_no}', 'in_order', in_order.id)
            return jsonify(payload)
        except Exception as exc:
            db.session.rollback()
            app.logger.error(f'生成生产退料草稿失败: {exc}', exc_info=True)
            return jsonify({'status': 'error', 'msg': '生成生产退料草稿失败，请稍后重试'}), 500
