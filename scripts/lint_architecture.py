#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WMS 长期维护架构质量自动化门禁（零第三方依赖，可接入手动巡检与 CI）。

检查项：
1. arch_services_to_routes：app/services/** 禁止反向依赖 routes（硬门禁 = 0）
2. arch_routes_to_app：app/routes/** 禁止直接反向导入顶层 app 模块（硬门禁 = 0）
3. arch_routes_to_routes_biz：非 register_* 跨路由业务导入棘轮上限（只减不增）
4. arch_ai_to_routes：app/ai/** 禁止反向依赖 routes（硬门禁 = 0）
5. arch_models_to_services：app/models/** 反向依赖 services 棘轮上限（当前 3，只减不增）
6. arch_template_static_version：模板禁止裸未定义 {{ STATIC_VERSION }} 与漏 ?v= 的本地业务 CSS/JS（硬门禁 = 0）
7. arch_sheet_bare_nav_timeout：单据翻单页禁止未托管的裸导航 setTimeout（硬门禁 = 0）
8. arch_sqlite_pragma_order：app/app.py 与 app/legacy_migrate.py 中 busy_timeout 必须先于 journal_mode=WAL（硬门禁 = 0）
9. arch_schema_upgrade_models：app/schema_upgrade.py 的 load_schema_models() 必须完整覆盖业务+AI 4 表+document_evidence 模型集合（硬门禁 = 0）
10. arch_python_size：app 下超过 1000 行的 Python 模块及超过 400 行的函数按路径和限定名独立限长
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
    TPL_DIR / "purchase_request_add.html",
    TPL_DIR / "subcontract.html",
    TPL_DIR / "purchase_order_add.html",
    TPL_DIR / "purchase_order_detail.html",
    TPL_DIR / "subcontract_detail.html",
    TPL_DIR / "subcontract_issue.html",
    TPL_DIR / "subcontract_receive.html",
    TPL_DIR / "after_sale_out_add.html",
    TPL_DIR / "after_sale_out_detail.html",
    TPL_DIR / "adjustment_add.html",
    APP_DIR / "static" / "js" / "pages" / "opening-stock.js",
    APP_DIR / "static" / "js" / "app.js",
    APP_DIR / "static" / "js" / "excel-import-export.js",
    APP_DIR / "static" / "js" / "pages" / "after-sale-out-list.js",
    APP_DIR / "static" / "js" / "pages" / "in-order-list.js",
    APP_DIR / "static" / "js" / "pages" / "out-order-list.js",
    TPL_DIR / "adjustment.html",
    TPL_DIR / "base.html",
    TPL_DIR / "check.html",
    TPL_DIR / "opening_stock_list.html",
    TPL_DIR / "purchase_order.html",
    TPL_DIR / "purchase_request.html",
    TPL_DIR / "requisition.html",
    TPL_DIR / "sales_order.html",
    TPL_DIR / "transfer.html",
]


def _module_imports(py: Path):
    """Resolve imports relative to app/, including function-local and package imports."""
    package = py.relative_to(ROOT).parent.parts
    tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, ()
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                prefix = package[:len(package) - node.level + 1]
                module = ".".join((*prefix, module)).rstrip(".")
            names = tuple(a.name for a in node.names)
            if module == "app" and package[:2] != ("app", "routes"):
                # Distinguish importing a package from importing application globals.
                for name in names:
                    if name in {"routes", "services", "models", "ai", "core"}:
                        yield node.lineno, "app." + name, ()
                    else:
                        yield node.lineno, module, (name,)
            else:
                yield node.lineno, module, names


def _check_dependency_direction() -> Tuple[List[str], List[str], List[str], List[str], List[str]]:
    svc_to_route: List[str] = []
    route_to_app: List[str] = []
    route_to_route_biz: List[str] = []
    ai_to_route: List[str] = []
    models_to_svc: List[str] = []
    forbidden = {
        ("services", "routes"): svc_to_route,
        ("ai", "routes"): ai_to_route,
        ("models", "services"): models_to_svc,
        ("routes", "app"): route_to_app,
        ("routes", "routes"): route_to_route_biz,
    }
    for layer in ("services", "routes", "ai", "models"):
        for py in sorted((APP_DIR / layer).rglob("*.py")):
            for line, module, names in _module_imports(py):
                target = module.removeprefix("app.").split(".", 1)[0]
                hits = forbidden.get((layer, target))
                if hits is None:
                    continue
                if hits is route_to_route_biz and names and all(n.startswith("register_") for n in names):
                    continue
                detail = f" ({','.join(names)})" if names else ""
                hits.append(f"{py.relative_to(ROOT)}:{line} -> {module}{detail}")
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
    bare_re = re.compile(r"(?<![.\w])(?:window\.)?setTimeout\s*\(")
    # Stop at this call's matching parenthesis, not at the next navigation on the page.
    tokens = re.compile(r"""//[^\n]*|/\*.*?\*/|(['"\x60])(?:\\.|(?!\1).)*\1|[()]""", re.S)
    navigation = re.compile(r"\blocation\s*(?:\.|=)|\breload\b|\.href\b")
    hits: List[str] = []
    for path in SHEET_MANAGED_FILES:
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        source = path.read_text(encoding="utf-8")
        for call in bare_re.finditer(source):
            depth = 1
            end = len(source)
            for token in tokens.finditer(source, call.end()):
                if token[0] == "(":
                    depth += 1
                elif token[0] == ")":
                    depth -= 1
                    if not depth:
                        end = token.start()
                        break
            body = source[call.end():end]
            if navigation.search(tokens.sub(" ", body)):
                line_no = source.count("\n", 0, call.start()) + 1
                hits.append(f"{rel}:{line_no}: {source[call.start():end].splitlines()[0][:100]}")
    return hits


def _function_body(tree, name):
    """Only a unique top-level implementation counts. Ignore a leading docstring."""
    matches = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.Import, ast.ImportFrom)):
            if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == name
                   or isinstance(n, ast.alias) and (n.asname or n.name) == name for n in ast.walk(node)):
                return []
    if len(matches) != 1 or matches[0].decorator_list:
        return []
    fn = matches[0]
    return fn.body[1:] if ast.get_docstring(fn) is not None else fn.body


