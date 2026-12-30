"""货拉拉导入。通过真实文件、登录角色和确认请求核对快照及批次。"""
from decimal import Decimal

import pytest

from tests.test_hll_enterprise import (
    HEAD, VIEW, _commit, _file, _post, _row, hll, menu_documents, shipped, soup, w,  # noqa: F401
)


def _preview(client, content):
    resp = _post(client, content)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.json['data']


def _without_price():
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()


def test_hll_restore_missing_freight_only(hll):
    from models import HllWaybill
    from services.hll_import import HIDDEN
    c = hll[0]('warehouse')
    items = [_row(i, **{'实付金额(元)': 100 + i}) for i in range(11)]
    content = _file(items)
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    assert _commit(c, content)['partial'] == 11
    with w.app.app_context():
        assert HllWaybill.query.filter_by(paid=None).count() == 11
        w.set_system_setting('shipment_freight_enabled', '1')
        w.db.session.commit()
    preview = _preview(c, content)
    assert preview['review'] == len(preview['differences']) == 11
    assert {entry['bill'] for entry in preview['differences']} == {item['订单号'] for item in items}
    for entry in preview['differences']:
        assert entry['selectable'] and not entry['restricted']
        assert entry['changes'] and all(change['field'] in HIDDEN and change['before'] == '未提供'
                                        for change in entry['changes'])
    with w.app.app_context():
        assert HllWaybill.query.filter_by(paid=None).count() == 11
    result = _post(c, content, token=preview['token'], selected=','.join(i['订单号'] for i in items)).json['data']
    assert result['updated'] == 11 and result['added'] == result['review'] == 0
    assert _commit(c, content)['skipped'] == 11
    with w.app.app_context():
        bills = HllWaybill.query.order_by(HllWaybill.waybill).all()
        assert [bill.paid for bill in bills] == [Decimal(i) for i in range(100, 111)]
        assert all(not b.details.get('_hll_review') and not b.details.get('_hll_price_review') for b in bills)
        assert not w.SalesShipment.query.count()


def test_hll_review_contact_and_official_fields(hll):
    from models import HllImport, HllWaybill
    sales = hll[0]('sales')
    _commit(sales, _file([_row()]))
    changes = dict(起始路线='起点二 至 终点公司', 收货人信息='新终点路99号\\王工\\13900008888', 车型='小货',
                   车牌号='粤B00000', 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00',
                   支付方式='月结', **{'里程（公里)': 9, '订单金额(元)': 120, '实付金额(元)': 99,
                                     '优惠金额': -21, '可开票金额(元)）': 98, '下单人(员工)': '员工乙'})
    content = _file([_row(**changes)])
    preview = _preview(sales, content)
    entry, = preview['differences']
    fields = {d['field']: d for d in entry.get('changes', [])}
    assert '收货地址' in fields and '收货电话' in fields
    assert (fields['收货地址']['before'], fields['收货地址']['after']) == ('终点路8号', '新终点路99号')
    assert (fields['收货电话']['before'], fields['收货电话']['after']) == ('139****1234', '139****8888')
    assert fields['收货电话']['after_full'] == '13900008888'
    assert fields['收货人']['after'] == '王工' and fields['收货单位']['after'] == '终点公司'
    assert {'车牌号', '车型', '起始路线', '用车时间', '完成时间', '里程(公里)', '订单金额(元)', '实付金额(元)',
            '优惠金额', '可开票金额(元)', '支付方式', '下单人(员工)'} <= fields.keys()
    assert entry['risk'] and entry['selectable']
    with w.app.app_context():
        assert HllWaybill.query.one().destination == '终点路8号'
    assert _post(sales, content, token=preview['token'], selected=entry['bill']).json['data']['updated'] == 1
    with w.app.app_context():
        order = HllWaybill.query.one()
        assert order.destination == '新终点路99号' and order.phone == '13900008888'
        batch = w.db.session.get(HllImport, order.batch_id)
        assert '13900008888' not in str(batch.stats) and '13900001234' not in str(batch.stats)
        assert '139****8888' in str(batch.stats)


def test_hll_prior_dispute_is_not_an_ordinary_change(hll):
    c = hll[0]('warehouse')
    _commit(c, _file([_row()]))
    assert _commit(c, _file([_row(订单状态='已取消')]))['review'] == 1
    later = _file([_row(车牌号='粤B00000')])
    entry, = _preview(c, later)['differences']
    assert entry['risk'] and '历史差异' in entry['reason']
    assert entry['selectable'] and entry['can_keep']
    assert _commit(c, later, selected=entry['bill'])['updated'] == 1
    assert _preview(c, later)['differences'][0]['kind'] == 'skipped'


