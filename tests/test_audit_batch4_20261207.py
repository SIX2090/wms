"""2026-12-07 全面审计整改批 4 专项回归测试（AUD-023/024/025/026/033/034/035/036）。"""

from __future__ import annotations

import io
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import openpyxl
import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'testing')
    monkeypatch.setenv('WMS_NO_DB_TOUCH', '1')
    monkeypatch.setenv('WMS_SECRET_KEY', 'test-secret-batch4-only')
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///:memory:')

    import app as app_mod

    app_mod.app.config['TESTING'] = True
    app_mod.app.config['WTF_CSRF_ENABLED'] = False
    app_mod.app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'

    with app_mod.app.app_context():
        app_mod.db.drop_all()
        app_mod.db.create_all()
        yield app_mod
        app_mod.db.session.remove()
        app_mod.db.drop_all()


# ---------------------------------------------------------------------------
# AUD-023: 打印模板编辑器删行合并区上移 + 并发乐观锁 409 + 审计
# ---------------------------------------------------------------------------

def test_aud023_delete_row_shifts_below_merged_cells_accurately(tmp_path):
    """删除上方行时，位于被删行下方的既有合并区必须精准上移，不残留错位合并区。"""
    import print_fill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Sheet1'
    ws['A1'] = '标题'
    ws['A2'] = '待删除行'
    ws['A3'] = '保留行3'
    ws['A4'] = '保留行4'
    ws['A5'] = '下方合并文本'
    ws.merge_cells('A5:C6')
    src = tmp_path / 'tpl_merge.xlsx'
    wb.save(src)

    out_buf = print_fill.apply_print_template_grid(
        str(src),
        [{'name': 'Sheet1', 'del_rows': [2], 'cells': [], 'merges': [], 'unmerges': []}],
    )
    out_wb = openpyxl.load_workbook(out_buf)
    out_ws = out_wb['Sheet1']
    merged_ranges = {str(r) for r in out_ws.merged_cells.ranges}
    assert merged_ranges == {'A4:C5'}, f'删第2行后 A5:C6 应精准上移到 A4:C5，实际: {merged_ranges}'
    assert out_ws['A4'].value == '下方合并文本'


