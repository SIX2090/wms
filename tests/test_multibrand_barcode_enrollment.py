# -*- coding: utf-8 -*-
"""全品牌智能扫码建档、多格式产品目录导入、电脑端品牌条码管理及系统级防重回归测试。"""
import io
import json
import uuid

import pytest
from openpyxl import Workbook
from sqlalchemy import insert

from app import app, db, Material, MaterialCategory, Unit, User, Warehouse
from models import (
    BrandBarcodeConflict, BrandCatalogImportLog, BrandMaster, BrandProductCatalog,
    MaterialBarcodeBinding, MaterialBrandIdentity, StockTransaction,
)
from tests.test_material_qr_label import material_fixture
from tests.test_schneider_barcode import scanner


def _make_catalog_xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


@pytest.fixture
def multibrand_env(material_fixture, scanner):
    client, _ = material_fixture
    with app.app_context():
        db.session.add_all([
            Unit(code='EA', name='个'),
            Unit(code='SET', name='台'),
            MaterialCategory(code='101', name='PLC'),
            MaterialCategory(code='102', name='断路器'),
            MaterialCategory(code='115', name='西门子电器'),
        ])
        db.session.commit()
    return client


def test_lookup_package_label(multibrand_env, monkeypatch):
    from services.brand_catalog_service import lookup_package_label
    from services.brand_registry import ensure_default_brands

    with app.app_context():
        ensure_default_brands(commit=False)
        for key in ('V1SX32F', 'MITSUBISHI:GC:V1SX32', '3606480989121', '13606480989122'):
            assert lookup_package_label(key) is None
        sample = lookup_package_label('13606480989121')
        assert sample['catalog_status'] == 'pending_confirmation'
        assert sample['brand_code'] == 'schneider' and sample['order_code'] == 'XA2EVM4LC'
    monkeypatch.setattr('services.enrollment_lookup.lookup_local_catalog',
                        lambda **kw: dict(conflict=True, message='目录冲突'))
    data = multibrand_env.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='13606480989121',
    )).get_json()['data']
    assert data['state'] == 'unknown' and data['message'] == '目录冲突'


def test_single_package_label_candidates(multibrand_env, monkeypatch):
    monkeypatch.setattr('services.enrollment_lookup.lookup_external_mitsubishi_catalog', lambda **kw: None)
    monkeypatch.setattr('services.enrollment_lookup.lookup_cloud_barcode_api', lambda code: None)
    client = multibrand_env

    def scan(code, **fields):
        return client.get('/mobile/api/enroll/lookup', query_string=dict(
            code=code, **fields,
        )).get_json()['data']

    qr = '3V1SX32F           2600000001       20260421T76CN    '
    m = scan(qr)
    assert m['state'] == 'review'
    assert m['model'] == 'NF125-SXV 3P 16A' and not m['order_code']
    assert m['code'] == 'MITSUBISHI:GC:V1SX32F' and m['serial_number'] == '2600000001'
    assert not m['allow_raw_binding'] and m['category_code'] == '101'
    assert scan(m['code'], model='NF125-SXV 3P 20A')['state'] == 'conflict'
    assert scan(qr.replace('V1SX32F', 'V1SX32Z'))['state'] == 'unknown'
    carton = '13606480989121'
    s = scan(carton)
    assert s['state'] == 'review'
    assert s['order_code'] == 'XA2EVM4LC' and s['category_code'] == '102'
    assert s['quantity'] == 10 and s['package'] == '整箱' and s['code'] == carton
    assert scan(carton, reference='XA2EVM4L')['state'] == 'conflict'
    assert scan(carton[:-1] + '2')['state'] == 'unknown'
    for candidate in (m, s):
        assert candidate['candidate_only'] and not candidate['auto_bind']
        assert not candidate['barcode_verified'] and candidate['barcode_trust_grade'] == 'D'
        assert candidate['predicted_code'].startswith(candidate['category_code'])
    with app.app_context():
        unit = Unit.query.first()
        for code, brand, name, spec in [
            ('101900', '三菱', 'NF125-SXV 3P 16A', ''),
            ('101901', '三菱', 'NF125-SXV 3P 20A', ''),
            ('102900', '施耐德', '红灯', 'XA2EVM4LC'),
        ]:
            db.session.execute(insert(Material.__table__).values(
                code=code, name=name, brand=brand, spec=spec, stock=0, status='active',
                category_id=MaterialCategory.query.filter_by(code=code[:3]).one().id, unit_id=unit.id,
            ))
        db.session.commit()
    for raw, expected in ((qr.replace('2600000001', '2600000002'), '101900'), (carton, '102900')):
        hit = scan(raw)
        assert hit['state'] == 'existing' and [i['code'] for i in hit['items']] == [expected]
        assert 'stock' not in hit['items'][0]
        assert client.post('/mobile/api/enroll/save', json=dict(
            warehouse='QRWH', action='bind', request_id=str(uuid.uuid4()),
            code=hit['code'], material_id=hit['items'][0]['id'], reviewed=False,
        )).status_code == 409
    with app.app_context():
        assert not MaterialBarcodeBinding.query.filter(MaterialBarcodeBinding.barcode.in_([m['code'], carton])).first()


def test_mitsubishi_lot_qr_and_amber_carton(multibrand_env, monkeypatch):
    from services.barcode_parser import parse_barcode_payload
    from services.brand_registry import ensure_default_brands, get_brand_by_code
    from services.brand_rules import extract_brand_identity

    monkeypatch.setattr('services.enrollment_lookup.lookup_external_mitsubishi_catalog', lambda **kw: None)
    monkeypatch.setattr('services.enrollment_lookup.lookup_cloud_barcode_api', lambda code: None)
    client = multibrand_env
    qr = '4CC2H33F           8S0000001D       20260805T76CN' + ' ' * 35
    carton = '13606480989138'
    key = 'MITSUBISHI:GC:CC2H33F'
    parsed = parse_barcode_payload(qr)
    assert parsed.barcode_key == key and parsed.brand_code == 'mitsubishi'
    assert parsed.lot == '8S0000001D' and not parsed.serial
    assert parsed.production_date == '2026-08-05' and parsed.extra['factory_code'] == 'T76'
    assert not parsed.extra['allow_raw_binding']
    for bad in (qr.replace('8S0000001D', 'AB'), qr.replace('20260805', '20261305'),
                qr.replace('4CC', '3CC'), qr.replace('CC2H33F', '1234567')):
        assert not parse_barcode_payload(bad).usable_for_enrollment

    def scan(code, **fields):
        return client.get('/mobile/api/enroll/lookup', query_string=dict(code=code, **fields)).json['data']

    assert scan(qr.replace('CC2H33F', 'CC2H34F'))['state'] == 'unknown'
    assert scan(carton[:-1] + '9')['state'] == 'unknown'
    with app.app_context():
        ensure_default_brands(commit=False)
        brand = get_brand_by_code('mitsubishi')
        assert not extract_brand_identity(brand, spec='NFC60-HMXA 3P').complete
        unit = Unit.query.first()
        for code, brand_name, name, spec in [
            ('101910', '三菱', 'NFC60-HMXA 3P 20A', ''),
            ('101911', '三菱', 'NFC60-HMXA 2P 20A', ''),
            ('101912', '三菱', 'NFC60-HMXA 3P 25A', ''),
            ('102910', '施耐德', '指示灯（黄色）', 'XA2EVM5LC'),
            ('102911', '施耐德', '指示灯（红色）', 'XA2EVM4LC'),
        ]:
            db.session.execute(insert(Material.__table__).values(
                code=code, name=name, brand=brand_name, spec=spec, stock=0, status='active',
                category_id=MaterialCategory.query.filter_by(code=code[:3]).one().id, unit_id=unit.id,
            ))
        db.session.commit()
    assert scan(qr, model='NFC60-HMXA 3P 25A')['state'] == 'conflict'
    assert scan(carton, reference='XA2EVM4LC')['state'] == 'conflict'
    other = qr.replace('8S0000001D', '7T1234567E').replace('20260805', '20260923')
    for raw, expected, stable in [(qr, '101910', key), (carton, '102910', carton)]:
        hit = scan(raw)
        assert hit['state'] == 'existing' and [row['code'] for row in hit['items']] == [expected]
        assert hit['code'] == stable and hit['candidate_only'] and not hit['auto_bind']
        if raw == carton:
            assert hit['order_code'] == 'XA2EVM5LC' and hit['package'] == '整箱' and hit['quantity'] == 10
        else:
            assert scan(other)['items'] == hit['items'] and not hit['serial_number']
        fields = dict(action='bind', material_id=hit['items'][0]['id'], code=raw)
        for review, status in [(False, 409), (True, 200)]:
            res = client.post('/mobile/api/enroll/save', json=dict(
                fields, reviewed=review, request_id=str(uuid.uuid4())))
            assert res.status_code == status, res.json
        assert scan(other if raw == qr else carton)['bound']
    with app.app_context():
        assert MaterialBarcodeBinding.query.filter_by(barcode=key).one().raw_barcode == key


