"""Exercise optional paths without a real network, printer, account, or persistent DB."""
from types import SimpleNamespace

from ai.documents.field_feedback import build_field_correction_records
from ai.ops.data_retention import RetentionConfig, execute_cleanup
from tests.test_native_request_concurrent import file_case


def test_feedback_failure_does_not_lose_corrections():
    attempted = []

    def unavailable(row):
        attempted.append(row.field_name)
        raise OSError("synthetic failure")

    rows = build_field_correction_records(
        evidence_fields=[dict(field_name=name, original_value="A", needs_confirmation=True)
                         for name in ("code", "warehouse")],
        corrections={"code": "B", "warehouse": "C"}, model="synthetic", prompt_hash="test",
        save_feedback_record=unavailable,
    )
    assert attempted == ["code", "warehouse"]
    assert [r.field_name for r in rows] == attempted
    assert [r.corrected_value for r in rows] == ["B", "C"]


def test_cleanup_log_is_separate_from_empty_cleanup():
    attempted = []

    def unavailable(row):
        attempted.append(row.log_id)
        raise OSError("synthetic failure")

    def never_delete(*args):
        raise AssertionError("no eligible records")

    result = execute_cleanup(RetentionConfig(enabled=True), executed_by=1, query_expired=lambda *_: [],
                             delete_records=never_delete, save_log=unavailable)
    assert result.deleted_count == result.failed_count == 0
    assert attempted == [result.log_id] and result.log_id


def test_print_alert_receipt_failure_does_not_resend(file_case, monkeypatch, tmp_path):
    import app as w
    from models.wechat import WechatShareLog
    from routes import print_alerts as alerts

    image = tmp_path / "isolated.png"
    image.write_bytes(b"synthetic alert")
    sent = []

    def send(config, filename):
        sent.append(filename)
        return "sent", "ok", "synthetic"

    monkeypatch.setattr(alerts, 'get_system_setting_bool', lambda *_: True)
    monkeypatch.setattr(alerts, 'get_system_setting_int', lambda *_: 10)
    monkeypatch.setattr(alerts, '_render_alert_image', lambda _: str(image))
    monkeypatch.setattr(alerts, '_print_alert_actions',
                        lambda: SimpleNamespace(share_config=lambda: None, share_image=send))
    notification = SimpleNamespace(id=22, title="audit")
    with w.app.app_context():
        with w.db.engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TRIGGER block_final_status BEFORE UPDATE ON wechat_share_log
                WHEN NEW.status='sent' BEGIN SELECT RAISE(ABORT,'synthetic receipt failure'); END
            """)
        assert alerts.push_print_alert_wechat(notification)
        assert not alerts.push_print_alert_wechat(notification)
        row = WechatShareLog.query.one()
        assert row.status == 'sending' and '核对' in row.message
        assert row.sent_at is None and sent == [str(image)]