def test_aud023_template_editor_optimistic_lock_returns_409_and_writes_audit(isolated_app, tmp_path, monkeypatch):
    """并发保存同一打印模板时，过期 expected_revision 返回 409，成功保存记录审计并更新 revision。"""
    app_mod = isolated_app
    db = app_mod.db
    User = app_mod.User
    InOrderPrintTemplate = app_mod.InOrderPrintTemplate
    OperationAudit = app_mod.OperationAudit

    from werkzeug.security import generate_password_hash
    admin = User(username='admin_b4', role='admin', password_hash=generate_password_hash('Pass!123456'))
    db.session.add(admin)
    db.session.flush()

    monkeypatch.setattr(app_mod.app, 'static_folder', str(tmp_path))
    tpl_dir = tmp_path / 'uploads' / 'print_templates'
    tpl_dir.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix='test_aud023_', suffix='.xlsx', dir=str(tpl_dir))
    os.close(fd)
    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Sheet1'
        ws['A1'] = '初始标题'
        wb.save(raw_path)
        wb.close()

        rel_url = f'/static/uploads/print_templates/{os.path.basename(raw_path)}'
        tpl = InOrderPrintTemplate(
            name='测试并发模板',
            excel_template_path=rel_url,
            is_default=False,
        )
        db.session.add(tpl)
        db.session.commit()

        client = app_mod.app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = str(admin.id)
            sess['_fresh'] = True

        r_get = client.get(f'/in_order_print_template/{tpl.id}/grid')
        assert r_get.status_code == 200
        data = r_get.get_json()
        rev1 = data.get('revision')
        assert rev1, 'GET /grid 必须返回 revision 供前端并发校验'

        payload_ok = {
            'expected_revision': rev1,
            'sheets': [{
                'name': 'Sheet1',
                'upserts': [[1, 1, '第一次修改标题']],
            }],
        }
        r_save1 = client.post(f'/in_order_print_template/{tpl.id}/grid', json=payload_ok)
        assert r_save1.status_code == 200, r_save1.get_json()
        rev2 = r_save1.get_json().get('revision')
        assert rev2 and rev2 != rev1

        # 使用过期的 rev1 并发提交必须被 409 拦截，且不能覆盖文件内容
        payload_stale = {
            'expected_revision': rev1,
            'sheets': [{
                'name': 'Sheet1',
                'upserts': [[1, 1, '过期覆盖内容']],
            }],
        }
        r_save2 = client.post(f'/in_order_print_template/{tpl.id}/grid', json=payload_stale)
        assert r_save2.status_code == 409

        wb_after = openpyxl.load_workbook(io.BytesIO(Path(raw_path).read_bytes()))
        try:
            assert wb_after['Sheet1']['A1'].value == '第一次修改标题'
        finally:
            wb_after.close()

        audit_row = OperationAudit.query.filter_by(
            operation='edit_print_template',
            target_id=tpl.id,
        ).first()
        assert audit_row is not None
    finally:
        import gc
        gc.collect()
        if os.path.exists(raw_path):
            try:
                os.remove(raw_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# AUD-024: Excel 批量导入 read_only+data_only、精准列映射与期初行数上限
# ---------------------------------------------------------------------------

def test_aud024_import_routes_use_read_only_data_only_and_exact_column_priority():
    """批量导入路由全部使用 read_only=True, data_only=True，避免公式读成字符串与列误覆盖。"""
    batch_src = (APP_DIR / 'routes' / 'batch_import.py').read_text(encoding='utf-8')
    unit_src = (APP_DIR / 'routes' / 'unit_supplier_import.py').read_text(encoding='utf-8')

    assert 'load_workbook(' in batch_src
    assert 'load_workbook(' in unit_src
    for src_name, src in [('batch_import.py', batch_src), ('unit_supplier_import.py', unit_src)]:
        # 不得残留不带 read_only=True, data_only=True 的 load_workbook 调用
        for line in src.splitlines():
            if 'load_workbook(' in line and not line.strip().startswith('#') and 'def ' not in line and 'import ' not in line:
                assert 'read_only=True' in line and 'data_only=True' in line, (
                    f'{src_name} 存在未启用 read_only=True, data_only=True 的调用: {line}'
                )

    # 期初导入必须校验 import_max_rows() 上限
    assert 'import_max_rows()' in batch_src
    # 物料编码/名称核心列优先精确匹配，防止被“仓库编码/供应商名称”覆盖
    assert "'物料编码'" in batch_src and "'仓库编码'" not in batch_src.split("col_map['material_code']")[0][-80:]


def test_aud024_opening_stock_import_rejects_rows_over_limit(isolated_app, monkeypatch):
    """期初批量导入超过 import_max_rows() 行数上限时必须返回 400 拦截。"""
    app_mod = isolated_app
    db = app_mod.db
    User = app_mod.User

    from werkzeug.security import generate_password_hash
    admin = User(username='admin_imp', role='admin', password_hash=generate_password_hash('Pass!123456'))
    db.session.add(admin)
    db.session.commit()

    from routes import batch_import
    monkeypatch.setattr(batch_import, 'import_max_rows', lambda: 2)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['物料编码', '物料名称', '仓库', '期初数量'])
    ws.append(['M001', '测试物料1', '默认仓', 10])
    ws.append(['M002', '测试物料2', '默认仓', 20])
    ws.append(['M003', '测试物料3', '默认仓', 30])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    client = app_mod.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(admin.id)
        sess['_fresh'] = True

    resp = client.post(
        '/opening_stock/import',
        data={'file': (buf, 'opening_too_many.xlsx')},
        content_type='multipart/form-data',
    )
    assert resp.status_code == 400
    body = resp.get_json() or {}
    assert '2' in (body.get('msg') or body.get('message') or str(body))


# ---------------------------------------------------------------------------
# AUD-025 / AUD-033 / AUD-034: 前端草稿防丢/防复活、样式裁切、colspan 与死模板清理
# ---------------------------------------------------------------------------

def test_aud025_033_034_frontend_contracts_and_dead_templates_removed():
    clipboard_js = (APP_DIR / 'static' / 'js' / 'document-grid-clipboard.js').read_text(encoding='utf-8')
    autosave_js = (APP_DIR / 'static' / 'js' / 'document-draft-autosave.js').read_text(encoding='utf-8')
    detail_css = (APP_DIR / 'static' / 'css' / 'order-detail.css').read_text(encoding='utf-8')
    opening_html = (APP_DIR / 'templates' / 'opening_stock.html').read_text(encoding='utf-8')
    in_order_html = (APP_DIR / 'templates' / 'in_order.html').read_text(encoding='utf-8')
    app_js = (APP_DIR / 'static' / 'js' / 'app.js').read_text(encoding='utf-8')
    editor_js = (APP_DIR / 'static' / 'js' / 'pages' / 'print-template-editor.js').read_text(encoding='utf-8')

    # AUD-025: 粘贴/删除行联动草稿保存 + 恢复时清理多余尾行
    assert 'activeDocumentDraft.scheduleSave' in clipboard_js
    assert 'const rowFloor = savedRows.length || 1;' in autosave_js
    assert 'while (body.rows.length > rowFloor)' in autosave_js
    # AUD-033: 拆分按钮组不加间距且外层容器不裁切下拉菜单
    assert 'inline-flex' in detail_css and 'overflow: visible' in detail_css
    # AUD-033: 期初表格列数与真实表头一致（13/12）
    header = opening_html.split('id="openingGrid"', 1)[1].split('</thead>', 1)[0]
    assert header.count('<th ') == 12
    assert 'LOCATION_ENABLED ? 12 : 11' in opening_html
    # AUD-033: 入库列表草稿编辑保留统一详情页与列表返回契约
    assert 'title="编辑"' in in_order_html
    # AUD-034: 列拖拽 MutationObserver 防全子树风暴与重入锁
    assert 'subtree: false' in app_js and '_reordering' in app_js
    # AUD-023: 前端传递 expected_revision
    assert 'expected_revision' in editor_js
    # AUD-034: 废弃死模板目录已物理删除
    assert not (APP_DIR / 'templates' / '_disabled_unused_20260506').exists()


