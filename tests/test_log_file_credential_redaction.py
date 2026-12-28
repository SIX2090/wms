"""只用合成占位词和 pytest 独占目录，检查日志最终字节与安全校验结果。"""
import ast
import io
import json
import logging
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest


APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from ai.ops import data_retention
from ai.security import SafeLogFilter, sanitize_log_message
from startup_files import StartupFiles


DEMO = "SYNTHETIC_MARK_007"


def test_app_log_console_current_file_and_rotated_file(tmp_path):
    log = logging.Logger("synthetic-warehouse")
    file = tmp_path / "synthetic.log"
    config = dict(LOG_LEVEL="warning", LOG_FILE=str(file), LOG_MAX_BYTES=1048576,
                  SECRET_KEY="testing-no-secret", WECHAT_HELPER_TOKEN="fixture-local")
    app = SimpleNamespace(config=config, logger=log, instance_path=str(tmp_path))
    console = io.StringIO()
    try:
        with redirect_stdout(console):
            owner = StartupFiles(app, "test")
            assert isinstance(owner.configure_console(app), SafeLogFilter)
            owner._attach_log_file(app)
            handler, = [h for h in log.handlers if isinstance(h, logging.FileHandler)]
            assert Path(handler.baseFilename).resolve().parent == tmp_path.resolve()
            log.warning("receipt R-1 count=4 password=%s", DEMO)
            handler.doRollover()
            try:
                raise ValueError('{"access_token": "' + DEMO + '"}')
            except ValueError:
                log.exception("issue U-2 count=6 cookie=%s", DEMO)
            child = logging.Logger("synthetic-warehouse.io")
            child.parent = log
            child.warning("child C-3 api_key=%s", DEMO)
    finally:
        for handler in log.handlers[:]:
            log.removeHandler(handler)
            handler.close()
    rotated = file.with_suffix(".log.1").read_text("utf-8")
    current = file.read_text("utf-8")
    printed = console.getvalue()
    assert "receipt R-1 count=4" in printed and "receipt R-1 count=4" in rotated
    for value in (printed, current):
        assert "issue U-2 count=6" in value and "ValueError" in value and "Traceback" in value
        assert "child C-3" in value
    assert [DEMO in data for data in (printed, rotated, current)] == [False, False, False]


@pytest.mark.parametrize("pattern", [
    'Authorization: Basic %s=', 'Bearer %s+/', 'refreshToken="%s"', 'app_secret: %s',
    'session_id=%s', 'X-CSRFToken: %s', '{"accessToken":"%s"}',
    "password=%s", "passwd: %s", "pwd='%s'", "secret_key=%s", "token=%s", "api-key: %s",
    "Authorization: Bearer %s+/==", "X-API-Key: %s", "Set-Cookie: local=%s; Path=/",
    'Cookie: a=b; session=%s', '{"refresh_token": "%s"}', "{'client_secret': 'text %s'}",
    'X-App-Secret: %s', 'X-Api-Key=%s', 'clientSecret: %s', 'Authorization: Token %s',
    'Authorization: Basic %s==', 'csrf_token=%s', 'sessionCookie=%s', 'appToken=%s',
    'access_token=%s', 'apiSecret=%s', 'secretKey=%s', 'password=%s！',
    "POST /demo?access_token=%s&next=ok", "WECHAT_HELPER_TOKEN=%s", "密码：%s", "密钥=%s",
])
def test_credential_in_log_and_retention_validation(pattern):
    marker = "pending D-001"
    plain = marker + " " + pattern % DEMO
    actual = sanitize_log_message(plain)
    export = data_retention.sanitize_log_text(plain)
    valid, reason = data_retention.validate_log_sanitized(plain)
    assert (DEMO in actual, DEMO in export, valid, DEMO in reason) == (False, False, False, False)
    for text in (actual, export):
        assert marker in text
        assert data_retention.validate_log_sanitized(text)[0]
        assert sanitize_log_message(text) == text


def test_short_and_mixed_credentials_remain_redacted():
    for value in ("abcd", "a/b+c_-X=", "A short value", 'abc"def', "合成标记"):
        payload = json.dumps({"password": value, "code": "RM-07"}, ensure_ascii=False)
        safe = sanitize_log_message(payload)
        assert value not in safe and "RM-07" in safe
    assert data_retention.validate_log_sanitized("phone=138****8000 other=13800138000")[0] is False
    assert data_retention.validate_log_sanitized("failed authorization Bearer ***")[0] is True


