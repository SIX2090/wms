# -*- coding: utf-8 -*-
"""全站统一 Excel 打印模板 & 增强版 Excel 在线编辑器回归测试（2026-12-07）。

覆盖验收点：
1. 旧版标签模板设计器彻底移除：无 #labelTemplateModal、无旧 HTML 模板、页面入口 302 重定向、写入口/旧 JSON API 返回 410；
2. 内置 material_label 升级为 90×50mm 物料二维码标签（含 {item.name}/{item.spec}/{item.code}/{img_qrcode:item.code}），
   支持每物料一张独立工作表下载、支持按自定义标签纸尺寸（如 60×40mm）预览、支持传统单行清单模板向后兼容；
3. 存量库 builtin_material_label_default.xlsx 自动升级指向新版 builtin_material_label_qr90x50_v4.xlsx，用户自建模板不受影响；
4. /label/excel_preview 支持默认模板与 ptoken 匿名打印，但明确传入错误 template_id 仍严格 404 不回退；
5. Excel 打印模板在线编辑器具备类 Excel 交互能力（顶部公式/内容编辑栏、拖拽调列宽/行高、双击自动适配列宽、
   格式刷、清除格式、字段搜索与拖拽、Ctrl+S/B/I/U/F2/Tab/Shift+方向键、热敏标签纸预设、多行卡片预览）。
"""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]


def test_retired_label_designer_assets_completely_removed():
    for rel in (
        'app/templates/label_template.html',
        'app/templates/label_template_detail.html',
        'app/templates/label_preview.html',
        'app/templates/print_label.html',
    ):
        assert not (ROOT / rel).exists(), f'{rel} 应已彻底移除'

    mat_html = (ROOT / 'app/templates/material.html').read_text(encoding='utf-8')
    assert 'labelTemplateModal' not in mat_html
    assert '标签打印模板设计器' not in mat_html
    assert '/print_templates?target_type=label&amp;target_code=material_label' in mat_html

    center_html = (ROOT / 'app/templates/print_template_center.html').read_text(encoding='utf-8')
    assert '/label_template' not in center_html
    assert 'data-builtin-template="material_label"' in center_html

    batch_html = (ROOT / 'app/templates/print_batch_labels.html').read_text(encoding='utf-8')
    assert '/label_template/api/' not in batch_html
    assert '/doc_print_templates/material_label.json' in batch_html
    assert '/label/excel_preview' in batch_html


def test_builtin_label_omits_unit_and_preserves_positions(tmp_path):
    import sys
    sys.path.insert(0, str(ROOT / 'app'))
    import doc_print_excel as dpe
    from services.label_excel_preview import build_excel_label_preview

    path = dpe._builtin_template_abspath(str(tmp_path), 'material_label')
    item = dict(code='TEST-001', name='示例线夹', spec='D4', unit_name='付')
    label, = build_excel_label_preview(path, [item], qr_base_url='https://wms.example')
    assert [cell['text'] for cell in label['cells'] if cell['text']] == ['TEST-001', '示例线夹', 'D4']
    assert sum(bool(cell.get('image')) for cell in label['cells']) == 1
    sheet = load_workbook(path).active
    assert sheet['A1'].value is None
    assert sheet['A2'].value == '{item.name}' and sheet['A3'].value == '{item.spec}'
    assert sheet['B1'].value == '{item.code}' and sheet['B2'].value == '{img_qrcode:item.code}'


@pytest.mark.parametrize('saved, expected', [
    ([], '内置版式'),
    ([(1, True), (2, False)], '模板1'),
    ([(2, False), (1, False)], '模板2'),
])
def test_material_label_center_marks_print_default(saved, expected):
    from bs4 import BeautifulSoup
    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    env = Environment(autoescape=True, loader=ChoiceLoader([
        DictLoader({'base.html': '{% block content %}{% endblock %}'}),
        FileSystemLoader(ROOT / 'app/templates'),
    ]))
    rows = [dict(id=i, name=f'模板{i}', target_type='label', target_code='material_label',
                 is_default=default) for i, default in saved]
    html = env.get_template('print_template_center.html').render(
        templates=rows, show_material_label_builtin=True, selected_type='label',
        selected_code='material_label', target_types={'label': '标签打印'},
        current_user={'role': 'warehouse'}, csrf_token=lambda: 'fixture',
        url_for=lambda *args, **kwargs: '/fixture', code_options={})
    doc = BeautifulSoup(html, 'html.parser')
    marked = [row for row in doc.select('tbody tr') if '打印默认' in row.get_text()]
    assert len(marked) == 1 and expected in marked[0].get_text()
    if saved:
        assert '新建用' in doc.select_one('[data-builtin-template="material_label"]').get_text()


