"""工程 BOM 多来源、损耗、版本和跨窗口保护。"""
import pytest

import app as w
from tests.test_project_equipment_http import engineering_case, receipt_case


def _payload():
    return dict(revision_id=None, token='', scope='工程', note='初版',
                rows=[dict(id=cab, code='RETRY', page=i, cab=cab, qty='150', unit='个',
                           mode='百分比', arg='3', ack=True) for i, cab in enumerate(['A', 'B'], 1)])


def test_project_bom_workbench_save_project_sheet_and_publish_project_sheet(engineering_case):
    client, (cid, _, wid, mid) = engineering_case
    root = f'/contract/{cid}/project-bom'
    with w.app.app_context():
        w.db.session.get(w.Material, mid).unit.name = '个'
        w.db.session.commit()
    assert '工程 BOM 工作台' in client.get(root + '/workbench').get_data(as_text=True)
    data = _payload()
    saved = client.post(root + '/draft', json=data)
    assert saved.status_code == 200 and saved.json['token']
    assert client.post(root + '/draft', json=data).status_code == 409
    data['token'] = saved.json['token']
    assert client.post(root + '/publish', json={**data, 'scope': ''}).status_code == 400
    first = client.post(root + '/publish', json=data)
    assert first.status_code == 200, first.json
    url = root + f'/shortage?warehouse_id={wid}'
    assert client.get(url).json['rows'][0]['total'] == 309
    assert client.post(root + '/publish', json=data).status_code == 409
    assert client.post(root + '/save', json=dict(mode='replace', revision_id=first.json['id'], items=[])).status_code == 409
    data.update(revision_id=first.json['id'], token='', scope='分柜')
    assert client.post(root + '/publish', json=data).status_code == 200
    assert client.get(url).json['rows'][0]['total'] == 310
    assert client.post(root + '/draft', json=data).status_code == 409
    with w.app.app_context():
        w.User.query.filter_by(username='retry-test').one().role = 'warehouse'
        w.db.session.commit()
    for path in ('/draft', '/publish'):
        assert client.post(root + path, json=data).status_code in (302, 403)


@pytest.mark.parametrize('mode,arg,qty,total', [
    ('百分比', '3', '250', 515), ('固定量', '2', '40', 82), ('已含损耗', '', '40', 80),
    ('百分比', '1', '0.25', .51), ('无需预留', '', '1.23', 2.46),
])
def test_calculate_sheet_totals(engineering_case, mode, arg, qty, total):
    client, (cid, _, wid, mid) = engineering_case
    with w.app.app_context():
        w.db.session.get(w.Material, mid).unit.name = '米'
        w.db.session.commit()
    root = f'/contract/{cid}/project-bom'
    data = _payload()
    for row in data['rows']:
        row.update(unit='米', mode=mode, arg=arg, qty=qty)
    for invalid in [dict(mode='待核对'), dict(ack=False), dict(unit='件'), dict(qty='NaN'),
                    dict(code='不存在'), dict(plan=1), dict(id='B')]:
        bad = [{**data['rows'][0], **invalid}, data['rows'][1]]
        assert client.post(root + '/publish', json={**data, 'rows': bad}).status_code == 400
    result = client.post(root + '/publish', json=data)
    assert result.status_code == 200, result.json
    assert client.get(root + f'/shortage?warehouse_id={wid}').json['rows'][0]['total'] == total



def test_register_project_sheet_routes(engineering_case):
    from models.documents import ProjectBOMRevision, ProjectBOMSheet

    client, (cid, _, _, mid) = engineering_case
    root = f'/contract/{cid}/project-bom'
    with w.app.app_context():
        w.db.session.get(w.Material, mid).unit.name = '个'
        user = w.User(username='sheet-other', role='production', password_hash='unused', must_change_password=False)
        w.db.session.add(user)
        w.db.session.commit()
        uid = user.id
    second = w.app.test_client()
    with second.session_transaction() as login:
        login['_user_id'] = str(uid)
        login['_fresh'] = True
    data = _payload()
    data['rows'][0]['note'] = 'PRIVATE-CAB-A'
    data['cursor'] = dict(id='A', page=1, k='qty', cab='A')
    data['token'] = client.post(root + '/draft', json=data).json['token']
    assert 'PRIVATE-CAB-A' in client.get(root + '/workbench').get_data(as_text=True)
    assert 'PRIVATE-CAB-A' not in second.get(root + '/workbench').get_data(as_text=True)
    other = _payload()
    other['token'] = second.post(root + '/draft', json=other).json['token']
    headers = {'X-Idempotency-Key': 'source-1'}
    first = client.post(root + '/publish', json=data, headers=headers)
    assert first.status_code == 200
    assert client.post(root + '/publish', json=data, headers=headers).json == first.json
    assert client.post(root + '/publish', json={**data, 'scope': '分柜'}, headers=headers).status_code == 409
    assert second.post(root + '/publish', json=other).status_code == 409
    data.update(revision_id=first.json['id'], token='')
    data['rows'][0]['cab'] = 'C'
    assert client.post(root + '/publish', json=data).json['number'] == 2
    with w.app.app_context():
        assert ProjectBOMRevision.query.count() == 2
        assert ProjectBOMSheet.query.filter_by(owner_id=uid).one().token == other['token']
        assert w.db.session.get(ProjectBOMSheet, f"version:{first.json['id']}").content['rows'][0]['cab'] == 'A'
        assert w.db.session.get(w.Material, mid).stock == 0


