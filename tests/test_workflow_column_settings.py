"""Approval and audit column settings preserve the mandatory business evidence."""
from pathlib import Path
import re

import pytest


TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


@pytest.mark.parametrize(
    ("template", "target", "locked"),
    [
        ("approval.html", "approvalRegisterTable", {"kind", "request_no", "status", "action"}),
        (
            "pending_documents.html",
            "pendingBusinessTable",
            {"kind", "number", "status", "action_reason", "action"},
        ),
        (
            "operation_audit.html",
            "operationAuditRegisterTable",
            {"time", "username", "operation", "target", "content", "status"},
        ),
    ],
)
def test_workflow_columns_keep_identity_status_and_actions_visible(template, target, locked):
    contents = (TEMPLATES / template).read_text(encoding="utf-8")
    assert f"list_columns_toolbar('{target}')" in contents
    assert f'id="{target}" data-wms-column-context="list"' in contents
    attrs = contents.split("</thead>", 1)[0]
    direct = set(re.findall(r'data-column-key="(\w+)" data-field-settings-required="true"', attrs))
    sorted_keys = set(re.findall(r"column_key='(\w+)', column_required=true", attrs))
    assert direct | sorted_keys == locked
    assert all(f'<td data-column-key="{key}"' in contents for key in locked)


def test_audit_keeps_its_expanded_detail_row_together():
    contents = (TEMPLATES / "operation_audit.html").read_text(encoding="utf-8")
    assert 'data-wms-column-layout="grouped"' in contents
    assert re.search(
        r'<td data-wms-empty-fullspan colspan="9" class="p-3">\s*'
        r'{% with detail = row.stock_detail %}\s*'
        r"{% include 'operation_audit_stock_detail.html' %}",
        contents,
    )
