# -*- coding: utf-8 -*-
"""Android 审计第三批（AND-DEF-09 / AND-DEF-08 / AND-DEF-12）后端能力矩阵与客户端静态契约回归测试。"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

_IS_ISOLATED = (
    sys.platform.startswith("linux")
    or os.environ.get("WMS_RUN_FULL_INTEGRATION") == "1"
    or os.environ.get("WMS_SYNTHETIC_LPAC") == "1"
)


def test_batch3_android_source_contracts():
    """静态契约：三态文案分离、能力矩阵过滤、稳定 userId 编辑草稿键、且不擅动 ScannerDialog。"""
    repo = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/data/repository/WmsRepository.kt").read_text(encoding="utf-8")
    vm = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/viewmodel/scan/ScanViewModel.kt").read_text(encoding="utf-8")
    banner = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/components/WmsComponents.kt").read_text(encoding="utf-8")
    nav = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/navigation/NavGraph.kt").read_text(encoding="utf-8")
    home = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/screens/HomeScreen.kt").read_text(encoding="utf-8")

    # AND-DEF-09 三态分离
    assert "已暂存手机，尚待同步（尚未过账）" in repo
    assert "val offlineQueuedNotice: String? = null" in vm
    assert "已过账（入库单号:" in vm
    assert "已过账（出库单号:" in vm
    assert "已暂存手机，尚待同步（尚未过账）" in banner

    # AND-DEF-08 角色与服务端能力过滤
    assert "internal data class MobileCapabilities(" in nav
    assert "canDirectInboundForRole(role)" in nav
    assert "MobileCapabilities.resolve(role, capabilities)" in home

    # 当前草稿键包含服务器、账号实例、稳定用户 ID 和作业类型；旧草稿只有同实例持有凭据才迁移。
    retrofit = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/data/api/RetrofitClient.kt").read_text(encoding="utf-8")
    assert '"$origin#account=$accountScope"' in retrofit
    key = repo.split("suspend fun editDraftKey(", 1)[1].split("\n    }", 1)[0]
    assert "val ownerServer = session.ownerServer" in key
    assert 'session.userId?.let { "uid:$it" }' in key
    assert "digestEditDraftScope(listOf(ownerServer, owner, operation))" in key
    migration = repo.split("fun migrateLegacyEditDraftIfOwned(", 1)[1].split("\n    }", 1)[0]
    assert "val proof = draftOwnerProof(session) ?: return" in migration
    assert "recordedOwner == proof" in migration
    assert "session.generation == RetrofitClient.sessionSnapshot().generation" in migration
    assert "repository.migrateLegacyEditDraftIfOwned(key, operation)" in vm


@contextmanager
def _ctx():
    import app as w
    from flask import g
    from werkzeug.security import generate_password_hash

    with w.app.app_context():
        w.app.config["TESTING"] = True
        w.app.config["WTF_CSRF_ENABLED"] = False
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        roles = ("admin", "warehouse", "purchase", "production", "finance", "viewer")
        for role in roles:
            w.db.session.add(
                w.User(
                    username=f"b3_{role}",
                    role=role,
                    password_hash=generate_password_hash("TestPass123!"),
                    must_change_password=False,
                )
            )
        w.db.session.commit()

        g.pop("_login_user", None)
        orig_hooks = list(w.app.before_request_funcs.get(None, []))

        def _clear_login():
            g.pop("_login_user", None)
            g.pop("_system_setting_cache", None)

        w.app.before_request_funcs[None] = [_clear_login, *orig_hooks]
        client = w.app.test_client()
        try:
            yield w, client
        finally:
            w.app.before_request_funcs[None] = orig_hooks


@pytest.mark.skipif(not _IS_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离环境运行")
def test_and_def_08_login_and_profile_capabilities_respect_role_and_rollout_without_widening():
    """AND-DEF-08：登录与个人中心按角色和真实 AI 灰度返回 capabilities，admin_only 下不为消 403 扩大授权。"""
    with _ctx() as (w, client):
        # 1. 默认 AI 灰度为 admin_only
        w.set_system_setting("ai_feature_global_enabled", "1")
        w.set_system_setting("ai_feature_rollout_mode", "admin_only")
        w.db.session.commit()

        def login_and_profile(role: str):
            r_login = client.post("/api/login", json={"username": f"b3_{role}", "password": "TestPass123!"})
            assert r_login.status_code == 200, (role, r_login.get_data(as_text=True))
            login_data = r_login.get_json()["data"]
            tok = login_data["token"]
            r_prof = client.get("/api/mobile/profile", headers={"Authorization": f"Bearer {tok}"})
            assert r_prof.status_code == 200, (role, r_prof.get_data(as_text=True))
            prof_data = r_prof.get_json()["data"]
            assert login_data["capabilities"] == prof_data["capabilities"]
            return tok, login_data["capabilities"]

        _, admin_caps = login_and_profile("admin")
        assert admin_caps["direct_inbound"] is True
        assert admin_caps["direct_outbound"] is True
        assert admin_caps["stocktake"] is True
        assert admin_caps["document_ocr"] is True
        assert admin_caps["object_recognize"] is True
        assert admin_caps["voice_out_draft"] is True
        assert admin_caps["assistant_chat"] is True

        wh_tok, wh_caps = login_and_profile("warehouse")
        assert wh_caps["direct_inbound"] is True
        assert wh_caps["direct_outbound"] is True
        assert wh_caps["stocktake"] is True
        # 核心红线：admin_only 灰度下仓管 AI 能力必须为 False，且后端仍 403 拒绝（不扩权）
        assert wh_caps["document_ocr"] is False
        assert wh_caps["object_recognize"] is False
        assert wh_caps["voice_out_draft"] is False
        assert wh_caps["assistant_chat"] is False
        r_chat = client.post(
            "/api/mobile/assistant_chat",
            headers={"Authorization": f"Bearer {wh_tok}"},
            json={"text": "查库存"},
        )
        assert r_chat.status_code == 403, r_chat.get_json()
        r_voice = client.post(
            "/api/mobile/voice_out_draft",
            headers={"Authorization": f"Bearer {wh_tok}"},
            json={"text": "领轴承 1个", "dry_run": True},
        )
        assert r_voice.status_code == 403, r_voice.get_json()

        for ro_role in ("production", "finance", "viewer"):
            _, ro_caps = login_and_profile(ro_role)
            assert ro_caps["direct_inbound"] is False
            assert ro_caps["direct_outbound"] is False
            assert ro_caps["stocktake"] is False
            assert ro_caps["opening_stock_edit"] is False
            assert ro_caps["assistant_chat"] is False

        _, pur_caps = login_and_profile("purchase")
        assert pur_caps["direct_inbound"] is False
        assert pur_caps["direct_outbound"] is False
        assert pur_caps["stocktake"] is False
        assert pur_caps["inbound_draft"] is False
        assert pur_caps["document_ocr"] is False  # admin_only 下仍关闭

        # 2. 切换 AI 灰度为 all：仓管与采购按各自真实业务角色动态开启对应 AI 能力，只读角色仍受限
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()

        _, wh_caps_all = login_and_profile("warehouse")
        assert wh_caps_all["document_ocr"] is True
        assert wh_caps_all["object_recognize"] is True
        assert wh_caps_all["voice_out_draft"] is True
        assert wh_caps_all["assistant_chat"] is True

        _, pur_caps_all = login_and_profile("purchase")
        assert pur_caps_all["inbound_draft"] is True
        assert pur_caps_all["document_ocr"] is True
        assert pur_caps_all["direct_inbound"] is False
        assert pur_caps_all["assistant_chat"] is False

        _, fin_caps_all = login_and_profile("finance")
        assert fin_caps_all["direct_inbound"] is False
        assert fin_caps_all["direct_outbound"] is False
        assert fin_caps_all["document_ocr"] is False
        assert fin_caps_all["assistant_chat"] is False
