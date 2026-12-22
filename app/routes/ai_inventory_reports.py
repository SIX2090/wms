"""AI 库存健康与补货报告。主程序仅注入尚未下沉到服务层的依赖。"""

import csv, io
from datetime import datetime

from flask import flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import login_required

from core.responses import api_error
from services.stock_primitives import get_active_warehouses
from utils import _sanitize_excel_cell, require_role, round_to_2_decimals


def register_ai_inventory_reports_routes(app, *,
        _ai_call_llm_chat, _ai_capability_allowed, _ai_inventory_health_report,
        _ai_permission_denied_text, _ai_replenishment_report, _ai_report_page,
        _ai_smart_replenishment_report, _resolve_optional_ai_warehouse, price_dimension_enabled,
):
    @app.route('/ai/replenishment')
    @login_required
    @require_role('warehouse', 'purchase')
    def ai_replenishment_page():
        if not _ai_capability_allowed('replenishment_planning'):
            flash('当前账号没有访问补货建议（规则）的权限。', 'danger')
            return redirect(url_for('index'))
        days = request.args.get('days', 30, type=int)
        coverage_days = request.args.get('coverage_days', 30, type=int)
        risk = (request.args.get('risk') or 'action').strip()
        warehouse = _resolve_optional_ai_warehouse(request.args.get('warehouse_id'))
        only_action = risk == 'action'
        report = _ai_replenishment_report(
            days=days,
            coverage_days=coverage_days,
            limit=None,
            only_action=only_action,
            warehouse=warehouse,
        )
        return render_template(
            'ai_replenishment.html',
            report=_ai_report_page(report),
            risk=risk,
            warehouses=get_active_warehouses(),
            selected_warehouse_id=warehouse.id if warehouse else None,
            price_enabled=price_dimension_enabled(),
        )

    @app.route('/ai/replenishment_live')
    @login_required
    @require_role('warehouse', 'purchase')
    def ai_replenishment_live_page():
        """补货建议（规则）页面：规则引擎生成，无模型调用（AI-NAMING-TRUTH-001）"""
        days = request.args.get('days', 30, type=int)
        coverage_days = request.args.get('coverage_days', 30, type=int)
        risk = (request.args.get('risk') or 'action').strip()
        warehouse = _resolve_optional_ai_warehouse(request.args.get('warehouse_id'))
        only_action = risk == 'action'
        report = _ai_replenishment_report(
            days=days,
            coverage_days=coverage_days,
            limit=None,
            only_action=only_action,
            warehouse=warehouse,
        )
        return render_template(
            'ai_replenishment.html',
            report=_ai_report_page(report),
            risk=risk,
            warehouses=get_active_warehouses(),
            selected_warehouse_id=warehouse.id if warehouse else None,
            price_enabled=price_dimension_enabled(),
        )

    @app.route('/ai/inventory_health_live')
    @login_required
    @require_role('warehouse')
    def ai_inventory_health_live_page():
        """库存健康度评分页面"""
        days = request.args.get('days', 30, type=int)
        risk = (request.args.get('risk') or 'all').strip()
        warehouse = _resolve_optional_ai_warehouse(request.args.get('warehouse_id'))
        report = _ai_inventory_health_report(
            days=days,
            limit=None,
            risk_filter=risk,
            warehouse=warehouse,
        )
        return render_template(
            'ai_inventory_health.html',
            report=_ai_report_page(report),
            risk=risk,
            warehouses=get_active_warehouses(),
            selected_warehouse_id=warehouse.id if warehouse else None,
            price_enabled=price_dimension_enabled(),
        )

    @app.route('/ai/inventory_health')
    @login_required
    @require_role('warehouse', 'purchase')
    def ai_inventory_health_page():
        if not _ai_capability_allowed('inventory_health'):
            flash('当前账号没有访问库存健康度（规则）的权限。', 'danger')
            return redirect(url_for('index'))
        days = request.args.get('days', 30, type=int)
        risk = (request.args.get('risk') or 'all').strip()
        warehouse = _resolve_optional_ai_warehouse(request.args.get('warehouse_id'))
        export = (request.args.get('export') or '').strip().lower()

        report = _ai_inventory_health_report(
            days=days,
            limit=None,
            risk_filter=risk,
            warehouse=warehouse,
        )

        if export == 'csv':
            # utf-8-sig BOM：Excel 直接打开中文 CSV 不乱码（对齐 opening_stock 范式）
            buffer = io.BytesIO()
            wrapper = io.TextIOWrapper(buffer, encoding='utf-8-sig', newline='')
            writer = csv.writer(wrapper)
            writer.writerow([
                '健康分', '物料编码', '名称', '规格', '单位', '当前库存', '最低库存', '最大库存',
                f'近{days}天出库', '可用天数', '风险类型', 'AI优化建议'
            ])
            risk_labels = {
                'shortage': '缺货风险',
                'overstock': '积压风险',
                'stagnant': '呆滞风险',
                'normal': '正常',
            }
            for row in report['rows']:
                writer.writerow([
                    row['health_score'],
                    _sanitize_excel_cell(row['code']),
                    _sanitize_excel_cell(row['name']),
                    _sanitize_excel_cell(row['spec']),
                    _sanitize_excel_cell(row['unit']),
                    row['current_stock'],
                    row['min_stock'],
                    row['max_stock'],
                    row['outbound_qty'],
                    row['days_of_supply'] if row['days_of_supply'] is not None else '',
                    _sanitize_excel_cell(risk_labels.get(row['risk_type'], '正常')),
                    _sanitize_excel_cell(row['ai_suggestion']),
                ])
            wrapper.flush()
            wrapper.detach()  # 交还底层 buffer 所有权，防 wrapper 析构关闭 BytesIO
            buffer.seek(0)
            return send_file(
                buffer,
                download_name='inventory_health_report.csv',
                as_attachment=True,
                mimetype='text/csv',
            )

        return render_template(
            'ai_inventory_health.html',
            report=_ai_report_page(report),
            risk=risk,
            warehouses=get_active_warehouses(),
            selected_warehouse_id=warehouse.id if warehouse else None,
            price_enabled=price_dimension_enabled(),
        )

    @app.route('/ai/replenishment_smart')
    @login_required
    @require_role('warehouse', 'purchase')
    def ai_replenishment_smart_page():
        if not _ai_capability_allowed('replenishment_smart'):
            flash('当前账号没有访问补货建议（规则）的权限。', 'danger')
            return redirect(url_for('index'))
        days = request.args.get('days', 30, type=int)
        coverage_days = request.args.get('coverage_days', 30, type=int)
        risk = (request.args.get('risk') or 'action').strip()
        warehouse = _resolve_optional_ai_warehouse(request.args.get('warehouse_id'))
        only_action = risk == 'action'
        export = (request.args.get('export') or '').strip().lower()

        report = _ai_smart_replenishment_report(
            days=days,
            coverage_days=coverage_days,
            limit=None,
            only_action=only_action,
            warehouse=warehouse,
        )

        if export == 'csv':
            # utf-8-sig BOM：Excel 直接打开中文 CSV 不乱码（对齐 opening_stock 范式）
            buffer = io.BytesIO()
            wrapper = io.TextIOWrapper(buffer, encoding='utf-8-sig', newline='')
            writer = csv.writer(wrapper)
            writer.writerow([
                '优先级', '物料编码', '名称', '规格', '单位', '当前库存',
                f'近{days}天出库', '日均消耗', '可用天数', '在途数量', '建议补货量',
                '趋势', '系统建议', '置信度', '待复核'
            ])
            for row in report['rows']:
                writer.writerow([
                    row['priority_score'],
                    _sanitize_excel_cell(row['code']),
                    _sanitize_excel_cell(row['name']),
                    _sanitize_excel_cell(row['spec']),
                    _sanitize_excel_cell(row['unit']),
                    row['current_stock'],
                    row['outbound_qty'],
                    row['avg_daily'],
                    row['days_of_supply'] if row['days_of_supply'] is not None else '',
                    row['on_order'],
                    row['suggested_qty'],
                    _sanitize_excel_cell(row['trend_symbol']),
                    _sanitize_excel_cell(row['ai_suggestion']),
                    _sanitize_excel_cell(row['suggestion_confidence']),
                    '是' if row['needs_review'] else '',
                ])
            wrapper.flush()
            wrapper.detach()  # 交还底层 buffer 所有权，防 wrapper 析构关闭 BytesIO
            buffer.seek(0)
            # send_file 的 download_name 自动做 RFC 5987 编码，中文文件名不再乱码
            filename = f'补货建议规则_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
            return send_file(
                buffer,
                download_name=filename,
                as_attachment=True,
                mimetype='text/csv',
            )

        return render_template(
            'ai_replenishment_smart.html',
            report=_ai_report_page(report),
            risk=risk,
            warehouses=get_active_warehouses(),
            selected_warehouse_id=warehouse.id if warehouse else None,
            price_enabled=price_dimension_enabled(),
        )

    @app.route('/api/ai/replenishment_suggestions', methods=['POST'])
    @login_required
    def ai_replenishment_suggestions():
        """补货建议 API：与补货建议页面共用同一净需求引擎（4 套入口收敛为 1 套底座）。"""
        # AI-LLM-GATE-002：本端点内部调 _ai_call_llm_chat（真实计费链路），必须走能力门禁。
        if not _ai_capability_allowed('replenishment_planning'):
            return api_error(_ai_permission_denied_text('replenishment_planning'), 403)
        # WMS-AI-GATE-001：统计建议不门禁大模型——无 LLM 时 ai_analysis 自动降级为提示文案，
        # 仅保留能力门禁（防刷计费）；此前未配置 LLM 时整个统计功能被误锁。
        from pydantic import ValidationError
        from request_input import json_object_body
        from services.route_inputs import InventoryReportInput
        try:
            req_data = InventoryReportInput.model_validate(json_object_body()).model_dump(exclude_unset=True)
        except (ValidationError, ValueError):
            return api_error('请求参数格式不正确', 400)
        days = max(min(int(req_data.get('days') or 30), 365), 1)
        coverage_days = max(min(int(req_data.get('coverage_days') or 30), 180), 1)
        warehouse = _resolve_optional_ai_warehouse(req_data.get('warehouse_id'))
        include_prices = price_dimension_enabled()

        report = _ai_smart_replenishment_report(
            days=days,
            coverage_days=coverage_days,
            limit=20,
            only_action=True,
            warehouse=warehouse,
        )
        rows = report['rows']
        if not rows:
            return jsonify({
                'status': 'success',
                'suggestions': [],
                'summary': {
                    'total': report['summary']['total'],
                    'action_required': report['summary']['action_required'],
                    'warehouse_name': report['summary']['warehouse_name'],
                    'price_enabled': include_prices,
                },
                'msg': '当前所有物料库存充足，无需补货',
            })

        suggestions_data = []
        for row in rows:
            mat = row['material']
            suggestions_data.append({
                'material_code': row['code'],
                'material_name': row['name'],
                'current_stock': row['current_stock'],
                'min_stock': row['min_stock'],
                'reorder_point': row['reorder_point'],
                'daily_avg_out': row['avg_daily'],
                'on_order': row['on_order'],
                'sales_committed_qty': row['sales_committed_qty'],
                'pending_request_qty': row['pending_request_qty'],
                'days_of_supply': row['days_of_supply'],
                'suggested_qty': row['suggested_qty'],
                'risk_level': row['risk_level'],
                'supplier': row['supplier'] or '未设置',
                'unit': row['unit'] or '个',
                'price': (mat.price or 0) if include_prices else None,
            })

        prompt = f"""作为仓库管理专家，请分析以下需要补货的物料（范围：{report['summary']['warehouse_name']}），给出专业的补货建议：

【需要补货的物料】（共{len(suggestions_data)}种）
"""
        for i, s in enumerate(suggestions_data[:10], 1):
            prompt += f"{i}. {s['material_name']}（{s['material_code']}）\n"
            prompt += (
                f"   当前库存：{s['current_stock']} {s['unit']}，补货点：{s['reorder_point']}，"
                f"销售占用：{s['sales_committed_qty']}，采购在途：{s['on_order']}\n"
            )
            prompt += f"   近{days}天日均净消耗：{s['daily_avg_out']}，建议补货量：{s['suggested_qty']}\n"
            price_part = f"，单价：{s['price']}元" if include_prices else ''
            prompt += f"   供应商：{s['supplier']}{price_part}\n\n"

        prompt += """请生成简洁的补货建议（200字内），包括：
1. 紧急程度排序（哪些物料最急需补货）
2. 补货策略建议（批量采购还是分批补货）
3. 风险提示（是否有供应商交期、季节性因素等需要注意）
要求语言简洁实用，可直接指导采购操作。"""

        try:
            ai_analysis = _ai_call_llm_chat(prompt)
            return jsonify({
                'status': 'success',
                'suggestions': suggestions_data,
                'summary': {
                    'total': report['summary']['total'],
                    'action_required': report['summary']['action_required'],
                    'warehouse_name': report['summary']['warehouse_name'],
                    'price_enabled': include_prices,
                },
                'ai_analysis': '补货列表最多20项，文字仅分析前10项。' + (ai_analysis or 'AI分析暂不可用，请参考系统建议量进行补货。')
            })
        except Exception as e:
            app.logger.error(f'智能补货建议失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成失败，请稍后重试'}), 500

    @app.route('/api/ai/inventory_health', methods=['POST'])
    @login_required
    def ai_inventory_health():
        """库存健康度评分 API：与网页版共用 _ai_inventory_health_report 同源底座，覆盖 0/负库存断货。"""
        # AI-LLM-GATE-002：本端点内部调 _ai_call_llm_chat（真实计费链路），必须走能力门禁。
        if not _ai_capability_allowed('inventory_health'):
            return api_error(_ai_permission_denied_text('inventory_health'), 403)
        # WMS-AI-GATE-001：健康度评分为纯规则计算——无 LLM 时 ai_analysis 自动降级为提示文案，
        # 仅保留能力门禁（防刷计费）；此前未配置 LLM 时整个统计功能被误锁。
        from pydantic import ValidationError
        from request_input import json_object_body
        from services.route_inputs import InventoryReportInput
        try:
            req_data = InventoryReportInput.model_validate(json_object_body()).model_dump(exclude_unset=True)
        except (ValidationError, ValueError):
            return api_error('请求参数格式不正确', 400)
        days = max(min(int(req_data.get('days') or 30), 365), 1)
        warehouse = _resolve_optional_ai_warehouse(req_data.get('warehouse_id'))
        include_prices = price_dimension_enabled()

        report = _ai_inventory_health_report(
            days=days,
            limit=50,
            risk_filter='all',
            warehouse=warehouse,
        )
        rows = report['rows']
        if not rows:
            return jsonify({
                'status': 'success',
                'health_scores': [],
                'summary': {
                    'total': 0,
                    'critical': 0,
                    'warning': 0,
                    'healthy': 0,
                    'avg_health_score': 0,
                    'warehouse_name': report['summary']['warehouse_name'],
                    'price_enabled': include_prices,
                },
                'msg': '当前无库存数据',
            })

        health_data = []
        for row in rows:
            daily_avg_90 = round_to_2_decimals((row.get('outbound_90') or 0) / 90.0) if (row.get('outbound_90') or 0) > 0 else 0.0
            health_data.append({
                'material_code': row['code'],
                'material_name': row['name'],
                'current_stock': row['current_stock'],
                'min_stock': row['min_stock'],
                'reorder_point': row['reorder_point'],
                'daily_avg_30': row['avg_daily'],
                'daily_avg_90': daily_avg_90,
                'days_of_supply': row['days_of_supply'] if row['days_of_supply'] is not None else '无出库',
                'health_score': row['health_score'],
                'health_status': row['health_status'],
                'risk_type': row['risk_type'],
                'risk_level': row['risk_level'],
                'ai_suggestion': row['ai_suggestion'],
                'unit': row['unit'] or '个',
                'stock_value': row['stock_value'] if include_prices else None,
            })

        health_data.sort(key=lambda x: ({'high': 0, 'medium': 1, 'low': 2}.get(x['risk_level'], 3), x['health_score']))

        critical_items = [h for h in health_data if h['risk_level'] == 'high'][:5]
        overstock_items = [h for h in health_data if h['health_status'] == 'overstock'][:5]

        prompt = f"""作为仓库管理专家，请分析以下库存健康度数据（范围：{report['summary']['warehouse_name']}），给出专业的库存优化建议：

【库存概况】共{report['summary']['total']}种启用物料，综合健康分{report['summary']['avg_health_score']}，风险{report['summary']['critical']}种，预警{report['summary']['warning']}种

【高风险物料】（需立即关注）
"""
        for i, h in enumerate(critical_items, 1):
            prompt += f"{i}. {h['material_name']}（{h['material_code']}）：库存{h['current_stock']}，评分{h['health_score']}，状态{h['health_status']}\n"

        if overstock_items:
            prompt += "\n【积压风险物料】（库存周转慢）\n"
            for i, h in enumerate(overstock_items, 1):
                prompt += f"{i}. {h['material_name']}：库存{h['current_stock']}，可用{h['days_of_supply']}天\n"

        prompt += """

请生成简洁的库存优化建议（200字内），包括：
1. 高风险物料处理建议（紧急补货或清理）
2. 积压物料处理建议（促销、调拨或暂停采购）
3. 整体库存健康度评估和改进方向
要求语言简洁实用，可直接指导库存管理决策。"""

        try:
            ai_analysis = _ai_call_llm_chat(prompt)
            return jsonify({
                'status': 'success',
                'health_scores': health_data,
                'ai_analysis': '文字仅抽取高风险和超储各前5项。' + (ai_analysis or 'AI分析暂不可用，请参考系统评分进行库存优化。'),
                'summary': {
                    'total': report['summary']['total'],
                    'critical': report['summary']['critical'],
                    'warning': report['summary']['warning'],
                    'healthy': report['summary']['healthy'],
                    'avg_health_score': report['summary']['avg_health_score'],
                    'warehouse_name': report['summary']['warehouse_name'],
                    'price_enabled': include_prices,
                }
            })
        except Exception as e:
            app.logger.error(f'库存健康度分析失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成失败，请稍后重试'}), 500
