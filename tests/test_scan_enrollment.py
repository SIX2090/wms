"""扫码建档，独立 SQLite 业务回归。"""
import uuid

import pytest
from sqlalchemy import insert
from app import app, db, Material, Unit, MaterialCategory, User
from tests.test_material_qr_label import material_fixture
from tests.test_schneider_barcode import scanner, EAN, MODEL

BASE = '/mobile/api/enroll/'
REF = 'LV510485'


@pytest.fixture
def scan(material_fixture, scanner):
    client, _ = material_fixture
    with app.app_context():
        db.session.add_all([Unit(code='EA', name='个'), MaterialCategory(code='102', name='断路器')])
        db.session.commit()
        params = dict(action='create', code=EAN, reference=REF, name='断路器', warehouse='QRWH',
                      category_id=MaterialCategory.query.one().id, unit_id=Unit.query.one().id,
                      request_id=str(uuid.uuid4()))
    return client, params


def _lookup(client, **kw):
    return client.get(BASE + 'lookup', query_string=dict(warehouse='QRWH', **kw)).get_json()['data']


def _legacy(code, spec, status='active'):
    with app.app_context():
        db.session.execute(insert(Material.__table__).values(code=code, name=code, brand='施耐德',
                                                            spec=spec, status=status))
        db.session.commit()


def test_material_enrollment_without_warehouse(scan, monkeypatch):
    from app import Warehouse, StockTransaction

    def unexpected(*args, **kwargs):
        pytest.fail('纯物料建档不应查询仓库或库存')

    client, data = scan
    data.pop('warehouse')
    with app.app_context():
        Warehouse.query.update({'status': 'inactive'})
        db.session.commit()
        before = StockTransaction.query.count()
        old_ids = {m.id for m in Material.query.all()}
    # 先验证实际 HTTP 契约，再监测内部调用，旧版也能直接复现实质差异。
    lookup = client.get(BASE+'lookup', query_string=dict(code=EAN))
    assert lookup.status_code == 200, lookup.json
    assert lookup.json['data']['state'] == 'new'
    for fn in ('routes.scan_enrollment.validate_inventory_warehouse',
               'services.enrollment_commands.validate_inventory_warehouse',
               'routes.scan_enrollment.get_warehouse_stock_quantities'):
        monkeypatch.setattr(fn, unexpected)
    opts = client.get(BASE+'options?scope=material').json['data']
    assert 'warehouses' not in opts and opts['categories'] and opts['units']
    assert opts['brands'] and all(set(b) == {'id', 'code', 'name', 'english_name'} for b in opts['brands'])
    assert 'aliases' in client.get(BASE+'options').json['data']['brands'][0]
    assert 'enWh' not in client.get('/mobile/enroll').get_data(as_text=True)
    assert client.get(BASE+'lookup', query_string=dict(code=EAN)).json['data']['state'] == 'new'
    response = client.post(BASE+'save', json=data)
    assert response.status_code == 200, response.json
    assert client.post(BASE+'save', json=data).json == response.json
    assert client.post(BASE+'save', json=dict(data, request_id=str(uuid.uuid4()))).status_code == 409
    hit = client.get(BASE+'lookup', query_string=dict(code=EAN)).json['data']
    assert hit['state'] == 'existing' and hit['bound'] and 'stock' not in hit['items'][0]
    for action in ('unbind', 'bind'):
        saved = client.post(BASE+'save', json=dict(
            action=action, request_id=str(uuid.uuid4()), code=hit['code'], reference=REF,
            material_id=hit['items'][0]['id'],
        ))
        assert saved.status_code == 200, saved.json
    with app.app_context():
        assert StockTransaction.query.count() == before
        assert {m.id for m in Material.query.all()} == old_ids | {hit['items'][0]['id']}
        created = Material.query.filter_by(code=response.json['data']['code']).one()
        assert created.id not in old_ids and created.stock == 0
    _legacy('OLD', 'XA2AA51', 'inactive')
    assert client.get(BASE+'lookup', query_string=dict(reference='XA2AA51')).json['data']['state'] == 'inactive'


