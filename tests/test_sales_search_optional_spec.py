"""销售列表的搜索摘要必须保留匹配物料和合同，空规格不能成为文本。"""
from bs4 import BeautifulSoup

import app as w
from tests.test_manufacturing_vouchers_s2 import _masters
from tests.test_project_equipment_http import _post, engineering_case, receipt_case


def test_sales_search_optional_spec(engineering_case):
    client, keys = engineering_case
    cid, customer, warehouse, _ = keys
    _, materials, _, _, _ = _masters(keys)
    with w.app.app_context():
        assert w.db.session.get(w.Material, materials['FG']).spec is None
        w.db.session.get(w.Material, materials['FG2']).spec = '合成 <规格> 2'
        w.db.session.commit()
    _post(client, '/sales/add', dict(
        customer_id=customer, contract_id=cid, warehouse_id=warehouse,
        items=[dict(code=code, quantity=1, price=3) for code in ('S2-FG', 'S2-FG2')],
    ), 'search-spec')

    def summaries(keyword):
        response = client.get('/sales', query_string=dict(
            search=keyword, warehouse_id=warehouse, embedded=1))
        assert response.status_code == 200
        page = BeautifulSoup(response.data, 'html.parser')
        return sorted(row.get_text(strip=True) for row in page.select(
            '#salesOrderTable [data-column-key="order_no"] .text-muted'))

    with_spec = 'S2-FG2 · 合成 <规格> 2 · ENGINEERING-SYN'
    assert summaries('规格') == [with_spec]
    assert summaries('S2-FG') == ['S2-FG · - · ENGINEERING-SYN', with_spec]
    assert summaries('不存在的物料') == []