@pytest.mark.parametrize('code', ['MITSUBISHI:GC:V1SX32F', '13606480989121',
                                  'MITSUBISHI:GC:CC2H33F', '13606480989138'])
def test_package_candidate_requires_review_and_separate_binding(multibrand_env, monkeypatch, code):
    monkeypatch.setattr('services.enrollment_lookup.lookup_external_mitsubishi_catalog', lambda **kw: None)
    monkeypatch.setattr('services.enrollment_lookup.lookup_cloud_barcode_api', lambda gtin: None)
    client = multibrand_env
    data = client.get('/mobile/api/enroll/lookup', query_string=dict(code=code)).get_json()['data']
    fields = dict(action='create', code=code, brand=data['brand_code'],
                  model=data['model'], spec=data['model'], reference=data['order_code'],
                  name=data['name'], unit_id=data['unit_id'], category_id=data['category_id'])

    def create(reviewed):
        return client.post('/mobile/api/enroll/save', json=dict(
            fields, reviewed=reviewed, request_id=str(uuid.uuid4()),
        ))

    assert create(False).status_code == 409
    response = create(True)
    assert response.status_code == 200, response.json
    assert create(True).status_code == 409
    with app.app_context():
        row = Material.query.filter_by(code=response.get_json()['data']['code']).one()
        assert row.stock == 0 and row.spec == data['model']
        assert not MaterialBarcodeBinding.query.filter_by(barcode=code).first()


def test_baosheng_roll_codes_need_confirmed_wire_spec(multibrand_env):
    from services.barcode_parser import parse_barcode_payload
    from services.brand_registry import ensure_default_brands, resolve_brand
    from services.brand_rules import extract_brand_identity
    from routes.scan_enrollment import _extract_ocr_payload

    prefix = 'https://query.baoshengcable.com/bsqr/qrSearch/BSDX/2026/'
    roll = prefix + 'TEST1234567'
    parsed = parse_barcode_payload(roll)
    assert parsed.brand_code == 'baosheng' and not parsed.usable_for_enrollment
    assert not parsed.barcode_key and not parsed.order_code
    for invalid in (roll.replace('.com/', '.com.example.org/'), roll + '?ref=BAD', roll + '/extra'):
        assert parse_barcode_payload(invalid).brand_code != 'baosheng'
    with app.app_context():
        ensure_default_brands(commit=True)
        brand, _ = resolve_brand('宝胜电线')
        assert brand.code == 'baosheng' and resolve_brand('BAOSHENG')[0].id == brand.id
        assert resolve_brand('宝胜科技创新股份有限公司')[0].id == brand.id
        for incomplete in ('ZB-BVR 450/750V 0.75mm²', 'ZB-BVR 0.75平方 蓝',
                           'ZB-BVR 450/750V 0.75mm² 蓝 红', 'ZB-BVR 450/750V 2*0.75mm² 蓝'):
            assert not extract_brand_identity(brand, spec=incomplete, order_code='88000000001').complete
        label = _extract_ocr_payload(dict(brand='宝胜电线', model='ZB-BVR', rated_voltage='450/750 V',
                                          other_params='0.75 mm² 卷号88000000001', barcode='88000000001', order_code='88000000001'))
        assert not label['order_code'] and not label['barcode']
        assert '88000000001' not in label['model'] and '线色' in label['confusable_warnings'][0]
        assert extract_brand_identity(brand, spec=label['model']).missing_params == ['color']
        db.session.add_all([Unit(code='M', name='米'), MaterialCategory(code='875', name='电线电缆')])
        db.session.commit()

    def lookup(**kwargs):
        return multibrand_env.get('/mobile/api/enroll/lookup', query_string=dict(warehouse='QRWH', **kwargs)).json['data']

    hit = lookup(code=roll)
    assert hit['state'] == 'incomplete' and hit['brand_code'] == 'baosheng' and '合格证' in hit['message']
    assert lookup(code=roll, brand='其他', model='X1')['state'] == 'conflict'
    spec = 'ZB-BVR 0.75 mm² 450/750 V 蓝色 100m'
    first = lookup(code=roll, brand='宝胜', model=spec)
    assert first['state'] == 'new' and not first['code'] and not first['order_code']
    assert first['category_name'] == '电线电缆' and first['unit_name'] == '米'
    payload = dict(action='create', warehouse='QRWH', code=roll, brand='宝胜', model=spec,
                   name='宝胜电线', spec=spec, category_id=first['category_id'], unit_id=first['unit_id'])
    def submit(**changes):
        return multibrand_env.post('/mobile/api/enroll/save', json=dict(payload, request_id=str(uuid.uuid4()), **changes))
    assert submit(model='ZB-BVR').status_code == 409
    assert submit(name='宝胜电线 红色').status_code == 409
    assert submit(spec=spec.replace('0.75', '1.5')).status_code == 409
    saved = submit()
    assert saved.status_code == 200, saved.json
    alt = 'zb-bvr-450/750V 1×０.７５０mm2 蓝'
    next_roll = prefix + 'TEST1234568'
    other = lookup(code=next_roll, model=alt)
    assert other['state'] == 'existing' and other['items'][0]['code'] == saved.json['data']['code']
    assert other['items'][0]['stock'] == 0
    assert submit(code=next_roll, model=alt, spec=alt).status_code == 409
    assert submit(action='bind', material_id=other['items'][0]['id'], reviewed=True).status_code == 409
    for different in ('红色', '黄绿双色', '浅蓝色'):
        assert lookup(brand='宝胜', model=spec.replace('蓝色', different))['state'] == 'new'
    for old, new in [('BVR', 'BV'), ('0.75', '1.5'), ('450/750', '300/500')]:
        assert lookup(brand='宝胜', model=spec.replace(old, new))['state'] == 'new'
    with app.app_context():
        assert not MaterialBarcodeBinding.query.count() and not StockTransaction.query.count()
        row = db.session.get(Material, other['items'][0]['id'])
        row.status = 'inactive'
        db.session.commit()
    assert lookup(brand='宝胜电线', model=alt)['state'] == 'inactive'
    with app.app_context():
        row = db.session.get(Material, other['items'][0]['id'])
        row.spec = spec.replace('蓝色', '红色')
        db.session.commit()
    assert lookup(brand='宝胜电线', model=alt)['state'] == 'new'
    assert lookup(brand='宝胜电线', model=alt.replace('蓝', '红'))['state'] == 'inactive'


