#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 库存预警（inventory_alert）域路由。
#
# 批量拆分模式：为避免 endpoint 前缀化导致大量 url_for 引用改动，
# 采用「register_inventory_alert_routes(app)」直接在 app 上注册路由，endpoint 名
# 保持不变（alert_list、batch_update_alert_thresholds），与 app.py 内原有 url_for
# 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils / sqlalchemy），不导入
#   app，避免循环导入。
# - app.py 内部定义（Material、MaterialCategory、Supplier、inventory_alert_enabled、
#   _material_alert_status_values、log_operation 等）在各路由函数内延迟导入（请求期
#   才执行），避免 app.py 模块加载期触发循环导入。
# - 日志统一使用 current_app.logger 替代 app.logger。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from datetime import datetime
import time

from flask import current_app, flash, json, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from services.inventory_replenishment import (
    create_purchase_request_from_alert,
    get_low_stock_digest_config,
    get_low_stock_digest_status,
    get_material_in_transit_quantities,
    run_low_stock_digest,
)
from services.web_document_idempotency import (
    stage_document_response,
    web_document_idempotent,
)
from utils import inventory_alert_status_label, require_role, round_to_2_decimals

_MANUAL_DIGEST_LAST_TS = 0.0


class _AlertCreatePurchaseRequestPayload(BaseModel):
    model_config = ConfigDict(extra='ignore')
    items: list[dict] = Field(default_factory=list)
    applicant: str | None = ''
    department: str | None = ''
    urgency: str | None = 'normal'
    expected_date: str | None = ''
    reason: str | None = ''
    warehouse_name: str | None = ''


class _AlertManualDigestPayload(BaseModel):
    model_config = ConfigDict(extra='ignore')
    force: bool = True


def _parse_alert_threshold_value(payload, key, label):
    value = payload.get(key)
    if isinstance(value, list):
        value = value[0] if value else None
    if value is None or str(value).strip() == '':
        return False, None, None
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return False, None, f'{label}必须是数字'
    if parsed < 0:
        return False, None, f'{label}不能小于 0'
    return True, round_to_2_decimals(parsed), None


def _parse_alert_material_ids(raw_ids):
    ids = []
    seen = set()
    for raw_id in raw_ids or []:
        try:
            material_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        if material_id <= 0 or material_id in seen:
            continue
        seen.add(material_id)
        ids.append(material_id)
    return ids


# no-test:reason=路由注册辅助函数，能力由 alert_* 各路由测试覆盖
def _warehouse_scoped_material_ids(warehouse, warehouse_quantities):
    """BUG-2026-10-05-004：仓库告警范围判定——该仓"业务物料" id 集合。

    判据（满足其一即为本仓业务物料，参与告警判定）：
      a. 库位账有该仓库存记录（含数量 0 的历史行——进过仓、当前为 0 属
         真缺货，必须告警）；
      b. 流水账按该仓聚合的净流水（Σ入-Σ出）> 0（进过货且有净持有记录）；
      c. 该仓存在正常出库流水（transaction_type='out'）——真用光（入 20
         出 20 净 0、无库位行）与误录冲回（仅 in + delete_in_item）账面
         长得一样，唯一区分信号是有无 out 流水；漏判会把真缺货静默屏蔽
         （004 v2 审计发现的漏报回归）。
    三者皆无 = 物料从未进过该仓 / 误录后已完全冲回（净额 0、无库位行、
    无正常出库），不属于该仓业务范围，不参与该仓告警（避免"专仓物料 +
    全局阈值"在其他仓库视图的误报，AGENTS.md R2 多仓边界）。
    warehouse_quantities 为 get_warehouse_stock_quantities(warehouse) 结果，
    非空说明库位账已有该仓记录；另查流水净额兜底关库位管理场景。
    """
    from app import StockTransaction, db  # noqa: F401  (db 延迟导入定式，func 已在模块顶部)

    if warehouse is None:
        return set(warehouse_quantities.keys())
    # 判据 b：流水净额（Σ入-Σ出）> 0 才算本仓业务物料。
    # 关库位管理时 warehouse_quantities 本身来自流水聚合，可能包含净额 0 的
    # "误录已冲回"行——必须走同样的净额判据过滤，不能直接采信其 keys()
    # （BUG-2026-10-05-004 S3：+20 -20 净 0 误入 scoped 导致误报）。
    net = (db.session.query(
               StockTransaction.material_id,
               func.coalesce(func.sum(StockTransaction.quantity), 0))
           .filter(StockTransaction.warehouse_id == warehouse.id)
           .group_by(StockTransaction.material_id).all())
    scoped = {material_id for material_id, total in net if (total or 0) > 0}
    # 判据 a：库位账行（数量 0 的历史行也算——进过仓、当前为 0 属真缺货）。
    # 兼容口径与 get_warehouse_stock_quantities 一致（INV-AUDIT-001/002）：
    # warehouse_id 命中，或历史行 warehouse_id IS NULL 且 location == 仓库名/编码。
    from app import LocationInventory
    _name = (warehouse.name or '').strip()
    _code = (warehouse.code or '').strip()
    _loc_clauses = [LocationInventory.warehouse_id == warehouse.id]
    if _name:
        _loc_clauses.append(db.and_(
            LocationInventory.warehouse_id.is_(None),
            LocationInventory.location == _name,
        ))
    if _code and _code != _name:
        _loc_clauses.append(db.and_(
            LocationInventory.warehouse_id.is_(None),
            LocationInventory.location == _code,
        ))
    li_ids = {row.material_id for row in db.session.query(LocationInventory.material_id)
              .filter(db.or_(*_loc_clauses)).distinct().all()}
    scoped |= li_ids
    # 判据 c：该仓存在正常出库流水（'out'）——真用光场景兜底（004 v2）。
    # 只有误录冲回（in + delete_in_item）净 0 才应排除；有真实 out 流水
    # 说明物料确实在这个仓被领用过，净 0 属"用光"而非"没来过"。
    out_ids = {row.material_id for row in db.session.query(StockTransaction.material_id)
               .filter(StockTransaction.warehouse_id == warehouse.id,
                       StockTransaction.transaction_type == 'out').distinct().all()}
    scoped |= out_ids
    return scoped


