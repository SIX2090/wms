"""兼容旧终端的委外快速发料和收货。主程序仅注入尚未下沉到服务层的依赖。"""

from datetime import datetime

from flask import jsonify, request
from flask_login import current_user, login_required

from core.audit import log_operation
from core.responses import api_error
from core.settings import allow_negative_stock, location_management_enabled
from db import db
from models import (
    Material, SubcontractIssue, SubcontractIssueItem, SubcontractOrder, SubcontractReceive,
    SubcontractReceiveItem,
)
from services.device_quantities import check_device_quantity
from services.stock_primitives import (
    _acquire_order_write_lock, _material_stock_unattributed, assert_warehouse_active,
    get_warehouse_stock_quantities,
)
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent
from utils import (
    is_stock_sufficient, normalize_stock_quantity, parse_float_value, require_role,
    round_money_product, round_to_2_decimals,
)


def register_subcontract_quick_routes(app, *,
        generate_order_no, validate_inventory_warehouse,
):
    @app.route('/api/subcontract/quick_issue', methods=['POST'])
    @require_role('production')
    @login_required
    def api_subcontract_quick_issue():
        """Issue subcontract materials quickly.

    DEPRECATED（审计 §5.4）：新入口 /subcontract/<id>/issue 为正式实现，本端点保留
    仅为旧 APK/脚本兼容（模板与 Android 已零引用）。已补写锁 + 10 秒内相同明细的
    重放去重，避免网络重试导致重复发料；新代码不得再调用本端点。
    """
        if current_user.role not in ['admin', 'production']:
            return api_error('当前账号没有权限执行发料')

        from pydantic import ValidationError
        from request_input import json_object_body
        from services.route_inputs import QuickIssueInput
        try:
            data = QuickIssueInput.model_validate(json_object_body()).model_dump(exclude_unset=True)
        except (ValidationError, ValueError):
            return api_error('请求参数格式不正确', 400)
        order_id = data.get('order_id')
        items = data.get('items', [])

        if not order_id:
            return api_error('缺少委外单 ID')
        if not items:
            return api_error('请至少选择一条发料明细')

        order = db.session.get(SubcontractOrder, order_id)
        if not order:
            return api_error('委外单不存在，请刷新后重试')

        # BUG-2026-10-17-013-F02 / AUD-014：主单锁收窄为未完结态，所有错误出口显式 rollback，开启库位时强校验库位。
        locked, lock_ok = _acquire_order_write_lock(
            SubcontractOrder, order_id, ('pending', 'processing'))
        if not lock_ok or locked is None:
            db.session.rollback()
            return api_error('只有待发料或进行中的委外单允许快速发料，请刷新后重试')
        order = locked
        # P0-BUGFIX: 仓库必填，从父委外单继承（AGENTS.md 规则一）
        warehouse = getattr(order, 'warehouse', '') or ''
        if not warehouse:
            db.session.rollback()
            return api_error('委外单未指定仓库，请先编辑委外单补充仓库')

        # 旧 APK 兼容：location 为空时沿用 warehouse 作为库位键（与 revert 侧对齐，test_bug_2026_09_20_008）
        location = (data.get('location') or '').strip()

        # P0-1 / BUG-2026-08-16-009 同根因：发料预校验改仓库级口径，与扣减端
        # deduct_stock_atomic（BUG-2026-09-19-001）严格对齐——否则多仓库下
        # A 仓库存会掩护 B 仓发料：预校验按全局放行、扣减在 B 仓打负账面。
        wh_obj, wh_error = validate_inventory_warehouse(warehouse)
        if wh_error:
            db.session.rollback()
            return api_error(f'委外单仓库无效：{wh_error}')
        warehouse_stock = get_warehouse_stock_quantities(wh_obj)

        validated_items = []
        required_by_mat = {}
        for item in items:
            material_id = item.get('material_id')
            quantity = parse_float_value(item.get('quantity', 0), None)
            if not material_id:
                continue
            if quantity is None or quantity <= 0:
                db.session.rollback()
                return api_error('发料数量必须是大于 0 的有限数字')

            material = db.session.get(Material, material_id)
            if not material:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': f'物料 ID {material_id} 不存在，请刷新后重试'}), 404

            try:
                check_device_quantity(material, quantity)
            except ValueError as exc:
                db.session.rollback()
                return api_error(str(exc), 400)
            quantity = normalize_stock_quantity(quantity)
            if quantity <= 0:
                db.session.rollback()
                return api_error('扣减数量必须大于 0', 400)
            required_by_mat[material.id] = normalize_stock_quantity(required_by_mat.get(material.id, 0) + quantity)
            current_stock = normalize_stock_quantity(warehouse_stock.get(material.id, 0))
            if not is_stock_sufficient(current_stock, required_by_mat[material.id]) and _material_stock_unattributed(material.id):
                # stock-truth:reason=与 deduct_stock_atomic BUG-2026-09-19-001 同一兜底：库存全部未归属仓库的历史遗留流水时回退全局总账
                current_stock = normalize_stock_quantity(material.stock or 0)
            if not allow_negative_stock() and not is_stock_sufficient(current_stock, required_by_mat[material.id]):
                db.session.rollback()
                return jsonify({
                    'status': 'error',
                    'msg': f'物料 {material.code} 在仓库 {wh_obj.name} 库存不足，当前库存 {current_stock:.2f}，累计发料数量 {required_by_mat[material.id]:.2f}'
                }), 400

            validated_items.append((material, quantity))

        if not validated_items:
            db.session.rollback()
            return api_error('发料明细无效，请检查数量后重试')

        signature = tuple(sorted((material.id, round(quantity, 4)) for material, quantity in validated_items))
        now = datetime.now()
        recent_issues = (SubcontractIssue.query
                         .filter_by(subcontract_order_id=order_id, warehouse=warehouse, status='completed')
                         .order_by(SubcontractIssue.id.desc()).limit(5).all())
        for existing_issue in recent_issues:
            if not existing_issue.created_at or (now - existing_issue.created_at).total_seconds() > 10:
                continue
            rows = SubcontractIssueItem.query.filter_by(issue_id=existing_issue.id).all()
            row_signature = tuple(sorted((row.material_id, round(row.quantity or 0, 4)) for row in rows))
            if row_signature == signature:
                db.session.rollback()
                return jsonify({'status': 'success',
                                'msg': '重复提交已忽略，返回已创建的发料单',
                                'issue_id': existing_issue.id,
                                'issue_no': existing_issue.issue_no,
                                'replayed': True})

        # 创建发料单时显式设置 status='completed'，与 quick_issue_subcontract 对齐，
        # 否则 status 默认 'pending' 但库存已扣，会导致单据卡在 pending 无法后续完成
        issue_no = generate_order_no('SF')
        issue = SubcontractIssue(
            issue_no=issue_no,
            subcontract_order_id=order_id,
            supplier_id=order.supplier_id,
            warehouse=warehouse,
            location=location or None,
            status='completed',
            operator_id=current_user.id
        )
        db.session.add(issue)
        db.session.flush()

        from services.warehouse_stock_service import apply_stock_delta

        for material, quantity in validated_items:
            # 旧入口拒绝规范化后为零的发料数量，统一库存入口将零视为无变动。
            if quantity <= 0:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '扣减数量必须大于 0'}), 400

            issue_item = SubcontractIssueItem(
                issue_id=issue.id,
                material_id=material.id,
                quantity=quantity
            )
            db.session.add(issue_item)

            # 库位键沿用旧发料及反提交口径。
            ok, error_msg = apply_stock_delta(
                material, -quantity,
                transaction_type='subcontract_issue',
                reference_type='subcontract_issue',
                reference_id=issue.id, line=issue_item,
                warehouse=issue.warehouse,
                location=issue.location or issue.warehouse,
            )
            if not ok:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': error_msg or '库存扣减失败'}), 400

        # Update order status
        if order.status == 'pending':
            order.status = 'processing'

        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"委外发料失败: {e}")
            return jsonify({'status': 'error', 'msg': '发料失败，请稍后重试'}), 500
        log_operation('委外发料', f'委外发料单：{issue_no}', 'subcontract_issue', issue.id)
        return jsonify({'status': 'success', 'msg': '发料成功'})

    @app.route('/api/subcontract/quick_receive', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_command_idempotent
    def api_subcontract_quick_receive():
        """Receive subcontract finished goods quickly."""
        if current_user.role not in ['admin', 'production']:
            return api_error('当前账号没有权限执行收货')

        from pydantic import ValidationError
        from request_input import json_object_body
        from services.route_inputs import QuickReceiveInput
        try:
            data = QuickReceiveInput.model_validate(json_object_body()).model_dump(exclude_unset=True)
        except (ValidationError, ValueError):
            return api_error('请求参数格式不正确', 400)
        order_id = data.get('order_id')
        material_id = data.get('material_id')
        raw_qty_in = data.get('quantity')
        raw_scrap_in = data.get('scrap_qty', data.get('scrap_quantity', 0))
        raw_price_in = data.get('price', 0)

        if not order_id:
            return api_error('缺少委外单 ID')
        if not material_id:
            return api_error('缺少成品物料 ID')
        raw_qty = parse_float_value(raw_qty_in, None)
        if raw_qty is None or raw_qty <= 0:
            return api_error('收货数量必须是大于 0 的有限数字')
        raw_scrap = 0.0 if raw_scrap_in in (None, '') else parse_float_value(raw_scrap_in, None)
        if raw_scrap is None or raw_scrap < 0:
            return api_error('报废数量不能为负数或非法数字')
        raw_price = 0.0 if raw_price_in in (None, '') else parse_float_value(raw_price_in, None)
        if raw_price is None or raw_price < 0:
            return api_error('加工费单价不能为负数或非法数字')

        quantity = normalize_stock_quantity(raw_qty)
        scrap_qty = normalize_stock_quantity(raw_scrap)
        if quantity <= 0:
            return api_error('收货数量必须大于 0')

        order = db.session.get(SubcontractOrder, order_id)
        if not order:
            return api_error('委外单不存在，请刷新后重试')

        order, lock_ok = _acquire_order_write_lock(
            SubcontractOrder, order_id, ('pending', 'processing'))
        if not lock_ok:
            return api_error('委外单状态已变化（已完结或已取消），请刷新后重试')
        # P0-BUGFIX: 仓库必填，从父委外单继承（AGENTS.md 规则一）
        warehouse = getattr(order, 'warehouse', '') or ''
        if not warehouse:
            db.session.rollback()
            return api_error('委外单未指定仓库，请先编辑委外单补充仓库')

        wh_ok, wh_error = assert_warehouse_active(warehouse, allow_empty=False)
        if not wh_ok:
            db.session.rollback()
            return api_error(wh_error)

        location = (data.get('location') or '').strip()
        if location_management_enabled() and not location:
            db.session.rollback()
            return api_error('已开启库位管理，请输入库位')

        # 编号与收货同事务；取得写锁后读取当前物料状态。
        receive_no = generate_order_no('SR')
        material = Material.query.filter_by(id=material_id).populate_existing().with_for_update().first()
        if not material or material.status == 'inactive':
            db.session.rollback()
            return api_error(f'物料 {material.code} 已停用，不能收货' if material else '成品物料不存在，请刷新后重试')
        try:
            check_device_quantity(material, raw_qty)
            check_device_quantity(material, raw_scrap)
        except ValueError as exc:
            db.session.rollback()
            return api_error(str(exc), 400)
        from services.subcontract_receipts import unlisted_receipt_error
        plan_error = unlisted_receipt_error(order, [material.id])
        if plan_error:
            db.session.rollback()
            return api_error(plan_error, 400)
        receive = SubcontractReceive(
            receive_no=receive_no,
            subcontract_order_id=order_id,
            supplier_id=order.supplier_id,
            warehouse=warehouse,
            location=location,
            status='completed',
            total_quantity=quantity,
            total_scrap=scrap_qty,
            operator_id=current_user.id
        )
        db.session.add(receive)
        db.session.flush()
        from services.document_stock_audit import stock_document_audit_checkpoint, stage_stock_document_snapshot
        audit_checkpoint = stock_document_audit_checkpoint(receive, created=True)

        price = round_to_2_decimals(raw_price)
        receive_item = SubcontractReceiveItem(
            receive_id=receive.id,
            material_id=material_id,
            quantity=quantity,
            scrap_quantity=scrap_qty,
            unit_id=material.unit_id,
            price=price,
            amount=round_money_product(quantity, price),
        )
        db.session.add(receive_item)

        # P2-3 收敛：三账（①总账 + ③流水 + ②库位账）经唯一入口写入。
        from services.warehouse_stock_service import apply_stock_delta
        ok, msg = apply_stock_delta(material, quantity,
                                    transaction_type='subcontract_receive',
                                    reference_type='subcontract_receive',
                                    reference_id=receive.id, line=receive_item,
                                    warehouse=receive.warehouse,
                                    location=location)
        if not ok:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': msg or '库存增加失败'}), 500

        from services.subcontract_receipts import refresh_subcontract_receipts
        payload = {'status': 'success', 'msg': '收货成功', 'receive_id': receive.id, 'receive_no': receive_no}
        try:
            refresh_subcontract_receipts(order.id)
            stage_stock_document_snapshot(
                receive, deleting=False, operation='complete_subcontract_receive', checkpoint=audit_checkpoint,
                target_name=receive.receive_no, reason='快速委外收货API',
            )
            stage_document_response(payload)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"委外收货失败: {e}")
            return jsonify({'status': 'error', 'msg': '收货失败，请稍后重试'}), 500
        log_operation('委外收货', f'委外收货单：{receive_no}', 'subcontract_receive', receive.id)
        return jsonify(payload)