def test_workbench_historical_total_without_source(engineering_case):
    import json
    import re

    client, (cid, _, _, _) = engineering_case
    root = f'/contract/{cid}/project-bom'
    old = client.post(root + '/save', json=dict(mode='replace', items=[dict(code='RETRY', quantity='1234567.89')]))
    assert old.status_code == 200
    html = client.get(root + '/workbench').get_data(as_text=True)
    version = json.loads(re.search('id="sheetData">(.*?)</script>', html).group(1))['versions'][0]
    row = version['rows'][0]
    assert row['mode'] == '历史汇总' and row['page'] is None and row['qty'] == '1234567.89'
    assert row['cab'] == '' and row['arg'] == ''


def test_sheet_long_paper_draft_and_grouped_plan(engineering_case):
    client, (cid, _, wid, _) = engineering_case
    root = f'/contract/{cid}/project-bom'
    data = _payload()
    data['rows'] = [dict(data['rows'][0], id=f'row-{i}', unit='工程测试件', page=i//50+1,
                         mode='固定量', arg='2', qty='1') for i in range(2000)]
    assert client.post(root + '/draft', json={**data, 'rows': data['rows'] + [dict(data['rows'][0], id='extra')]}).status_code == 400
    data['token'] = client.post(root + '/draft', json=data).json['token']
    data['rows'][-1]['arg'] = '3'
    assert client.post(root + '/publish', json=data).status_code == 400
    data['rows'][-1]['arg'] = '2'
    assert client.post(root + '/publish', json=data).status_code == 200
    assert client.get(root + f'/shortage?warehouse_id={wid}').json['rows'][0]['total'] == 2002


@pytest.mark.parametrize('publish', [False, True])
def test_contract_protects_sheet_on_single_and_batch_delete(engineering_case, publish):
    client, (cid, _, _, _) = engineering_case
    data = _payload()
    for row in data['rows']:
        row['unit'] = '工程测试件'
    action = 'publish' if publish else 'draft'
    assert client.post(f'/contract/{cid}/project-bom/{action}', json=data).status_code == 200
    for response in (client.post(f'/contract/{cid}/delete'), client.post('/contract/delete', json={'ids': [cid]})):
        assert response.status_code != 500
        assert response.json['status'] == 'error' and '工程 BOM' in response.json['msg']
    with w.app.app_context():
        assert w.db.session.get(w.Contract, cid) is not None


def test_workbench_continuous_detail_and_print_pagination():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / 'app'
    ui = '\n'.join((root / path).read_text(encoding='utf-8') for path in (
        'templates/project_bom_workbench.html', 'templates/project_bom.html',
        'static/js/pages/project-bom-workbench.js',
    ))
    for removed in ('原纸', '纸页', 'sheetCount', 'newpage', '跨页'):
        assert removed not in ui
    for retained in ('柜号', '物料编码', '物料名称', '规格型号', '打印预览', 'pRange', '@page'):
        assert retained in ui


def test_sheet_without_source_page_and_legacy_snapshot(engineering_case):
    from models.documents import ProjectBOMSheet

    client, (cid, _, wid, mid) = engineering_case
    root = f'/contract/{cid}/project-bom'
    with w.app.app_context():
        w.db.session.get(w.Material, mid).unit.name = '个'
        w.db.session.commit()
    data = _payload()
    data['cursor'] = dict(id='A', k='qty', cab='')
    for row in data['rows']:
        row.pop('page')
        row['cab'] = ''
    saved = client.post(root + '/draft', json=data)
    assert saved.status_code == 200, saved.json
    data['token'] = saved.json['token']
    first = client.post(root + '/publish', json=data)
    assert first.status_code == 200, first.json
    assert client.get(root + f'/shortage?warehouse_id={wid}').json['rows'][0]['total'] == 309
    key = f"version:{first.json['id']}"
    with w.app.app_context():
        snapshot = w.db.session.get(ProjectBOMSheet, key)
        assert all('page' not in row for row in snapshot.content['rows'])
        # Reproduce the immutable source format saved by the previous release.
        snapshot.content = {**snapshot.content, 'rows': [
            dict(row, page=i) for i, row in enumerate(snapshot.content['rows'], 1)
        ]}
        w.db.session.commit()
    data.update(revision_id=first.json['id'], token='')
    unchanged = client.post(root + '/publish', json=data)
    assert unchanged.status_code == 400 and unchanged.json['msg'] == '内容与当前版本一致'
    data['rows'][0]['qty'] = '151'
    assert client.post(root + '/publish', json=data).json['number'] == 2
    with w.app.app_context():
        assert w.db.session.get(ProjectBOMSheet, key).content['rows'][1]['page'] == 2
