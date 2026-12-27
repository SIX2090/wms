# -*- coding: utf-8 -*-
"""AUD-006 回归测试：AI 草稿幂等并发 CAS、同事务提交与相同微信文字重复到货策略。

覆盖：
1. 首次双击 / 断网重试：返回原草稿，业务草稿表仅 1 张；
2. failed 后重试 CAS 与租约超时接管 CAS：仅 1 方获得槽位；
3. 超时后旧请求与新请求同时返回：旧请求 CAS 失败自动回滚多余草稿并返回新请求单号，业务表仍仅 1 张；
4. 同一条通知隔天补传（原消息 ID 或同 document_job_id）：仍返回原草稿，仅 1 张；
5. 同日两次独立到货（纯粘贴完全相同文字）：命中同内容时让经办人二选一，勾选“作为新到货建稿”后共 2 张。
"""
from __future__ import annotations

import ast
import contextlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests.audit_memory import ISOLATED_MEMORY, audit_app_context

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
APP_PY = APP_DIR / 'app.py'
IDEMP_PY = APP_DIR / 'ai' / 'draft_idempotency.py'
CONFIRM_TPL = APP_DIR / 'templates' / 'ai_document_confirm.html'


def test_aud006_idempotency_cas_and_same_content_choice_contracts_ast():
    """Part A（离线契约）：核对 CAS 条件更新、单事务提交、业务身份键及确认页二选一控件。"""
    idemp_src = IDEMP_PY.read_text(encoding='utf-8')
    assert 'claim_stamp' in idemp_src
    assert 'expected_updated_at' in idemp_src
    assert 'commit: bool = True' in idemp_src
    assert 'def load_completed_replay(' in idemp_src
    assert 'synchronize_session=False' in idemp_src

    app_src = APP_PY.read_text(encoding='utf-8')
    tree = ast.parse(app_src)
    exposed = {a.name for n in tree.body if isinstance(n, ast.ImportFrom)
               and n.module == 'assembly.assistant_api' for a in n.names if not a.asname}
    assert {'_ai_draft_identity_extra', '_ai_commit_draft_with_idempotency',
            '_ai_find_completed_draft_by_external_message_id', '_ai_find_same_content_draft'} <= exposed
    assistant = (APP_DIR / 'assembly/assistant_api.py').read_text(encoding='utf-8')
    tree.body.extend(ast.parse(assistant).body)
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    key_name = '_ai_draft_identity_extra'
    keys = ast.parse((APP_DIR / 'ai/documents/draft_keys.py').read_bytes())
    assert [n.name for n in keys.body if isinstance(n, ast.FunctionDef) and n.name == key_name] == [key_name]
    assert key_name not in funcs
    assert any(
        isinstance(n, ast.ImportFrom) and n.module == 'ai.documents.draft_keys'
        and any(a.name == key_name and (a.asname or a.name) == key_name for a in n.names)
        for n in tree.body
    )
    commit_tree = ast.parse((APP_DIR / 'ai/documents/draft_commit.py').read_bytes())
    assert '_ai_commit_draft_with_idempotency' in {n.name for n in commit_tree.body if isinstance(n, ast.FunctionDef)}
    assert 'from ai.documents.draft_commit import _ai_commit_draft_with_idempotency' in assistant
    references = ast.parse((APP_DIR / 'ai/documents/draft_references.py').read_bytes())
    for name in (
        '_ai_find_completed_draft_by_external_message_id',
        '_ai_find_same_content_draft',
    ):
        assert name not in funcs
        assert [n.name for n in references.body if isinstance(n, ast.FunctionDef) and n.name == name] == [name]
        assert any(
            isinstance(n, ast.ImportFrom) and n.module == 'ai.documents.draft_references'
            and any(a.name == name and (a.asname or a.name) == name for a in n.names)
            for n in tree.body
        ), f'缺少函数 {name}'

    receipt_src = (APP_DIR / 'ai/documents/receipt_issue_drafts.py').read_text(encoding='utf-8')
    in_draft, = [n for n in ast.walk(ast.parse(receipt_src))
                 if isinstance(n, ast.FunctionDef) and n.name == '_ai_create_in_order_draft']
    in_draft_src = ast.get_source_segment(receipt_src, in_draft) or ''
    assert '_ai_draft_identity_extra(' in in_draft_src
    assert '_ai_commit_draft_with_idempotency(' in in_draft_src

    route_src = (APP_PY.parent / 'routes/ai_document_confirmation.py').read_text(encoding='utf-8')
    confirm, = (n for n in ast.walk(ast.parse(route_src))
                if isinstance(n, ast.FunctionDef) and n.name == 'ai_document_confirm')
    confirm_src = ast.get_source_segment(route_src, confirm) or ''
    assert 'confirm_new_arrival' in confirm_src
    assert '_ai_find_same_content_draft(' in confirm_src

    tpl_src = CONFIRM_TPL.read_text(encoding='utf-8')
    assert 'sameContentDraftAlert' in tpl_src
    assert '查看原草稿' in tpl_src
    assert 'confirm_new_arrival' in tpl_src


