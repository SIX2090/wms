"""Browser integration uses synthetic platform data only."""
from pathlib import Path
import json
import subprocess
import zipfile

import pytest

from tests.test_hll_enterprise import (  # noqa: F401
    VIEW, _file, _post, _row, hll, menu_documents, shipped, soup, w,
)


@pytest.fixture
def browser_batch(hll, monkeypatch):
    from routes import hll_enterprise
    monkeypatch.setattr(hll_enterprise, 'external_operations_paused', lambda: False)
    client = hll[0]('sales')
    profile = soup(client.get(VIEW)).select_one('#hllPanel')['data-profile']
    rows = [_row(), _row(1, 订单状态='待确认回单'), _row(2, **{'实付金额(元)': 0})]
    fields = dict(profile=profile, start='2026-12-01', end='2026-12-30',
                  expected=','.join(r['订单号'] for r in rows),
                  completed=rows[0]['订单号'] + ':19922,' + rows[2]['订单号'] + ':0')
    return client, rows, fields


def test_hll_browser_completed_paid_only(browser_batch, pytestconfig):
    from models import HllWaybill
    client, rows, fields = browser_batch
    content = _file(rows)
    preview = _post(client, content, **fields)
    assert preview.status_code == 200
    data = preview.json['data']
    page = client.get(VIEW).text
    session = client.get(VIEW + '/session').json
    assert session['data']['browserSync'] == 1
    assert data['total'] == data['added'] == 2
    assert data['excluded'] == 1 and data['paid_cents'] == 19922
    with w.app.app_context():
        assert HllWaybill.query.count() == 0
    saved = _post(client, content, token=data['token'], **fields)
    assert saved.json['data']['added'] == 2
    assert _post(client, content, token=data['token'], **fields).status_code == 409
    assert _post(client, content, **fields).json['data']['skipped'] == 2
    with w.app.app_context():
        assert HllWaybill.query.count() == 2
        assert HllWaybill.query.filter_by(status='待确认回单').count() == 0
    assert '浏览器同步' in soup(client.get(VIEW+'/history')).text
    log = pytestconfig.getoption('log_file')
    if log and Path(log).parent == Path(__file__).resolve().parents[2] / 'logs':
        Path(log).with_name('hll-browser.json').write_text(json.dumps(dict(
            page=page, preview=preview.json, session=session, fields=fields, result=saved.json,
            final=client.get(VIEW).text), ensure_ascii=False), encoding='utf-8')
        Path(log).with_name('hll-browser.xlsx').write_bytes(content)


def test_hll_browser_preserves_existing_freight(browser_batch):
    from models import HllWaybill
    client, rows, fields = browser_batch
    original = _file([_row(**{'实付金额(元)': 90})])
    token = _post(client, original).json['data']['token']
    assert _post(client, original, token=token).status_code == 200
    assert _post(client, _file(rows), **fields).status_code == 400
    with w.app.app_context():
        assert HllWaybill.query.one().paid == 90


@pytest.mark.parametrize('case', ['amount', 'missing', 'status', 'duplicate', 'expected', 'stale',
                                  'wrong_company', 'no_price', 'override', 'date', 'partial'])
def test_hll_browser_reject_mismatch(browser_batch, case):
    from models import HllWaybill
    client, rows, fields = browser_batch
    if case == 'amount':
        rows[0]['实付金额(元)'] = 199.21
    elif case == 'missing':
        rows[0]['实付金额(元)'] = None
    elif case == 'status':
        rows[1]['订单状态'] = '已完成'
    elif case == 'duplicate':
        rows.append(rows[1])
    elif case == 'expected':
        fields['expected'] = ''
    elif case == 'stale':
        fields['profile'] = 'different'
    elif case == 'wrong_company':
        rows[1]['企业ID'] = '9999'
    elif case == 'no_price':
        with w.app.app_context():
            w.set_system_setting('shipment_freight_enabled', '0')
            w.db.session.commit()
    elif case == 'override':
        fields['confirm_changes'] = '1'
    elif case == 'date':
        rows[1]['用车时间'] = '2026-11-30 10:00:00'
    elif case == 'partial':
        fields['completed'] = fields['completed'].split(',')[0]
    assert _post(client, _file(rows), **fields).status_code in (400, 403, 409)
    with w.app.app_context():
        assert HllWaybill.query.count() == 0


def test_browser_sync_entry():
    root = Path(__file__).resolve().parents[1]
    script = (root / 'app/static/js/pages/hll-enterprise.js').read_text(encoding='utf-8')
    assert 'wms-hll-extension-file' in script and 'extra.completed' in script
    assert (root / 'tools/hll_browser/manifest.json').is_file()


def test_extension_transfer_and_package(tmp_path):
    from tools.hll_browser.package import build
    root = Path(__file__).resolve().parents[1]
    package = tmp_path / 'wms.zip'
    build(package)
    with zipfile.ZipFile(package) as bundle:
        manifest = json.loads(bundle.read('manifest.json'))
        assert {'start-relay.ps1', 'README.md', 'orders.js'} <= set(bundle.namelist())
        assert manifest['permissions'] == ['webRequest']
        assert manifest['manifest_version'] == 3 and 'externally_connectable' not in manifest
        scripts = [item for entry in manifest['content_scripts'] for item in entry['js']]
        for name in scripts + [manifest['background']['service_worker']]:
            subprocess.run(['node', '--check'], input=bundle.read(name), check=True, timeout=10)
    subprocess.run(['node', 'tests/hll_extension.cjs'], check=True, cwd=root, timeout=20)
