"""按物料冻结包装、按工单冻结替代、按来源行追加核对记录。"""
from datetime import datetime

from db import db


class MaterialPack(db.Model):
    __tablename__ = 'material_pack'
    __table_args__ = {'sqlite_autoincrement': True}
    id = db.Column(db.Integer, primary_key=True)
    material_id = db.Column(db.Integer, db.ForeignKey('material.id'), index=True, nullable=False)
    unit_id = db.Column(db.Integer, db.ForeignKey('unit.id'), nullable=False)
    base_id = db.Column(db.Integer, db.ForeignKey('unit.id'), nullable=False)
    ratio = db.Column(db.String(32), nullable=False)
    purpose = db.Column(db.String(16), nullable=False)
    barcode = db.Column(db.String(64), unique=True)
    enabled = db.Column(db.Boolean, default=True, nullable=False)
    operator_id = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)


class WorkAlternative(db.Model):
    __tablename__ = 'work_alternative'
    __table_args__ = {'sqlite_autoincrement': True}
    id = db.Column(db.Integer, primary_key=True)
    work_id = db.Column(db.Integer, index=True, nullable=False)
    work_no = db.Column(db.String(100), nullable=False)
    original_id = db.Column(db.Integer, nullable=False)
    actual_id = db.Column(db.Integer, nullable=False)
    original_unit = db.Column(db.Integer, nullable=False)
    actual_unit = db.Column(db.Integer, nullable=False)
    ratio = db.Column(db.String(32), nullable=False)
    revision_id = db.Column(db.Integer)
    line_id = db.Column(db.Integer)
    begin = db.Column(db.Date)
    end = db.Column(db.Date)
    enabled = db.Column(db.Boolean, default=True, nullable=False)
    operator_id = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)


class MaterialCheck(db.Model):
    __tablename__ = 'material_check'
    __table_args__ = (db.Index('ix_check_scope_order', 'scope', 'order_id', 'order_no'),)
    id = db.Column(db.Integer, primary_key=True)
    scope = db.Column(db.String(12), nullable=False)
    order_id = db.Column(db.Integer, nullable=False)
    order_no = db.Column(db.String(100), nullable=False)
    line_id = db.Column(db.Integer, nullable=False)
    snapshot = db.Column(db.JSON, nullable=False)
    operator_id = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
