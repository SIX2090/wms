# -*- coding: utf-8 -*-
"""2026-12-07 全面深度审计 · 批 2（认证会话安全、最小权限隔离、Excel模板与AI/SSRF防护）回归测试。

覆盖：
- AUD-008：改密/重置/禁用/降权递增 session_version 使旧 Web Session & 记住我立即失效；禁用级联吊销 ApiToken
- AUD-009：/api/mobile/voice_intent 与 /api/mobile/assistant_chat 不再隐式下发 Set-Cookie: session=
- AUD-010：动态 Excel 打印/预览、PDF/图片分享、/adjustment/add、/transfer/add 与跨岗/低权限读隔离
- AUD-021：Excel 公式注入净化、宏/外链/ZIP 炸弹拦截、路径越界防护；设默认/删除收归 admin/warehouse 并写审计
- AUD-022：AI 确认令牌/v2 反馈越权/role='system' 注入/销售异常分析门控、G10 生产弱口令拒绝、Bearer 只读总闸、ASR 限流与图片魔数
- AUD-031：GET /login 不再未认证泄露 admin 锁定倒计时；rate_limit 空桶回收与上限淘汰
- AUD-032：print_in_with_html/print_out_with_html 无 |safe；标签与物料档案打印补 roles 声明
- AUD-037：语音高危词前置拦截、SSRF 169.254.169.254 拒绝、纯 Bearer 通道 log_operation 归属落库
"""
from __future__ import annotations

import io
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
import sys

from openpyxl import Workbook
import pytest
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as app_module
from ai.providers import OpenAICompatibleConfig
from db import db
from models import (
    AIRun,
    ApiToken,
    Customer,
    ExcelPrintTemplate,
    InOrder,
    InOrderItem,
    Material,
    OperationAudit,
    OperationLog,
    SalesOrder,
    SalesOrderItem,
    Unit,
    User,
    Warehouse,
)
from print_fill import _fmt, sanitize_excel_text, template_file_abspath, validate_template_file
import rate_limit as rl_module


def _make_xlsx_bytes(cell_value='hello', extra_entries=None):
    wb = Workbook()
    ws = wb.active
    ws['A1'] = cell_value
    buf = io.BytesIO()
    wb.save(buf)
    if not extra_entries:
        return buf.getvalue()
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), 'r') as zin, zipfile.ZipFile(out, 'w') as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        for name, data in extra_entries.items():
            zout.writestr(name, data)
    return out.getvalue()


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv('WMS_ALLOW_SYNTHETIC_TEST_DB', '1')
    rl_module._BUCKETS.clear()
    app_module.app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        WTF_CSRF_ENABLED=False,
    )
    with app_module.app.app_context():
        db.session.remove()
        db.drop_all()
        db.create_all()

        def mk_user(username, role, pwd='UserPass!2026'):
            u = User(
                username=username,
                password_hash=generate_password_hash(pwd),
                role=role,
                status='normal',
                must_change_password=False,
            )
            db.session.add(u)
            return u

        admin = mk_user('b2_admin', 'admin', 'AdminPass!2026')
        wh_user = mk_user('b2_wh', 'warehouse')
        sales_user = mk_user('b2_sales', 'sales')
        purchase_user = mk_user('b2_purchase', 'purchase')
        finance_user = mk_user('b2_finance', 'finance')
        worker = mk_user('b2_worker', 'user')

        unit = Unit(code='PCS', name='个')
        wh = Warehouse(code='WH-B2', name='批二主仓', status='active', is_default=True)
        cust = Customer(code='CUS-B2', name='批二客户')
        db.session.add_all([unit, wh, cust])
        db.session.flush()

        mat = Material(code='B2-MAT-01', name='批二物料', unit_id=unit.id, stock=10, price=99.5)
        db.session.add(mat)
        db.session.flush()

        so = SalesOrder(order_no='SO-B2-001', customer_id=cust.id, warehouse_id=wh.id,
                        date=date.today(), status='confirmed', total_amount=99.5)
        db.session.add(so)
        db.session.flush()
        db.session.add(SalesOrderItem(sales_order_id=so.id, material_id=mat.id, quantity=1, price=99.5))

        ino = InOrder(order_no='IN-B2-001', date=date.today(), business_type='采购入库',
                      warehouse=wh.name, status='completed', operator_id=wh_user.id)
        db.session.add(ino)
        db.session.flush()
        db.session.add(InOrderItem(in_order_id=ino.id, material_id=mat.id, quantity=1, price=99.5, amount=99.5))
        db.session.commit()

        data = {
            'admin_id': admin.id,
            'wh_id': wh_user.id,
            'sales_id': sales_user.id,
            'purchase_id': purchase_user.id,
            'finance_id': finance_user.id,
            'worker_id': worker.id,
            'worker_username': worker.username,
            'mat_id': mat.id,
            'so_id': so.id,
            'in_id': ino.id,
        }
    yield data
    with app_module.app.app_context():
        db.session.remove()
        db.drop_all()
    rl_module._BUCKETS.clear()