def test_diagnostic_export_redacts_nested_fields_and_rejection_detail(tmp_path):
    event = {"order_no": "WO-19", "count": 27, "payload": [{"api-key": DEMO, "note": "ok"}],
             "trace": {"headers": {"Authorization": "Bearer " + DEMO, "Cookie": "session=" + DEMO}},
             "messages": ["error password=" + DEMO], "ok": True}
    nested_ok, nested_msg = data_retention.validate_export_sanitized([event])
    ok, msg = data_retention.validate_export_sanitized([{"password": DEMO}])
    clean = data_retention.sanitize_export_record(event)
    target = tmp_path / "synthetic-export.json"
    target.write_text(json.dumps(clean, ensure_ascii=False), "utf-8")
    raw = target.read_text("utf-8")
    assert (nested_ok, ok, DEMO in nested_msg, DEMO in msg, DEMO in raw) == (False,) * 5
    assert data_retention.validate_export_sanitized([json.loads(raw)])[0]
    assert event["payload"][0]["api-key"] == DEMO
    assert clean["order_no"] == "WO-19" and clean["count"] == 27 and clean["ok"] is True
    assert clean["payload"][0]["note"] == "ok"


def test_console_server_log_filters_real_configuration():
    # 不导入启动入口，只执行控制台装配，保留真实格式与处理器，不监听端口。
    tree = ast.parse((APP_DIR / "run_server.py").read_text("utf-8-sig"))
    names = {"_log_level", "_configure_console_logging"}
    nodes = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in names)
             or (isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "LOG_FORMAT" for t in n.targets))]
    namespace = dict(logging=logging, sys=sys, app=SimpleNamespace(config={"LOG_LEVEL": "WARNING"}))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "synthetic-server-log", "exec"), namespace)
    loggers = [logging.getLogger(n) for n in ("waitress", "waitress.queue", "waitress.error")]
    before = [(log, log.level, log.propagate, list(log.handlers), list(log.filters)) for log in loggers]
    stream = io.StringIO()
    try:
        with redirect_stdout(stream):
            namespace["_configure_console_logging"]()
            for index, log in enumerate(loggers):
                log.warning("case%02d password=%s", index, DEMO)
    finally:
        for log, level, propagate, handlers, filters in before:
            for current in log.handlers:
                if current not in handlers:
                    current.close()
            log.handlers[:] = handlers
            log.filters[:] = filters
            log.setLevel(level)
            log.propagate = propagate
    assert all("case%02d" % i in stream.getvalue() for i in range(3))
    assert DEMO not in stream.getvalue()


def test_operational_context_and_non_secret_statistics_are_preserved():
    ordinary = "单据 OUT-01 count=7 token_count=19 tokens=28 api_key_configured=True password_changed=1"
    assert sanitize_log_message(ordinary) == ordinary
    assert data_retention.sanitize_log_text(ordinary) == ordinary
    assert data_retention.validate_log_sanitized(ordinary)[0]


def test_stack_info_and_escaped_quote_have_no_unfiltered_suffix():
    item = logging.LogRecord("synthetic", logging.WARNING, __file__, 1, "report U-8", (), None)
    item.stack_info = "Stack: password=" + DEMO
    assert SafeLogFilter().filter(item)
    final = logging.Formatter().format(item)
    assert "report U-8" in final and "Stack" in final and DEMO not in final
    raw = json.dumps({"password": 'abc"' + DEMO, "material": "A-17"})
    cleaned = sanitize_log_message(raw)
    assert DEMO not in cleaned and "A-17" in cleaned
    assert data_retention.validate_log_sanitized(raw)[0] is False


def test_export_retains_diagnostic_context_without_exposing_credential_values():
    event = {"trace": [{"operator": "仓管甲", "password": DEMO}, {"nested": ("secret=" + DEMO,)}],
             "headers": {"X-CSRFToken": DEMO}, "doc": "D-009"}
    clean = data_retention.sanitize_export_record(event)
    assert DEMO not in repr(clean)
    assert clean["trace"][0]["operator"] == "仓管甲" and clean["doc"] == "D-009"
    assert data_retention.validate_export_sanitized([clean])[0] is True
    assert data_retention.validate_export_sanitized([{"note": ["token=" + DEMO]}])[0] is False
    assert event["trace"][0]["password"] == DEMO


