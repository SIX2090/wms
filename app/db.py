# 数据库实例 - 独立文件避免循环导入
from flask import has_request_context
from sqlalchemy import event
from flask_sqlalchemy import SQLAlchemy
from flask_sqlalchemy.session import Session


class _NativeRequestSession(Session):
    """Defer inner commits only while this session owns a native replay request."""

    def flush(self, objects=None):
        state = self.info.get('native_request')
        if state and not state['atomic'] and (self.new or self.dirty or self.deleted):
            from services.native_request_idempotency import activate_native_business_transaction
            activate_native_business_transaction()
        return super().flush(objects)

    def commit(self):
        state = self.info.get('native_request')
        if state and not state['finalizing']:
            from services.native_request_idempotency import activate_native_business_transaction
            activate_native_business_transaction()
            self.flush()
            return
        return super().commit()

    def rollback(self):
        state = self.info.get('native_request')
        if state and state['atomic']:
            state['invalid'] = True
        return super().rollback()


def _check_request_foreign_keys(connection, record, proxy):
    # A sealed startup may only inspect schema. It disposes that pool before serving.
    if not has_request_context():
        return
    cursor = connection.cursor()
    try:
        if cursor.execute('PRAGMA foreign_keys').fetchone() == (1,):
            return
        cursor.execute('PRAGMA foreign_keys=ON')
        if cursor.execute('PRAGMA foreign_keys').fetchone() != (1,):
            raise RuntimeError('业务连接未启用 SQLite 外键检查')
    finally:
        cursor.close()


def register_request_foreign_keys(engine):
    # test: tests/test_repair_wms_foreign_keys.py::test_register_request_foreign_keys
    if (engine.dialect.name == 'sqlite' and engine.url.database not in (None, '', ':memory:')
            and not event.contains(engine, 'checkout', _check_request_foreign_keys)):
        event.listen(engine, 'checkout', _check_request_foreign_keys)


db = SQLAlchemy(session_options={'class_': _NativeRequestSession})
