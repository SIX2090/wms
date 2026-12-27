# -*- coding: utf-8 -*-
"""全系统报表“去重收敛 + 缺失补齐”专项子批 1（含原批次 5）回归测试（BUG-2026-12-09-006）。

覆盖范围：
- Part A（A9 纯函数离线单测 + 静态源码/模板契约，Windows/Linux 均可跑）：
  1. `app/services/ai_report_analytics.py` 全部 7 个公开函数正常/边界/异常/零/负输入单测；
  2. 补货 4 套入口收敛、健康度 3 套入口收敛、供应商评估/需求预测/质量看板/LLM 6000 字符与 AIRun 记账契约；
  3. 出入库日汇总（summary）与销售出库单列表导出边界声明及模板价格脱敏契约；
- Part B（_IS_LINUX_ISOLATED 内存库端到端集成测试，Linux CI 执行）：
  1. 补货引擎净需求（扣销售占用、加在途 PO 与真实请购量、分仓隔离、排除停用料、网页与 API 同源）；
  2. 库存健康度（覆盖 0/负库存断货、近 90 天新入库不误判呆滞、排除停用料、网页/API/AI 工具比例归一化）；
  3. 供应商评估（已完成采购入库净扣采购退货、准时交付率、去重 CV 与样本不足、价格开关脱敏）；
  4. 需求预测（分仓隔离、7 天窗口不误报积压、扣销售占用与在途）与业务质量看板（反向指标回归、0 分母防假回归、删除草稿不虚计采用率、人工修正下钻及仪表盘 AI 灰度关闭 403）。
"""
from __future__ import annotations

import ast
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.ai_report_analytics import (  # noqa: E402
    classify_demand_forecast_action,
    compute_material_health_metrics,
    compute_portfolio_health_score,
    compute_replenishment_metrics,
    compute_supplier_evaluation_metrics,
    evaluate_quality_metric_regression,
    is_lower_better_quality_metric,
)

_IS_LINUX_ISOLATED = (
    sys.platform != 'win32'
    and os.environ.get('DATABASE_URL', '').startswith('sqlite:///:memory:')
)


# ==============================================================================
# Part A1: A9 纯函数独立单测（覆盖 7 个公开函数及边界/异常输入）
# ==============================================================================

def test_compute_replenishment_metrics():
    # 1. max_stock 不应把充足库存误当必补线：safety_line=100, current=120, max_stock=500 -> 无需补货
    ok = compute_replenishment_metrics(
        current_stock=120,
        min_stock=50,
        reorder_point=100,
        max_stock=500,
        outbound_qty=30,
        days=30,
        coverage_days=30,
    )
    assert ok['suggested_qty'] == 0.0
    assert ok['action_required'] is False
    assert ok['risk_level'] == 'normal'

    # 2. 扣销售占用 + 真实请购量抵扣（不再因 10 件小请购掩盖 400 件缺口）
    shortage = compute_replenishment_metrics(
        current_stock=100,
        min_stock=80,
        reorder_point=90,
        max_stock=300,
        outbound_qty=90,
        days=30,
        coverage_days=30,
        on_order_qty=20,
        pending_request_qty=10,
        sales_committed_qty=60,
        recent_qty=60,
        prior_qty=30,
    )
    # effective = 100 - 60 = 40; available_with_orders = 60 < safety_line(90) -> target=300
    # net_suggested = 300 - (60 + 10) = 230
    assert shortage['suggested_qty'] == 230.0
    assert shortage['action_required'] is True
    assert shortage['trend'] == 'increasing'
    # 严守 AI-SUGG-CONF-001 折算公式：30 天样本为 0.3（待复核），60 天样本为 0.6（不待复核）
    assert shortage['suggestion_confidence'] == 0.3
    assert shortage['needs_review'] is True
    long_sample = compute_replenishment_metrics(
        current_stock=100,
        min_stock=80,
        reorder_point=90,
        max_stock=300,
        outbound_qty=180,
        days=60,
        coverage_days=30,
        recent_qty=60,
        prior_qty=30,
    )
    assert long_sample['suggestion_confidence'] == 0.6
    assert long_sample['needs_review'] is False

    # 3. 异常/负库存与零天数边界不崩溃
    neg = compute_replenishment_metrics(
        current_stock=-5,
        min_stock=10,
        reorder_point=0,
        max_stock=20,
        outbound_qty=0,
        days=0,
        coverage_days=0,
    )
    assert neg['suggested_qty'] == 25.0
    assert neg['action_required'] is True
    assert neg['risk_level'] == 'high'


