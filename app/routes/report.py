#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 报表（report）域路由。
#
# 批量拆分模式：与销售（sales）域一致，采用「register_report_routes(app)」
# 直接在 app 上注册路由，endpoint 名保持不变（如 report、purchase_report、
# report_dashboard、report_dashboard_ai_insights、report_view、report_api_query、
# report_inout_print、report_inout_export、report_stock_print、
# report_print_not_implemented 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - app.py 内部定义（REPORT_DEFINITIONS / REPORT_TYPE_ORDER /
#   build_report_dashboard_context / _get_report_definition / _build_report_filters /
#   _build_report_payload / _build_report_excel_download / _ai_llm_configured /
#   _ai_call_llm_chat / api_error / get_active_warehouses / get_default_warehouse /
#   inventory_alert_enabled / _material_alert_status_values / Supplier / Material /
#   InOrder / OutOrder 等）在各路由函数内延迟导入（请求期才执行），
#   避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_report_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import io
import json
import os

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from db import db
from services.price_visibility import PricePurpose, can_expose_price
from utils import inventory_alert_status_label, require_role

_PURCHASE_ONLY_REPORTS = frozenset({
    'purchase_order_execution',
    'supplier_purchase_summary',
    'material_purchase_summary',
    'purchase_price_analysis',
    'purchase_in_detail',
})
_OUT_DETAIL_REPORTS = frozenset({
    'out_detail',
    'requisition_detail',
    'other_out_detail',
})
_PURCHASE_REPORT_ALLOWED_ROLES = frozenset({'admin', 'warehouse', 'finance', 'purchase'})
# 子批 2：新增对账/汇总报表的角色限定（采购对账与实际入库汇总沿用采购域角色；
# 客户对账限销售域；全口径出库限仓管/财务）。_deny_purchase_report_access 保持原样，
# 以免破坏其独立 A9 沙箱测试；新报表走并行的 _deny_restricted_report_access。
_RESTRICTED_REPORT_ROLES = {
    'supplier_reconciliation': _PURCHASE_REPORT_ALLOWED_ROLES,
    'actual_purchase_in_by_supplier': _PURCHASE_REPORT_ALLOWED_ROLES,
    'actual_purchase_in_by_material': _PURCHASE_REPORT_ALLOWED_ROLES,
    'customer_reconciliation': frozenset({'admin', 'warehouse', 'finance', 'sales'}),
    'all_outbound_detail': frozenset({'admin', 'warehouse', 'finance'}),
    'subcontract_fee_reconciliation': _PURCHASE_REPORT_ALLOWED_ROLES,
    'requisition_variance': frozenset({'admin', 'warehouse', 'finance', 'production'}),
    'inventory_aging': frozenset({'admin', 'warehouse', 'finance', 'purchase', 'production'}),
    'return_quality_analysis': frozenset({'admin', 'warehouse', 'finance', 'purchase', 'sales'}),
}
_NEW_STATEMENT_REPORTS = frozenset(_RESTRICTED_REPORT_ROLES)
# 报表中心卡片收口隐藏的次级视图（后端 URL 完整保留向后兼容，页内通过切换栏直达）
_REPORT_CENTER_CONSOLIDATED_HIDDEN = frozenset({
    'summary',
    'out_detail',
    'supplier_purchase_summary',
    'material_purchase_summary',
    'actual_purchase_in_by_material',
})


def _can_view_report(report_type):
    """报表中心卡片可见性：采购域报表与新增受限报表按角色过滤。"""
    allowed = _RESTRICTED_REPORT_ROLES.get(report_type)
    if allowed is None and report_type in _PURCHASE_ONLY_REPORTS:
        allowed = _PURCHASE_REPORT_ALLOWED_ROLES
    return allowed is None or getattr(current_user, 'role', None) in allowed


def _deny_restricted_report_access(report_type, *, as_json=False):
    """新增对账/出库汇总报表的 RBAC，共享 report_view/api/print 端点。"""
    allowed = _RESTRICTED_REPORT_ROLES.get(report_type)
    if allowed is None or getattr(current_user, 'role', None) in allowed:
        return None
    msg = '当前账号没有权限查看该报表'
    if as_json:
        return jsonify({'status': 'error', 'msg': msg}), 403
    flash(msg, 'danger')
    return redirect(url_for('index'))


def _deny_purchase_report_access(report_type, *, as_json=False):
    """Enforce purchase-report RBAC on shared report_view/api/print endpoints."""
    if report_type not in _PURCHASE_ONLY_REPORTS:
        return None
    if getattr(current_user, 'role', None) in _PURCHASE_REPORT_ALLOWED_ROLES:
        return None
    msg = '当前账号没有权限查看采购报表'
    if as_json:
        return jsonify({'status': 'error', 'msg': msg}), 403
    flash(msg, 'danger')
    return redirect(url_for('index'))