def test_baosheng_history_requires_complete_spec(multibrand_env):
    from services.brand_registry import ensure_default_brands
    with app.app_context():
        ensure_default_brands(commit=True)
        db.session.add_all([
            Material(code='WIRE1', name='宝胜电线', spec='ZB-BVR-450/750V 1*0.75mm² 蓝色', brand='宝胜电线'),
            Material(code='WIRE2', name='宝胜电线', spec='ZB-BVR 1*1.5mm² 红色', brand=''),
            Material(code='WIRE3', name='宝胜电线', spec='1*2.5mm² 蓝色', brand=''),
            Material(code='WIRE4', name='宝胜电线', spec='ZB-BVR-450/750V 1*4mm² 黄绿双色', brand=''),
            Material(code='WIRE5', name='宝胜电线', spec='ZB-BVR-450/750V 1*4mm² 蓝色', brand='远东'),
        ])
        db.session.commit()
    def lookup(model):
        return multibrand_env.get('/mobile/api/enroll/lookup', query_string=dict(
            warehouse='QRWH', brand='宝胜', model=model)).json['data']
    existing = lookup('ZB-BVR 450/750V 0.75平方 蓝')
    assert existing['state'] == 'existing' and existing['items'][0]['code'] == 'WIRE1'
    partial = lookup('ZB-BVR 450/750V 1.5平方 红')
    assert partial['state'] == 'review' and partial['items'][0]['code'] == 'WIRE2'
    assert lookup('ZB-BVR 450/750V 1.5平方 蓝')['state'] == 'new'
    short = lookup('ZB-BVR 450/750V 2.5平方 蓝')
    assert short['state'] == 'review' and short['items'][0]['code'] == 'WIRE3'
    unnamed = lookup('ZB-BVR 450/750V 4平方 黄绿色')
    assert unnamed['state'] == 'existing' and unnamed['items'][0]['code'] == 'WIRE4'
    assert lookup('ZB-BVR 450/750V 4平方 蓝色')['state'] == 'new'


def test_brand_registry_and_distinction(multibrand_env):
    from services.brand_registry import (
        brand_all_alias_keys, ensure_default_brands, get_brand_by_code,
        list_brands, resolve_brand, serialize_brand,
    )
    with app.app_context():
        ensure_default_brands(commit=True)
        brands = list_brands(active_only=True)
        assert len(brands) >= 50

        # 严格区分不同厂家：菲尼克斯 ≠ 国内凤凰；人民电器 ≠ 上海人民
        ph, k1 = resolve_brand('Phoenix Contact')
        fh, k2 = resolve_brand('凤凰')
        assert ph.code == 'phoenix_contact' and fh.code == 'fenghuang_terminal'
        assert ph.id != fh.id and k1 == 'exact' and k2 == 'exact'

        p1, _ = resolve_brand('人民电器')
        p2, _ = resolve_brand('上海人民')
        assert p1.code == 'people_electric' and p2.code == 'shanghai_people'

        # 歧义别名“三菱”显式标记 ambiguous，而“三菱电机”精确命中
        m_exact, km1 = resolve_brand('三菱电机')
        m_amb, km2 = resolve_brand('三菱')
        assert m_exact.code == 'mitsubishi' and km1 == 'exact'
        assert m_amb.code == 'mitsubishi' and km2 == 'ambiguous'

        sch = get_brand_by_code('schneider')
        assert 'schneider electric' in brand_all_alias_keys(sch)
        ser = serialize_brand(sch)
        assert ser['code'] == 'schneider' and ser['match_strategy'] == 'order_code'


def test_barcode_parser_multi_symbology_and_rejections():
    from services.barcode_parser import parse_barcode_payload, validate_gtin_any

    # EAN-8 / UPC-A / EAN-13 / GTIN-14 / 外箱码
    g8, t8 = validate_gtin_any('96385074')
    assert g8 == '00000096385074' and t8 == 'EAN-8'
    g13, t13 = validate_gtin_any('3606480221927')
    assert g13 == '03606480221927' and t13 == 'EAN-13'
    g14, t14 = validate_gtin_any('23606480221921')
    assert g14 == '23606480221921' and t14 == 'GTIN-14'

    # GS1-128 / GS1 DataMatrix：仅保留 AI 01 商品码，绝不把 AI 21 序列号或 AI 10 批次作为产品标识
    p_gs1 = parse_barcode_payload(']d2010360648022192710LOT2027\x1d21SN998877')
    assert p_gs1.usable_for_enrollment and p_gs1.gtin14 == '03606480221927'
    assert p_gs1.lot == 'LOT2027' and p_gs1.serial == 'SN998877'
    assert p_gs1.barcode_key == '03606480221927'

    # 西门子标准 1P/31P/S/T DataMatrix：提取 1P 订货号，丢弃 S 序列号
    p_sie = parse_barcode_payload('1P6ES7516-3AN02-0AB0+31PCPU1516-3PN/DP+SC-K12345678+T202612')
    assert p_sie.usable_for_enrollment and p_sie.brand_code == 'siemens'
    assert p_sie.order_code == '6ES7516-3AN02-0AB0' and p_sie.serial == 'C-K12345678'
    p_sie2 = parse_barcode_payload('1P6ES7516-3AN02-0AB0+31PCPU1516-3PN/DP+SC-K99999999+T202701')
    assert p_sie.barcode_key == p_sie2.barcode_key

    # 拒绝纯序列号、批次码、生产日期、防伪码、无效校验位
    assert not parse_barcode_payload('SN:A123456789').usable_for_enrollment
    assert parse_barcode_payload('SN:A123456789').classification == 'serial_only'
    assert parse_barcode_payload('LOT-20261201').classification == 'batch_only'
    assert parse_barcode_payload('20261231').classification == 'date_only'
    assert parse_barcode_payload('https://fw.fake-verify.example/check?c=12345').classification == 'anti_counterfeit'
    assert not parse_barcode_payload('3606480221928').usable_for_enrollment


def test_brand_rules_mitsubishi_chint_delixi_siemens():
    from services.brand_registry import get_brand_by_code
    from services.brand_rules import (
        detect_confusable_characters, extract_brand_identity,
        extract_low_voltage_params, is_valid_order_code,
        material_matches_brand_identity, normalize_brand_token, normalize_text_nfkc,
    )

    assert normalize_text_nfkc('　ＦＸ５Ｕ－３２ＭＴ／ＥＳ　') == 'FX5U-32MT/ES'
    assert normalize_brand_token('fx5u-32mt/ess') == 'FX5U-32MT/ESS'
    assert is_valid_order_code('6ES7516-3AN02-0AB0')
    assert not is_valid_order_code('3606480221927')
    assert len(detect_confusable_characters('LC1D09O1')) == 2

    with app.app_context():
        mits = get_brand_by_code('mitsubishi')
        chint = get_brand_by_code('chint')
        siemens = get_brand_by_code('siemens')

        # 三菱：严格保留斜杠、连接符和有效后缀
        m1 = extract_brand_identity(mits, spec='FX5U-32MR/ES')
        m2 = extract_brand_identity(mits, spec='FX5U-32MT/ES')
        m3 = extract_brand_identity(mits, spec='FX5U-32MT/ESS')
        m4 = extract_brand_identity(mits, spec='FX5U-64MR/ES')
        assert len({m1.normalized_value, m2.normalized_value, m3.normalized_value, m4.normalized_value}) == 4
        assert material_matches_brand_identity('fx5u-32mt/es', '', mits, 'full_model', m2.normalized_value)
        assert not material_matches_brand_identity('FX5U-32MT/ESS', '', mits, 'full_model', m2.normalized_value)

        # 正泰小型断路器：仅系列名拦截为 incomplete，完整极数+电流+脱扣曲线才允许建档
        cat, series, params, missing = extract_low_voltage_params('NXB-63')
        assert cat == 'mcb' and series == 'NXB-63' and set(missing) == {'poles', 'rated_current', 'trip_curve'}
        ev_inc = extract_brand_identity(chint, spec='NXB-63')
        assert not extract_brand_identity(chint, order_code='NXB-63').complete
        assert not extract_brand_identity(mits, order_code='NF125-LXV').complete
        assert extract_brand_identity(mits, spec='NF125-LXV 3P').missing_params == ['rated_current']
        assert extract_brand_identity(mits, spec='NF125-LXV 100A').missing_params == ['poles']
        assert not ev_inc.complete and 'poles' in ev_inc.missing_params

        ev_c1 = extract_brand_identity(chint, spec='NXB-63 1P C16')
        ev_c2 = extract_brand_identity(chint, spec='NXB-63 2P C16')
        ev_c3 = extract_brand_identity(chint, spec='NXB-63 2P C32')
        ev_c4 = extract_brand_identity(chint, spec='NXB-63 3P C16')
        assert ev_c4.complete and ev_c4.normalized_value not in {ev_c2.normalized_value, ev_c3.normalized_value}
        assert ev_c1.complete and ev_c2.complete and ev_c3.complete
        assert len({ev_c1.normalized_value, ev_c2.normalized_value, ev_c3.normalized_value}) == 3

        # 西门子 MLFB 提取
        ev_s = extract_brand_identity(siemens, spec='S7-1500 CPU 6ES7516-3AN02-0AB0')
        assert ev_s.complete and ev_s.identity_type == 'order_code' and ev_s.normalized_value == '6ES7516-3AN02-0AB0'