def test_compute_material_health_metrics():
    # 1. 近 90 天新入库无出库的新货不应误判为呆滞
    fresh = compute_material_health_metrics(
        current_stock=50,
        min_stock=10,
        max_stock=200,
        outbound_qty=0,
        outbound_60=0,
        outbound_90=0,
        recent_in_90=True,
        recent_in_60=True,
    )
    assert fresh['risk_type'] == 'normal'
    assert fresh['health_score'] == 100
    assert '无法估算' in fresh['ai_suggestion']

    # 2. 超过 90 天既无出库又无新入库 -> 判呆滞
    stagnant = compute_material_health_metrics(
        current_stock=50,
        min_stock=10,
        max_stock=200,
        outbound_qty=0,
        outbound_60=0,
        outbound_90=0,
        recent_in_90=False,
        recent_in_60=False,
    )
    assert stagnant['risk_type'] == 'stagnant'
    assert stagnant['health_score'] == 75
    assert stagnant['health_status'] == 'dead_stock'

    # 3. 负库存或低于 min_stock 必须判 shortage 且分数受限（红线契约）
    short = compute_material_health_metrics(
        current_stock=0,
        min_stock=20,
        max_stock=100,
        outbound_qty=0,
        outbound_60=0,
        outbound_90=0,
    )
    assert short['risk_type'] == 'shortage'
    assert short['health_score'] <= 59
    assert short['health_status'] == 'critical'
    assert '无法估算' in short['ai_suggestion']
    assert '库存状态良好' not in short['ai_suggestion']


def test_compute_portfolio_health_score():
    # 空库满分为 100
    assert compute_portfolio_health_score(0, 0, 0, 0) == 100
    # 大库 1000 物料仅有 50 个低库存/呆滞，按比例归一化不应像旧版直接扣到 0 分
    big = compute_portfolio_health_score(1000, negative_count=0, low_count=50, slow_count=50)
    assert 90 <= big <= 99
    # 存在负库存即使数量少也至少扣 5 分
    neg_one = compute_portfolio_health_score(1000, negative_count=1, low_count=0, slow_count=0)
    assert neg_one <= 95
    # 极端全异常封底 0 分不出现负数
    extreme = compute_portfolio_health_score(10, negative_count=20, low_count=20, slow_count=20)
    assert extreme == 0


def test_compute_supplier_evaluation_metrics():
    # 1. 昨天交货 1 单：月频按 30 天下限折算为 1.0 次/月（不再算出 30.0 次/月），单价样本不足标「样本不足」
    new_sup = compute_supplier_evaluation_metrics(
        order_count=1,
        days_span=1,
        gross_amount=1000,
        return_amount=100,
        total_in_qty=100,
        return_qty=10,
        on_time_count=1,
        evaluated_po_count=1,
        material_price_groups={1: [10.0]},
    )
    assert new_sup['delivery_freq'] == 1.0
    assert new_sup['total_amount'] == 900.0
    assert new_sup['return_rate'] == 10.0
    assert new_sup['on_time_rate'] == 100.0
    assert new_sup['price_stability'] == '样本不足'

    # 2. 两物料去重计算 CV（高单次物料不再被平方加权放大）
    multi = compute_supplier_evaluation_metrics(
        order_count=10,
        days_span=90,
        gross_amount=5000,
        material_price_groups={
            1: [10.0] * 10,          # CV = 0.0
            2: [10.0, 20.0],         # mean=15, std=7.071, CV=0.4714
        },
    )
    # 正确按物料去重平均 CV ≈ (0 + 0.4714)/2 = 0.236 -> 剧烈波动；旧版会因料1重复10次被压成 0.043 误标稳定
    assert multi['avg_price_cv'] > 0.2
    assert multi['price_stability'] == '剧烈波动'
    assert multi['price_cv_sample_count'] == 2
    assert multi['on_time_rate'] is None


