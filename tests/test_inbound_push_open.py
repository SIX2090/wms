"""An HTTP response may arrive before another operator deletes its target."""
from urllib.parse import urlsplit

import pytest
from bs4 import BeautifulSoup

import app as w
from tests.document_revision_client import document_post
from tests.test_document_edit_conflicts import revision
from tests.test_inbound_push_replay import receipt, conflict
from tests.test_product_receipt_sales_conversion import (
    convert, product_sale_case, receipt_case, stocks, work_order_sales_receipt,
)


def history(client, source, number):
    response = client.get(source)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    links = [a['href'] for a in page.select('a[href]') if a.get_text(strip=True) == number]
    assert links and len(set(links)) == 1
    return links[0]


def displayed(client, link, number):
    response = client.get(link, follow_redirects=True)
    assert response.status_code == 200, response.status_code
    assert number in response.get_data(as_text=True), number
    return response


def blocked(client, link, replacement):
    response = client.get(link, follow_redirects=True)
    page = response.get_data(as_text=True)
    wrong = replacement in page
    assert not wrong, (link, replacement)
    assert response.status_code == 409 and '来源单' in page
    assert response.cache_control.no_store
    assert 'document-revision' not in page


def remove(client, link):
    dest = urlsplit(link).path
    result = document_post(client, dest + '/delete')
    assert result.status_code == 200 and result.json['status'] == 'success', result.json


@pytest.mark.parametrize('target,kind', [('requisition', '采购入库'), ('other_out', '其他入库'),
                                         ('after_sale_out', '采购入库')])
def test_delayed_push_link_never_opens_a_new_document(receipt, target, kind):
    client, create = receipt
    path, data = create(7, 'first-four', target, kind)
    first = client.post(path, json=data).json
    repeat = client.post(path, json=data).json
    assert repeat['replayed'] and repeat['url'] == first['url']
    source = path.removesuffix('/push')
    old_history = history(client, source, first['order_no'])
    displayed(client, old_history, first['order_no'])
    displayed(client, repeat['url'], first['order_no'])
    remove(client, first['url'])
    second_path, next_data = create(10, 'next-seven', target, kind)
    new = client.post(second_path, json=next_data).json
    assert new['id'] == first['id'] and new['order_no'] != first['order_no']
    conflict(client.post(path, json=data))
    with w.app.app_context():
        before = stocks()
    for stale in (first['url'], repeat['url'], old_history):
        blocked(client, stale, new['order_no'])
        blocked(client, stale + '&mode=edit', new['order_no'])
    displayed(client, new['url'], new['order_no'])
    displayed(client, urlsplit(new['url']).path, new['order_no'])
    displayed(client, history(client, second_path.removesuffix('/push'), new['order_no']), new['order_no'])
    with w.app.app_context():
        model = w.AfterSaleOutOrder if target == 'after_sale_out' else w.OutOrder
        draft = model.query.one()
        assert draft.status == 'pending' and draft.items[0].quantity == 7
        assert stocks() == before and before[0] == 17 and before[-1] == 2
        assert [x.status for x in w.DocumentPushLine.query.order_by(w.DocumentPushLine.id)] == ['released','active']


def test_history_rechecks_released_allocation_even_if_number_repeats(receipt):
    client, create = receipt
    path, data = create(7, 'four')
    first = client.post(path, json=data).json
    link = history(client, path.removesuffix('/push'), first['order_no'])
    with w.app.app_context():
        date = w.OutOrder.query.one().created_at
    remove(client, first['url'])
    second_path, other = create(10, 'seven')
    new = client.post(second_path, json=other).json
    assert new['id'] == first['id']
    with w.app.app_context():
        order = w.OutOrder.query.one()
        order.order_no, order.created_at = first['order_no'], date
        w.DocumentPushLine.query.filter_by(status='active').one().target_document_no = first['order_no']
        w.db.session.commit()
    blocked(client, link, first['order_no'])
    blocked(client, first['url'], first['order_no'])
    current = client.post(second_path, json=other).json
    assert current['replayed'] and current['order_no'] == first['order_no']
    displayed(client, current['url'], current['order_no'])


