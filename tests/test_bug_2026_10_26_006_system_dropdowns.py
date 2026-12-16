"""System candidate completeness and viewport regression, using real page scripts."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_actual_system_dropdown_scripts():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required for actual dropdown scripts')
    from tests.template_config import detail_globals
    configs = {**detail_globals('in'), **detail_globals('out')}
    run = subprocess.run([node, '--max-old-space-size=96', str(ROOT / 'tests/frontend_system_dropdowns.cjs'), json.dumps(configs)],
                         cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    result = json.loads(run.stdout)
    assert result['passed'] == 31 and result['failed'] == 0


@pytest.fixture
def picker_client():
    sys.path.insert(0, str(ROOT / 'app'))
    import app as module
    with module.app.app_context():
        module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        module.db.drop_all()
        module.db.create_all()
        user = module.User(username='dropdown-qa', password_hash='qa-no-login')
        module.db.session.add(user)
        for n in range(1, 126):
            module.db.session.add(module.Contract(contract_no='QA-%03d' % n,
                                                  project_name='候选工程%03d' % n, status='active'))
            module.db.session.add(module.Employee(code='QA-%03d' % n, name='候选员工%03d' % n))
        module.db.session.add(module.Contract(contract_no='OTHER', project_name='其他工程', status='active'))
        module.db.session.add(module.Employee(code='OTHER', name='其他员工'))
        module.db.session.commit()
        user_id = user.id
    client = module.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user_id)
        session['user_id'] = str(user_id)
        session['_fresh'] = True
    yield client, module


@pytest.mark.parametrize('entity', ['contract', 'employee'])
def test_picker_api_does_not_silently_drop_match_51_and_later(picker_client, entity):
    client, _ = picker_client
    url = '/api/contracts?keyword=候选' if entity == 'contract' else '/employee/api/search?q=候选'
    response = client.get(url)
    assert response.status_code == 200
    data = response.get_json()
    assert data['status'] == 'success'
    rows = data['data']['contracts'] if entity == 'contract' else data['data']
    assert len(rows) == 125
    codes = [row['contract_no'] if entity == 'contract' else row['code'] for row in rows]
    assert codes == ['QA-%03d' % n for n in range(1, 126)]
    assert (data['data']['total'] if entity == 'contract' else data['total']) == 125
    assert len(set(codes)) == 125


@pytest.mark.parametrize('entity', ['contract', 'employee'])
def test_picker_exact_empty_and_auth_contracts_are_preserved(picker_client, entity):
    client, module = picker_client
    url = '/api/contracts?keyword=' if entity == 'contract' else '/employee/api/search?q='
    exact = client.get(url + 'QA-125').get_json()
    rows = exact['data']['contracts'] if entity == 'contract' else exact['data']
    assert len(rows) == 1
    missing = client.get(url + 'missing-candidate').get_json()
    assert (missing['data']['contracts'] if entity == 'contract' else missing['data']) == []
    anonymous = module.app.test_client().get(url + '候选')
    assert anonymous.status_code in (302, 401)


def test_contract_search_active_candidates_and_historical_lookup(picker_client):
    client, module = picker_client
    with module.app.app_context():
        module.db.session.add_all([
            module.Contract(contract_no='1129', project_name='历史工程', status='inactive'),
            module.Contract(contract_no='HD261129', project_name='进行中工程', status='active'),
        ])
        module.db.session.commit()

    response = client.get('/api/contracts?keyword=1129&active_only=1')
    assert response.status_code == 200
    assert response.cache_control.no_store
    candidates = response.json['data']
    assert candidates['inactive_exact'] is True
    assert len(candidates['contracts']) == 1
    selected = candidates['contracts'][0]
    assert selected['contract_no'] == 'HD261129' and selected['id'] > 0
    history = client.get('/api/contracts?keyword=1129').json['data']['contracts']
    assert {item['contract_no'] for item in history} == {'1129', 'HD261129'}


def test_outbound_contract_quick_picker_reads_fresh_active_archives(picker_client):
    client, module = picker_client
    with module.app.app_context():
        item = module.Contract(contract_no='OUT-AUDIT', project_name='旧工程', status='active')
        module.db.session.add(item)
        module.db.session.commit()
        item_id = item.id
    url = '/api/options/contract_active?kw=OUT-AUDIT'
    response = client.get(url)
    assert response.cache_control.no_store
    assert [(x['id'], x['name']) for x in response.json['data']] == [(item_id, '旧工程')]
    with module.app.app_context():
        item = module.db.session.get(module.Contract, item_id)
        item.project_name = '新工程'
        module.db.session.commit()
    assert [x['name'] for x in client.get(url).json['data']] == ['新工程']
    with module.app.app_context():
        module.db.session.get(module.Contract, item_id).status = 'inactive'
        module.db.session.commit()
    assert client.get(url).json['data'] == []


@pytest.mark.parametrize('page,expected', [
    ('material_add.html', ['WMS.positionDropdown(unitSearch', 'WMS.positionDropdown(supplierSearch']),
    ('in_order_add.html', ['WMS.positionDropdown(searchInput']),
    ('in_order.html', ['WMS.positionDropdown(input, dropdown']),
    ('out_order_add.html', ['WMS.positionDropdown(pickerInput, pickerDropdown']),
    ('material.html', ['WMS.positionDropdown(input, menu']),
    ('subcontract_detail.html', ['WMS.positionDropdown(input, dropdown']),
    ('ai_location_recommendation.html', ['WMS.positionDropdown(this, document.getElementById']),
])
def test_custom_picker_uses_existing_viewport_helper(page, expected):
    assets = {'material_add.html': 'material-add.js', 'material.html': 'material-list.js'}
    path = ROOT / ('app/static/js/pages/' + assets[page] if page in assets else 'app/templates/' + page)
    from tests.frontend_page_source import page_source
    source = page_source(path) if path.suffix == '.html' else path.read_text(encoding='utf-8')
    assert all(call in source for call in expected)
