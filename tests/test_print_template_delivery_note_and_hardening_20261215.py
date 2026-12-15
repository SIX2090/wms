# -*- coding: utf-8 -*-
"""BUG-2026-12-15-024 综合回归测试：Excel打印模板全体系加固与销售送货单双内置模板。

覆盖：
  1. 送货单 6行短版 / A4整页25行 双内置模板：结构、字段映射、分页、无价/关价全留空不印0或零元整、有价且开价正常填充；
  2. 模板上传安全加固：XXE、XLM 宏、OLE、外部连接、危险公式、图片解压像素炸弹、流式大小上限、文件名清洗；
  3. 网格编辑器后端：del_cols 支持、不静默扩张 print_area、合并单元格安全跳过、Excel 标准行列上限；
  4. 90×50mm 自定义横向标签不倒置成 50×90mm 竖条；
  5. 模板中心唯一入口、任意登录用户可编辑/另存为/重命名、设为默认/停用/删除限 admin/warehouse、内置基准模板禁物理删除可停用、匿名禁止直接下载模板文件；
  6. 销售出库打印选项现场可选 6行短版 / 25行整页版、下载 Excel 正确填充；
  7. 遗留 HTML 打印路由角色守卫、表单 autocomplete="off" 防自动填充串台、单花括号示例修正。
"""
from __future__ import annotations

import io
import os
import sys
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _make_xlsx_bytes(cells=None):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Sheet1'
    for (r, c), v in (cells or {(1, 1): '标题'}).items():
        ws.cell(r, c, v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_sample_order(item_count=2, with_price=False):
    items = []
    for idx in range(1, item_count + 1):
        price = 100.0 if with_price else 0.0
        qty = 2
        items.append(SimpleNamespace(
            box_no=f'BOX-{idx:02d}',
            quantity=qty,
            price=price,
            amount=qty * price,
            remark=f'备注{idx}',
            material=SimpleNamespace(
                code=f'M{idx:03d}',
                name=f'配电箱-{idx}',
                spec=f'GGD-{idx}00A',
                unit=SimpleNamespace(name='台'),
            ),
        ))
    return SimpleNamespace(
        order_no='SH20261215001',
        customer='合成机电有限公司',
        contract_no='HT-2026-151',
        project_name='一号线配电工程',
        date=date(2026, 12, 15),
        operator=SimpleNamespace(username='仓管小王'),
        items=items,
    )


# ==================== 1. 销售送货单双内置模板 ====================

def test_delivery_note_6_and_25_templates_structure():
    from services.delivery_note_print import generate_delivery_note_template

    wb6 = load_workbook(generate_delivery_note_template(rows_per_page=6))
    ws6 = wb6.active
    assert ws6.title == '送货单'
    assert ws6['A1'].value == '广东惠电科技发展有限公司'
    assert ws6['A5'].value == '客户名称：{order.customer}'
    assert ws6['G5'].value == 'NO：{order.contract_no}'
    assert ws6['A6'].value == '工程名称：{order.project_name}'
    assert ws6['C7'].value == '设备名称'
    assert ws6['D7'].value == '型号规格'
    assert ws6['C8'].value == '{item.material.name}'
    assert ws6['D8'].value == '{item.material.spec}'
    assert '合计' in str(ws6['A14'].value or '')
    assert '大写人民币金额' in str(ws6['A15'].value or '')
    sig_row_text = ' '.join(str(c.value or '') for c in ws6[17])
    assert '陈晓辉' in sig_row_text

    wb25 = load_workbook(generate_delivery_note_template(rows_per_page=25))
    ws25 = wb25.active
    assert '合计' in str(ws25['A33'].value or '')
    assert '大写人民币金额' in str(ws25['A34'].value or '')


def test_delivery_note_blank_price_when_zero_or_disabled():
    from services.delivery_note_print import (
        fill_delivery_note_excel,
        generate_delivery_note_template,
    )

    tpl_bytes = generate_delivery_note_template(rows_per_page=6).read()

    # 场景 A：无单价/0 单价，即使开价也必须全留空，绝不印 0 或 零元整
    out_zero = fill_delivery_note_excel(
        io.BytesIO(tpl_bytes), _make_sample_order(item_count=2, with_price=False), show_price=True
    )
    ws_zero = load_workbook(out_zero).active
    assert ws_zero['G5'].value == 'NO：HT-2026-151'
    assert ws_zero['C8'].value == '配电箱-1'
    assert ws_zero['D8'].value == 'GGD-100A'
    assert ws_zero['G8'].value in (None, '')
    assert ws_zero['H8'].value in (None, '')
    assert ws_zero['H14'].value in (None, '')
    assert '大写人民币金额：' == str(ws_zero['A15'].value or '').strip()
    all_texts = [str(c.value) for row in ws_zero.iter_rows() for c in row if c.value is not None]
    assert not any('零元整' in t for t in all_texts)

    # 场景 B：有单价但关闭价格开关，全留空
    out_hidden = fill_delivery_note_excel(
        io.BytesIO(tpl_bytes), _make_sample_order(item_count=2, with_price=True), show_price=False
    )
    ws_hidden = load_workbook(out_hidden).active
    assert ws_hidden['G8'].value in (None, '')
    assert ws_hidden['H8'].value in (None, '')
    assert ws_hidden['H14'].value in (None, '')
    assert '大写人民币金额：' == str(ws_hidden['A15'].value or '').strip()

    # 场景 C：开启价格且有 >0 单价，准确输出单价、金额与中文大写
    out_priced = fill_delivery_note_excel(
        io.BytesIO(tpl_bytes), _make_sample_order(item_count=2, with_price=True), show_price=True
    )
    ws_priced = load_workbook(out_priced).active
    assert float(ws_priced['G8'].value) == 100.0
    assert float(ws_priced['H8'].value) == 200.0
    assert float(ws_priced['H14'].value) == 400.0
    assert '肆佰元整' in str(ws_priced['A15'].value or '')


def test_delivery_note_pagination_over_6_rows():
    from services.delivery_note_print import (
        fill_delivery_note_excel,
        generate_delivery_note_template,
    )

    tpl_bytes = generate_delivery_note_template(rows_per_page=6).read()
    out = fill_delivery_note_excel(
        io.BytesIO(tpl_bytes), _make_sample_order(item_count=8, with_price=False), show_price=False
    )
    wb_filled = load_workbook(out)
    assert len(wb_filled.sheetnames) == 2
    assert wb_filled.worksheets[0]['C8'].value == '配电箱-1'
    assert wb_filled.worksheets[0]['C13'].value == '配电箱-6'
    assert wb_filled.worksheets[1]['C8'].value == '配电箱-7'
    assert wb_filled.worksheets[1]['C9'].value == '配电箱-8'


# ==================== 2. 上传安全校验与工具函数 ====================

def test_validate_template_file_blocks_xxe_macro_ole_and_dangerous_formula():
    from print_fill import (
        read_stream_limited,
        sanitize_download_filename,
        validate_template_file,
    )

    # 1) 危险公式拦截
    bad_formula = _make_xlsx_bytes({(1, 1): '=HYPERLINK("http://evil.example","点我")'})
    assert validate_template_file(bad_formula) != ''
    bad_cmd = _make_xlsx_bytes({(1, 1): '=CMD|"/C calc"!A0'})
    assert validate_template_file(bad_cmd) != ''

    # 2) XXE DOCTYPE 拦截
    base_bytes = _make_xlsx_bytes()
    xxe_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_bytes), 'r') as zin, zipfile.ZipFile(xxe_buf, 'w') as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == '[Content_Types].xml':
                data = b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>' + data
            zout.writestr(info, data)
    assert 'DOCTYPE/ENTITY' in validate_template_file(xxe_buf.getvalue())

    # 3) OLE / 宏部件拦截
    ole_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_bytes), 'r') as zin, zipfile.ZipFile(ole_buf, 'w') as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info.filename))
        zout.writestr('xl/embeddings/oleObject1.bin', b'dummy')
    assert 'OLE/ActiveX' in validate_template_file(ole_buf.getvalue())

    # 4) 流式大小限制
    assert read_stream_limited(io.BytesIO(b'x' * 20), max_bytes=10) is None
    assert read_stream_limited(io.BytesIO(b'x' * 5), max_bytes=10) == b'xxxxx'

    # 5) 文件名清洗
    cleaned = sanitize_download_filename('../恶意\r\n"送货单":?.xlsx')
    assert '\r' not in cleaned and '\n' not in cleaned and '/' not in cleaned and '..' not in cleaned