def test_multibrand_catalog_import_formats_and_material_isolation(multibrand_env):
    from services.brand_catalog_service import (
        import_brand_catalog_rows, lookup_cloud_barcode_api, lookup_local_catalog, parse_catalog_file,
    )
    from services.brand_registry import get_brand_by_code

    # 1. Excel / CSV / JSON / BMEcat XML 解析（采用真实合法校验位 GTIN/EAN-13）
    xlsx_bytes = _make_catalog_xlsx([
        ['品牌', '原厂订货号', '完整型号', '产品名称', '商品条码', '外箱条码', '包装数量', '分类', '单位'],
        ['三菱电机', 'MIT-FX5U-32MT-ES', 'FX5U-32MT/ES', '可编程控制器', '4902901777776', '14902901777773', '1', 'PLC', '台'],
        ['正泰', 'CHINT-268016', 'NXB-63 2P C16', '小型断路器', '6920188812346', '', '12', '断路器', '个'],
    ])
    parsed_xlsx = parse_catalog_file('catalog.xlsx', xlsx_bytes)
    assert len(parsed_xlsx) == 2

    csv_bytes = 'brand,order_code,model,product_name,barcode\n西门子,6ES7516-3AN02-0AB0,CPU 1516-3 PN/DP,CPU控制器,4047623405511\n'.encode('utf-8')
    assert len(parse_catalog_file('siemens.csv', csv_bytes)) == 1

    json_bytes = json.dumps([
        {'brand': '明纬', 'order_code': 'LRS-350-24', 'model': 'LRS-350-24', 'product_name': '开关电源', 'barcode': '4710000000011'}
    ]).encode('utf-8')
    assert len(parse_catalog_file('meanwell.json', json_bytes)) == 1

    xml_bytes = b'''<BMECAT><T_NEW_CATALOG><ARTICLE>
        <SUPPLIER_AID>1SFA611100R1001</SUPPLIER_AID>
        <ARTICLE_DETAILS><DESCRIPTION_SHORT>ABB Button</DESCRIPTION_SHORT><MANUFACTURER_NAME>ABB</MANUFACTURER_NAME><MANUFACTURER_TYPE_DESCR>MP1-10R</MANUFACTURER_TYPE_DESCR><EAN>7320500260722</EAN></ARTICLE_DETAILS>
    </ARTICLE></T_NEW_CATALOG></BMECAT>'''
    parsed_xml = parse_catalog_file('abb_bmecat.xml', xml_bytes)
    assert len(parsed_xml) == 1 and parsed_xml[0]['brand'] == 'ABB'

    # 2. 预览与正式导入：严禁自动新增正式物料
    with app.app_context():
        before_mat = Material.query.count()
        preview = import_brand_catalog_rows(parsed_xlsx, source_name='catalog.xlsx', preview_only=True)
        assert preview['stats']['inserted'] == 2
        assert BrandProductCatalog.query.count() == 0

        res = import_brand_catalog_rows(parsed_xlsx + parse_catalog_file('siemens.csv', csv_bytes) + parsed_xml,
                                        source_name='multi.xlsx', source_version='2027-Q1', preview_only=False)
        assert res['stats']['inserted'] == 4 and res['stats']['conflict'] == 0
        assert Material.query.count() == before_mat  # 导入目录绝不新增物料
        assert BrandCatalogImportLog.query.count() >= 1

        # 再次导入相同数据走去重跳过，不重复入库
        res_dup = import_brand_catalog_rows(parsed_xlsx, source_name='catalog.xlsx', preview_only=False)
        assert res_dup['stats']['duplicate'] == 2 and res_dup['stats']['inserted'] == 0

        # 同码不同产品触发冲突记录
        conflict_res = import_brand_catalog_rows([
            {'brand': 'ABB', 'order_code': 'ABB-FAKE-999', 'model': 'FAKE', 'barcode': '4902901777776'}
        ], source_name='conflict.csv', preview_only=False)
        assert conflict_res['stats']['conflict'] == 1
        assert BrandBarcodeConflict.query.filter_by(conflict_type='same_barcode_diff_product').count() == 1

        # 本地目录精确查回（未配置云端 URL 时云端返回 None）
        hit = lookup_local_catalog(barcode_key='04902901777776')
        assert hit is not None and hit.get('conflict') is True
        sie = get_brand_by_code('siemens')
        sie_hit = lookup_local_catalog(brand=sie, order_code='6ES7516-3AN02-0AB0')
        assert sie_hit and sie_hit['brand_code'] == 'siemens'
        assert lookup_cloud_barcode_api('04047623405511') is None


def test_enrollment_identity_conflict(multibrand_env):
    from services.enrollment_lookup import _identity_conflict

    with app.app_context():
        info = dict(brand_code='mitsubishi', model='NF125-LXV 3P 100A')
        assert not _identity_conflict(info, spec='NF125-LXV-3P-100A')
        assert _identity_conflict(info, spec='NF125-LXV 3P 50A')
        assert _identity_conflict(info, brand='正泰')
        assert _identity_conflict(info, reference='V1LX37F')
        empty = dict(brand_code='schneider', reference='LV510485')
        assert _identity_conflict(empty, model='3P 100A', spec='3P 50A')
        assert _identity_conflict(empty, reference='LV510486')