def test_hll_preserve_omitted_optional_columns(hll):
    from models import HllWaybill
    c = hll[0]('sales')
    _commit(c, _file([_row()]))
    headers = [h for h in HEAD if h not in ('优惠金额', '支付方式', '可开票金额(元)）')]
    identical = _commit(c, _file([_row()], headers), confirm_changes='1')
    assert (identical['updated'], identical['skipped']) == (0, 1)
    assert _commit(c, _file([_row(车型='面包车')], headers), confirm_changes='1')['updated'] == 1
    with w.app.app_context():
        bill = HllWaybill.query.one()
        assert bill.vehicle == '面包车'
        assert bill.details['优惠金额'] == '-5.78' and bill.details['支付方式'] == '企业钱包'
        assert bill.details['可开票金额(元)'] == '199.22'


def test_hll_explicit_blank_zero_refund(hll):
    from models import HllWaybill
    c = hll[0]('warehouse')
    _commit(c, _file([_row(i) for i in range(3)]))
    rows = [_row(i, 支付方式='', 优惠金额=None, **{'实付金额(元)': value})
            for i, value in enumerate([None, 0, -11.09])]
    content = _file(rows)
    preview = _preview(c, content)
    assert all(d.get('risk') for d in preview['differences'])
    paid = [next(f for f in row['changes'] if f['field'] == '实付金额(元)') for row in preview['differences']]
    assert [d['after'] for d in paid] == [None, '0.00', '-11.09']
    assert _commit(c, content)['updated'] == 0
    with w.app.app_context():
        assert all(b.paid == Decimal('199.22') for b in HllWaybill.query.all())
    stats = _commit(c, content, selected=','.join(r['订单号'] for r in rows))
    assert stats['updated'] == 3 and stats['review'] == 0
    with w.app.app_context():
        bills = HllWaybill.query.order_by(HllWaybill.waybill).all()
        assert [b.paid for b in bills] == [None, Decimal('0'), Decimal('-11.09')]
        assert all(b.details['优惠金额'] is None and b.details['支付方式'] == '' for b in bills)
        assert all(b.details['订单金额(元)'] == '205.00' for b in bills)


def test_hll_mixed_updates_keep_and_skip(hll):
    from models import HllImport, HllWaybill
    c = hll[0]('sales')
    original = [_row(), _row(1, 订单状态='运输中', 完成时间='-'), _row(2), _row(3)]
    _commit(c, _file(original))
    mixed = _file([_row(订单状态='运输中', 完成时间='-'), _row(1), _row(2, 订单状态='已取消'), _row(3), _row(4)])
    check = _preview(c, mixed)
    assert (check['review'], check['added'], check['skipped']) == (3, 1, 1)
    by_bill = {d['bill']: d for d in check['differences']}
    assert by_bill[_row()['订单号']].get('risk') and by_bill[_row(2)['订单号']]['risk']
    assert not by_bill[_row(1)['订单号']]['risk']
    stats = _commit(c, mixed, selected=_row(1)['订单号'], kept=_row(2)['订单号'])
    assert (stats['updated'], stats['added'], stats['skipped'], stats['review']) == (1, 1, 2, 1)
    with w.app.app_context():
        bills = HllWaybill.query.order_by(HllWaybill.waybill).all()
        assert [b.status for b in bills] == ['已完成'] * 5
        assert bills[0].details['_hll_review'] and not bills[2].details.get('_hll_review')
        records = HllImport.query.order_by(HllImport.id.desc()).first().stats['records']
        assert next(r for r in records if r['bill'] == _row(2)['订单号'])['result'] == '保留原值'
    assert _commit(c, _file([_row()]))['skipped'] == 1
    with w.app.app_context():
        assert HllWaybill.query.filter_by(waybill=_row()['订单号']).one().details['_hll_review']
    _commit(c, mixed, kept=_row()['订单号'])
    with w.app.app_context():
        assert not HllWaybill.query.filter_by(waybill=_row()['订单号']).one().details.get('_hll_review')


@pytest.mark.parametrize('old,new', [('已完成', '待接单'), ('已取消', '运输中'), ('已完成', '已取消')])
def test_hll_risky_status_still_confirmable(hll, old, new):
    from models import HllWaybill
    c = hll[0]('warehouse')
    _commit(c, _file([_row(订单状态=old)]))
    content = _file([_row(订单状态=new)])
    entry, = _preview(c, content)['differences']
    assert entry.get('risk') and entry['selectable']
    assert _commit(c, content, selected=entry['bill'])['updated'] == 1
    with w.app.app_context():
        assert HllWaybill.query.one().status == new