def _sqlite_connect_order(body):
    # Check executable statements in the real try blocks, never comments, strings or nested definitions.
    if len(body) != 2 or ast.unparse(body[0]) != "cursor = dbapi_connection.cursor()":
        return False
    protected = body[1]
    if not isinstance(protected, ast.Try) or len(protected.body) != 4:
        return False
    timeout, wal, sync, foreign = protected.body
    return (
        ast.unparse(timeout) == "cursor.execute('PRAGMA busy_timeout=30000')"
        and isinstance(wal, ast.Try)
        and [ast.unparse(n) for n in wal.body] == ["cursor.execute('PRAGMA journal_mode=WAL')"]
        and ast.unparse(sync) == "cursor.execute('PRAGMA synchronous=NORMAL')"
        and ast.unparse(foreign) == "cursor.execute('PRAGMA foreign_keys=ON')"
        and [ast.unparse(n) for n in protected.finalbody] == ["cursor.close()"]
    )


def _sqlite_listener_bound(tree):
    body = _function_body(tree, "_register_sqlite_pragma_listener")
    # Both early returns are intentional: another dialect or an existing listener on this engine.
    listen = "sa_event.listens_for(target_engine, 'connect')(_set_sqlite_pragma)"
    prefix = [
        "global _SQLITE_PRAGMA_REGISTERED",
        "use_default_engine = engine is None",
        "target_engine = db.engine if use_default_engine else engine",
        "dialect_name = getattr(getattr(target_engine, 'dialect', None), 'name', None)",
        "if dialect_name != 'sqlite': return False",
        "from sqlalchemy import event as sa_event",
        "if (not use_default_engine or _SQLITE_PRAGMA_REGISTERED) and "
        "sa_event.contains(target_engine, 'connect', _set_sqlite_pragma): return True",
        listen,
    ]
    if [ast.unparse(n) for n in body[:len(prefix)]] != [ast.unparse(ast.parse(s)) for s in prefix]:
        return False
    if sum(isinstance(n, ast.Call) and ast.unparse(n.func) == "sa_event.listens_for"
           for stmt in body for n in ast.walk(stmt)) != 1:
        return False

    # Both entry paths must use the same function. A call hidden behind a dead condition is not a binding.
    fallback = _function_body(tree, "initialize_database")
    call = "_register_sqlite_pragma_listener()"
    if not fallback or ast.unparse(fallback[0]) != call:
        return False
    init = [n.lineno for n in tree.body if isinstance(n, ast.Expr) and ast.unparse(n) == "db.init_app(app)"]
    guard = ("getattr(getattr(db.engine, 'dialect', None), 'name', None) == 'sqlite' and "
             "getattr(getattr(db.engine, 'url', None), 'database', None) not in (None, '', ':memory:')")
    bindings = []
    for node in tree.body:
        if not isinstance(node, ast.With) or len(node.items) != 1 or len(node.body) != 2:
            continue
        if ast.unparse(node.items[0].context_expr) != "app.app_context()":
            continue
        foreign, dispatch = node.body
        if (ast.unparse(foreign) == "register_request_foreign_keys(db.engine)"
                and isinstance(dispatch, ast.If) and ast.unparse(dispatch.test) == guard
                and [ast.unparse(s) for s in dispatch.body] == [call] and not dispatch.orelse):
            bindings.append(node.lineno)
    return len(init) == len(bindings) == 1 and init[0] < bindings[0]


