"""Versioned material totals for contract projects."""
from datetime import datetime

from db import db


class ProjectBOMRevision(db.Model):
    __tablename__ = 'project_bom_revision'
    __table_args__ = (db.UniqueConstraint('contract_id', 'number', name='uq_project_bom_number'),)

    id = db.Column(db.Integer, primary_key=True)
    contract_id = db.Column(db.Integer, db.ForeignKey('contract.id'), nullable=False)
    number = db.Column(db.Integer, nullable=False)
    operator_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    source_name = db.Column(db.String(250), nullable=False, default='')
    note = db.Column(db.String(500), nullable=False, default='')
    sales_quantities = db.Column(db.JSON, nullable=False, default=dict)

    operator = db.relationship('User')
    items = db.relationship('ProjectBOMItem', order_by='ProjectBOMItem.id', lazy='selectin')


class ProjectBOMItem(db.Model):
    __tablename__ = 'project_bom_item'
    __table_args__ = (db.UniqueConstraint('revision_id', 'material_id', name='uq_project_bom_material'),)

    id = db.Column(db.Integer, primary_key=True)
    revision_id = db.Column(db.Integer, db.ForeignKey('project_bom_revision.id'), nullable=False)
    material_id = db.Column(db.Integer, db.ForeignKey('material.id'), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    code = db.Column(db.String(50), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    spec = db.Column(db.String(200), nullable=False, default='')
    unit_id = db.Column(db.Integer, db.ForeignKey('unit.id'), nullable=False)
    unit_name = db.Column(db.String(50), nullable=False)