def test_multibrand_end_to_end_enrollment_and_system_dedupe(multibrand_env):
    from services.brand_catalog_service import import_brand_catalog_rows
    from services.brand_registry import get_brand_by_code
    from services.enrollment_lookup import resolve_brand_barcode
    from services.scan_identity import find_brand_material_ids

    client = multibrand_env
    with app.app_context():
        cat_plc_id = MaterialCategory.query.filter_by(name='PLC').first().id
        cat_mcb_id = MaterialCategory.query.filter_by(name='断路器').first().id
        unit_set_id = Unit.query.filter_by(name='台').first().id
        unit_ea_id = Unit.query.filter_by(name='个').first().id
        import_brand_catalog_rows([
            {'brand': '三菱电机', 'order_code': '', 'model': 'FX5U-32MT/ES', 'product_name': '可编程控制器', 'barcode': '4902901777776', 'category_hint': 'PLC', 'unit_hint': '台'},
            {'brand': '正泰', 'order_code': '', 'model': 'NXB-63 2P C16', 'product_name': '小型断路器', 'barcode': '6920188812346', 'category_hint': '断路器', 'unit_hint': '个'},
        ], source_name='seed.json', preview_only=False)

    # 1. 首次扫码未建档的三菱电机 -> 发现新物料（无需先选品牌），确认保存后零库存、自动编码、自动绑定条码
    r1 = client.get('/mobile/api/enroll/lookup', query_string=dict(warehouse='QRWH', code='4902901777776')).get_json()['data']
    assert r1['state'] == 'new' and r1['brand_code'] == 'mitsubishi' and r1['reference'] == 'FX5U-32MT/ES'

    save1 = client.post('/mobile/api/enroll/save', json=dict(
        request_id=str(uuid.uuid4()), action='create', warehouse='QRWH',
        code='4902901777776', brand='mitsubishi', reference='FX5U-32MT/ES', model='FX5U-32MT/ES',
        name='可编程控制器', spec='FX5U-32MT/ES', category_id=cat_plc_id, unit_id=unit_set_id, source='条码',
    ))
    assert save1.status_code == 200, save1.json
    created_code = save1.json['data']['code']
    assert created_code.startswith('101')

    # 2. 再次扫码 -> 已有物料且已绑定，禁止重复新增，初始库存为 0
    r2 = client.get('/mobile/api/enroll/lookup', query_string=dict(warehouse='QRWH', code='4902901777776')).get_json()['data']
    assert r2['state'] == 'existing' and r2['bound'] is True and r2['items'][0]['stock'] == 0
    with app.app_context():
        assert StockTransaction.query.count() == 0
        m_obj, note = resolve_brand_barcode('4902901777776')
        assert m_obj is not None and m_obj.code == created_code and '三菱电机' in note
        assert len(find_brand_material_ids(get_brand_by_code('mitsubishi'), 'full_model', 'FX5U-32MT/ES')) == 1

    # 3. 电脑端手工新增同品牌不同名称同型号 -> 必须被全系统守卫拦截！
    dup_desktop = client.post('/material/add', data=dict(
        code='DUP-MIT-1', name='另一个名字的三菱PLC', brand='Mitsubishi Electric', spec='fx5u-32mt/es',
    ))
    assert dup_desktop.status_code == 400

    # 4. 同品牌不同后缀（FX5U-32MT/ESS） -> 独立新物料允许创建
    r_ess = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', brand='mitsubishi', model='FX5U-32MT/ESS',
    )).get_json()['data']
    assert r_ess['state'] == 'new'

    # 5. 正泰规格不完整（仅填 NXB-63） -> 返回 incomplete 并拒绝保存
    r_inc = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', brand='chint', model='NXB-63',
    )).get_json()['data']
    assert r_inc['state'] == 'incomplete' and '极数' in r_inc['missing_labels']
    bad_save = client.post('/mobile/api/enroll/save', json=dict(
        request_id=str(uuid.uuid4()), action='create', warehouse='QRWH',
        brand='chint', model='NXB-63', name='小型断路器', spec='NXB-63',
        category_id=cat_mcb_id, unit_id=unit_ea_id,
    ))
    assert bad_save.status_code == 409

    # 6. 正泰完整规格与德力西相同规格 -> 不同品牌各自独立，不误合并
    save_chint = client.post('/mobile/api/enroll/save', json=dict(
        request_id=str(uuid.uuid4()), action='create', warehouse='QRWH',
        code='6920188812346', brand='chint', reference='NXB-63 2P C16', model='NXB-63 2P C16',
        name='小型断路器', spec='NXB-63 2P C16', category_id=cat_mcb_id, unit_id=unit_ea_id, source='条码',
    ))
    assert save_chint.status_code == 200, save_chint.json
    save_delixi = client.post('/mobile/api/enroll/save', json=dict(
        request_id=str(uuid.uuid4()), action='create', warehouse='QRWH',
        brand='delixi', reference='NXB-63 2P C16', model='NXB-63 2P C16',
        name='小型断路器', spec='NXB-63 2P C16', category_id=cat_mcb_id, unit_id=unit_ea_id, source='人工',
    ))
    assert save_delixi.status_code == 200, save_delixi.json

    # 7. 西门子 1P+31P+S+T DataMatrix 首次直接扫码识别（不同序列号指向同一产品）
    r_sie = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='1P6ES7516-3AN02-0AB0+31PCPU1516+SSER001+TLOT1',
    )).get_json()['data']
    assert r_sie['state'] == 'new' and r_sie['brand_code'] == 'siemens' and r_sie['order_code'] == '6ES7516-3AN02-0AB0'


def test_desktop_brand_barcode_management_and_history_report(multibrand_env):
    from services.brand_history_audit import (
        analyze_all_materials_readonly, batch_apply_history_confirmations, build_history_analysis_excel,
    )
    client = multibrand_env
    with app.app_context():
        db.session.execute(insert(Material.__table__).values([
            dict(code='H101', name='FX5U-32MR/ES', brand='三菱', spec='', status='active', stock=0),
            dict(code='H201', name='小型断路器', brand='正泰', spec='NXB-63 2P C16', status='active', stock=0),
            dict(code='H202', name='空开重复', brand='CHINT', spec='NXB-63 2P C16', status='active', stock=0),
            dict(code='H301', name='CPU模块', brand='西门子', spec='6ES7516-3AN02-0AB0', status='active', stock=0),
        ]))
        db.session.commit()

    # 页面与品牌规则接口
    assert client.get('/brand_barcodes').status_code == 200
    brands_resp = client.get('/api/brand_barcodes/brands').get_json()
    assert brands_resp['success'] is True and brands_resp['data']['total'] >= 50

    # 新增扩展品牌规则（不改代码即可扩展）
    new_brand = client.post('/api/brand_barcodes/brands', json=dict(
        code='custom_sensor_x', name='自定义传感', english_name='CustomX',
        aliases=['CustomX', '自定义X'], match_strategy='order_code_or_model', priority=900,
    ))
    assert new_brand.status_code == 200, new_brand.json

    # 历史只读分析 + Excel 导出 + 人工确认批量补充（不改原规格和编码）
    with app.app_context():
        analysis = analyze_all_materials_readonly()
        assert analysis['totals']['duplicate'] == 2
        xlsx_stream = build_history_analysis_excel(analysis)
        assert xlsx_stream.getvalue()[:2] == b'PK'
        h301 = next(r for r in analysis['rows'] if r['code'] == 'H301')
        uid = User.query.first().id
        res_apply = batch_apply_history_confirmations([
            dict(material_id=h301['id'], brand_code='siemens', reference='6ES7516-3AN02-0AB0', barcodes=['04047623405511'])
        ], actor_id=uid)
        assert res_apply['barcodes'] == 1
        assert Material.query.filter_by(code='H301').one().spec == '6ES7516-3AN02-0AB0'

    export_resp = client.get('/api/brand_barcodes/history_analysis/export')
    assert export_resp.status_code == 200 and export_resp.data[:2] == b'PK'

    # 权限边界：只读角色 sales 不能写品牌规则或导入目录，只能查看
    with app.app_context():
        User.query.first().role = 'sales'
        db.session.commit()
    assert client.get('/api/brand_barcodes/brands').status_code == 200
    assert client.post('/api/brand_barcodes/brands', json=dict(code='deny_x', name='拒绝')).status_code == 403


# ── A9 精确绑定单元测试（确保每个新增公共业务函数具备独立失败断言用例）──

def test_ensure_default_brands(multibrand_env):
    from services.brand_registry import ensure_default_brands
    with app.app_context():
        ensure_default_brands(commit=True)
        assert ensure_default_brands(commit=True) == 0


def test_list_brands(multibrand_env):
    from services.brand_registry import list_brands
    with app.app_context():
        assert any(b.code == 'mitsubishi' for b in list_brands())


def test_get_brand_by_code(multibrand_env):
    from services.brand_registry import get_brand_by_code
    with app.app_context():
        assert get_brand_by_code('chint').name == '正泰'
        assert get_brand_by_code('nonexistent_brand_x') is None


def test_brand_all_alias_keys(multibrand_env):
    from services.brand_registry import brand_all_alias_keys, get_brand_by_code
    with app.app_context():
        keys = brand_all_alias_keys(get_brand_by_code('omron'))
        assert 'omron' in keys and '欧姆龙' in keys


def test_resolve_brand(multibrand_env):
    from services.brand_registry import resolve_brand
    with app.app_context():
        b, kind = resolve_brand('正泰电器')
        assert b.code == 'chint' and kind == 'alias'


def test_serialize_brand(multibrand_env):
    from services.brand_registry import get_brand_by_code, serialize_brand
    with app.app_context():
        data = serialize_brand(get_brand_by_code('siemens'))
        assert data['code'] == 'siemens' and 'SIEMENS' in data['aliases']


def test_validate_gtin_any():
    from services.barcode_parser import validate_gtin_any
    assert validate_gtin_any('3606480221927') == ('03606480221927', 'EAN-13')
    assert validate_gtin_any('3606480221928') == (None, '')


def test_parse_barcode_payload():
    from services.barcode_parser import parse_barcode_payload
    assert parse_barcode_payload('(01)03606480221927(21)SN123').gtin14 == '03606480221927'
    assert not parse_barcode_payload('SN:999999').usable_for_enrollment


