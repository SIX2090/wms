#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WMS 长期维护架构质量自动化门禁（零第三方依赖，可接入手动巡检与 CI）。

检查项：
1. arch_services_to_routes：app/services/** 禁止反向依赖 routes（硬门禁 = 0）
2. arch_routes_to_app：app/routes/** 禁止直接反向导入顶层 app 模块（硬门禁 = 0）
3. arch_routes_to_routes_biz：非 register_* 跨路由业务导入棘轮上限（只减不增）
4. arch_ai_to_routes：app/ai/** 反向依赖 routes 棘轮上限（当前 2，只减不增）
5. arch_models_to_services：app/models/** 反向依赖 services 棘轮上限（当前 3，只减不增）
6. arch_template_static_version：模板禁止裸未定义 {{ STATIC_VERSION }} 与漏 ?v= 的本地业务 CSS/JS（硬门禁 = 0）
7. arch_sheet_bare_nav_timeout：单据翻单页禁止未托管的裸导航 setTimeout（硬门禁 = 0）
8. arch_sqlite_pragma_order：app/app.py 与 app/legacy_migrate.py 中 busy_timeout 必须先于 journal_mode=WAL（硬门禁 = 0）
9. arch_schema_upgrade_models：app/schema_upgrade.py 的 load_schema_models() 必须完整覆盖业务+AI 4 表+document_evidence 模型集合（硬门禁 = 0）
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
TPL_DIR = APP_DIR / "templates"
BASELINE_PATH = ROOT / "scripts" / "lint_architecture_baseline.json"

SHEET_MANAGED_FILES = [
    TPL_DIR / "document_table_form.html",
    TPL_DIR / "in_order_detail.html",
    TPL_DIR / "out_order_detail.html",
    TPL_DIR / "sales_order_add.html",
    TPL_DIR / "sales_order_edit.html",
    TPL_DIR / "sales_order_detail.html",
    TPL_DIR / "purchase_order_add.html",
    TPL_DIR / "purchase_order_detail.html",
    TPL_DIR / "subcontract_detail.html",
    TPL_DIR / "subcontract_issue.html",
    TPL_DIR / "subcontract_receive.html",
    TPL_DIR / "after_sale_out_add.html",
    TPL_DIR / "after_sale_out_detail.html",
    TPL_DIR / "adjustment_add.html",
    APP_DIR / "static" / "js" / "pages" / "opening-stock.js",
]


def _check_dependency_direction() -> Tuple[List[str], List[str], List[str], List[str], List[str]]:
    svc_to_route: List[str] = []
    route_to_app: List[str] = []
    route_to_route_biz: List[str] = []
    ai_to_route: List[str] = []
    models_to_svc: List[str] = []

    for py in sorted((APP_DIR / "services").rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module and (n.module == "routes" or n.module.startswith("routes.")):
                svc_to_route.append(f"{py.relative_to(ROOT)}:{n.lineno} -> {n.module}")
            elif isinstance(n, ast.Import):
                for a in n.names:
                    if a.name == "routes" or a.name.startswith("routes."):
                        svc_to_route.append(f"{py.relative_to(ROOT)}:{n.lineno} -> {a.name}")

    for py in sorted((APP_DIR / "routes").rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module:
                if n.module == "app":
                    route_to_app.append(f"{py.relative_to(ROOT)}:{n.lineno} -> app")
                elif n.module.startswith("routes."):
                    names = [a.name for a in n.names]
                    if not all(name.startswith("register_") for name in names):
                        route_to_route_biz.append(f"{py.relative_to(ROOT)}:{n.lineno} -> {n.module} ({','.join(names)})")
            elif isinstance(n, ast.Import):
                for a in n.names:
                    if a.name == "app":
                        route_to_app.append(f"{py.relative_to(ROOT)}:{n.lineno} -> app")

    ai_dir = APP_DIR / "ai"
    if ai_dir.is_dir():
        for py in sorted(ai_dir.rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom) and n.module and (n.module == "routes" or n.module.startswith("routes.")):
                    ai_to_route.append(f"{py.relative_to(ROOT)}:{n.lineno} -> {n.module}")
                elif isinstance(n, ast.Import):
                    for a in n.names:
                        if a.name == "routes" or a.name.startswith("routes."):
                            ai_to_route.append(f"{py.relative_to(ROOT)}:{n.lineno} -> {a.name}")

    models_dir = APP_DIR / "models"
    if models_dir.is_dir():
        for py in sorted(models_dir.rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom) and n.module and (n.module == "services" or n.module.startswith("services.")):
                    models_to_svc.append(f"{py.relative_to(ROOT)}:{n.lineno} -> {n.module}")
                elif isinstance(n, ast.Import):
                    for a in n.names:
                        if a.name == "services" or a.name.startswith("services."):
                            models_to_svc.append(f"{py.relative_to(ROOT)}:{n.lineno} -> {a.name}")

    return svc_to_route, route_to_app, route_to_route_biz, ai_to_route, models_to_svc


def _check_templates_static_version() -> List[str]:
    bare_re = re.compile(r"\{\{\s*STATIC_VERSION\s*\}\}")
    unver_re = re.compile(
        r'''(?:src|href)\s*=\s*["'](?:/static/[^"']+\.(?:js|css)|\{\{\s*url_for\(\s*['"]static['"]\s*,\s*filename\s*=\s*['"][^'"]+\.(?:js|css)['"]\s*\)\s*\}\})["']'''
    )
    hits: List[str] = []
    for html in sorted(TPL_DIR.rglob("*.html")):
        rel = html.relative_to(ROOT)
        for line_no, line in enumerate(html.read_text(encoding="utf-8").splitlines(), start=1):
            if bare_re.search(line):
                hits.append(f"{rel}:{line_no}: bare STATIC_VERSION")
            for m in unver_re.finditer(line):
                snip = m.group(0)
                if "?v=" not in snip and "cdn/" not in snip:
                    hits.append(f"{rel}:{line_no}: missing ?v= in {snip}")
    return hits


def _check_sheet_bare_nav_timeouts() -> List[str]:
    bare_re = re.compile(r"(?<![.\w])setTimeout\(")
    hits: List[str] = []
    for path in SHEET_MANAGED_FILES:
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if bare_re.search(line) and any(k in line for k in ("location.", "reload", "href", "window.location")):
                hits.append(f"{rel}:{line_no}: {line.strip()[:100]}")
    return hits


def _check_sqlite_pragma_order() -> List[str]:
    hits: List[str] = []
    app_src = (APP_DIR / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(app_src)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_set_sqlite_pragma"), None)
    if fn is None:
        hits.append("app/app.py: 缺少 _set_sqlite_pragma")
    else:
        seg = ast.get_source_segment(app_src, fn) or ""
        i_bt = seg.find("PRAGMA busy_timeout")
        i_wal = seg.find("PRAGMA journal_mode=WAL")
        if i_bt < 0 or i_wal < 0 or i_bt > i_wal:
            hits.append("app/app.py:_set_sqlite_pragma: PRAGMA busy_timeout 必须先于 PRAGMA journal_mode=WAL")

    leg_src = (APP_DIR / "legacy_migrate.py").read_text(encoding="utf-8")
    i_bt = leg_src.find("PRAGMA busy_timeout=60000")
    i_wal = leg_src.find("PRAGMA journal_mode=WAL")
    if i_bt < 0 or i_wal < 0 or i_bt > i_wal:
        hits.append("app/legacy_migrate.py: PRAGMA busy_timeout 必须先于 PRAGMA journal_mode=WAL")
    return hits


def _check_upgrade_schema_models() -> List[str]:
    hits: List[str] = []
    schema_py = APP_DIR / "schema_upgrade.py"
    tree = ast.parse(schema_py.read_text(encoding="utf-8"), filename=str(schema_py))
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "load_schema_models"), None)
    if fn is None:
        return ["app/schema_upgrade.py: 缺少 load_schema_models()"]

    imported_mods = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Import):
            for a in n.names:
                imported_mods.add(a.name)
        elif isinstance(n, ast.ImportFrom) and n.module:
            imported_mods.add(n.module)

    for required_mod in ("models", "ai.models", "document_evidence"):
        if required_mod not in imported_mods:
            hits.append(f"app/schema_upgrade.py:load_schema_models() 缺少导入 {required_mod}")
    if "app" in imported_mods:
        hits.append("app/schema_upgrade.py:load_schema_models() 禁止导入 app.py")

    # 在完整依赖环境下实际执行 load_schema_models() 核对真实表集合（-S 最小环境自动跳过运行时段）
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:
        return hits

    app_str = str(APP_DIR)
    if app_str not in sys.path:
        sys.path.insert(0, app_str)
    try:
        from schema_upgrade import load_schema_models
        metadata = load_schema_models()
        tables = set(metadata.tables.keys())
        required_tables = {"material", "warehouse", "stock_transaction", "document_evidence"}
        missing_core = sorted(required_tables - tables)
        if missing_core:
            hits.append(f"load_schema_models() 缺失核心表: {', '.join(missing_core)}")
        ai_tables = sorted(t for t in tables if t.startswith("ai_"))
        if len(ai_tables) < 4:
            hits.append(f"load_schema_models() 注册的 AI 表不足 4 张: {ai_tables}")
        if "app" in sys.modules:
            hits.append("load_schema_models() 运行期意外导入了顶层 app 模块")
    except Exception as exc:
        hits.append(f"load_schema_models() 实测异常: {exc}")
    return hits


def run_all_checks() -> Dict[str, List[str]]:
    svc_to_route, route_to_app, route_to_route_biz, ai_to_route, models_to_svc = _check_dependency_direction()
    return {
        "arch_services_to_routes": svc_to_route,
        "arch_routes_to_app": route_to_app,
        "arch_routes_to_routes_biz": route_to_route_biz,
        "arch_ai_to_routes": ai_to_route,
        "arch_models_to_services": models_to_svc,
        "arch_template_static_version": _check_templates_static_version(),
        "arch_sheet_bare_nav_timeout": _check_sheet_bare_nav_timeouts(),
        "arch_sqlite_pragma_order": _check_sqlite_pragma_order(),
        "arch_schema_upgrade_models": _check_upgrade_schema_models(),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="WMS 架构质量自动化门禁")
    parser.add_argument("--full-gate", action="store_true", help="按基线棘轮做硬门禁校验（超过上限即返回非 0）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出扫描结果")
    args = parser.parse_args(argv)

    results = run_all_checks()
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8")) if BASELINE_PATH.is_file() else {"rules": {}}
    limits = {k: int(v.get("max_allowed", 0)) for k, v in baseline.get("rules", {}).items()}

    failed = []
    for rule_id, items in results.items():
        limit = limits.get(rule_id, 0)
        if len(items) > limit:
            failed.append((rule_id, len(items), limit, items))

    if args.json:
        print(json.dumps({
            "counts": {k: len(v) for k, v in results.items()},
            "limits": limits,
            "passed": len(failed) == 0,
            "failures": {r: it for r, _, _, it in failed},
        }, ensure_ascii=False, indent=2))
    else:
        for rule_id, items in results.items():
            limit = limits.get(rule_id, 0)
            status = "PASS" if len(items) <= limit else "FAIL"
            print(f"[{status}] {rule_id}: {len(items)} / 上限 {limit}")
            if len(items) > limit:
                for line in items[:15]:
                    print(f"    - {line}")
        if failed:
            print(f"架构门禁失败：{len(failed)} 条规则超出允许上限")
        else:
            print(f"架构门禁通过：全部 {len(results)} 项架构质量约束达标")

    if args.full_gate and failed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
