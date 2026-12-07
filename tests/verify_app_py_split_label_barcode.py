# -*- coding: utf-8 -*-
"""
app.py 拆分回归测试：标签模板 + 条码 + 二维码（label + barcode + qrcode）域路由
迁移到 routes/label_barcode.py。

采用 register-on-app 模式（register_label_barcode_routes(app)），endpoint 名保持不变
（label_template_list / add_label_template / label_template_detail / delete_label_template /
save_label_template_layout / preview_label_template / print_labels / set_default_template /
api_label_template_list / api_label_template_detail / generate_barcode / api_barcode_image /
api_qrcode_image），URL 路径不变，因此模板/导航中的 url_for(...) 引用无需改动。

验收点：
S1. 13 个 endpoint 已注册，仍是无前缀的原始 endpoint 名，不存在 label_barcode.xxx 重复。
S2. URL 路径保持不变。
S3. routes/label_barcode.py 可导入，register_label_barcode_routes 存在。
S4. 标签模板新增/列表 API/详情 API/设默认/保存布局/删除 工作正常。
S5. 条码与二维码图片生成返回 PNG；/barcode/generate 缺 code 返回 400。
S6. 标签模板列表页可渲染。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

os.environ.setdefault("WMS_BOOTSTRAP_PASSWORD", "admin")
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["WMS_DATABASE_URI"] = "sqlite:///:memory:"
os.environ.setdefault("WMS_DEBUG", "0")

import app as app_module  # noqa: E402
from app import db  # noqa: E402

app_module.app.config["TESTING"] = True
app_module.app.config["WTF_CSRF_ENABLED"] = False

LABEL_BARCODE_ENDPOINTS = [
    "label_template_list",
    "add_label_template",
    "label_template_detail",
    "delete_label_template",
    "save_label_template_layout",
    "preview_label_template",
    "print_labels",
    "set_default_template",
    "api_label_template_list",
    "api_label_template_detail",
    "generate_barcode",
    "api_barcode_image",
    "api_qrcode_image",
]


def _reset_db():
    db.drop_all()
    db.create_all()


def _make_client():
    return app_module.app.test_client()


def _login(client):
    return client.post(
        "/login",
        data={"username": "admin", "password": "admin"},
        content_type="application/x-www-form-urlencoded",
    )


def _seed_admin():
    from werkzeug.security import generate_password_hash
    from app import User
    u = User(username="admin", password_hash=generate_password_hash("admin"),
             role="admin", must_change_password=False)
    db.session.add(u)
    db.session.commit()


class TestLabelBarcodeRegister:
    def _setup(self):
        with app_module.app.app_context():
            _reset_db()
            _seed_admin()
        return _make_client()

    def test_module_importable(self):
        """S3：routes/label_barcode.py 可导入，register 函数存在。"""
        from routes.label_barcode import register_label_barcode_routes
        assert callable(register_label_barcode_routes)

    def test_endpoints_and_urls(self):
        """S1/S2：13 个 endpoint 注册、URL 不变、无前缀重复。"""
        with app_module.app.app_context():
            for ep in LABEL_BARCODE_ENDPOINTS:
                assert ep in app_module.app.view_functions, f"{ep} 未注册"
            for ep in LABEL_BARCODE_ENDPOINTS:
                assert f"label_barcode.{ep}" not in app_module.app.view_functions, \
                    f"label_barcode.{ep} 重复注册"
            from flask import url_for
            with app_module.app.test_request_context():
                assert url_for("label_template_list") == "/label_template"
                assert url_for("add_label_template") == "/label_template/add"
                assert url_for("label_template_detail", id=1) == "/label_template/1"
                assert url_for("delete_label_template", id=1) == "/label_template/1/delete"
                assert url_for("save_label_template_layout", id=1) == "/label_template/1/save_layout"
                assert url_for("preview_label_template", id=1) == "/label_template/1/preview"
                assert url_for("print_labels", id=1) == "/label_template/1/print"
                assert url_for("set_default_template", id=1) == "/label_template/1/set_default"
                assert url_for("api_label_template_list") == "/label_template/api/list"
                assert url_for("api_label_template_detail", id=1) == "/label_template/api/1/detail"
                assert url_for("generate_barcode") == "/barcode/generate"
                assert url_for("api_barcode_image", code="ABC") == "/api/barcode/ABC"
                assert url_for("api_qrcode_image", data="xyz") == "/api/qrcode/xyz"

    def test_label_template_page(self):
        """S6：旧版标签模板列表页自动重定向至 Excel 打印模板中心（标签分类）。"""
        client = self._setup()
        _login(client)
        for path in ("/label_template", "/label_template/1", "/label_template/1/preview"):
            resp = client.get(path)
            assert resp.status_code == 302, path
            assert "/print_templates?target_type=label&target_code=material_label" in resp.location
        # 带 ids 的旧打印入口直接重定向到批量打印页
        resp_print = client.get("/label_template/1/print?ids=5,6")
        assert resp_print.status_code == 302
        assert "/label/batch_print?ids=5%2C6" in resp_print.location or "/label/batch_print?ids=5,6" in resp_print.location

    def test_label_template_crud(self):
        """S4：旧版设计器写入口与旧 JSON API 统一收口返回 410 并指引至 Excel 打印模板中心。"""
        client = self._setup()
        _login(client)
        for method, path in [
            ("POST", "/label_template/add"),
            ("GET", "/label_template/api/list"),
            ("GET", "/label_template/api/1/detail"),
            ("POST", "/label_template/1/save_layout"),
            ("POST", "/label_template/1/set_default"),
            ("POST", "/label_template/1/delete"),
        ]:
            resp = client.open(path, method=method, json={"layout": {}})
            assert resp.status_code == 410, (method, path, resp.status_code)
            body = resp.get_json()
            assert body["status"] == "error"
            assert "/print_templates?target_type=label&target_code=material_label" in body["redirect"]

    def test_barcode_qrcode(self):
        """S5：条码/二维码 PNG 生成；/barcode/generate 缺 code 返回 400。"""
        client = self._setup()
        _login(client)
        # /barcode/generate 缺 code
        r = client.get("/barcode/generate")
        assert r.status_code == 400
        assert r.get_json()["status"] == "error"
        # 条码图片
        rb = client.get("/api/barcode/6204")
        assert rb.status_code == 200
        assert rb.data[:8] == b"\x89PNG\r\n\x1a\n"
        # 二维码图片
        rq = client.get("/api/qrcode/hello")
        assert rq.status_code == 200
        assert rq.data[:8] == b"\x89PNG\r\n\x1a\n"