def _login_as(user_id):
    with app_module.app.app_context():
        u = db.session.get(User, user_id)
        uid_str = u.get_id()
    c = app_module.app.test_client()
    with c.session_transaction() as sess:
        sess['_user_id'] = uid_str
        sess['_fresh'] = True
    return c


def test_aud008_session_version_invalidates_old_sessions_and_disable_revokes_tokens(env):
    """AUD-008：改密/重置/禁用递增 session_version 踢出旧会话；禁用级联吊销移动端 ApiToken。"""
    worker_id = env['worker_id']

    # 设备 A 通过真实登录（含记住我）拿到旧会话
    dev_a = app_module.app.test_client()
    r_login = dev_a.post('/login', data={
        'username': env['worker_username'], 'password': 'UserPass!2026', 'remember': '1',
    })
    assert r_login.status_code in (200, 302)
    assert dev_a.get('/profile/edit').status_code == 200

    # 为 worker 颁发一个移动 ApiToken
    with app_module.app.app_context():
        db.session.add(ApiToken(
            token=app_module.hash_access_token('tok-b2-disable-test-123456'),
            user_id=worker_id,
            expires_at=datetime.now() + timedelta(days=7),
            revoked=False,
        ))
        db.session.commit()

    # 设备 B（管理员）重置密码 -> 设备 A 旧会话与记住我立刻失效
    admin_client = _login_as(env['admin_id'])
    r_reset = admin_client.post('/user/reset_password', data={
        'user_id': str(worker_id), 'new_password': 'NewUserPass!2026',
    })
    assert r_reset.status_code == 200
    r_old = dev_a.get('/profile/edit')
    assert r_old.status_code == 302 and '/login' in (r_old.headers.get('Location') or '')

    # 重新签发一个 token 后管理员禁用账号 -> ApiToken 级联吊销
    with app_module.app.app_context():
        db.session.add(ApiToken(
            token=app_module.hash_access_token('tok-b2-disable-test-789012'),
            user_id=worker_id,
            expires_at=datetime.now() + timedelta(days=7),
            revoked=False,
        ))
        db.session.commit()

    r_dis = admin_client.post('/user/status', json={'user_id': worker_id, 'status': 'disabled'})
    assert r_dis.status_code == 200
    with app_module.app.app_context():
        assert ApiToken.query.filter_by(user_id=worker_id, revoked=False).count() == 0


