"""扫码查询结果不得挤走仓库和重新查询入口，办理模式保留原有字段顺序。"""
from bs4 import BeautifulSoup
import pytest

from tests.test_web_document_idempotency import receipt_case


@pytest.mark.parametrize('mode', ['query', 'in', 'out', 'check'])
def test_mobile_scan_query_controls_stay_before_results(receipt_case, mode):
    client, _ = receipt_case
    response = client.get('/mobile/scan', query_string={'mode': mode})
    assert response.status_code == 200
    soup = BeautifulSoup(response.data, 'html.parser')
    order = [e['id'] for e in soup.select('#matchList, #materialCard, #scanForm')]
    if mode == 'query':
        assert order == ['scanForm', 'matchList', 'materialCard']
        assert soup.select_one('#scanForm #submitBtn').get_text(strip=True) == '查询库存'
        assert soup.select_one('#batchMode') is None
    else:
        assert order == ['matchList', 'materialCard', 'scanForm']
    assert len(soup.select('#scanForm #submitBtn')) == 1
    assert soup.select_one('#scanForm #warehouseInput[required]')
    assert soup.select_one('#materialCard #materialCode')
    assert soup.select_one('#materialCard #materialStock')
