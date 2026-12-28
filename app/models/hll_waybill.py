"""货拉拉企业版导出快照及导入批次，独立于发货、付款与签收。"""
from db import db


class HllWaybill(db.Model):
    __tablename__ = 'hll_waybill'
    __table_args__ = (db.UniqueConstraint('scope', 'waybill'),)
    id = db.Column(db.Integer, primary_key=True)
    scope = db.Column(db.String(32), nullable=False)
    waybill = db.Column(db.String(32), nullable=False)
    status = db.Column(db.String(40), nullable=False)
    pickup = db.Column(db.DateTime, nullable=False, index=True)
    finished = db.Column(db.DateTime)
    vehicle = db.Column(db.String(80), nullable=False)
    plate = db.Column(db.String(40), nullable=False)
    origin = db.Column(db.String(200), nullable=False)
    recipient = db.Column(db.String(200), nullable=False)
    destination = db.Column(db.Text, nullable=False)
    phone = db.Column(db.String(40), nullable=False)
    employee = db.Column(db.String(100), nullable=False)
    distance = db.Column(db.Numeric(12, 3))
    paid = db.Column(db.Numeric(12, 2))
    details = db.Column(db.JSON, nullable=False)
    created = db.Column(db.DateTime, nullable=False)
    changed = db.Column(db.DateTime, nullable=False)
    synced = db.Column(db.DateTime, nullable=False)
    batch_id = db.Column(db.Integer, db.ForeignKey('hll_import.id'), nullable=False)


class HllImport(db.Model):
    __tablename__ = 'hll_import'
    id = db.Column(db.Integer, primary_key=True)
    scope = db.Column(db.String(32), nullable=False, index=True)
    operator_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    operator = db.relationship('User')
    source = db.Column(db.String(20), nullable=False)
    created = db.Column(db.DateTime, nullable=False)
    stats = db.Column(db.JSON, nullable=False)
