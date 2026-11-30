import pytest

import app as w
from tests.test_browser_audit_20261029_repairs import audit_case, excel  # noqa: F401


@pytest.mark.parametrize('blank_rows', [0, 2])
def test_invalid_warehouse_status_reports_physical_excel_row(audit_case, blank_rows):
    client, _ = audit_case
    rows = [('SYN-GOOD', '合成有效仓', '启用')]
    rows.extend([(None, None, None)] * blank_rows)
    rows.append(('SYN-BAD', '合成错误仓', '合成非法状态'))
    content = excel(('仓库编码', '仓库名称', '状态'), rows)
    reply = client.post('/warehouse/import', data={'file': (content, 'synthetic.xlsx')})
    assert reply.status_code == 400
    msg = reply.json['msg']
    assert f'第{3 + blank_rows}行' in msg
    assert all(value in msg for value in ('状态', '合成非法状态', '启用', '停用', 'active', 'inactive'))
    with w.app.app_context():
        assert w.Warehouse.query.filter(w.Warehouse.code.in_(['SYN-GOOD', 'SYN-BAD'])).count() == 0