def register_inventory_alert_routes(app):
    @app.route('/alert')
    @login_required
    def alert_list():
        from app import (
            Material,
            MaterialCategory,
            Supplier,
            Warehouse,
            _alert_filter_warehouse,
            _material_alert_status_values,
            get_active_warehouses,
            get_warehouse_stock_quantities,
            inventory_alert_enabled,
        )
        if not inventory_alert_enabled():
            flash('库存预警/安全库存尚未启用，当前不显示库存不足预警。', 'info')
            return redirect(url_for('material_list'))

        search = (request.args.get('search') or '').strip()
        status_filter = (request.args.get('status') or '').strip()
        only_net_shortage = (request.args.get('only_net_shortage') or '').strip() in ('1', 'true', 'on')
        category_id = request.args.get('category_id', type=int) or 0
        supplier_id = request.args.get('supplier_id', type=int) or 0
        # BUG-2026-09-18-004：新增可选仓库维度，对齐手机端仓库级口径。
        # 默认 0 = 全部仓库（全局 Material.stock，保持原有总览行为）；选定仓库后
        # 按 get_warehouse_stock_quantities 仓库级库存判定，与手机端 /api/mobile/alert/list 一致。
        warehouse = _alert_filter_warehouse(request.args.get('warehouse_id'))
        warehouse_id = warehouse.id if warehouse else 0
        sort_by = request.args.get('sort', 'code')
        sort_order = request.args.get('order', 'asc')
        if status_filter not in ('low', 'danger', 'normal', 'disabled'):
            status_filter = ''
        # 排序键：注意 'safety_stock' 是 _material_alert_status_values() 算出的
        # **计算值**（max(reorder_point, min_stock)），不是数据库列——所以下面
        # 统一对 display_item 字典排序（而非对 Material 模型属性排序），两者键名一致。
        if sort_by not in {
            'code', 'name', 'spec', 'category', 'supplier', 'stock',
            'min_stock', 'safety_stock', 'in_transit_total', 'suggested_qty', 'status',
        }:
            sort_by = 'code'
        if sort_order not in ('asc', 'desc'):
            sort_order = 'asc'

        material_query = Material.query.options(
            joinedload(Material.category),
            joinedload(Material.supplier),
            joinedload(Material.unit),
        )
        if category_id:
            material_query = material_query.filter(Material.category_id == category_id)
        if supplier_id:
            material_query = material_query.filter(Material.supplier_id == supplier_id)
        materials = material_query.order_by(Material.code.asc(), Material.id.asc()).all()
        in_transit_map = get_material_in_transit_quantities([m.id for m in materials])

        # BUG-2026-09-18-004：选定仓库时按该仓仓库级库存判定；无效仓库 id 回退全局。
        warehouse_quantities = get_warehouse_stock_quantities(warehouse) if warehouse else None

        low_stock = []
        danger_stock = []
        normal_stock = []
        alert_materials = []

        # 分组关键词兼容历史叫法。精确的阈值描述只匹配物料行上的实际状态。
        # 正式叫法见 Material 模型 docstring 的「库存阈值命名约定」。
        status_terms = {
            'low': {'low', '最低', '低于最低库存', '低于最小库存', '库存不足', '不足'},
            'danger': {'danger', '安全', '低于安全库存', '预警'},
            'normal': {'normal', '正常', '库存正常'},
            'disabled': {'disabled', 'ignore', '忽略', '不预警', '无需预警', '未启用预警'},
        }
        search_status = ''
        exact_threshold = search.startswith(('低于', '等于')) and search[2:] in ('最低库存', '安全库存')
        if search and not exact_threshold:
            search_lower = search.lower()
            for key, terms in status_terms.items():
                if any(search_lower == term.lower() or search_lower in term.lower() or term.lower() in search_lower for term in terms):
                    search_status = key
                    break

        # BUG-2026-10-05-004：仓库视图先算"本仓业务物料"范围——从未进过该仓 /
        # 误录已冲回（库位无行且净流水<=0）的物料不参与该仓告警，避免专仓物料
        # 挂全局阈值在其他仓库视图误报（与手机端 /api/mobile/alert/list 同口径）。
        scoped_material_ids = (
            _warehouse_scoped_material_ids(warehouse, warehouse_quantities)
            if warehouse_quantities is not None else None)

        disabled_stock_count = 0
        net_shortage_count = 0
        for material in materials:
            if warehouse_quantities is not None:
                if scoped_material_ids is not None and material.id not in scoped_material_ids:
                    # 非本仓业务物料：跳过判定（不告警、也不计入任何状态分组）
                    continue
                # 仓库级判定：缺记录物料按 0 处理，不回退全局 Material.stock（A11/R2）。
                stock, min_stock, safety_stock, alert_status = _material_alert_status_values(
                    material, stock=warehouse_quantities.get(material.id, 0))
            else:
                # 全部仓库（全局）：保持原总览口径，由函数回退全局 Material.stock。
                stock, min_stock, safety_stock, alert_status = _material_alert_status_values(material)

            is_inactive = getattr(material, 'status', None) == 'inactive'
            transit = in_transit_map.get(material.id) or {}
            in_transit_po_qty = round_to_2_decimals(transit.get('po_qty', 0))
            pending_pr_qty = round_to_2_decimals(transit.get('pr_qty', 0))
            in_transit_total = round_to_2_decimals(in_transit_po_qty + pending_pr_qty)
            target_stock = round_to_2_decimals(max(safety_stock or 0, min_stock or 0))
            if is_inactive or target_stock <= 0:
                suggested_qty = 0.0
            else:
                raw_gap = target_stock - (stock or 0) - in_transit_total
                suggested_qty = round_to_2_decimals(raw_gap) if raw_gap > 0 else 0.0
            covered_by_in_transit = (
                alert_status in ('low', 'danger')
                and not is_inactive
                and suggested_qty <= 0
                and in_transit_total > 0
            )
            if alert_status in ('low', 'danger') and not is_inactive and suggested_qty > 0:
                net_shortage_count += 1

            display_item = {
                'id': material.id,
                'code': material.code,
                'name': material.name,
                'spec': material.spec,
                'category': material.category.name if material.category else '',
                'supplier_id': material.supplier_id,
                'supplier': material.supplier.name if material.supplier else '',
                'unit_name': material.unit.name if material.unit else '',
                'price': round_to_2_decimals(material.price or 0),
                'stock': stock,
                'min_stock': min_stock,
                'safety_stock': safety_stock,
                'target_stock': target_stock,
                'in_transit_po_qty': in_transit_po_qty,
                'pending_pr_qty': pending_pr_qty,
                'in_transit_total': in_transit_total,
                'suggested_qty': suggested_qty,
                'covered_by_in_transit': covered_by_in_transit,
                'is_inactive': is_inactive,
                'status': alert_status,
                'status_label': inventory_alert_status_label(alert_status, stock, min_stock, safety_stock),
            }

            if alert_status == 'low':
                low_stock.append(display_item)
            elif alert_status == 'danger':
                danger_stock.append(display_item)
            elif alert_status == 'normal':
                normal_stock.append(display_item)
            else:
                disabled_stock_count += 1

            include_item = alert_status in ('low', 'danger')
            if status_filter:
                include_item = alert_status == status_filter
            if only_net_shortage:
                include_item = include_item and (not is_inactive) and (suggested_qty > 0)
            if search:
                haystack = ' '.join([
                    str(material.code or ''),
                    str(material.name or ''),
                    str(material.spec or ''),
                    str(material.category.name if material.category else ''),
                    str(material.supplier.name if material.supplier else ''),
                    display_item['status_label'],
                    alert_status,
                ]).lower()
                include_item = include_item and (search.lower() in haystack or search_status == alert_status)
            if include_item:
                alert_materials.append(display_item)

        reverse = sort_order == 'desc'
        if sort_by == 'status':
            status_rank = {'low': 0, 'danger': 1, 'normal': 2, 'disabled': 3}
            alert_materials.sort(key=lambda item: (status_rank.get(item['status'], 9), item['code'] or ''), reverse=reverse)
        else:
            alert_materials.sort(key=lambda item: (item.get(sort_by) if item.get(sort_by) is not None else ''), reverse=reverse)

        # PC-P1-07：disabled_stock_count 已按仓库范围在循环内精确统计，不再把非本仓跳过物料混入未配置数
        filters = {'search': search, 'status': status_filter, 'category_id': category_id,
                   'supplier_id': supplier_id, 'warehouse_id': warehouse_id,
                   'only_net_shortage': only_net_shortage}
        categories = MaterialCategory.query.order_by(MaterialCategory.code.asc(), MaterialCategory.id.asc()).all()
        suppliers = Supplier.query.order_by(Supplier.code.asc(), Supplier.id.asc()).all()
        return render_template('alert.html',
                             alert_materials=alert_materials,
                             low_stock_count=len(low_stock),
                             danger_stock_count=len(danger_stock),
                             normal_stock_count=len(normal_stock),
                             disabled_stock_count=disabled_stock_count,
                             net_shortage_count=net_shortage_count,
                             digest_status=get_low_stock_digest_status(),
                             digest_config=get_low_stock_digest_config(),
                             categories=categories,
                             suppliers=suppliers,
                             warehouses=get_active_warehouses(),
                             current_warehouse=warehouse,
                             filters=filters,
                             sort_by=sort_by,
                             sort_order=sort_order)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/alert/batch_update_thresholds', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def batch_update_alert_thresholds():
        from app import Material, inventory_alert_enabled, log_operation
        if not inventory_alert_enabled():
            return jsonify({'status': 'error', 'msg': '库存预警/安全库存尚未启用'}), 400

        payload = request.get_json(silent=True) if request.is_json else request.form.to_dict(flat=False)
        payload = payload or {}
        action = payload.get('action')
        if isinstance(action, list):
            action = action[0] if action else ''
        action = (action or '').strip()
        raw_ids = payload.get('ids', [])
        if isinstance(raw_ids, str):
            try:
                raw_ids = json.loads(raw_ids)
            except (TypeError, ValueError, json.JSONDecodeError):
                raw_ids = [raw_ids]
        ids = _parse_alert_material_ids(raw_ids)
        if not ids:
            return jsonify({'status': 'error', 'msg': '请先选择要设置的物料'}), 400

        disable_alert = action == 'disable'
        if disable_alert:
            update_min = True
            update_safety = True
            min_stock = 0
            safety_stock = 0
        else:
            update_min, min_stock, min_error = _parse_alert_threshold_value(payload, 'min_stock', '最低库存')
            if min_error:
                return jsonify({'status': 'error', 'msg': min_error}), 400
            update_safety, safety_stock, safety_error = _parse_alert_threshold_value(payload, 'safety_stock', '安全库存')
            if safety_error:
                return jsonify({'status': 'error', 'msg': safety_error}), 400
            if not update_min and not update_safety:
                return jsonify({'status': 'error', 'msg': '最低库存和安全库存至少填写一项'}), 400
            if update_min and update_safety and safety_stock < min_stock:
                return jsonify({'status': 'error', 'msg': '安全库存不能低于最低库存'}), 400

        materials = Material.query.filter(Material.id.in_(ids)).order_by(Material.code.asc(), Material.id.asc()).all()
        if not materials:
            return jsonify({'status': 'error', 'msg': '选择的物料不存在'}), 404

        if update_safety and not update_min:
            max_min_stock = max((material.min_stock or 0) for material in materials)
            if safety_stock < max_min_stock:
                return jsonify({
                    'status': 'error',
                    'msg': f'安全库存不能低于已选物料中的最高最低库存（{round_to_2_decimals(max_min_stock)}）'
                }), 400

        updated_codes = []
        for material in materials:
            if update_min:
                material.min_stock = min_stock
                if not update_safety and (material.reorder_point or 0) < min_stock:
                    material.reorder_point = min_stock
            if update_safety:
                material.reorder_point = safety_stock
            updated_codes.append(material.code)

        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'批量更新库存预警值失败: {e}')
            return jsonify({'status': 'error', 'msg': '批量设置失败，请稍后重试'}), 500

        changes = []
        if disable_alert:
            changes.append('取消预警')
        else:
            if update_min:
                changes.append(f'最低库存={min_stock:g}')
            if update_safety:
                changes.append(f'安全库存={safety_stock:g}')
        log_operation(
            '批量取消库存预警' if disable_alert else '批量设置库存预警值',
            f'物料 {len(materials)} 个，{", ".join(changes)}',
            'material'
        )
        return jsonify({
            'status': 'success',
            'msg': f'已取消 {len(materials)} 个物料的库存预警' if disable_alert else f'已更新 {len(materials)} 个物料的预警值',
            'updated': len(materials),
            'codes': updated_codes[:20],
        })

    @app.route('/alert/create_purchase_request', methods=['POST'])
    @require_role('purchase')
    @login_required
    @web_document_idempotent
    def create_purchase_request_from_alert_route():
        from app import inventory_alert_enabled, log_operation

        if not inventory_alert_enabled():
            return jsonify({'status': 'error', 'msg': '库存预警/安全库存尚未启用'}), 400
        raw_payload = request.get_json(silent=True) or {}
        if not isinstance(raw_payload, dict):
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        try:
            body = _AlertCreatePurchaseRequestPayload.model_validate(raw_payload)
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400

        items = body.items
        applicant = ((body.applicant or '') or getattr(current_user, 'real_name', None)
                     or getattr(current_user, 'username', '') or '').strip()
        department = (body.department or '').strip()
        urgency = (body.urgency or 'normal').strip()
        expected_date = (body.expected_date or '').strip()
        reason = (body.reason or '').strip()
        warehouse_name = (body.warehouse_name or '').strip()
        try:
            order = create_purchase_request_from_alert(
                items_payload=items,
                operator_id=current_user.id,
                applicant=applicant,
                department=department,
                urgency=urgency,
                expected_date_raw=expected_date,
                reason=reason,
                warehouse_name=warehouse_name,
                commit=False,
            )
            response_payload = {
                'status': 'success',
                'msg': f'已生成待审批采购申请单 {order.request_no}（共 {len(items)} 项物料）',
                'id': order.id,
                'request_no': order.request_no,
                'item_count': len(items),
                'redirect_url': url_for('purchase_request_detail', id=order.id),
                'edit_url': url_for('purchase_request_edit_page', id=order.id),
            }
            stage_document_response(response_payload)
            db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': str(exc)}), 400
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error(f'库存预警一键转采购申请失败: {exc}', exc_info=True)
            return jsonify({'status': 'error', 'msg': '生成采购申请单失败，请稍后重试'}), 500

        log_operation(
            '库存预警一键转采购申请',
            f'生成待审采购申请单 {order.request_no}，共 {len(items)} 项物料',
            'purchase_request',
            order.id,
        )
        return jsonify(response_payload)

    @app.route('/alert/send_low_stock_digest', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def send_low_stock_digest_now():
        global _MANUAL_DIGEST_LAST_TS
        from app import inventory_alert_enabled, log_operation

        if not inventory_alert_enabled():
            return jsonify({'status': 'error', 'msg': '库存预警/安全库存尚未启用'}), 400
        raw_payload = request.get_json(silent=True) or {}
        if isinstance(raw_payload, dict):
            try:
                _AlertManualDigestPayload.model_validate(raw_payload)
            except ValidationError:
                return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        now_mono = time.monotonic()
        if not current_app.config.get('TESTING') and (now_mono - _MANUAL_DIGEST_LAST_TS) < 15.0:
            return jsonify({'status': 'error', 'msg': '操作过于频繁，请 15 秒后再试'}), 429
        _MANUAL_DIGEST_LAST_TS = now_mono

        try:
            result = run_low_stock_digest(force=True, trigger_source='manual')
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error(f'手动触发缺货汇总提醒失败: {exc}', exc_info=True)
            return jsonify({'status': 'error', 'msg': '发送缺货汇总提醒失败，请稍后重试'}), 500

        log_operation(
            '手动触发缺货汇总提醒',
            f'状态={result.get("status")}，缺口={result.get("shortage_count", 0)}，企微={result.get("wecom_status")}',
            'notification',
            result.get('notification_id') or 0,
        )
        return jsonify({
            'status': 'success',
            'msg': result.get('msg') or '已完成缺货检测与提醒',
            'data': result,
        })