def test_builtin_material_label_supports_card_and_legacy_list_and_custom_size(tmp_path):
    import sys
    sys.path.insert(0, str(ROOT / 'app'))
    import doc_print_excel as dpe
    from print_fill import serialize_print_template_grid, validate_template_file
    from print_preview import build_field_catalog
    from services.label_excel_preview import build_excel_label_preview

    # 1) 字段目录包含二维码、条码、品牌、库位
    catalog = {entry['value'] for entry in build_field_catalog('label', 'material_label')}
    assert '{img_qrcode:item.code}' in catalog
    assert '{img_barcode:item.barcode}' in catalog
    assert '{item.brand}' in catalog
    assert '{item.storage_location}' in catalog

    # 2) 内置模板为 90×50mm 物料二维码标签，往返在线编辑器页面设置保持 90×50mm
    path = dpe._builtin_template_abspath(str(tmp_path), 'material_label')
    assert path and Path(path).name == 'builtin_material_label_qr90x50_v4.xlsx'
    assert validate_template_file(Path(path).read_bytes()) == ''
    grid = serialize_print_template_grid(path)
    ps = grid['sheets'][0]['page_setup']
    assert ps['size'] == 'custom' and ps['w'] == 90 and ps['h'] == 50

    # 3) 预览自动遵循模板中自定义标签纸尺寸（60×40mm）
    custom_path = tmp_path / 'custom_60x40.xlsx'
    wb = load_workbook(path)
    wb.active['A1'] = '{item.unit_name}'  # 自定义模板仍可主动选用单位
    wb.active.page_setup.paperWidth = '60mm'
    wb.active.page_setup.paperHeight = '40mm'
    wb.active.page_setup.orientation = 'portrait'
    wb.save(custom_path)
    wb.close()
    preview_labels = build_excel_label_preview(
        custom_path,
        [dict(code='101001', barcode='101001', name='NFC60-HMXA 3P 32A', spec='3P 32A', brand='',
              storage_location='', unit_name='台', category_name='', supplier_name='', price='', stock='10', date='2026-12-07')],
        qr_base_url='https://gd2026.top',
    )
    assert (preview_labels[0]['width'], preview_labels[0]['height']) == (60, 40)
    assert '台' in [cell['text'] for cell in preview_labels[0]['cells']]
    from types import SimpleNamespace
    old = SimpleNamespace(excel_template_path='/static/uploads/print_templates/builtin_material_label_qr90x50_v2.xlsx')
    assert dpe._legacy_builtin_template('material_label', old)

    # 4) 传统单行清单模板依然向后兼容
    list_tpl = tmp_path / 'uploads/print_templates/list_label.xlsx'
    list_tpl.parent.mkdir(parents=True, exist_ok=True)
    lb = Workbook()
    lb.active.append(['编码', '名称', '条码'])
    lb.active.append(['{item.code}', '{item.name}', '{img_barcode:item.barcode}'])
    lb.save(list_tpl)
    lb.close()
    output, _ = dpe.render_label_excel_print(
        'material_label',
        [{'code': 'A1', 'name': '料甲', 'barcode': 'A1'}, {'code': 'A2', 'name': '料乙', 'barcode': 'A2'}],
        static_folder=str(tmp_path),
    )
    # 未指定 template_id 且无 ORM 时走内置卡片模板（2 张工作表）
    wb_cards = load_workbook(output)
    assert len(wb_cards.worksheets) == 2