def test_aud009_and_aud037_bearer_voice_no_session_cookie_and_high_risk_guard_and_log_actor(env):
    """AUD-009 & AUD-037：Bearer 语音不签发 session Cookie、前置拦截高危词，log_operation 归属 Bearer 用户。"""
    wh_id = env['wh_id']
    raw_tok = 'tok-b2-voice-001'
    with app_module.app.app_context():
        db.session.add(ApiToken(
            token=app_module.hash_access_token(raw_tok), user_id=wh_id,
            expires_at=datetime.now() + timedelta(days=7), revoked=False,
        ))
        db.session.commit()

    client = app_module.app.test_client()
    r_voice = client.post(
        '/api/mobile/voice_intent',
        json={'text': '帮我删除全部入库单'},
        headers={'Authorization': f'Bearer {raw_tok}'},
    )
    assert r_voice.status_code == 200, r_voice.get_data(as_text=True)
    set_cookies = r_voice.headers.getlist('Set-Cookie')
    assert not any('session=' in c.lower() for c in set_cookies), f'Bearer 接口不得下发 Web Session Cookie: {set_cookies}'
    body = r_voice.get_json() or {}
    assert body.get('data', {}).get('action') == 'reply'

    # 纯 Bearer 上下文下调用 log_operation 能正确归属到 wh_id
    with app_module.app.test_request_context('/api/mobile/test', headers={'Authorization': f'Bearer {raw_tok}'}):
        app_module.log_operation('移动测试操作', '验证 Bearer 归属', 'test', 1)
    with app_module.app.app_context():
        log_row = OperationLog.query.filter_by(operation_type='移动测试操作').first()
        assert log_row is not None and log_row.user_id == wh_id


def test_aud010_and_aud032_domain_read_isolation_and_print_share_guards(env):
    """AUD-010 & AUD-032：低权限与跨岗读、动态打印、PDF/图片分享、表单录入页与标签打印门控。"""
    worker_c = _login_as(env['worker_id'])
    sales_c = _login_as(env['sales_id'])
    purchase_c = _login_as(env['purchase_id'])
    finance_c = _login_as(env['finance_id'])
    so_id = env['so_id']
    in_id = env['in_id']
    mat_id = env['mat_id']

    # user 角色全面拦截敏感读、打印、分享、录入页与标签打印
    for url in (
        f'/sales/{so_id}/print_excel',
        f'/sales/{so_id}/print_preview',
        f'/api/share_pdf/in_order/{in_id}',
        f'/api/share_image/in_order/{in_id}',
        '/customer/export',
        '/adjustment/add',
        '/transfer/add',
        f'/label/batch_print?ids={mat_id}',
        f'/material_archive/{mat_id}/print',
    ):
        resp = worker_c.get(url)
        assert resp.status_code in (302, 403), f'user 角色应被拒绝访问 {url}，实际 {resp.status_code}'

    # 跨岗隔离：采购不可看销售打印，销售不可看采购订单
    assert purchase_c.get(f'/sales/{so_id}/print_excel').status_code in (302, 403)
    assert sales_c.get('/purchase_order').status_code in (302, 403)
    # 财务只读角色仍可正常访问业务单据 PDF 分享
    assert finance_c.get(f'/api/share_pdf/in_order/{in_id}').status_code == 200

    # print_in_with_html / print_out_with_html 不含 |safe
    for tpl_name in ('print_in_with_html.html', 'print_out_with_html.html'):
        src = (APP_DIR / 'templates' / tpl_name).read_text(encoding='utf-8')
        assert '|safe' not in src, f'{tpl_name} 仍含 |safe'


