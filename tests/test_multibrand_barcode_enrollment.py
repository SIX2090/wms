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
        assert not ev_inc.complete and 'poles' in ev_inc.missing_params

        ev_c1 = extract_brand_identity(chint, spec='NXB-63 1P C16')
        ev_c2 = extract_brand_identity(chint, spec='NXB-63 2P C16')
        ev_c3 = extract_brand_identity(chint, spec='NXB-63 2P C32')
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
