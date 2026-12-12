from pathlib import Path
from types import SimpleNamespace as Row

from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader


def test_sales_delivery_project_follows_the_exact_contract_per_line():
    templates = Path(__file__).resolve().parents[1] / 'app/templates'
    env = Environment(loader=FileSystemLoader(templates), autoescape=True)
    env.filters['quantity'] = str
    a = Row(contract_no='FIT-1', project_name='甲工程')
    b = Row(contract_no='FIT-2', project_name='乙工程')
    sale = Row(contract_no='FIT-1', contract=a, project_name='甲工程')
    lines = []
    for contract, qty, price in [(a, 6, 37.89), (b, 4, 11)]:
        src = Row(sales_order=sale, contract=contract, contract_no=contract.contract_no)
        lines.append(Row(contract_no=contract.contract_no, source_sales_order_item=src,
                         material=Row(code='000002', name='装配设备'), quantity=qty,
                         price=price, amount=price * qty))
    order = Row(business_type='销售出库', items=lines, contract=a, contract_no='FIT-1',
                project_name='甲工程', total_amount=271.34)
    for visible in (True, False):
        html = env.get_template('print_out.html').render(
            order=order, config={}, price_dimension_enabled=visible, request=Row(args={}),
            url_for=lambda *args, **kwargs: '/fixture')
        rows = [tr.get_text(' ', strip=True) for tr in BeautifulSoup(html, 'html.parser').select('tr')
                if '000002' in tr.get_text()]
        assert len(rows) == 2
        assert '甲工程' in rows[0] and '乙工程' not in rows[0] and 'FIT-1' in rows[0]
        assert '乙工程' in rows[1] and '甲工程' not in rows[1] and 'FIT-2' in rows[1]
        assert ('37.89' in rows[0]) is visible and '37.89' not in rows[1]
        assert ('11.00' in rows[1]) is visible and '11.00' not in rows[0]
