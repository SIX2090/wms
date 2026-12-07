# -*- coding: utf-8 -*-
"""
手机端识物（外包装/物品表面文字 + 图形外观识别）API 回归测试（AI-MOB-REC-F01）。

覆盖：
T1. POST /mobile/api/recognize_material 端点注册。
T2. 文字识别：视觉模型提取到 code/name -> 匹配建档物料。
T3. 图形/外观识别：code/name/spec 全空，仅 description -> 用描述中的型号字母数字匹配物料。
T4. description 中文关键词回退匹配（无字母数字型号）。
T5. 完全无法识别（description 空且无法匹配）-> 返回空 matches，不报错。
T6. 未启用大模型/图片识别 -> 返回 400。

返回结构约定（2026-09-12 复核）：
  端点返回 `{status, success, data: {reply, extracted, matches, match_count}}`
  ——业务字段全部在 `data` 包裹层内（app/routes/mobile.py:1100-1109）。
  本测试原先把业务字段当顶层读，`KeyError: 'extracted'/'match_count'` 属用例侧过时，
  非接口缺陷；下面统一经 `_data()` 取包裹层，`status` 仍在顶层（该字段确实是顶层）。
"""
from __future__ import annotations

import io
import os
import sys
import unittest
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

API_ENDPOINTS = ["mobile_recognize_material"]

# 1x1 合法透明 PNG（可经 Pillow verify() 校验通过），作为上传图片占位
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _reset_db():
    db.drop_all()
    db.create_all()


def _data(resp):
    """取识物接口的业务数据包裹层。

    BUG-2026-08-16-017 F9：接口契约是
    `{status, success, data: {reply, extracted, matches, match_count}}`，
    业务字段一律在 `data` 内。原用例读扁平路径（body["extracted"] 等）必然 KeyError。
    """
    body = resp.get_json()
    assert isinstance(body, dict), f"响应不是 JSON 对象：{body!r}"
    assert "data" in body, f"响应缺少 data 包裹层：{body!r}"
    return body["data"]


def _make_client():
    return app_module.app.test_client()


def _login(client):
    # 该端点支持 Web 会话或 Bearer Token；此函数走 Web 登录表单建立会话。
    r = client.post("/login", data={
        "username": "admin",
        "password": "admin",
        "login_mode": "user",
        "usage_consent": "1",
    })
    assert r.status_code in (200, 302), r.get_data(as_text=True)
    return {}


def _bearer_headers(client):
    # 通过原生登录接口换取 Bearer Token，验证移动端鉴权路径。
    from datetime import datetime, timedelta
    import secrets
    from app import ApiToken, User
    with app_module.app.app_context():
        user = User.query.filter_by(username="admin").first()
        token = ApiToken(
            token=secrets.token_urlsafe(48),
            user_id=user.id,
            expires_at=datetime.now() + timedelta(days=7),
        )
        db.session.add(token)
        db.session.commit()
        return {"Authorization": f"Bearer {token.token}"}


def _seed_admin():
    from werkzeug.security import generate_password_hash
    from app import User
    u = User(username="admin", password_hash=generate_password_hash("admin"),
             role="admin", must_change_password=False)
    db.session.add(u)
    db.session.commit()


def _seed_material(code, name, spec="", stock=5, price=10):
    from app import Material
    with app_module.app.app_context():
        m = Material(code=code, name=name, spec=spec, stock=stock, price=price)
        db.session.add(m)
        db.session.commit()
        return m.id


def _post_image(client, headers, extracted):
    """封装修复 captured 的视觉模型返回，POST 图片到识别端点。"""
    app_module._ai_call_llm_vision = (
        lambda message, images, context=None, system_prompt=None: ("识别完成", extracted, ""))
    app_module._ai_llm_configured = lambda: True
    app_module._ai_llm_vision_enabled = lambda: True
    data = {
        "image": (io.BytesIO(_PNG), "material.png"),
    }
    return client.post("/mobile/api/recognize_material", data=data,
                       content_type="multipart/form-data", headers=headers)


class TestMobileRecognizeMaterialApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with app_module.app.app_context():
            _reset_db()
            _seed_admin()

    def setUp(self):
        # Helpers below replace provider/config functions; restore each real
        # function so the final disabled-vision case cannot poison ASR tests.
        for name in ('_ai_call_llm_vision', '_ai_llm_configured', '_ai_llm_vision_enabled'):
            self.addCleanup(setattr, app_module, name, getattr(app_module, name))
        from app import Material
        with app_module.app.app_context():
            Material.query.delete()
            db.session.commit()
        # 重置识图限流状态，避免测试间累计触发 429
        from app.routes import mobile as mobile_routes
        mobile_routes._recognize_hits.clear()
        self.client = _make_client()
        self.headers = _login(self.client)

    def test_endpoint_registered(self):
        """T1：端点注册。"""
        from app import app
        self.assertIn("/mobile/api/recognize_material",
                      [str(r.rule) for r in app.url_map.iter_rules()])

    def test_text_recognition_matches_by_code(self):
        """T2：文字识别，视觉模型给出 code -> 匹配建档物料。"""
        _seed_material("6204", "深沟球轴承", "6204")
        r = _post_image(self.client, self.headers,
                        {"code": "6204", "name": "深沟球轴承", "spec": "6204",
                         "quantity": 10, "confidence": 0.9, "description": "金属轴承"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        self.assertEqual(body["status"], "success", body)
        data = _data(r)
        self.assertEqual(data["extracted"]["code"], "6204")
        self.assertGreaterEqual(data["match_count"], 1)
        self.assertEqual(data["matches"][0]["code"], "6204")

    def test_graphics_recognition_matches_by_description_token(self):
        """T3：图形/外观识别，code/name/spec 全空，仅 description 含型号 -> 匹配。"""
        _seed_material("6204", "深沟球轴承", "6204")
        r = _post_image(self.client, self.headers,
                        {"code": "", "name": "", "spec": "",
                         "quantity": None, "confidence": 0.6,
                         "description": "金属银色深沟球轴承 6204"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        self.assertEqual(body["status"], "success", body)
        data = _data(r)
        self.assertGreaterEqual(data["match_count"], 1)
        self.assertEqual(data["matches"][0]["code"], "6204")

    def test_description_chinese_keyword_fallback(self):
        """T4：无字母数字型号，整段描述关键词回退匹配。"""
        _seed_material("R111", "继电器", "红色塑料外壳 24V")
        r = _post_image(self.client, self.headers,
                        {"code": "", "name": "", "spec": "",
                         "quantity": None, "confidence": 0.5,
                         "description": "红色塑料外壳继电器"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        self.assertEqual(body["status"], "success", body)
        data = _data(r)
        self.assertGreaterEqual(data["match_count"], 1)
        self.assertEqual(data["matches"][0]["name"], "继电器")

    def test_unrecognizable_returns_empty_matches(self):
        """T5：完全无法识别 -> 返回空 matches，不报错。"""
        _seed_material("6204", "深沟球轴承", "6204")
        r = _post_image(self.client, self.headers,
                        {"code": "", "name": "", "spec": "",
                         "quantity": None, "confidence": 0.0,
                         "description": "无法识别的黑色物体"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        self.assertEqual(body["status"], "success", body)
        data = _data(r)
        self.assertEqual(data["match_count"], 0)
        self.assertEqual(data["matches"], [])

    def test_vision_disabled_returns_400(self):
        """T6：未启用大模型/图片识别 -> 400。"""
        app_module._ai_llm_configured = lambda: False
        app_module._ai_llm_vision_enabled = lambda: False
        data = {"image": (io.BytesIO(_PNG), "material.png")}
        r = self.client.post("/mobile/api/recognize_material", data=data,
                             content_type="multipart/form-data", headers=self.headers)
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
        self.assertIn("启用", r.get_json()["msg"])

    def test_bearer_token_auth(self):
        """T7：移动端 Bearer Token 鉴权可访问识别端点。"""
        _seed_material("6204", "深沟球轴承", "6204")
        headers = _bearer_headers(self.client)
        r = _post_image(self.client, headers,
                        {"code": "6204", "name": "深沟球轴承", "spec": "6204",
                         "quantity": 10, "confidence": 0.9, "description": "金属轴承"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        self.assertEqual(body["status"], "success", body)
        self.assertGreaterEqual(_data(r)["match_count"], 1)

    def test_no_auth_returns_401(self):
        """T8：无 Web 会话且无 Bearer Token -> 401。"""
        r = _make_client().post("/mobile/api/recognize_material",
                                data={"image": (io.BytesIO(_PNG), "material.png")},
                                content_type="multipart/form-data")
        self.assertEqual(r.status_code, 401, r.get_data(as_text=True))

    def test_web_or_api_role_required(self):
        """T9：web_or_api_role_required 拦截非授权业务角色（doc OCR 需 warehouse/purchase）。"""
        from werkzeug.security import generate_password_hash
        from app import User
        with app_module.app.app_context():
            u = User(username="clerk", password_hash=generate_password_hash("admin"),
                     role="sales", must_change_password=False)
            db.session.add(u)
            db.session.commit()
            uid = u.id
        from datetime import datetime, timedelta
        import secrets
        from app import ApiToken
        with app_module.app.app_context():
            token = ApiToken(token=secrets.token_urlsafe(48), user_id=uid,
                             expires_at=datetime.now() + timedelta(days=7))
            db.session.add(token)
            db.session.commit()
            tok = token.token
        r = _make_client().post(
            "/api/ai/document_ocr",
            data={"image": (io.BytesIO(_PNG), "material.png")},
            content_type="multipart/form-data",
            headers={"Authorization": f"Bearer {tok}"},
        )
        self.assertEqual(r.status_code, 403, r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