def test_normalize_text_nfkc():
    from services.brand_rules import normalize_text_nfkc
    assert normalize_text_nfkc('ＮＸＢ－６３　２Ｐ　Ｃ１６') == 'NXB-63 2P C16'


def test_normalize_brand_token():
    from services.brand_rules import normalize_brand_token
    assert normalize_brand_token(' fx5u-32mt/es ') == 'FX5U-32MT/ES'


def test_is_valid_order_code():
    from services.brand_rules import is_valid_order_code
    assert is_valid_order_code('LV510485') and not is_valid_order_code('TC62025QMF')


def test_extract_low_voltage_params():
    from services.brand_rules import extract_low_voltage_params
    cat, series, params, missing = extract_low_voltage_params('NXB-63 2P C16')
    assert cat == 'mcb' and series == 'NXB-63' and not missing and params['poles'] == '2P'


def test_extract_brand_identity(multibrand_env):
    from services.brand_registry import get_brand_by_code
    from services.brand_rules import extract_brand_identity
    with app.app_context():
        ev = extract_brand_identity(get_brand_by_code('mitsubishi'), spec='FX5U-64MR/ES')
        assert ev.complete and ev.normalized_value == 'FX5U-64MR/ES'


def test_material_matches_brand_identity(multibrand_env):
    from services.brand_registry import get_brand_by_code
    from services.brand_rules import material_matches_brand_identity
    with app.app_context():
        b = get_brand_by_code('mitsubishi')
        assert material_matches_brand_identity('FX5U-32MR/ES', '', b, 'full_model', 'FX5U-32MR/ES')
        assert not material_matches_brand_identity('FX5U-32MT/ES', '', b, 'full_model', 'FX5U-32MR/ES')


def test_detect_confusable_characters():
    from services.brand_rules import detect_confusable_characters
    assert detect_confusable_characters('O0I1') and not detect_confusable_characters('A2B3')


def test_parse_catalog_file():
    from services.brand_catalog_service import parse_catalog_file
    rows = parse_catalog_file('t.csv', 'brand,order_code,barcode\nABB,1SFA611100R1001,7320500260722\n'.encode('utf-8'))
    assert len(rows) == 1 and rows[0]['brand'] == 'ABB'


def test_import_brand_catalog_rows(multibrand_env):
    from services.brand_catalog_service import import_brand_catalog_rows
    with app.app_context():
        res = import_brand_catalog_rows([{'brand': 'ABB', 'order_code': '1SFA611100R1001', 'barcode': '7320500260722'}])
        assert res['stats']['inserted'] == 1


def test_lookup_local_catalog(multibrand_env):
    from services.brand_catalog_service import import_brand_catalog_rows, lookup_local_catalog
    with app.app_context():
        import_brand_catalog_rows([{'brand': 'ABB', 'order_code': '1SFA611100R1001', 'barcode': '7320500260722'}])
        hit = lookup_local_catalog(barcode_key='07320500260722')
        assert hit and hit['brand_code'] == 'abb'


def test_lookup_cloud_barcode_api(multibrand_env):
    from services.brand_catalog_service import lookup_cloud_barcode_api
    with app.app_context():
        assert lookup_cloud_barcode_api('07320500260722') is None


def test_analyze_all_materials_readonly(multibrand_env):
    from services.brand_history_audit import analyze_all_materials_readonly
    with app.app_context():
        result = analyze_all_materials_readonly()
        assert 'totals' in result and 'summary' in result


def test_build_history_analysis_excel(multibrand_env):
    from services.brand_history_audit import analyze_all_materials_readonly, build_history_analysis_excel
    with app.app_context():
        buf = build_history_analysis_excel(analyze_all_materials_readonly())
        assert buf.getvalue()[:2] == b'PK'


def test_batch_apply_history_confirmations(multibrand_env):
    from services.brand_history_audit import batch_apply_history_confirmations
    with app.app_context():
        with pytest.raises(ValueError):
            batch_apply_history_confirmations([], actor_id=1)


def test_find_brand_material_ids(multibrand_env):
    from services.brand_registry import get_brand_by_code
    from services.scan_identity import find_brand_material_ids
    with app.app_context():
        assert find_brand_material_ids(get_brand_by_code('mitsubishi'), 'full_model', 'NO-SUCH-MODEL') == []


def test_resolve_brand_barcode(multibrand_env):
    from services.enrollment_lookup import resolve_brand_barcode
    with app.app_context():
        mat, note = resolve_brand_barcode('3606480221928')
        assert mat is None and '校验失败' in note


# ── 本次整改专项验收用例（品牌专属分类 / 编码防重用 / 三菱二维码G/C与77条历史兼容 / 独立三菱库 / A9）──

def test_recommend_defaults_only_for_unambiguous_series(multibrand_env):
    from services.enrollment_lookup import _recommend_defaults

    with app.app_context():
        first = MaterialCategory.query.filter_by(code='101').one()
        second = MaterialCategory.query.filter_by(code='102').one()
        unit = Unit.query.first()
        for code, spec, category in [('G001', 'XX123-A 2P', first), ('G002', 'XX123-AB 3P', second)]:
            db.session.add(Material(code=code, name='产品', brand='样本', spec=spec,
                                    category_id=category.id, unit_id=unit.id, status='active'))
        db.session.flush()
        assert _recommend_defaults('样本', model='XX123-A 4P')['category_id'] == first.id
        db.session.add(Material(code='G003', name='产品', brand='样本', spec='xx123-a 5P',
                                category_id=second.id, unit_id=unit.id, status='active'))
        db.session.flush()
        assert 'category_id' not in _recommend_defaults('样本', model='XX123-A 4P')


def test_brand_exclusive_category_priority_and_predicted_code(multibrand_env):
    """严格验证品牌专属分类优先原则（101三菱/102施耐德/111ABB/112欧姆龙/115西门子/120德力西/121正泰/128士林）。"""
    client = multibrand_env
    with app.app_context():
        for code, cname in (
            ('101', '三菱电器'), ('102', '施耐德电器'), ('104', '继电器/接触器'),
            ('105', '断路器/熔断器/浪涌'), ('109', '变频器'), ('111', 'ABB电器'),
            ('112', '欧姆龙电器'), ('113', '温控器/控制器'), ('115', '西门子电器'),
            ('120', '德力西电器'), ('121', '正泰电器'), ('128', '士林电器'),
        ):
            existing = MaterialCategory.query.filter_by(code=code).first()
            if existing:
                existing.name = cname
            else:
                db.session.add(MaterialCategory(code=code, name=cname))
        db.session.commit()
        cat_101 = MaterialCategory.query.filter_by(code='101').one()
        cat_115 = MaterialCategory.query.filter_by(code='115').one()
        cat_121 = MaterialCategory.query.filter_by(code='121').one()
        from services.enrollment_lookup import _recommend_defaults
        for brand_code, name, expected in (
            ('mitsubishi', '三菱电机', '101'), ('schneider', '施耐德', '102'),
            ('abb', 'ABB', '111'), ('omron', '欧姆龙', '112'),
            ('siemens', '西门子', '115'), ('delixi', '德力西电气', '120'),
            ('chint', '正泰', '121'), ('shihlin', '士林', '128'),
        ):
            suggestion = _recommend_defaults(name, '断路器', category_hint='PLC', brand_code=brand_code)
            assert suggestion['category_code'] == expected
            assert suggestion['category_name'] == db.session.get(MaterialCategory, suggestion['category_id']).name

    # 三菱 PLC / 变频器 / 断路器均优先推荐 101 三菱电器，绝不优先归入 113/109/105
    for model_txt in ('FX5U-32MT/ES', 'FR-E840-0060-4-60', 'NF125-LXV 3P 80A'):
        resp = client.get('/mobile/api/enroll/lookup', query_string=dict(
            warehouse='QRWH', brand='mitsubishi', model=model_txt,
        )).get_json()['data']
        assert resp['category_code'] == '101' and resp['category_name'] == '三菱电器'
        assert resp['category_id'] == cat_101.id
        assert resp['predicted_code'] == '101001'

    # 西门子 PLC 优先推荐 115 西门子电器；正泰断路器优先推荐 121 正泰电器
    r_sie = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='1P6ES7516-3AN02-0AB0+31PCPU1516+SSER999+TLOT9',
    )).get_json()['data']
    assert r_sie['category_id'] == cat_115.id and r_sie['predicted_code'] == '115001'

    r_chint = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', brand='chint', model='NXB-63 2P C16',
    )).get_json()['data']
    assert r_chint['category_id'] == cat_121.id and r_chint['predicted_code'] == '121001'

    # 预计编码接口 /mobile/api/enroll/next-code
    next_resp = client.get('/mobile/api/enroll/next-code', query_string=dict(category_id=cat_101.id)).get_json()
    assert next_resp['success'] is True and next_resp['data']['predicted_code'] == '101001'


