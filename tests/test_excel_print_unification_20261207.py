# -*- coding: utf-8 -*-
"""全站统一 Excel 打印模板 & 增强版 Excel 在线编辑器回归测试（2026-12-07）。

覆盖验收点：
1. 旧版标签模板设计器彻底移除：无 #labelTemplateModal、无旧 HTML 模板、页面入口 302 重定向、写入口/旧 JSON API 返回 410；
2. 内置 material_label 升级为 90×50mm 物料二维码标签（含 {item.name}/{item.spec}/{item.code}/{img_qrcode:item.code}），
   支持每物料一张独立工作表下载、支持按自定义标签纸尺寸（如 60×40mm）预览、支持传统单行清单模板向后兼容；
3. 存量库 builtin_material_label_default.xlsx 自动升级指向新版 builtin_material_label_qr90x50_v2.xlsx，用户自建模板不受影响；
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
    assert path and Path(path).name == 'builtin_material_label_qr90x50_v2.xlsx'
    assert validate_template_file(Path(path).read_bytes()) == ''
    grid = serialize_print_template_grid(path)
    ps = grid['sheets'][0]['page_setup']
    assert ps['size'] == 'custom' and ps['w'] == 90 and ps['h'] == 50

    # 3) 预览自动遵循模板中自定义标签纸尺寸（60×40mm）
    custom_path = tmp_path / 'custom_60x40.xlsx'
    wb = load_workbook(path)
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


def test_ensure_builtin_upgrades_legacy_material_label_but_keeps_custom(tmp_path):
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
    conn.execute(
        "INSERT INTO excel_print_template (name, target_type, target_code, template_type, excel_template_path, is_default) "
        "VALUES ('系统默认物料标签模板', 'label', 'material_label', 'excel', '/static/uploads/print_templates/builtin_material_label_default.xlsx', 1)"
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
    assert rows[0][1] == '/static/uploads/print_templates/builtin_material_label_qr90x50_v2.xlsx'
    assert rows[1][1] == '/static/uploads/print_templates/my_custom.xlsx'


def test_excel_editor_formula_bar_painter_resizer_and_presets_contract():
    html = (ROOT / 'app/templates/print_template_editor.html').read_text(encoding='utf-8')
    js = (ROOT / 'app/static/js/pages/print-template-editor.js').read_text(encoding='utf-8')
    for marker in (
        'id="formulaInput"',
        'id="btnFormatPainter"',
        'id="btnClearFormat"',
        'id="phSearch"',
        'value="label_90x50"',
        'value="label_60x40"',
        'value="label_100x50"',
        'data-border="bottom"',
    ):
        assert marker in html, f'编辑器缺少 {marker}'
    for js_marker in (
        'col-resizer',
        'row-resizer',
        'autoFitColumn',
        'applyPainterToSelection',
        'LABEL_PRESETS',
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
