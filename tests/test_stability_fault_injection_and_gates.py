"""阶段六隔离综合测试：12 类稳定性故障注入、打印租约与报表跨格式一致性、启动与部署脚本核对、架构门禁与 A7(含 app/ai/)验证。"""
import io
import json
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _make_app(uri='sqlite:///:memory:'):
    from db import db
    import models  # noqa: F401

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = uri
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SECRET_KEY'] = 'stability-test'
    db.init_app(app)
    with app.app_context():
        db.create_all()
    return app, db


def test_print_lease_concurrency_stale_report_and_db_lock_fault_injection(tmp_path):
    """专项 13/14：打印租约原子认领防并发重复、过期/失配旧回报拒覆盖新任务、DB 锁故障降级回滚中文提示。"""
    import routes.print_queue as pq
    from models import PrintJob

    app, db = _make_app()
    with app.app_context():
        job = PrintJob(job_type='out_order', target_id=100, status='pending', copies=1)
        db.session.add(job)
        db.session.commit()

        # 1. 首次认领：获得独立 lease_token
        claimed1 = pq._claim_pending_job(PrintJob, workstation_id=None)
        assert claimed1 is not None and claimed1.status == 'printing' and claimed1.lease_token
        old_token = claimed1.lease_token

        # 2. 并发第二代理认领：无重复派打
        assert pq._claim_pending_job(PrintJob, workstation_id=None) is None

        # 3. 模拟超时被僵尸回收并由新代理重新认领，产生新租约
        claimed1.printing_started_at = datetime.now() - timedelta(minutes=10)
        db.session.commit()
        recovered = pq._recover_zombie_printing_jobs(workstation_id=None)
        assert recovered == 1
        claimed2 = pq._claim_pending_job(PrintJob, workstation_id=None)
        assert claimed2 is not None and claimed2.lease_token != old_token

        # 4. 旧代理拿过期旧租约回报：被精准拒绝，不得覆盖新认领任务
        assert pq._claim_result_matches(claimed2, old_token) is False
        assert pq._claim_result_matches(claimed2, '') is False
        assert pq._claim_result_matches(claimed2, claimed2.lease_token) is True

        # 5. DB 锁故障注入：回滚并返回中文 503 提示，不抛裸栈
        with app.test_request_context('/print_queue/1/done', method='POST'):
            resp, code = pq._migration_error_response(sqlite3.OperationalError('database is locked'))
            assert code == 503
            body = resp.get_json()
            assert body['status'] == 'error' and '打印队列忙' in body['msg']