def test_collect_reserved_material_codes(multibrand_env):
    """验证已合并历史编码、有效编码别名、历史删除审计编码均不得重新分配。"""
    from models import OperationAudit
    from models.ai import AIMaterialAlias
    from services.material_copy import (
        collect_reserved_material_codes, generate_material_copy_code,
        is_material_code_reserved_by_alias, preview_next_material_code,
    )
    from types import SimpleNamespace

    with app.app_context():
        cat = MaterialCategory.query.filter_by(code='101').first()
        if cat:
            cat.name = '三菱电器'
        else:
            cat = MaterialCategory(code='101', name='三菱电器')
            db.session.add(cat)
        unit = Unit.query.first()
        db.session.flush()
        m1 = Material(code='101001', name='NF125-LXV 3P 100A', brand='三菱电机', category_id=cat.id, unit_id=unit.id, stock=0)
        db.session.add(m1)
        db.session.flush()
        # 101002 为已合并旧编码别名（即使被停用也永不重分配），101003 为历史删除编码
        db.session.add(AIMaterialAlias(alias='101002', alias_key='101002', material_id=m1.id, source='material_merge', disabled=True))
        db.session.add(OperationAudit(
            user_id=1, username='admin', operation='delete_material', target_type='material',
            target_id=999, target_name='删除物料 1 条',
            old_data=json.dumps([{'id': 999, 'code': '101003', 'name': '已删旧档'}], ensure_ascii=False),
        ))
        db.session.commit()

        reserved = collect_reserved_material_codes('101')
        assert {'101001', '101002', '101003'}.issubset(reserved)
        assert is_material_code_reserved_by_alias('101002') is True
        assert is_material_code_reserved_by_alias('101099') is False
        assert preview_next_material_code(cat) == '101004'
        assert generate_material_copy_code(SimpleNamespace(category=cat)) == '101004'


def test_is_material_code_reserved_by_alias(multibrand_env):
    from models.ai import AIMaterialAlias
    from services.material_copy import is_material_code_reserved_by_alias
    with app.app_context():
        m = Material(code='102070', name='按钮', brand='施耐德', stock=0)
        db.session.add(m)
        db.session.flush()
        db.session.add(AIMaterialAlias(alias='102314', alias_key='102314', material_id=m.id, source='material_merge', disabled=False))
        db.session.commit()
        assert is_material_code_reserved_by_alias('102314') is True
        assert is_material_code_reserved_by_alias('102999') is False


def test_preview_next_material_code(multibrand_env):
    from services.material_copy import preview_next_material_code
    with app.app_context():
        cat = MaterialCategory(code='128', name='士林电器')
        db.session.add(cat)
        db.session.commit()
        assert preview_next_material_code(cat) == '128001'


def test_normalize_mitsubishi_model_key():
    from services.brand_rules import normalize_mitsubishi_model_key
    assert normalize_mitsubishi_model_key('NF-160-SXV-3P160A') == 'NF160-SXV 3P 160A'
    assert normalize_mitsubishi_model_key('NF125-SXV-3P-32A') == 'NF125-SXV 3P 32A'
    assert normalize_mitsubishi_model_key('NF630-SEW 3P 630A (CH)') == normalize_mitsubishi_model_key('NF630-SEW 3P 630A(CH)')
    assert normalize_mitsubishi_model_key('NF125-LXV 3P 50A') != normalize_mitsubishi_model_key('NF125-LXV 2P 50A')
    assert normalize_mitsubishi_model_key('NF125-LXV 3P 50A') != normalize_mitsubishi_model_key('NF125-LXV 3P 100A')
    assert normalize_mitsubishi_model_key('FX5U-32MT/ES') != normalize_mitsubishi_model_key('FX5U-32MT/ESS')