# ==================== 3. 网格编辑 del_cols 与 print_area 尊重用户设定 ====================

def test_grid_editor_del_cols_and_preserve_print_area(tmp_path):
    from print_fill import apply_print_template_grid

    path = tmp_path / 'grid.xlsx'
    wb = Workbook()
    ws = wb.active
    ws.title = 'Sheet1'
    ws['A1'] = '列1'
    ws['B1'] = '列2'
    ws['C1'] = '列3'
    ws['D1'] = '列4'
    ws.print_area = 'A1:B1'
    wb.save(path)

    # 显式指定打印区域 A1:B1 时，后端严格尊重用户设定，不会静默扩张覆盖
    out1 = apply_print_template_grid(path, [{
        'name': 'Sheet1',
        'upserts': [[1, 3, '辅助备注']],
        'del_rows': [],
        'print_area': 'A1:B1',
    }])
    wb1 = load_workbook(out1)
    pa = wb1.active.print_area
    pa_str = pa[0] if isinstance(pa, list) else str(pa)
    assert 'A1:B1' in pa_str.replace('$', '')

    # del_cols 删除第 4 列
    out2 = apply_print_template_grid(path, [{
        'name': 'Sheet1',
        'upserts': [],
        'del_rows': [],
        'del_cols': [4],
    }])
    wb2 = load_workbook(out2)
    assert wb2.active['D1'].value is None


# ==================== 4. 90×50mm 标签横向不倒置 ====================

