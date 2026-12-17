"""Canonical ORM record shared by settings and document sequence policy."""
from datetime import datetime

from db import db


class SystemSetting(db.Model):
    """System-level settings stored in the database."""
    __tablename__ = 'system_setting'

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True, nullable=False)
    value = db.Column(db.String(500), default='')
    remark = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)