def test_enroll_concurrent_devices(scan, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine
    from app import Warehouse, StockTransaction
    from models import ManufacturerReference, ManufacturerBarcode, EnrollmentReceipt

    _, data = scan
    barrier = Barrier(2)
    engine = create_engine('sqlite:///' + (tmp_path / 'enroll.db').as_posix())
    with app.app_context():
        db.session.remove()
        previous = db.engines[None]
        assert str(previous.url) == 'sqlite:///:memory:'
        db.engines[None] = engine
        try:
            db.create_all()
            db.session.add_all([User(username='mobile', role='admin', password_hash='unused',
                                     must_change_password=False),
                                Warehouse(code='QRWH', name='测试仓', is_default=True, status='active'),
                                Unit(code='EA', name='个'), MaterialCategory(code='102', name='断路器')])
            db.session.commit()
            uid = User.query.one().id
            data.update(category_id=MaterialCategory.query.one().id, unit_id=Unit.query.one().id)
            db.session.remove()

            def post(name):
                device = app.test_client()
                with device.session_transaction() as session:
                    session['_user_id'] = str(uid)
                    session['_fresh'] = True
                barrier.wait(timeout=15)
                return device.post(BASE + 'save', json=dict(data, name=name, request_id=str(uuid.uuid4()))).status_code

            with ThreadPoolExecutor(max_workers=2) as executor:
                statuses = list(executor.map(post, ('甲', '乙')))
            assert sorted(statuses) == [200, 409]
            assert Material.query.one().stock == 0
            assert StockTransaction.query.count() == 0
            assert ManufacturerReference.query.count() == ManufacturerBarcode.query.count() == 1
            assert EnrollmentReceipt.query.count() == 1
        finally:
            db.session.remove()
            db.engines[None] = previous
            engine.dispose()


def test_enroll_history_atomic_and_desktop(scan):
    client, _ = scan
    _legacy('LEGACY', REF)
    _legacy('DUP1', 'XA2AA51')
    _legacy('DUP2', 'xa2aa51')
    rows = client.get(BASE+'history').json['data']['rows']
    assert len([r for r in rows if r['state'] == 'duplicate']) == 2
    row = next(r for r in rows if r['code'] == 'LEGACY')
    assert row['state'] == 'unique' and len(row['pending']) == 2
    payload = dict(action='batch', request_id=str(uuid.uuid4()),
                   selections=[[row['id'], REF, c] for c in row['pending']])
    bad = dict(payload, selections=payload['selections']+[[row['id'], 'WRONG', '03606480221910']])
    assert client.post(BASE+'save', json=bad).status_code == 409
    assert not _lookup(client, code=EAN)['bound']
    assert client.post(BASE+'save', json=payload).status_code == 200
    assert _lookup(client, code='23606480221921')['bound']
    result = client.post('/material/add', data=dict(code='XTRA', name='另一个品名', brand='施耐德', spec='lv510485'))
    assert result.status_code == 400, result.json
    with app.app_context():
        assert not Material.query.filter_by(code='XTRA').first()
        assert Material.query.filter_by(code='LEGACY').one().spec == REF


@pytest.mark.parametrize('code,ref', [
    ('3606480221927','LV510485'), ('23606480221921','LV510485'),
    ('3606480221910','LV510484'), ('3606480221934','LV510486'),
    ('3606481997661','C10F3MA100'), ('3606487513339','XA2AA51'),
])
def test_six_enrollment_codes(scan, code, ref, tmp_path):
    import gzip
    import json
    client, _ = scan
    with gzip.open(tmp_path/'schneider_gtin.json.gz','wt',encoding='utf-8') as out:
        json.dump({code.zfill(14): [ref, '', '箱' if len(code)==14 else '单品']},out)
    assert _lookup(client, code=code)['reference'] == ref


def test_register_scan_enrollment(scan):
    from bs4 import BeautifulSoup
    client, data = scan
    home = BeautifulSoup(client.get('/mobile/').data, 'html.parser')
    entries = home.select('a[href="/mobile/enroll"]')
    assert len(entries) == 1 and entries[0].get_text(strip=True) == '扫码建档'
    assert client.get('/mobile/enroll').status_code == 200
    assert client.get(BASE + 'options').json['data']['can_write']
    assert _lookup(client, code=EAN)['state'] == 'new'
    first = client.post(BASE + 'save', json=data)
    assert first.status_code == 200, first.json
    assert client.post(BASE + 'save', json=data).json == first.json
    assert client.post(BASE + 'save', json=dict(data, name='改名')).status_code == 409
    assert client.post(BASE + 'save', json=dict(data, request_id=str(uuid.uuid4()))).status_code == 409
    result = _lookup(client, code=EAN)
    assert result['state'] == 'existing' and result['bound']
    assert result['items'][0]['code'] == '102001'
    assert result['items'][0]['stock'] == 0
    assert _lookup(client, reference='ｌｖ５１０４８５')['state'] == 'existing'
    with app.app_context():
        saved = Material.query.filter_by(code='102001').one()
        assert saved.stock == 0 and saved.brand == '施耐德' and saved.spec == REF
        assert Material.query.count() == 2
    assert client.get('/material/' + str(result['items'][0]['id'])).json['material']['code'] == '102001'


def test_enrollment_legacy_and_duplicates(scan):
    client, data = scan
    _legacy('TECH', MODEL)
    assert _lookup(client, code=EAN)['state'] == 'review'
    assert client.post(BASE + 'save', json=data).status_code == 409
    _legacy('REF', '其他规格（lv510485）')
    result = _lookup(client, code=EAN)
    assert result['state'] == 'existing' and result['items'][0]['code'] == 'REF'
    _legacy('OTHER', REF)
    assert _lookup(client, code=EAN)['state'] == 'duplicate'
    assert client.post(BASE + 'save', json=data).status_code == 409
    _legacy('OFF', 'LV510484', 'inactive')
    assert _lookup(client, code='3606480221910')['state'] == 'inactive'
    assert _lookup(client, reference='LV510485H')['state'] == 'new'


def test_material_identity_guard(scan):
    from services.scan_identity import _extract_reference
    assert _extract_reference('断路器（lv510485）') == REF
    assert _extract_reference(MODEL) == ''
    assert _extract_reference('LC1D95M7C') != _extract_reference('LC1D95M7')
    _legacy('OFF', 'lc1d95m7c', 'inactive')
    assert _extract_reference('交流接触器 LC1D95M7C 220V') == 'LC1D95M7C'
    with app.app_context():
        db.session.add(Material(code='AUTO', name='自动建档', spec='LC1D95M7C'))
        with pytest.raises(ValueError, match='核对品牌'):
            db.session.flush()
        db.session.rollback()
    with app.app_context():
        db.session.add(Material(code='A', brand='Schneider Electric', name='不同名称', spec='ＬＣ１Ｄ９５Ｍ７Ｃ'))
        with pytest.raises(ValueError, match='订货号'):
            db.session.flush()
        db.session.rollback()
        row = Material(code='B', brand='其他', name='同型号', spec='LC1D95M7C')
        db.session.add(row)
        db.session.commit()
        row.brand = '施耐德'
        with pytest.raises(ValueError, match='订货号'):
            db.session.flush()
        db.session.rollback()
        db.session.add_all([Material(code=k, name=k, brand='施耐德', spec='LANN11N') for k in ['E', 'F']])
        with pytest.raises(ValueError, match='订货号'):
            db.session.flush()
        db.session.rollback()


def test_enroll_excel_different_names(scan):
    from tests.test_material_dedupe_name_spec_brand import _make_xlsx, _import
    client, _ = scan
    _legacy('OFF', '订货号：LC1D95M7C', 'inactive')
    assert _lookup(client, reference='LC1D95M7C')['state'] == 'inactive'
    buf = _make_xlsx([
        ['EXT1', '不同名称', 'lc1d95m7c', '施耐德', 0],
        ['EXT2', '交流接触器', 'LC1D95M7', '施耐德', 0],
        ['EXT3', '三相接触器', 'ＬＣ１Ｄ９５Ｍ７', 'Schneider Electric', 0],
    ])
    response = _import(client, buf).get_json()
    assert response['count'] == 1, response
    with app.app_context():
        assert [m.code for m in Material.query.filter(Material.code.like('EXT%'))] == ['EXT2']


def test_enroll_binding(scan, tmp_path):
    client, data = scan
    _legacy('P', REF)
    for code in [EAN, '23606480221921']:
        lookup = _lookup(client, code=code)
        assert not lookup['bound']
        mid = lookup['items'][0]['id']
        response = client.post(BASE+'save', json=dict(data, action='bind', code=code, material_id=mid,
                                                      request_id=str(uuid.uuid4())))
        assert response.status_code == 200, response.json
        assert _lookup(client, code=code)['bound']
    (tmp_path/'schneider_gtin.json.gz').write_bytes(b'bad')
    assert _lookup(client, code=EAN)['reference'] == REF
    assert client.get('/mobile/api/stock_lookup', query_string=dict(code=EAN, warehouse='QRWH',
                                                                   stock_barcode=1)).json['data']['code'] == 'P'
    assert client.post(BASE+'save', json=dict(data, action='unbind', material_id=mid)).status_code == 200
    assert _lookup(client, code=EAN)['state'] == 'unknown'
    assert _lookup(client, code='23606480221921')['bound']


def test_enroll_permissions_and_bad_codes(scan):
    client, data = scan
    for wrong in [EAN, 'TC62025QMF', 'CVS100N-TM63D-4P3D']:
        assert _lookup(client, reference=wrong)['state'] == 'unknown'
    for code in ['TC62025QMF','4006381333931','3606480221928','3606480221934','https://other.invalid/abc']:
        assert _lookup(client, code=code)['state'] == 'unknown'
    for code in ['(01)03606480221927(21)ABC', ']C1010360648022192710ABC',
                 'https://id.gs1.org/01/03606480221927/21/ABC']:
        assert _lookup(client, code=code)['reference'] == REF
    assert client.post(BASE+'save', json=dict(data, reference='LV510484')).status_code == 409
    assert client.post(BASE+'save', json=dict(data, stock=8)).status_code == 400
    with app.app_context():
        User.query.one().role = 'sales'
        db.session.commit()
    assert not client.get(BASE+'options').json['data']['can_write']
    assert 'suppliers' not in client.get(BASE+'options').json['data']
    assert client.post(BASE+'save', json=data).status_code == 403
    assert client.get(BASE+'history').status_code == 403
