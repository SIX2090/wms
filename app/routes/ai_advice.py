"""供应商评估、库位推荐和需求预测。主程序仅注入尚未下沉到服务层的依赖。"""

from datetime import date, timedelta

from flask import jsonify, render_template, request
from flask_login import login_required
from sqlalchemy.orm import joinedload, selectinload

from core.responses import api_error
from db import db
from models import (
    InOrder, InOrderItem, LocationInventory, Material, MaterialCategory, OutOrder,
    StockTransaction, Supplier, Warehouse,
)
from services.stock_primitives import (
    get_all_warehouses_stock_quantities, get_warehouse_stock_quantities,
)
from utils import require_role


def register_ai_advice_routes(app, *,
        _ai_call_llm_chat, _ai_capability_allowed, _ai_page_capability_denied_response,
        _ai_sales_committed_qty_by_material, _clean_int, _resolve_optional_ai_warehouse,
        get_purchase_in_transit_by_material, price_dimension_enabled,
):
    @app.route('/ai/supplier_evaluation')
    @login_required
    @require_role('warehouse', 'purchase')
    def ai_supplier_evaluation_page():
        """供应商智能评估页面"""
        if not _ai_capability_allowed('supplier_evaluation', source='page'):
            return _ai_page_capability_denied_response('供应商智能评估')
        return render_template('ai_supplier_evaluation.html')

    @app.route('/api/ai/supplier_evaluation', methods=['POST'])
    @login_required
    def api_supplier_evaluation():
        """供应商智能评估API：分析供应商交货表现、价格稳定性，生成AI评估报告。"""
        # AI-LLM-GATE-002：本端点内部调 _ai_call_llm_chat（真实计费链路），必须走能力门禁。
        # 此前仅 @login_required，viewer/user 可刷计费且灰度开关对它无效。
        # 登记要求"四处齐"：AI_CAPABILITY_ROLES / BUSINESS_ENDPOINTS / RISK_LEVELS /
        # AI_TOOL_REGISTRY（另含 AI_PERMISSION_MATRIX.md 与 verify 脚本两处台账）。
        if not _ai_capability_allowed('supplier_evaluation'):
            return api_error('当前账号没有权限生成供应商评估，请联系管理员', 403)
        # WMS-AI-GATE-001：供应商评分为规则计算——无 LLM 时 ai_analysis 自动降级为提示文案，
        # 仅保留能力门禁（防刷计费）；此前未配置 LLM 时整个统计功能被误锁。

        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            return api_error('此操作不接受额外参数', 400)
        from services.ai_report_analytics import compute_supplier_evaluation_metrics

        from ai.legacy import report_prices_visible
        include_prices = report_prices_visible()
        suppliers = Supplier.query.all()
        if not suppliers:
            return jsonify({'status': 'success', 'evaluations': [], 'price_enabled': include_prices, 'msg': '暂无供应商数据'})

        ninety_days_ago = date.today() - timedelta(days=89)
        supplier_by_name = {(s.name or '').strip(): s.id for s in suppliers if (s.name or '').strip()}

        # 预加载近 90 天已完成采购退货出库，按原采购入库单供应商或客户名称归属，统一扣减净额与计算退货率
        return_orders = OutOrder.query.options(
            joinedload(OutOrder.source_in_order),
            selectinload(OutOrder.items),
        ).filter(
            OutOrder.status == 'completed',
            OutOrder.business_type == '采购退货出库',
            OutOrder.date.between(ninety_days_ago, date.today()),
        ).all()
        return_stats = {}
        for ret_order in return_orders:
            sid = None
            if ret_order.source_in_order and ret_order.source_in_order.supplier_id:
                sid = ret_order.source_in_order.supplier_id
            elif (ret_order.customer or '').strip() in supplier_by_name:
                sid = supplier_by_name[(ret_order.customer or '').strip()]
            if not sid:
                continue
            bucket = return_stats.setdefault(sid, {'amount': 0.0, 'qty': 0.0})
            bucket['amount'] += float(ret_order.total_amount or 0)
            bucket.setdefault('units', set()).update(it.material.unit_id for it in ret_order.items if it.material)
            bucket['qty'] += sum(float(it.quantity or 0) for it in ret_order.items)

        evaluations = []

        for supplier in suppliers:
            # 仅统计近 90 天已完成采购入库单（排除草稿、产品入库、其他入库与销售退货入库；兼容历史空值与英文 purchase）
            recent_orders = InOrder.query.options(
                joinedload(InOrder.source_purchase_order),
                selectinload(InOrder.items),
            ).filter(
                InOrder.supplier_id == supplier.id,
                db.or_(
                    InOrder.business_type.is_(None),
                    InOrder.business_type.notin_(('产品入库', '其他入库', '销售退货入库')),
                ),
                InOrder.date.between(ninety_days_ago, date.today()),
                InOrder.status == 'completed',
            ).all()

            order_count = len(recent_orders)
            if order_count == 0:
                continue

            order_dates = [o.date for o in recent_orders if o.date]
            days_span = (date.today() - min(order_dates)).days if order_dates else 30
            gross_amount = sum(float(o.total_amount or 0) for o in recent_orders)

            # 单次批量查询该供应商近90天采购明细价格（消除 N+1 并按 material_id 去重算 CV 防平方加权）
            hist_price_rows = InOrderItem.query.join(InOrder).filter(
                InOrder.supplier_id == supplier.id,
                db.or_(
                    InOrder.business_type.is_(None),
                    InOrder.business_type.notin_(('产品入库', '其他入库', '销售退货入库')),
                ),
                InOrder.status == 'completed',
                InOrder.date.between(ninety_days_ago, date.today()),
                InOrderItem.price > 0,
            ).with_entities(InOrderItem.material_id, InOrderItem.price).all()
            material_price_groups = {}
            for mid, unit_price in hist_price_rows:
                if mid and unit_price and unit_price > 0:
                    material_price_groups.setdefault(mid, []).append(float(unit_price))

            material_ids = set()
            total_in_qty = 0.0
            on_time_count = 0
            evaluated_po_count = 0

            for order in recent_orders:
                po = order.source_purchase_order
                if po is not None and po.expected_date and order.date:
                    evaluated_po_count += 1
                    if order.date <= po.expected_date:
                        on_time_count += 1
                for item in order.items:
                    if item.material_id:
                        material_ids.add(item.material_id)
                    total_in_qty += float(item.quantity or 0)

            ret_info = return_stats.get(supplier.id, {'amount': 0.0, 'qty': 0.0})
            metrics = compute_supplier_evaluation_metrics(
                order_count=order_count,
                days_span=days_span,
                gross_amount=gross_amount,
                return_amount=ret_info['amount'],
                total_in_qty=total_in_qty,
                return_qty=ret_info['qty'],
                on_time_count=on_time_count,
                evaluated_po_count=evaluated_po_count,
                material_price_groups=material_price_groups,
            )

            units = {it.material.unit_id for o in recent_orders for it in o.items if it.material}
            units.update(ret_info.get('units', ()))
            evaluations.append({
                'supplier_id': supplier.id,
                'supplier_name': supplier.name,
                'supplier_code': supplier.code,
                'contact': supplier.contact or '-',
                'phone': supplier.phone or '-',
                'order_count': order_count,
                'delivery_freq': metrics['delivery_freq'],
                'gross_amount': metrics['gross_amount'],
                'return_amount': metrics['return_amount'],
                'total_amount': metrics['total_amount'],
                'return_rate': metrics['return_rate'] if len(units) == 1 and total_in_qty > 0 else None,
                'on_time_rate': metrics['on_time_rate'],
                'material_count': len(material_ids),
                'avg_price_cv': metrics['avg_price_cv'],
                'price_cv_sample_count': metrics['price_cv_sample_count'],
                'price_stability': metrics['price_stability'],
            })

        evaluations.sort(key=lambda x: x['order_count'], reverse=True)

        prompt = f"""作为采购管理专家，请分析以下供应商评估数据（近90天已完成采购入库净口径），给出专业的供应商管理建议：

【供应商概况】共{len(evaluations)}家供应商在近90天有采购交货记录

【供应商明细】仅列交货次数前10家。无交期样本不得推断准时率，单位混合不评退货率。
"""
        for i, e in enumerate(evaluations[:10], 1):
            prompt += f"{i}. {e['supplier_name']}（{e['supplier_code']}）\n"
            on_time_str = f"{e['on_time_rate']}%" if e['on_time_rate'] is not None else '无交期样本'
            rate = '不可比较' if e['return_rate'] is None else str(e['return_rate']) + '%'
            prompt += f"   交货次数：{e['order_count']}次，月均{e['delivery_freq']}次，准时率：{on_time_str}，退货率：{rate}\n"
            amount_str = f"净采购金额：{e['total_amount']}元，" if include_prices else ''
            prompt += f"   {amount_str}物料种类：{e['material_count']}种\n"
            if include_prices:
                prompt += f"   价格稳定性：{e['price_stability']}（变异系数{e['avg_price_cv']}）\n\n"

        prompt += """请生成简洁的供应商评估建议（200字内），包括：
1. 核心供应商识别（交货稳定、准时率高、退货率低的供应商）
2. 价格与质量风险提醒（价格波动大或退货率高的供应商需关注）
3. 供应商优化建议（是否需引入新供应商、淘汰表现差的）
要求语言简洁实用，可直接指导采购决策。"""

        try:
            if not include_prices:
                prompt += '未开放价格，不讨论价格和金额。'
                for row in evaluations:
                    for key in ('total_amount', 'gross_amount', 'return_amount', 'avg_price_cv', 'price_cv_sample_count'):
                        row.pop(key, None)
                    row['price_stability'] = '未开放'
            ai_analysis = _ai_call_llm_chat(prompt)
            return jsonify({
                'status': 'success',
                'evaluations': evaluations,
                'price_enabled': include_prices,
                'ai_analysis': ('文字仅分析交货次数前10家。' + ai_analysis) if ai_analysis and len(evaluations) > 10 else ai_analysis or 'AI分析暂不可用，请参考数据进行评估。',
                'summary': {
                    'total': len(evaluations),
                    **({'total_amount': round(sum(e['total_amount'] for e in evaluations), 2)} if include_prices else {}),
                    'price_unstable': len([e for e in evaluations if e['price_stability'] in ('波动', '剧烈波动')]),
                }
            })
        except Exception as e:
            app.logger.error(f'供应商评估失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成失败，请稍后重试'}), 500

    @app.route('/ai/location_recommendation')
    @login_required
    @require_role('warehouse')
    def ai_location_recommendation():
        """智能库位推荐页面"""
        if not _ai_capability_allowed('location_recommendation', source='page'):
            return _ai_page_capability_denied_response('智能库位推荐')
        return render_template('ai_location_recommendation.html')

    @app.route('/api/ai/recommend_location', methods=['POST'])
    @login_required
    def api_recommend_location():
        """智能库位推荐API：基于物料周转率和库位使用情况，推荐最优库位。"""
        # AI-LLM-GATE-002：本端点内部调 _ai_call_llm_chat（真实计费链路），必须走能力门禁。
        # 此前仅 @login_required，viewer/user 可刷计费且灰度开关对它无效。
        if not _ai_capability_allowed('location_recommendation'):
            return api_error('当前账号没有权限使用库位推荐，请联系管理员', 403)
        # WMS-AI-GATE-001：统计评分不门禁大模型——无 LLM 时 ai_analysis 自动降级为提示文案，
        # 仅保留能力门禁（防刷计费）；此前未配置 LLM 时整个统计功能被误锁。

        from pydantic import ValidationError
        from request_input import json_object_body
        from services.route_inputs import LocationInput
        try:
            data = LocationInput.model_validate(json_object_body()).model_dump(exclude_unset=True)
        except (ValidationError, ValueError):
            return api_error('请求参数格式不正确', 400)
        material_id = data.get('material_id')
        req_warehouse_id = _clean_int(data.get('warehouse_id'))
        req_warehouse_name = (data.get('warehouse') or '').strip()
        target_warehouse = None
        if req_warehouse_id:
            target_warehouse = db.session.get(Warehouse, req_warehouse_id)
        elif req_warehouse_name:
            from services.warehouse_identity import resolve_warehouse_text
            target_warehouse = resolve_warehouse_text(req_warehouse_name)

        # PC-P1-15：排除停用物料并按主键稳定排序（保留原有插入序契约）
        if not material_id:
            materials = (
                Material.query
                .options(joinedload(Material.unit))
                .filter(db.or_(Material.status.is_(None), Material.status != 'inactive'))
                .order_by(Material.id.asc())
                .all()
            )
            material_options = [{'id': m.id, 'code': m.code, 'name': m.name, 'brand': m.brand or '', 'spec': m.spec or '', 'unit': m.unit.name if m.unit else ''} for m in materials]
            return jsonify({
                'status': 'success',
                'materials': material_options,
                'msg': '请选择要推荐的物料'
            })

        material = Material.query.get(material_id)
        if not material:
            return jsonify({'status': 'error', 'msg': '物料不存在'}), 404

        # 1. 计算物料周转率（近90天出入库次数）
        ninety_days_ago = date.today() - timedelta(days=90)
        turnover_in = StockTransaction.query.filter(
            StockTransaction.material_id == material_id,
            StockTransaction.transaction_type.in_(['in', 'transfer_in', 'adjustment_in']),
            StockTransaction.created_at >= ninety_days_ago
        ).count()

        turnover_out = StockTransaction.query.filter(
            StockTransaction.material_id == material_id,
            StockTransaction.transaction_type.in_(['out', 'transfer_out', 'adjustment_out']),
            StockTransaction.created_at >= ninety_days_ago
        ).count()

        total_turnover = turnover_in + turnover_out

        # 周转率等级：高/中/低
        if total_turnover >= 30:
            turnover_level = '高'
            turnover_desc = '高频周转物料，建议放置在靠近出入口、易于存取的位置'
        elif total_turnover >= 10:
            turnover_level = '中'
            turnover_desc = '中频周转物料，建议放置在常规库位'
        else:
            turnover_level = '低'
            turnover_desc = '低频周转物料，可放置在偏远或高层库位'

        wh_names = {w.id: w.name for w in Warehouse.query.all()}

        # 2. 获取当前库位分布（PC-P1-15：按仓库隔离，不把不同仓库的同名库位混在一起）
        current_loc_query = LocationInventory.query.filter(
            LocationInventory.material_id == material_id,
            LocationInventory.quantity > 0
        )
        if target_warehouse is not None:
            current_loc_query = current_loc_query.filter(LocationInventory.warehouse_id == target_warehouse.id)
        current_locations = current_loc_query.all()

        current_dist = [{
            'warehouse_id': loc.warehouse_id,
            'warehouse_name': wh_names.get(loc.warehouse_id, ''),
            'location': loc.location,
            'quantity': loc.quantity,
        } for loc in current_locations]

        # 3. 获取库位的使用情况（按 (warehouse_id, location) 分组隔离多仓库）
        stats_query = db.session.query(
            LocationInventory.warehouse_id,
            LocationInventory.location,
            db.func.count(LocationInventory.material_id).label('material_count'),
            db.func.sum(LocationInventory.quantity).label('total_qty')
        )
        if target_warehouse is not None:
            stats_query = stats_query.filter(LocationInventory.warehouse_id == target_warehouse.id)
        all_location_stats = stats_query.group_by(LocationInventory.warehouse_id, LocationInventory.location).all()

        location_usage = [{
            'warehouse_id': stat.warehouse_id,
            'warehouse_name': wh_names.get(stat.warehouse_id, ''),
            'location': stat.location,
            'material_count': stat.material_count,
            'total_qty': stat.total_qty or 0,
        } for stat in all_location_stats]

        # 4. 库位推荐评分
        # 高周转物料 → 推荐物料种类少（专区）或总库存低的库位（空间充足）
        # 低周转物料 → 推荐物料种类多的库位（混放区）
        recommendations = []

        for loc in location_usage:
            score = 50  # 基础分

            if turnover_level == '高':
                # 高周转物料：优先推荐物料种类少的库位（专区）
                if loc['material_count'] <= 5:
                    score += 30  # 专区加分
                elif loc['material_count'] <= 15:
                    score += 15
                # 总库存适中的库位（有空间）
                if 0 < loc['total_qty'] < 1000:
                    score += 20
            elif turnover_level == '中':
                # 中周转物料：常规库位即可
                if 5 < loc['material_count'] <= 20:
                    score += 20
            else:
                # 低周转物料：可以放在物料种类多的库位
                if loc['material_count'] > 15:
                    score += 25  # 混放区加分

            # 如果该物料已在此仓库此库位，加分（保持一致性）
            if any(cl['location'] == loc['location'] and cl['warehouse_id'] == loc['warehouse_id'] for cl in current_dist):
                score += 15

            recommendations.append({
                'warehouse_id': loc['warehouse_id'],
                'warehouse_name': loc['warehouse_name'],
                'location': loc['location'],
                'score': min(score, 100),
                'material_count': loc['material_count'],
                'total_qty': loc['total_qty'],
            })

        # 按评分排序，取前5
        recommendations.sort(key=lambda x: x['score'], reverse=True)
        top_recommendations = recommendations[:5]

        # 5. AI分析
        prompt = f"""作为仓储管理专家，请为以下物料提供库位优化建议：

【物料信息】
编码：{material.code}
名称：{material.name}
规格：{material.spec or '无'}
单位：{material.unit.name if material.unit else '无'}

【周转情况】
近90天出入库次数：{total_turnover}次（入库{turnover_in}次，出库{turnover_out}次）
周转等级：{turnover_level}
周转特点：{turnover_desc}

【当前库位分布】
"""
        if current_dist:
            for cd in current_dist:
                prompt += f"- {cd['warehouse_name'] or cd['warehouse_id']} / {cd['location']}：{cd['quantity']}{material.unit.name if material.unit else ''}\n"
        else:
            prompt += "暂无库存分布\n"

        prompt += f"""
【推荐库位】（按评分排序）
"""
        for i, rec in enumerate(top_recommendations, 1):
            prompt += f"{i}. {rec['warehouse_name'] or rec['warehouse_id']} / {rec['location']}（评分{rec['score']}，当前存放{rec['material_count']}种物料，总库存{rec['total_qty']}）\n"

        prompt += """
请生成简洁的库位优化建议（150字内），包括：
1. 推荐库位及理由
2. 库位调整建议（如需要）
3. 仓储效率提升要点
要求语言简洁实用，可直接指导仓库操作。"""

        try:
            ai_analysis = _ai_call_llm_chat(prompt)
            return jsonify({
                'status': 'success',
                'material': {
                    'id': material.id,
                    'code': material.code,
                    'name': material.name,
                    'spec': material.spec or '',
                    'unit': material.unit.name if material.unit else '',
                },
                'turnover': {
                    'total': total_turnover,
                    'in_count': turnover_in,
                    'out_count': turnover_out,
                    'level': turnover_level,
                    'description': turnover_desc,
                },
                'current_locations': current_dist,
                'recommendations': top_recommendations,
                'ai_analysis': ai_analysis or 'AI分析暂不可用，请参考数据进行库位规划。',
            })
        except Exception as e:
            app.logger.error(f'库位推荐失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成失败，请稍后重试'}), 500

    @app.route('/ai/demand_forecast')
    @login_required
    @require_role('warehouse', 'purchase')
    def ai_demand_forecast():
        """需求预测页面"""
        if not _ai_capability_allowed('demand_forecast', source='page'):
            return _ai_page_capability_denied_response('需求预测')
        return render_template('ai_demand_forecast.html')

    @app.route('/api/ai/demand_forecast', methods=['POST'])
    @login_required
    def api_demand_forecast():
        """需求预测API：基于历史出库数据预测未来需求，生成补货建议。"""
        # AI-LLM-GATE-002：本端点内部调 _ai_call_llm_chat（真实计费链路），必须走能力门禁。
        # 此前仅 @login_required，viewer/user 可刷计费且灰度开关对它无效。
        if not _ai_capability_allowed('demand_forecast'):
            return api_error('当前账号没有权限生成需求预测，请联系管理员', 403)
        # WMS-AI-GATE-001：统计预测不门禁大模型——无 LLM 时 ai_analysis 自动降级为提示文案，
        # 仅保留能力门禁（防刷计费）；此前未配置 LLM 时整个统计功能被误锁。

        from pydantic import ValidationError
        from request_input import ForecastInput, json_object_body
        try:
            data = ForecastInput.model_validate(json_object_body())
        except (ValidationError, ValueError, TypeError):
            return jsonify({'status': 'error', 'msg': '参数格式不正确：预测天数仅支持7、14、30，分类必须是文本'}), 400
        forecast_days = data.forecast_days
        category = data.category
        target_warehouse = _resolve_optional_ai_warehouse(data.warehouse_id)

        from services.ai_report_analytics import classify_demand_forecast_action
        from services.demand_forecast_history import demand_forecast_history

        # PC-P1-15：过滤停用物料并按编码稳定排序，汇总仓库级库存（A11/R2）
        materials_query = Material.query.filter(
            db.or_(Material.status.is_(None), Material.status != 'inactive'),
        )
        if category:
            materials_query = materials_query.filter(Material.category.has(MaterialCategory.name == category))

        history_days = 180
        history_start = date.today() - timedelta(days=history_days)
        history = demand_forecast_history(history_start, warehouse=target_warehouse)
        # 先找有实际净消耗的物料，覆盖全部符合条件的编码。
        selected_materials = (
            materials_query.with_entities(Material.id)
            .join(history, Material.id == history.c.material_id)
            .group_by(Material.id, Material.code)
            .order_by(Material.code.asc(), Material.id.asc())
            .cte('forecast_materials')
        )
        history_rows = (
            db.session.query(Material, history.c.day, history.c.quantity)
            .options(joinedload(Material.category), joinedload(Material.unit))
            .select_from(Material)
            .join(selected_materials, Material.id == selected_materials.c.id)
            .join(history, Material.id == history.c.material_id)
            .order_by(Material.code.asc(), Material.id.asc(), history.c.day)
            .all()
        )
        if not history_rows and materials_query.with_entities(Material.id).first() is None:
            return jsonify({'status': 'success', 'forecasts': [], 'msg': '没有符合筛选条件的启用物料，暂无法生成需求预测。'})

        # 获取分类列表
        categories = db.session.query(MaterialCategory.name).join(
            Material, Material.category_id == MaterialCategory.id,
        ).filter(MaterialCategory.name != '').distinct().all()
        category_list = [c[0] for c in categories]

        if history_rows:
            stock_by_material = (
                get_warehouse_stock_quantities(target_warehouse)
                if target_warehouse is not None
                else get_all_warehouses_stock_quantities()
            )
        else:
            stock_by_material = {}

        forecasts = []
        daily_by_material = {}
        for material, day, quantity in history_rows:
            daily_by_material.setdefault(material, {})[day] = float(quantity)

        forecast_material_ids = [material.id for material in daily_by_material.keys()]
        sales_committed_map = _ai_sales_committed_qty_by_material(forecast_material_ids, warehouse=target_warehouse)
        in_transit_map = {} if target_warehouse is not None else get_purchase_in_transit_by_material(forecast_material_ids)

        for material, daily_out in daily_by_material.items():
            # 计算统计指标
            days_with_out = len(daily_out)
            total_out = sum(daily_out.values())
            avg_daily = total_out / history_days if history_days > 0 else 0

            # 标准差与同口径变异系数（PC-P1-15：分子分母均基于出库日序列 mean，避免混合口径）
            mean = 0.0
            if days_with_out >= 2:
                values = list(daily_out.values())
                mean = sum(values) / len(values)
                variance = sum((v - mean) ** 2 for v in values) / len(values)
                std = variance ** 0.5
            else:
                std = 0

            cv = std / mean if (days_with_out >= 2 and mean > 0) else 0

            if days_with_out < 2:
                stability = '样本不足'
            elif cv < 0.3:
                stability = '稳定'
            elif cv < 0.7:
                stability = '波动'
            else:
                stability = '剧烈波动'

            forecast_qty = avg_daily * forecast_days
            current_stock = float(stock_by_material.get(material.id, 0) or 0)
            sales_committed_qty = float(sales_committed_map.get(material.id, 0) or 0)
            in_transit_qty = float(in_transit_map.get(material.id, 0) or 0)

            action_info = classify_demand_forecast_action(
                forecast_qty=forecast_qty,
                current_stock=current_stock,
                avg_daily=avg_daily,
                sales_committed_qty=sales_committed_qty,
                in_transit_qty=in_transit_qty,
            )
            gap = action_info['gap']
            action = action_info['action']
            urgency = action_info['urgency']

            forecasts.append({
                'material_id': material.id,
                'material_code': material.code,
                'material_name': material.name,
                'material_spec': material.spec or '',
                'category': material.category.name if material.category else '-',
                'unit': material.unit.name if material.unit else '',
                'current_stock': round(current_stock, 2),
                'sales_committed_qty': round(sales_committed_qty, 2),
                'in_transit_qty': round(in_transit_qty, 2),
                'net_available': action_info['net_available'],
                'history_days': history_days,
                'total_out': round(total_out, 2),
                'avg_daily': round(avg_daily, 2),
                'std': round(std, 2),
                'cv': round(cv, 2),
                'stability': stability,
                'forecast_days': forecast_days,
                'forecast_qty': round(forecast_qty, 2),
                'gap': round(gap, 2),
                'action': action,
                'urgency': urgency,
            })

        if not forecasts:
            return jsonify({
                'status': 'success', 'forecasts': [], 'categories': category_list,
                'msg': f'当前筛选范围内，近{history_days}天没有可用于需求预测的出库记录。',
            })

        # PC-P1-15：按紧急程度排序（需补货 > 库存充足 > 库存积压），同组内缺口最大排最前
        priority = {'需补货': 0, '库存充足': 1, '库存积压': 2}
        forecasts.sort(key=lambda x: (priority.get(x['action'], 9), -x['gap']))

        # AI分析
        need_restock = [f for f in forecasts if f['action'] == '需补货']
        prompt = f"""作为库存管理专家，请分析以下需求预测数据，给出专业的库存管理建议：

【预测概况】
预测周期：未来{forecast_days}天
分析物料数：{len(forecasts)}种
需补货物料：{len(need_restock)}种

【需补货物料明细】（前10种）
"""
        for i, f in enumerate(need_restock[:10], 1):
            prompt += f"{i}. {f['material_code']} {f['material_name']}\n"
            prompt += f"   当前库存：{f['current_stock']}{f['unit']}，预测需求：{f['forecast_qty']}{f['unit']}，缺口：{f['gap']}{f['unit']}\n"
            prompt += f"   需求稳定性：{f['stability']}（变异系数{f['cv']}），紧急程度：{f['urgency']}\n\n"

        prompt += """请生成简洁的库存管理建议（200字内），包括：
1. 紧急补货清单（优先处理缺口大、紧急程度高的物料）
2. 库存优化建议（针对需求波动大的物料）
3. 采购策略建议（是否需要调整安全库存或采购周期）
要求语言简洁实用，可直接指导采购决策。"""

        try:
            ai_analysis = _ai_call_llm_chat(prompt) if need_restock else '本次分析未发现需补货的物料。'
            notes = '按净消耗估算，少于两个消耗日为样本不足。'
            if target_warehouse is not None:
                notes += '分仓不扣减未分仓的采购在途。'
            if len(need_restock) > 10:
                notes += '文字仅分析前10项，完整结果见表格。'
            ai_analysis = notes + (ai_analysis or '文字分析暂不可用。')
            return jsonify({
                'status': 'success',
                'forecasts': forecasts,
                'categories': category_list,
                'ai_analysis': ai_analysis or 'AI分析暂不可用，请参考数据进行库存管理。',
                'summary': {
                    'total': len(forecasts),
                    'need_restock': len(need_restock),
                    'stock_sufficient': len([f for f in forecasts if f['action'] == '库存充足']),
                    'stock_excess': len([f for f in forecasts if f['action'] == '库存积压']),
                }
            })
        except Exception as e:
            app.logger.error(f'需求预测失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成失败，请稍后重试'}), 500
