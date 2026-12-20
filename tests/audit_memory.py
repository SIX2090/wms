"""Shared state for the December 3 Flask integration scenarios."""
import os
from contextlib import contextmanager

import pytest

# Collection eligibility only. conftest and each test context independently
# verify the actual kernel-bound capability before any database work.
ISOLATED_MEMORY = (
    os.environ.get('DATABASE_URL') == os.environ.get('WMS_DATABASE_URI') == 'sqlite:///:memory:'
    and bool(os.environ.get('WMS_TEST_RUNTIME_PROOF') or os.environ.get('WMS_TEST_RUNTIME_HANDLE'))
)


@contextmanager
def audit_app_context(w):
    from flask import g

    def clear_login_user():
        g.pop('_login_user', None)

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(w.app.config, 'TESTING', True)
        patch.setitem(w.app.config, 'WTF_CSRF_ENABLED', False)
        hooks = dict(w.app.before_request_funcs)
        hooks[None] = [clear_login_user, *hooks.get(None, [])]
        patch.setattr(w.app, 'before_request_funcs', hooks)
        with w.app.app_context():
            yield