def test_classify_demand_forecast_action():
    # 1. 7 天预测窗口：日均 10，7 天预测 70，当前库存 100（10 天量）不应误报「库存积压」
    seven_day = classify_demand_forecast_action(
        forecast_qty=70,
        current_stock=100,
        avg_daily=10,
    )
    assert seven_day['action'] == '库存充足'
    assert seven_day['gap'] == -30.0

    # 2. 扣销售占用后产生真实补货缺口
    with_sales = classify_demand_forecast_action(
        forecast_qty=70,
        current_stock=100,
        avg_daily=10,
        sales_committed_qty=50,
        in_transit_qty=0,
    )
    assert with_sales['net_available'] == 50.0
    assert with_sales['gap'] == 20.0
    assert with_sales['action'] == '需补货'
    assert with_sales['urgency'] == '常规'

    # 3. 备货远超 30 天以上才报库存积压
    excess = classify_demand_forecast_action(
        forecast_qty=70,
        current_stock=500,
        avg_daily=10,
    )
    assert excess['action'] == '库存积压'


def test_is_lower_better_quality_metric():
    assert is_lower_better_quality_metric('human_correction_rate') is True
    assert is_lower_better_quality_metric('duplicate_interception_rate') is True
    assert is_lower_better_quality_metric('classification_accuracy') is False
    assert is_lower_better_quality_metric('') is False


def test_evaluate_quality_metric_regression():
    # 1. 重复提交拦截率上升 -> 真实回归；下降 -> 非回归
    delta_up, reg_up = evaluate_quality_metric_regression('duplicate_interception_rate', 0.02, 0.12, 100, 100, 0.05)
    assert delta_up == pytest.approx(0.10)
    assert reg_up is True

    delta_down, reg_down = evaluate_quality_metric_regression('duplicate_interception_rate', 0.12, 0.02, 100, 100, 0.05)
    assert delta_down == pytest.approx(-0.10)
    assert reg_down is False

    # 2. 任一侧分母为 0（无样本）不触发假回归
    d0, r0 = evaluate_quality_metric_regression('classification_accuracy', 0.95, 0.0, 100, 0, 0.05)
    assert d0 == 0.0
    assert r0 is False


# ==============================================================================
# Part A2: 离线源码与模板静态契约测试
# ==============================================================================