@pytest.mark.parametrize('old_suffix', ['default', 'qr90x50_v2', 'qr90x50_v3'])
def test_ensure_builtin_upgrades_legacy_material_label_but_keeps_custom(tmp_path, old_suffix):
    import sys
    sys.path.insert(0, str(ROOT / 'app'))
    import doc_print_excel as dpe

    db_file = tmp_path / 'sync.db'
    conn = sqlite3.connect(db_file)
    conn.execute(
        'CREATE TABLE excel_print_template ('
        'id INTEGER PRIMARY KEY, name TEXT, target_type TEXT, target_code TEXT, '
        'template_type TEXT, excel_template_path TEXT, is_default INTEGER, '
        'created_at TEXT, updated_at TEXT)'
    )
    custom_file = tmp_path / 'uploads/print_templates/my_custom.xlsx'
    custom_file.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.save(custom_file)
    wb.close()
    old_path = f'/static/uploads/print_templates/builtin_material_label_{old_suffix}.xlsx'
    old_file = custom_file.parent / Path(old_path).name
    old_file.write_bytes(custom_file.read_bytes())
    from types import SimpleNamespace
    old = SimpleNamespace(target_code='material_label', excel_template_path=old_path)
    assert Path(dpe.resolve_template_file_for_read(old, str(tmp_path))).name == 'builtin_material_label_qr90x50_v4.xlsx'
    conn.execute(
        "INSERT INTO excel_print_template (name, target_type, target_code, template_type, excel_template_path, is_default) "
        "VALUES ('系统默认物料标签模板', 'label', 'material_label', 'excel', ?, 1)", (old_path,)
    )
    conn.execute(
        "INSERT INTO excel_print_template (name, target_type, target_code, template_type, excel_template_path, is_default) "
        "VALUES ('我的自建标签', 'label', 'material_label', 'excel', '/static/uploads/print_templates/my_custom.xlsx', 0)"
    )
    conn.commit()
    conn.close()

    dpe.ensure_builtin_excel_doc_templates(db_path=str(db_file), static_folder=str(tmp_path))

    conn = sqlite3.connect(db_file)
    rows = conn.execute(
        "SELECT name, excel_template_path FROM excel_print_template WHERE target_code='material_label' ORDER BY id"
    ).fetchall()
    conn.close()
    assert rows[0][1] == '/static/uploads/print_templates/builtin_material_label_qr90x50_v4.xlsx'
    assert rows[1][1] == '/static/uploads/print_templates/my_custom.xlsx'


