"""Account lifetime invariants in the isolated Flask/SQLite application."""
from datetime import date

import pytest

from tests.test_android_audit_batch2_20261203 import _ctx


def test_recreated_account_gets_a_new_database_owner_id_after_deleting_highest_row():
    with _ctx() as (w, client, ids):
        ids['login_web'](ids['admin_user_id'])
        form = dict(username='mobile_lifetime', password='TestPass123!', role='warehouse')
        assert client.post('/user/add', data=form).get_json()['status'] == 'success'
        original = w.User.query.filter_by(username=form['username']).one()
        original_id = original.id
        original.status = 'disabled'
        w.db.session.commit()
        assert client.post('/user/delete', json={'ids': [original_id]}).get_json()['status'] == 'success'
        # A business reset retains accounts and their retired IDs while clearing ordinary settings.
        w._bulk_delete_model_required(w.SystemSetting, 'settings')
        w.db.session.commit()
        assert client.post('/user/add', data=form).get_json()['status'] == 'success'
        assert w.User.query.filter_by(username=form['username']).one().id > original_id


def test_current_account_instance_is_stable_across_login_and_profile():
    with _ctx() as (w, client, ids):
        payload = {'username': 'b2_wh', 'password': 'TestPass123!'}
        login = client.post('/api/login', json=payload).get_json()['data']
        profile = client.get('/api/mobile/profile', headers={'Authorization': 'Bearer ' + login['token']}).get_json()['data']
        again = client.post('/api/login', json=payload).get_json()['data']['user']
        assert login['user'].get('account_instance')
        assert login['user']['account_instance'] == profile['account_instance'] == again['account_instance']


def test_historical_reused_row_number_is_not_an_account_lifetime():
    from datetime import datetime
    from types import SimpleNamespace
    from routes.native_api import _mobile_account_instance

    first = SimpleNamespace(id=41, created_at=datetime(2026, 10, 20, 8, 0))
    second = SimpleNamespace(id=41, created_at=datetime(2026, 10, 20, 8, 0, 0, 1))
    assert _mobile_account_instance(first) != _mobile_account_instance(second)
    assert _mobile_account_instance(SimpleNamespace(id=41, created_at=None)) is None


@pytest.mark.parametrize('case', ['unused', 'logged_in', 'historical_order'])
def test_delete_respects_document_history_and_revoked_token_cannot_follow_username(case):
    with _ctx() as (w, client, ids):
        ids['login_web'](ids['admin_user_id'])
        form = dict(username='lifetime-case', password='TestPass123!', role='warehouse')
        assert client.post('/user/add', data=form).get_json()['status'] == 'success'
        original = w.User.query.filter_by(username=form['username']).one()
        uid = original.id
        phone = w.app.test_client(use_cookies=False)
        credentials = dict(username=form['username'], password=form['password'])
        bearer = None
        if case != 'unused':
            login = phone.post('/api/login', json=credentials).get_json()['data']
            bearer = {'Authorization': 'Bearer ' + login['token']}
            assert phone.get('/api/mobile/profile', headers=bearer).get_json()['data']['id'] == uid
            assert w.ApiToken.query.filter_by(user_id=uid).count() == 1
        if case == 'historical_order':
            historical = w.InOrder(order_no='KEEP-IN-1', date=date.today(), warehouse='B仓',
                                   business_type='其他入库', status='pending', operator_id=uid)
            w.db.session.add(historical)
        original.status = 'disabled'
        w.db.session.commit()
        result = client.post('/user/delete', json={'ids': [uid]})
        if case == 'historical_order':
            assert result.status_code == 400 and '入库单' in result.get_json()['msg']
            assert w.db.session.get(w.User, uid).status == 'disabled'
            assert w.InOrder.query.one().operator_id == uid
            assert w.ApiToken.query.filter_by(user_id=uid).count() == 1
            assert phone.get('/api/mobile/profile', headers=bearer).status_code == 401
        else:
            assert result.status_code == 200 and result.get_json()['status'] == 'success'
            assert w.User.query.filter_by(id=uid).count() == w.ApiToken.query.filter_by(user_id=uid).count() == 0
            assert client.post('/user/add', data=form).get_json()['status'] == 'success'
            new_login = phone.post('/api/login', json=credentials).get_json()['data']
            assert new_login['user']['id'] != uid
            if bearer:
                assert phone.get('/api/mobile/profile', headers=bearer).status_code == 401
                assert new_login['user']['account_instance'] != login['user']['account_instance']
            new_bearer = {'Authorization': 'Bearer ' + new_login['token']}
            assert phone.get('/api/mobile/profile', headers=new_bearer).get_json()['data']['id'] == new_login['user']['id']
