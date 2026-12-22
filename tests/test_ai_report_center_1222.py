"""WMS-AI-THINK-001-FIX-CATALOG. Compare assistant and actual report center."""
import pytest
from flask import template_rendered, url_for, g
from flask_login import login_user
from ai.legacy import report_prices_visible, business_access
from ai.business_reads import _report_directory, business_read_response
from tests.test_ai_text_query_regressions import query_case
import app as w

@pytest.mark.parametrize('role', ['admin','warehouse','finance','purchase','sales','production'])
def test_visible_reports(query_case,role):
    user=query_case[1]
    user.role=role
    w.set_system_setting('ai_feature_rollout_mode','role')
    w.db.session.commit()
    with w.app.test_request_context('/report'):
        g.pop('_system_setting_cache',None)
        login_user(user)
        seen=[]
        def capture(sender,template,context,**kw):
            seen.extend(context.get('report_cards',[]))
        with template_rendered.connected_to(capture,w.app):
            w.app.view_functions['report']()
        assert seen
        response=_report_directory('系统有哪些报表').get_json()
        allowed=business_access() and (role=='admin' or role in getattr(w.app.view_functions['report_view'],'_required_roles',()))
        expected={url_for('report_view',report_type=r['report_type']):r['title'] for r in seen
                  if allowed and (r['report_type']!='purchase_price_analysis' or report_prices_visible())}
        actual={r['url']:r['label'] for r in response['actions']}
        assert actual==expected and len(actual)==len(response['actions'])
        assert list(actual) == list(expected)
        for link,title in expected.items():
            one=business_read_response('打开'+title, []).get_json()['actions']
            assert len(one)==1 and one[0]['url']==link,(title,one,link)

        if allowed:
            link = url_for('report_view', report_type='material_movement')
            direct = business_read_response('打开物料收发存汇总表', []).get_json()['actions']
            assert link not in actual and [x['url'] for x in direct] == [link]


@pytest.mark.parametrize('role', ['admin','sales'])
def test_similar_report_titles(query_case, role):
    user = query_case[1]
    user.role = role
    w.set_system_setting('ai_feature_rollout_mode', 'role')
    w.db.session.commit()
    with w.app.test_request_context('/report'):
        g.pop('_system_setting_cache', None)
        login_user(user)
        result = _report_directory('打开采购入库明细表').get_json()
        links = [a['url'] for a in result['actions']]
        assert links == (['/report/view/purchase_in_detail'] if role == 'admin' else [])
        assert '/report/view/in_detail' not in links


@pytest.mark.parametrize('stream', [False,True])
def test_open_report_by_name(query_case, stream):
    from tests.test_ai_text_query_regressions import ask
    for name,key in [('采购入库明细表','purchase_in_detail'),('物料收发存汇总表','material_movement'),
                     ('收发存汇总表','warehouse_monthly'),('库存台账','ledger')]:
        result=ask(query_case, '打开'+name, stream)
        assert [a['url'] for a in result['actions']] == ['/report/view/'+key]
