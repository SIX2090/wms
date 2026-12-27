from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def require_test_runtime():
    sys.path.insert(0, str(ROOT))
    from scripts.verify_db_guard import require_isolated_test_runtime
    require_isolated_test_runtime()


def read_text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8", errors="ignore")


def function_body(source: str, name: str) -> str:
    m = re.search(rf"^([ \t]*)def\s+{re.escape(name)}\s*\([^)]*\):", source, re.M)
    if not m:
        return ""
    indent = len(m.group(1))
    # 边界取下一个同缩进或更浅缩进的 def（嵌套 def 不截断函数体）。
    rest = source[m.end() :]
    nm = re.search(rf"^[ \t]{{0,{indent}}}def\s+\w+\s*\(", rest, re.M)
    end = m.end() + nm.start() if nm else len(source)
    return source[m.start() : end]


def routes_source() -> str:
    """拼接 app/app.py 与 app/routes/*.py 的源码，供函数体/路由静态检索使用。

    路由拆分后，业务函数已从 app.py 迁移到 app/routes/ 各模块，
    静态检查需同时在两处查找，避免误报。
    """
    parts = [read_text("app/app.py")]
    for p in sorted((ROOT / "app" / "routes").glob("*.py")):
        parts.append(p.read_text(encoding="utf-8", errors="ignore"))
    return "\n".join(parts)


def app_function_body(name: str) -> str:
    """在 app.py 与 app/routes/*.py 中查找函数体，返回首个匹配。"""
    for src in (read_text("app/app.py"), routes_source()):
        body = function_body(src, name)
        if body:
            return body
    return ""


def check_numbering_complete_suffix(source: str) -> bool:
    """Verify the real suffix reader without importing WMS or using a database."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    try:
        tree = ast.parse(source)
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == '_numbering_existing_max')
        scope = {'re': re}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<numbering-gate>', 'exec'), scope)
        for base in ('IN2611', 'BOM2611'):
            query = MagicMock()
            column = MagicMock()
            query.with_entities.return_value.filter.return_value.all.return_value = [
                (base + suffix,) for suffix in ('9999', '10000', '0004', 'bad', '')]
            query.filter.return_value.with_for_update.return_value.first.return_value = object()
            model = SimpleNamespace(query=query, order_no=column)
            if scope['_numbering_existing_max'](model, 'order_no', base) != 10000:
                return False
        # The checked reader must still be used by the actual allocator.
        allocator = function_body(source, '_generate_order_no_locked')
        return '_numbering_existing_max(' in allocator and 'last_no[-4:]' not in source
    except (StopIteration, SyntaxError, NameError, TypeError, ValueError):
        return False


def check_post_forms_have_csrf() -> tuple[bool, str]:
    missing: list[str] = []
    for path in (ROOT / "app" / "templates").rglob("*.html"):
        if "_disabled_unused" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for match in re.finditer(r"<form\b[^>]*>", text, re.I):
            tag = match.group(0)
            if not re.search(r"method\s*=\s*[\"']?post", tag, re.I):
                continue
            end = text.find("</form>", match.end())
            body = text[match.end() : end if end != -1 else min(len(text), match.end() + 2000)]
            if "csrf_token" not in body:
                line = text.count("\n", 0, match.start()) + 1
                missing.append(f"{path.relative_to(ROOT)}:{line}")
    if missing:
        return False, "POST 表单缺 csrf_token: " + ", ".join(missing)
    return True, "POST 表单 CSRF 字段完整"


def check_add_stock_results_checked() -> tuple[bool, str]:
    source = read_text("app/app.py")
    lines = source.splitlines()
    missing: list[str] = []
    for index, line in enumerate(lines, start=1):
        if "add_stock(" not in line or line.lstrip().startswith("def add_stock"):
            continue
        prefix = line.split("add_stock(", 1)[0]
        previous = lines[index - 2].strip() if index >= 2 else ""
        checked = "=" in prefix or prefix.strip().startswith("return ")
        if not checked and not re.search(r"(ok|msg|err|success).*=", previous):
            missing.append(f"app/app.py:{index}")
    if missing:
        return False, "add_stock 返回值未检查: " + ", ".join(missing)
    return True, "所有 add_stock 调用均检查返回值"


def check_web_login_csrf() -> tuple[bool, str]:
    """LOGIN-CSRF-001: Web /login 必须校验 CSRF，原生 /api/login 可继续豁免。"""
    require_test_runtime()
    combined = routes_source()
    login_html = read_text("app/templates/login.html")

    web_login = re.search(
        r"@app\.route\('/login',\s*methods=\['GET',\s*'POST'\]\)(?P<body>.*?)\n[ \t]*def login\(",
        combined,
        re.S,
    )
    if not web_login:
        return False, "找不到 Web /login 路由"
    if "@csrf.exempt" in web_login.group("body"):
        return False, "Web /login 不得使用 @csrf.exempt"

    api_login = re.search(
        r"@app\.route\('/api/login',\s*methods=\['POST'\]\)(?P<body>.*?)\n[ \t]*def native_api_login\(",
        combined,
        re.S,
    )
    if not api_login or "@csrf.exempt" not in api_login.group("body"):
        return False, "原生 /api/login 必须保持 @csrf.exempt（SEC-NEW2-001）"

    if 'method="POST"' not in login_html or "csrf_token" not in login_html:
        return False, "login.html 登录表单必须包含 csrf_token"

    import os
    import sys

    app_dir = str(ROOT / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    os.environ.setdefault("FLASK_ENV", "testing")
    os.environ.setdefault("WMS_SKIP_DB_UPGRADE", "1")

    from werkzeug.security import generate_password_hash

    if __package__:
        from .verify_db_guard import load_synthetic_test_app
    else:
        from verify_db_guard import load_synthetic_test_app
    wms_app = load_synthetic_test_app()

    wms_app.app.config["WTF_CSRF_ENABLED"] = True
    wms_app.app.config["TESTING"] = False
    with wms_app.app.app_context():
        wms_app.db.create_all()
        username = "login_csrf_verify_user"
        user = wms_app.User.query.filter_by(username=username).first()
        if not user:
            user = wms_app.User(
                username=username,
                password_hash=generate_password_hash("Password123!"),
                role="warehouse",
                status="normal",
            )
            wms_app.db.session.add(user)
            wms_app.db.session.commit()

        if "routes.native_api.native_api_login" not in wms_app.csrf._exempt_views:
            return False, "运行时 routes.native_api.native_api_login 必须在 csrf._exempt_views"
        if "login" in wms_app.csrf._exempt_views:
            return False, "运行时 login 不应在 csrf._exempt_views"

        client = wms_app.app.test_client()
        resp = client.post(
            "/login",
            data={"username": username, "password": "Password123!"},
            follow_redirects=False,
        )
        location = resp.headers.get("Location") or ""
        # CSRF 校验失败的有效拒绝方式有两种（均不应登录成功）：
        # 1) 400 + JSON：JSON 客户端（API 调用）
        # 2) 302 重定向到 /login：HTML 表单走 handle_csrf_error 的智能跳转
        #    （fc22f9c2 修复 WMS-BUG-2026-07-30-003 后的预期行为，让浏览器拿到新 csrftoken）
        if resp.status_code in (302, 303) and "/login" not in location:
            return False, f"无 CSRF token 的 POST /login 不应重定向到非登录页（status={resp.status_code}）"
        if resp.status_code not in (400, 302, 303):
            return False, f"无 CSRF token 的 POST /login 应返回 400/302/303，实际 {resp.status_code}"
    return True, "Web /login 强制 CSRF；/api/login 保持豁免；无 token 登录被拒绝"


def check_field_settings_scroll() -> tuple[bool, str]:
    """BUG-2026-08-19-001: 字段设置弹窗字段多时必须出现滚动条，列表不能溢出弹窗。"""
    base = read_text("app/templates/base.html")
    if "filename='css/field-settings.css'" not in base or "filename='js/field-settings.js'" not in base:
        return False, "公共模板必须加载栏目设置样式和脚本"
    css = read_text("app/static/css/field-settings.css")
    app_js = read_text("app/static/js/field-settings.js")

    content = re.search(r"\.wms-field-settings__content\{([^}]*)\}", css)
    if not content or "grid-template-rows:minmax(0,1fr)" not in content.group(1):
        return False, "字段设置内容区必须用 minmax(0,1fr) 行约束，否则表格撑破弹窗"
    wrap = re.search(r"\.wms-field-settings__table-wrap\{([^}]*)\}", css)
    if not wrap or "overflow:auto" not in wrap.group(1) or "min-height:0" not in wrap.group(1):
        return False, "字段设置表格容器必须 overflow:auto + min-height:0 才能出现滚动条"
    if "display:contents" in app_js or "display:contents" in css:
        return False, "明细面板不得再用 display:contents（会绕过行约束导致无滚动条）"
    return True, "字段设置弹窗字段多时出现滚动条（BUG-2026-08-19-001 回归）"


def check_col_resize_sync() -> tuple[bool, str]:
    """BUG-2026-08-19-002: 列宽拖动必须与字段设置重排/隐藏同步，colgroup 按当前表头重建。"""
    app_js = read_text("app/static/js/app.js") + "\n" + read_text("app/static/js/table-enhancements.js")
    if "ensureColgroup" in app_js:
        return False, "旧的静态 colgroup 逻辑(ensureColgroup)仍存在，重排后 col 索引会错位"
    if "wms-field-column-hidden" not in app_js:
        return False, "applyWidths 必须跳过字段设置隐藏的列"
    if "new MutationObserver(function() { applyWidths(); })" not in app_js:
        return False, "表头重排/隐藏后必须经 MutationObserver 重建 colgroup"
    return True, "列宽拖动与字段设置重排/隐藏同步（BUG-2026-08-19-002 回归）"


def check_onclick_tojson_quotes() -> tuple[bool, str]:
    """BUG-2026-08-19-004: onclick 双引号属性内嵌 | tojson 会被其输出的双引号截断，
    渲染成 onclick="fn(1, "1")" → 点击 JS 语法错误、按钮无反应。
    含 tojson 的 onclick 必须用单引号做属性定界符（tojson 已把内容中的 ' 转义为 \\u0027）。"""
    offenders: list[str] = []
    for path in sorted(Path("app/templates").rglob("*.html")):
        content = path.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'onclick="[^"]*\|\s*tojson[^"]*"', content):
            offenders.append(f"{path}:{content.count(chr(10), 0, m.start()) + 1}")
    if offenders:
        return False, "onclick 双引号属性内含 | tojson（属性被截断，点击报 JS 语法错误）: " + ", ".join(offenders)
    return True, "onclick 属性与 tojson 引号安全（BUG-2026-08-19-004 回归）"


