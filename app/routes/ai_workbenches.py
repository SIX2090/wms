"""仓库、采购和销售待办工作台。主程序仅注入尚未下沉到服务层的依赖。"""

from functools import partial

from flask import abort, jsonify, render_template, request
from flask_login import current_user, login_required

from utils import require_role, round_to_2_decimals


# AI_FIX_TASK: WMS-AI-THINK-001-FIX-REPORTS
def _checked_snapshot(builder, queries):
    """Keep the offline builders' optional callback contract, never publish failed reads as zeros."""
    failed = []

    def checked(key, callback):
        def load():
            try:
                result = callback()
                if key.endswith('_followup_list'):
                    valid = isinstance(result, list)
                else:
                    valid = (isinstance(result, tuple) and len(result) == 2 and
                             isinstance(result[0], int) and result[0] >= 0 and isinstance(result[1], list))
                if not valid:
                    raise ValueError('工作台结果格式错误')
                return result
            except Exception:
                failed.append(key)
                raise
        return load

    wrapped = {key: checked(key, fn) for key, fn in queries.items()}
    snapshot = builder(**wrapped, role=current_user.role, user_id=current_user.id)
    if failed:
        raise RuntimeError('工作台查询失败 ' + ', '.join(failed))
    return snapshot


def _section_page(builder, queries):
    """按当前工作台的白名单复用卡片查询，只加载指定队列。"""
    key = request.args.get('section', '')
    query_name = 'query_' + key
    if query_name not in queries:
        abort(404)
    page = request.args.get('page', 1, type=int)
    if not 1 <= page <= 1000000:
        abort(400)
    size = 20
    offset = (page - 1) * size
    load = queries[query_name]
    grouped = key.endswith('_followup_list')
    if grouped:
        # 客户、供应商必须先汇总排序再分页。
        groups = load()
        load = partial(list, groups[offset:offset + size])
    else:
        load = partial(load, offset=offset, limit=size)
    try:
        snapshot = _checked_snapshot(builder, {query_name: load})
    except RuntimeError:
        abort(503, description='工作台查询失败，请稍后重试。')
    section = next(section for section in snapshot.sections if section.key == key)
    total = len(groups) if grouped else section.count
    return render_template('ai_workbench_section.html', section=section, total=total,
                           page=page, pages=max(1, (total + size - 1) // size))


def register_ai_workbenches_routes(app, *,
        _ai_pf_query_delayed_arrival, _ai_pf_query_multi_order_candidates,
        _ai_pf_query_over_receive, _ai_pf_query_pending_arrival, _ai_pf_query_short_delivery,
        _ai_pf_query_supplier_followup_list, _ai_pf_query_unlinked_notices,
        _ai_sf_query_customer_followup_list, _ai_sf_query_customer_urgency,
        _ai_sf_query_merge_candidates, _ai_sf_query_overdue_shipment, _ai_sf_query_partial_stalled,
        _ai_sf_query_pending_shipment, _ai_sf_query_short_stock, _ai_ww_query_abnormal_stock,
        _ai_ww_query_documents_pending_confirmation, _ai_ww_query_failed_tasks,
        _ai_ww_query_inventory_check_pending, _ai_ww_query_today_inbound_pending,
        _ai_ww_query_today_outbound_pending, _ai_ww_query_unfinished_drafts,
        build_purchase_order_todo_summary,
):
    warehouse_queries = dict(
        query_today_inbound_pending=_ai_ww_query_today_inbound_pending,
        query_today_outbound_pending=_ai_ww_query_today_outbound_pending,
        query_inventory_check_pending=_ai_ww_query_inventory_check_pending,
        query_abnormal_stock=_ai_ww_query_abnormal_stock,
        query_documents_pending_confirmation=_ai_ww_query_documents_pending_confirmation,
        query_failed_tasks=_ai_ww_query_failed_tasks,
        query_unfinished_drafts=_ai_ww_query_unfinished_drafts,
    )

    @app.route('/ai/warehouse_workbench')
    @login_required
    @require_role('warehouse')
    def ai_warehouse_workbench_page():
        """AI-R10-F01 仓库 AI 工作台页面。"""
        if 'section' in request.args:
            from ai.legacy import business_access
            if not business_access():
                abort(403)
            from ai.ops.warehouse_workbench import build_warehouse_workbench
            return _section_page(build_warehouse_workbench, {name: fn for name, fn in warehouse_queries.items()
                                  if name in ('query_today_inbound_pending', 'query_today_outbound_pending',
                                              'query_inventory_check_pending')})
        return render_template('ai_warehouse_workbench.html')

    @app.route('/api/ai/warehouse_workbench')
    @login_required
    def api_ai_warehouse_workbench():
        """AI-R10 仓库角色工作台整合端点。

    整合今日待收/待出/待盘/异常库存/文档待确认/失败任务/未完成草稿到单一工作台视图。
    验收：数量与原业务列表一致；工作台只读或跳转对应流程，不直接提交或审核。
    """
        from ai.legacy import business_access
        if not business_access():
            return jsonify({'status': 'error', 'msg': '此 AI 功能未开放或无权限'}), 403
        if current_user.role not in ('admin', 'warehouse'):
            return jsonify({'status': 'error', 'msg': '无权限'}), 403
        try:
            from ai.ops.warehouse_workbench import (
                build_warehouse_workbench as _ww_build,
                validate_workbench_read_only as _ww_validate_ro,
            )
            snapshot = _checked_snapshot(_ww_build, warehouse_queries)
            is_valid, violations = _ww_validate_ro(snapshot)
            result = snapshot.to_dict()
            result['read_only_valid'] = is_valid
            if violations:
                result['read_only_violations'] = violations
            return jsonify({'status': 'success', 'workbench': result})
        except Exception as e:
            app.logger.error(f'仓库工作台构建失败: {e}')
            return jsonify({'status': 'error', 'msg': f'构建失败，请稍后重试或联系管理员'}), 500

    purchase_queries = dict(
        query_pending_arrival=_ai_pf_query_pending_arrival,
        query_delayed_arrival=_ai_pf_query_delayed_arrival,
        query_short_delivery=_ai_pf_query_short_delivery,
        query_over_receive=_ai_pf_query_over_receive,
        query_unlinked_notices=_ai_pf_query_unlinked_notices,
        query_multi_order_candidates=_ai_pf_query_multi_order_candidates,
        query_supplier_followup_list=_ai_pf_query_supplier_followup_list,
    )

    @app.route('/ai/purchase_workbench')
    @login_required
    @require_role('purchase', 'warehouse')
    def ai_purchase_workbench_page():
        """AI-R11-F01 采购到货 AI 工作台页面。"""
        if 'section' in request.args:
            from ai.legacy import business_access
            if not business_access('purchase_insights'):
                abort(403)
            from ai.ops.purchase_followup_workbench import build_purchase_followup_workbench
            return _section_page(build_purchase_followup_workbench, purchase_queries)
        return render_template('ai_purchase_workbench.html')

    @app.route('/api/ai/purchase_followup_workbench')
    @login_required
    def api_ai_purchase_followup_workbench():
        """AI-R11 采购到货跟进工作台整合端点。

    整合待到/延期/短交/超收/未关联通知/多订单候选/供应商跟进清单到单一工作台视图。
    验收：指标口径和时间范围明确；对外沟通和业务提交必须人工确认。
    """
        from ai.legacy import business_access
        if not business_access('purchase_insights'):
            return jsonify({'status': 'error', 'msg': '此 AI 功能未开放或无权限'}), 403
        if current_user.role not in ('admin', 'purchase', 'warehouse'):
            return jsonify({'status': 'error', 'msg': '无权限'}), 403
        try:
            from ai.ops.purchase_followup_workbench import (
                build_purchase_followup_workbench as _pf_build,
                validate_followup_read_only as _pf_validate_ro,
                validate_metric_scope_clear as _pf_validate_scope,
            )
            snapshot = _checked_snapshot(_pf_build, purchase_queries)
            ro_valid, ro_violations = _pf_validate_ro(snapshot)
            scope_valid, scope_violations = _pf_validate_scope(snapshot)
            result = snapshot.to_dict()
            po_summary = build_purchase_order_todo_summary()
            result['pending_receipt_qty'] = round_to_2_decimals(po_summary.get('pending_receipt_qty', 0))
            result['remaining_to_push_qty'] = round_to_2_decimals(po_summary.get('remaining_qty', 0))
            result['open_order_count'] = int(po_summary.get('open_count', 0) or 0)
            result['read_only_valid'] = ro_valid
            result['metric_scope_valid'] = scope_valid
            if ro_violations:
                result['read_only_violations'] = ro_violations
            if scope_violations:
                result['metric_scope_violations'] = scope_violations
            return jsonify({'status': 'success', 'workbench': result})
        except Exception as e:
            app.logger.error(f'采购跟进工作台构建失败: {e}')
            return jsonify({'status': 'error', 'msg': f'构建失败，请稍后重试或联系管理员'}), 500

    sales_queries = dict(
        query_pending_shipment=_ai_sf_query_pending_shipment,
        query_overdue_shipment=_ai_sf_query_overdue_shipment,
        query_partial_stalled=_ai_sf_query_partial_stalled,
        query_short_stock=_ai_sf_query_short_stock,
        query_customer_urgency=_ai_sf_query_customer_urgency,
        query_merge_candidates=_ai_sf_query_merge_candidates,
        query_customer_followup_list=_ai_sf_query_customer_followup_list,
    )

    @app.route('/ai/sales_workbench')
    @login_required
    @require_role('sales', 'warehouse')
    def ai_sales_workbench_page():
        """AI-SALES-F02 销售履约 AI 工作台页面。"""
        if 'section' in request.args:
            from ai.legacy import business_access
            if not business_access():
                abort(403)
            from ai.ops.sales_followup_workbench import build_sales_followup_workbench
            return _section_page(build_sales_followup_workbench, sales_queries)
        return render_template('ai_sales_workbench.html')

    @app.route('/api/ai/sales_followup_workbench')
    @login_required
    def api_ai_sales_followup_workbench():
        """AI-SALES-F02 销售履约跟进工作台整合端点。

    整合待发货/逾期/部分停滞/缺货/客户催发货话术/合并发货候选/客户跟进清单到单一工作台视图。
    验收：指标口径和时间范围明确；对外沟通和业务提交必须人工确认。
    """
        from ai.legacy import business_access
        if not business_access():
            return jsonify({'status': 'error', 'msg': '此 AI 功能未开放或无权限'}), 403
        if current_user.role not in ('admin', 'sales', 'warehouse'):
            return jsonify({'status': 'error', 'msg': '无权限'}), 403
        try:
            from ai.ops.sales_followup_workbench import (
                build_sales_followup_workbench as _sf_build,
                validate_followup_read_only as _sf_validate_ro,
                validate_metric_scope_clear as _sf_validate_scope,
            )
            snapshot = _checked_snapshot(_sf_build, sales_queries)
            ro_valid, ro_violations = _sf_validate_ro(snapshot)
            scope_valid, scope_violations = _sf_validate_scope(snapshot)
            result = snapshot.to_dict()
            result['read_only_valid'] = ro_valid
            result['metric_scope_valid'] = scope_valid
            if ro_violations:
                result['read_only_violations'] = ro_violations
            if scope_violations:
                result['metric_scope_violations'] = scope_violations
            return jsonify({'status': 'success', 'workbench': result})
        except Exception as e:
            app.logger.error(f'销售跟进工作台构建失败: {e}')
            return jsonify({'status': 'error', 'msg': f'构建失败，请稍后重试或联系管理员'}), 500
