"""首次扫描、存量规格、歧义及两仓隔离。目录与物料均由测试构造。"""
import gzip
import json

import pytest

from app import app, db, Material, Warehouse, LocationInventory
from tests.test_material_qr_label import material_fixture

EAN = '3606480221927'
MODEL = 'CVS100N TM63D 4P3D'
PATHS = ['/mobile/api/stock_lookup', '/api/material/info']


@pytest.fixture()
def scanner(material_fixture, tmp_path, monkeypatch):
    client, _ = material_fixture
    monkeypatch.setattr(app, 'instance_path', str(tmp_path))
    monkeypatch.setattr('services.stock_primitives.location_management_enabled', lambda: True)
    with gzip.open(tmp_path / 'schneider_gtin.json.gz', 'wt', encoding='utf-8') as out:
        json.dump({
            EAN.zfill(14): ['LV510485', MODEL, '单品'],
            '23606480221921': ['LV510485', MODEL, '箱'],
            '03606480221910': ['LV510484', 'CVS100N TM50D 4P3D', '单品'],
            '03606480221934': None,
        }, out)

    def lookup(path, code=EAN, wh='QRWH', enabled='1'):
        return client.get(path, query_string=dict(code=code, warehouse=wh, stock_barcode=enabled))
    return lookup


@pytest.mark.parametrize('path', PATHS)
def test_order_reference_required_even_when_catalog_model_matches(scanner, path):
    with app.app_context():
        add_part('SPEC-ONLY', MODEL)
        add_part('REORDERED', 'CVS100N-4P3D-TM63D')
        add_part('OTHER-REF', MODEL + ' LV510485H')
        db.session.commit()
    for code in (EAN, '23606480221921'):
        result = scanner(path, code)
        assert result.status_code == 404 and result.json['success'] is False
        assert 'LV510485' in result.json['msg'] and not result.json.get('data')
        assert '未匹配到该订货号' in result.json['msg']
    with app.app_context():
        add_part('BY-REF', 'LV510485')
        db.session.commit()
    assert scanner(path).json['data']['code'] == 'BY-REF'


@pytest.mark.parametrize('path', PATHS)
def test_duplicate_reference_despite_different_names_and_specs(scanner, path):
    with app.app_context():
        add_part('FIRST', 'LV510485')
        add_part('SECOND', '不同型号（lv510485）').name = '另一个名称'
        db.session.commit()
    result = scanner(path)
    assert result.status_code == 404 and '同一订货号已有多条物料档案' in result.json['msg']
    assert not result.json.get('data')


@pytest.mark.parametrize('path', PATHS)
def test_inactive_reference_is_not_a_new_product(scanner, path):
    with app.app_context():
        add_part('DISABLED', 'LV510485', status='inactive')
        db.session.commit()
    result = scanner(path)
    assert not result.json['success'] and '停用' in result.json['msg']
    assert not result.json.get('data')


def test_normalize_gtin():
    from services.schneider_barcode import normalize_gtin
    assert normalize_gtin(EAN) == '03606480221927'
    assert normalize_gtin('23606480221921') == '23606480221921'
    for invalid in ('0000000000000', '3606480221928', 'TC62025QMF', '1234'):
        assert normalize_gtin(invalid) is None


def test_cvs_model():
    from services.schneider_barcode import cvs_model
    assert cvs_model(MODEL) == cvs_model('CVS100N-4P3D-TM63D')
    assert cvs_model(MODEL) != cvs_model('CVS100N TM63D 3P3D')
    assert cvs_model('CVS100N TM63D') is None


def test_matches_schneider_spec():
    from services.schneider_barcode import matches_schneider_spec
    assert matches_schneider_spec('断路器 ＬＶ５１０４８５', 'LV510485')
    assert matches_schneider_spec('INS125 3P 28910', '28910')
    assert not matches_schneider_spec('LRD10C', 'LRD10')
    assert not matches_schneider_spec('CVS100N TM63D 4P3D-H', 'LV510485')
    assert not matches_schneider_spec(MODEL, 'LV510485')
    assert not matches_schneider_spec('LV510485-H', 'LV510485')
    assert not matches_schneider_spec('', '')


def add_part(code, spec, brand='施耐德', status='active'):
    # 模拟升级前存量数据（包含已存在的重号），新建写入拦截另由 test_scan_enrollment 验证。
    db.session.execute(Material.__table__.insert().values(
        code=code, name='测试物料', spec=spec, brand=brand, status=status, stock=0))
    return Material.query.filter_by(code=code).one()


@pytest.mark.parametrize('path', PATHS)
@pytest.mark.parametrize('spec', ['lv510485', '断路器（LV510485）', MODEL + ' LV510485', 'LV510485 (4P)'])
def test_resolve_schneider_barcode(scanner, path, spec):
    with app.app_context():
        item = add_part('LOCAL', spec)
        add_part('OTHER', 'LV510485', '其他品牌')
        add_part('OLD', MODEL, status='inactive')
        add_part('SUFFIX', 'LV510485H')
        add_part('POLES', 'CVS100N TM63D 3P3D')
        add_part('SERIES', 'CVS100F TM63D 4P3D')
        second = Warehouse(code='WHB', name='测试乙仓', status='active')
        db.session.add(second)
        for wh, qty in [(Warehouse.query.filter_by(code='QRWH').one(), 2), (second, 7)]:
            db.session.add(LocationInventory(material=item, warehouse=wh, location='L', quantity=qty))
        db.session.commit()
    for wh, qty, gtin in [('QRWH', 2, EAN), ('WHB', 7, '23606480221921')]:
        result = scanner(path, gtin, wh)
        assert result.status_code == 200, result.json
        data = result.json['data']
        assert data['code'] == 'LOCAL' and data['stock'] == qty
        assert 'LV510485' in data['barcode_note'] and MODEL in data['barcode_note']
        assert ('箱' in data['barcode_note']) == (wh == 'WHB')
    assert scanner(path, wh='NO-SUCH-WH').status_code == 400
    assert scanner(path, enabled='0').status_code >= 400
    with app.app_context():
        assert Material.query.filter_by(code='LOCAL').one().spec == spec
        assert Material.query.count() == 7


@pytest.mark.parametrize('path', PATHS)
def test_barcode_no_guessing(scanner, path, tmp_path):
    with app.app_context():
        add_part('X', MODEL + '（LV510485）')
        add_part('Y', 'LV510485')
        add_part('FUZZY', 'AB3606480221928')
        db.session.commit()
    for code, reason in [(EAN, '多条'), ('3606480221910', 'LV510484'),
                         ('3606480221934', '冲突'), ('3606480221928', '校验'),
                         ('4006381333931', '未收录')]:
        result = scanner(path, code)
        assert not result.json['success'] and reason in result.json['msg'], result.json
        assert not result.json.get('data')
    with app.app_context():
        add_part(EAN, '内部编码优先', '其他品牌')
        db.session.commit()
    assert scanner(path).json['data']['code'] == EAN
    (tmp_path / 'schneider_gtin.json.gz').write_bytes(b'invalid')
    assert '不可用' in scanner(path, '3606480221910').json['msg']
