from io import BytesIO
from pathlib import Path
import shutil
import subprocess

from bs4 import BeautifulSoup
from openpyxl import Workbook, load_workbook
import pytest

import app as w
from tests.test_menu_document_regressions import menu_documents
from tests.test_receipt_paste_validation import _run_paste


@pytest.mark.parametrize('page,batch_enabled', [('in', False), ('in', True), ('out', False)])
def test_other_order_toolbar_downloads_workbook_that_round_trips_through_paste(menu_documents, page, batch_enabled):
    client = menu_documents[0]()
    with w.app.app_context():
        w.set_system_setting('batch_management_enabled', '1' if batch_enabled else '0')
        w.db.session.commit()

    rendered = client.get(f'/other_{page}_order/add?embedded=1')
    assert rendered.status_code == 200
    soup = BeautifulSoup(rendered.text, 'html.parser')
    link = next((anchor for anchor in soup.select('.other-order-toolbar a[href]')
                 if anchor.get_text(strip=True) == '导入导出模板'), None)
    assert link is not None, 'other order toolbar must provide a workbook download'
    downloaded = client.get(link['href'])
    assert downloaded.status_code == 200
    assert '.xlsx' in downloaded.headers.get('Content-Disposition', '')

    workbook = load_workbook(BytesIO(downloaded.data))
    sheet = workbook.active
    fields = ['物料编码', '数量', '单价']
    values = ['0001', 2.5, 0]
    if page == 'in':
        if batch_enabled:
            fields.append('批次号')
            values.append('000B')
        fields.append('有效期')
        values.append('2030-01-02')
    assert list(next(sheet.values)) == fields
    assert sheet.column_dimensions['A'].number_format == '@'

    for column, value in enumerate(values, start=1):
        sheet.cell(2, column, value)
    filled = BytesIO()
    workbook.save(filled)
    workbook.close()
    filled.seek(0)
    with filled:
        saved = load_workbook(filled, read_only=True, data_only=True)
        try:
            text = '\n'.join('\t'.join('' if value is None else str(value) for value in row)
                             for row in saved.active.values)
        finally:
            saved.close()

    result = _run_paste(page, text, batch_enabled=batch_enabled, material_code='0001')
    assert result['removed'], result
    assert len(result['rows']) == 1 and not result['calls']
    row = result['rows'][0]
    assert (row['code'], row['qty'], row['price']) == ('0001', '2.5', '0.00')
    assert row['batch'] == ('000B' if batch_enabled else '')
    assert row['expiry'] == ('2030-01-02' if page == 'in' else '')


@pytest.fixture(scope='module')
def legacy_xls():
    node = shutil.which('node')
    assert node, 'Node.js is required for a genuine legacy workbook fixture'
    library = Path(__file__).resolve().parents[1] / 'app/static/js/xlsx.full.min.js'
    generated = subprocess.run([node, '-e', r'''
const xlsx = require(process.argv[1]);
const workbook = xlsx.utils.book_new();
xlsx.utils.book_append_sheet(workbook, xlsx.utils.aoa_to_sheet([['合同编号', '工程名称'], ['XLS-1', '旧档案']]), 'Data');
process.stdout.write(xlsx.write(workbook, {type: 'buffer', bookType: 'biff8'}));
''', str(library)], capture_output=True, check=True, timeout=20)
    assert generated.stdout.startswith(bytes.fromhex('D0CF11E0A1B11AE1'))
    return generated.stdout


@pytest.mark.parametrize('url', [
    '/contract/import', '/customer/import', '/employee/import', '/warehouse/import',
    '/category/import', '/department/import', '/unit/import', '/supplier/import', '/material/import',
    '/import/in_order', '/import/out_order',
])
def test_business_import_explains_how_to_convert_a_real_legacy_excel(menu_documents, legacy_xls, url):
    client = menu_documents[0]()
    result = client.post(url, data={'file': (BytesIO(legacy_xls), 'legacy.xls')},
                         headers={'X-Requested-With': 'XMLHttpRequest'})
    assert result.status_code == 400 and result.json['status'] == 'error', result.text
    assert '另存为' in result.json['msg'] and '.xlsx' in result.json['msg'], result.json
    with w.app.app_context():
        assert w.Contract.query.count() == 0
        assert w.StockTransaction.query.count() == 0


def test_business_import_accepts_real_uppercase_xlsx(menu_documents):
    client = menu_documents[0]()
    workbook = Workbook()
    workbook.active.append(['合同编号', '工程名称'])
    workbook.active.append(['NEW-XLSX', '测试工程'])
    data = BytesIO()
    workbook.save(data)
    data.seek(0)
    result = client.post('/contract/import', data={'file': (data, 'upper.XLSX')})
    assert result.status_code == 200 and result.json['status'] == 'success', result.text
    with w.app.app_context():
        assert w.Contract.query.one().contract_no == 'NEW-XLSX'


def test_server_workbook_selectors_match_supported_format(menu_documents):
    client = menu_documents[0]()
    for path in ('/contract', '/customer', '/supplier', '/employee', '/warehouse',
                 '/category', '/department', '/unit', '/material', '/batch_import'):
        response = client.get(path)
        assert response.status_code == 200
        page = BeautifulSoup(response.text, 'html.parser')
        selectors = page.select('input[type="file"][accept*=".xlsx"]')
        assert selectors, path
        assert all(field['accept'] == '.xlsx' for field in selectors), path
