"""BUG-2026-12-27-041. Synthetic files only. Never use the configured instance."""
import logging
import os
from types import SimpleNamespace

import pytest

from startup_files import StartupFiles


def _state(root, kind, env='testing'):
    config = {'WECHAT_HELPER_TOKEN' if kind == 'secret' else 'SECRET_KEY': True}
    app = SimpleNamespace(config=config, instance_path=str(root), logger=logging.getLogger('private-fixture'))
    state = StartupFiles(app, env)
    return app, state, getattr(state, '_persist_' + kind)


@pytest.mark.parametrize('kind', ['secret', 'helper'])
def test_private_creation_denied(tmp_path, monkeypatch, caplog, kind):
    app, state, save = _state(tmp_path, kind)
    pending = 'pending_' + kind
    target = tmp_path / ('secret_key' if kind == 'secret' else 'wechat_helper_token')
    token = getattr(state, pending)
    modes = []

    def refuse(path, mode):
        modes.append(target.stat().st_mode & 0o777)
        raise PermissionError('private marker ' + token)

    mask = os.umask(0o022)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, 'chmod', refuse)
            save(app)
    finally:
        os.umask(mask)
    assert modes == [0o600]
    assert not target.exists()
    assert getattr(state, pending) == token
    assert caplog.records and caplog.records[-1].levelno >= logging.ERROR
    assert 'persisted' not in caplog.text and 'private marker' not in caplog.text and token not in caplog.text
    save(app)
    assert getattr(state, pending) is None
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.read_text() == token


@pytest.mark.parametrize('kind', ['secret', 'helper'])
def test_existing_denial_is_visible_without_secret(tmp_path, monkeypatch, caplog, kind):
    target = tmp_path / ('secret_key' if kind == 'secret' else 'wechat_helper_token')
    original = 'fixture-only-' * 4
    target.write_text(original)
    target.chmod(0o644)
    app, state, save = _state(tmp_path, kind)
    assert getattr(state, 'pending_' + kind) is None

    def refuse(path, mode):
        raise PermissionError(original)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'chmod', refuse)
        save(app)
    assert any(r.levelno >= logging.ERROR for r in caplog.records)
    assert original not in caplog.text
    assert target.stat().st_mode & 0o777 == 0o644
    save(app)
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.read_text() == original


def test_secret_creation_refusal_in_production(tmp_path, monkeypatch):
    app, state, save = _state(tmp_path, 'secret', 'production')
    monkeypatch.delenv('WMS_ALLOW_AUTO_SECRET_KEY', raising=False)

    def refuse(path, mode):
        raise PermissionError()

    with monkeypatch.context() as patch:
        patch.setattr(os, 'chmod', refuse)
        with pytest.raises(RuntimeError, match='SECRET_KEY is required in production'):
            save(app)
    assert state.pending_secret and not (tmp_path / 'secret_key').exists()


@pytest.mark.parametrize('kind', ['secret', 'helper'])
def test_no_overwrite_after_concurrent_creation(tmp_path, caplog, kind):
    app, state, save = _state(tmp_path, kind)
    target = tmp_path / ('secret_key' if kind == 'secret' else 'wechat_helper_token')
    target.write_text('concurrent fixture')
    save(app)
    assert target.read_text() == 'concurrent fixture'
    assert getattr(state, 'pending_' + kind)
    assert 'persisted' not in caplog.text


def test_windows_acl_requires_private_trustees():
    from startup_private import _restricted_dacl
    sid = 'S-1-5-21-123-456-789-1001'
    assert _restricted_dacl('O:SYD:P(A;;FA;;;OW)(A;;FA;;;SY)(A;;FA;;;BA)')
    assert _restricted_dacl(f'O:{sid}D:P(A;;FA;;;{sid})(A;;FA;;;SY)')
    for unsafe in ('O:SYD:NO_ACCESS_CONTROL', 'O:SYD:', 'O:SYD:P(A;;FR;;;WD)',
                   'O:BAD:AI(A;ID;FR;;;BU)', 'O:WDD:P(A;;FA;;;OW)', 'O:SYD:(A;;GR;;;AU)'):
        assert not _restricted_dacl(unsafe)


def test_link_and_noop_chmod_are_rejected(tmp_path, monkeypatch):
    from startup_private import _private_file
    path = tmp_path / 'private'
    path.write_text('fixture')
    path.chmod(0o644)
    link = tmp_path / 'link'
    link.symlink_to(path)
    with pytest.raises(OSError):
        _private_file(link)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'chmod', lambda *_: None)
        with pytest.raises(PermissionError):
            _private_file(path)
    assert path.stat().st_mode & 0o777 == 0o644
    assert path.read_text() == 'fixture'