def test_hll_batch_changes_and_visibility(hll):
    from models import HllImport, HllWaybill
    c = hll[0]('sales')
    _commit(c, _file([_row()]))
    _commit(c, _file([_row(**{'实付金额(元)': 25.67})]), confirm_changes='1')
    with w.app.app_context():
        batch = w.db.session.get(HllImport, HllWaybill.query.one().batch_id)
        assert batch.source == '文件导入' and batch.operator_id and batch.created
        assert batch.stats['start'] == batch.stats['end'] == '2026-12-14'
        assert _row()['订单号'] in str(batch.stats) and '199.22' in str(batch.stats) and '25.67' in str(batch.stats)
    history = soup(c.get(VIEW+'/history')).text
    assert _row()['订单号'] in history and '199.22' in history and '25.67' in history
    _without_price()
    for path in [VIEW, VIEW+'/history']:
        body = c.get(path).get_data(as_text=True)
        assert '199.22' not in body and '25.67' not in body and '企业钱包' not in body


def test_hll_hidden_price_status_only(hll):
    from models import HllWaybill
    c = hll[0]('warehouse')
    _commit(c, _file([_row(订单状态='运输中', 完成时间='-')]))
    _without_price()
    content = _file([_row()])
    p = _preview(c, content)
    assert '199.22' not in str(p) and p['review'] == 1
    assert _post(c, content, token=p['token'], confirm_changes='1').status_code == 403
    stats = _commit(c, content, selected=_row()['订单号'])
    assert stats['updated'] == 1 and stats['review'] == 0
    with w.app.app_context():
        b = HllWaybill.query.one()
        assert b.status == '已完成' and str(b.finished) == _row()['完成时间']
        assert b.paid == Decimal('199.22') and b.details['优惠金额'] == '-5.78'


def test_hll_hidden_settlement_never_overwrites(hll):
    from models import HllImport, HllWaybill
    c = hll[0]('sales')
    _commit(c, _file([_row(订单状态='运输中', 完成时间='-')]))
    _without_price()
    content = _file([_row(支付方式='敏感结算', 优惠金额=-11.29, **{'实付金额(元)': 45.97})])
    preview = _preview(c, content)
    entry, = preview['differences']
    assert all(v not in str(preview) for v in ('敏感结算', '企业钱包', '45.97', '199.22', '-11.29'))
    assert entry['selectable'] and entry['restricted']
    assert _post(c, content, token=preview['token'], kept=entry['bill']).status_code == 400
    stats = _commit(c, content, selected=entry['bill'])
    assert stats['review'] == stats['partial'] == 1 and not stats['updated']
    with w.app.app_context():
        b = HllWaybill.query.one()
        assert b.status == '已完成' and b.details['_hll_review']
        assert b.paid == Decimal('199.22') and b.details['支付方式'] == '企业钱包'
        assert b.details['优惠金额'] == '-5.78' and b.details['实付金额(元)'] == '199.22'
        batch = w.db.session.get(HllImport, b.batch_id)
        assert '45.97' not in str(batch.stats) and '敏感结算' not in str(batch.stats)
    again = _preview(c, content)
    assert not again['differences'][0]['selectable']
    assert _post(c, content, token=again['token'], selected=entry['bill']).status_code == 400


def test_hll_hidden_new_order_requires_price_review(hll):
    from models import HllWaybill
    c = hll[0]('warehouse')
    _without_price()
    stats = _commit(c, _file([_row()]))
    assert stats['review'] == 1 and stats['added'] == 0
    with w.app.app_context():
        b = HllWaybill.query.one()
        assert b.status == '已完成' and b.paid is None and b.details['_hll_review']
        assert '199.22' not in str(b.details) and '企业钱包' not in str(b.details)


def test_hll_hidden_new_partial_counts(hll):
    c = hll[0]('sales')
    _without_price()
    result = _commit(c, _file([_row(), _row(), _row(1)]))
    assert (result['total'], result['review'], result['skipped']) == (3, 2, 1)
    assert result['partial'] == 2 and result['outcome'] == '部分完成'


def test_hll_conflicting_variants_retain_fee_review(hll):
    from models import HllImport, HllWaybill
    c = hll[0]('sales')
    _commit(c, _file([_row()]))
    content = _file([_row(), _row(**{'实付金额(元)': 33.47}), _row(车牌号='粤C12345')])
    assert _commit(c, content)['review'] == 3
    with w.app.app_context():
        b = HllWaybill.query.one()
        assert b.paid == Decimal('199.22') and b.plate == '粤A00000' and b.details.get('_hll_price_review')
        batch = HllImport.query.order_by(HllImport.id.desc()).first()
        entry, = batch.stats['records']
        assert {(d['field'], d['after'], d['position']) for d in entry['changes']} == {
            ('实付金额(元)', '33.47', 2), ('车牌号', '粤C12345', 3),
        }
    _without_price()
    preview = _preview(c, content)
    assert preview['differences'][0]['restricted'] and not preview['differences'][0]['selectable']
    assert '33.47' not in str(preview) and '33.47' not in c.get(VIEW+'/history').get_data(as_text=True)