def _auto_register_report_template(app, report_type, title, template_path):
    """首次模板打印时把报表动态内置模板登记进模板中心（幂等）。

    仅在 target_code=report_<type> 没有任何模板记录时插入一条默认记录；
    任何失败仅记日志，不影响本次下载。
    """
    try:
        from doc_print_excel import report_target_code
        from app import ExcelPrintTemplate
        target_code = report_target_code(report_type)
        if ExcelPrintTemplate.query.filter_by(
                target_type='report', target_code=target_code).first():
            return
        static_prefix = os.path.join(app.static_folder, '')
        if not template_path.startswith(static_prefix):
            return
        rel = template_path[len(static_prefix):].replace(os.sep, '/')
        db.session.add(ExcelPrintTemplate(
            name=f'系统默认{title}模板', target_type='report',
            target_code=target_code, template_type='excel',
            excel_template_path=f'/static/{rel}', is_default=True))
        db.session.commit()
    except Exception as e:  # noqa: BLE001 登记失败不影响下载
        db.session.rollback()
        app.logger.error(f'报表模板自动登记失败({report_type}): {e}')


# no-test:reason=路由注册辅助函数，能力由 report_* 各路由测试覆盖
def register_report_routes(app):
    @app.route('/report')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report():
        from app import REPORT_DEFINITIONS, REPORT_TYPE_ORDER, get_default_warehouse
        report_cards = [
            {'report_type': report_type, **REPORT_DEFINITIONS[report_type]}
            for report_type in REPORT_TYPE_ORDER
            if report_type not in _REPORT_CENTER_CONSOLIDATED_HIDDEN and _can_view_report(report_type)
        ]
        # BUG-2026-09-07-009：卡片「导出」需要默认仓库上下文——
        # 显式带 warehouse_id 导出（与报表仓库必填规则一致），
        # 无默认仓库时前端禁用导出并提示，避免下载到一个 JSON 错误页。
        return render_template(
            'report.html',
            report_cards=report_cards,
            default_warehouse=get_default_warehouse(),
        )

    @app.route('/purchase_report')
    @require_role('warehouse', 'finance', 'purchase')
    @login_required
    def purchase_report():
        core_reports = [
            {
                'title': '采购订单执行明细表',
                'description': '按采购单和物料查看采购数量、已入库、已退货、未入库和逾期情况；页内可切换按供应商或按物料汇总。',
                'url': url_for('report_view', report_type='purchase_order_execution', **{'from': 'purchase_report'}),
                'icon': 'bi-bag-check',
            },
            {
                'title': '采购入库明细表',
                'description': '按采购入库单据和明细行查询到货数量、已退货、净入库、来源采购单号及供应商对账明细。',
                'url': url_for('report_view', report_type='purchase_in_detail', **{'from': 'purchase_report'}),
                'icon': 'bi-box-arrow-in-down',
            },
            {
                'title': '采购汇总表',
                'description': '已完成采购入库减采购退货（含无采购订单的手工直接入库），页内可切换按供应商或按物料汇总。',
                'url': url_for('report_view', report_type='actual_purchase_in_by_supplier', **{'from': 'purchase_report'}),
                'icon': 'bi-building-check',
            },
            {
                'title': '采购价格分析表',
                'description': '对比物料、供应商、均价、最低价、最高价和最近采购价。',
                'url': url_for('report_view', report_type='purchase_price_analysis', **{'from': 'purchase_report'}),
                'icon': 'bi-currency-yen',
            },
            {
                'title': '供应商往来对账单',
                'description': '按供应商、期间与仓库汇总采购入库与红字退货，输出本期应结净额，可打印盖章。',
                'url': url_for('report_view', report_type='supplier_reconciliation', **{'from': 'purchase_report'}),
                'icon': 'bi-journal-check',
            },
            {
                'title': '委外加工费对账单',
                'description': '按委外商、仓库与期间汇总已完成委外收货合格量、报废损耗与应付加工费。',
                'url': url_for('report_view', report_type='subcontract_fee_reconciliation', **{'from': 'purchase_report'}),
                'icon': 'bi-calculator',
            },
            {
                'title': '退货分析表',
                'description': '按期间与仓库分项统计采购退货与销售退货的数量、金额、退货率及退货原因分布。',
                'url': url_for('report_view', report_type='return_quality_analysis', **{'from': 'purchase_report'}),
                'icon': 'bi-arrow-counterclockwise',
            },
        ]
        related_entries = [
            {
                'title': '采购单执行跟踪',
                'description': '查看采购单下推、待入库、已入库和执行状态。',
                'url': url_for('purchase_order_list'),
                'icon': 'bi-bag-check',
            },
            {
                'title': '采购申请执行跟踪',
                'description': '查看采购申请转采购单后的执行进度。',
                'url': url_for('purchase_request_list'),
                'icon': 'bi-list-check',
            },
            {
                'title': '供应商档案',
                'description': '维护供应商资料，供采购单和采购统计使用。',
                'url': url_for('supplier_list'),
                'icon': 'bi-building',
            },
        ]
        # BUG-2026-09-07-010：缺失报表差距清单不再展示给最终用户
        # （产品路线图归开发台账跟踪，业务页面只呈现可用能力）
        return render_template(
            'purchase_report.html',
            core_reports=core_reports,
            related_entries=related_entries,
            available_reports=core_reports + related_entries,
        )

    @app.route('/report/dashboard')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_dashboard():
        from app import (ReportFilterError, build_report_dashboard_context, get_active_warehouses,
                         resolve_request_warehouse)
        warehouses = get_active_warehouses()
        warehouse, error = resolve_request_warehouse(request.args)
        stats = chart_data = None
        if warehouse:
            try:
                stats, chart_data = build_report_dashboard_context(warehouse)
            except ReportFilterError as exc:
                error = str(exc)
        return render_template(
            'report_dashboard.html', stats=stats, chart_data=chart_data,
            warehouses=warehouses, warehouse_error=error,
            selected_warehouse_id=warehouse.id if warehouse else None,
        )

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/report/dashboard/ai_insights', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse', 'purchase', 'sales', 'production')
    def report_dashboard_ai_insights():
        from app import (ReportFilterError, _ai_call_llm_chat, _ai_llm_configured, api_error,
                         build_report_dashboard_context, get_system_setting, price_dimension_enabled,
                         resolve_request_warehouse)
        from flask_login import current_user
        rollout_mode = (get_system_setting('ai_feature_rollout_mode', 'all') or 'all').strip().lower()
        if rollout_mode == 'off' and getattr(current_user, 'role', '') != 'admin':
            return api_error('当前系统已关闭 AI 分析功能，请联系管理员', 403)
        warehouse, warehouse_error = resolve_request_warehouse(request.args)
        if warehouse is None:
            return api_error(warehouse_error or '请选择仓库', 400)
        if not _ai_llm_configured():
            return api_error('请先在系统设置中配置大模型API')
        try:
            stats, chart_data = build_report_dashboard_context(warehouse)
        except ReportFilterError as exc:
            return api_error(str(exc), 400)

        def _format_rate(rate):
            return '无法计算' if rate is None else f'{rate:+.1f}%'

        include_prices = can_expose_price(
            PricePurpose.REPORT_DISPLAY,
            getattr(current_user, 'role', None),
            price_enabled=price_dimension_enabled(),
        )
        low_stock_line = f"- 本仓低库存预警：{stats.get('low_stock_count', 0)} 种\n"
        if include_prices:
            core_metrics = (
                f"- 本月入库金额：{stats['month_in_amount']:.2f} 元，共 {stats['month_in_count']} 笔单据\n"
                f"- 本月领料金额：{stats['month_out_amount']:.2f} 元，共 {stats['month_out_count']} 笔单据\n"
                f"- 库存总量：{stats['stock_by_unit']}，共 {stats['material_count']} 种物料\n"
                f"- 库存金额：{stats['stock_value']:.2f} 元\n"
                f"{low_stock_line}\n"
                f"【环比分析】\n"
                f"- 入库金额环比：{_format_rate(stats['in_amount_mom'])}（上月 {stats['last_month_in_amount']:.2f} 元）\n"
                f"- 领料金额环比：{_format_rate(stats['out_amount_mom'])}（上月 {stats['last_month_out_amount']:.2f} 元）"
            )
        else:
            core_metrics = (
                f"- 本月入库单据：{stats['month_in_count']} 笔（上月 {stats['last_month_in_count']} 笔）\n"
                f"- 本月领料单据：{stats['month_out_count']} 笔（上月 {stats['last_month_out_count']} 笔）\n"
                f"- 库存总量：{stats['stock_by_unit']}，共 {stats['material_count']} 种物料\n"
                f"{low_stock_line}\n"
                f"【环比分析】\n"
                f"- 入库单据环比：{_format_rate(stats['in_count_mom'])}（上月 {stats['last_month_in_count']} 笔）\n"
                f"- 领料单据环比：{_format_rate(stats['out_count_mom'])}（上月 {stats['last_month_out_count']} 笔）\n"
                f"- 入库金额环比：无法计算（当前系统未启用价格维度）\n"
                f"- 领料金额环比：无法计算（当前系统未启用价格维度）"
            )

        prompt = f"""你是仓库管理系统的数据分析师，请基于以下仪表盘数据生成简洁的业务洞察：

【核心指标】
{core_metrics}

【趋势数据】近10天入库与普通领料数量趋势：{json.dumps(chart_data['trend'], ensure_ascii=False)}

请生成4-6条有价值的业务洞察，包括：
1. 本月与上月活跃度对比分析
2. 出入库趋势分析（近10天波动情况及可能原因）
3. 库存结构观察与需重点核对的物料方向
4. 可执行的改进建议
要求语言简洁专业，每条不超过80字，用换行分隔。"""
        try:
            insights = _ai_call_llm_chat(prompt)
            if not insights:
                return api_error('AI生成失败，请稍后重试')
            return jsonify({'status': 'success', 'insights': insights})
        except Exception as e:
            app.logger.error(f'报表AI解读失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成失败，请稍后重试'}), 500

    @app.route('/report/view/<report_type>')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_view(report_type):
        from app import (_get_report_definition, get_active_warehouses, get_default_warehouse,
                         get_warehouse_query_options, price_dimension_enabled)
        if report_type == 'stock_ledger':
            report_type = 'ledger'
        if report_type == 'summary' and request.args.get('summary_view') != 'daily':
            report_type = 'material_movement'
        definition = _get_report_definition(report_type, request.args.get('business_type'))
        if definition is None:
            abort(404)
        denied = _deny_purchase_report_access(report_type, as_json=False) or _deny_restricted_report_access(report_type, as_json=False)
        if denied is not None:
            return denied
        # BUG-2026-10-17-014-F04（审计 §3.6）：价格维度关闭时资金类报表下线。
        include_prices = can_expose_price(
            PricePurpose.REPORT_DISPLAY,
            getattr(current_user, 'role', None),
            price_enabled=price_dimension_enabled(),
        )
        if report_type == 'purchase_price_analysis' and not include_prices:
            flash('价格维度未启用，采购价格分析已下线；如需启用请把系统设置 price_dimension_enabled 设为 1。', 'warning')
            return redirect(url_for('report_dashboard'))
        if report_type == 'ledger' and request.args.get('material_id', type=int) and not request.args.get('material_code'):
            from app import Material
            mid = request.args.get('material_id', type=int)
            material = db.session.get(Material, mid) if 0 < mid <= 2**63 - 1 else None
            if material:
                params = request.args.to_dict()
                params['material_code'] = material.code
                params.pop('report_type', None)
                return redirect(url_for('report_view', report_type=report_type, **params))
        historical_warehouses = (
            report_type in ('in_detail', 'ledger', 'warehouse_monthly', 'material_movement', 'summary', 'check', 'inventory_aging')
            or report_type in _OUT_DETAIL_REPORTS or report_type in _PURCHASE_ONLY_REPORTS
            or report_type in _NEW_STATEMENT_REPORTS
        )
        warehouses = (get_warehouse_query_options() if historical_warehouses
                      else get_active_warehouses())
        departments = []
        if report_type in _OUT_DETAIL_REPORTS:
            from app import Department
            departments = Department.query.order_by(Department.code, Department.id).all()
        category_rows = []
        if report_type in ('inventory', 'inventory_turnover', 'inventory_aging'):
            from app import MaterialCategory, build_category_tree_rows
            category_rows = build_category_tree_rows(MaterialCategory.query.all())
        reconciliation = None
        if report_type == 'warehouse_monthly' and current_user.role in ('admin', 'warehouse'):
            from app import Notification
            reconciliation = Notification.query.filter_by(type='inventory_reconciliation').order_by(
                Notification.created_at.desc(), Notification.id.desc()).first()
        null_warehouse_txn_count = 0
        if report_type in ('inventory', 'warehouse_monthly', 'material_movement', 'ledger'):
            from services.warehouse_stock_service import count_null_warehouse_transactions
            null_warehouse_txn_count = count_null_warehouse_transactions()
        # BUG-2026-08-02-014：报表筛选器加仓库下拉框，传 warehouses / default_warehouse 给模板
        return render_template(
            'report_view.html',
            report_type=report_type,
            title=definition['title'],
            reconciliation=reconciliation,
            null_warehouse_txn_count=null_warehouse_txn_count,
            category_rows=category_rows,
            warehouses=warehouses,
            departments=departments,
            default_warehouse=get_default_warehouse(),
            summary_labels=definition['summary_labels'],
            summary_types=definition['summary_types'],
            filters_config=definition['filters'],
        )

    @app.route('/report/api/query')
    @app.route('/report/api/<report_type>')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_api_query(report_type=None):
        from app import (ReportFilterError, _build_report_excel_download, _build_report_filters,
                         _build_report_payload, _get_report_definition, api_error)
        report_type = report_type or (request.args.get('report_type') or '').strip()
        definition = _get_report_definition(report_type)
        if definition is None:
            return jsonify({'status': 'error', 'msg': 'Unsupported report type'}), 400
        denied = _deny_purchase_report_access(report_type, as_json=True) or _deny_restricted_report_access(report_type, as_json=True)
        if denied is not None:
            return denied
        from app import price_dimension_enabled
        include_prices = can_expose_price(
            PricePurpose.REPORT_DISPLAY,
            getattr(current_user, 'role', None),
            price_enabled=price_dimension_enabled(),
        )
        if report_type == 'purchase_price_analysis' and not include_prices:
            return jsonify({'status': 'error', 'msg': '价格维度未启用，采购价格分析已下线'}), 400

        try:
            filters = _build_report_filters(require_existing_warehouse=report_type not in ('inventory', 'material_movement', 'warehouse_monthly'), report_type=report_type)
            # P1-BUGFIX：AGENTS.md 仓库必填规则——报表查询未指定仓库且无默认仓库时拒绝返回数据
            # 采购 4 表显式传 warehouse_id=0（all_warehouses=True）表示公司全口径（含未入库在途订单）。
            if not filters.get('warehouse_id') and not filters.get('all_warehouses'):
                return api_error('请选择仓库', 400)
            if report_type == 'ledger' and filters['export'] == 'excel' and not (filters.get('material_code') or filters.get('material_id')):
                return api_error('请先选择物料再查询、导出或打印库存台账', 400)
            if filters['export'] == 'excel':
                # BUG-2026-09-07-020：导出走分批流式下载——SQL 分页报表循环取批
                # 全量导出（不再受 REPORT_ROW_LIMIT 单次截断），内存路径报表
                # 仍截断并在文件内提示（019 引入，随迁移保留）。
                return _build_report_excel_download(report_type, filters)
            payload = _build_report_payload(report_type, filters)
        except ReportFilterError as exc:
            return api_error(str(exc), 400)
        except ValueError as exc:
            # BUG-2026-08-16-019：业务异常详细记录，不把内部细节返回客户端
            app.logger.error(f'report_api_query ValueError({report_type}): {exc}', exc_info=True)
            return jsonify({'status': 'error', 'msg': '报表数据生成失败，请检查查询条件'}), 400

        return jsonify({
            'status': 'success',
            'title': payload['title'],
            'columns': payload['columns'],
            'data': payload['rows'],
            'summary': payload['summary'],
            'summary_labels': payload['summary_labels'],
            'summary_types': payload['summary_types'],
            'total': payload['total'],
            'page': filters['page'],
            'page_size': filters['page_size'],
            # BUG-2026-09-07-003：截断标记与真实行数透传前端显式提示；
            # total_pages 补齐分页元数据（AGENTS.md R1）
            'truncated': payload.get('truncated', False),
            'raw_total': payload.get('raw_total', payload['total']),
            'total_pages': payload.get('total_pages', 1),
        })

    @app.route('/report/print')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_print_not_implemented():
        from app import api_error
        return api_error('报表打印功能未实现', code=404)

    @app.route('/report/<report_type>/print_excel')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_print_excel(report_type):
        """按所选（或默认）Excel 模板生成报表 .xlsx 下载（PRINT-TEMPLATE-F04 A4）。

        - 筛选/仓库必填规则与 /report/api/<type> 完全一致（复用同一过滤器构造）；
        - target_code=report_<报表类型>：首次打印自动把动态内置模板登记进
          excel_print_template（幂等），之后可在模板中心在线编辑/设默认；
        - 无用户模板时 render_report_excel_print 回退动态内置模板。
        """
        from app import (ReportFilterError, _build_report_filters, _collect_report_export_rows,
                         _get_report_definition, _serialize_excel_value, api_error, price_dimension_enabled)
        from doc_print_excel import render_report_excel_print, resolve_report_print_layout
        definition = _get_report_definition(report_type, request.args.get('business_type'))
        if definition is None:
            return api_error('Unsupported report type', 400)
        denied = _deny_purchase_report_access(report_type, as_json=True) or _deny_restricted_report_access(report_type, as_json=True)
        if denied is not None:
            return denied
        include_prices = can_expose_price(
            PricePurpose.PRINT_PREVIEW,
            getattr(current_user, 'role', None),
            price_enabled=price_dimension_enabled(),
        )
        if report_type == 'purchase_price_analysis' and not include_prices:
            return api_error('价格维度未启用，采购价格分析已下线', 400)
        try:
            filters = _build_report_filters(require_existing_warehouse=report_type not in ('inventory', 'material_movement', 'warehouse_monthly'), report_type=report_type)
            # AGENTS.md 仓库必填规则：报表查询未指定仓库且无默认仓库时拒绝返回数据
            if not filters.get('warehouse_id') and not filters.get('all_warehouses'):
                return api_error('请选择仓库', 400)
            if report_type == 'ledger' and not (filters.get('material_code') or filters.get('material_id')):
                return api_error('请先选择物料再查询、导出或打印库存台账', 400)
            # BUG-2026-09-07-019/020：模板打印语义 = 当前筛选全量（打印请求不带
            # export 参数，前端显式 delete；019 曾强制置位走 payload，020 起直接
            # 用分批收集：SQL 分页报表循环取批全量、内存路径报表全量构建），
            # 与页面分页彻底无关。
            columns, all_rows, truncated, _ = \
                _collect_report_export_rows(report_type, filters)
        except ReportFilterError as exc:
            return api_error(str(exc), 400)
        except ValueError as exc:
            app.logger.error(f'report_print_excel ValueError({report_type}): {exc}',
                             exc_info=True)
            return api_error('报表数据生成失败，请检查查询条件', 400)
        if truncated:
            return api_error('当前结果超出完整打印范围，请缩小筛选范围后打印，避免遗漏数据', 400)
        status_columns = [col for col in columns if col.get('type') == 'status']
        if status_columns:
            all_rows = [
                dict(row, **{col['field']: _serialize_excel_value(col, row) for col in status_columns})
                for row in all_rows
            ]
        try:
            layout = resolve_report_print_layout(report_type, request.args.get('template_id'), app.static_folder)
        except ValueError as exc:
            return api_error(str(exc), 400)
        from print_fill import PrintFieldError
        try:
            result = render_report_excel_print(
                report_type, definition['title'], columns,
                all_rows,
                resolved_layout=layout, static_folder=app.static_folder,
                include_prices=include_prices)
        except (PrintFieldError, ValueError) as exc:
            return api_error(str(exc), 400)
        if result is None:
            return api_error('报表模板生成失败', 500)
        output, filename, template_path = result
        _auto_register_report_template(app, report_type, _get_report_definition(report_type)['title'],
                                       template_path)
        return send_file(
            output, download_name=filename, as_attachment=True,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.route('/report/<report_type>/print_preview')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_print_preview(report_type):
        """Preview current full report data using the selected Excel template, without writes."""
        from app import (_build_report_filters, _collect_report_export_rows,
                         _get_report_definition, _serialize_excel_value, Warehouse,
                         price_dimension_enabled)
        from doc_print_excel import resolve_report_print_layout
        from services.report_print_preview import build_report_print_preview

        definition = _get_report_definition(report_type, request.args.get('business_type'))
        title = definition['title'] if definition else '报表'
        context = dict(title=title, sheets=[], template_name='', total=0, error=None)
        denied = _deny_purchase_report_access(report_type, as_json=False) or _deny_restricted_report_access(report_type, as_json=False)
        if denied is not None:
            return denied
        try:
            if definition is None:
                raise ValueError('不支持的报表类型')
            include_prices = can_expose_price(
                PricePurpose.PRINT_PREVIEW,
                getattr(current_user, 'role', None),
                price_enabled=price_dimension_enabled(),
            )
            if report_type == 'purchase_price_analysis' and not include_prices:
                raise ValueError('价格维度未启用，采购价格分析已下线')
            filters = _build_report_filters(report_type=report_type)
            if not filters.get('warehouse_id') and not filters.get('all_warehouses'):
                raise ValueError('请选择仓库')
            if not filters.get('all_warehouses') and db.session.get(Warehouse, filters['warehouse_id']) is None:
                raise ValueError('所选仓库不存在，请重新选择')
            if report_type == 'ledger' and not (filters.get('material_code') or filters.get('material_id')):
                raise ValueError('请先选择物料再打印库存台账')
            template, template_path = resolve_report_print_layout(report_type, request.args.get('template_id'), app.static_folder)
            columns, rows, truncated, raw_total = _collect_report_export_rows(report_type, filters)
            if truncated:
                raise ValueError('当前结果超出完整打印范围，请缩小筛选范围后打印，避免遗漏数据')
            rows = [dict(row, **{column['field']: _serialize_excel_value(column, row)
                               for column in columns if column.get('type') == 'status'})
                    for row in rows]
            scope = [
                ('仓库：全部仓库（公司口径，含未入库订单）' if report_type in _PURCHASE_ONLY_REPORTS else '仓库：全部仓库')
                if filters.get('all_warehouses')
                else f"仓库：{filters['warehouse']}（{filters['warehouse_code']}）"
            ]
            if filters.get('start_month') or filters.get('end_month'):
                scope.append(f"月份：{filters.get('start_month') or '不限'} 至 {filters.get('end_month') or '不限'}")
            elif filters.get('start_date') or filters.get('end_date'):
                scope.append(f"日期：{filters.get('start_date') or '不限'} 至 {filters.get('end_date') or '不限'}")
            context.update(print_scope=' · '.join(scope), sheets=build_report_print_preview(title, columns, rows,
                template_path=template_path, include_prices=include_prices, report_type=report_type),
                total=len(rows), template_name=template.name if template else '系统内置模板')
        except ValueError as exc:
            context['error'] = str(exc)
            return render_template('report_print_preview.html', **context), 400
        except Exception:
            app.logger.exception('报表打印预览失败(%s)', report_type)
            context['error'] = '打印预览生成失败，请检查模板和筛选条件后重试'
            return render_template('report_print_preview.html', **context), 500
        response = app.make_response(render_template('report_print_preview.html', **context))
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route('/report/inout/print')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_inout_print():
        from openpyxl import Workbook
        from sqlalchemy.orm import joinedload
        from utils import _sanitize_excel_cell
        from app import (InOrder, OutOrder, InOrderItem, OutOrderItem, api_error, db,
                         price_dimension_enabled,
                         resolve_request_warehouse, parse_date_value,
                         _warehouse_document_match_clause, _apply_status_date_filters,
                         _apply_in_order_search, _apply_out_order_search,
                         _apply_order_partner_text_filter,
                         _apply_header_or_item_contract_filters)
        # BUG-2026-10-20-003：默认统计只计已完成；显式 document_type 是列表打印，
        # 允许按当前状态筛选（未筛状态则全状态），并逐行展示状态，避免把草稿当实绩。
        warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False, include_inactive=True)
        if wh_err:
            return api_error(wh_err, 400)
        document_type = (request.args.get('document_type') or '').strip()
        if document_type not in ('', 'in_order', 'out_order'):
            return api_error('单据类型不正确', 400)
        status = (request.args.get('status') or '').strip()
        if status not in ('', 'pending', 'completed'):
            return api_error('单据状态不正确', 400)
        if not document_type and not status:
            status = 'completed'
        start_raw = request.args.get('start_date') or request.args.get('date_start')
        end_raw = request.args.get('end_date') or request.args.get('date_end')
        start_date, end_date = parse_date_value(start_raw), parse_date_value(end_raw)
        if (start_raw and not start_date) or (end_raw and not end_date):
            return api_error('日期格式不正确', 400)
        if start_date and end_date and start_date > end_date:
            return api_error('开始日期不能晚于结束日期', 400)
        search = (request.args.get('search') or '').strip()
        contract_no = (request.args.get('contract_no') or '').strip()
        project_name = (request.args.get('project_name') or '').strip()
        include_prices = price_dimension_enabled()
        include_prices = can_expose_price(
            PricePurpose.EXPORT_CSV_EXCEL,
            getattr(current_user, 'role', None),
            price_enabled=include_prices,
        )
        wb = Workbook()
        for kind, model, item_model, fk, title, partner_title in (
            ('in_order', InOrder, InOrderItem, 'in_order_id', '入库统计', '供应商'),
            ('out_order', OutOrder, OutOrderItem, 'out_order_id', '领料统计', '领料部门'),
        ):
            ws = wb.active if kind == 'in_order' else wb.create_sheet(title)
            ws.title = title
            # 既有九列与 sheet 名不变，状态追加末尾，避免旧消费方列号漂移。
            ws.append(['单据编号', '日期', partner_title, '合同编号', '工程名称',
                       '物料编码', '物料名称', '数量', '金额', '状态'])
            if document_type and document_type != kind:
                continue
            # 明细级查询必须直接输出筛中的行，不能整单筛选后再循环全部 items。
            query = db.session.query(model, item_model).outerjoin(
                item_model, getattr(item_model, fk) == model.id).options(
                    joinedload(item_model.material))
            query = query.filter(_warehouse_document_match_clause(model.warehouse, warehouse))
            query = _apply_status_date_filters(query, model, status, start_date, end_date)
            if kind == 'in_order':
                query = query.options(joinedload(InOrder.supplier), joinedload(InOrder.customer))
                supplier_id = request.args.get('supplier_id', type=int) or 0
                if supplier_id:
                    query = query.filter(InOrder.supplier_id == supplier_id)
                else:
                    query = _apply_order_partner_text_filter(
                        query, InOrder, request.args.get('supplier_name') or '')
                query = _apply_in_order_search(query, search)
                aliases = {'purchase_in': '采购入库', 'product_in': '产品入库',
                           'other_in': '其他入库', 'sales_return': '销售退货入库'}
                allowed_types = ('采购入库', '产品入库', '其他入库', '销售退货入库')
                allowed_sorts = {'order_no', 'date', 'supplier_id', 'business_type',
                                 'purpose', 'status', 'created_at', 'total_amount'}
            else:
                query = query.options(joinedload(OutOrder.department))
                query = _apply_out_order_search(query, search)
                aliases = {'requisition': '领料单', 'other_out': '其他出库',
                           'sale': '销售出库', 'sales': '销售出库',
                           'purchase_return': '采购退货出库', 'return_out': '采购退货出库'}
                allowed_types = ('领料单', '其他出库', '销售出库', '采购退货出库')
                allowed_sorts = {'order_no', 'date', 'department_id', 'customer',
                                 'business_type', 'purpose', 'status', 'created_at', 'total_amount'}
            raw_type = (request.args.get('type') or '').strip()
            if kind == 'out_order':
                raw_type = raw_type.lower()
            business_type = aliases.get(raw_type, (request.args.get('business_type') or '').strip())
            if business_type in allowed_types:
                query = query.filter(model.business_type == business_type)
            elif kind == 'out_order':
                # 领料统计工作表（无论列表打印还是裸统计调用）默认只统计领料单，
                # 避免将销售出库、其他出库、采购退货出库混入「领料统计」。
                query = query.filter(OutOrder.requisition_filter())
            query = _apply_header_or_item_contract_filters(
                query, model, item_model, fk, contract_no_filter=contract_no,
                project_name_filter=project_name, item_level=True)
            default_sort = 'created_at' if document_type else 'date'
            sort_by = request.args.get('sort', default_sort)
            if sort_by not in allowed_sorts:
                sort_by = default_sort
            sort_col = (db.func.coalesce(item_model.amount, model.total_amount)
                        if sort_by == 'total_amount' else getattr(model, sort_by))
            ascending = request.args.get('order') == 'asc'
            query = query.order_by(sort_col.asc() if ascending else sort_col.desc())
            # 全集导出：不消费 page/per_page；关联一次预加载，保持查询数与行数解耦。
            for order, item in query.all():
                if item is None and not document_type:
                    continue
                if kind == 'in_order':
                    partner = (
                        order.supplier.name if order.supplier
                        else (order.customer.name if order.customer else '')
                    )
                else:
                    partner = (
                        (order.customer or '')
                        if order.business_type in ('销售出库', '采购退货出库', '其他出库')
                        else (order.department.name if order.department else (order.customer or ''))
                    )
                ws.append([_sanitize_excel_cell(v) for v in [
                    order.order_no,
                    order.date.strftime('%Y-%m-%d') if order.date else '',
                    partner,
                    item.contract_no if item and item.contract_no is not None else (order.contract_no or ''),
                    item.project_name if item and item.project_name is not None else (order.project_name or ''),
                    item.material.code if item and item.material else '',
                    item.material.name if item and item.material else '',
                    (item.quantity or 0) if item else 0,
                    ((item.amount or 0) if item else 0) if include_prices else None,
                    {'pending': '待完成', 'completed': '已完成'}.get(order.status, order.status or ''),
                ]])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(
            output, download_name='inout_report.xlsx', as_attachment=True,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.route('/report/inout/export')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production')
    @login_required
    def report_inout_export():
        return report_inout_print()

    @app.route('/report/stock/print')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production', 'viewer')
    @login_required
    def report_stock_print():
        from openpyxl import Workbook
        from app import api_error, inventory_alert_enabled, price_dimension_enabled
        from utils import _sanitize_excel_cell
        from services.stock_print_preview import (collect_stock_print_data,
            resolve_stock_print_template, stock_print_rows, build_stock_excel_print)
        # BUG-2026-08-12-005：库存导出必须输出仓库级库存，不得输出 Material.stock 跨仓总数；
        # 仓库解析规则与新版报表一致（显式参数校验 + 默认仓库回退，无默认 400）
        try:
            warehouse, materials, quantities = collect_stock_print_data(request.args)
            template, template_path = resolve_stock_print_template(request.args, app.static_folder)
        except ValueError as exc:
            return api_error(str(exc), 400)
        # Printing consumes the same filtered candidates/order as the screen,
        # without its page/per_page limit. Both Excel paths use this one list.
        # PRINT-TEMPLATE-F04 A6 + 审计收口：存在模板记录或显式 template_mode=1 时
        # 统一走 build_stock_excel_print（支持任意工作表名、模板安全校验、行数上限与价格脱敏），
        # 废除遇到改名工作表静默导出 0 行的 render_table_excel_print 旧分支。
        if request.args.get('template_mode') == '1' or template is not None:
            try:
                include_prices = can_expose_price(
                    PricePurpose.EXPORT_CSV_EXCEL,
                    getattr(current_user, 'role', None),
                    price_enabled=price_dimension_enabled(),
                )
                output = build_stock_excel_print('库存查询（%s）' % warehouse.name,
                    stock_print_rows(warehouse, materials, quantities, include_prices=include_prices),
                    include_prices=include_prices, template_path=template_path)
            except ValueError as exc:
                return api_error(str(exc), 400)
            except Exception:
                app.logger.exception('库存查询模板下载失败')
                return api_error('打印文件生成失败，请检查模板和筛选条件后重试', 500)
            return send_file(output, download_name='stock_query.xlsx', as_attachment=True,
                mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        wb = Workbook()
        ws = wb.active
        ws.title = '库存报表'
        headers = ['物料编码', '物料名称', '规格型号', '单位', '分类', '当前库存']
        if inventory_alert_enabled():
            headers.extend(['最低库存', '安全库存', '库存状态'])
        ws.append(headers)
        for m in materials:
            stock = quantities.get(m.id, 0)
            row = [
                m.code or '',
                m.name or '',
                m.spec or '',
                m.unit.name if m.unit else '',
                m.category.name if m.category else '',
                stock,
            ]
            if inventory_alert_enabled():
                # 库存状态按仓库级数量判定，口径与 _material_alert_status_values 一致
                min_stock = m.min_stock or 0
                safety_stock = max(m.reorder_point or 0, min_stock)
                if min_stock <= 0 and safety_stock <= 0:
                    alert_status = 'disabled'
                elif stock <= min_stock:
                    alert_status = 'low'
                elif stock <= safety_stock:
                    alert_status = 'danger'
                else:
                    alert_status = 'normal'
                row.extend([min_stock, safety_stock,
                            inventory_alert_status_label(alert_status, stock, min_stock, safety_stock)])
            ws.append([_sanitize_excel_cell(v) for v in row])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='stock_report.xlsx', as_attachment=True)

    @app.route('/report/stock/print_preview')
    @require_role('warehouse', 'finance', 'purchase', 'sales', 'production', 'viewer')
    @login_required
    def report_stock_print_preview():
        """Render full filtered stock through the selected existing list template, read-only."""
        from app import price_dimension_enabled
        from services.report_print_preview import build_report_print_preview
        from services.stock_print_preview import (collect_stock_print_data,
            resolve_stock_print_template, stock_print_rows, stock_print_columns)
        context = dict(title='库存查询', sheets=[], template_name='', total=0, error=None)
        try:
            warehouse, materials, quantities = collect_stock_print_data(request.args)
            template, path = resolve_stock_print_template(request.args, app.static_folder)
            include_prices = can_expose_price(
                PricePurpose.PRINT_PREVIEW,
                getattr(current_user, 'role', None),
                price_enabled=price_dimension_enabled(),
            )
            rows = stock_print_rows(warehouse, materials, quantities, include_prices=include_prices)
            columns = stock_print_columns()
            context.update(print_scope=f"仓库：{warehouse.name}（{warehouse.code}）",
                sheets=build_report_print_preview(
                '库存查询（%s）' % warehouse.name, columns, rows,
                template_path=path, include_prices=include_prices),
                total=len(rows), template_name=template.name if template else '系统内置模板')
        except ValueError as exc:
            context['error'] = str(exc)
            return render_template('report_print_preview.html', **context), 400
        except Exception:
            app.logger.exception('库存查询打印预览失败')
            context['error'] = '打印预览生成失败，请检查模板和筛选条件后重试'
            return render_template('report_print_preview.html', **context), 500
        response = app.make_response(render_template('report_print_preview.html', **context))
        response.headers['Cache-Control'] = 'no-store'
        return response
