#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 调拨（transfer）域路由。
#
# 批量拆分模式：register_transfer_routes(app) 直接在 app 上注册路由，
# endpoint 名保持不变（transfer_list、save_transfer_table、complete_transfer 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（TransferOrder 模型、TransferOrderItem、
#   各辅助函数 _get_order_list_filters / _apply_status_date_filters / api_error /
#   _render_transfer_form / _workbook_response / validate_excel_extension 等）
#   在各路由函数内延迟导入（请求期才执行），避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_transfer_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import io
from datetime import date, datetime

from flask import flash, jsonify, redirect, render_template, request, url_for, send_file
from flask_login import login_required, current_user

from db import db
from services.import_validation import InactiveMaterialImportError
from services.web_document_idempotency import (web_document_idempotent,
                                                   web_document_command_idempotent, stage_document_response)
from utils import require_role
from utils import round_money_product


_TRANSFER_SORT_FIELDS = {'transfer_no', 'date', 'from_location', 'to_location', 'from_warehouse', 'to_warehouse', 'status', 'created_at'}


# no-test:reason=路由注册辅助函数，能力由 transfer_* 各路由测试覆盖
def register_transfer_routes(app):

    @app.route('/transfer')
    @login_required
    def transfer_list():
        from app import (Material, TransferOrder, TransferOrderItem, _apply_status_date_filters, _get_order_list_filters, _status_from_search_keyword, get_active_warehouses, get_default_warehouse, location_management_enabled)
        from sqlalchemy.orm import joinedload, selectinload
        from flask import render_template, request
        """库存调拨单列表"""
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        page = max(1, request.args.get('page', default=1, type=int))
        per_page = request.args.get('per_page', default=20, type=int)
        if per_page not in (20, 50, 100, 200):
            per_page = 20
        if sort_by not in _TRANSFER_SORT_FIELDS:
            sort_by = 'created_at'
        query = TransferOrder.query.options(
            joinedload(TransferOrder.operator),
            selectinload(TransferOrder.items).joinedload(TransferOrderItem.material)
        )
        query = _apply_status_date_filters(query, TransferOrder, status_filter, date_start, date_end)
        warehouse = (request.args.get('warehouse') or '').strip()
        if warehouse:
            query = query.filter(db.or_(TransferOrder.from_warehouse == warehouse,
                                        TransferOrder.to_warehouse == warehouse))
        if search:
            search_like = f'%{search}%'
            status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
            conditions = [
                TransferOrder.transfer_no.like(search_like),
                TransferOrder.from_warehouse.like(search_like),
                TransferOrder.to_warehouse.like(search_like),
                TransferOrder.from_location.like(search_like),
                TransferOrder.to_location.like(search_like),
                TransferOrder.remark.like(search_like),
                Material.code.like(search_like),
                Material.name.like(search_like),
                Material.spec.like(search_like),
            ]
            if status_from_search:
                conditions.append(TransferOrder.status == status_from_search)
            query = query.outerjoin(TransferOrderItem, TransferOrderItem.transfer_order_id == TransferOrder.id).outerjoin(
                Material, TransferOrderItem.material_id == Material.id
            ).filter(db.or_(*conditions)).distinct()
        sort_col = getattr(TransferOrder, sort_by, TransferOrder.created_at)
        pagination = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).paginate(page=page, per_page=per_page, error_out=False)
        transfers = pagination.items
        warehouses = get_active_warehouses()
        filters = {
            'warehouse': warehouse,
            'status': status_filter,
            'search': search,
            'date_start': date_start.strftime('%Y-%m-%d') if date_start else '',
            'date_end': date_end.strftime('%Y-%m-%d') if date_end else '',
        }
        return render_template('transfer.html', transfers=transfers, pagination=pagination, warehouses=warehouses, default_warehouse=get_default_warehouse(), filters=filters, sort_by=sort_by, sort_order=sort_order, per_page=per_page, location_management_enabled=location_management_enabled())

    @app.route('/transfer/add', methods=['GET'])
    @login_required
    @require_role('warehouse')
    def transfer_add_page():
        from app import (_render_transfer_form)
        return _render_transfer_form()

    @app.route('/transfer/<int:id>')
    @login_required
    def transfer_detail(id):
        from app import (Material, TransferOrder, TransferOrderItem, _render_transfer_form)
        from sqlalchemy.orm import joinedload, selectinload
        """库存调拨单详情"""
        transfer = TransferOrder.query.options(
            joinedload(TransferOrder.operator),
            selectinload(TransferOrder.items).joinedload(TransferOrderItem.material).joinedload(Material.unit),
            selectinload(TransferOrder.items).joinedload(TransferOrderItem.unit)
        ).get_or_404(id)
        return _render_transfer_form(transfer)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/save_table', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_idempotent
    def save_transfer_table():
        from app import (TransferOrder, TransferOrderItem, _clean_int, _material_from_payload, _parse_form_date, allow_negative_stock, api_error, generate_order_no, get_warehouse_stock_quantities, is_stock_sufficient, location_management_enabled, log_operation, normalize_stock_quantity, parse_float_value, round_to_2_decimals, validate_inventory_warehouse)
        from flask import jsonify, request
        data = request.get_json(silent=True) or {}
        order_id = _clean_int(data.get('order_id'))
        transfer_no = (data.get('order_no') or data.get('transfer_no') or '').strip()
        header = data.get('header') or {}
        items_data = data.get('items') or []
        from_location = (header.get('from_location') or '').strip()
        to_location = (header.get('to_location') or '').strip()
        # BUG-2026-08-02-013：仓库必填（AGENTS.md 规则）。
        # 优先读 from_warehouse/to_warehouse（新字段），未提供时回退 from_location/to_location
        # （历史兼容：旧前端把仓库名存到 from_location/to_location）。
        bins_required = location_management_enabled()
        from_warehouse = (header.get('from_warehouse', '' if bins_required else from_location) or '').strip()
        to_warehouse = (header.get('to_warehouse', '' if bins_required else to_location) or '').strip()

        # 未开启库位管理时，from_location/to_location 与仓库相同；
        # 开启库位管理时，from_location/to_location 作为库位字段（两端均须填写）。
        if not from_warehouse:
            return api_error('请选择调出仓库')
        if not to_warehouse:
            return api_error('请选择调入仓库')
        # INV-AUDIT-005：调出/调入仓库必须存在且 active（与销售出库对称）
        from_wh_obj, from_wh_err = validate_inventory_warehouse(from_warehouse)
        if from_wh_err:
            return api_error(from_wh_err)
        to_wh_obj, to_wh_err = validate_inventory_warehouse(to_warehouse)
        if to_wh_err:
            return api_error(to_wh_err)
        # 用解析后的规范化仓库名回写，避免大小写/编码差异
        from_warehouse = from_wh_obj.name
        to_warehouse = to_wh_obj.name
        # P1-BUGFIX: 开启库位管理时 from_location/to_location 必填（AGENTS.md 规则二）
        if bins_required:
            if not from_location:
                return api_error('库位管理已启用，请选择调出库位')
            if not to_location:
                return api_error('库位管理已启用，请选择调入库位')
        if from_warehouse == to_warehouse and (not bins_required or not from_location or from_location == to_location):
            return api_error('调出仓库和调入仓库不能相同')
        if not items_data:
            return api_error('请至少填写一条调拨明细')

        try:
            if order_id:
                transfer = db.session.get(TransferOrder, order_id)
                if not transfer:
                    return api_error('调拨单不存在，请刷新后重试')
                transfer_no = transfer.transfer_no
                if transfer.status != 'pending':
                    return api_error('只有草稿状态的调拨单可以修改')
                duplicate = TransferOrder.query.filter(TransferOrder.transfer_no == transfer_no, TransferOrder.id != order_id).first()
                if duplicate:
                    return api_error('调拨单号已存在')
            else:
                transfer_no = generate_order_no('TF')
                transfer = TransferOrder.query.filter_by(transfer_no=transfer_no).first()
                if transfer:
                    if transfer.status != 'pending':
                        return api_error('调拨单号已存在')
                    db.session.rollback()
                    return api_error('调拨单号已存在，不能覆盖原单据。请刷新新增页面后重试；编辑原单请从原单据打开。', 409)
                else:
                    transfer = TransferOrder(transfer_no=transfer_no, status='pending', operator_id=current_user.id)
                    db.session.add(transfer)

            transfer.transfer_no = transfer_no
            parsed_transfer_date = _parse_form_date(data.get('date'), transfer.date if order_id else date.today())
            if parsed_transfer_date and parsed_transfer_date > date.today():
                db.session.rollback()
                return api_error('调拨日期不能晚于今天')
            transfer.date = parsed_transfer_date
            transfer.from_warehouse = from_warehouse
            transfer.to_warehouse = to_warehouse
            # from_location/to_location 保留为库位字段；未开启库位管理时与仓库相同（历史兼容）
            transfer.from_location = from_location or from_warehouse
            transfer.to_location = to_location or to_warehouse
            transfer.remark = (header.get('remark') or '').strip()
            if not transfer.operator_id:
                transfer.operator_id = current_user.id
            db.session.flush()
            TransferOrderItem.query.filter_by(transfer_order_id=transfer.id).delete()

            stock_by_material = get_warehouse_stock_quantities(from_wh_obj)
            required_by_material = {}
            for item_data in items_data:
                material = _material_from_payload(item_data)
                if not material:
                    return api_error(f'物料不存在：{item_data.get("code") or ""}')
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, item_data.get('quantity'))
                except ValueError as error:
                    db.session.rollback()
                    return api_error(f'{material.code}：{error}')
                quantity = round_to_2_decimals(parse_float_value(item_data.get('quantity'), 0))
                if quantity <= 0:
                    return api_error(f'物料 {material.code} 的数量必须大于0')
                from_stock = stock_by_material.get(material.id, 0)
                current_stock = normalize_stock_quantity(from_stock)
                required = required_by_material.get(material.id, 0) + quantity
                if not allow_negative_stock() and not is_stock_sufficient(current_stock, required):
                    db.session.rollback()
                    return api_error(f'物料 {material.code} 库存不足，当前库存：{current_stock:.2f}')
                required_by_material[material.id] = required
                price = round_to_2_decimals(parse_float_value(item_data.get('price'), material.price or 0))
                db.session.add(TransferOrderItem(
                    transfer_order_id=transfer.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=_clean_int(item_data.get('unit_id')) or material.unit_id,
                    price=price,
                    amount=round_money_product(quantity, price),
                    remark=(item_data.get('remark') or '').strip() or None
                ))

            db.session.flush()
            response_payload = {'status': 'success', 'msg': '保存成功', 'id': transfer.id, 'order_no': transfer.transfer_no}
            if (request.get_json(silent=True) or {}).get('save_and_complete') is True:
                from services.web_document_idempotency import _post_saved_stock
                return _post_saved_stock(transfer, response_payload, 'complete_transfer')
            stage_document_response(response_payload, stock_family='transfer', stock_document=transfer)
            db.session.commit()
            log_operation('保存调拨单', f'调拨单：{transfer.transfer_no}', 'transfer', transfer.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'保存调拨单表格失败: {e}')
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/add', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_idempotent
    def add_transfer():
        from app import (TransferOrder, api_error, generate_order_no, location_management_enabled, log_operation, validate_inventory_warehouse)
        from flask import jsonify, request
        """新增库存调拨单"""
        try:
            from_location = (request.form.get('from_location') or '').strip()
            to_location = (request.form.get('to_location') or '').strip()
            remark = (request.form.get('remark') or '').strip()
            # BUG-2026-08-02-013：仓库必填（AGENTS.md 规则）。
            # 优先读 from_warehouse/to_warehouse（新字段），未提供时回退 from_location/to_location
            # （历史兼容：旧前端把仓库名存到 from_location/to_location）。
            bins_required = location_management_enabled()
            from_warehouse = (request.form.get('from_warehouse', '' if bins_required else from_location) or '').strip()
            to_warehouse = (request.form.get('to_warehouse', '' if bins_required else to_location) or '').strip()

            # 未开启库位管理时，from_location/to_location 与仓库相同；
            # 开启库位管理时，from_location/to_location 作为库位字段（两端均须填写）。
            if not from_warehouse:
                return api_error('请选择调出仓库')
            if not to_warehouse:
                return api_error('请选择调入仓库')
            # INV-AUDIT-005：调出/调入仓库必须存在且 active
            from_wh_obj, from_wh_err = validate_inventory_warehouse(from_warehouse)
            if from_wh_err:
                return api_error(from_wh_err)
            to_wh_obj, to_wh_err = validate_inventory_warehouse(to_warehouse)
            if to_wh_err:
                return api_error(to_wh_err)
            from_warehouse = from_wh_obj.name
            to_warehouse = to_wh_obj.name
            # P1-BUGFIX: 开启库位管理时 from_location/to_location 必填（AGENTS.md 规则二）
            if bins_required:
                if not from_location:
                    return api_error('库位管理已启用，请选择调出库位')
                if not to_location:
                    return api_error('库位管理已启用，请选择调入库位')
            if from_warehouse == to_warehouse and (not bins_required or not from_location or from_location == to_location):
                return api_error('调出仓库和调入仓库不能相同')

            transfer_no = generate_order_no('TF')
            transfer = TransferOrder(
                transfer_no=transfer_no,
                from_warehouse=from_warehouse,
                to_warehouse=to_warehouse,
                # from_location/to_location 保留为库位字段；未开启库位管理时与仓库相同（历史兼容）
                from_location=from_location or from_warehouse,
                to_location=to_location or to_warehouse,
                remark=remark,
                status='pending',
                operator_id=current_user.id
            )
            db.session.add(transfer)
            try:
                db.session.flush()
                stage_document_response({'status': 'success', 'msg': '调拨单创建成功', 'id': transfer.id})
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '创建失败，请稍后重试'}), 500
        
            log_operation('新增调拨单', f'调拨单：{transfer_no}', 'transfer', transfer.id)
            return jsonify({'status': 'success', 'msg': '调拨单创建成功', 'id': transfer.id})
        except Exception as e:
            db.session.rollback()
            return api_error('创建失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/item/add', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def add_transfer_item(id):
        from app import (Material, TransferOrder, TransferOrderItem, allow_negative_stock, api_error, get_warehouse_stock_quantities, is_stock_sufficient, normalize_stock_quantity, parse_float_value, round_to_2_decimals, validate_inventory_warehouse)
        from flask import jsonify, request
        """添加调拨明细"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('只有草稿状态的调拨单可以添加明细')
    
        try:
            material_code = (request.form.get('material_code') or '').strip()
            quantity = parse_float_value(request.form.get('quantity'), 0)
            price = round_to_2_decimals(parse_float_value(request.form.get('price'), 0))

            if not material_code:
                return api_error('请选择物料')
            if quantity <= 0:
                return api_error('数量必须大于0')
        
            material = Material.query.filter_by(code=material_code).first()
            if not material:
                return api_error(f'物料 {material_code} 不存在')
            from services.device_quantities import check_device_quantity
            try:
                check_device_quantity(material, request.form.get('quantity'))
            except ValueError as error:
                return api_error(str(error))

            # 检查库存是否充足
            warehouse, warehouse_error = validate_inventory_warehouse(
                transfer.from_warehouse or transfer.from_location)
            if warehouse_error:
                return api_error(warehouse_error)
            current_stock = get_warehouse_stock_quantities(warehouse).get(material.id, 0)
            required = quantity + sum(
                sibling.quantity or 0 for sibling in transfer.items
                if sibling.material_id == material.id)
            if not allow_negative_stock() and not is_stock_sufficient(current_stock, required):
                return api_error(f'物料 {material_code} 库存不足，当前库存：{current_stock:.2f}')
        
            item = TransferOrderItem(
                transfer_order_id=id,
                material_id=material.id,
                quantity=quantity,
                unit_id=material.unit_id,
                price=price,
                amount=round_money_product(quantity, price),
                remark=(request.form.get('remark') or '').strip() or None
            )
            db.session.add(item)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '添加失败，请稍后重试'}), 500
        
            return jsonify({'status': 'success', 'msg': '调拨明细添加成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('添加失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/item/<int:item_id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_transfer_item(id, item_id):
        from app import (TransferOrder, TransferOrderItem, api_error)
        from flask import jsonify
        """删除调拨明细"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('只有草稿状态的调拨单可以删除明细')
    
        item = TransferOrderItem.query.get_or_404(item_id)
        if item.transfer_order_id != id:
            return api_error('调拨明细不属于当前调拨单')
    
        try:
            db.session.delete(item)
            db.session.commit()
            return jsonify({'status': 'success', 'msg': '调拨明细删除成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/item/<int:item_id>/update', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def update_transfer_item(id, item_id):
        from app import (TransferOrder, TransferOrderItem, allow_negative_stock,
                         api_error, get_warehouse_stock_quantities,
                         is_stock_sufficient, parse_float_value,
                         round_to_2_decimals, validate_inventory_warehouse)
        from flask import jsonify, request
        """修改调拨明细"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('只有草稿状态的调拨单可以修改明细')

        item = TransferOrderItem.query.get_or_404(item_id)
        if item.transfer_order_id != id:
            return api_error('调拨明细不属于当前调拨单')

        try:
            from services.device_quantities import check_device_quantity
            try:
                check_device_quantity(item.material, request.form.get('quantity', item.quantity))
            except ValueError as error:
                return api_error(str(error))
            quantity = round_to_2_decimals(parse_float_value(request.form.get('quantity'), item.quantity))
            from app import price_dimension_enabled
            price = (round_to_2_decimals(parse_float_value(request.form.get('price'), item.price or 0))
                     if price_dimension_enabled() else item.price or 0)
            if quantity <= 0:
                return api_error('数量必须大于0')
            warehouse, warehouse_error = validate_inventory_warehouse(
                transfer.from_warehouse or transfer.from_location)
            if warehouse_error:
                return api_error(warehouse_error)
            available = get_warehouse_stock_quantities(warehouse).get(item.material_id, 0)
            required = quantity + sum(
                sibling.quantity or 0 for sibling in transfer.items
                if sibling.id != item.id and sibling.material_id == item.material_id)
            if not allow_negative_stock() and not is_stock_sufficient(available, required):
                return api_error(f'物料 {item.material.code} 在 {warehouse.name} 库存不足，当前库存：{available}，本单合计需求：{required}')

            item.quantity = quantity
            item.price = price
            item.amount = round_money_product(quantity, price)
            if 'remark' in request.form:
                item.remark = (request.form.get('remark') or '').strip() or None
            db.session.commit()
            return jsonify({'status': 'success', 'msg': '修改成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'调拨明细修改失败: {e}')
            return api_error('修改失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/batch_delete_items', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_delete_transfer_items(id):
        from app import (TransferOrder, TransferOrderItem, api_error)
        from flask import jsonify, request
        """批量删除调拨明细"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('只有草稿状态的调拨单可以删除明细')

        data = request.get_json(silent=True) or {}
        ids = data.get('ids') or request.form.getlist('ids[]') or request.form.getlist('ids')
        try:
            ids = [int(item_id) for item_id in ids]
        except (TypeError, ValueError):
            return api_error('请选择要删除的明细')

        if not ids:
            return api_error('请选择要删除的明细')

        try:
            TransferOrderItem.query.filter(
                TransferOrderItem.transfer_order_id == id,
                TransferOrderItem.id.in_(ids)
            ).delete(synchronize_session=False)
            db.session.commit()
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量删除调拨明细失败: {e}')
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/complete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def complete_transfer(id):
        # P1-7（2026-09-25）：库存写入改经 apply_transfer_pair 单点入口
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_transfer_pair, _check_recorded_transfer_completion
        from app import (TransferOrder, Warehouse, _acquire_order_write_lock, api_error, assert_warehouse_active, get_warehouse_stock_quantities, location_management_enabled, log_operation, normalize_stock_quantity)
        from sqlalchemy.orm import selectinload
        from flask import jsonify
        """完成调拨"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('当前调拨单状态不可完成')

        if not transfer.items:
            return api_error('调拨单没有明细，无法完成')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发重复扣库位库存
            locked, ok = _acquire_order_write_lock(TransferOrder, id, 'pending', selectinload(TransferOrder.items))
            if not ok:
                return api_error('该调拨单已提交，不能重复操作')
            transfer = locked
            from datetime import date as _today_date
            if transfer.date and transfer.date > _today_date.today():
                db.session.rollback()
                return api_error('调拨日期不能晚于今天')
            if not transfer.items:
                db.session.rollback()
                return api_error('调拨单没有明细，无法完成')
            # 使用本次过账写锁内的仓库状态，包含另一账号刚提交的停用。
            from_warehouse = (transfer.from_warehouse or '').strip()
            to_warehouse = (transfer.to_warehouse or '').strip()
            if not from_warehouse:
                db.session.rollback()
                return api_error('调拨单缺少调出仓库，无法完成')
            if not to_warehouse:
                db.session.rollback()
                return api_error('调拨单缺少调入仓库，无法完成')
            wh_ok, wh_err = assert_warehouse_active(from_warehouse, allow_empty=False)
            if not wh_ok:
                db.session.rollback()
                return api_error(f'调出{wh_err}')
            wh_ok, wh_err = assert_warehouse_active(to_warehouse, allow_empty=False)
            if not wh_ok:
                db.session.rollback()
                return api_error(f'调入{wh_err}')
            # AUD-027：同仓校验优先比对解析后的仓库 ID（避免名称/编码不同写法绕过同仓校验）
            from services.warehouse_identity import resolve_warehouse_text
            _from_wh_chk = resolve_warehouse_text(from_warehouse, strict=True)
            _to_wh_chk = resolve_warehouse_text(to_warehouse, strict=True)
            _same_wh = (
                (_from_wh_chk is not None and _to_wh_chk is not None and _from_wh_chk.id == _to_wh_chk.id)
                or from_warehouse == to_warehouse
            )
            if _same_wh and (
                    not location_management_enabled() or (transfer.from_location or '').strip() == (transfer.to_location or '').strip()):
                db.session.rollback()
                return api_error('调出和调入仓库、库位不能相同')
            history_ok, history_error = _check_recorded_transfer_completion(transfer)
            if not history_ok:
                db.session.rollback()
                return api_error(history_error)
            # BUG-2026-08-02-013：与入库/出库对齐，未开启库位管理时不写 LocationInventory。
            # 调拨不改变总库存：开启库位管理时在 from_location 原子扣减、to_location 累加；
            # 未开启时只记录双向流水（审计用），不动 LocationInventory。
            use_location = location_management_enabled()
            # P1-BUGFIX: 开启库位管理时 from_location/to_location 必填（AGENTS.md 规则二），
            # 防止存量草稿或绕过前端校验的请求把仓库名当作库位维度扣减。
            if use_location:
                if not (transfer.from_location or '').strip():
                    db.session.rollback()
                    return api_error('库位管理已启用，请选择调出库位')
                if not (transfer.to_location or '').strip():
                    db.session.rollback()
                    return api_error('库位管理已启用，请选择调入库位')
            else:
                # BUG-2026-08-16-008：关库位管理分支校验源仓库库存（依赖 BUG-006
                # 的仓库级口径 get_warehouse_stock_quantities），防止从 0 库存仓库
                # "空手套白狼"调出任意数量。找不到仓库主数据时跳过（无法聚合）。
                from_wh_obj = None
                if (transfer.from_warehouse or '').strip():
                    wh_key = transfer.from_warehouse.strip()
                    from services.warehouse_identity import resolve_warehouse_text
                    from_wh_obj = resolve_warehouse_text(wh_key, strict=True)
                if from_wh_obj:
                    src_stock = get_warehouse_stock_quantities(from_wh_obj)
                    required = {}
                    for item in transfer.items:
                        if not item.material_id:
                            continue
                        qty = normalize_stock_quantity(item.quantity or 0)
                        required[item.material_id] = required.get(item.material_id, 0) + qty
                        if qty > 0 and (src_stock.get(item.material_id, 0) + 1e-9) < required[item.material_id]:
                            mat_code = item.material.code if item.material else str(item.material_id)
                            available = src_stock.get(item.material_id, 0)
                            db.session.rollback()
                            return api_error(f'调出仓库 {transfer.from_warehouse} 库存不足：{mat_code}（需要 {required[item.material_id]}，可用 {available:.2f}）')
            audit_checkpoint = stock_document_audit_checkpoint(transfer, reference_type='transfer')
            for item in transfer.items:
                if not item.material_id:
                    continue
                # P1-7（2026-09-25）：调拨收敛到专用入口 apply_transfer_pair
                # — 写双向流水 + 库位账，①总账不动（物料没离开公司）。
                ok, err = apply_transfer_pair(
                    item.material, item.quantity or 0,
                    from_warehouse=transfer.from_warehouse,
                    to_warehouse=transfer.to_warehouse,
                    from_location=transfer.from_location,
                    to_location=transfer.to_location,
                    reference_id=transfer.id,
                    out_remark=f'调拨到 {transfer.to_location}',
                    in_remark=f'来自 {transfer.from_location}',
                )
                if not ok:
                    db.session.rollback()
                    return api_error(err)

            transfer.status = 'completed'
            stage_stock_document_snapshot(
                transfer, deleting=False, operation='complete_transfer', checkpoint=audit_checkpoint,
                reference_type='transfer', target_name=transfer.transfer_no, reason='完成调拨',
                warehouse=f'{transfer.from_warehouse} → {transfer.to_warehouse}',
            )
            db.session.commit()
            log_operation('完成调拨', f'调拨单：{transfer.transfer_no}', 'transfer', id)
            return jsonify({'status': 'success', 'msg': '调拨完成'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'调拨完成失败：{e}')
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/revert', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def revert_transfer(id):
        # P1-7（2026-09-25）：库存写入改经 apply_transfer_pair 单点入口
        from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
        from services.warehouse_stock_service import apply_transfer_pair, _reverse_recorded_transfer_stock
        from app import (TransferOrder, Warehouse, _acquire_order_write_lock, api_error, get_warehouse_stock_quantities, location_management_enabled, log_operation, normalize_stock_quantity, resolve_inventory_warehouse_id)
        from sqlalchemy.orm import selectinload
        from flask import jsonify
        """反提交调拨单"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'completed':
            return api_error('只有已完成的调拨单可以反提交')

        try:
            # 加写锁并重新读取状态，避免多 worker 并发反提交导致库位库存重复回退
            locked, ok = _acquire_order_write_lock(TransferOrder, id, 'completed', selectinload(TransferOrder.items))
            if not ok:
                return api_error('该调拨单已反提交，不能重复操作')
            transfer = locked
            audit_checkpoint = stock_document_audit_checkpoint(transfer, reference_type='transfer')
            recorded = _reverse_recorded_transfer_stock(transfer)
            if recorded is not None:
                if not recorded[0]:
                    db.session.rollback()
                    return api_error(recorded[1])
            else:
                # BUG-2026-08-02-013：与 complete_transfer 对称，未开启库位管理时不写 LocationInventory。
                use_location = location_management_enabled()
                if not use_location:
                    warehouse_id = resolve_inventory_warehouse_id(transfer.to_warehouse)
                    destination = db.session.get(Warehouse, warehouse_id) if warehouse_id else None
                    if not destination:
                        db.session.rollback()
                        return api_error('调入仓库不存在，无法反提交')
                    available = get_warehouse_stock_quantities(destination)
                    required = {}
                    for item in transfer.items:
                        if not item.material_id:
                            continue
                        required[item.material_id] = required.get(item.material_id, 0) + normalize_stock_quantity(item.quantity or 0)
                        if available.get(item.material_id, 0) + 1e-9 < required[item.material_id]:
                            db.session.rollback()
                            return api_error(f'调入仓库 {destination.name} 库存不足，无法反提交调拨单')
                for item in transfer.items:
                    if item.material:
                        # P1-7（2026-09-25）：反提交 = 把 from / to 对调再走同一个入口
                        # （out 落在原调入仓、in 落在原调出仓，库位账同步反向）。
                        ok, err = apply_transfer_pair(
                            item.material, item.quantity or 0,
                            from_warehouse=transfer.to_warehouse,
                            to_warehouse=transfer.from_warehouse,
                            from_location=transfer.to_location,
                            to_location=transfer.from_location,
                            reference_id=transfer.id,
                            out_remark=f'反提交调拨 {transfer.transfer_no}',
                            in_remark=f'反提交调拨 {transfer.transfer_no}',
                            out_transaction_type='revert_transfer_in',
                            in_transaction_type='revert_transfer_out',
                        )
                        if not ok:
                            db.session.rollback()
                            return api_error(err)

            transfer.status = 'pending'
            stage_stock_document_snapshot(
                transfer, deleting=False, operation='revert_transfer', checkpoint=audit_checkpoint,
                reference_type='transfer', target_name=transfer.transfer_no, reason='反提交调拨',
                warehouse=f'{transfer.from_warehouse} → {transfer.to_warehouse}',
            )
            db.session.commit()
            log_operation('反提交调拨', f'调拨单：{transfer.transfer_no}', 'transfer', id)
            return jsonify({'status': 'success', 'msg': '反提交成功'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'反提交调拨失败: {e}')
            return api_error('反提交失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/update', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def update_transfer(id):
        from app import (TransferOrder, api_error, log_operation)
        from flask import jsonify, request
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('只有草稿状态的调拨单可以修改')
        try:
            remark = (request.form.get('remark') or '').strip()
            transfer.remark = remark
            db.session.commit()
            log_operation('修改调拨单', f'调拨单：{transfer.transfer_no}', 'transfer', id)
            return jsonify({'status': 'success', 'msg': '修改成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('修改失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/copy', methods=['POST'])
    @require_role('warehouse')
    @login_required
    @web_document_command_idempotent
    def copy_transfer(id):
        from app import (TransferOrder, TransferOrderItem, api_error, generate_order_no, log_operation)
        from flask import jsonify
        transfer = TransferOrder.query.get_or_404(id)
        from app import validate_inventory_warehouse
        _, source_error = validate_inventory_warehouse(transfer.from_warehouse)
        _, target_error = validate_inventory_warehouse(transfer.to_warehouse)
        if source_error or target_error:
            return api_error(source_error or target_error, 400)
        try:
            transfer_no = generate_order_no('TF')
            # F2.11（审计 §8.2）：复制必须带上 from_warehouse/to_warehouse。
            # 原实现只复制库位、丢弃仓库，复制出的草稿缺仓库 → 完成时被
            # complete_transfer 拒绝（或历史版本下写出无仓库归属流水），单据不可用。
            new_transfer = TransferOrder(
                transfer_no=transfer_no,
                from_warehouse=transfer.from_warehouse,
                to_warehouse=transfer.to_warehouse,
                from_location=transfer.from_location,
                to_location=transfer.to_location,
                remark=transfer.remark,
                status='pending',
                operator_id=current_user.id
            )
            db.session.add(new_transfer)
            db.session.flush()
            for item in transfer.items:
                new_item = TransferOrderItem(
                    transfer_order_id=new_transfer.id,
                    material_id=item.material_id,
                    quantity=item.quantity,
                    unit_id=item.unit_id,
                    price=item.price or 0,
                    amount=item.amount or 0,
                    remark=item.remark
                )
                db.session.add(new_item)
            response_payload = {'status': 'success', 'msg': '复制成功'}
            stage_document_response(response_payload)
            db.session.commit()
            log_operation('复制调拨单', f'从 {transfer.transfer_no} 复制为 {new_transfer.transfer_no}', 'transfer', new_transfer.id)
            return jsonify(response_payload)
        except Exception as e:
            db.session.rollback()
            return api_error('复制失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_transfer(id):
        from services.draft_stock_guard import DraftStockConflict
        from app import (TransferOrder, TransferOrderItem, StockTransaction,
                         _acquire_order_write_lock, api_error, log_operation)
        from flask import jsonify
        from services.document_stock_audit import stage_stock_document_snapshot
        """删除调拨单"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('只有草稿状态的调拨单可以删除')

        try:
            # 重新锁定并校验草稿状态，防止并发完成后仍被物理删除。
            locked, ok = _acquire_order_write_lock(TransferOrder, id, 'pending')
            if not ok:
                return jsonify({'status': 'error', 'msg': '该调拨单状态已变更；已完成单请先反提交后再删除'}), 409
            transfer = locked

            stage_stock_document_snapshot(
                transfer, deleting=True, reference_type='transfer', target_name=transfer.transfer_no,
                warehouse=f'{transfer.from_warehouse} → {transfer.to_warehouse}',
                deleted_header={'transfer_no': transfer.transfer_no,
                                'from_warehouse': transfer.from_warehouse or '',
                                'to_warehouse': transfer.to_warehouse or ''},
            )
            # 删除明细
            TransferOrderItem.query.filter_by(transfer_order_id=id).delete()
            # BUG-2026-09-10-001：已反提交的单据可物理删除；同步清理完成与反提交
            # 产生的调拨流水（transfer_out/transfer_in 及反向），避免库存台账保留
            # 指向已删除调拨单的悬挂引用（与 delete_in_order 对齐）。
            StockTransaction.query.filter_by(
                reference_type='transfer', reference_id=transfer.id
            ).delete(synchronize_session=False)
            db.session.delete(transfer)
            db.session.commit()

            log_operation('删除调拨单', f'调拨单：{transfer.transfer_no}', 'transfer', id)
            return jsonify({'status': 'success', 'msg': '删除成功'})
        except DraftStockConflict as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 409
        except Exception as e:
            db.session.rollback()
            return api_error('删除失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/batch_delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_delete_transfer():
        from services.draft_stock_guard import DraftStockConflict
        from app import (TransferOrder, TransferOrderItem, StockTransaction,
                         _acquire_order_write_lock, api_error, log_operation)
        from flask import jsonify, request
        from services.document_stock_audit import stage_stock_document_snapshot
        """批量删除草稿调拨单"""
        ids = request.form.getlist('ids[]') or request.form.getlist('ids')
        data = request.get_json(silent=True) or {}
        if not ids and data.get('ids'):
            ids = data.get('ids')
        try:
            ids = [int(item_id) for item_id in ids]
        except (TypeError, ValueError):
            return api_error('请选择要删除的记录')

        if not ids:
            return api_error('请选择要删除的记录')

        transfers = TransferOrder.query.filter(TransferOrder.id.in_(ids)).all()
        blocked = [transfer.transfer_no for transfer in transfers if transfer.status != 'pending']
        if blocked:
            return api_error('只能删除草稿调拨单：' + '、'.join(blocked))

        deleted_count = 0
        skipped = []
        # 逐条加写锁并独立提交，单点失败仅回滚自身，不影响其余单据。
        for transfer_id in ids:
            transfer_no = None
            try:
                locked, ok = _acquire_order_write_lock(TransferOrder, transfer_id, 'pending')
                if not ok or locked is None:
                    existing = TransferOrder.query.get(transfer_id)
                    transfer_no = existing.transfer_no if existing else f'ID:{transfer_id}'
                    skipped.append(f'{transfer_no}(状态已变更)')
                    db.session.rollback()
                    continue
                transfer = locked
                transfer_no = transfer.transfer_no
                stage_stock_document_snapshot(
                    transfer, deleting=True, reference_type='transfer', target_name=transfer_no,
                    warehouse=f'{transfer.from_warehouse} → {transfer.to_warehouse}',
                    reason='批量草稿删除',
                    deleted_header={'transfer_no': transfer_no,
                                    'from_warehouse': transfer.from_warehouse or '',
                                    'to_warehouse': transfer.to_warehouse or ''},
                )
                TransferOrderItem.query.filter_by(transfer_order_id=transfer_id).delete()
                # BUG-2026-09-10-001：同步清理该调拨单完成/反提交产生的库存流水
                StockTransaction.query.filter_by(
                    reference_type='transfer', reference_id=transfer.id
                ).delete(synchronize_session=False)
                db.session.delete(transfer)
                db.session.commit()
                deleted_count += 1
            except DraftStockConflict as exc:
                db.session.rollback()
                skipped.append(f'{transfer_no or f"ID:{transfer_id}"}({exc})')
            except Exception:
                db.session.rollback()
                skipped.append(f'{transfer_no or f"ID:{transfer_id}"}(错误)')
                app.logger.exception('批量删除调拨单失败: ID=%s', transfer_id)

        msg = f'批量删除完成，共删除 {deleted_count} 张调拨单'
        if skipped:
            msg += f'，跳过 {len(skipped)} 张：{", ".join(skipped[:10])}'
        log_operation('批量删除调拨单', f'共删除 {deleted_count} 张调拨单', 'transfer')
        return jsonify({'status': 'success', 'msg': msg, 'deleted': deleted_count, 'skipped': skipped})

    @app.route('/transfer/export')
    @login_required
    def export_transfer():
        from app import (Material, TransferOrder, TransferOrderItem, _apply_status_date_filters, _get_order_list_filters, _status_from_search_keyword, _workbook_response, price_dimension_enabled)
        from sqlalchemy.orm import selectinload
        show_price = price_dimension_enabled()
        rows = []
        status_filter, search, date_start, date_end, sort_by, sort_order = _get_order_list_filters(('pending', 'completed'))
        if sort_by not in _TRANSFER_SORT_FIELDS:
            sort_by = 'created_at'
        query = TransferOrder.query.options(
            selectinload(TransferOrder.items).joinedload(TransferOrderItem.material).joinedload(Material.unit),
            selectinload(TransferOrder.items).joinedload(TransferOrderItem.unit),
        )
        query = _apply_status_date_filters(query, TransferOrder, status_filter, date_start, date_end)
        warehouse = (request.args.get('warehouse') or '').strip()
        if warehouse:
            query = query.filter(db.or_(TransferOrder.from_warehouse == warehouse,
                                        TransferOrder.to_warehouse == warehouse))
        if search:
            search_like = f'%{search}%'
            status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
            conditions = [
                TransferOrder.transfer_no.like(search_like),
                TransferOrder.from_warehouse.like(search_like),
                TransferOrder.to_warehouse.like(search_like),
                TransferOrder.from_location.like(search_like),
                TransferOrder.to_location.like(search_like),
                TransferOrder.remark.like(search_like),
                Material.code.like(search_like),
                Material.name.like(search_like),
                Material.spec.like(search_like),
            ]
            if status_from_search:
                conditions.append(TransferOrder.status == status_from_search)
            query = query.outerjoin(TransferOrderItem, TransferOrderItem.transfer_order_id == TransferOrder.id).outerjoin(
                Material, TransferOrderItem.material_id == Material.id
            ).filter(db.or_(*conditions)).distinct()
        sort_col = getattr(TransferOrder, sort_by, TransferOrder.created_at)
        orders = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()).all()
        for order in orders:
            if order.items:
                for item in order.items:
                    material = item.material
                    unit = item.unit or (material.unit if material and material.unit else None)
                    rows.append([
                        order.transfer_no,
                        order.date.strftime('%Y-%m-%d') if order.date else '',
                        order.from_warehouse or '',
                        order.to_warehouse or '',
                        material.code if material else '',
                        material.name if material else '',
                        material.spec if material else '',
                        unit.name if unit else '',
                        item.quantity or 0,
                        (item.price or 0) if show_price else '',
                        (item.amount or 0) if show_price else '',
                        '草稿' if order.status == 'pending' else ('已完成' if order.status == 'completed' else (order.status or '')),
                        order.remark or '', order.from_location or '', order.to_location or '',
                    ])
            else:
                rows.append([order.transfer_no, order.date.strftime('%Y-%m-%d') if order.date else '', order.from_warehouse or '', order.to_warehouse or '', '', '', '', '', 0, 0 if show_price else '', 0 if show_price else '', '草稿' if order.status == 'pending' else ('已完成' if order.status == 'completed' else (order.status or '')), order.remark or '', order.from_location or '', order.to_location or ''])
        return _workbook_response(
            'transfer_orders.xlsx',
            '库存调拨',
            ['单据编号', '日期', '调出仓库', '调入仓库', '物料编码', '物料名称', '规格', '单位', '数量', *(['单价', '金额'] if show_price else []), '状态', '备注', '调出库位', '调入库位'],
            rows if show_price else [row[:9] + row[11:] for row in rows],
        )

    @app.route('/export/template/transfer')
    @login_required
    def export_transfer_template():
        from app import (_workbook_response)
        return _workbook_response(
            'transfer_template.xlsx',
            '库存调拨导入模板',
            ['单据编号', '日期', '调出仓库', '调入仓库', '物料编码', '物料名称', '规格', '单位', '数量', '单价', '备注', '调出库位', '调入库位'],
            [['TF24010001', '2024-01-01', '材料仓', '成品仓', 'MAT001', '示例物料', '规格A', '个', 10, 0, '', '', '']],
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def import_transfer():
        from app import (TransferOrder, TransferOrderItem, _find_or_create_material,
                         _get_excel_cell, _get_excel_number, _import_result,
                         _order_no_from_row, _parse_excel_date, _read_import_sheet,
                         api_error, location_management_enabled, round_to_2_decimals,
                         validate_excel_extension, validate_excel_size,
                         validate_inventory_warehouse)
        from flask import request
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的库存调拨文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        aliases = {
            'order_no': ['单据编号', '调拨单号', '订单编号'],
            'date': ['日期'],
            'from_warehouse': ['调出仓库', '调出库', '源仓库', '调出仓库编码'],
            'to_warehouse': ['调入仓库', '调入库', '目标仓库', '调入仓库编码'],
            'from_location': ['调出库位', '源库位'],
            'to_location': ['调入库位', '目标库位'],
            'material_code': ['物料编码', '材料编码'],
            'material_name': ['物料名称', '材料名称'],
            'spec': ['规格'],
            'unit': ['单位'],
            'quantity': ['数量'],
            'price': ['单价', '价格'],
            'remark': ['备注'],
        }
        try:
            ws, col_map, header_row = _read_import_sheet(file, aliases)
            from services.device_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '调拨单')
            if problem:
                return jsonify(status='error', msg=problem), 400
            # Legacy "调出库/调入库" aliases must not capture reordered location columns.
            for key in ('from_warehouse', 'to_warehouse'):
                col_map.pop(key, None)
                for idx, label in enumerate(header_row):
                    if '库位' not in label and any(pattern in label for pattern in aliases[key]):
                        col_map[key] = idx
                        break
            required = {'from_warehouse', 'to_warehouse', 'material_code', 'quantity'}
            if not required.issubset(col_map):
                return api_error(f'Excel表头缺少必要列（调出仓库、调入仓库、物料编码、数量）。检测到的表头：{", ".join(header_row)}')
            row_places = {}
            order_places = {}
            warehouses = {}
            existing_orders = {}
            locations_required = location_management_enabled()
            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                if (not _get_excel_cell(row, col_map, 'material_code')
                        or _get_excel_number(row, col_map, 'quantity') <= 0):
                    continue
                explicit_no = _get_excel_cell(row, col_map, 'order_no')
                if explicit_no:
                    if explicit_no not in existing_orders:
                        existing_orders[explicit_no] = TransferOrder.query.filter_by(transfer_no=explicit_no).first() is not None
                    if existing_orders[explicit_no]:
                        continue
                names = []
                for key, label in [('from_warehouse', '调出'), ('to_warehouse', '调入')]:
                    raw = _get_excel_cell(row, col_map, key)
                    if raw not in warehouses:
                        warehouse, error = validate_inventory_warehouse(raw)
                        if error:
                            return api_error(f'第{row_idx}行：{label}{error}')
                        warehouses[raw] = warehouse.name
                    names.append(warehouses[raw])
                from_location = _get_excel_cell(row, col_map, 'from_location')
                to_location = _get_excel_cell(row, col_map, 'to_location')
                if locations_required and (not from_location or not to_location):
                    return api_error(f'第{row_idx}行：库位管理已开启，请填写调出库位和调入库位')
                if names[0] == names[1] and (not locations_required or not from_location or from_location == to_location):
                    return api_error(f'第{row_idx}行：调出和调入仓库、库位不能相同')
                place = (*names, from_location or names[0], to_location or names[1])
                if explicit_no and explicit_no in order_places and order_places[explicit_no] != place:
                    return api_error(f'第{row_idx}行：同一调拨单的调出、调入仓库和库位必须一致')
                if explicit_no:
                    order_places[explicit_no] = place
                row_places[row_idx] = place
            from services.import_headers import import_header_conflict
            headers_by_no = {}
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
                order_no = _order_no_from_row(row, col_map, 'order_no', 'TF')
                conflict = import_header_conflict(headers_by_no, order_no, row_idx, {
                    '日期': _get_excel_cell(row, col_map, 'date'),
                })
                if conflict:
                    db.session.rollback()
                    return api_error(conflict)
                order = orders_by_no.get(order_no)
                if not order:
                    if TransferOrder.query.filter_by(transfer_no=order_no).first():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：调拨单号 {order_no} 已存在')
                        continue
                    from_warehouse, to_warehouse, from_location, to_location = row_places[row_idx]
                    order = TransferOrder(
                        transfer_no=order_no,
                        date=_parse_excel_date(_get_excel_cell(row, col_map, 'date')),
                        from_warehouse=from_warehouse,
                        to_warehouse=to_warehouse,
                        from_location=from_location,
                        to_location=to_location,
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
                price = _get_excel_number(row, col_map, 'price', material.price or 0)
                db.session.add(TransferOrderItem(
                    transfer_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=material.unit_id,
                    price=price,
                    amount=round_money_product(quantity, price),
                    remark=(_get_excel_cell(row, col_map, 'remark') or '').strip() or None,
                ))
                item_count += 1
            db.session.commit()
            return _import_result('库存调拨单', order_count, item_count, skip, skip_details, notes=warnings)
        except InactiveMaterialImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'库存调拨导入失败: {e}')
            return api_error(f'库存调拨导入失败，请稍后重试或联系管理员')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/transfer/<int:id>/batch_add_items', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_add_transfer_items(id):
        from app import (Material, TransferOrder, TransferOrderItem, allow_negative_stock, api_error, get_warehouse_stock_quantities, is_stock_sufficient, parse_float_value, round_to_2_decimals, validate_inventory_warehouse)
        from flask import jsonify, request
        """批量粘贴添加调拨明细，格式：编码,数量,单价"""
        transfer = TransferOrder.query.get_or_404(id)
        if transfer.status != 'pending':
            return api_error('只有草稿状态的调拨单可以添加明细')

        data = request.get_json(silent=True) or {}
        content = (data.get('content') or request.form.get('content') or '').strip()
        if not content:
            return api_error('请输入物料信息')

        added = 0
        errors = []
        try:
            warehouse, warehouse_error = validate_inventory_warehouse(
                transfer.from_warehouse or transfer.from_location)
            if warehouse_error:
                return api_error(warehouse_error)
            stock_by_material = get_warehouse_stock_quantities(warehouse)
            required_by_material = {}
            for existing in transfer.items:
                required_by_material[existing.material_id] = (
                    required_by_material.get(existing.material_id, 0) + (existing.quantity or 0))
            for line_no, raw_line in enumerate(content.splitlines(), start=1):
                line = raw_line.strip()
                if not line:
                    continue
                parts = [part.strip() for part in line.replace('\t', ',').split(',')]
                material_code = parts[0] if parts else ''
                quantity = parse_float_value(parts[1] if len(parts) > 1 else None, 0)
                price = parse_float_value(parts[2] if len(parts) > 2 else None, 0)
                if not material_code or quantity <= 0:
                    errors.append(f'第 {line_no} 行格式不正确')
                    continue

                material = Material.query.filter_by(code=material_code).first()
                if not material:
                    errors.append(f'第 {line_no} 行物料不存在：{material_code}')
                    continue
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, parts[1])
                except ValueError as error:
                    errors.append(f'第 {line_no} 行 {material_code} {material.name} 数量 {parts[1]}：{error}')
                    continue
                required = required_by_material.get(material.id, 0) + quantity
                if not allow_negative_stock() and not is_stock_sufficient(stock_by_material.get(material.id, 0), required):
                    errors.append(f'第 {line_no} 行库存不足：{material_code}')
                    continue
                required_by_material[material.id] = required

                item = TransferOrderItem(
                    transfer_order_id=id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=material.unit_id,
                    price=round_to_2_decimals(price),
                    amount=round_money_product(quantity, price)
                )
                db.session.add(item)
                added += 1

            if added == 0:
                return api_error(errors[0] if errors else '未添加任何明细')
            db.session.commit()
            msg = f'成功添加 {added} 条'
            if errors:
                msg += '，部分行失败：' + '；'.join(errors[:3])
            return jsonify({'status': 'success', 'msg': msg})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'批量添加调拨明细失败: {e}')
            return api_error('添加失败，请稍后重试')

    @app.route('/transfer/<int:id>/export')
    @login_required
    def export_single_transfer(id):
        from app import (TransferOrder)
        from flask import send_file
        from openpyxl import Workbook
        from utils import _sanitize_excel_cell
        order = TransferOrder.query.get_or_404(id)
        wb = Workbook()
        ws = wb.active
        ws.title = '调拨单'
        ws.append(['单据编号', '日期', '调出仓库', '调入仓库', '物料编码', '物料名称', '规格', '单位', '数量', '备注', '调出库位', '调入库位'])
        if order.items:
            for item in order.items:
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.transfer_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    order.from_warehouse or '',
                    order.to_warehouse or '',
                    item.material.code if item.material else '',
                    item.material.name if item.material else '',
                    item.material.spec if item.material else '',
                    item.material.unit.name if item.material and item.material.unit else '',
                    item.quantity or 0,
                    order.remark or '', order.from_location or '', order.to_location or ''
                ]])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name=f'transfer_{order.transfer_no}.xlsx', as_attachment=True)

    @app.route('/transfer/<int:id>/print')
    @login_required
    def print_single_transfer(id):
        from app import (Material, TransferOrder, TransferOrderItem)
        from sqlalchemy.orm import joinedload
        from flask import render_template
        """调拨单打印页"""
        transfer = TransferOrder.query.options(
            joinedload(TransferOrder.items).joinedload(TransferOrderItem.material).joinedload(Material.unit),
            joinedload(TransferOrder.operator)
        ).get_or_404(id)
        return render_template('transfer_print.html', transfer=transfer)