# ---------------------------------------------------------------------------
# AUD-026: 20 张表显式索引 + SQLite EXPLAIN QUERY PLAN + 单据录入热数据上限
# ---------------------------------------------------------------------------

def test_aud026_explicit_indexes_used_by_sqlite_query_planner(isolated_app):
    """验证 20 张核心明细/审计/日志表已创建显式索引，且 SQLite 查询走 INDEX 而非全表 SCAN。"""
    app_mod = isolated_app
    db = app_mod.db

    expected_indexes = {
        'idx_login_log_user_time',
        'idx_login_log_time',
        'idx_api_token_user_revoked',
        'idx_op_audit_target',
        'idx_op_audit_time',
        'idx_op_audit_user_time',
        'idx_notification_type_target',
        'idx_notification_read_created',
        'idx_in_order_item_order',
        'idx_in_order_item_material',
        'idx_in_order_item_src_po_item',
        'idx_in_order_item_src_so_item',
        'idx_out_order_item_order',
        'idx_out_order_item_material',
        'idx_out_order_item_src_so_item',
        'idx_out_order_item_src_in_item',
        'idx_inv_check_item_check',
        'idx_inv_check_item_material',
        'idx_inv_check_scan_item_scan',
        'idx_inv_check_scan_item_material',
        'idx_subcontract_issue_item_issue',
        'idx_subcontract_issue_item_material',
        'idx_subcontract_receive_item_receive',
        'idx_subcontract_receive_item_material',
        'idx_subcontract_item_order',
        'idx_subcontract_item_material',
        'idx_bom_item_bom',
        'idx_bom_item_material',
        'idx_prod_req_item_req',
        'idx_prod_req_item_material',
        'idx_op_log_user_created',
        'idx_op_log_created',
        'idx_op_log_target',
        'idx_transfer_item_order',
        'idx_transfer_item_material',
        'idx_adjustment_item_order',
        'idx_adjustment_item_material',
        'idx_after_sale_item_order',
        'idx_after_sale_item_material',
        'idx_pr_item_req',
        'idx_pr_item_material',
        'idx_po_item_order',
        'idx_po_item_material',
        'idx_so_item_order',
        'idx_so_item_material',
    }

    rows = db.session.execute(
        text("SELECT name FROM sqlite_master WHERE type='index' AND name IS NOT NULL")
    ).fetchall()
    actual_indexes = {row[0] for row in rows}
    missing = expected_indexes - actual_indexes
    assert not missing, f'缺失预期数据库索引: {sorted(missing)}'

    # 验证代表性明细与日志查询走索引检索
    for sql in (
        'EXPLAIN QUERY PLAN SELECT * FROM in_order_item WHERE in_order_id = 1',
        'EXPLAIN QUERY PLAN SELECT * FROM out_order_item WHERE out_order_id = 1',
        'EXPLAIN QUERY PLAN SELECT * FROM sales_order_item WHERE sales_order_id = 1',
        'EXPLAIN QUERY PLAN SELECT * FROM login_log WHERE user_id = 1 ORDER BY login_time DESC',
    ):
        plan_lines = [str(r[-1]) for r in db.session.execute(text(sql)).fetchall()]
        joined = ' | '.join(plan_lines)
        assert 'USING INDEX' in joined or 'USING COVERING INDEX' in joined, (
            f'查询未命中索引: {sql} -> {joined}'
        )


def test_aud026_document_materials_json_enforces_limit_and_preserves_include_ids(isolated_app):
    """_document_materials_json 默认上限封顶，同时通过 include_ids 保障编辑旧单据不丢历史物料。"""
    app_mod = isolated_app
    db = app_mod.db
    Material = app_mod.Material

    mats = [Material(code=f'MAT{i:04d}', name=f'物料{i}') for i in range(12)]
    db.session.add_all(mats)
    db.session.commit()

    limited = app_mod._document_materials_json(limit=5)
    assert len(limited) == 5

    last_mat = mats[-1]
    with_extra = app_mod._document_materials_json(limit=5, include_ids=[last_mat.id])
    ids = {row['id'] for row in with_extra}
    assert len(with_extra) == 6
    assert last_mat.id in ids