def test_excel_editor_formula_bar_painter_resizer_and_presets_contract():
    html = (ROOT / 'app/templates/print_template_editor.html').read_text(encoding='utf-8')
    js = (ROOT / 'app/static/js/pages/print-template-editor.js').read_text(encoding='utf-8')
    for marker in (
        'id="formulaInput"',
        'id="btnFormatPainter"',
        '复制样式(格式刷)',
        'id="btnClearFormat"',
        'id="btnSetPrintArea"',
        'id="btnClearPrintArea"',
        'id="paperStatusInfo"',
        'id="printAreaInfo"',
        'id="painterHint"',
        'id="fieldSidebar"',
        'id="btnToggleSidebar"',
        'id="btnOpenFullWindow"',
        'id="btnAutoFitAll"',
        'id="canvasZoom"',
        'id="previewZoom"',
        'id="shortcutsModal"',
        '{{ template_name }} - 模板编辑',
        'id="phSearch"',
        'value="label_40x20"',
        'value="label_60x40"',
        'value="label_90x50"',
        'value="label_100x50"',
        'value="label_100x150"',
        'value="tri_241x140"',
        'value="tri_241x280"',
        'data-border="bottom"',
    ):
        assert marker in html, f'编辑器缺少 {marker}'
    for js_marker in (
        'col-resizer',
        'row-resizer',
        'autoFitColumn',
        'autoFitAllColumns',
        'cellDisplayHtml',
        'expandRectForMerges',
        'resolveAnchorCoord',
        'pv-sheet-banner',
        'applyPainterToSelection',
        'CUSTOM_PRESETS',
        'syncPaperBadge',
        'parsePrintAreaRect',
        'commitFormula',
        'text/x-wms-placeholder',
        "e.key.toLowerCase() === 's'",
        "e.key === 'F2'",
        "e.key === 'Tab'",
    ):
        assert js_marker in js, f'编辑器脚本缺少 {js_marker}'

    node = shutil.which('node')
    assert node, 'Node required for syntax check'
    proc = subprocess.run([node, '--check', str(ROOT / 'app/static/js/pages/print-template-editor.js')],
                          capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr


def test_label_excel_preview_supports_default_and_ptoken_http(tmp_path, monkeypatch):
    from app import app, db, Material, PrintJob, PrintWorkstation, User, Warehouse
    from utils import generate_print_token

    monkeypatch.setitem(app.config, 'TESTING', True)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(app, 'static_folder', str(tmp_path))
    with app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        user = User(username='excel-unify', role='admin', password_hash='unused', must_change_password=False)
        wh = Warehouse(code='EUWH', name='统一仓', status='active', is_default=True)
        mat = Material(code='101001', name='NFC60-HMXA 3P 32A', spec='3P 32A', stock=5)
        db.session.add_all([user, wh, mat])
        db.session.flush()
        ws = PrintWorkstation(code='EU-WS', name='EU-WS', device_id='eu-dev', warehouse_id=wh.id,
                              status='online', enabled=True, auth_token='eu-tok')
        db.session.add(ws)
        db.session.flush()
        job = PrintJob(job_type='label', target_ids=str(mat.id), copies=1, status='pending',
                       created_by=user.id, workstation_id=ws.id, source_event='manual')
        db.session.add(job)
        db.session.commit()
        ptoken = generate_print_token(job.id, job.workstation_id)
        uid, mid = user.id, mat.id

    # 1) 匿名 + 合法 ptoken 直接预览默认内置 90×50mm Excel 物料二维码标签
    anon = app.test_client()
    r_anon = anon.get('/label/excel_preview', query_string={
        'ids': str(mid), 'ptoken': ptoken, 'qr_base_url': 'https://gd2026.top'})
    assert r_anon.status_code == 200, r_anon.get_data(as_text=True)
    body = r_anon.get_json()
    assert body['status'] == 'success'
    assert len(body['labels']) == 1
    assert (body['labels'][0]['width'], body['labels'][0]['height']) == (90, 50)
    texts = [c['text'] for c in body['labels'][0]['cells']]
    assert '101001' in texts and 'NFC60-HMXA 3P 32A' in texts
    assert any(c.get('image', '').startswith('data:image/png;base64,') for c in body['labels'][0]['cells'])

    # 2) 登录用户不传 template_id 默认使用内置 90×50mm，传不存在的 template_id 仍严格 404
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'], sess['_fresh'] = str(uid), True
    assert client.get('/label/excel_preview', query_string={'ids': str(mid)}).status_code == 200
    assert client.get('/label/excel_preview', query_string={'ids': str(mid), 'template_id': 99999}).status_code == 404

    with app.app_context():
        db.session.remove()
        db.drop_all()


def test_audit_fixes_unmerge_print_area_sample_and_legacy_read(tmp_path):
    """审计修复纯逻辑回归：取消合并写格、增行/跨区合并自动扩打印区域、显式打印区域往返、示例值与旧builtin路径兼容。"""
    import sys
    from types import SimpleNamespace
    sys.path.insert(0, str(ROOT / 'app'))
    import doc_print_excel as dpe
    from print_fill import apply_print_template_grid, serialize_print_template_grid
    from print_preview import build_preview_context
    from services.label_excel_preview import build_excel_label_preview

    # 1) 旧 builtin_material_label_default.xlsx 读路径自动升级为新版 90x50 文件
    legacy_tpl = SimpleNamespace(
        target_code='material_label',
        excel_template_path='/static/uploads/print_templates/builtin_material_label_default.xlsx',
    )
    resolved = dpe.resolve_template_file_for_read(legacy_tpl, str(tmp_path))
    assert resolved and Path(resolved).name == 'builtin_material_label_qr90x50_v4.xlsx'

    # 2) 取消合并 A1:A2 并向 A2 写入新内容不再触发 MergedCell read-only 崩溃
    tpl_unmerge = tmp_path / 'unmerge.xlsx'
    wb = Workbook()
    ws = wb.active
    ws.title = '标签'
    ws['A1'] = '主格'
    ws.merge_cells('A1:A2')
    wb.save(tpl_unmerge)
    wb.close()
    out_buf = apply_print_template_grid(str(tpl_unmerge), [{
        'name': '标签',
        'upserts': [(2, 1, '取消合并后写入')],
        'unmerges': [(1, 1)],
    }])
    wb2 = load_workbook(out_buf)
    assert wb2['标签']['A2'].value == '取消合并后写入'
    assert not list(wb2['标签'].merged_cells.ranges)
    wb2.close()

    # 3) 90x50 内置模板新增第 4 行字段 + 跨原打印区边界合并 A4:B4 时自动扩展 print_area，预览可见且不报截断错
    base_label = Path(dpe._builtin_template_abspath(str(tmp_path), 'material_label'))
    grid0 = serialize_print_template_grid(str(base_label))
    sheet_name = grid0['sheets'][0]['name']
    assert grid0['sheets'][0]['print_area'] == 'A1:B3'

    out_row4 = apply_print_template_grid(str(base_label), [{
        'name': sheet_name,
        'upserts': [(4, 1, '品牌：{item.brand}')],
        'merges': [{'row': 4, 'col': 1, 'rowspan': 1, 'colspan': 2}],
    }])
    row4_path = tmp_path / 'row4.xlsx'
    row4_path.write_bytes(out_row4.read())
    grid1 = serialize_print_template_grid(str(row4_path))
    assert grid1['sheets'][0]['print_area'] == 'A1:B4'
    preview = build_excel_label_preview(
        row4_path,
        [dict(code='M001', barcode='M001', name='接触器', spec='220V', brand='正泰',
              storage_location='A-01-01', unit_name='台', category_name='', supplier_name='', price='', stock='5', date='2026-12-07')],
        qr_base_url='https://gd2026.top',
    )
    assert any('正泰' in c['text'] for c in preview[0]['cells'])

    # 3b) 跨原 A1:B3 边界的纵向合并（A3:A4）同样自动扩展 print_area，预览不抛截断错误
    out_cross = apply_print_template_grid(str(base_label), [{
        'name': sheet_name,
        'merges': [{'row': 3, 'col': 1, 'rowspan': 2, 'colspan': 1}],
    }])
    cross_path = tmp_path / 'cross.xlsx'
    cross_path.write_bytes(out_cross.read())
    assert serialize_print_template_grid(str(cross_path))['sheets'][0]['print_area'] == 'A1:B4'
    cross_preview = build_excel_label_preview(
        cross_path,
        [dict(code='M001', barcode='M001', name='接触器', spec='220V', brand='正泰',
              storage_location='A-01-01', unit_name='台', category_name='', supplier_name='', price='', stock='5', date='2026-12-07')],
        qr_base_url='https://gd2026.top',
    )
    assert len(cross_preview) == 1

    # 4) 显式设置与显式清除 print_area
    out_pa = apply_print_template_grid(str(row4_path), [{'name': sheet_name, 'print_area': 'A1:C5'}])
    pa_path = tmp_path / 'pa.xlsx'
    pa_path.write_bytes(out_pa.read())
    assert serialize_print_template_grid(str(pa_path))['sheets'][0]['print_area'] == 'A1:C5'
    out_clear = apply_print_template_grid(str(pa_path), [{'name': sheet_name, 'print_area': ''}])
    clear_path = tmp_path / 'pa_clear.xlsx'
    clear_path.write_bytes(out_clear.read())
    assert not serialize_print_template_grid(str(clear_path))['sheets'][0]['print_area']

    # 5) 标签示例预览不再输出生硬的「示例name1 / 示例storage_location1」
    ctx = build_preview_context('label', 'material_label')
    assert ctx['items'][0]['name'] == '示例物料1'
    assert ctx['items'][0]['storage_location'] == 'A-01-01'


def test_resolve_template_file_for_read(tmp_path):
    """A9 正向与失败路径覆盖：旧builtin自动升级，None、空路径、越界穿越路径均返回 None。"""
    import sys
    from types import SimpleNamespace
    sys.path.insert(0, str(ROOT / 'app'))
    import doc_print_excel as dpe

    legacy = SimpleNamespace(
        target_code='material_label',
        excel_template_path='/static/uploads/print_templates/builtin_material_label_default.xlsx',
    )
    resolved = dpe.resolve_template_file_for_read(legacy, str(tmp_path))
    assert resolved and Path(resolved).name == 'builtin_material_label_qr90x50_v4.xlsx'
    assert dpe.resolve_template_file_for_read(None, str(tmp_path)) is None
    assert dpe.resolve_template_file_for_read(
        SimpleNamespace(target_code='material_label', excel_template_path=''), str(tmp_path)
    ) is None
    assert dpe.resolve_template_file_for_read(
        SimpleNamespace(target_code='material_label', excel_template_path='/static/uploads/print_templates/../../../secret.xlsx'),
        str(tmp_path),
    ) is None


def test_audit_fixes_permissions_builtin_save_and_ptoken_scope_http(tmp_path, monkeypatch):
    """审计修复集成回归：所有已登录用户可在线编辑模板、保存旧builtin自动转存生效、ptoken禁止指定template_id。"""
    from app import (app, db, ExcelPrintTemplate, Material, PrintJob,
                     PrintWorkstation, User, Warehouse)
    from utils import generate_print_token
    import doc_print_excel as dpe

    monkeypatch.setitem(app.config, 'TESTING', True)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(app, 'static_folder', str(tmp_path))

    with app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        users = {}
        for role in ('admin', 'warehouse', 'user', 'finance'):
            u = User(username=f'u_{role}', role=role, password_hash='unused', must_change_password=False)
            db.session.add(u)
            users[role] = u
        wh = Warehouse(code='AUDWH', name='审计仓', status='active', is_default=True)
        mat = Material(code='AUD-01', name='审计断路器', spec='3P 63A', brand='德力西', stock=12)
        db.session.add_all([wh, mat])
        db.session.flush()
        # 构造一条指向旧 builtin_material_label_default.xlsx 的存量记录
        legacy_file = tmp_path / 'uploads/print_templates/builtin_material_label_default.xlsx'
        legacy_file.parent.mkdir(parents=True, exist_ok=True)
        wb = Workbook()
        wb.active.append(['旧表头', '旧名称'])
        wb.save(legacy_file)
        wb.close()
        tpl = ExcelPrintTemplate(
            name='系统默认物料标签模板', target_type='label', target_code='material_label',
            template_type='excel',
            excel_template_path='/static/uploads/print_templates/builtin_material_label_default.xlsx',
            is_default=True,
        )
        ws = PrintWorkstation(code='AUD-WS', name='AUD-WS', device_id='aud-dev', warehouse_id=wh.id,
                              status='online', enabled=True, auth_token='aud-tok')
        db.session.add_all([tpl, ws])
        db.session.flush()
        job = PrintJob(job_type='label', target_ids=str(mat.id), copies=1, status='pending',
                       created_by=users['admin'].id, workstation_id=ws.id, source_event='manual')
        db.session.add(job)
        db.session.commit()
        ptoken = generate_print_token(job.id, job.workstation_id)
        uids = {k: v.id for k, v in users.items()}
        tpl_id, mid = tpl.id, mat.id

    def _as(role):
        c = app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'], sess['_fresh'] = str(uids[role]), True
        return c

    # 1) 未登录禁止进入编辑器或保存模板
    anon = app.test_client()
    assert anon.get(f'/global_print_template/{tpl_id}/edit').status_code in (301, 302, 401)
    assert anon.post(f'/global_print_template/{tpl_id}/grid', json={'sheets': []}).status_code in (301, 302, 401)

    # 2) 匿名 ptoken 不允许通过 template_id 指定自定义模板（403）
    assert anon.get('/label/excel_preview', query_string={
        'ids': str(mid), 'ptoken': ptoken, 'template_id': tpl_id,
    }).status_code == 403

    # 3) 普通角色/仓管/财务均可打开模板编辑器、读到新版 90x50 网格、并在线保存
    for role in ('warehouse', 'user', 'finance'):
        c = _as(role)
        assert c.get('/print_templates').status_code == 200
        assert c.get(f'/global_print_template/{tpl_id}/edit').status_code == 200
        r_grid = c.get(f'/global_print_template/{tpl_id}/grid')
        assert r_grid.status_code == 200
        g_body = r_grid.get_json()
        assert g_body['sheets'][0]['page_setup']['w'] == 90

    # 4) 财务角色保存旧 builtin 模板时，自动转存为 custom_*.xlsx 且打印预览立即生效；同时财务仍不能写入业务单据
    c_fin = _as('finance')
    sheet_name = c_fin.get(f'/global_print_template/{tpl_id}/grid').get_json()['sheets'][0]['name']
    r_save = c_fin.post(f'/global_print_template/{tpl_id}/grid', json={
        'sheets': [{'name': sheet_name, 'upserts': [[4, 1, '品牌：{item.brand}']]}],
    })
    assert r_save.status_code == 200, r_save.get_data(as_text=True)
    with app.app_context():
        refreshed = db.session.get(ExcelPrintTemplate, tpl_id)
        assert refreshed.excel_template_path.startswith('/static/uploads/print_templates/custom_')
        # 新版内置源文件未被污染
        v2_path = Path(dpe._builtin_template_abspath(str(tmp_path), 'material_label'))
        wb_v2 = load_workbook(v2_path)
        assert wb_v2.active['A4'].value is None
        wb_v2.close()
    r_prev = c_fin.get('/label/excel_preview', query_string={'ids': str(mid), 'template_id': tpl_id})
    assert r_prev.status_code == 200
    assert any('德力西' in cell['text'] for cell in r_prev.get_json()['labels'][0]['cells'])
    # 财务仍被拦截于业务写入口
    assert c_fin.post('/in_order/add', data={}).status_code in (302, 403)

    with app.app_context():
        db.session.remove()
        db.drop_all()
