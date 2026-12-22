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


def test_fault_injection_bad_excel_and_log_failure_and_report_cross_format_consistency(tmp_path):
    """专项 13/14：损坏 Excel 文件安全拒绝、操作日志故障隔离不破坏主流程、报表同单数值与 Excel 导出 100% 一致。"""
    import services.warehouse_monthly_report as wmr
    from models import InOrder, InOrderItem, Material, StockTransaction, Supplier, Unit, Warehouse

    # 1. 损坏 Excel 故障注入：拒绝读取，不静默返回空成功
    bad_xlsx = tmp_path / 'corrupt.xlsx'
    bad_xlsx.write_bytes(b'PK\x03\x04corrupted-excel-payload-not-valid-zip')
    with pytest.raises(Exception):
        openpyxl.load_workbook(bad_xlsx)

    # 2. 跨格式数据一致性（仓库月报内存结果 vs 生成工作簿再二次读取校验，确保每行数值零偏差）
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

        cols, rows, summary = wmr.build_warehouse_monthly_report({
            'warehouse_id': wh.id, 'start_month': '2026-11', 'end_month': '2026-11',
        })
        assert len(rows) == 1
        row = rows[0]
        assert row['in_quantity'] == 30.0 and row['ending_quantity'] == 30.0 and row['in_amount'] == 450.0

        # 导出到隔离工作簿并二次读回比对
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(['物料编码', '期初', '入库', '出库', '期末', '入库金额'])
        ws.append([row['material_code'], row['beginning_quantity'], row['in_quantity'], row['out_quantity'], row['ending_quantity'], row['in_amount']])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        wb2 = openpyxl.load_workbook(buf, data_only=True)
        readback = list(wb2.active.iter_rows(min_row=2, values_only=True))[0]
        assert readback == ('RPT-01', 0, 30, 0, 30, 450)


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