def _check_sqlite_pragma_order() -> List[str]:
    hits: List[str] = []
    tree = ast.parse((APP_DIR / "app.py").read_text(encoding="utf-8"))
    if not _sqlite_connect_order(_function_body(tree, "_set_sqlite_pragma")):
        hits.append("app/app.py:_set_sqlite_pragma: PRAGMA busy_timeout 必须先于 PRAGMA journal_mode=WAL，且须设置同步、外键并关闭游标")
    if not _sqlite_listener_bound(tree):
        hits.append("app/app.py: SQLite connect 监听器、引擎装配或 initialize_database 前置注册链缺失或顺序错误")

    leg_src = (APP_DIR / "legacy_migrate.py").read_text(encoding="utf-8")
    body = _function_body(ast.parse(leg_src), "auto_migrate_database")
    expected = ["cursor = conn.cursor()", "cursor.execute('PRAGMA busy_timeout=60000')",
                "cursor.execute('PRAGMA journal_mode=WAL')"]
    blocks = [n for n in body if isinstance(n, ast.Try)]
    statements = [ast.unparse(n) for n in blocks[0].body if isinstance(n, (ast.Assign, ast.Expr))] if blocks else []
    if (not any(statements[i:i + 3] == expected for i in range(len(statements)))
            or leg_src.find("PRAGMA busy_timeout=60000") > leg_src.find("PRAGMA journal_mode=WAL")):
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


def _check_python_size(limits: Dict[str, int]) -> List[str]:
    """Only historical definitions may exceed the default, up to their own recorded size."""
    failures = []

    def check(name, length, threshold):
        limit = limits.get(name, threshold)
        if length > limit:
            failures.append(f"{name} ({length} > {limit})")

    def visit(node, parent):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = parent + node.name
            if not isinstance(node, ast.ClassDef):
                check(name, node.end_lineno - node.lineno + 1, 400)
            parent = name + "."
        for child in ast.iter_child_nodes(node):
            if hasattr(child, "end_lineno") and child.end_lineno - child.lineno < 400:
                continue
            visit(child, parent)

    for path in sorted(APP_DIR.rglob("*.py")):
        source = path.read_text(encoding="utf-8-sig")
        lines = len(source.splitlines())
        if lines <= 400:
            continue
        key = path.relative_to(ROOT).as_posix()
        check(key, lines, 1000)
        visit(ast.parse(source, filename=key), key + ":")
    return failures


def run_all_checks() -> Dict[str, List[str]]:
    svc_to_route, route_to_app, route_to_route_biz, ai_to_route, models_to_svc = _check_dependency_direction()
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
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
        "arch_python_size": _check_python_size(baseline.get("python_size_limits", {})),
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
