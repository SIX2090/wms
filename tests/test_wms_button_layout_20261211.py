from pathlib import Path

import pytest
from bs4 import BeautifulSoup


APP = Path(__file__).resolve().parents[1] / "app"


def template(name):
    return BeautifulSoup((APP / "templates" / f"{name}.html").read_text(encoding="utf-8"), "html.parser")


@pytest.mark.parametrize("name", [
    "adjustment", "after_sale_out", "ai_inventory_health", "ai_replenishment_smart",
    "bom", "check", "contract", "department", "employee", "in_order", "in_order_detail",
    "material", "mrp_detail", "out_order_detail", "purchase_order", "purchase_order_detail",
    "purchase_request", "report_view", "sales_dashboard", "sales_order", "sales_outbound_list",
    "sales_report", "sales_trend_report", "transfer", "warehouse",
])
def test_toolbar_uses_responsive_action_grid(name):
    toolbars = template(name).select(".wms-responsive-actions")
    assert toolbars
    assert all(toolbar.select_one(".btn") for toolbar in toolbars)


@pytest.mark.parametrize(("name", "label"), [
    ("ai_business_quality", "应用筛选"),
    ("operation_audit", "筛选"),
    ("purchase_order", "筛选"),
    ("report_view", "查询"),
    ("sales_contract_fulfillment", "查询"),
    ("sales_execution_report", "查询"),
    ("sales_order", "筛选"),
    ("sales_outbound_list", "查询"),
    ("subcontract", "筛选"),
])
def test_filter_actions_align_right_inside_the_filter_form(name, label):
    document = template(name)
    button = next(button for button in document.select("form button") if button.get_text(strip=True) == label)
    assert "justify-content-end" in button.parent["class"]
    assert button.find_parent("form").select_one("input:not([type=hidden]), select")


@pytest.mark.parametrize("name", ["report_view", "_report_toolbar"])
def test_print_panel_is_anchored_inside_the_responsive_toolbar(name):
    toolbar = template(name).select_one("#reportToolbar.wms-responsive-actions")
    assert toolbar is not None
    panel = toolbar.select_one("#reportPrintMenu > .wms-action-panel")
    assert panel is not None
    assert panel.select_one("#templatePreviewBtn")
    assert panel.select_one("#templatePrintBtn, [data-report-download]")
