"""自定义打印、模板筛选和文件保存的实际输出。"""
from datetime import datetime
from io import BytesIO
import json

from PIL import Image
from werkzeug.datastructures import FileStorage

import utils
from routes.print_queue import CreatePrintJobRequest
from tests.test_purchase_selection_search_scope import selection_case


def test_handle_startendtag():
    parser = utils._PrintHtmlSanitizer()
    parser.handle_startendtag('IMG', [('src', '/static/a.png'), ('onclick', 'ignored')])
    assert parser.get_output() == '<img src="/static/a.png" />'


def test_handle_endtag():
    parser = utils._PrintHtmlSanitizer()
    parser.feed('<div>前<iframe><p>隐藏</p></iframe>后</div>')
    assert parser.get_output() == '<div>前后</div>'


def test_handle_data():
    parser = utils._PrintHtmlSanitizer()
    parser.handle_data('A&B<100>')
    assert parser.get_output() == 'A&amp;B&lt;100&gt;'


def test_handle_entityref():
    parser = utils._PrintHtmlSanitizer()
    parser.handle_entityref('nbsp')
    parser.handle_starttag('iframe', [])
    parser.handle_entityref('copy')
    assert parser.get_output() == '&nbsp;'


def test_handle_charref():
    parser = utils._PrintHtmlSanitizer()
    parser.handle_charref('162')
    parser.handle_starttag('iframe', [])
    parser.handle_charref('32')
    assert parser.get_output() == '&#162;'


def test_get_output():
    parser = utils._PrintHtmlSanitizer()
    parser.feed('<p>第')
    assert parser.get_output() == '<p>第'
    parser.feed('一仓</p>')
    parser.close()
    assert parser.get_output() == '<p>第一仓</p>'


def test_sanitize_print_html():
    html = '<div onclick="bad()">物料&amp;规格<script>不打印</script><img src="javascript:test()" /></div>'
    assert utils.sanitize_print_html(html) == '<div>物料&amp;规格<img /></div>'
    assert utils.sanitize_print_html(None) == ''


def test_get_default_print_template(selection_case):
    w, _, _ = selection_case
    model = w.ExcelPrintTemplate
    assert utils.get_default_print_template(model) is None
    for n in (1, 2):
        w.db.session.add(model(name=f'表{n}', target_type='document', target_code='in_order',
                               excel_template_path=f'{n}.xlsx', updated_at=datetime(2026, 1, n)))
    w.db.session.flush()
    assert utils.get_default_print_template(model).name == '表2'
    first = model.query.filter_by(name='表1').one()
    first.is_default = True
    first.updated_at = datetime(2025, 1, 1)
    w.db.session.flush()
    assert utils.get_default_print_template(model) is first


def test_save_print_template_file(tmp_path):
    from app import app
    from openpyxl import Workbook, load_workbook
    data = BytesIO()
    book = Workbook()
    book.active['A1'] = '物料编码'
    book.save(data)
    data.seek(0)
    with app.test_request_context('/'):
        url = utils.save_print_template_file(FileStorage(data, filename='打印.XLSX'), 'part', tmp_path)
    assert url.startswith('/static/uploads/print_templates/part_') and url.endswith('.xlsx')
    saved = tmp_path / url.removeprefix('/static/')
    assert load_workbook(saved).active['A1'].value == '物料编码'


def test_save_upload_image(tmp_path):
    bad = FileStorage(BytesIO(b'not an image'), filename='test.png')
    path, msg = utils.save_upload_image(bad, upload_folder=tmp_path)
    assert path is None and msg and not list(tmp_path.iterdir())
    data = BytesIO()
    Image.new('RGB', (2, 3), 'red').save(data, format='PNG')
    data.seek(0)
    path, error = utils.save_upload_image(FileStorage(data, filename='part.PNG'), 'item', tmp_path)
    assert not error and path.startswith('uploads/item/')
    assert (tmp_path / path.removeprefix('uploads/')).read_bytes() == data.getvalue()


def test_validate_target():
    assert CreatePrintJobRequest(job_type='label', target_ids='1,2').validate_target() is None
    assert 'target_ids' in CreatePrintJobRequest(job_type='label', target_id=2).validate_target()
    assert CreatePrintJobRequest(job_type='in_order', target_id=2).validate_target() is None
    assert 'target_id' in CreatePrintJobRequest(job_type='out_order', target_ids='2').validate_target()


def test_currency_cn():
    assert utils.currency_cn('12.3') == '12.30'
    assert utils.currency_cn(None) == '0.00'


def test_from_json_filter():
    assert utils.from_json_filter('{"数量": 2}') == {'数量': 2}
    assert utils.from_json_filter('{bad') == {}


def test_to_json_filter():
    text = utils.to_json_filter({'编码': '001'})
    assert '编码' in text and json.loads(text) == {'编码': '001'}


def test_range_filter():
    assert utils.range_filter('3') == [0, 1, 2]
    assert utils.range_filter(0) == []


def test_add_filter():
    assert utils.add_filter('1', '2') == 3
    assert utils.add_filter(1, -1) == 0


def test_normalize_and_render_html_print_content():
    from types import SimpleNamespace
    import app as m
    from services import document_print_context as dpc

    assert m._normalize_html_template_content is dpc._normalize_html_template_content
    assert m._render_html_print_content is dpc._render_html_print_content
    assert dpc._normalize_html_template_content('') == ''
    assert dpc._normalize_html_template_content('{order.order_no}') == '{{ order.order_no }}'
    assert dpc._normalize_html_template_content('{{ order.order_no }}') == '{{ order.order_no }}'

    order = SimpleNamespace(order_no='IN-2026-01', remark='<B>加急</B>')
    html = dpc._render_html_print_content(
        '<div onclick="evil()">单号：{order.order_no}<script>alert(1)</script></div>',
        order=order,
    )
    assert html == '<div>单号：IN-2026-01</div>'

    assert dpc._render_html_print_content('{{ order.__class__ }}', order=order) == ''
    blocked = dpc._render_html_print_content('{{ order.__init__() }}', order=order)
    assert '打印模板渲染失败：' in blocked and '#b91c1c' in blocked
