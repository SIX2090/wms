"""AI-C01 价格回调缺失时沿用原有默认关价规则。"""
import pytest
from flask import Flask

import app as w
from ai.legacy import report_prices_visible


@pytest.mark.parametrize('request_active', [False, True])
def test_price_hidden_in_unbound_flask_app(request_active):
    other = Flask('unbound')
    with other.test_request_context('/') if request_active else other.app_context():
        try:
            assert 'wms_ai_prices_visible' not in other.extensions
            assert w._ai_report_prices_visible() is False
            assert report_prices_visible() is False
        finally:
            w.db.session.remove()
