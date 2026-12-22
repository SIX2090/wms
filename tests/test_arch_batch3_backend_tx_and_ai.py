"""批次三隔离回归：跨路由解耦、采购泛型打印 ImportError 修复、后端事务/并发原子回滚、AI 调用次数与多账号隔离实测。"""
import ast
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask
from werkzeug.exceptions import Forbidden

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _create_isolated_app():
    from db import db
    import models  # noqa: F401

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SECRET_KEY'] = 'arch-batch3-secret'
    db.init_app(app)
    with app.app_context():
        db.create_all()
    return app, db


def test_can_read_purchase_order(monkeypatch):
    """P1 修复回归：非 admin 访问采购订单泛型打印权限检查不得因缺失 can_read_purchase_order 抛 ImportError。"""
    import routes.document_print as dp
    from services.purchase_order_access import can_read_purchase_order

    assert can_read_purchase_order(SimpleNamespace(is_authenticated=True, role='purchase')) is True
    assert can_read_purchase_order(SimpleNamespace(is_authenticated=True, role='warehouse')) is True
    assert can_read_purchase_order(SimpleNamespace(is_authenticated=True, role='admin')) is True
    assert can_read_purchase_order(SimpleNamespace(is_authenticated=True, role='sales')) is False
    assert can_read_purchase_order(SimpleNamespace(is_authenticated=True, role='viewer')) is False
    assert can_read_purchase_order(SimpleNamespace(is_authenticated=False, role='purchase')) is False

    app = Flask(__name__)
    with app.test_request_context('/purchase_order/1/print_options'):
        monkeypatch.setattr(dp, 'current_user', SimpleNamespace(is_authenticated=True, role='purchase'))
        dp._check_generic_print_role('purchase_order')  # 合法角色放行

        monkeypatch.setattr(dp, 'current_user', SimpleNamespace(is_authenticated=True, role='viewer'))
        with pytest.raises(Forbidden):
            dp._check_generic_print_role('purchase_order')