@contextlib.contextmanager
def _isolated_ctx():
    from scripts.verify_db_guard import require_isolated_test_runtime
    require_isolated_test_runtime()
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    import app as w
    from werkzeug.security import generate_password_hash

    with audit_app_context(w):
        w.db.drop_all()
        w.db.create_all()
        wh = w.Warehouse(code='WH-AI', name='主仓', is_default=True, status='active')
        unit = w.Unit(code='SET', name='套')
        cat = w.MaterialCategory(code='CAT', name='轴承类')
        sup = w.Supplier(code='SUP-XD', name='鑫达')
        user = w.User(
            username='admin', password_hash=generate_password_hash('Admin@2026'),
            role='admin', must_change_password=False,
        )
        w.db.session.add_all([wh, unit, cat, sup, user])
        w.db.session.flush()
        mat = w.Material(
            code='B-6204', name='轴承', spec='6204',
            category_id=cat.id, unit_id=unit.id, supplier_id=sup.id, stock=0, price=10,
        )
        w.db.session.add(mat)
        w.set_system_setting('ai_feature_rollout_mode', 'all')
        w.set_system_setting('ai_feature_global_enabled', '1')
        w.set_system_setting('ai_feature_drafts_enabled', '1')
        w.db.session.commit()

        from ai import rate_guard
        from ai.history import _AI_CHAT_HISTORY, _CHANNEL_CONVERSATION
        rate_guard.reset()
        _AI_CHAT_HISTORY.clear()
        _CHANNEL_CONVERSATION.clear()

        def _client():
            c = w.app.test_client()
            with c.session_transaction() as sess:
                sess['_user_id'] = user.get_id()
                sess['_fresh'] = True
            return c

        try:
            yield w, _client, {'wh_id': wh.id, 'mat_id': mat.id, 'user_id': user.id}
        finally:
            rate_guard.reset()
            _AI_CHAT_HISTORY.clear()
            _CHANNEL_CONVERSATION.clear()
            w.db.session.remove()