def test_product_sale_open_after_original_was_deleted(product_sale_case):
    client, source_id, _ = product_sale_case
    src = f'/in_order/{source_id}'
    first = convert(client, source_id).json
    old = history(client, src, first['out_order_no'])
    displayed(client, old, first['out_order_no'])
    with w.app.app_context():
        before = stocks()
    remove(client, old)
    new = convert(client, source_id).json
    assert first['out_order_id'] == new['out_order_id'] and first['out_order_no'] != new['out_order_no']
    blocked(client, old, new['out_order_no'])
    blocked(client, first['open_url'], new['out_order_no'])
    url = new['open_url']
    assert convert(client, source_id).json['open_url'] == url
    displayed(client, url, new['out_order_no'])
    with w.app.app_context():
        assert stocks() == before and w.OutOrder.query.count() == 1


def test_pending_sales_order_draft_from_work_receipt_is_bound_to_its_identity(work_order_sales_receipt):
    client, receipt_id, order_id, line_id, _ = work_order_sales_receipt
    path = f'/sales/{order_id}'
    def issue():
        rev = revision(client, path)
        result = client.post(path + '/create_outbound', json={'items': [{'item_id': line_id, 'quantity': 3}]},
                             headers={'X-WMS-Document-Revision': rev})
        assert result.status_code == 200, result.json
        return result.json
    first = issue()
    notice = convert(client, receipt_id).json
    link = notice.get('open_url') or notice['redirect_url']
    displayed(client, link, first['order_no'])
    remove(client, link)
    new = issue()
    assert new['id'] == first['id'] and new['order_no'] != first['order_no']
    blocked(client, link, new['order_no'])
    displayed(client, convert(client, receipt_id).json['open_url'], new['order_no'])


def test_outbound_open_url_survives_valid_completion(product_sale_case):
    client, source_id, _ = product_sale_case
    saved = convert(client, source_id).json
    link = saved['open_url']
    dest = urlsplit(link)
    assert dest.path == f"/out_order/{saved['out_order_id']}" and dest.query
    displayed(client, link, saved['out_order_no'])
    blocked(client, link + '&' + dest.query, saved['out_order_no'])
    blocked(client, dest.path + '?from_push=', saved['out_order_no'])
    guest = w.app.test_client().get(link)
    assert guest.status_code in (302, 401) and saved['out_order_no'] not in guest.text
    result = client.post(dest.path + '/complete', headers={'X-WMS-Document-Revision': revision(client, link)})
    assert result.status_code == 200 and result.json['status'] == 'success'
    displayed(client, link, saved['out_order_no'])
    with w.app.app_context():
        recorded = stocks()
        assert recorded[0] == 8 and sum(row.quantity for row in w.StockTransaction.query.all()) == 8
    retry = convert(client, source_id).json
    assert retry['replayed'] and retry['open_url'] == link
    with w.app.app_context():
        assert recorded == stocks()


def test_read_outbound_rejects_removed_draft_before_reuse(receipt):
    client, create = receipt
    path, payload = create(7, 'deleted')
    first = client.post(path, json=payload).json
    link = first['url']
    remove(client, link)
    blocked(client, link, first['order_no'])
    assert client.get(urlsplit(link).path).status_code == 404
    conflict(client.post(path, json=payload))
    with w.app.app_context():
        assert w.OutOrder.query.count() == 0
        assert stocks()[0] == 7 and stocks()[-1] == 1


def test_missing_push_target_tells_sheet_to_check_source(receipt):
    client, create = receipt
    path, body = create(7, 'delayed-sheet')
    link = client.post(path, json=body).json['url']
    remove(client, link)
    response = client.get(link, headers={'X-WMS-Sheet': 'a' * 32, 'Accept': 'text/html'})
    assert response.status_code == 409
    assert response.is_json and response.json['status'] == 'error'
    assert '请从来源单' in response.json['msg']
    assert response.cache_control.no_store
    assert response.json['msg'] == client.get(link).text
