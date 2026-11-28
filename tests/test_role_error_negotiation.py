from types import SimpleNamespace

from flask import Flask
import pytest

import utils


@pytest.mark.parametrize("path, kwargs", [
    ("/stock/action", {"json": {"action": "synthetic"}}),
    ("/mobile/api/action", {}),
    ("/report/api/action", {}),
])
@pytest.mark.parametrize("authenticated", [True, False])
def test_require_role_sends_json_errors_for_api_requests(monkeypatch, path, kwargs, authenticated):
    app = Flask(__name__)
    app.secret_key = "synthetic-only"
    app.add_url_rule("/", "index", lambda: "index")
    app.add_url_rule("/login", "login", lambda: "login")
    monkeypatch.setattr(utils, "current_user", SimpleNamespace(is_authenticated=authenticated, role="sales"))

    @app.post(path)
    @utils.require_role("warehouse")
    def action():
        pytest.fail("unauthorized action reached")

    response = app.test_client().post(path, **kwargs)
    assert response.status_code == (403 if authenticated else 401)
    assert response.json["status"] == "error"

    if path == "/stock/action":
        page = app.test_client().post(path, headers={"Accept": "text/html"})
        assert page.status_code == 302
        assert page.headers["Location"].startswith("/" if authenticated else "/login")