def test_mitsubishi_qr_gc_parsing_history_77_and_external_catalog(multibrand_env, tmp_path, monkeypatch):
    """验证三菱 G/C 二维码解析、剥离 S/N、未验证不自动绑定、历史空spec+简称不漏查及独立三菱库查询。"""
    import sqlite3
    from services.barcode_parser import parse_barcode_payload
    from services.brand_catalog_service import import_brand_catalog_rows, lookup_external_mitsubishi_catalog

    # 1. 解析实测二维码，严格区分 G/C、S/N、日期，绝不绑定 S/N
    p1 = parse_barcode_payload('3V1LX3CF           2608657594       20260813T76CN')
    assert p1.usable_for_enrollment is True
    assert p1.brand_code == 'mitsubishi'
    assert p1.barcode_key == 'MITSUBISHI:GC:V1LX3CF'
    assert p1.extra['gc_code'] == 'V1LX3CF'
    assert p1.serial == '2608657594'
    assert p1.production_date == '2026-08-13'
    assert '2608657594' not in p1.barcode_key

    # 2. 构造隔离独立三菱库（模拟 A 级型号 + D 级单盒 G/C V1LX3CF / B 级待批 G/C V1LX37F）
    ext_db = tmp_path / 'mits_ext.db'
    conn = sqlite3.connect(str(ext_db))
    conn.executescript("""
        CREATE TABLE products (
            id INTEGER PRIMARY KEY, model TEXT, normalized_model TEXT, product_name TEXT,
            series TEXT, order_code TEXT, gc_code TEXT, material_number TEXT,
            ean13 TEXT, gtin14 TEXT, jan_code TEXT, barcode_type TEXT,
            source_type TEXT, model_trust_grade TEXT, barcode_trust_grade TEXT,
            trust_grade TEXT, verified_status TEXT
        );
        CREATE TABLE product_barcodes (
            id INTEGER PRIMARY KEY, product_id INTEGER, code_type TEXT, code_value TEXT,
            source_type TEXT, trust_grade TEXT, verified_status TEXT
        );
        INSERT INTO products VALUES (1,'NF125-LXV 3P 100A','NF125-LXV 3P 100A','塑料外壳式断路器','NF125-LXV','','V1LX3CF','','','','','QR_GC','A级官方','A','D','A','verified_official');
        INSERT INTO product_barcodes VALUES (1,1,'gc_code','V1LX3CF','D级-单盒实物样本','D','pending_confirmation');
        INSERT INTO products VALUES (2,'NF125-LXV 3P 50A','NF125-LXV 3P 50A','塑料外壳式断路器','NF125-LXV','','V1LX37F','','','','','Label_GC','A级官方','A','B','A','verified_official');
        INSERT INTO product_barcodes VALUES (2,2,'gc_code','V1LX37F','B级-4盒印字样本','B','pending_approval');
        INSERT INTO products VALUES (3,'NF125-LXV 2P 50A','NF125-LXV 2P 50A','塑料外壳式断路器','NF125-LXV','','','','','','','','A级官方','A','','A','verified_official');
    """)
    conn.commit()
    conn.close()
    monkeypatch.setenv('WMS_MITSUBISHI_CATALOG_DB', str(ext_db))

    client = multibrand_env
    with app.app_context():
        ext_hit = lookup_external_mitsubishi_catalog(gc_code='V1LX3CF')
        assert ext_hit and ext_hit['model'] == 'NF125-LXV 3P 100A'
        assert ext_hit['model_trust_grade'] == 'A' and ext_hit['barcode_trust_grade'] == 'D'
        assert ext_hit['candidate_only'] is True and ext_hit['auto_bind'] is False

        # 插入三条代表性历史三菱旧档（spec 为空 + 品牌简写「三菱」）
        cat101 = MaterialCategory.query.filter_by(code='101').first()
        if cat101:
            cat101.name = '三菱电器'
        else:
            cat101 = MaterialCategory(code='101', name='三菱电器')
            db.session.add(cat101)
        unit_ea = Unit.query.first()
        db.session.flush()
        db.session.execute(insert(Material.__table__).values([
            dict(code='101016', name='NF125-LXV 3P 100A', brand='三菱', spec='', category_id=cat101.id, unit_id=unit_ea.id, status='active', stock=0),
            dict(code='101023', name='NF125-LXV 3P 50A', brand='三菱', spec='', category_id=cat101.id, unit_id=unit_ea.id, status='active', stock=0),
            dict(code='101034', name='NF125-LXV 2P 50A', brand='三菱', spec='', category_id=cat101.id, unit_id=unit_ea.id, status='active', stock=0),
        ]))
        db.session.commit()

        # 验证目录导入：未验证候选 G/C 只能进入 pending_confirmation，绝不自动标记 active
        imp = import_brand_catalog_rows([{
            'brand': '三菱电机', 'model': 'NF125-LXV 3P 80A', 'gc_code': 'V1LX3AF',
            'model_trust_grade': 'A', 'barcode_trust_grade': 'D', 'barcode_verified_status': 'pending_confirmation',
        }])
        assert imp['stats']['inserted'] == 1
        cat_row = BrandProductCatalog.query.filter_by(barcode='MITSUBISHI:GC:V1LX3AF').one()
        assert cat_row.status == 'pending_confirmation'

    # 3. 扫 100A 二维码 -> 精准命中历史旧档 101016（绝不因品牌为“三菱”或 spec 为空漏查，也不误命中 101023/101034）
    r100 = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='3V1LX3CF           2608657594       20260813T76CN',
    )).get_json()['data']
    assert r100['state'] == 'existing'
    assert [it['code'] for it in r100['items']] == ['101016']
    assert r100['gc_code'] == 'V1LX3CF' and r100['serial_number'] == '2608657594'
    assert r100['candidate_only'] is True
    absent_wh = client.post('/mobile/api/enroll/save', json=dict(
        action='bind', request_id=str(uuid.uuid4()), warehouse='NO_SUCH_WH',
        code='MITSUBISHI:GC:V1LX3CF', material_id=r100['items'][0]['id'], reviewed=True,
    ))
    assert absent_wh.status_code == 409
    for change in ('NF125-LXV 3P 50A', 'NF125-LXV 2P 100A'):
        cross = client.get('/mobile/api/enroll/lookup', query_string=dict(
            warehouse='QRWH', code='MITSUBISHI:GC:V1LX3CF', model=change,
        )).get_json()['data']
        assert cross['state'] == 'conflict'
    partial = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', brand='三菱电机', model='NF125-LXV',
    )).get_json()['data']
    assert partial['state'] == 'incomplete' and set(partial['missing_params']) == {'poles', 'rated_current'}

    # 4. 扫 50A 候选 G/C -> 精准命中 101023（不串到 2P 50A 的 101034）
    r50 = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='MITSUBISHI:GC:V1LX37F',
    )).get_json()['data']
    assert r50['state'] == 'existing' and [it['code'] for it in r50['items']] == ['101023']

    # 5. 查 2P 50A（用简称「三菱」）-> 精准命中 101034，绝不漏查
    r2p = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', brand='三菱', model='NF125-LXV 2P 50A',
    )).get_json()['data']
    assert r2p['state'] == 'existing' and [it['code'] for it in r2p['items']] == ['101034']

    # 6. 未验证候选 G/C 新建档（80A）时：必须人工 reviewed=True 才允许建档，且建档后绝不自动写入 MaterialBarcodeBinding，初始库存严格为 0
    r80 = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='MITSUBISHI:GC:V1LX3AF',
    )).get_json()['data']
    assert r80['state'] == 'review' and r80['candidate_only'] is True and r80['category_code'] == '101'
    with app.app_context():
        cat101_id = MaterialCategory.query.filter_by(code='101').one().id
        unit_id = Unit.query.first().id
    req_id = str(uuid.uuid4())
    for changed in ('NF125-LXV 3P 50A', 'NF125-LXV 2P 80A'):
        for field in ('spec', 'model'):
            body = dict(request_id=str(uuid.uuid4()), action='create', warehouse='QRWH',
                        code='MITSUBISHI:GC:V1LX3AF', brand='mitsubishi',
                        model='NF125-LXV 3P 80A', spec='NF125-LXV 3P 80A', reviewed=True,
                        name='断路器', category_id=cat101_id, unit_id=unit_id)
            body[field] = changed
            rejected = client.post('/mobile/api/enroll/save', json=body)
            assert rejected.status_code == 409, rejected.json
            assert '不一致' in str(rejected.json)
    for altered in ({'brand': 'chint'}, {'model': 'NF125-LXV 2P 100A'}, {'reviewed': False}):
        binding = dict(request_id=str(uuid.uuid4()), action='bind', warehouse='QRWH',
                       code='MITSUBISHI:GC:V1LX3CF', material_id=r100['items'][0]['id'],
                       brand='mitsubishi', model=r100['model'], reviewed=True)
        binding.update(altered)
        assert client.post('/mobile/api/enroll/save', json=binding).status_code == 409
    create_80 = client.post('/mobile/api/enroll/save', json=dict(
        request_id=req_id, action='create', warehouse='QRWH',
        code='MITSUBISHI:GC:V1LX3AF', brand='mitsubishi', model='NF125-LXV 3P 80A',
        name='塑料外壳式断路器', spec='NF125-LXV 3P 80A',
        category_id=cat101_id, unit_id=unit_id, reviewed=True, source='人工',
    ))
    assert create_80.status_code == 200, create_80.json
    created_code = create_80.get_json()['data']['code']
    assert created_code == '101035'
    # 网络重试幂等：同 request_id 重复提交返回完全相同编码，不重复建档
    retry_80 = client.post('/mobile/api/enroll/save', json=dict(
        request_id=req_id, action='create', warehouse='QRWH',
        code='MITSUBISHI:GC:V1LX3AF', brand='mitsubishi', model='NF125-LXV 3P 80A',
        name='塑料外壳式断路器', spec='NF125-LXV 3P 80A',
        category_id=cat101_id, unit_id=unit_id, reviewed=True, source='人工',
    ))
    assert retry_80.status_code == 200 and retry_80.get_json()['data']['code'] == created_code
    with app.app_context():
        m80 = Material.query.filter_by(code=created_code).one()
        assert float(m80.stock or 0) == 0.0
        # 未验证候选 G/C 绝未写入正式绑定库
        assert MaterialBarcodeBinding.query.filter_by(barcode='MITSUBISHI:GC:V1LX3AF').first() is None
    binding.update(reviewed=True, request_id=str(uuid.uuid4()))
    attached = client.post('/mobile/api/enroll/save', json=binding)
    assert attached.status_code == 200, attached.json
    repeat = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='3V1LX3CF           2608657595       20260813T76CN',
    )).get_json()['data']
    assert repeat['bound'] and repeat['items'][0]['code'] == '101016'
    conflict = client.get('/mobile/api/enroll/lookup', query_string=dict(
        warehouse='QRWH', code='MITSUBISHI:GC:V1LX3CF', model='NF125-LXV 3P 50A',
    )).get_json()['data']
    assert conflict['state'] == 'conflict'


def test_lookup_external_mitsubishi_catalog(multibrand_env, tmp_path, monkeypatch):
    from services.brand_catalog_service import lookup_external_mitsubishi_catalog
    monkeypatch.setenv('WMS_MITSUBISHI_CATALOG_DB', str(tmp_path / 'nonexistent.db'))
    with app.app_context():
        assert lookup_external_mitsubishi_catalog(gc_code='V1LX3CF') is None
