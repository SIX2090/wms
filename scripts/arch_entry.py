"""Read-only architecture checks for Git snapshots. No application imports.

Also supplies the import resolver and size inventory for lint_architecture.
Keep this file executable directly from a trusted Git blob with python -I -S -B -.
"""
from __future__ import annotations

import argparse
import ast
import copy
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import PurePosixPath

ENTRY = "app/app.py"
CONFIG = "scripts/lint_architecture_baseline.json"
CHECK = "scripts/arch_entry.py"
HOOK = ".githooks/pre-commit"
CI = ".github/workflows/ci.yml"
TEST = "tests/test_architecture_entry.py"
PROTECTED = (CHECK, HOOK, CI, TEST, "scripts/lint_architecture.py",
             "scripts/lint_wms_rules.py", "scripts/lint_full_scan_baseline.json")
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def imports(path, tree):
    package = PurePosixPath(path).parent.parts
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
                for name in names:
                    if name in {"routes", "services", "models", "ai", "core"}:
                        yield node.lineno, "app." + name, ()
                    else:
                        yield node.lineno, module, (name,)
            else:
                yield node.lineno, module, names


def sizes(path, source, tree):
    """(identity, line, actual, hard ceiling, warning threshold)."""
    yield path, 1, len(source.splitlines()), 1000, 800

    def visit(node, parent):
        if isinstance(node, DEFS):
            name = parent + node.name
            hard, soft = (None, 500) if isinstance(node, ast.ClassDef) else (400, 100)
            yield name, node.lineno, node.end_lineno - node.lineno + 1, hard, soft
            parent = name + "."
        for child in ast.iter_child_nodes(node):
            if getattr(child, "end_lineno", None) and child.end_lineno - child.lineno < 100:
                continue
            yield from visit(child, parent)

    yield from visit(tree, path + ":")


def _bindings(body):
    """Direct imports only. An assignment cannot confer registration privileges."""
    result = {}
    for stmt in body:
        if isinstance(stmt, ast.ImportFrom):
            for item in stmt.names:
                result[item.asname or item.name] = f"{stmt.module}.{item.name}".removeprefix("app.")
        elif isinstance(stmt, ast.Import):
            for item in stmt.names:
                root = item.name.split(".")[0]
                result[item.asname or root] = item.name if item.asname else root
    return result


def _resolved(node, bindings):
    if isinstance(node, ast.Name):
        return bindings.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return _resolved(node.value, bindings) + "." + node.attr
    return "?"


def _simple(node):
    return isinstance(node, (ast.Name, ast.Constant)) or (
        isinstance(node, ast.Attribute) and _simple(node.value))


def _assembly(stmt, bindings):
    """Only simple, non-computing wiring. Never trust the local spelling alone."""
    if isinstance(stmt, ast.If) and not stmt.orelse:
        return (ast.dump(stmt.test) == ast.dump(ast.parse("__name__ == '__main__'", mode="eval").body)
                and all(_assembly(s, bindings) for s in stmt.body))
    if not isinstance(stmt, (ast.Expr, ast.Assign)) or not isinstance(stmt.value, ast.Call):
        return False
    call = stmt.value
    name = _resolved(call.func, bindings)
    if not all(_simple(a) for a in call.args) or not all(k.arg and _simple(k.value) for k in call.keywords):
        return False
    if isinstance(stmt, ast.Assign):
        if (len(stmt.targets) == 1 and ast.unparse(stmt.targets[0]) == "app.wsgi_app"
                and name == "werkzeug.middleware.proxy_fix.ProxyFix"):
            return len(call.args) == 1 and ast.unparse(call.args[0]) == "app.wsgi_app"
        return (len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id == "app" and name == "flask.Flask")
    if name in {"app.register_blueprint", "app.register_error_handler", "app.before_request",
                "app.after_request", "app.teardown_request", "app.teardown_appcontext"}:
        return bool(call.args)
    if not call.args or not isinstance(call.args[0], ast.Name) or call.args[0].id != "app":
        return False
    if name in {"db.init_app", "db.db.init_app", "csrf.init_app", "login_manager.init_app", "migrate.init_app"}:
        return True
    return bool(re.fullmatch(r"(?:extensions\.\w+\.init_app|"
                             r"(?:routes|bootstrap|registration)(?:\.\w+)*\.register_(?:\w+_)?routes)", name))