def test_fault_injection_bad_excel_and_log_failure_and_report_cross_format_consistency(tmp_path, monkeypatch):
    """专项 13/14：调用真实 WMS 导入函数拒绝坏 Excel、操作日志 commit 失败回滚隔离不炸主流程、真实报表 Excel 导出与内存数据二次读回一致且关价隐价。"""
    import core.audit as audit_mod
    import doc_print_excel as dpe
    import services.import_rows as import_rows
    import services.warehouse_monthly_report as wmr
    from models import InOrder, InOrderItem, Material, StockTransaction, Supplier, Unit, Warehouse

    # 1. 坏 Excel 与非法扩展名故障注入：走真实 WMS services.import_rows._read_import_sheet 校验
    class _FakeUpload(io.BytesIO):
        def __init__(self, data: bytes, filename: str):
            super().__init__(data)
            self.filename = filename

    with pytest.raises(ValueError) as ext_err:
        import_rows._read_import_sheet(_FakeUpload(b'not-excel', 'evil.txt'), {'code': ['编码']})
    assert 'Excel' in str(ext_err.value) or '格式' in str(ext_err.value) or '支持' in str(ext_err.value)

    with pytest.raises(Exception):
        import_rows._read_import_sheet(
            _FakeUpload(b'PK\x03\x04corrupted-excel-payload-not-valid-zip', 'corrupt.xlsx'),
            {'code': ['编码']},
        )

    # 2. 操作日志写入失败故障隔离：走真实 core.audit.log_operation，commit 异常时安全回滚、绝不中断主流程
    app, db = _make_app()
    with app.app_context():
        u = Unit(code='PCS', name='件')
        s = Supplier(code='S1', name='稳健供应商')
        wh = Warehouse(code='WH1', name='主仓', is_default=True, status='active')
        db.session.add_all([u, s, wh])
        db.session.flush()
        m = Material(code='RPT-01', name='报表一致性件', unit_id=u.id, supplier_id=s.id, price=15.0, stock=30.0)
        db.session.add(m)
        db.session.flush()
        order = InOrder(order_no='IN-RPT-1', warehouse=wh.name, business_type='采购入库', status='completed', date=date(2026, 11, 8))
        db.session.add(order)
        db.session.flush()
        db.session.add(InOrderItem(in_order_id=order.id, material_id=m.id, quantity=30.0, price=15.0, amount=450.0))
        db.session.add(StockTransaction(
            material_id=m.id, warehouse_id=wh.id, location=wh.name,
            transaction_type='in', quantity=30.0, reference_type='in_order', reference_id=order.id,
            created_at=datetime(2026, 11, 8, 10, 0, 0),
        ))
        db.session.commit()

        rollback_called = []
        orig_commit = db.session.commit
        orig_rollback = db.session.rollback

        def _failing_commit():
            raise RuntimeError('simulated audit log db lock')

        def _tracking_rollback():
            rollback_called.append(True)
            return orig_rollback()

        fake_actor = SimpleNamespace(id=1, username='admin', role='admin', is_authenticated=True)
        monkeypatch.setattr(audit_mod, 'current_user', fake_actor)
        monkeypatch.setattr(db.session, 'commit', _failing_commit)
        monkeypatch.setattr(db.session, 'rollback', _tracking_rollback)
        with app.test_request_context('/in_order/1/complete', method='POST'):
            # 不得抛出异常中断主业务，且必须回滚脏会话
            audit_mod.log_operation('完成入库单', 'IN-RPT-1', target_type='in_order', target_id=order.id, commit=True)
        assert rollback_called == [True]
        monkeypatch.setattr(db.session, 'commit', orig_commit)
        monkeypatch.setattr(db.session, 'rollback', orig_rollback)

        # 3. 跨格式数据一致性：走真实 WMS 报表服务 + doc_print_excel.render_report_excel_print 开/关价二次读回核对
        cols, rows, summary = wmr.build_warehouse_monthly_report({
            'warehouse_id': wh.id, 'start_month': '2026-11', 'end_month': '2026-11',
        })
        assert len(rows) == 1
        row = rows[0]
        assert row['in_quantity'] == 30.0 and row['ending_quantity'] == 30.0 and row['in_amount'] == 450.0

        static_root = tmp_path / 'static'
        static_root.mkdir()
        res_priced = dpe.render_report_excel_print(
            'warehouse_monthly', '仓库月报', cols, rows,
            static_folder=str(static_root), include_prices=True,
        )
        assert res_priced is not None
        out_priced, fn_priced, _tpl_priced = res_priced
        assert fn_priced.endswith('.xlsx')
        wb_priced = openpyxl.load_workbook(out_priced, data_only=True)
        flat_priced = [
            cell
            for r_vals in wb_priced.active.iter_rows(values_only=True)
            for cell in r_vals if cell is not None
        ]
        assert 'RPT-01' in flat_priced
        assert any(isinstance(v, (int, float)) and abs(float(v) - 30.0) < 1e-6 for v in flat_priced)
        assert any(isinstance(v, (int, float)) and abs(float(v) - 450.0) < 1e-6 for v in flat_priced)

        # 关价导出：保留物料与数量，严格剔除金额 450.0
        res_unpriced = dpe.render_report_excel_print(
            'warehouse_monthly', '仓库月报', cols, rows,
            static_folder=str(static_root), include_prices=False,
        )
        assert res_unpriced is not None
        out_unpriced, _fn_unpriced, _tpl_unpriced = res_unpriced
        wb_unpriced = openpyxl.load_workbook(out_unpriced, data_only=True)
        flat_unpriced = [
            cell
            for r_vals in wb_unpriced.active.iter_rows(values_only=True)
            for cell in r_vals if cell is not None
        ]
        assert 'RPT-01' in flat_unpriced
        assert any(isinstance(v, (int, float)) and abs(float(v) - 30.0) < 1e-6 for v in flat_unpriced)
        assert not any(isinstance(v, (int, float)) and abs(float(v) - 450.0) < 1e-6 for v in flat_unpriced)
        assert '入库金额' not in [str(v) for v in flat_unpriced]


def test_deploy_cloud_portable_python_path_matches_installer_and_architecture_gate_passes():
    """专项 02/16/17：deploy_cloud.bat 兼容 runtime\\Python311 便携安装路径；架构门禁与 A7(含 app/ai/) 全量通过。"""
    deploy_src = (ROOT / 'deploy_cloud.bat').read_text(encoding='utf-8')
    install_src = (ROOT / 'install_portable_python.bat').read_text(encoding='utf-8')
    assert r'runtime\Python311' in install_src
    assert r'%INSTALL_DIR%\runtime\Python311\python.exe' in deploy_src
    assert r'%INSTALL_DIR%\python\python.exe' in deploy_src

    # 架构门禁全绿
    r_arch = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'lint_architecture.py'), '--full-gate'],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert r_arch.returncode == 0, r_arch.stdout + r_arch.stderr

    # A7 含 app/ai/ 全量零违规
    r_a7 = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'lint_wms_rules.py'), '--rule', 'a7'],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert r_a7.returncode == 0, r_a7.stdout + r_a7.stderr

    # 确认 Android 三大类高内聚子模块已拆出
    android_java = ROOT / 'app' / 'android-native-wms' / 'app' / 'src' / 'main' / 'java' / 'com' / 'factory' / 'wms'
    assert (android_java / 'ui' / 'screens' / 'ScanDialogs.kt').is_file()
    assert (android_java / 'ui' / 'viewmodel' / 'scan' / 'ScanSessionModels.kt').is_file()
    assert (android_java / 'data' / 'repository' / 'WmsRepositoryMappers.kt').is_file()
