def test_setting_record_exports_keep_the_same_mapped_table():
    from core.setting_record import SystemSetting as canonical
    from models import SystemSetting as public
    from models.core import SystemSetting as core_public

    assert public is canonical and core_public is canonical
    assert canonical.__tablename__ == 'system_setting'
    assert canonical.__table__.c.key.unique
    assert set(canonical.__table__.c.keys()) == {'id', 'key', 'value', 'remark', 'created_at', 'updated_at'}