@pytest.mark.skipif(not ISOLATED_MEMORY, reason='Flask+SQLite 集成验证需要项目隔离内存库')
def test_aud006_cas_failed_retry_and_stale_lease_old_vs_new_request():
    """验证 failed 重试 CAS、租约超时接管后旧请求醒来提交被拦截且自动回滚多余草稿。"""
    from ai.draft_idempotency import DRAFT_STATUS_FAILED, DRAFT_STATUS_PROCESSING

    with _isolated_ctx() as (w, _make_client, ids):
        svc = w._ai_draft_idempotency()
        bkey = {'external_message_id': 'wx-race-001', 'items': [[ids['mat_id'], 10.0]]}

        # 1) failed 状态模拟两方抢占：第一方成功抢占后，第二方再抢占必须失败（不可同时拿到槽位）
        s0 = svc.acquire(
            capability='in_order_draft', source='text',
            business_fields=bkey, draft_type='in_order', user_id=ids['user_id'],
        )
        assert s0.acquired is True
        svc.fail(s0.record, '模拟首次网络中断')
        assert w.db.session.get(w.AIDraftIdempotency, s0.record.id).status == DRAFT_STATUS_FAILED

        s_retry_1 = svc.acquire(
            capability='in_order_draft', source='text',
            business_fields=bkey, draft_type='in_order', user_id=ids['user_id'],
        )
        s_retry_2 = svc.acquire(
            capability='in_order_draft', source='text',
            business_fields=bkey, draft_type='in_order', user_id=ids['user_id'],
        )
        assert s_retry_1.acquired is True
        assert s_retry_2.acquired is False and '处理中' in s_retry_2.conflict_reason

        # 2) 超时后新请求接管并完成，随后旧请求带着过期 claim_stamp 尝试同事务提交 -> 自动回滚并返新单号
        stale_slot = s_retry_1
        stale_stamp = stale_slot.claim_stamp
        # 把数据库里的 updated_at 拨回 2 小时前，模拟旧请求卡住超时
        old_time = datetime.now() - timedelta(hours=2)
        w.db.session.query(w.AIDraftIdempotency).filter_by(id=stale_slot.record.id).update(
            {'updated_at': old_time}, synchronize_session=False
        )
        w.db.session.commit()
        # 模拟旧请求内存仍持有过期前的 claim_stamp
        stale_slot.claim_stamp = old_time

        # 新请求接管超时租约
        new_slot = svc.acquire(
            capability='in_order_draft', source='text',
            business_fields=bkey, draft_type='in_order', user_id=ids['user_id'],
        )
        assert new_slot.acquired is True
        assert new_slot.claim_stamp != stale_slot.claim_stamp

        with w.app.test_request_context('/'):
            # 新请求先建单并同事务原子完成
            new_order = w.InOrder(
                order_no='PI-NEW-001', date=datetime.now().date(), business_type='采购入库',
                warehouse='主仓', status='pending', operator_id=ids['user_id'],
            )
            w.db.session.add(new_order)
            w.db.session.flush()
            new_resp_payload = {'order_no': new_order.order_no, 'url': f'/in_order/{new_order.id}', 'items': []}
            res_new, err_new = w._ai_commit_draft_with_idempotency(
                new_slot, draft_type='in_order', draft_id=new_order.id,
                draft_no=new_order.order_no, response=new_resp_payload,
            )
            assert err_new is None and res_new['order_no'] == 'PI-NEW-001'

            # 旧请求醒来：先 flush 一张草稿，再调用 _ai_commit_draft_with_idempotency
            old_order = w.InOrder(
                order_no='PI-STALE-DUP', date=datetime.now().date(), business_type='采购入库',
                warehouse='主仓', status='pending', operator_id=ids['user_id'],
            )
            w.db.session.add(old_order)
            w.db.session.flush()
            old_resp_payload = {'order_no': old_order.order_no, 'url': f'/in_order/{old_order.id}', 'items': []}
            res_old, err_old = w._ai_commit_draft_with_idempotency(
                stale_slot, draft_type='in_order', draft_id=old_order.id,
                draft_no=old_order.order_no, response=old_resp_payload,
            )
            # 旧请求必须自动回滚 PI-STALE-DUP，并拿到与新请求相同的单号 PI-NEW-001
            assert err_old is None
            assert res_old['order_no'] == 'PI-NEW-001'

        w.db.session.expire_all()
        all_orders = w.InOrder.query.all()
        assert len(all_orders) == 1
        assert all_orders[0].order_no == 'PI-NEW-001'