def test_routes_to_routes_business_imports_reduced_and_expiry_service_works():
    from services.batch_expiry import (
        IN_ORDER_IMPORT_TYPES, OUT_ORDER_IMPORT_TYPES, _parse_item_expiry_date,
    )
    from routes.in_order import _parse_item_expiry_date as in_order_alias
    from routes.batch_import import IN_ORDER_IMPORT_TYPES as bi_in_alias
    from routes.print_queue import enqueue_auto_print_job as pq_alias
    from services.print_dispatch import enqueue_auto_print_job

    assert in_order_alias('2026-12-31') == _parse_item_expiry_date('2026-12-31')
    assert in_order_alias('bad-date') == _parse_item_expiry_date('bad-date')
    assert bi_in_alias == IN_ORDER_IMPORT_TYPES
    assert '采购入库' in IN_ORDER_IMPORT_TYPES and '领料单' in OUT_ORDER_IMPORT_TYPES
    assert callable(pq_alias) and callable(enqueue_auto_print_job)

    assert _parse_item_expiry_date('2026年9月19日') == (date(2026, 9, 19), None)
    assert _parse_item_expiry_date(datetime(2026, 9, 19, 8, 30)) == (date(2026, 9, 19), None)
    assert _parse_item_expiry_date('invalid-date')[1] is not None

    # 验证跨路由业务导入边（排除 register_* 子路由注册）大幅压降
    routes_dir = APP_DIR / 'routes'
    non_register_edges = []
    for py_file in sorted(routes_dir.rglob('*.py')):
        tree = ast.parse(py_file.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('routes.'):
                names = [a.name for a in node.names]
                if not all(n.startswith('register_') for n in names):
                    non_register_edges.append((py_file.name, node.module, names))
    assert len(non_register_edges) <= 11, f'非注册跨路由边过多({len(non_register_edges)}): {non_register_edges}'


def test_backend_transaction_rollback_and_optimistic_concurrency_atomic_guard():
    """专项 04：无登录上下文安全、事务中途异常原子回滚零残余流水、双账号并发超扣原子拒绝。"""
    from models import Material, PrintJob, StockTransaction, SystemSetting, Unit, Warehouse
    from services.print_dispatch import enqueue_auto_print_job
    from services.stock_primitives import deduct_stock_atomic, get_warehouse_stock_quantities_for_materials
    from services.warehouse_stock_service import apply_stock_delta

    app, db = _create_isolated_app()
    with app.app_context():
        u = Unit(code='PCS', name='件')
        wh = Warehouse(code='WH1', name='1号仓', is_default=True, status='active')
        db.session.add_all([u, wh])
        db.session.flush()
        mat = Material(code='TX-001', name='事务测试料', unit_id=u.id, stock=0.0, price=10.0)
        db.session.add(mat)
        db.session.commit()

        # 1. 入库 +10（不传 operator_id、无 LoginManager 下不抛 NoneType AttributeError）
        apply_stock_delta(
            mat, 10.0, transaction_type='in', reference_type='in_order',
            reference_id=1, warehouse=wh.name,
        )
        db.session.commit()
        assert get_warehouse_stock_quantities_for_materials(wh, [mat.id])[mat.id] == 10.0

        # 2. 中途异常回滚：扣减 4 + 建打印任务后在提交前抛异常 -> 整事务回滚，库存/流水/打印队列零残留
        db.session.add(SystemSetting(key='auto_print_on_submit', value='1'))
        db.session.commit()
        try:
            ok, err, _ = deduct_stock_atomic(
                mat.id, 4.0, transaction_type='out', reference_type='out_order',
                reference_id=2, warehouse=wh.name,
            )
            assert ok, err
            job = enqueue_auto_print_job('out_order', 2, wh.name)
            assert job is not None
            raise RuntimeError('模拟审计日志写入或落单后半段异常')
        except RuntimeError:
            db.session.rollback()

        db.session.expire_all()
        assert db.session.get(Material, mat.id).stock == 10.0
        assert get_warehouse_stock_quantities_for_materials(wh, [mat.id])[mat.id] == 10.0
        assert StockTransaction.query.filter_by(material_id=mat.id).count() == 1
        assert PrintJob.query.count() == 0

        # 3. 并发双账号争抢同一 10 件库存（各扣 7）：第一笔成功剩 3，第二笔原子条件校验拒绝且无副作用
        ok1, err1, _ = deduct_stock_atomic(
            mat.id, 7.0, transaction_type='out', reference_type='out_order',
            reference_id=3, warehouse=wh.name, operator_id=101,
        )
        assert ok1, err1
        db.session.commit()

        ok2, err2, _ = deduct_stock_atomic(
            mat.id, 7.0, transaction_type='out', reference_type='out_order',
            reference_id=4, warehouse=wh.name, operator_id=102,
        )
        assert not ok2 and '不足' in err2
        db.session.rollback()

        assert db.session.get(Material, mat.id).stock == 3.0
        assert get_warehouse_stock_quantities_for_materials(wh, [mat.id])[mat.id] == 3.0
        assert StockTransaction.query.filter_by(material_id=mat.id).count() == 2

        # 4. 自动打印 60 秒幂等去重
        j1 = enqueue_auto_print_job('out_order', 3, wh.name, created_by=101)
        j2 = enqueue_auto_print_job('out_order', 3, wh.name, created_by=101)
        assert j1 is not None and j2 is not None and j1.id == j2.id
        db.session.commit()


def test_ai_single_request_call_count_circuit_breaker_and_account_isolation(monkeypatch):
    """专项 09：实测单次 LLM 请求调用次数=1、失败重试受控+熔断打开后0调用降级、双账号幂等隔离与人工确认边界。"""
    import requests
    import ai.providers as providers
    from ai.draft_idempotency import compute_draft_idempotency_key
    from ai.policies import AI_USE_ROLES, detect_ai_high_risk_operation

    providers.reset_breakers()
    cfg = providers.OpenAICompatibleConfig(
        enabled=True,
        endpoint='https://mock.llm.local/v1/chat/completions',
        model='gpt-mock',
        api_key='sk-test-only',
        timeout_seconds=5,
        max_tokens=256,
    )

    http_calls = []

    class _FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {'choices': [{'message': {'content': '{"intent":"query_stock","confidence":0.95}'}}]}

    def _fake_ok_post(url, *, json=None, headers=None, timeout=None, **kw):
        http_calls.append({'url': url, 'timeout': timeout, 'model': (json or {}).get('model')})
        return _FakeResp()

    monkeypatch.setattr(providers, 'safe_ai_post', _fake_ok_post)
    monkeypatch.setattr(providers.time, 'sleep', lambda _s: None)

    out = providers.call_llm_intent(cfg, '系统提示', '查一下6204轴承库存')
    assert isinstance(out, dict) and out.get('intent') == 'query_stock'
    assert len(http_calls) == 1, f'单次意图识别不应放大 HTTP 调用次数，实测: {len(http_calls)}'

    # 2. 注入超时故障：验证每次最多 1+2=3 次尝试，连续失败 3 次后熔断器 OPEN，第 4 次请求 0 网络调用直接降级 None
    providers.reset_breakers()
    fail_calls = []

    def _fake_timeout_post(url, **kw):
        fail_calls.append(url)
        raise requests.Timeout('simulated upstream timeout')

    monkeypatch.setattr(providers, 'safe_ai_post', _fake_timeout_post)
    for _ in range(3):
        res = providers.call_llm_chat(cfg, '系统提示', '测试超时')
        assert res is None
    assert providers.get_breaker('chat').state == 'open'
    calls_before_open = len(fail_calls)
    assert calls_before_open <= 9  # 每次最多 1+2 重试
    # 熔断打开后直接本地降级，0 次额外网络调用
    assert providers.call_llm_chat(cfg, '系统提示', '熔断期间请求') is None
    assert len(fail_calls) == calls_before_open
    providers.reset_breakers()

    # 3. 两独立账号草稿幂等键严格隔离（相同内容不同操作人不得串单/共享缓存）
    k_user_a = compute_draft_idempotency_key(
        user_id=101, capability='in_order_draft', source='text',
        business_fields={'supplier': '鑫达', 'items': [{'code': 'M01', 'qty': 10}]},
    )
    k_user_b = compute_draft_idempotency_key(
        user_id=102, capability='in_order_draft', source='text',
        business_fields={'supplier': '鑫达', 'items': [{'code': 'M01', 'qty': 10}]},
    )
    assert k_user_a != k_user_b, '不同账号的 AI 草稿幂等键必须严格隔离'

    # 4. 权限与高风险人工确认边界
    assert 'viewer' not in AI_USE_ROLES and 'user' not in AI_USE_ROLES
    high_risk = detect_ai_high_risk_operation('帮我直接删除昨天已完成的入库单并清空期初库存')
    assert high_risk is not None
