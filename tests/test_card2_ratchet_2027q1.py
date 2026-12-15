# -*- coding: utf-8 -*-
"""卡片 2 回归锁：2027-01-01 季度棘轮缺口清零与 AI-R13 Pydantic 输入契约。"""
from __future__ import annotations

import ast
import sys
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
SCRIPTS_DIR = ROOT / "scripts"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from request_input import (  # noqa: E402
    AgentBudgetCheckInput,
    AgentCircuitBreakerInput,
    AgentConcurrencyLockInput,
    AgentHumanConfirmationInput,
    AgentRetryRecordInput,
    AgentValidateSafetyInput,
)


def test_ai_r13_pydantic_models_accept_defaults_and_legacy_extra_fields():
    """兼容空载荷及既有 E2E 额外字段（如 budget_config）。"""
    budget = AgentBudgetCheckInput.model_validate({})
    assert budget.max_steps == 20
    assert budget.max_duration_seconds == 600
    assert budget.max_tool_calls == 50
    assert budget.current_steps == 0

    lock = AgentConcurrencyLockInput.model_validate(
        {"concurrency_key": "k1", "run_id": "r1", "lock_ttl_seconds": 120}
    )
    assert lock.action == "acquire"
    assert lock.lock_ttl_seconds == 120

    breaker = AgentCircuitBreakerInput.model_validate(
        {"provider_name": "gemini", "action": "record", "success": True}
    )
    assert breaker.threshold == 5
    assert breaker.success is True

    confirm = AgentHumanConfirmationInput.model_validate(
        {"run_id": "r2", "confirm_action": "submit", "target_id": "101"}
    )
    assert confirm.action == "request"
    assert confirm.target_id == "101"

    retry = AgentRetryRecordInput.model_validate(
        {
            "action": "create",
            "original_run_id": "r1",
            "retry_run_id": "r2",
            "original_evidence": {"step": 1},
        }
    )
    assert retry.retry_count == 1
    assert retry.original_evidence == {"step": 1}

    # 精确复现 scripts/verify_ai_browser_e2e.py:461 的真实调用载荷
    safety = AgentValidateSafetyInput.model_validate(
        {
            "budget_config": {"max_steps": 10, "max_duration_seconds": 600, "max_tool_calls": 50},
            "current_steps": 5,
            "current_tool_calls": 5,
            "started_at_iso": "2026-07-17T10:00:00",
            "now_iso": "2026-07-17T10:01:00",
        }
    )
    assert safety.current_steps == 5
    assert safety.was_stopped is None
    assert safety.allowed_roles is None


@pytest.mark.parametrize(
    "model_cls,bad_payload",
    [
        (AgentBudgetCheckInput, {"max_steps": "not-an-int"}),
        (AgentConcurrencyLockInput, {"lock_ttl_seconds": "bad-ttl"}),
        (AgentCircuitBreakerInput, {"threshold": "five"}),
        (AgentHumanConfirmationInput, {"step_no": "zero"}),
        (AgentRetryRecordInput, {"original_evidence": ["must-be-dict"]}),
        (AgentValidateSafetyInput, {"actions": "must-be-list"}),
    ],
)
def test_ai_r13_pydantic_models_reject_invalid_types(model_cls, bad_payload):
    """非法字段类型必须被 Pydantic 拦截，不能放行到业务逻辑。"""
    with pytest.raises(ValidationError):
        model_cls.model_validate(bad_payload)


def test_check_legacy_page_moved_to_check_routes_with_app_alias():
    """check_legacy_page 已迁入 app/routes/check.py，且 app/app.py 保留薄别名。"""
    check_tree = ast.parse((APP_DIR / "routes" / "check.py").read_text(encoding="utf-8"))
    found_routes = []
    for node in ast.walk(check_tree):
        if isinstance(node, ast.FunctionDef) and node.name == "check_legacy_page":
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "route"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                ):
                    found_routes.append(dec.args[0].value)
    assert set(found_routes) == {"/inventory_check/add", "/inventory_check", "/check/add"}

    app_tree = ast.parse((APP_DIR / "app.py").read_text(encoding="utf-8"))
    app_route_defs = [
        node
        for node in app_tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "check_legacy_page"
    ]
    assert not app_route_defs, "app/app.py 不应再以 def check_legacy_page() 挂载 @app.route"

    alias_assigns = [
        node
        for node in app_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "check_legacy_page" for t in node.targets)
    ]
    assert alias_assigns, "app/app.py 必须保留 check_legacy_page 薄重导出别名以维持导入兼容"


def test_full_gate_passes_under_2027_q1_ratchet():
    """按 2027-01-01 季度棘轮（-10%）全量测算必须 0 阻塞。"""
    import lint_wms_rules as lint

    orig_get_staged = lint.get_staged_added_lines
    orig_a11_full = lint.RULES["a11"].full_scan
    try:
        lint.RULES["a11"].full_scan = True
        lint.set_full_scan_for_staged_rules()
        results = {}
        for rid in lint._FULL_GATE_RULES:
            rule = lint.RULES[rid]
            files = rule.discover_files(ROOT)
            results[rid] = rule.scan(files, ROOT)
        rc = lint.check_full_scan_baseline(ROOT, results, today=date(2027, 1, 1))
        assert rc == 0, f"2027-01-01 季度棘轮未通过：{ {k: len(v) for k, v in results.items()} }"
        assert len(results["a8"]) <= 59
        assert len(results["a9"]) <= 195
        assert len(results["a10"]) <= 91
        assert len(results["a13"]) == 0
        assert len(results["a14"]) <= 28
    finally:
        lint.get_staged_added_lines = orig_get_staged
        lint.RULES["a11"].full_scan = orig_a11_full
