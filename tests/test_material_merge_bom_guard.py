"""U01 物料合并不得制造普通 BOM 自引用、循环或同产品同版本。"""
import pytest

from tests import test_material_merge as legacy
from tests.test_material_merge_human import client

w = legacy.app_module


@pytest.fixture
def pair(client):
    with w.app.app_context():
        unit = w.Unit(code='PCS', name='件')
        w.db.session.add(unit)
        w.db.session.flush()
        ids = {}
        for code in ('SRC', 'DST', 'AUX', 'ALT'):
            mat = w.Material(code=code, name='同名件', unit_id=unit.id, stock=2, status='active')
            w.db.session.add(mat)
            w.db.session.flush()
            ids[code] = mat.id
            w.db.session.add(w.StockTransaction(material_id=mat.id, transaction_type='in', quantity=2))
        w.db.session.commit()
        return ids


def add_recipes(ids, recipes):
    with w.app.app_context():
        for parent, child, version, status in recipes:
            bom = w.BOM(bom_no=f'{parent}-{version}', product_code=parent,
                        product_name='同名件', version=version, status=status)
            bom.items.append(w.BOMItem(material_id=ids[child], unit_id=w.Unit.query.one().id, quantity=1))
            w.db.session.add(bom)
        w.db.session.commit()


def snapshot():
    with w.app.app_context():
        return {
            model.__tablename__: w.db.session.execute(model.__table__.select().order_by(model.id)).all()
            for model in (w.Material, w.BOM, w.BOMItem, w.AIMaterialAlias, w.StockTransaction, w.LocationInventory)
        }


def preview(client):
    return client.post('/material/merge_preview', json={
        'source_code': 'SRC', 'target_code': 'DST', 'manual_review': True,
    }, headers=legacy.AJAX_HEADERS)


@pytest.mark.parametrize('recipes,reason', [
    ([('SRC', 'DST', 'V1', 'active')], '循环'),
    ([('DST', 'SRC', 'V1', 'active')], '循环'),
    ([('DST', 'SRC', 'V1', 'inactive')], '循环'),
    ([('SRC', 'AUX', 'V1', 'active'), ('AUX', 'DST', 'V1', 'active')], '循环'),
    ([('DST', 'AUX', 'V1', 'active'), ('AUX', 'SRC', 'V2', 'active')], '循环'),
    ([('SRC', 'ALT', 'V1', 'active'), ('DST', 'AUX', 'V1', 'active')], '同版本'),
    ([('SRC', 'ALT', 'V1', 'inactive'), ('DST', 'AUX', 'V1', 'active')], '同版本'),
])
def test_check_material_merge_bom(client, pair, recipes, reason):
    token = preview(client).get_json()['data']['preview_token']
    add_recipes(pair, recipes)
    before = snapshot()
    # 旧预览之后新增配方。人工确认同一物料也不能绕过 BOM 约束。
    execution = client.post(f"/material/{pair['SRC']}/merge", json={
        'target_code': 'DST', 'confirm': True, 'identity_confirmed': True,
        'admin_password': 'admin', 'preview_token': token,
    }, headers=legacy.AJAX_HEADERS)
    for response in (preview(client), execution):
        assert response.status_code == 400, response.get_json()
        assert reason in response.get_json()['msg']
    assert snapshot() == before


def test_merge_material_duplicates_rejects_cycle_without_http(client, pair):
    add_recipes(pair, [('SRC', 'DST', 'V1', 'active')])
    before = snapshot()
    with pytest.raises(ValueError, match='循环'):
        legacy._merge(pair['DST'], pair['SRC'])
    assert snapshot() == before


def test_material_merge_rechecks_graph_under_lock(client, pair, monkeypatch):
    from services import material_merge_preview

    add_recipes(pair, [('SRC', 'AUX', 'V1', 'active')])
    token = preview(client).get_json()['data']['preview_token']
    require = material_merge_preview.require_merge_preview
    before = {}

    def change_before_lock(*args, **kwargs):
        # 模拟另一人恰在请求初检与写锁之间补上最后一段路径。
        add_recipes(pair, [('AUX', 'DST', 'V1', 'active')])
        before.update(snapshot())
        return require(*args, **kwargs)

    monkeypatch.setattr(material_merge_preview, 'require_merge_preview', change_before_lock)
    response = client.post(f"/material/{pair['SRC']}/merge", json={
        'target_code': 'DST', 'confirm': True, 'identity_confirmed': True,
        'admin_password': 'admin', 'preview_token': token,
    }, headers=legacy.AJAX_HEADERS)
    assert response.status_code == 400 and '循环' in response.get_json()['msg']
    assert before == snapshot()


@pytest.mark.parametrize('second', [False, True])
def test_material_merge_preserves_distinct_bom_versions_and_common_child(client, pair, second):
    recipes = [('SRC', 'ALT', 'V1', 'active')]
    if second:
        recipes.append(('DST', 'ALT', 'V2', 'active'))
    add_recipes(pair, recipes)
    result = legacy._post_merge_with_preview(client, f"/material/{pair['SRC']}/merge", json={
        'target_code': 'DST', 'confirm': True, 'identity_confirmed': True,
    }, headers=legacy.AJAX_HEADERS)
    assert result.status_code == 200 and result.get_json()['status'] == 'success', result.get_json()
    with w.app.app_context():
        assert sorted((b.product_code, b.version, b.items[0].material.code) for b in w.BOM.query.all()) == [
            ('DST', version, 'ALT') for _, _, version, _ in recipes]
        assert w.Material.query.count() == 3
        assert w.db.session.get(w.Material, pair['DST']).stock == 4
