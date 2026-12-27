"""Run the actual hook and CI checker in disposable Git repositories only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRY = "app/app.py"
CONFIG = "scripts/lint_architecture_baseline.json"
CHECK = "scripts/arch_entry.py"
HOOK = ".githooks/pre-commit"
CI = ".github/workflows/ci.yml"
TEST = "tests/test_architecture_entry.py"
BASE = "from services.orders import load as fetch\ndef load(x):\n    return fetch(x)\n"


class EntryGate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
        self.git("init", "-q", "-b", "handoff/app-20261227-1458-g")
        self.git("config", "user.name", "Synthetic")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        for path in (CONFIG, HOOK, CI, TEST, "scripts/lint_wms_rules.py",
                     "scripts/lint_architecture.py", "scripts/lint_full_scan_baseline.json"):
            self.copy(path)
        self.budget(14440)
        self.entry(9361)
        self.git("add", "--", ENTRY, CONFIG, HOOK, CI, TEST, "scripts/lint_wms_rules.py",
                 "scripts/lint_architecture.py", "scripts/lint_full_scan_baseline.json")
        self.git("update-index", "--chmod=+x", HOOK)
        self.pre = self.commit()
        self.copy(CHECK)
        self.git("add", CHECK)
        self.base = self.commit()
        # The CI profile is noexec. Use the installed, immutable hook while Git
        # still supplies this disposable repository's cwd and temporary index.
        self.git("config", "core.hooksPath", str(ROOT / ".githooks"))

    def copy(self, path):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / path, target)
        if path == HOOK:
            target.chmod(0o755)

    def run_cmd(self, *args, fail="", env=None):
        result = subprocess.run(args, cwd=self.root, env=env or self.env, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=30)
        msg = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, not fail, msg)
        self.assertIn(fail, msg)
        return msg.strip()

    def git(self, *args, fail=""):
        return self.run_cmd("git", *args, fail=fail)

    def commit(self, fail="", bypass=False):
        output = self.git("commit", *(["--no-verify"] if bypass else []), "-m", "synthetic", fail=fail)
        if hasattr(self, "base") and not fail and not bypass and "[pre-commit] WMS" in output:
            self.assertIn("[PASS] arch_entry", output)
        self.assertNotIn("hook was ignored", output)
        return self.git("rev-parse", "HEAD")

    def put(self, path, content, stage=True):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content.encode("utf-8"))
        if stage:
            self.git("add", "--", path)

    def entry(self, lines, code=BASE, **kwargs):
        self.put(ENTRY, code + "#\n" * (lines - len(code.splitlines())), **kwargs)

    def budget(self, limit):
        data = json.loads((self.root / CONFIG).read_bytes())
        data["python_size_limits"][ENTRY] = limit
        self.put(CONFIG, json.dumps(data))

    def gate(self, *args, fail="", **kwargs):
        return self.run_cmd(sys.executable, "-I", "-S", "-B", "-X", "utf8", CHECK,
                            *args, fail=fail, **kwargs)

    def test_hook_shrinks_twice_and_uses_index(self):
        self.entry(7500)
        self.entry(9362, stage=False)
        self.commit()
        self.entry(7501)
        self.entry(7500, stage=False)
        index = self.git("ls-files", "-s")
        self.commit(fail="7501 > 7500")
        self.assertEqual(index, self.git("ls-files", "-s"))
        self.assertEqual(len((self.root / ENTRY).read_bytes().splitlines()), 7500)
        self.entry(5000)
        self.commit()
        self.entry(5001)
        self.commit(fail="5001 > 5000")

    def test_equal_or_smaller_business_changes(self):
        for code in (
            "def register_orders():\n    return total * tax\n",
            "async def init_report():\n    return 1\n",
            "class Report:\n    pass\n",
            "from requests import get as register_routes\nregister_routes(app)\n",
            "import requests as client\nclient.get(url)\n",
            "app.add_url_rule('/x', view_func=handler)\n",
            "alias = app\nalias.post('/x')(handler)\n",
            "@app.get('/x')\ndef view(): pass\n",
            "@app.route('/x')  # route-in-app:reason=ignored\ndef view(): pass\n",
            "with open(path, 'w') as f:\n    f.write(data)\n",
            "Thread(target=send).start()\n",
            "apply_stock_delta(item, 1)\n",
            "register_orders_routes(app, db.session.commit())\n",
        ):
            with self.subTest(code=code):
                self.entry(9361, BASE + code)
                self.gate("--staged", fail="arch_entry app/app.py:")
        for expr in ("db.session.execute('select 1')", "Order.query.all()", "db.session.commit()",
                     "db.session.add(order)", "model.predict(x)", "sum(rows)", "client.responses.create()",
                     "async def inner(): return fetch(x)", "price = x * 2"):
            with self.subTest(expr=expr):
                self.entry(7000, BASE.replace("return fetch(x)", expr + "\n    return fetch(x)"))
                self.gate("--staged", fail="load.inner " if expr.startswith("async") else "load ")
        self.entry(9000, BASE.replace("return fetch", "from requests import post as fetch\n    return fetch"))
        self.gate("--staged", fail="load ")
        self.entry(9361, BASE.replace("services.orders", "services.other"))
        self.commit(fail="导入重绑定")

    def test_ownership_decorators_and_proxy(self):
        impl = "def load(x):\n    db.session.commit()\n    return x\ndef other(): pass\n"
        self.entry(300, impl)
        self.commit(bypass=True)
        self.entry(200, "def load(x): return x\ndef other(): db.session.commit()\n")
        self.commit(fail="other")
        self.entry(200, "@app.post('/save')\n" + impl)
        self.commit(fail="app.post")
        self.entry(200, BASE)
        self.commit()
        self.entry(200, impl)
        self.commit(fail="db.session.commit")
        self.entry(200, BASE + "def other(): pass\n")
        self.commit(fail="other")

    def test_wiring_newlines_and_unrelated(self):
        code = (BASE + "from routes.orders import register_orders_routes as setup\n"
                "setup(app, db)\nfrom extensions import csrf\ncsrf.init_app(app)\n")
        self.entry(9361, code)
        self.commit()
        self.put(ENTRY, "\ufeff" + (self.root / ENTRY).read_text().rstrip("\n").replace("\n", "\r\n"))
        self.commit()
        self.put("notes.md", "unrelated\n")
        self.commit()
        self.put(ENTRY, "not python", stage=False)
        self.put("app/services/util.py", "from flask import current_app\nfrom app.services import orders\n")
        self.commit()

    def test_deletion_rename_bad_syntax_and_budget_only(self):
        self.budget(14441)
        self.commit(fail="14440 -> 14441")
        self.budget(14440)
        self.git("mv", ENTRY, "notes.md")
        self.commit(fail="缺少 app/app.py")
        self.git("mv", "notes.md", ENTRY)
        self.git("rm", ENTRY)
        self.commit(fail="缺少 app/app.py")
        self.entry(3, "if :\n")
        self.commit(fail="invalid syntax")
        self.entry(9361)
        self.git("rm", CONFIG)
        self.commit(fail="缺少 " + CONFIG)

    def test_scope_cannot_be_narrowed(self):
        path = "scripts/lint_wms_rules.py"
        original = (self.root / path).read_text(encoding="utf-8")
        self.put(path, original.replace("exclude_paths = ()", 'exclude_paths = ("app/",)', 1))
        self.commit(fail="扩大排除范围")

    def test_no_self_authorization(self):
        data = json.loads((self.root / CONFIG).read_bytes())
        data["rules"]["arch_python_size"]["max_allowed"] = 1
        self.put(CONFIG, json.dumps(data))
        self.commit(fail="arch_python_size")
        del data["python_size_limits"][ENTRY]
        self.put(CONFIG, json.dumps(data))
        self.commit(fail="缺少 app/app.py")
        self.budget(14440)
        self.put(CONFIG, self.git("show", "HEAD:" + CONFIG))
        self.put(CHECK, "raise SystemExit(0)\n")
        self.entry(9400)
        self.commit(fail="禁止同批")
        self.put(CHECK, self.git("show", "HEAD:" + CHECK) + "\n")
        self.put(CHECK, "raise SystemExit(0)\n", stage=False)
        self.commit(fail="9400 > 9361")

    def test_local_conditional_reverse_imports_and_cycles(self):
        for layer in ("ai", "services", "routes"):
            path = f"app/{layer}/a.py"
            for statement in ("from app import app as application", "import app.app as main",
                              "from ..app import db", "import app"):
                with self.subTest(layer=layer, statement=statement):
                    self.put(path, f"def lookup():\n    if enabled:\n        {statement}\n")
                    self.gate("--staged", fail="arch_import")
            self.put(path, "from flask import current_app as application\n")
        self.put("app/services/__init__.py", "from . import a\n")
        self.put("app/services/a.py", "from .b import load\n")
        self.put("app/services/b.py", "from app.services import a\n")
        self.commit(fail="循环")
        self.put("app/services/b.py", "from app import models\n")
        self.put("app/models/__init__.py", "")
        self.commit()

    def test_historical_sizes_and_warnings(self):
        path = "app/services/large.py"
        data = json.loads((self.root / CONFIG).read_bytes())
        data["python_size_limits"].update({path: 1200, path + ":load": 500})
        self.put(CONFIG, json.dumps(data))
        self.put(path, "def load():\n" + "    pass\n" * 450 + "#\n" * 600)
        self.commit(bypass=True)
        self.put(path, "def load():\n" + "    pass\n" * 420 + "#\n" * 600)
        self.commit()
        self.put(path, "def load():\n" + "    pass\n" * 421)
        self.commit(fail="422 > 421")
        self.put(path, "#\n" * 1022)
        self.commit(fail="1022 > 1021")
        self.put(path, "class X:\n    async def load(self):\n" + "        pass\n" * 400)
        self.commit(fail="X.load")
        self.put(path, "class X:\n    async def load(self):\n" + "        pass\n" * 120 +
                 "    pass\n" * 400 + "#\n" * 300)
        self.put("app/services/new.py", "#\n" * 801)
        msg = self.gate("--staged")
        for limit in (800, 500, 100):
            self.assertIn(f"超过建议 {limit}", msg)

    def ci(self, event, head, fail="", **kwargs):
        return self.gate("--ci", fail=fail, env=dict(self.env, GITHUB_EVENT_NAME=event,
                                                     GITHUB_SHA=head, **kwargs))

    def test_push_rebound_even_when_hook_bypassed(self):
        self.entry(7500)
        self.commit()
        self.entry(7501)
        self.commit(fail="7501 > 7500")
        tip = self.commit(bypass=True)
        self.ci("push", tip, "7501 > 7500", PUSH_BEFORE=self.base)
        self.ci("schedule", tip, "7501 > 7500")
        self.ci("workflow_dispatch", tip, "7501 > 7500")
        self.entry(5000)
        end = self.commit(bypass=True)
        self.gate("--push", self.base, end, fail="7501 > 7500")

    def test_missing_history_fails_closed(self):
        for bad in ("0" * 40, "f" * 40, self.base, "HEAD", ""):
            with self.subTest(bad=bad):
                self.ci("push", self.base, "[FAIL]", PUSH_BEFORE=bad)
        self.put(".git/shallow", self.pre + "\n", stage=False)
        self.gate("--push", self.pre, self.base, fail="浅克隆")

    def test_activation_after_integration_then_lock(self):
        self.git("rm", CHECK)
        self.entry(8000, "def integrated(): return 1\n")
        integration = self.commit(bypass=True)
        self.copy(CHECK)
        self.git("add", CHECK)
        self.budget(8000)
        enabled = self.commit()
        self.gate("--push", integration, enabled)
        self.gate("--verify-lock")
        self.entry(8001)
        self.commit(fail="8001 > 8000")

    def test_first_push_includes_pre_activation_work(self):
        # Construct a real first-parent chain without checking out another branch.
        self.git("rm", CHECK)
        self.entry(7800, "def integrated(): return 1\n")
        tree = self.git("write-tree")
        c = self.git("commit-tree", tree, "-p", self.pre, "-m", "C")
        self.copy(CHECK)
        self.git("add", CHECK)
        self.budget(7800)
        d = self.git("commit-tree", self.git("write-tree"), "-p", c, "-m", "D")
        self.assertIn("首次启用", self.gate("--push", self.pre, d))
        self.entry(7700, "def integrated(): return 1\n")
        smaller = self.git("commit-tree", self.git("write-tree"), "-p", d, "-m", "smaller")
        self.gate("--push", self.pre, smaller)
        self.entry(7801)
        bad = self.git("commit-tree", self.git("write-tree"), "-p", d, "-m", "bad")
        self.gate("--push", self.pre, bad, fail="7801 > 7800")

    def test_pr_base_and_first_parent_merge_result(self):
        self.entry(7800)
        main = self.commit()
        self.entry(8200)
        tree = self.git("write-tree")
        tip = self.git("commit-tree", tree, "-p", self.base, "-m", "PR")
        merge = self.git("commit-tree", tree, "-p", main, "-p", tip, "-m", "merge")
        self.git("update-ref", "HEAD", merge, main)
        self.ci("pull_request", merge, "8200 > 7800", PR_BASE=main, PR_HEAD=tip)
        self.gate("--push", self.base, merge, fail="8200 > 7800")
        self.gate("--push", tip, merge, fail="第一父链")

    def test_workflow_uses_trusted_checker(self):
        source = (ROOT / CI).read_text(encoding="utf-8")
        block = source.split("      - name: Enforce entry architecture")[1]
        command = textwrap.dedent(block.split("        run: |\n")[1].split("      - name:")[0])
        env = dict(self.env, GITHUB_EVENT_NAME="push", PUSH_BEFORE=self.pre, GITHUB_SHA=self.base)
        self.run_cmd("bash", "-c", command, env=env)
        self.put(CHECK, "raise SystemExit(0)\n")
        self.entry(9362)
        bad = self.commit(bypass=True)
        env.update(PUSH_BEFORE=self.base, GITHUB_SHA=bad)
        self.run_cmd("bash", "-c", command, env=env, fail="禁止同批")

    def test_history_must_include_config(self):
        self.git("rm", CONFIG)
        missing = self.commit(bypass=True)
        self.copy(CONFIG)
        self.git("add", CONFIG)
        tip = self.commit(bypass=True)
        self.gate("--push", missing, tip, fail="缺少 " + CONFIG)

    def test_registration_and_middleware(self):
        code = ("from flask import Flask\napp = Flask(__name__)\n"
                "from werkzeug.middleware.proxy_fix import ProxyFix\n"
                "app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)\n"
                "app.register_blueprint(bp)\napp.register_error_handler(404, handle)\n"
                "app.before_request(guard)\n")
        self.entry(300, code)
        self.commit()
        self.entry(300, code + "app.register_blueprint(build_report())\n")
        self.commit(fail="build_report")

    def test_frozen_limit_and_overall_comparison(self):
        self.budget(9361)
        start = self.commit()
        self.put(CHECK, (self.root / CHECK).read_text(encoding="utf-8") + "# reviewed\n")
        self.commit()
        self.entry(8000)
        end = self.commit()
        self.gate("--push", start, end, fail="禁止同批")
        self.gate("--verify-lock", fail="仅下调")

    def test_workflow_is_on_required_path(self):
        workflow = (ROOT / CI).read_text(encoding="utf-8")
        job = workflow.split("\n  changes:\n")[1].split("\n  lint-and-static:")[0]
        self.assertIn('git cat-file blob "$trusted:$checker" | python -I -S -B -X utf8 - --ci', job)
        self.assertIn("python -I -S -B -X utf8 " + TEST, job)
        self.assertNotIn("continue-on-error", job)
        self.assertNotIn("if:", job)


if __name__ == "__main__":
    unittest.main()