def check_mobile_archive_spec_wrap() -> tuple[bool, str]:
    """BUG-2026-08-28-005: 安卓原生 App 物料档案列表行规格 maxLines=1 被省略号截断
    （如 ZB-BVR-450/750V-1*25 只显示 ZB-BVR-450/7...），必须允许多行折行显示。"""
    path = "app/android-native-wms/app/src/main/java/com/factory/wms/ui/screens/MaterialArchiveScreens.kt"
    content = read_text(path)
    return check_mobile_archive_spec_wrap_source(content)


def check_mobile_archive_spec_wrap_source(content: str) -> tuple[bool, str]:
    """只检查列表行的规格 Text；明确允许自动折行且不得裁切。"""
    start = content.find("internal fun MaterialArchiveRow(")
    end = content.find("\n}\n", start) if start >= 0 else -1
    if start < 0 or end < 0:
        return False, "未找到完整的物料档案列表行"
    row = content[start:end]
    spec_start = row.find("Text(material.spec?")
    spec_end = row.find('\n            Text("单位：', spec_start) if spec_start >= 0 else -1
    if spec_start < 0 or spec_end < 0:
        return False, "物料档案列表行缺少独立规格字段"
    spec = row[spec_start:spec_end]
    if re.search(r"maxLines\s*=", spec) or not re.search(r"softWrap\s*=\s*true", spec):
        return False, "物料档案列表行规格未允许完整多行折行"
    if "TextOverflow.Ellipsis" in spec or "TextOverflow.Clip" in spec:
        return False, "物料档案列表行规格可能被截断"
    return True, "手机 App 物料档案规格允许多行且不截断（BUG-2026-08-28-005 回归）"


def _assembly_sources(source):
    """Follow named imports and invoked factories. An unmounted copy cannot pass the checks."""
    tree = ast.parse(source)
    sources = {}
    imports = set()
    stages = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            target = ast.unparse(node.value.func)
            if target.startswith('_assemble_'):
                if target in stages:
                    raise ValueError(f'Duplicate assembly: {target}')
                stages[target] = node
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.level:
            continue
        exposed = {a.name for a in node.names if not a.asname}
        imports.update((node.module, name) for name in exposed)
        if not node.module.startswith('assembly.'):
            continue
        module = node.module.split('.')[-1]
        body = read_text('app/assembly/' + module + '.py')
        parsed = ast.parse(body)
        for item in parsed.body:
            if isinstance(item, ast.ImportFrom) and not item.level:
                imports.update((item.module, a.name) for a in item.names
                               if not a.asname and a.name in exposed)
        for fn in parsed.body:
            if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith('_assemble_'):
                continue
            if fn.name not in exposed:
                raise ValueError(f'Unbound assembly: {fn.name}')
            binding = stages.pop(fn.name)
            actual = [ast.unparse(arg) for arg in binding.value.args[:-1]]
            if actual != [arg.arg for arg in fn.args.args[:-1]]:
                raise ValueError(f'Invalid dependencies: {fn.name}')
            if ast.unparse(binding.targets[0]) != ast.unparse(fn.body[-1].value):
                raise ValueError(f'Invalid exports: {fn.name}')
            deferred = binding.value.args[-1]
            record = deferred.body
            cls, = [c for c in parsed.body if isinstance(c, ast.ClassDef)
                    and c.name == ast.unparse(record.func) and c.name in exposed]
            fields = [ast.unparse(n.target) for n in cls.body if isinstance(n, ast.AnnAssign)]
            if fields != [ast.unparse(a) for a in record.args]:
                raise ValueError(f'Invalid late dependencies: {fn.name}')
            sources[module] = body
    if stages:
        raise ValueError(f'Unresolved assembly: {sorted(stages)}')
    return sources, imports