def _proxy(fn, bindings):
    """An existing top-level API may delegate once to its extracted implementation."""
    body = [s for s in fn.body if not isinstance(s, (ast.ImportFrom, ast.Import))]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return False
    call = body[0].value
    if isinstance(call, ast.Await):
        call = call.value
    if not isinstance(call, ast.Call):
        return False
    target = _resolved(call.func, bindings | _bindings(fn.body))
    parts = target.split(".")
    if parts[0] not in {"services", "ai", "core", "routes"} or len(parts) < 2:
        return False
    if parts[-1].lstrip("_") != fn.name.lstrip("_"):
        return False
    params = {a.arg for a in ast.walk(fn.args) if isinstance(a, ast.arg)}
    values = list(call.args) + [k.value for k in call.keywords]
    return all(isinstance(v, ast.Constant) or isinstance(v, ast.Name) and v.id in params
               for v in (a.value if isinstance(a, ast.Starred) else a for a in values))


def _operations(tree):
    """Compare complete statement ASTs (including arguments), keyed by lexical owner.

    Split definition headers from bodies, so a deletion grants no credit elsewhere.
    Preserve duplicate definitions separately and never match across node types.
    """
    def walk(body, owner, inherited):
        bindings = inherited | _bindings(body)
        # A new local import can change an unchanged call, including a decorator.
        def identity(node):
            used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            return ast.dump(node), tuple(sorted((n, bindings[n]) for n in used & bindings.keys()))

        seen = Counter()
        for stmt in body:
            if isinstance(stmt, DEFS):
                key = type(stmt).__name__, stmt.name
                seen[key] += 1
                scope = owner + (key + (seen[key],),)
                header = copy.copy(stmt)
                header.body = []
                yield scope, identity(header), stmt, True
                yield from walk(stmt.body, scope, bindings)
            else:
                yield owner, identity(stmt), stmt, False
    yield from walk(tree.body, (), {})


def _entry_diff(old, new):
    previous = Counter((owner, op) for owner, op, _, _ in _operations(old))
    bindings, before = _bindings(new.body), _bindings(old.body)
    for name in sorted(before.keys() & bindings.keys()):
        if before[name] != bindings[name]:
            line = next(n.lineno for n in ast.walk(new) if isinstance(n, ast.alias)
                        and (n.asname or n.name.split(".")[0]) == name)
            raise ValueError(f"arch_entry {ENTRY}:{line} {name}: {before[name]} -> {bindings[name]} "
                             "导入重绑定，改用独立注册模块或另名薄代理")
    proxies = {s for s in new.body if isinstance(s, DEFS[:2]) and _proxy(s, bindings)}
    for owner, op, stmt, header in _operations(new):
        key = owner, op
        if previous[key]:
            previous[key] -= 1
            continue
        if not header:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)) and all(a.name != "*" for a in stmt.names):
                continue
            if not owner and _assembly(stmt, bindings):
                continue
            if len(owner) == 1 and any(stmt in fn.body for fn in proxies):
                continue
        where = ".".join(item[1] for item in owner) or "<module>"
        calls = [ast.unparse(n.func) for n in ast.walk(stmt) if isinstance(n, ast.Call)]
        detail = ", ".join(calls[:4]) or type(stmt).__name__
        raise ValueError(f"arch_entry {ENTRY}:{stmt.lineno} {where} {type(stmt).__name__} "
                         f"{detail} (新增 0 -> 1) 禁止新增职责或未验证装配，"
                         "路由移至 app/routes/，业务移至 app/services/ 或 app/ai/，复杂适配需复核")