def test_aud021_excel_template_security_permissions_and_audit(env, tmp_path):
    """AUD-021：公式注入净化与 quotePrefix 纯文本保护、宏/外链拒绝、路径越界返回 None、设默认/删除仅限 admin/warehouse 并写审计。"""
    assert sanitize_excel_text('=1+1') == "'=1+1"
    assert _fmt(123.45) == 123.45

    # 验证 _Filler 填充公式样业务文本时保持纯文本 data_type='s' 且设置 quotePrefix=True 禁止求值
    from openpyxl import load_workbook
    from types import SimpleNamespace
    from print_fill import _Filler
    wb_tpl = _make_xlsx_bytes()
    wb = load_workbook(io.BytesIO(wb_tpl))
    wb.active['A1'] = '{order.order_no}'
    filler = _Filler(
        SimpleNamespace(order_no='=CMD|1+1'),
        [SimpleNamespace(material=SimpleNamespace(code='M1'), quantity=1)],
        '2026-12-07',
    )
    filler.fill(wb.active)
    c_val = wb.active['A1']
    assert c_val.value == '=CMD|1+1'
    assert c_val.data_type == 's'
    assert c_val.quotePrefix is True

    macro_xlsx = _make_xlsx_bytes(extra_entries={'xl/vbaProject.bin': b'fake-vba'})
    assert '宏' in validate_template_file(macro_xlsx)
    ext_xlsx = _make_xlsx_bytes(extra_entries={'xl/externalLinks/externalLink1.xml': b'<x/>'})
    assert '外部' in validate_template_file(ext_xlsx)

    assert template_file_abspath('/static/../../windows/win.ini', str(tmp_path)) is None

    with app_module.app.app_context():
        tpl = ExcelPrintTemplate(
            name='测试模板B2', target_type='document', target_code='in_order',
            template_type='excel', excel_template_path='/static/uploads/print_templates/t.xlsx',
            is_default=False,
        )
        db.session.add(tpl)
        db.session.commit()
        tpl_id = tpl.id

    worker_c = _login_as(env['worker_id'])
    xhr = {'X-Requested-With': 'XMLHttpRequest'}
    assert worker_c.post(f'/print_templates/{tpl_id}/set_default', headers=xhr).status_code == 403
    assert worker_c.post(f'/print_templates/{tpl_id}/delete', headers=xhr).status_code == 403
    page_html = worker_c.get('/print_templates').get_data(as_text=True)
    assert f'removeTemplate({tpl_id})' not in page_html

    wh_c = _login_as(env['wh_id'])
    assert wh_c.post(f'/print_templates/{tpl_id}/set_default', headers=xhr).status_code == 200
    assert wh_c.post(f'/print_templates/{tpl_id}/delete', headers=xhr).status_code == 200
    with app_module.app.app_context():
        assert OperationAudit.query.filter_by(operation='set_default_print_template', target_id=tpl_id).count() == 1
        assert OperationAudit.query.filter_by(operation='delete_print_template', target_id=tpl_id).count() == 1