def test_mixed_records_preserve_nonconfidential_statistics_and_mask_each_occurrence():
    text = '收货 R-58 Bearer *** api_key=sk-fictitiousOnly000 accessToken=' + DEMO + ' count=7'
    masked = sanitize_log_message(text)
    assert DEMO not in masked and 'fictitiousOnly000' not in masked
    assert '收货 R-58' in masked and 'count=7' in masked
    assert sanitize_log_message(masked) == masked
    record = {"token_count": 4, "tokens": 33, "password_changed": False, "api_key_configured": True,
              "headers": {"X-CSRFToken": DEMO, "X-Count": 2}, "nested": ["mail=*** a.demo@example.invalid"]}
    clean = data_retention.sanitize_export_record(record)
    assert clean["headers"] == {"X-CSRFToken": "***", "X-Count": 2}
    for key in ("token_count", "tokens", "password_changed", "api_key_configured"):
        assert clean[key] == record[key]
    assert data_retention.sanitize_export_record(clean) == clean
    assert "a.demo@example.invalid" not in str(clean)
    assert data_retention.validate_export_sanitized([clean])[0]
    for unmasked in ("138****8000 和 13800138000", "abc***@a.invalid other@example.invalid",
                     "证件号 110105********0021 和 110105200001010021", "token=*** token=partial"):
        assert not data_retention.validate_log_sanitized(unmasked)[0]
        assert not data_retention.validate_export_sanitized([{"detail": [unmasked]}])[0]


def test_partial_log_and_invalid_format_do_not_return_values_in_errors():
    for raw in ['{"password":"bad \\"quoted ' + DEMO, 'password=' + DEMO + '\nreceipt=R-9']:
        safe = sanitize_log_message(raw)
        assert DEMO not in safe
        if 'R-9' in raw:
            assert 'receipt=R-9' in safe
    item = logging.LogRecord('synthetic', logging.WARNING, __file__, 1, 'password=%d', (DEMO,), None)
    assert SafeLogFilter().filter(item)
    assert DEMO not in logging.Formatter().format(item)
    ok, reason = data_retention.validate_export_sanitized([{'api_key': DEMO}])
    assert not ok and DEMO not in reason


@pytest.mark.parametrize("value", [
    'access_key=' + DEMO, 'database_url=sqlite:///' + DEMO,
    'redis://demo:' + DEMO + '@example.invalid:6379/0', 'dsn="srv ' + DEMO + '"',
    'session=' + DEMO, 'cookie=first=a; second=' + DEMO,
    'X-Forwarded-Authorization: Bearer ' + DEMO, "token=***" + DEMO,
    'api_key=sk-***' + DEMO, 'Bearer ***' + DEMO + '+/',
    'X-Signature: ' + DEMO, 'Authorization: Digest realm="abc", token="' + DEMO + '"',
    'POST /demo?password=' + DEMO + '&order_no=2',
    'Cache {"token":"' + DEMO + '","password":"ok"}',
    'keychain {"password": "aa\\"' + DEMO + '", "order_no": "A98"}',
])
def test_synonyms_only_mask_values_and_are_idempotent(value):
    text = 'warehouse Q458 ' + value + '\nretry=3'
    for sanitize in (sanitize_log_message, data_retention.sanitize_log_text):
        masked = sanitize(text)
        assert DEMO not in masked and "Q458" in masked and "retry=3" in masked
        assert sanitize(masked) == masked
        assert data_retention.validate_log_sanitized(masked)[0]
        assert not data_retention.validate_log_sanitized(text)[0]


def test_nested_diagnostic_context_handles_pii_once_and_keeps_business_numbers():
    event = {"headers": {"X-App-Secret": DEMO}, "parts": [
        {"phone": "13800138000", "email": "operator@example.invalid",
         "id_card": "110105200001010021", "issue_qty": 10},
        {"business_count": 2, "customer": {"contact_phone": "13900138000"}},
        {"mobile": ["13100138000", "13900138000"]},
    ]}
    module = data_retention
    masked = module.sanitize_export_record(event)
    assert module.sanitize_export_record(masked) == masked
    assert masked["parts"][0]["phone"] == "138****8000"
    assert masked["parts"][0]["email"].endswith("***@example.invalid")
    assert masked["parts"][0]["id_card"] == "110105********0021"
    assert masked["parts"][0]["issue_qty"] == 10
    assert masked["parts"][1]["customer"]["contact_phone"] == "139****8000"
    assert masked["parts"][2]["mobile"] == ["131****8000", "139****8000"]
    assert not module.validate_export_sanitized([event])[0]
    assert module.validate_export_sanitized([masked])[0]
    assert "13800138000" not in repr(masked) and DEMO not in repr(masked)