def test_hll_previous_settlement_requires_explicit_review(hll):
    from models import HllWaybill
    c = hll[0]('sales')
    _commit(c, _file([_row(订单状态='运输中', 完成时间='-')]))
    other_price = _file([_row(订单状态='运输中', 完成时间='-', **{'实付金额(元)': 25.67})])
    assert _commit(c, other_price)['review'] == 1
    with w.app.app_context():
        assert HllWaybill.query.one().details.get('_hll_price_review')
    _without_price()
    current = _file([_row()])
    entry, = _preview(c, current)['differences']
    assert entry['restricted'] and entry['selectable'] and not entry['can_keep']
    stats = _commit(c, current, selected=entry['bill'])
    assert stats['partial'] == stats['review'] == 1
    with w.app.app_context():
        b = HllWaybill.query.one()
        assert b.status == '已完成' and b.paid == Decimal('199.22') and b.details['_hll_review']
        w.set_system_setting('shipment_freight_enabled', '1')
        w.db.session.commit()
    assert _commit(c, current)['skipped'] == 1
    same, = _preview(c, current)['differences']
    assert same['can_keep'] and not same['selectable'] and not same['changes']
    result = _commit(c, current, kept=entry['bill'])
    assert (result['updated'], result['review'], result['skipped']) == (0, 0, 1)
    with w.app.app_context():
        bill = HllWaybill.query.one()
        assert not bill.details.get('_hll_review') and not bill.details.get('_hll_price_review')
        assert bill.paid == Decimal('199.22')


def test_hll_changed_after_preview_requires_new_confirmation(hll):
    from models import HllWaybill
    sales, warehouse = hll[0]('sales'), hll[0]('warehouse')
    _commit(sales, _file([_row()]))
    content = _file([_row(车型='小货')])
    preview = _preview(sales, content)
    _commit(warehouse, _file([_row(车牌号='粤L11111')]), confirm_changes='1')
    assert _post(sales, content, token=preview['token'], selected=_row()['订单号']).status_code == 409
    with w.app.app_context():
        b = HllWaybill.query.one()
        assert b.plate == '粤L11111' and b.vehicle == '中货'


def test_hll_file_conflict_and_unknown_cannot_be_selected(hll):
    from models import HllWaybill
    c = hll[0]('sales')
    _commit(c, _file([_row()]))
    content = _file([_row(), _row(车型='小货'), _row(2, 订单状态='特殊状态')])
    pre = _preview(c, content)
    assert pre['review'] == 3 and all(d.get('selectable') is False for d in pre['differences'])
    for number in [_row()['订单号'], _row(2)['订单号'], _row(3)['订单号']]:
        assert _post(c, content, token=pre['token'], selected=number).status_code == 400
    assert _commit(c, content)['review'] == 3
    with w.app.app_context():
        old = HllWaybill.query.filter_by(waybill=_row()['订单号']).one()
        assert old.vehicle == '中货' and old.details['_hll_review']
        assert HllWaybill.query.filter_by(status='特殊状态').count() == 1


def test_hll_multi_stop_preserves_text_without_guessing(hll):
    from models import HllWaybill
    c = hll[0]('warehouse')
    order = _row(点位数=2, 起始路线='起点 至 客户甲 至 客户乙', 收货人信息='甲路1号\\乙路2号')
    _commit(c, _file([order]))
    with w.app.app_context():
        bill = HllWaybill.query.one()
        assert bill.details['起始路线'] == order['起始路线'] and bill.details['收货人信息'] == order['收货人信息']
        assert not (bill.recipient or bill.destination or bill.phone) and not w.SalesShipment.query.count()
    for term in ('客户乙', '乙路2号'):
        table = soup(c.get(VIEW, query_string={'q': term})).select_one('#hllTable tbody')
        assert order['订单号'] in table.text and '待核对' in table.text


@pytest.mark.parametrize('private_text', ['https://example.invalid/file?signature=synthetic', 'Cookie: synthetic'])
def test_hll_reject_credentials_in_file_and_history(hll, private_text):
    from models import HllImport, HllWaybill
    c = hll[0]('warehouse')
    response = _post(c, _file([_row(订单备注=private_text)], [*HEAD, '订单备注']))
    assert response.status_code == 400 and 'synthetic' not in response.get_data(as_text=True)
    with w.app.app_context():
        assert not HllWaybill.query.count()
        assert 'synthetic' not in str(HllImport.query.one().stats)