def main() -> int:
    require_test_runtime()
    app_py = read_text("app/app.py")
    settings_py = read_text("app/core/settings.py")
    message_extraction = read_text("app/ai/documents/message_extraction.py")
    opening_lines = read_text("app/services/opening_lines.py")
    job_routes = read_text("app/routes/ai_document_jobs.py")
    confirmation_payloads = read_text("app/ai/documents/confirmation_payloads.py")
    payload_functions = {n.name for n in ast.parse(confirmation_payloads).body if isinstance(n, ast.FunctionDef)}
    stages, entry_imports = _assembly_sources(app_py)
    payload_imports = {name for module, name in entry_imports if module == 'ai.documents.confirmation_payloads'}
    query_imports = {(node.module, alias.name) for node in ast.parse(stages['query_api']).body
                     if isinstance(node, ast.ImportFrom) and not node.level
                     for alias in node.names if not alias.asname}
    query_stage, = [n for n in ast.parse(stages['query_api']).body if isinstance(n, ast.FunctionDef)
                    and n.name == '_assemble_query']
    followup_tasks = read_text("app/ai/agents/followup_tasks.py")
    agent_routes = read_text("app/routes/ai_agent_tasks.py")
    confirmation_routes = read_text("app/routes/ai_document_confirmation.py")
    config_py = read_text("app/config.py")
    utils_py = read_text("app/utils.py")
    app_js = read_text("app/static/js/app.js")
    excel_table_js = read_text("app/static/js/excel-table.js")
    excel_import_js = read_text("app/static/js/excel-import-export.js")
    base_html = read_text("app/templates/base.html")
    # Follow the actual script reference after moving the assistant out of Jinja.
    if "filename='js/pages/ai-assistant.js'" in base_html:
        base_html += '\n' + read_text('app/static/js/pages/ai-assistant.js')

    checks: list[tuple[str, bool, str]] = []

    startup_files = read_text("app/startup_files.py")
    persist = function_body(startup_files, "_persist_secret")
    checks.append((
        "CONF-001",
        "from startup_files import StartupFiles" in app_py
        and "_startup_files = StartupFiles(app, env)" in app_py
        and "_startup_files.prepare(" in function_body(app_py, "_prepare_startup_files")
        and "self._persist_secret(app)" in function_body(startup_files, "prepare")
        and "self.env == 'production' and not _persisted_ok" in persist
        and "SECRET_KEY is required in production" in persist
        and "not _env_flag('WMS_ALLOW_AUTO_SECRET_KEY')" in persist
        and "raise RuntimeError" in persist,
        "生产环境必须强制配置 SECRET_KEY，除非显式 WMS_ALLOW_AUTO_SECRET_KEY",
    ))

    deduct_body = function_body(read_text("app/services/stock_deduction.py"), "deduct_stock")
    checks.append((
        "BUG-002",
        "deduct_stock_atomic" in deduct_body
        and "deduct_stock = _bind_deduction(lambda *a, **kw: deduct_stock_atomic(*a, **kw))" in app_py
        and not re.search(r"material\.stock\s*=\s*material\.stock\s*-", deduct_body),
        "deduct_stock() 应委托原子扣减，不能读改写扣库存",
    ))

    add_body = function_body(read_text("app/services/stock_primitives.py"), "add_stock")
    checks.append((
        "STOCK-ADD",
        "sa_update(Material)" in add_body and "Material.stock + qty" in add_body,
        "add_stock() 应使用数据库原子增量更新",
    ))

    opening_body = function_body(opening_lines, "_apply_opening_stock_balance")
    checks.append((
        "BUG-006",
        "sa_update(Material)" in opening_body and "Material.stock + quantity_delta" in opening_body,
        "期初库存调整应使用原子增量更新",
    ))

    checks.append((
        "VULN-001",
        "sanitize_print_html" in utils_py
        and "净化失败" in utils_py
        and "<div" in utils_py
        and "打印模板内容净化失败" in function_body(utils_py, "sanitize_print_html"),
        "打印 HTML 净化失败不能返回空白",
    ))

    table_enh_js = read_text("app/static/js/table-enhancements.js")
    detail_table_js = app_js + "\n" + table_enh_js
    checks.append((
        "BUG-009",
        "_columnPanelClickHandler" in detail_table_js and "removeEventListener('click'" in detail_table_js,
        "setupDetailTable() 重新绑定 document click 前应移除旧 handler",
    ))

    checks.append((
        "BUG-010",
        "_excelTableHandlers" in excel_table_js and "cloneNode(true)" not in excel_table_js,
        "ExcelTable 不应通过 cloneNode 清事件，需显式移除旧监听器",
    ))

    checks.append((
        "BUG-011",
        "getElementById('excelImportModal')" in excel_import_js and "return;" in excel_import_js,
        "导入模态框重复创建前应复用已有 DOM",
    ))

    checks.append((
        "BUG-012",
        "exportColumns" in excel_import_js and "column.index" in excel_import_js,
        "导出应按导出列索引映射，避免隐藏列导致错位",
    ))

    checks.append((
        "CONF-002",
        "SQLALCHEMY_ECHO" in config_py and "'false'" in config_py and "os.environ.get('SQLALCHEMY_ECHO'" in config_py,
        "开发配置 SQL_ECHO 默认应关闭，仅由环境变量启用",
    ))

    legacy_migrate_py = read_text("app/legacy_migrate.py")
    checks.append((
        "CONF-004",
        "journal_mode=WAL" in app_py
        and "busy_timeout" in app_py
        and "foreign_keys=ON" in app_py
        and "BEGIN EXCLUSIVE" in (app_py + "\n" + legacy_migrate_py),
        "SQLite 应启用 WAL、busy_timeout、外键约束并串行执行启动迁移",
    ))

    purchase_status_body = function_body(
        read_text("app/services/purchase_fulfillment.py"), "update_purchase_order_status")
    checks.append((
        "BUG-NEW-004",
        "from services.purchase_fulfillment import update_purchase_order_status" in stages["template_api"]
        and "InOrder.status == 'completed'" in purchase_status_body
        and "completed_by_item.get(item.id, 0)" in purchase_status_body
        and "received_qty += item.received_quantity" not in purchase_status_body,
        "采购订单状态必须按已完成入库数量计算，不能把草稿占用量当作已收货量",
    ))

    migration_body = function_body(legacy_migrate_py, "auto_migrate_database")
    checks.append((
        "BUG-NEW-016",
        "BEGIN EXCLUSIVE" in migration_body
        and "timeout=60" in migration_body
        and "raise" in migration_body,
        "多进程启动迁移必须串行等待，且迁移失败时停止启动",
    ))

    delete_in_order_body = app_function_body("delete_in_order")
    checks.append((
        "BUG-NEW-001",
        "order.status != 'pending'" in delete_in_order_body
        and "请先反提交回到草稿后再删除" in delete_in_order_body
        and "('pending', 'completed')" not in delete_in_order_body
        and "transaction_type='delete_in'" not in delete_in_order_body,
        "已完成入库单必须先反提交，后端只允许物理删除草稿",
    ))

    native_inbound_body = app_function_body("native_api_inbound")
    checks.append((
        "BUG-NEW-003",
        "def purchase_in_order_requires_order():\n    # Permanent business rule" in settings_py
        and "return False" in function_body(settings_py, "purchase_in_order_requires_order"),
        "采购入库允许不关联采购订单手工录入",
    ))
    # P2-3 批 5 收敛：库存写入改经唯一入口 apply_stock_delta，原「必须成对调
    # add_stock + update_location_inventory」的字面断言随之更新为「必须经入口
    # 且检查返回值」——意图（不得忽略库存写入错误）不变，断言对象随收敛演进。
    checks.append((
        "BUG-NEW2-001",
        ("ok, msg = apply_stock_delta" in native_inbound_body
         or "ok, msg = add_stock" in native_inbound_body)
        and ("apply_stock_delta(" in native_inbound_body
             or "loc_ok, loc_msg = update_location_inventory" in native_inbound_body)
        and "return api_json_error" in native_inbound_body,
        "Android 入库必须检查库存写入（含库位账）返回值",
    ))
    ok, message = check_add_stock_results_checked()
    checks.append(("BUG-NEW3-001", ok, message))

    ok, message = check_web_login_csrf()
    checks.append(("LOGIN-CSRF-001", ok, message))

    ok, message = check_field_settings_scroll()
    checks.append(("BUG-2026-08-19-001", ok, message))

    ok, message = check_col_resize_sync()
    checks.append(("BUG-2026-08-19-002", ok, message))

    ok, message = check_onclick_tojson_quotes()
    checks.append(("BUG-2026-08-19-004", ok, message))

    ok, message = check_mobile_archive_spec_wrap()
    checks.append(("BUG-2026-08-28-005", ok, message))

    mobile_scan_body = app_function_body("mobile_scan_submit")
    # P2-3 批 5 收敛：同 BUG-NEW2-001，断言更新为「经入口 + 检查返回值」。
    checks.append((
        "BUG-NEW2-006",
        ("ok, error_msg = apply_stock_delta" in mobile_scan_body
         or "ok, error_msg = add_stock" in mobile_scan_body)
        and ("apply_stock_delta(" in mobile_scan_body
             or "库位库存更新失败" in mobile_scan_body),
        "手机扫码入库必须检查库存写入（含库位账）返回值",
    ))

    opening_add_body = app_function_body("add_opening_stock")
    opening_edit_body = app_function_body("edit_opening_stock")
    opening_batch_body = app_function_body("batch_save_opening_stock")
    checks.append((
        "BUG-NEW2-003",
        ".with_for_update().first()" in opening_add_body
        and ".with_for_update().first()" in opening_edit_body
        and ".with_for_update().first()" in opening_batch_body
        and "Material.stock + quantity_delta" in function_body(opening_lines, "_apply_opening_stock_balance"),
        "期初库存调整应锁定读取记录并使用原子增量更新库存",
    ))

    complete_check_body = app_function_body("complete_check")
    stocktake_body = app_function_body("native_api_stocktake")
    checks.append((
        "BUG-NEW2-004",
        "_create_adjustment_drafts_from_check(check)" in complete_check_body
        and "check_in" not in complete_check_body
        and "check_out" not in complete_check_body
        # INV-BATCH-001-E / BUG-2026-09-04-005：移动盘点强制选单挂批次后，
        # 差异统一由 PC 盘点单 complete 生成草稿；/api/stocktake 不再直接
        # 改库存、也不再独立调用 _create_adjustment_drafts_from_check_scan。
        and "_apply_scan_to_batch(" in stocktake_body
        and "_create_adjustment_drafts_from_check_scan(" not in stocktake_body
        and "add_stock(" not in stocktake_body
        and "请选择进行中的盘点单" in stocktake_body,
        "移动盘点必须选择进行中的盘点单挂批次（盘点完成统一生成库存调整草稿），不能直接改库存",
    ))

    convert_body = app_function_body("convert_in_order_to_out_order")
    checks.append((
        "BUG-NEW-013",
        "in_order.business_type != '产品入库'" in convert_body,
        "入库单转领料单必须限制为产品入库，禁止采购入库转换",
    ))

    checks.append((
        "BUG-NEW-005",
        "os.environ.get('WMS_BOOTSTRAP_PASSWORD') or 'admin'" in read_text("app/services/admin_bootstrap.py")
        and "reset_admin_password.py" not in read_text("install.bat")
        and "admin123" not in read_text("install.bat")
        and "admin123" not in read_text("README.md")
        and "系统不会生成随机密码" in read_text("app/说明.txt"),
        "默认管理员密码必须遵循 WMS_BOOTSTRAP_PASSWORD/admin 首次创建规则，安装不得重置已有密码",
    ))

    checks.append((
        "BUG-NEW-008",
        "OK1949-2024" not in app_py and "山清酒里" not in app_py,
        "微信分享默认配置不能硬编码私人姓名或微信号",
    ))

    checks.append((
        "BUG-NEW-009",
        "excelRequiredColumns" in excel_import_js and "必填列：${this.getRequiredColumns()}" not in excel_import_js,
        "Excel 导入组件列名应使用 textContent 写入，不能拼入 HTML",
    ))

    model_extraction = read_text('app/ai/documents/model_extraction.py')
    document_inputs = read_text('app/ai/documents/assistant_inputs.py')
    capabilities = read_text('app/ai/capabilities.py')
    confirmation_session = read_text('app/ai/documents/confirmation_session.py')
    checks.append((
        "AI-WECHAT-001",
        "from ai.documents.message_extraction import" in stages["recognition_api"]
        and "_ai_is_wechat_delivery_notice" in function_body(message_extraction, "_ai_try_wechat_document_from_vision_json")
        and "_ai_try_wechat_document_from_vision_json" in function_body(model_extraction, "_ai_call_llm_document_vision_extract")
        and "明天发鑫达 6204轴承 100套，M8螺母 500个" in function_body(message_extraction, "_ai_is_wechat_delivery_notice")
        and "from ai.documents.model_extraction import _bind_document_models" in stages["recognition_api"]
        and "_ai_call_llm_document_extract, _ai_call_llm_document_vision_extract = _bind_document_models(" in stages["recognition_api"]
        and "明天发鑫达 6204轴承 100套，M8螺母 500个" in model_extraction
        and "classify it as in_order" in model_extraction
        and "source_text" in function_body(model_extraction, "_ai_call_llm_document_vision_extract")
        and "ocr_text" in function_body(model_extraction, "_ai_call_llm_document_vision_extract"),
        "微信出货通知截图/文本必须按供应商送货生成入库草稿",
    ))

    checks.append((
        "BUG-NEW-015",
        check_numbering_complete_suffix(read_text("app/services/order_numbering.py")),
        "单号生成不能固定截取末尾 4 位序列",
    ))

    batch_complete_out_body = app_function_body("batch_complete_out_order")
    checks.append((
        "BUG-NEW-014",
        "db.session.commit()" in batch_complete_out_body
        and batch_complete_out_body.find("db.session.commit()") < batch_complete_out_body.find("completed += 1")
        and "操作失败：" not in batch_complete_out_body,
        "批量完成出库单应按单据独立提交，失败只回滚当前单",
    ))

    add_user_body = app_function_body("add_user")
    reset_body = app_function_body("reset_user_password")
    checks.append((
        "VULN-004",
        "validate_password_strength(password)" in add_user_body
        and "validate_password_strength(new_password)" in reset_body,
        "新增用户和重置密码必须复用 validate_password_strength()",
    ))

    purchase_prompts = read_text('app/ai/documents/purchase_prompts.py')
    admin_answers = read_text('app/ai/analysis/admin_answers.py')
    checks.append((
        'AI-AUTH-001',
        'AI_CAPABILITY_ROLES' in app_py
        and 'from ai.read_answers import can_query as _ai_capability_allowed' in admin_answers
        and "from assembly.assistant import bind_assistant" in stages["entry_catalog"]
        and "bind_assistant(\n        app," in stages["route_setup"]
        and "ai_can_query=lambda capability: current()._ai_capability_allowed(capability)" in stages["route_setup"]
        and "app.extensions['wms_ai_can_query'] = ai_can_query" in read_text("app/assembly/assistant.py")
        and '_ai_draft_execution_allowed(\'out_order_draft\'' in function_body(read_text('app/ai/documents/receipt_issue_drafts.py'), '_ai_create_out_order_draft')
        and '_ai_draft_execution_allowed(\'in_order_draft\'' in function_body(read_text('app/ai/documents/receipt_issue_drafts.py'), '_ai_create_in_order_draft')
        and '_ai_capability_allowed(\'purchase_request_draft\')' in function_body(purchase_prompts, '_ai_create_purchase_request_draft_response')
        and ('ai.documents.purchase_prompts', '_ai_create_purchase_request_draft_response') in entry_imports
        and "current_app.extensions['wms_extracted_draft'](" in function_body(purchase_prompts, '_ai_create_purchase_request_draft_response')
        and "from assembly.assistant import bind_replenishment" in stages["query_api"]
        and "bind_replenishment(\n        app,\n        create_draft=_ai_create_draft_from_extracted," in stages["query_api"]
        and "app.extensions['wms_extracted_draft'] = create_draft" in read_text("app/assembly/assistant.py")
        and '_ai_capability_allowed(\'purchase_receive_draft\')' in function_body(document_inputs, '_ai_purchase_order_receive_response')
        and '_ai_capability_allowed(\'admin_insights\')' in function_body(admin_answers, '_ai_user_permission_response')
        and '_ai_capability_allowed(\'admin_insights\')' in function_body(admin_answers, '_ai_operation_audit_response')
        and '_ai_capability_allowed(capability)' in function_body(read_text('app/ai/documents/extracted_draft.py'), '_ai_create_draft_from_extracted')
        and '_ai_capability_allowed(capability)' in function_body(capabilities, '_ai_document_confirm_allowed'),
        'AI 草稿、敏感分析和文档确认必须通过统一能力权限矩阵校验',
    ))

    permission_matrix = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_permission_matrix.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if permission_matrix.stdout:
        print(permission_matrix.stdout.rstrip())
    if permission_matrix.stderr:
        print(permission_matrix.stderr.rstrip())
    checks.append((
        'AI-AUTH-002',
        permission_matrix.returncode == 0,
        'AI permission matrix must have automated role coverage and deny undeclared capabilities',
    ))

    # AI-VOICE-OUT-F01：语音建单是按能力键注册的 AI 草稿能力，端点必须真的走能力校验。
    # 这里只做"接线存在性"静态断言；"灰度 off 必须 403 / 三张治理表登记齐"由
    # tests/verify_mobile_voice_out_api.py 的 T13/T14 动态覆盖。
    # 关键：本端点走 @api_role_required 的 Bearer Token 通道，该通道不写 current_user，
    # 所以**绝对不能**调 _ai_capability_allowed()（会 100% 误拒），必须用已解析的 user
    # 走 is_ai_capability_allowed_for_role + evaluate_rollout_access。
    native_api_py = read_text('app/routes/native_api.py')
    voice_out_body = function_body(native_api_py, 'native_api_voice_out_draft')
    _ai_policies_py = read_text('app/ai/policies.py')
    _ai_registry_py = read_text('app/ai/tools/registry.py')
    checks.append((
        'AI-VOICE-OUT-F01',
        "'voice_out_draft'" in _ai_policies_py
        and 'is_ai_capability_allowed_for_role(' in voice_out_body
        and 'evaluate_rollout_access(' in voice_out_body
        and "'voice_out_draft'" in voice_out_body
        and '_ai_capability_allowed(' not in voice_out_body
        and 'VOICE_OUT_DRAFT_SCHEMA' in _ai_registry_py
        and "'voice_out_draft': _tool(" in _ai_registry_py
        and "status='pending'" in voice_out_body,
        '语音建单端点必须走能力矩阵（Bearer 通道下不得用 _ai_capability_allowed）且只建 pending 草稿',
    ))

    # AI-LLM-GATE-002：所有内部调 _ai_call_llm_chat 的 JSON 端点必须走能力门禁。
    # 根因：BUG-2026-08-16-013 扫描不全，5 个 LLM 计费端点仅 @login_required，
    # viewer/user 可刷计费且灰度开关无效。此处静态断言每个端点函数体内
    # 必须出现 _ai_capability_allowed( 调用（会话通道专用；Bearer 通道见 AI-VOICE-OUT-F01）。
    _llm_gated_endpoints = {
        'api_supplier_evaluation': 'supplier_evaluation',
        'ai_replenishment_suggestions': 'replenishment_planning',
        'ai_inventory_health': 'inventory_health',
        'api_recommend_location': 'location_recommendation',
        'api_demand_forecast': 'demand_forecast',
    }
    _routes_src = routes_source()
    for _fn, _cap in _llm_gated_endpoints.items():
        _body = function_body(_routes_src, _fn)
        checks.append((
            'AI-LLM-GATE-002',
            bool(_body) and f"_ai_capability_allowed('{_cap}')" in _body,
            f'LLM 计费端点 {_fn} 必须走能力门禁 _ai_capability_allowed({_cap})',
        ))

    # AI-MOB-MEDIA-FIX-20261114-001: session/Bearer media share actual-actor gates.
    for _fn, _cap in {
        'mobile_recognize_material': 'material_recognition',
        'mobile_asr': 'audio_transcription',
        'ai_document_job_retry': 'document_retry',
        'api_document_ocr': 'document_recognition',
        'api_document_ocr_excel': 'document_recognition',
    }.items():
        _body = function_body(_routes_src, _fn)
        checks.append((
            'AI-LLM-GATE-002',
            bool(_body) and f"_media_access_error('{_cap}')" in _body,
            f'媒体端点 {_fn} 必须使用实际主体的能力/总开关/灰度门禁',
        ))

    # AI-DEDUP-REPLENISH-001：补货报告唯一实现在 _ai_smart_replenishment_report，
    # _ai_replenishment_report 只允许是委托适配层，防止同逻辑两处实现再次发散。
    # 只认入口实际调用并返回旧名称的 _assemble_query。
    adapters = [fn for fn in query_stage.body
                if isinstance(fn, ast.FunctionDef) and fn.name == '_ai_replenishment_report']
    _legacy_body = ast.get_source_segment(stages["query_api"], adapters[0]) if len(adapters) == 1 else ''
    checks.append((
        'AI-DEDUP-REPLENISH-001',
        bool(_legacy_body)
        and ('ai.analysis.replenishment_answers', '_ai_smart_replenishment_report') in entry_imports
        and '_ai_smart_replenishment_report(' in _legacy_body
        and 'Material.query' not in _legacy_body
        and len(_legacy_body.splitlines()) < 30,
        '_ai_replenishment_report 必须是薄适配层（委托 smart 实现，禁止复制业务逻辑）',
    ))

    tool_registry = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_tool_registry.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if tool_registry.stdout:
        print(tool_registry.stdout.rstrip())
    if tool_registry.stderr:
        print(tool_registry.stderr.rstrip())
    checks.append((
        'AI-TOOL-REGISTRY-001',
        tool_registry.returncode == 0,
        'AI tool registry metadata and role-filtered listings must match policy capabilities',
    ))

    platform_foundations = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_platform_foundations.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if platform_foundations.stdout:
        print(platform_foundations.stdout.rstrip())
    if platform_foundations.stderr:
        print(platform_foundations.stderr.rstrip())
    checks.append((
        'AI-PLATFORM-FOUNDATIONS-001',
        platform_foundations.returncode == 0,
        'AI platform schemas, prompts, provider config, and tool input validation must stay stable',
    ))

    tools_endpoint = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_tools_endpoint.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if tools_endpoint.stdout:
        print(tools_endpoint.stdout.rstrip())
    if tools_endpoint.stderr:
        print(tools_endpoint.stderr.rstrip())
    checks.append((
        'AI-TOOLS-ENDPOINT-001',
        tools_endpoint.returncode == 0,
        'AI tools endpoint must require login and return role-filtered tool metadata',
    ))

    ai_routes_py = read_text('app/ai/routes.py')
    ai_handlers_py = read_text('app/ai/handlers.py')
    ai_legacy_py = read_text('app/ai/legacy.py')
    checks.append((
        'AI-ROUTES-BLUEPRINT-001',
        "from assembly.blueprints import ModelCalls, mount_blueprints" in stages["entry_catalog"]
        and "mount_blueprints(\n        app," in stages["route_setup"]
        and "from ai.routes import ai_bp" in read_text("app/assembly/blueprints.py")
        and "app.register_blueprint(ai_bp)" in read_text("app/assembly/blueprints.py")
        and "ai_bp = Blueprint('ai', __name__, url_prefix='/api/ai')" in ai_routes_py
        and "from ai.handlers import handle_chat_stream, handle_draft_check, handle_warehouse_assistant" in ai_routes_py
        and "from app import _ai_" not in ai_routes_py
        and "@ai_bp.get('/tools')" in ai_routes_py
        and "@ai_bp.post('/chat/clear')" in ai_routes_py
        and "@ai_bp.post('/draft_check')" in ai_routes_py
        and "@ai_bp.post('/warehouse_assistant')" in ai_routes_py
        and "@ai_bp.post('/chat/stream')" in ai_routes_py
        and "def api_ai_tools" not in app_py
        and "def api_ai_chat_clear" not in app_py
        and "def api_ai_draft_check" not in app_py
        and "def api_ai_warehouse_assistant" not in app_py
        and "def api_ai_chat_stream" not in app_py
        and "@app.route('/api/ai/tools'" not in app_py
        and "@app.route('/api/ai/chat/clear'" not in app_py
        and "@app.route('/api/ai/draft_check'" not in app_py
        and "@app.route('/api/ai/warehouse_assistant'" not in app_py
        and "@app.route('/api/ai/chat/stream'" not in app_py,
        'AI API endpoints must live on the ai Blueprint instead of the monolithic app route table',
    ))

    platform_boundaries = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_platform_boundaries.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if platform_boundaries.stdout:
        print(platform_boundaries.stdout.rstrip())
    if platform_boundaries.stderr:
        print(platform_boundaries.stderr.rstrip())
    checks.append((
        'AI-PLATFORM-BOUNDARIES-001',
        platform_boundaries.returncode == 0,
        'AI Blueprint routes, handler proxies, and idempotency boundaries must stay separated',
    ))

    ai_handlers = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_handlers.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if ai_handlers.stdout:
        print(ai_handlers.stdout.rstrip())
    if ai_handlers.stderr:
        print(ai_handlers.stderr.rstrip())
    checks.append((
        'AI-HANDLERS-001',
        ai_handlers.returncode == 0,
        'AI route handlers must delegate through the centralized legacy bridge',
    ))

    ai_streaming = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_streaming.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if ai_streaming.stdout:
        print(ai_streaming.stdout.rstrip())
    if ai_streaming.stderr:
        print(ai_streaming.stderr.rstrip())
    checks.append((
        'AI-STREAMING-001',
        ai_streaming.returncode == 0,
        'AI SSE event formatting and streamed response ordering must stay stable',
    ))

    history_endpoint = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_history.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if history_endpoint.stdout:
        print(history_endpoint.stdout.rstrip())
    if history_endpoint.stderr:
        print(history_endpoint.stderr.rstrip())
    checks.append((
        'AI-CHAT-HISTORY-001',
        history_endpoint.returncode == 0,
        'AI chat clear endpoint must require login and clear only the current user history',
    ))

    draft_check_endpoint = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_draft_check_endpoint.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if draft_check_endpoint.stdout:
        print(draft_check_endpoint.stdout.rstrip())
    if draft_check_endpoint.stderr:
        print(draft_check_endpoint.stderr.rstrip())
    checks.append((
        'AI-DRAFT-CHECK-ENDPOINT-001',
        draft_check_endpoint.returncode == 0,
        'AI draft check endpoint must require login and delegate through the ai Blueprint',
    ))

    warehouse_assistant_endpoint = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_warehouse_assistant_endpoint.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if warehouse_assistant_endpoint.stdout:
        print(warehouse_assistant_endpoint.stdout.rstrip())
    if warehouse_assistant_endpoint.stderr:
        print(warehouse_assistant_endpoint.stderr.rstrip())
    checks.append((
        'AI-WAREHOUSE-ASSISTANT-ENDPOINT-001',
        warehouse_assistant_endpoint.returncode == 0,
        'AI warehouse assistant endpoint must live on the ai Blueprint and keep request_id idempotency',
    ))

    chat_stream_endpoint = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_chat_stream_endpoint.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if chat_stream_endpoint.stdout:
        print(chat_stream_endpoint.stdout.rstrip())
    if chat_stream_endpoint.stderr:
        print(chat_stream_endpoint.stderr.rstrip())
    checks.append((
        'AI-CHAT-STREAM-ENDPOINT-001',
        chat_stream_endpoint.returncode == 0,
        'AI chat stream endpoint must live on the ai Blueprint and keep request_id idempotency',
    ))

    document_jobs = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_document_jobs.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if document_jobs.stdout:
        print(document_jobs.stdout.rstrip())
    if document_jobs.stderr:
        print(document_jobs.stderr.rstrip())
    checks.append((
        'AI-DOCUMENT-JOBS-001',
        document_jobs.returncode == 0,
        'AI document recognition jobs must persist status, items, confirmation links, and draft results',
    ))

    document_evaluation = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_document_evaluation.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if document_evaluation.stdout:
        print(document_evaluation.stdout.rstrip())
    if document_evaluation.stderr:
        print(document_evaluation.stderr.rstrip())
    checks.append((
        'AI-DOCUMENT-EVALUATION-001',
        document_evaluation.returncode == 0,
        'AI document golden-sample evaluation metrics must be deterministic',
    ))

    ai_agents = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_agents.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if ai_agents.stdout:
        print(ai_agents.stdout.rstrip())
    if ai_agents.stderr:
        print(ai_agents.stderr.rstrip())
    checks.append((
        'AI-AGENTS-001',
        ai_agents.returncode == 0,
        'AI controlled agents must create auditable tasks and steps',
    ))

    ai_stage4 = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_stage4_knowledge.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if ai_stage4.stdout:
        print(ai_stage4.stdout.rstrip())
    if ai_stage4.stderr:
        print(ai_stage4.stderr.rstrip())
    checks.append((
        'AI-STAGE4-KNOWLEDGE-001',
        ai_stage4.returncode == 0,
        'AI knowledge grounding, source annotations, and master-data scoring must stay stable',
    ))

    ai_stage5 = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_stage5_ops.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if ai_stage5.stdout:
        print(ai_stage5.stdout.rstrip())
    if ai_stage5.stderr:
        print(ai_stage5.stderr.rstrip())
    checks.append((
        'AI-STAGE5-OPS-001',
        ai_stage5.returncode == 0,
        'AI production flags, degradation, metrics dashboard, and rollout controls must stay stable',
    ))

    if sys.platform == "win32":
        # The Windows proof is bound to this PID. Run the real script here so
        # its own pre-import guard can recheck the same attested process.
        import runpy
        from unittest.mock import patch
        with patch.dict(os.environ), patch.object(sys, "path", sys.path.copy()):
            stage6 = runpy.run_path(str(ROOT / 'scripts' / 'verify_ai_stage6_prelaunch.py'))
            config = stage6["wms_app"].app.config
            with patch.dict(config):
                stage6_code = stage6["main"]()
    else:
        ai_stage6 = subprocess.run(
            [sys.executable, str(ROOT / 'scripts' / 'verify_ai_stage6_prelaunch.py')],
            cwd=str(ROOT),
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
        )
        if ai_stage6.stdout:
            print(ai_stage6.stdout.rstrip())
        if ai_stage6.stderr:
            print(ai_stage6.stderr.rstrip())
        stage6_code = ai_stage6.returncode
    checks.append((
        'AI-STAGE6-PRELAUNCH-001',
        stage6_code == 0,
        'AI prelaunch checks, access control, rollback readiness, and regression guidance must stay stable',
    ))

    ai_stage7 = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_stage7_replenishment.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if ai_stage7.stdout:
        print(ai_stage7.stdout.rstrip())
    if ai_stage7.stderr:
        print(ai_stage7.stderr.rstrip())
    checks.append((
        'AI-STAGE7-REPLENISHMENT-001',
        ai_stage7.returncode == 0,
        'AI PC replenishment planning, risk calculation, permissions, and entrypoint must stay stable',
    ))

    warehouse_handler_body = function_body(
        read_text('app/ai/warehouse_assistant.py'), '_ai_handle_warehouse_assistant_request')
    action_source = read_text('app/ai/assistant_actions.py')
    candidates = function_body(action_source, 'candidates')
    stream_actions = function_body(action_source, 'stream_response')
    warehouse_tools = (
        'actions.candidates(augmented_message, context, stock_query=False)' in warehouse_handler_body
        and "self.dispatch('warehouse_insights', message, context)" in candidates
    )
    checks.append((
        'AI-WAREHOUSE-ROUTE-SHELL-001',
        "def api_ai_warehouse_assistant" not in app_py
        and "@ai_bp.post('/warehouse_assistant')" in ai_routes_py
        and "return handle_warehouse_assistant(payload)" in ai_routes_py
        and "def handle_warehouse_assistant(payload)" in ai_handlers_py
        and "return warehouse_assistant_request(payload or {})" in ai_handlers_py
        and "current_app.extensions['wms_assistant'].assistant(payload)" in ai_legacy_py
        and "assistant=lambda payload: current()._ai_handle_warehouse_assistant_request(payload)" in stages["route_setup"]
        and "_ai_normalize_image_attachments" in warehouse_handler_body
        and 'from ai.warehouse_assistant import _bind_warehouse_assistant' in stages["conversation_api"]
        and '_ai_handle_warehouse_assistant_request = _bind_warehouse_assistant(' in stages["conversation_api"]
        and warehouse_tools,
        'AI warehouse assistant route must be a Blueprint shell backed by the extracted handler',
    ))

    chat_stream_source = read_text('app/ai/chat_stream.py')
    chat_stream_handler_body = function_body(chat_stream_source, '_ai_handle_chat_stream_request')
    stream_tools = (
        'tools.stream_response(message, context, stock_query=True)' in chat_stream_handler_body
        and 'tools.stream_response(augmented_message, context, stock_query=False)' in chat_stream_handler_body
        and 'self.candidates(message, context, stock_query=stock_query)' in stream_actions
        and "self.dispatch('stock_query', message, context)" in candidates
        and "self.dispatch('warehouse_insights', message, context)" in candidates
    )
    stream_imports = {name for module, name in entry_imports if module == 'ai.streaming'}
    checks.append((
        'AI-CHAT-STREAM-ROUTE-SHELL-001',
        "def api_ai_chat_stream" not in app_py
        and "@ai_bp.post('/chat/stream')" in ai_routes_py
        and "return handle_chat_stream(payload)" in ai_routes_py
        and "def handle_chat_stream(payload)" in ai_handlers_py
        and "return chat_stream_request(payload or {})" in ai_handlers_py
        and "current_app.extensions['wms_assistant'].stream(payload)" in ai_legacy_py
        and "stream=lambda payload: current()._ai_handle_chat_stream_request(payload)" in stages["route_setup"]
        and {'sse_event', 'stream_response_payload', '_ai_stream_messages'} <= stream_imports
        and "_ai_stream_messages(base_prompt, question_turns, chat_message)" in chat_stream_handler_body
        and "yield from stream_response_payload(reply_text, body.get('cards'), body.get('actions'))" in chat_stream_handler_body
        and "yield from stream_response_payload(reply_text, cards, actions)" in chat_stream_handler_body
        and "yield f'data: {json.dumps({\"type\"" not in chat_stream_handler_body
        and "def generate()" in chat_stream_handler_body
        and "Response(stream_with_context(generate())" in chat_stream_handler_body
        and 'from ai.chat_stream import _bind_chat_stream' in stages["conversation_api"]
        and '_ai_handle_chat_stream_request = _bind_chat_stream(' in stages["conversation_api"]
        and stream_tools,
        'AI chat stream route must be a Blueprint shell backed by the extracted handler',
    ))

    orchestrator = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'verify_ai_orchestrator.py')],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
    )
    if orchestrator.stdout:
        print(orchestrator.stdout.rstrip())
    if orchestrator.stderr:
        print(orchestrator.stderr.rstrip())
    checks.append((
        'AI-ORCHESTRATOR-001',
        orchestrator.returncode == 0,
        'AI orchestrator must dispatch registered tools and reject handler mismatches',
    ))

    orchestrator_source = read_text('app/ai/orchestrator.py')
    dispatcher_factory = function_body(orchestrator_source, '_build_tool_dispatchers')
    tool_bindings = (
        dispatcher_factory if (
            ('ai.orchestrator', '_build_tool_dispatchers') in query_imports
            and 'AI_TOOL_DISPATCHERS = _build_tool_dispatchers(' in stages["query_api"]
            and 'stock_query_response=_ai_stock_query_response' in stages["query_api"]
            and 'flow_query_response=_ai_flow_query_response' in stages["query_api"]
        ) else ''
    )
    insights = read_text("app/ai/insights.py")
    warehouse_dispatch_body = function_body(insights, '_ai_warehouse_insights_response')
    checks.append((
        'AI-WAREHOUSE-DISPATCH-001',
        ('ai.insights', '_ai_warehouse_insights_response') in entry_imports
        and '_ai_agent_patrol_response' in warehouse_dispatch_body
        and '_ai_exception_workbench_response' in warehouse_dispatch_body
        and '_ai_inventory_discrepancy_response' in warehouse_dispatch_body
        and '_ai_exception_explain_response' in warehouse_dispatch_body
        and "'warehouse_insights': _ai_warehouse_insights_response" in tool_bindings,
        'AI warehouse insight fallbacks must dispatch through the unified warehouse_insights path',
    ))

    purchase_dispatch_body = function_body(insights, '_ai_purchase_insights_response')
    checks.append((
        'AI-PURCHASE-DISPATCH-001',
        ('ai.insights', '_ai_purchase_insights_response') in entry_imports
        and '_ai_supplier_profile_response' in purchase_dispatch_body
        and '_ai_supplier_followup_response' in purchase_dispatch_body
        and '_ai_purchase_workbench_response' in purchase_dispatch_body
        and "'purchase_insights': _ai_purchase_insights_response" in tool_bindings,
        'AI purchase insight fallbacks must dispatch through the unified purchase_insights path',
    ))

    master_data_dispatch_body = function_body(
        read_text('app/ai/analysis/master_data_answers.py'), '_ai_master_data_insights_response')
    checks.append((
        'AI-MASTER-DATA-DISPATCH-001',
        ('ai.analysis.master_data_answers', '_ai_master_data_insights_response') in entry_imports
        and '_ai_master_data_health_response' in master_data_dispatch_body
        and '_ai_master_data_fix_list_response' in master_data_dispatch_body
        and '_ai_master_data_import_response' in master_data_dispatch_body
        and "'master_data_insights': _ai_master_data_insights_response" in tool_bindings,
        'AI master-data insight fallbacks must dispatch through the unified master_data_insights path',
    ))

    admin_dispatch_body = function_body(insights, '_ai_admin_insights_response')
    checks.append((
        'AI-ADMIN-DISPATCH-001',
        ('ai.insights', '_ai_admin_insights_response') in entry_imports
        and '_ai_system_health_response' in admin_dispatch_body
        and '_ai_system_fix_list_response' in admin_dispatch_body
        and '_ai_user_permission_response' in admin_dispatch_body
        and '_ai_operation_audit_response' in admin_dispatch_body
        and "'admin_insights': _ai_admin_insights_response" in tool_bindings,
        'AI admin insight fallbacks must dispatch through the unified admin_insights path',
    ))

    dispatched_tools = re.findall(r"yield self\.dispatch\('([a-z_]+)', message, context\)", candidates)
    checks.append((
        'AI-TOOL-DISPATCH-001',
        'from ai.orchestrator import dispatch_registered_tool' in app_py
        and 'AI_TOOL_DISPATCHERS' in app_py
        and ('ai.orchestrator', '_bind_registered_tools') in query_imports
        and '_ai_dispatch_registered_tool = _bind_registered_tools(AI_TOOL_DISPATCHERS, app.logger)' in stages["query_api"]
        and 'def _ai_dispatch_registered_tool' in function_body(orchestrator_source, '_bind_registered_tools')
        and 'return dispatch_registered_tool(tool_name, message, context, dispatchers, logger)' in function_body(
            orchestrator_source, '_ai_dispatch_registered_tool')
        and "'warehouse_insights': _ai_warehouse_insights_response" in tool_bindings
        and "'purchase_insights': _ai_purchase_insights_response" in tool_bindings
        and "'master_data_insights': _ai_master_data_insights_response" in tool_bindings
        and "'admin_insights': _ai_admin_insights_response" in tool_bindings
        and ('ai.assistant_actions', 'AssistantActions') in entry_imports
        and 'dispatch=lambda *a: current()._ai_dispatch_registered_tool(*a)' in stages["conversation_api"]
        and warehouse_tools and stream_tools
        and dispatched_tools == [
            'stock_query', 'warehouse_insights', 'purchase_insights', 'master_data_insights', 'admin_insights'
        ],
        'AI insight fallbacks must execute registered tools through the registry dispatch layer',
    ))

    checks.append((
        'AI-ENCODING-001',
        '閲囪喘鍏ュ簱' not in app_py
        and '璇风‘璁ゆ搷浣' not in base_html
        and '纭畾缁х画' not in base_html
        and '鐢遍噰璐敵璇' not in app_py,
        'AI 采购入库业务类型和全局确认框不得包含已知乱码',
    ))

    ai_idempotency_py = read_text('app/ai/idempotency.py')
    ai_schemas_py = read_text('app/ai/schemas.py')
    ai_prompts_py = read_text('app/ai/prompts.py')
    ai_providers_py = read_text('app/ai/providers.py')
    ai_registry_py = read_text('app/ai/tools/registry.py')
    ai_orchestrator_py = read_text('app/ai/orchestrator.py')

    # ARCH-MODELS-01（2026-09-15）把 19 张 AI 表从 app/app.py 模型区迁到
    # app/models/ai.py（类定义逐字保留，app.py 侧改为 `from models.ai import (...)`）。
    # 该迁移与 A10「app.py 不得持续膨胀」同向，是**正确**的重构方向。
    # 但本脚本的 AI 相关断言长期只在 app_py 里找 `class Xxx(...)`，迁移后全部落空，
    # 导致 AI-DOCUMENT-JOB-MODELS-001 / AI-CONTROLLED-AGENTS-001 /
    # AI-IDEMPOTENCY-001 / AI-AUDIT-001 四项自 2026-09-15 起恒为 FAIL，
    # 把整条 WMS CI 拖成红灯（后续步骤因门禁顺序全部 skipped），
    # 使 CI 失去"看红绿判断新改动是否安全"的作用。
    #
    # 修法：模型类断言改为在「app.py + app/models/*.py」合并文本上查找。
    # 用合并文本而非直接改读 models 文件，是为了同时兼容两种形态——
    # 若将来某张表又迁回 app.py，断言依然成立，不会再次误报。
    # 注意：路由、helper、模板等非模型断言仍然只查 app_py（它们本就没迁走，
    # 保持原判据不变，避免放宽检查力度）。
    ai_models_src = app_py + "\n" + "\n".join(
        read_text(p) for p in (
            'app/models/ai.py',
            'app/models/core.py',
            'app/models/__init__.py',
        )
    )
    checks.append((
        'AI-FOUNDATION-MODULES-001',
        'def validate_json_schema_payload' in ai_schemas_py
        and 'CURRENT_PROMPT_VERSION' in ai_prompts_py
        and 'class OpenAICompatibleConfig' in ai_providers_py
        and 'def build_chat_payload' in ai_providers_py
        and 'def validate_ai_tool_input' in ai_registry_py
        and 'context = {} if context is None else context' in ai_orchestrator_py
        and 'validate_ai_tool_input(tool_name, context)' in ai_orchestrator_py
        and 'return handler(message, context)' in ai_orchestrator_py
        and ai_orchestrator_py.index('context = {} if context is None else context')
        < ai_orchestrator_py.index('validate_ai_tool_input(tool_name, context)')
        < ai_orchestrator_py.index('return handler(message, context)')
        and 'from ai.prompts import CURRENT_PROMPT_VERSION' in ai_idempotency_py
        and 'prompt_version=CURRENT_PROMPT_VERSION' in ai_idempotency_py,
        'AI platform foundation modules must provide schema validation, prompt versioning, provider config, and dispatch-time input validation',
    ))

    checks.append((
        'AI-DOCUMENT-JOB-MODELS-001',
        'class AIDocumentJob' in ai_models_src
        and 'class AIDocumentItem' in ai_models_src
        and 'class AIDocumentAttempt' in ai_models_src
        and 'class AIDocumentFeedback' in ai_models_src
        and "@app.route('/ai/document_jobs')" in job_routes
        and "@app.route('/ai/document_jobs/<int:id>')" in job_routes
        and "@app.route('/ai/document_jobs/<int:id>/confirm', methods=['POST'])" in job_routes
        and "@app.route('/ai/document_jobs/<int:id>/retry', methods=['POST'])" in job_routes
        and "@app.route('/ai/document_jobs/<int:id>/feedback', methods=['POST'])" in job_routes
        and "def _ai_record_document_job" in function_body(read_text("app/ai/documents/recognition_jobs.py"), "_ai_record_document_job")
        and "def _ai_record_document_attempt" in function_body(read_text("app/ai/documents/recognition_jobs.py"), "_ai_record_document_attempt")
        and ('ai.documents.field_confirmations', '_ai_update_document_job') in entry_imports
        and 'def _ai_update_document_job' in function_body(
            read_text('app/ai/documents/field_confirmations.py'), '_ai_update_document_job')
        and '_ai_update_document_job(' in function_body(confirmation_session, '_ai_mark_document_job_draft_created')
        and "def _ai_mark_document_job_draft_created" in confirmation_session
        and ('ai.documents.confirmation_session', '_ai_mark_document_job_draft_created') in entry_imports
        and "def _ai_document_job_confirmation_payload" in confirmation_payloads
        and {"_ai_document_job_confirmation_payload", "_ai_confirmation_payload", "_ai_context_purchase_order_id"}
        <= payload_functions & payload_imports
        and "mount_document_jobs(\n        app," in stages["oversight_api"]
        and "from assembly.documents import mount_document_jobs" in stages["oversight_api"]
        and "from ai.documents.confirmation_payloads import _ai_document_job_confirmation_payload"
        in read_text("app/assembly/documents.py")
        and "_ai_document_job_confirmation_payload=_ai_document_job_confirmation_payload"
        in read_text("app/assembly/documents.py")
        and "_ai_document_job_confirmation_payload(job)" in job_routes
        and "_ai_record_document_job(" in function_body(read_text('app/ai/documents/extracted_draft.py'), '_ai_create_draft_from_extracted')
        and "_ai_mark_document_job_draft_created(" in function_body(confirmation_routes, 'ai_document_confirm')
        and 'ai_document_jobs.html' in job_routes
        and 'ai_document_job_detail.html' in job_routes,
        'AI document recognition must be tracked in durable job/item/attempt/feedback records with list/detail visibility, retry, recovery, and draft result updates',
    ))

    ai_document_eval_py = read_text('app/ai/documents/evaluation.py')
    checks.append((
        'AI-DOCUMENT-EVALUATION-MODULE-001',
        'def evaluate_document_samples' in ai_document_eval_py
        and 'header_accuracy' in ai_document_eval_py
        and 'line_recall' in ai_document_eval_py
        and 'quantity_accuracy' in ai_document_eval_py
        and 'material_match_accuracy' in ai_document_eval_py
        and read_text('scripts/evaluate_ai_document_samples.py').find("samples' / 'ai_documents") > -1,
        'AI document intelligence must include a reusable golden-sample evaluation framework',
    ))

    checks.append((
        'AI-CONTROLLED-AGENTS-001',
        'class AIAgentTask' in ai_models_src
        and 'class AIAgentStep' in ai_models_src
        and 'def _ai_run_sales_followup_agent' in followup_tasks
        and ('ai.agents.followup_tasks', '_ai_run_sales_followup_agent') in entry_imports
        and 'def _ai_run_warehouse_patrol_agent' in followup_tasks
        and ('ai.agents.followup_tasks', '_ai_run_warehouse_patrol_agent') in entry_imports
        and 'def _ai_run_purchase_followup_agent' in followup_tasks
        and ('ai.agents.followup_tasks', '_ai_run_purchase_followup_agent') in entry_imports
        and "@app.route('/ai/agent_tasks')" in agent_routes
        and "@app.route('/ai/agent_tasks/<int:id>')" in agent_routes
        and "@app.route('/ai/agent_tasks/run/warehouse_patrol', methods=['POST'])" in agent_routes
        and "@app.route('/ai/agent_tasks/run/purchase_followup', methods=['POST'])" in agent_routes
        and 'ai_agent_tasks.html' in agent_routes
        and 'ai_agent_task_detail.html' in agent_routes
        and "risk_level='draft'" in function_body(followup_tasks, '_ai_run_purchase_followup_agent')
        and '.submit(' not in function_body(followup_tasks, '_ai_run_warehouse_patrol_agent').lower()
        and '.audit(' not in function_body(followup_tasks, '_ai_run_warehouse_patrol_agent').lower()
        and '.complete(' not in function_body(followup_tasks, '_ai_run_warehouse_patrol_agent').lower(),
        'AI Agent phase must persist auditable tasks/steps and keep high-risk workflow actions out of autonomous execution',
    ))

    checks.append((
        'AI-IDEMPOTENCY-001',
        'class AIRequestIdempotency' in ai_models_src
        and 'uix_ai_request_user_request' in ai_models_src
        and 'from ai.idempotency import configure_ai_idempotency_service' in app_py
        and '_ai_idempotency = configure_ai_idempotency_service(' in stages["assistant_api"]
        and '_ai_idempotent_request = _ai_idempotency.idempotent_request' in stages["assistant_api"]
        and 'class AIIdempotencyService' in ai_idempotency_py
        and 'def idempotent_request(self, view_function)' in ai_idempotency_py
        and 'hashlib.sha256' in ai_idempotency_py
        and 'IntegrityError' in ai_idempotency_py
        and 'stream_with_context(record_stream())' in ai_idempotency_py
        and '@ai_idempotent_request\ndef warehouse_assistant' in ai_routes_py
        and '@ai_idempotent_request\ndef chat_stream' in ai_routes_py
        and 'request_id: requestId' in base_html
        and 'createAIRequestId()' in base_html,
        'AI 普通响应和流式响应必须使用持久化 request_id 幂等保护',
    ))

    checks.append((
        'AI-AUDIT-001',
        'class AIRun' in ai_models_src
        and 'class AIToolCall' in ai_models_src
        and 'ai_run_id = db.Column' in ai_models_src
        and 'def finish_run(self, run_id: int, status: str, error_message: str = \'\')' in ai_idempotency_py
        and 'self.finish_run(record.ai_run_id' in ai_idempotency_py
        and re.search(
            r'_ai_record_capability_audit\(capability,\s*allowed(?:\s*,|\s*\))',
            function_body(capabilities, '_ai_capability_allowed'),
        ),
        'AI 请求必须记录运行状态、模型、耗时，并将能力授权结果写入工具调用审计',
    ))

    ok, message = check_post_forms_have_csrf()
    checks.append(("VULN-003", ok, message))

    checks.append((
        "BUG-NEW-017",
        "request.args.get('embedded') == '1'" in base_html
        and '<body class="{% block body_class %}{% endblock %}{% if request.args.get(\'embedded\') == \'1\' %} embedded-page{% endif %}">' in base_html
        and "if (document.body.classList.contains('embedded-page')) return;" in app_js
        and "target.searchParams.set('embedded', '1');" in app_js,
        'Embedded tab pages must render one shell and keep add-page navigation embedded',
    ))

    print_labels_html = read_text('app/templates/print_batch_labels.html')
    # VULN-005: Batch label 模板必须用 Jinja tojson 渲染（不能用 | safe 直接注入原始字符串）
    # 修复脚本误报：变量名可能是 materials_data / materials_json / 其他，统一用正则匹配
    # 但要排除 | safe 的使用（因为 | safe 会绕开转义，等同 XSS）
    has_tojson = bool(re.search(r'materials_\w+\s*\|\s*tojson', print_labels_html))
    has_safe_on_materials = bool(re.search(r'materials_\w+\s*\|\s*safe', print_labels_html))
    checks.append((
        'VULN-005',
        has_tojson and not has_safe_on_materials,
        'Batch label JSON must use Jinja tojson instead of raw safe script injection',
    ))

    failed = [(code, message) for code, ok, message in checks if not ok]
    for code, ok, message in checks:
        status = "PASS" if ok else "FAIL"
        print(f"{status} {code}: {message}")

    if failed:
        print("\n回归检查失败，需先修复以上 FAIL 项。")
        return 1
    print("\n回归检查通过：已修复 BUG 未发现明显回归。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