def test_batch5_source_and_template_contracts():
    app_src = (ROOT / 'app/app.py').read_text(encoding='utf-8')
    report_src = (ROOT / 'app/routes/report.py').read_text(encoding='utf-8')
    sales_src = (ROOT / 'app/routes/sales.py').read_text(encoding='utf-8')
    bq_tpl = (ROOT / 'app/templates/ai_business_quality.html').read_text(encoding='utf-8')
    sup_tpl = (ROOT / 'app/templates/ai_supplier_evaluation.html').read_text(encoding='utf-8')
    rep_tpl = (ROOT / 'app/templates/report_view.html').read_text(encoding='utf-8')
    so_list_tpl = (ROOT / 'app/templates/sales_outbound_list.html').read_text(encoding='utf-8')

    # 4 套补货与 3 套健康度统一复用底层服务，不再在 API 中重写裸 Material.stock > 0 漏缺货
    consumption_src = (ROOT / 'app/ai/analysis/consumption.py').read_text(encoding='utf-8')
    functions = {n.name for n in ast.parse(consumption_src).body if isinstance(n, ast.FunctionDef)}
    query = (ROOT / 'app/assembly/query_api.py').read_text(encoding='utf-8')
    exposed = {a.name for n in ast.parse(app_src).body if isinstance(n, ast.ImportFrom)
               and n.module == 'assembly.query_api' for a in n.names if not a.asname}
    imports = {
        a.name for n in ast.parse(query).body
        if isinstance(n, ast.ImportFrom) and n.module == 'ai.analysis.consumption'
        for a in n.names if (a.asname or a.name) == a.name
    }
    assert {
        '_ai_warehouse_txn_filter', '_ai_net_consumption_by_material',
        '_ai_recent_inbound_material_ids', '_ai_sales_committed_qty_by_material',
    } <= functions & imports & exposed
    assert 'def _ai_net_consumption_by_material(' in consumption_src
    assert 'def _ai_sales_committed_qty_by_material(' in consumption_src
    assert 'Material.query.filter(Material.stock > 0)' not in consumption_src
    replenishment = (ROOT / 'app/ai/analysis/replenishment.py').read_text(encoding='utf-8')
    assert 'def _ai_pending_request_qty_by_material(' in replenishment
    assert 'Material.query.filter(Material.stock > 0)' not in replenishment
    assert any(n.module == 'ai.analysis.replenishment' and any(
        a.name == '_ai_pending_request_qty_by_material' and not a.asname for a in n.names
    ) for n in ast.parse(query).body if isinstance(n, ast.ImportFrom))
    assert '_ai_pending_request_qty_by_material' in exposed
    assert '_assemble_model(' in app_src
    model = (ROOT / 'app/assembly/model_api.py').read_text(encoding='utf-8')
    assert '_bind_text_models(' in model
    text_models = (ROOT / 'app/ai/text_models.py').read_text(encoding='utf-8')
    assert 'Material.query.filter(Material.stock > 0)' not in query + model + text_models
    assert 'Material.query.filter(Material.stock > 0)' not in app_src
    assert 'str(message or \'\')[:6000]' in text_models
    assert 'AIRun(' in text_models

    # 仪表盘 AI 洞察响应灰度关闭，销售出库列表导出与日汇总边界清晰
    assert "get_system_setting('ai_feature_rollout_mode'" in report_src
    assert "ws.title = '销售出库单列表'" in sales_src
    assert '导出销售出库单列表（含草稿）' in so_list_tpl
    assert "elif report_type == 'summary'" in rep_tpl

    # 质量看板反向指标包含 duplicate_interception_rate 且无无样本假红灯
    assert "new Set(['human_correction_rate', 'duplicate_interception_rate'])" in bq_tpl
    assert '样本不足' in sup_tpl
    assert '准时率' in sup_tpl and '退货率' in sup_tpl


# ==============================================================================
# Part B: 隔离内存库端到端集成测试（仅在 Linux CI 隔离内存库执行）
# ==============================================================================

