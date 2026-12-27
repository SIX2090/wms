"""列表下载按钮与现有服务端权限一致，拒绝后首页能解释原因。"""
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import pytest

from tests.test_inventory_audit_20261202_four_fixes import ALL_ROLES, XHR, isolated_env


# 以业务页面和已验收的岗位矩阵为预期，不从请求钩子推导期望值。
_COMMON = {"viewer", "user"}
_DENIED = {
    "/transfer": _COMMON,
    "/subcontract": _COMMON,
    "/subcontract_issue": _COMMON,
    "/subcontract_receive": _COMMON,
    "/opening_stock/progress": _COMMON,
    "/contract": _COMMON,
    "/customer": _COMMON | {"purchase", "production"},
    "/supplier": _COMMON | {"sales", "production"},
    "/employee": set(ALL_ROLES) - {"admin"},
    "/material": set(ALL_ROLES) - {"admin", "warehouse", "finance"},
}


@pytest.mark.parametrize("role", ALL_ROLES)
def test_inventory_export_visibility(isolated_env, role):
    client = isolated_env["client_for"](role)
    mismatches = []
    for page, denied in _DENIED.items():
        query = {"embedded": "1", "warehouse_id": isolated_env["wh_a_id"]}
        rendered = client.get(page, query_string=query)
        if ((page == "/opening_stock/progress" and role == "finance")
                or (page == "/material" and role not in ("admin", "warehouse", "finance"))):
            assert rendered.status_code == 302 and rendered.location == "/", (role, page, rendered.location)
            assert client.get(page, query_string=query, headers=XHR).status_code == 403
            assert client.get(page + "/export", query_string=query, headers=XHR).status_code == 403
            continue
        assert rendered.status_code == 200, (role, page, rendered.location)
        doc = BeautifulSoup(rendered.data, "html.parser")
        target = page + "/export"
        buttons = [a for a in doc.select("a[href]") if urlsplit(a["href"]).path == target]
        if role in denied:
            result = client.get(target, query_string=query, headers=XHR)
            assert result.status_code == 403 and "Content-Disposition" not in result.headers, (role, page)
            assert not result.data.startswith(b"PK")
            if buttons:
                mismatches.append((target, "仍有按钮"))
        elif not buttons:
            mismatches.append((target, "缺少按钮"))
        else:
            workbook = client.get(buttons[0]["href"])
            assert workbook.status_code == 200, (role, page)
            assert "attachment" in workbook.headers.get("Content-Disposition", ""), (role, page)
            if page == "/opening_stock/progress":
                assert workbook.mimetype == "text/csv"
                assert workbook.data.decode("utf-8-sig").startswith("物料编码,物料名称,规格,单位,已建账仓数")
            else:
                assert workbook.data.startswith(b"PK"), (role, page)
    assert mismatches == [], role


@pytest.mark.parametrize("target", ["/user", "/user?embedded=1", "/admin/console", "/admin/mobile_tokens"])
def test_permission_redirect_explains_denial_once(isolated_env, target):
    client = isolated_env["client_for"]("warehouse")
    blocked = client.get(target)
    assert blocked.status_code == 302 and blocked.location == "/"
    home = client.get(blocked.location)
    assert home.status_code == 200
    dom = BeautifulSoup(home.data, "html.parser")
    messages = [x for x in dom.select('[role="alert"]') if "当前账号没有权限访问该页面" in x.get_text()]
    assert len(messages) == 1
    assert not dom.select('a[href="/user"],a[href="/admin/console"]')
    assert "当前账号没有权限访问该页面" not in client.get("/").get_data(as_text=True)
    admin = isolated_env["client_for"]("admin")
    assert admin.get(target).status_code == 200
    assert "当前账号没有权限访问该页面" not in admin.get("/").get_data(as_text=True)
