"""AI operational links distinguish ordinary receipts, issues and named types."""

import pytest

import app as w


@pytest.mark.parametrize('question,add_url,list_url', [
    ('怎么入库', '/in_order/add', '/in_order'),
    ('怎么采购入库', '/in_order/add', '/in_order?type=purchase_in'),
    ('怎么领料', '/out_order/add', '/out_order'),
    ('怎么产品入库', '/in_order/add?type=product', '/in_order?type=product_in'),
    ('怎么销售退货入库', '/in_order/add?type=sales_return', '/in_order?type=sales_return'),
    ('怎么其他入库', '/other_in_order/add', '/other_in_order'),
    ('怎么销售发货', '/out_order/add?type=sale', '/out_order?type=sale'),
    ('怎么采购退货出库', '/out_order/add?type=purchase_return', '/out_order?type=purchase_return'),
    ('怎么其他出库', '/other_out_order/add', '/other_out_order'),
])
def test_usage_help_navigation_uses_actual_document_type(question, add_url, list_url):
    with w.app.test_request_context('/'):
        response = w._ai_usage_help_response(question).json
        links = [action['url'] for action in response['actions']]
        assert links[:2] == [add_url, list_url]
        if '销售发货' in question:
            assert '所选仓库的库存' not in response['reply']
        for link in links[:2]:
            adapter = w.app.url_map.bind('localhost')
            endpoint, _ = adapter.match(link.split('?')[0], method='GET')
            assert endpoint in ('in_order_add_page', 'in_order_list', 'out_order_add_page', 'out_order_list')