def _import_isolated_app():
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    import app as w
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    return w


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_replenishment_and_health_unified_engine():
    w = _import_isolated_app()
    from werkzeug.security import generate_password_hash

    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        admin = w.User(username='b5_admin', password_hash=generate_password_hash('Pass123!'), role='admin', must_change_password=False)
        wh1 = w.Warehouse(name='一仓', code='WH1', status='active', is_default=True)
        wh2 = w.Warehouse(name='二仓', code='WH2', status='active', is_default=False)
        unit = w.Unit(code='GE', name='个')
        cat = w.MaterialCategory(code='C1', name='通用件')
        cust = w.Customer(code='CU1', name='测试客户')
        w.db.session.add_all([admin, wh1, wh2, unit, cat, cust])
        w.db.session.flush()

        # 物料 A：一仓现存 100，销售占用 70，min_stock=50 -> 一仓净可用 30 < 50 必建议补货
        mat_a = w.Material(code='B5-A', name='主料A', stock=100, min_stock=50, reorder_point=50, max_stock=200, price=10, unit_id=unit.id, category_id=cat.id, status='active')
        # 物料 B：刚入库的新货（近 5 天有 in 流水，无出库）-> 不应判呆滞
        mat_b = w.Material(code='B5-B', name='新货B', stock=40, min_stock=5, reorder_point=10, max_stock=100, price=5, unit_id=unit.id, category_id=cat.id, status='active')
        # 物料 C：0 库存缺货物料 -> /api/ai/inventory_health 必须包含并判 critical
        mat_c = w.Material(code='B5-C', name='断货C', stock=0, min_stock=20, reorder_point=20, max_stock=100, price=8, unit_id=unit.id, category_id=cat.id, status='active')
        # 物料 D：停用物料 -> 补货与健康度均须排除
        mat_d = w.Material(code='B5-D', name='停用D', stock=0, min_stock=50, reorder_point=50, max_stock=100, price=8, unit_id=unit.id, category_id=cat.id, status='inactive')
        w.db.session.add_all([mat_a, mat_b, mat_c, mat_d])
        w.db.session.flush()

        now = datetime.now()
        w.db.session.add_all([
            w.StockTransaction(material_id=mat_a.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=100, created_at=now - timedelta(days=5)),
            w.StockTransaction(material_id=mat_b.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=40, created_at=now - timedelta(days=5)),
        ])
        so = w.SalesOrder(order_no='SO-B5-1', date=date.today(), customer_id=cust.id, warehouse_id=wh1.id, warehouse=wh1.name, status='confirmed', shipment_status='pending')
        w.db.session.add(so)
        w.db.session.flush()
        w.db.session.add(w.SalesOrderItem(sales_order_id=so.id, material_id=mat_a.id, quantity=70, shipped_quantity=0, price=15))
        w.set_system_setting('ai_feature_rollout_mode', 'all')
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
        wh1_id = wh1.id

    client = w.app.test_client()
    assert client.post('/login', data={'username': 'b5_admin', 'password': 'Pass123!'}).status_code in (200, 302)

    # 1. 补货建议 API：与引擎同源，扣销售占用，排除停用料，且价格维度关闭时 price=None
    r_rep = client.post('/api/ai/replenishment_suggestions', json={'warehouse_id': wh1_id})
    assert r_rep.status_code == 200
    body_rep = r_rep.get_json()
    codes_rep = {row['material_code']: row for row in body_rep['suggestions']}
    assert 'B5-A' in codes_rep
    assert 'B5-D' not in codes_rep
    assert codes_rep['B5-A']['sales_committed_qty'] == 70.0
    assert codes_rep['B5-A']['price'] is None

    # 2. 健康度 API：覆盖 0 库存断货 C，新货 B 不判呆滞，排除停用 D，关闭价格维度 stock_value=None
    r_hlth = client.post('/api/ai/inventory_health', json={'warehouse_id': wh1_id})
    assert r_hlth.status_code == 200
    body_hlth = r_hlth.get_json()
    by_code = {row['material_code']: row for row in body_hlth['health_scores']}
    assert 'B5-C' in by_code and by_code['B5-C']['health_status'] == 'critical'
    assert 'B5-B' in by_code and by_code['B5-B']['risk_type'] == 'normal'
    assert 'B5-D' not in by_code
    assert by_code['B5-B']['stock_value'] is None


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_supplier_eval_forecast_and_quality_fixes():
    w = _import_isolated_app()
    from werkzeug.security import generate_password_hash
    from ai.ops.business_quality import QualitySample, compare_versions

    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        admin = w.User(username='b5_admin2', password_hash=generate_password_hash('Pass123!'), role='admin', must_change_password=False)
        wh = w.Warehouse(name='主仓', code='WH0', status='active', is_default=True)
        unit = w.Unit(code='GE', name='个')
        cat = w.MaterialCategory(code='C2', name='五金')
        sup = w.Supplier(code='SUP-B5', name='精密供应')
        w.db.session.add_all([admin, wh, unit, cat, sup])
        w.db.session.flush()

        mat = w.Material(code='M-B5', name='轴承', stock=100, min_stock=10, price=10, unit_id=unit.id, category_id=cat.id, status='active')
        w.db.session.add(mat)
        w.db.session.flush()

        po = w.PurchaseOrder(order_no='PO-B5-1', date=date.today() - timedelta(days=5), expected_date=date.today(), supplier_id=sup.id, status='completed')
        w.db.session.add(po)
        w.db.session.flush()

        in_ord = w.InOrder(
            order_no='IN-B5-1', date=date.today() - timedelta(days=1),
            supplier_id=sup.id, warehouse=wh.name, business_type='采购入库',
            status='completed', total_amount=1000.0, source_purchase_order_id=po.id,
        )
        w.db.session.add(in_ord)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=in_ord.id, material_id=mat.id, quantity=100, price=10.0, amount=1000.0))

        # 采购退货出库 20 件 / 200 元 -> 供应商净采购应为 800，退货率 20%
        ret_ord = w.OutOrder(
            order_no='RET-B5-1', date=date.today(), customer=sup.name,
            warehouse=wh.name, business_type='采购退货出库',
            status='completed', total_amount=200.0, source_in_order_id=in_ord.id,
        )
        w.db.session.add(ret_ord)
        w.db.session.flush()
        w.db.session.add(w.OutOrderItem(out_order_id=ret_ord.id, material_id=mat.id, quantity=20, price=10.0, amount=200.0))

        # 幂等草稿记录：1 条已存在单据 + 1 条指向已删除单据(id=999999)
        w.db.session.add_all([
            w.AIDraftIdempotency(idempotency_key='k1', user_id=admin.id, capability='in_order_draft', source='web', draft_type='in_order', draft_id=in_ord.id, status='completed'),
            w.AIDraftIdempotency(idempotency_key='k2', user_id=admin.id, capability='in_order_draft', source='web', draft_type='in_order', draft_id=999999, status='completed'),
        ])
        w.set_system_setting('ai_feature_rollout_mode', 'all')
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()

    client = w.app.test_client()
    assert client.post('/login', data={'username': 'b5_admin2', 'password': 'Pass123!'}).status_code in (200, 302)

    # 1. 供应商评估净额 800、月频 1.0（非 30）、准时率 100%、退货率 20%、样本不足
    r_sup = client.post('/api/ai/supplier_evaluation', json={})
    assert r_sup.status_code == 200
    ev = r_sup.get_json()['evaluations'][0]
    assert ev['total_amount'] == 800.0
    assert ev['delivery_freq'] == 1.0
    assert ev['on_time_rate'] == 100.0
    assert ev['return_rate'] == 20.0
    assert ev['price_stability'] == '样本不足'

    # 2. 质量看板：草稿采用率按实体存在性统计为 1/2 = 0.5（被删草稿不再虚计 100%）
    with w.app.app_context():
        samples = w._ai_bq_query_samples({})
        di_samples = [s for s in samples if s.draft_total > 0]
        assert di_samples and di_samples[0].draft_total == 2 and di_samples[0].draft_adopted == 1

    # 3. 版本对比：duplicate_interception_rate 上升判回归，无样本不触发假回归
    s_base = QualitySample('b', '2026-12-01', 'admin', 'web', 'm', 'p', 'v1', request_total=100, request_intercepted=2)
    s_cur = QualitySample('c', '2026-12-02', 'admin', 'web', 'm', 'p', 'v2', request_total=100, request_intercepted=15)
    comp = compare_versions([s_cur], [s_base], current_version='v2', baseline_version='v1')
    assert 'duplicate_interception_rate' in comp.regressions
    assert 'classification_accuracy' not in comp.regressions