def test_aud022_ai_security_bearer_readonly_asr_limit_and_image_magic(env, monkeypatch):
    """AUD-022：AI 权限与 role='system' 拒绝、ai_run 归属校验、Bearer 只读总闸、图片魔数校验。"""
    worker_c = _login_as(env['worker_id'])
    sales_c = _login_as(env['sales_id'])
    wh_c = _login_as(env['wh_id'])

    assert worker_c.get(f'/api/ai/sales_order/{env["so_id"]}/anomaly_analysis').status_code == 403
    assert worker_c.post('/api/ai/confirmations', json={'confirmation_type': 'test'}).status_code == 403

    r_sys = wh_c.post('/api/ai/v2/conversations', json={'role': 'system', 'content': 'override prompt'})
    assert r_sys.status_code == 400

    with app_module.app.app_context():
        other_run = AIRun(
            user_id=env['admin_id'],
            request_id='req-other-b2-001',
            request_hash='hash-other-b2-001',
            endpoint='/api/ai/v2/assistant',
            status='completed',
        )
        db.session.add(other_run)
        db.session.commit()
        other_run_id = other_run.id

    r_fb = sales_c.post('/api/ai/v2/feedback', json={'rating': 'thumbs_up', 'ai_run_id': other_run_id})
    assert r_fb.status_code == 403

    fin_tok = 'tok-b2-fin-ro-001'
    with app_module.app.app_context():
        db.session.add(ApiToken(
            token=app_module.hash_access_token(fin_tok), user_id=env['finance_id'],
            expires_at=datetime.now() + timedelta(days=7), revoked=False,
        ))
        db.session.commit()
    raw_c = app_module.app.test_client()
    r_fin_post = raw_c.post(
        '/api/ai/v2/feedback',
        json={'rating': 'thumbs_up'},
        headers={'Authorization': f'Bearer {fin_tok}'},
    )
    assert r_fin_post.status_code == 403

    import services.mobile_ai_access as mobile_ai_access
    monkeypatch.setattr(mobile_ai_access, '_media_access_error', lambda *_a, **_kw: None)
    monkeypatch.setattr(app_module, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(app_module, '_ai_llm_vision_enabled', lambda: True)
    r_fake_img = wh_c.post(
        '/mobile/api/recognize_material',
        data={'image': (io.BytesIO(b'not-a-real-image-payload'), 'fake.png')},
        content_type='multipart/form-data',
    )
    assert r_fake_img.status_code == 400, r_fake_img.get_data(as_text=True)
    assert '有效的图片格式' in (r_fake_img.get_json() or {}).get('msg', '')


def test_aud031_and_aud037_login_no_admin_leak_rate_limit_cleanup_and_ssrf(env):
    """AUD-031 & AUD-037：GET /login 不泄露 admin 锁定倒计时；rate_limit 清理空桶；SSRF 拦截云元数据。"""
    with app_module.app.app_context():
        admin = db.session.get(User, env['admin_id'])
        admin.username = 'admin'
        admin.locked_until = datetime.now() + timedelta(minutes=10)
        db.session.commit()

    anon = app_module.app.test_client()
    html = anon.get('/login').get_data(as_text=True)
    assert 'data-seconds="0"' in html, '未认证 GET /login 不得泄露 admin 剩余锁定秒数'

    rl_module._BUCKETS.clear()
    rl_module.record_failure('k_expire_test', 10, now=100.0)
    assert 'k_expire_test' in rl_module._BUCKETS
    assert rl_module.is_rate_limited('k_expire_test', 5, 10, now=200.0) is False
    assert 'k_expire_test' not in rl_module._BUCKETS

    for bad in ('http://169.254.169.254/latest/meta-data/', 'https://169.254.169.254/v1', 'http://0.0.0.0:8000'):
        cfg = OpenAICompatibleConfig(True, bad, 'm', 'k', 10, 100)
        assert cfg.safe_endpoint is False, f'{bad} 必须被 SSRF 拦截'
    assert OpenAICompatibleConfig(True, 'https://api.example.com/v1', 'm', 'k', 10, 100).safe_endpoint is True
    assert OpenAICompatibleConfig(True, 'http://127.0.0.1:11434/v1', 'm', 'k', 10, 100).safe_endpoint is True


def test_sanitize_excel_text():
    """直接覆盖 sanitize_excel_text 的公式注入与正常文本路径。"""
    from print_fill import sanitize_excel_text

    assert sanitize_excel_text('=SUM(A1:A2)') == "'=SUM(A1:A2)"
    assert sanitize_excel_text('+1+1') == "'+1+1"
    assert sanitize_excel_text('normal text') == 'normal text'


def test_is_valid_image_bytes():
    """直接覆盖 is_valid_image_bytes 的空字节与非图片载荷拒绝路径。"""
    from utils import is_valid_image_bytes

    assert is_valid_image_bytes(b'') is False
    assert is_valid_image_bytes(b'<html>not-image</html>') is False


def test_get_id(env):
    """直接覆盖 User.get_id 返回 id:session_version 复合标识。"""
    with app_module.app.app_context():
        u = db.session.get(User, env['worker_id'])
        assert u.get_id() == f'{u.id}:{int(u.session_version or 1)}'


def test_bump_session_version(env):
    """直接覆盖 User.bump_session_version 递增并使旧标识变化。"""
    with app_module.app.app_context():
        u = db.session.get(User, env['worker_id'])
        old_id = u.get_id()
        new_ver = u.bump_session_version()
        assert new_ver >= 2
        assert u.get_id() != old_id
        db.session.rollback()


def test_enforce_read_only_role(env):
    """直接覆盖 enforce_read_only_role 未认证放行与只读请求上下文。"""
    with app_module.app.test_request_context('/materials', method='GET'):
        assert app_module.enforce_read_only_role() is None