# ---------------------------------------------------------------------------
# AUD-035: config_fingerprint 纳入 5 个核心业务开关
# ---------------------------------------------------------------------------

def test_aud035_config_fingerprint_reflects_core_business_flags(isolated_app):
    """修改核心业务开关（如 allow_negative_stock）后 config_fingerprint 必须发生确定性变化。"""
    app_mod = isolated_app
    from services.runtime_status import get_runtime_status

    app_mod.set_system_setting('allow_negative_stock', '0')
    fp1 = get_runtime_status()['config_fingerprint']

    app_mod.set_system_setting('allow_negative_stock', '1')
    fp2 = get_runtime_status()['config_fingerprint']

    assert fp1 and fp2 and fp1 != fp2, '业务开关变更后 config_fingerprint 必须变化'


# ---------------------------------------------------------------------------
# AUD-036: 运维就绪度每日自动巡检（含 A9 规范测试名 test_check_operations_readiness）
# ---------------------------------------------------------------------------

def test_check_operations_readiness(isolated_app, tmp_path, monkeypatch):
    """巡检复用 backup_scheduler.get_daily_backup_status()，覆盖全状态、坏记录、读取异常、恢复与同日去重。"""
    import json
    import backup_scheduler as bs
    from notifications import notification_manager

    app_mod = isolated_app
    Notification = app_mod.Notification
    status_file = tmp_path / bs.DAILY_STATUS_NAME
    monkeypatch.setenv('WMS_BACKUP_DIR', str(tmp_path))

    # 1. 状态文件缺失 -> unknown，写未读告警
    r_unknown = notification_manager.check_operations_readiness(minimum_free_bytes=1)
    assert r_unknown['checks']['backup'] == 'unknown'
    assert 'backup_unknown' in r_unknown['issues']
    rows = Notification.query.filter_by(type='operations_readiness').all()
    assert len(rows) == 1 and rows[0].is_read is False

    # 2. 状态文件损坏 -> unknown
    status_file.write_text('{corrupt-json', encoding='utf-8')
    r_corrupt = notification_manager.check_operations_readiness(minimum_free_bytes=1)
    assert r_corrupt['checks']['backup'] == 'unknown'
    assert 'backup_unknown' in r_corrupt['issues']

    # 3. 备份失败 -> failure + 未读告警
    now_iso = datetime.now().astimezone().isoformat()
    status_file.write_text(json.dumps({
        'state': 'failure', 'last_attempt': now_iso, 'last_success': None,
    }), encoding='utf-8')
    r_fail = notification_manager.check_operations_readiness(minimum_free_bytes=1)
    assert r_fail['checks']['backup'] == 'failure'
    assert 'backup_failure' in r_fail['issues']
    rows = Notification.query.filter_by(type='operations_readiness').all()
    assert len(rows) == 1 and rows[0].is_read is False and '告警' in rows[0].title

    # 4. 备份超 36 小时过期 -> stale + 同日去重更新
    stale_ts = (datetime.now().astimezone() - timedelta(hours=37)).isoformat()
    status_file.write_text(json.dumps({
        'state': 'success', 'last_attempt': stale_ts, 'last_success': stale_ts,
    }), encoding='utf-8')
    r_stale = notification_manager.check_operations_readiness(minimum_free_bytes=1)
    assert r_stale['checks']['backup'] == 'stale'
    assert 'backup_stale' in r_stale['issues']
    rows = Notification.query.filter_by(type='operations_readiness').all()
    assert len(rows) == 1 and rows[0].is_read is False

    # 5. 备份恢复正常 -> success + 同日记录更新为已读正常
    fresh_ts = datetime.now().astimezone().isoformat()
    status_file.write_text(json.dumps({
        'state': 'success', 'last_attempt': fresh_ts, 'last_success': fresh_ts,
    }), encoding='utf-8')
    r_ok = notification_manager.check_operations_readiness(minimum_free_bytes=1)
    assert r_ok['checks']['backup'] == 'success'
    assert r_ok['issues'] == []
    rows = Notification.query.filter_by(type='operations_readiness').all()
    assert len(rows) == 1 and rows[0].is_read is True

    # 6. 读取异常 -> 降级 unknown 不抛错
    monkeypatch.setattr(bs, 'get_daily_backup_status', lambda: (_ for _ in ()).throw(OSError('read error')))
    r_exc = notification_manager.check_operations_readiness(minimum_free_bytes=1)
    assert r_exc['checks']['backup'] == 'unknown'
    assert 'backup_unknown' in r_exc['issues']

    # 7. 确认每日巡检任务已挂载 check_operations_readiness
    notif_src = (APP_DIR / 'notifications.py').read_text(encoding='utf-8')
    assert "'check_operations_readiness'" in notif_src