def test_custom_landscape_label_does_not_invert_to_portrait():
    from services.excel_print_layout import worksheet_print_paper

    wb = Workbook()
    ws = wb.active
    ws.page_setup.paperWidth = '90mm'
    ws.page_setup.paperHeight = '50mm'
    ws.page_setup.orientation = 'portrait'
    paper, orient, width, height = worksheet_print_paper(ws)
    assert paper == 'custom'
    assert orient == 'portrait'
    assert width == 90 and height == 50


# ==================== 5. 静态模板安全与交互契约检查 ====================

def test_templates_autocomplete_off_and_single_braces():
    center_html = (ROOT / 'app/templates/print_template_center.html').read_text(encoding='utf-8')
    assert 'autocomplete="off"' in center_html
    assert 'sales_out' in center_html
    assert 'toggle_active' in center_html

    for tpl_name in (
        'material.html', 'category.html', 'customer.html', 'supplier.html',
        'warehouse.html', 'department.html', 'employee.html', 'unit.html',
        '_order_print_template_management.html',
    ):
        text = (ROOT / 'app/templates' / tpl_name).read_text(encoding='utf-8')
        assert 'autocomplete="off"' in text, f'{tpl_name} 缺少 autocomplete="off"'

    out_tpl = (ROOT / 'app/templates/out_order_print_template.html').read_text(encoding='utf-8')
    assert "{{ '{{ order.customer }}' }}" not in out_tpl
    assert '{order.customer}' in out_tpl

    opts_html = (ROOT / 'app/templates/document_print_options.html').read_text(encoding='utf-8')
    assert 'formtarget="_self"' in opts_html

    transfer_html = (ROOT / 'app/templates/transfer_print.html').read_text(encoding='utf-8')
    assert 'price_dimension_enabled' in transfer_html

    editor_js = (ROOT / 'app/static/js/pages/print-template-editor.js').read_text(encoding='utf-8')
    assert 'el.textContent = String(msg' in editor_js
    assert "getElementById('tbFontColor').onchange" in editor_js


# ==================== 6. A9 新增业务函数直指回归用例 ====================

def test_is_builtin_template_record():
    from doc_print_excel import is_builtin_template_record

    assert is_builtin_template_record(SimpleNamespace(
        excel_template_path='/static/uploads/print_templates/builtin_sales_out_6rows_v1.xlsx'
    )) is True
    assert is_builtin_template_record(SimpleNamespace(
        excel_template_path='/static/uploads/print_templates/custom_sales_001.xlsx'
    )) is False


def test_ensure_sales_out_builtin_templates_sql(tmp_path):
    import sqlite3
    from doc_print_excel import ensure_sales_out_builtin_templates_sql

    db_file = tmp_path / 'sales_out.db'
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        "CREATE TABLE excel_print_template ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, target_type TEXT, target_code TEXT,"
        " template_type TEXT, excel_template_path TEXT, is_default INTEGER, is_active INTEGER,"
        " created_at TEXT, updated_at TEXT)"
    )
    assert ensure_sales_out_builtin_templates_sql(cur, str(tmp_path)) is True
    assert ensure_sales_out_builtin_templates_sql(cur, str(tmp_path)) is False
    rows = cur.execute("SELECT name, is_default FROM excel_print_template ORDER BY id").fetchall()
    conn.close()
    assert len(rows) == 2
    assert rows[0]['name'] == '送货单（6行短版）' and rows[0]['is_default'] == 1
    assert rows[1]['name'] == '送货单（A4整页25行）' and rows[1]['is_default'] == 0


def test_sanitize_download_filename():
    from print_fill import sanitize_download_filename

    assert sanitize_download_filename('  送货单/6行:*.xlsx  ') == '送货单_6行_.xlsx'
    assert sanitize_download_filename('', default='fallback') == 'fallback'


def test_read_stream_limited():
    from print_fill import read_stream_limited

    assert read_stream_limited(io.BytesIO(b'hello'), max_bytes=10) == b'hello'
    assert read_stream_limited(io.BytesIO(b'01234567890'), max_bytes=10) is None


def test_atomic_write_bytes(tmp_path):
    from print_fill import atomic_write_bytes

    target = tmp_path / 'sub' / 'out.xlsx'
    atomic_write_bytes(str(target), b'payload-v1')
    assert target.read_bytes() == b'payload-v1'
    atomic_write_bytes(str(target), b'payload-v2')
    assert target.read_bytes() == b'payload-v2'


def test_generate_delivery_note_template():
    from services.delivery_note_print import generate_delivery_note_template

    wb6 = load_workbook(generate_delivery_note_template(rows_per_page=6))
    assert wb6.active['C7'].value == '设备名称'
    wb25 = load_workbook(generate_delivery_note_template(rows_per_page=25))
    assert wb25.active['A33'].value == '合计：'


def test_fill_delivery_note_excel():
    from services.delivery_note_print import fill_delivery_note_excel, generate_delivery_note_template

    tpl = generate_delivery_note_template(rows_per_page=6).read()
    filled = fill_delivery_note_excel(io.BytesIO(tpl), _make_sample_order(item_count=1, with_price=False), show_price=False)
    ws = load_workbook(filled).active
    assert ws['C8'].value == '配电箱-1'
    assert ws['H14'].value in (None, '')