@pytest.mark.skipif(not ISOLATED_MEMORY, reason='Flask+SQLite 集成验证需要项目隔离内存库')
def test_aud006_wechat_same_notice_next_day_retry_vs_two_independent_arrivals(monkeypatch):
    """验证“同一通知隔天重试仍为 1 张”和“同日两次独立到货共 2 张”（核对真实 InOrder 表）。"""
    with _isolated_ctx() as (w, make_client, ids):
        for name in ('_ai_call_llm_intent', '_ai_llm_parse_stock_intent', '_voice_llm_chat', '_ai_call_llm_chat'):
            monkeypatch.setattr(w, name, lambda *args, **kwargs: None)
        text = '明天发鑫达 6204 轴承 100 套'

        def _extract_confirm_url(chat_json):
            for act in (chat_json.get('actions') or []):
                u = act.get('url') or ''
                if '/ai/document_confirm/' in u:
                    return u
            return None

        # === 场景 1：带稳定原消息 ID 的同一通知，首次建稿 + 隔天重试仍为 1 张 ===
        c1 = make_client()
        r_chat1 = c1.post('/api/ai/warehouse_assistant', json={
            'message': text,
            'request_id': 'req-wx-1',
        }, headers={'X-WMS-Message-Id': 'wx-msg-1001'})
        assert r_chat1.status_code == 200, r_chat1.get_json()
        confirm_url_1 = _extract_confirm_url(r_chat1.get_json())
        assert confirm_url_1, r_chat1.get_json()

        r_post1 = c1.post(confirm_url_1, data={
            'row_count': '1',
            'use_row_0': '1',
            'material_id_0': str(ids['mat_id']),
            'quantity_0': '100',
            'inbound_business_type': 'purchase_in', 'header_supplier': '鑫达',
        })
        assert r_post1.status_code == 302
        first_location = r_post1.headers['Location']
        assert '/in_order/' in first_location

        # 双击同一 confirmation_token（token 已从 session 移除）-> 仍导向原草稿而非重造
        r_double = c1.post(confirm_url_1, data={
            'row_count': '1', 'use_row_0': '1',
            'material_id_0': str(ids['mat_id']), 'quantity_0': '100',
            'inbound_business_type': 'purchase_in', 'header_supplier': '鑫达',
        })
        assert r_double.status_code == 302
        assert r_double.headers['Location'] == first_location

        w.db.session.expire_all()
        assert w.InOrder.query.count() == 1
        first_order_no = w.InOrder.query.first().order_no
        identity = json.loads(w.AIDraftIdempotency.query.one().business_key)
        assert identity['external_message_id'] == 'wx-msg-1001'

        # 将幂等记录与任务时间拨回昨天，模拟“隔天补传同一条微信通知（同一原消息 ID）”
        yesterday = datetime.now() - timedelta(days=1)
        w.db.session.query(w.AIDraftIdempotency).update(
            {'created_at': yesterday, 'updated_at': yesterday, 'completed_at': yesterday},
            synchronize_session=False,
        )
        w.db.session.query(w.AIDocumentJob).update(
            {'created_at': yesterday, 'updated_at': yesterday},
            synchronize_session=False,
        )
        w.db.session.commit()

        c2 = make_client()
        r_next_day = c2.post('/api/ai/warehouse_assistant', json={
            'message': text,
            'request_id': 'req-wx-1-nextday',
        }, headers={'X-WMS-Message-Id': 'wx-msg-1001'})
        assert r_next_day.status_code == 200
        body_next_day = r_next_day.get_json()
        assert first_order_no in (body_next_day.get('reply') or ''), body_next_day
        assert _extract_confirm_url(body_next_day) is None
        w.db.session.expire_all()
        assert w.InOrder.query.count() == 1

        # === 场景 2：同一天两次独立到货（无原消息 ID、纯粘贴完全相同文字）共 2 张 ===
        c3 = make_client()
        r_paste = c3.post('/api/ai/warehouse_assistant', json={
            'message': text,
            'request_id': 'req-wx-2-independent',
        })
        assert r_paste.status_code == 200
        body_paste = r_paste.get_json()
        # 必须提示已有原草稿并提供“查看原草稿”与确认入口
        action_labels = [a.get('label') or '' for a in (body_paste.get('actions') or [])]
        assert any('查看原草稿' in lbl for lbl in action_labels), action_labels
        confirm_url_2 = _extract_confirm_url(body_paste)
        assert confirm_url_2, body_paste

        # 打开确认页可见“查看原草稿”和“confirm_new_arrival”勾选项
        r_get2 = c3.get(confirm_url_2)
        assert r_get2.status_code == 200
        html2 = r_get2.get_data(as_text=True)
        assert first_order_no in html2 and 'confirm_new_arrival' in html2

        # 未勾选 confirm_new_arrival 直接提交 -> 拦截并保留确认页，草稿数仍为 1
        r_block2 = c3.post(confirm_url_2, data={
            'row_count': '1', 'use_row_0': '1',
            'material_id_0': str(ids['mat_id']), 'quantity_0': '100',
            'inbound_business_type': 'purchase_in', 'header_supplier': '鑫达',
        })
        assert r_block2.status_code == 200
        assert '确认本次为新的独立到货' in r_block2.get_data(as_text=True)
        w.db.session.expire_all()
        assert w.InOrder.query.count() == 1

        # 经办人明确勾选 confirm_new_arrival=1 作为新到货建稿 -> 成功建出第 2 张独立草稿！
        r_ok2 = c3.post(confirm_url_2, data={
            'row_count': '1', 'use_row_0': '1',
            'material_id_0': str(ids['mat_id']), 'quantity_0': '100',
            'inbound_business_type': 'purchase_in', 'header_supplier': '鑫达',
            'confirm_new_arrival': '1',
        })
        assert r_ok2.status_code == 302
        assert r_ok2.headers['Location'] != first_location
        w.db.session.expire_all()
        orders = w.InOrder.query.order_by(w.InOrder.id.asc()).all()
        assert len(orders) == 2
        assert orders[0].order_no != orders[1].order_no
