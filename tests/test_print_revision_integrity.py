"""Real template editor requests, including partial reads and post-save audit failure."""
import builtins
import io

import pytest

from routes import print_template_editor as editor
from tests.test_print_template_save_retry import client, _grid_write, _upload_template


@pytest.mark.parametrize('read', [True, False])
def test_partial_template_revision_is_never_accepted(client, read, monkeypatch):
    key = _upload_template(client)
    url = f'/in_order_print_template/{key}/grid'
    original = client.get(url).json['revision']
    attempts = []

    class Incomplete(io.BytesIO):
        def read(self, n=-1):
            if self.tell():
                attempts.append('incomplete')
                raise OSError('synthetic-path')
            return super().read(24)

    def partial(path, mode, *args, **kwargs):
        if mode == 'rb':
            with builtins.open(path, mode) as stream:
                return Incomplete(stream.read())
        return builtins.open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(editor, 'open', partial, raising=False)
        response = client.get(url) if read else _grid_write(client, key)
    assert attempts
    assert response.status_code == 503 and response.json['status'] == 'error', response.json.get('revision')
    assert 'synthetic-path' not in response.get_data(as_text=True)
    assert client.get(url).json['revision'] == original
    saved = _grid_write(client, key)
    assert saved.status_code == 200 and saved.json['revision'] != original
    assert saved.json['revision'] == client.get(url).json['revision']


def test_print_template_independent_audit(client, monkeypatch, caplog):
    from models import OperationAudit
    from app import app
    key = _upload_template(client)

    def broken_log(*args):
        raise RuntimeError('synthetic-path')

    monkeypatch.setattr(editor, 'log_operation', broken_log)
    response = _grid_write(client, key)
    assert response.status_code == 200
    with app.app_context():
        assert OperationAudit.query.filter_by(operation='edit_print_template', target_id=key).count() == 1
    assert '打印模板操作日志' in caplog.text and 'synthetic-path' not in caplog.text