def _git(*args, data=None):
    result = subprocess.run(["git", "--no-replace-objects", *args], input=data,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise ValueError(f"git {' '.join(args)}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def _sha(value):
    if not re.fullmatch("[0-9a-f]{40}", value) or value == "0" * 40:
        raise ValueError(f"需要完整非零 SHA: {value!r}")
    if _git("cat-file", "-t", value).strip() != b"commit":
        raise ValueError(f"不是提交: {value}")
    return value


@lru_cache(maxsize=4)
def _snapshot(ref):
    """No write-tree, checkout, filters or reads from the working directory."""
    raw = _git("ls-tree", "-rz", ref) if ref else _git("ls-files", "--stage", "-z")
    files = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        path = path.decode("utf-8")
        if path not in (*PROTECTED, CONFIG) and not (path.startswith("app/") and path.endswith(".py")):
            continue
        mode, middle, last = meta.decode().split()
        if mode not in {"100644", "100755"} or (not ref and last != "0"):
            raise ValueError(f"{path}: 非普通文件或未合并")
        files[path] = (mode, last if ref else middle)
    for path in (ENTRY, CONFIG):
        if path not in files:
            raise ValueError(f"{ref or 'index'} 缺少 {path}，禁止删除或重命名")
    return files


@lru_cache(maxsize=64)
def _read(oid):
    return _git("cat-file", "blob", oid).decode("utf-8-sig")


def _config(files):
    data = json.loads(_read(files[CONFIG][1]))
    limits = data["python_size_limits"]
    if ENTRY not in limits or "arch_python_size" not in data["rules"]:
        raise ValueError(f"{CONFIG} 缺少 {ENTRY} 或 arch_python_size")
    return limits, data["rules"]


def _budget(old, new):
    (before, rules), (after, updated) = _config(old), _config(new)
    for group, previous, current in (("python_size_limits", before, after), ("rules", rules, updated)):
        if previous.keys() != current.keys():
            raise ValueError(f"{CONFIG} 禁止增删保护项 {group} {previous.keys() ^ current.keys()}")
        for name, value in previous.items():
            candidate = current[name]
            if group == "rules":
                if value.get("hard_gate") and candidate.get("hard_gate") is not True:
                    raise ValueError(f"{CONFIG} 禁止关闭 {name}")
                value, candidate = value["max_allowed"], candidate["max_allowed"]
            if type(candidate) is not int or candidate < 0 or candidate > value:
                raise ValueError(f"{CONFIG} {name}: {value} -> {candidate} 禁止放宽，须另行审批")
    return after


def _scan_scope(oid):
    """Keep declared WMS rule scopes monotone even in a checker-only commit."""
    result = {}
    for cls in ast.parse(_read(oid)).body:
        if not isinstance(cls, ast.ClassDef):
            continue
        for stmt in cls.body:
            if not isinstance(stmt, ast.Assign) or not isinstance(stmt.targets[0], ast.Name):
                continue
            key = stmt.targets[0].id
            if key in {"scan_paths", "extensions", "exclude_paths", "_EXCLUDED_NAMES", "_EXCLUDED_PREFIXES"}:
                result[cls.name, key] = set(ast.literal_eval(stmt.value))
    return result


def _integrity(old, new, aggregate):
    for path in PROTECTED:
        if path not in new:
            raise ValueError(f"缺少受保护门禁 {path}")
    if new[HOOK][0] != "100755":
        raise ValueError(f"{HOOK} 必须可执行")
    full = "scripts/lint_full_scan_baseline.json"
    if old.get(full) != new[full]:
        prior = json.loads(_read(old[full][1]))["rules"]
        updated = json.loads(_read(new[full][1]))["rules"]
        for rule in prior.keys() | updated.keys():
            if (rule not in prior or rule not in updated or updated[rule]["count"] > prior[rule]["count"]
                    or prior[rule].get("hard_gate") and updated[rule].get("hard_gate") is not True):
                raise ValueError(f"{full} 禁止放宽或增删 {rule}")
    lint = "scripts/lint_wms_rules.py"
    if old.get(lint) != new[lint]:
        scopes = _scan_scope(new[lint][1])
        for key, previous in _scan_scope(old[lint][1]).items():
            current = scopes.get(key)
            positive = key[1] in {"scan_paths", "extensions"}
            if current is None or (previous - current if positive else current - previous):
                raise ValueError(f"{lint} {key} 禁止缩小扫描范围或扩大排除范围")
    if CHECK not in old and not aggregate and old[ENTRY] != new[ENTRY]:
        raise ValueError("首次启用须在集成后独立提交，不能同时修改 app/app.py")
    changed = [path for path in PROTECTED if old.get(path) != new[path]]
    if changed:
        app_changed = any(old.get(p) != new.get(p) for p in old.keys() | new.keys()
                          if p.startswith("app/"))
        if CHECK in old and (old[CONFIG] != new[CONFIG] or app_changed):
            raise ValueError(f"禁止同批修改门禁和应用或预算: {changed}，须分开评审")
        for path, marker in ((HOOK, CHECK), (CI, CHECK), (CI, TEST), (CHECK, "def _entry_diff("),
                             (CHECK, "def _range("), (TEST, "def test_hook_shrinks_twice"),
                             ("scripts/lint_architecture.py", "arch_python_size"),
                             ("scripts/lint_wms_rules.py", "class RuleA10NoNewRouteInApp")):
            if marker not in _read(new[path][1]):
                raise ValueError(f"{path} 缺少 {marker}")
        print(f"[REVIEW] 门禁实现变更须独立审查 {changed}", file=sys.stderr)


def _check_sizes(path, before, after, limits):
    previous = defaultdict(list)
    for name, _, length, _, _ in sizes(path, *before):
        previous[name].append(length)
    for name, line, length, hard, soft in sizes(path, *after):
        prior = previous[name].pop(0) if previous[name] else 0
        if hard:
            cap = min(limits.get(name, hard), max(hard, prior))
            if name == ENTRY:
                cap = min(limits[name], prior)
            if length > cap:
                raise ValueError(f"arch_python_size {name}:{line} ({length} > {cap}, 原 {prior}) "
                                 "禁止扩张，拆到独立路由、服务或注册模块")
        if length > soft and length > prior:
            print(f"[WARN] {name}:{line} {prior} -> {length} 超过建议 {soft} 行", file=sys.stderr)


def _parse(path, source):
    return source, ast.parse(source, filename=path)


def _module(path):
    return path[4:-3].replace("/", ".").removesuffix(".__init__")


def _edges(path, records, modules):
    """Resolve local imports including lazy and relative forms. Keep Flask external."""
    layer = path.split("/")[1]
    for line, module, names in records:
        if module == "app":
            # WMS also runs with app/ on sys.path, where bare app is app.py.
            packages = [n for n in names if n not in {"app", "db"} and n in modules]
            if not names or len(packages) != len(names):
                yield "app", line
            for package in packages:
                yield package, line
            continue
        base = module.removeprefix("app.")
        if (base in modules and not (path.endswith("/__init__.py") and base == _module(path))) or base == "app" or (
                layer in {"services", "ai"} and base.split(".")[0] == "routes"):
            yield base, line
        for name in names:
            if f"{base}.{name}" in modules:
                yield f"{base}.{name}", line


_IMPORTS = {}


def _graph(files):
    paths = [p for p in files if p.startswith("app/")]
    modules = {_module(p) for p in paths}
    missing = [p for p in paths if (p, files[p][1]) not in _IMPORTS]
    if missing:
        request = "".join(files[p][1] + "\n" for p in missing)
        stream = io.BytesIO(_git("cat-file", "--batch", data=request.encode()))
        for path in missing:
            oid = files[path][1]
            actual, kind, size = stream.readline().decode().split()
            if actual != oid or kind != "blob":
                raise ValueError(f"缺少 Git blob {path}")
            source = stream.read(int(size)).decode("utf-8-sig")
            if stream.read(1) != b"\n":
                raise ValueError(f"不完整 Git blob {path}")
            _IMPORTS[path, oid] = list(imports(path, ast.parse(source, filename=path)))
    graph = defaultdict(dict)
    for path in paths:
        src = _module(path)
        for dst, line in _edges(path, _IMPORTS[path, files[path][1]], modules):
            graph[src][dst] = (path, line)
    return graph


def _dependencies(old, new):
    previous, current = _graph(old), _graph(new)
    for src, targets in current.items():
        for dst in targets.keys() - previous.get(src, {}).keys():
            path, line = targets[dst]
            layer = src.split(".")[0]
            reverse = (layer in {"routes", "services", "ai"} and dst == "app"
                       or layer in {"services", "ai"} and dst.split(".")[0] == "routes")
            seen, pending = set(), [dst]
            while pending and src not in seen:
                item = pending.pop()
                if item not in seen:
                    seen.add(item)
                    pending.extend(current.get(item, {}))
            if reverse or src in seen:
                raise ValueError(f"arch_import {path}:{line} {src} -> {dst} (0 -> 1) "
                                 "反向依赖或循环，改用依赖注入、公共服务或 flask.current_app")


def _compare(base, target, *, aggregate=False):
    print(f"[arch_entry] {base} -> {target or 'index'}", flush=True)
    old, new = _snapshot(base), _snapshot(target)
    limits = _budget(old, new)
    _integrity(old, new, aggregate)
    prior_limits = _config(old)[0]
    resized = {k.split(":")[0] for k in limits if limits[k] != prior_limits[k]}
    changed = {p for p in old.keys() | new.keys() if p.startswith("app/") and old.get(p) != new.get(p)}
    for path in sorted(new):
        if not path.startswith("app/"):
            continue
        if path != ENTRY and path not in changed and path not in resized:
            continue
        before = _parse(path, _read(old[path][1]) if path in old else "")
        after = _parse(path, _read(new[path][1])) if path in changed else before
        _check_sizes(path, before, after, limits)
        if path == ENTRY and path in changed:
            _entry_diff(before[1], after[1])
    if changed:
        _dependencies(old, new)


def _active(ref):
    return bool(_git("ls-tree", ref, "--", CHECK))


def _range(base, head, *, overall=True):
    """First-parent order includes merge results, never adjacent sibling commits."""
    rows = _git("rev-list", "--first-parent", "--reverse", f"{base}..{head}").decode().split()
    if not rows or _git("rev-parse", rows[0] + "^1").decode().strip() != base:
        raise ValueError(f"{base} 不是 {head} 的严格第一父链祖先")
    active = _active(base)
    start = previous = base
    for current in rows:
        if not active and _active(current):
            active = True
            start = previous
            print(f"[arch_entry] 首次启用 {current}，集成快照 {start}")
        if active:
            _compare(previous, current)
        previous = current
    if not active:
        raise ValueError(f"{head} 缺少 {CHECK}")
    if overall and len(rows) > 1:
        _compare(start, head, aggregate=True)


def _recent(head):
    history = _git("rev-list", "--first-parent", "--max-count=21", head).decode().split()
    _range(history[-1], head, overall=False)


def _ci(head):
    if _git("rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("HEAD 与事件目标 SHA 不符")
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "push":
        _range(_sha(os.environ["PUSH_BEFORE"]), head)
    elif event == "pull_request":
        base, tip = _sha(os.environ["PR_BASE"]), _sha(os.environ["PR_HEAD"])
        if _git("show", "-s", "--format=%P", head).decode().split() != [base, tip]:
            raise ValueError("PR 合并提交父节点与事件不符")
        ancestor = _sha(_git("merge-base", "--all", base, tip).decode().strip())
        if ancestor == tip:
            raise ValueError("PR 缺少独立候选")
        _compare(ancestor, tip)
        _compare(base, head)
    elif event in {"workflow_dispatch", "schedule"}:
        _recent(head)
    else:
        raise ValueError(f"未知事件 {event}")


def _verify_lock(head):
    if _git("--no-optional-locks", "status", "--porcelain"):
        raise ValueError("请在干净集成副本验收")
    activation = _sha(_git("log", "-1", "--first-parent", "--no-renames", "--diff-filter=A",
                           "--format=%H", head, "--", CHECK).decode().strip())
    _range(_sha(_git("rev-parse", activation + "^1").decode().strip()), head)
    files = _snapshot(head)
    actual = len(_read(files[ENTRY][1]).splitlines())
    cap = _config(files)[0][ENTRY]
    print(f"{head} {ENTRY} 实际 {actual}，{CONFIG} 核准 {cap}")
    if cap != actual:
        raise ValueError(f"集成锁定需仅下调 {ENTRY} 至 {actual} 后重新验收")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--push", nargs=2, metavar=("BEFORE", "HEAD"))
    mode.add_argument("--ci", action="store_true")
    mode.add_argument("--verify-lock", action="store_true")
    args = parser.parse_args()
    try:
        head = _sha(_git("rev-parse", "HEAD").decode().strip())
        if args.staged:
            _compare(head, None)
        elif _git("rev-parse", "--is-shallow-repository").strip() != b"false":
            raise ValueError("浅克隆缺少可信历史，请 fetch-depth: 0")
        elif args.push:
            _range(*map(_sha, args.push))
        elif args.ci:
            _ci(_sha(os.environ["GITHUB_SHA"]))
        else:
            _verify_lock(head)
    except (OSError, SyntaxError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        print(f"[FAIL] arch_entry: {exc}", file=sys.stderr)
        return 1
    print("[PASS] arch_entry")
    return 0


if __name__ == "__main__":
    sys.exit(main())
