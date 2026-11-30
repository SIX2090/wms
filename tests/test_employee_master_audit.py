import pytest
from werkzeug.security import generate_password_hash

from app import Department, Employee, User, app, db


@pytest.fixture
def employee_client(monkeypatch):
    monkeypatch.setitem(app.config, 'TESTING', True)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    with app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.drop_all()
        db.create_all()
        user = User(username='synthetic-master-admin', role='admin',
                    password_hash=generate_password_hash('synthetic-only'))
        original = Department(code='SYN-A', name='模拟甲部门')
        replacement = Department(code='SYN-B', name='模拟乙部门')
        db.session.add_all((user, original, replacement))
        db.session.flush()
        employee = Employee(code='SYN-EMP', name='模拟员工', position='原职位',
                            phone='10000000', department_id=original.id)
        db.session.add(employee)
        db.session.commit()
        user_id, employee_id = user.id, employee.id
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user_id)
        session['_fresh'] = True
    yield client, employee_id
    with app.app_context():
        db.session.remove()
        db.drop_all()


def test_employee_add_replays_id_and_number(employee_client):
    client, _ = employee_client
    data = {'name': '合成同名员工', 'code': ''}
    rejected = client.post('/employee/add', data={'code': ''},
                           headers={'X-Idempotency-Key': 'synthetic-one'})
    assert rejected.status_code == 400
    first = client.post('/employee/add', data=data,
                        headers={'X-Idempotency-Key': 'synthetic-one'})
    replay = client.post('/employee/add', data=data,
                         headers={'X-Idempotency-Key': 'synthetic-one'})
    another = client.post('/employee/add', data=data,
                          headers={'X-Idempotency-Key': 'synthetic-two'})
    assert first.status_code == replay.status_code == another.status_code == 200
    assert first.json == replay.json
    assert first.json['id'] != another.json['id']
    assert first.json['code'] != another.json['code']
    with app.app_context():
        employees = Employee.query.filter_by(name=data['name']).all()
        assert {e.id: e.code for e in employees} == {
            reply.json['id']: reply.json['code'] for reply in (first, another)
        }
