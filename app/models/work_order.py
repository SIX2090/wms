"""生产工单、下达时的 BOM 快照及执行用料。"""
from datetime import datetime

from db import db


class WorkOrder(db.Model):
    """生产工单 / 制令单主表。"""
    __tablename__ = 'work_order'
    __table_args__ = (
        db.Index('idx_work_order_status', 'status'),
        db.Index('idx_work_order_material', 'material_id'),
        db.Index('idx_work_order_sales', 'source_sales_order_id'),
        db.Index('idx_work_order_end_date', 'planned_end_date'),
    )

    id = db.Column(db.Integer, primary_key=True)
    work_order_no = db.Column(db.String(50), unique=True, nullable=False)
    source_type = db.Column(db.String(20), default='manual')  # manual / sales_order / mrp / parent_wo
    source_sales_order_id = db.Column(db.Integer, db.ForeignKey('sales_order.id'), nullable=True)
    source_sales_order_item_id = db.Column(db.Integer, db.ForeignKey('sales_order_item.id'), nullable=True)
    parent_work_order_id = db.Column(db.Integer, db.ForeignKey('work_order.id'), nullable=True)
    material_id = db.Column(db.Integer, db.ForeignKey('material.id'), nullable=False)
    bom_id = db.Column(db.Integer, db.ForeignKey('bom.id'), nullable=True)
    planned_quantity = db.Column(db.Float, nullable=False)
    # 新普通工单冻结分支用量和来源，历史单不回填。materials 保留实际执行计划。
    bom_snapshot = db.Column(db.JSON(none_as_null=True), nullable=True)
    completed_quantity = db.Column(db.Float, default=0.0)
    scrapped_quantity = db.Column(db.Float, default=0.0)
    issue_warehouse_id = db.Column(db.Integer, db.ForeignKey('warehouse.id'), nullable=False)
    receipt_warehouse_id = db.Column(db.Integer, db.ForeignKey('warehouse.id'), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=True)
    planned_start_date = db.Column(db.Date, nullable=True)
    planned_end_date = db.Column(db.Date, nullable=True)
    actual_start_date = db.Column(db.Date, nullable=True)
    actual_end_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(20), default='draft')  # draft / released / in_progress / completed / closed
    close_reason = db.Column(db.String(200), nullable=True)
    operator_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    remark = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    material = db.relationship('Material', foreign_keys=[material_id])
    bom = db.relationship('BOM', foreign_keys=[bom_id])
    source_sales_order = db.relationship('SalesOrder', foreign_keys=[source_sales_order_id])
    source_sales_order_item = db.relationship('SalesOrderItem', foreign_keys=[source_sales_order_item_id])
    parent_work_order = db.relationship('WorkOrder', remote_side=[id], backref='child_work_orders')
    issue_warehouse = db.relationship('Warehouse', foreign_keys=[issue_warehouse_id])
    receipt_warehouse = db.relationship('Warehouse', foreign_keys=[receipt_warehouse_id])
    department = db.relationship('Department', foreign_keys=[department_id])
    operator = db.relationship('User', foreign_keys=[operator_id])
    materials = db.relationship('WorkOrderMaterial', backref='work_order', cascade='all, delete-orphan')
    requisitions = db.relationship(
        'ProductionRequisition',
        foreign_keys='[ProductionRequisition.work_order_id]',
        backref=db.backref('work_order', lazy='select'),
    )
    in_orders = db.relationship(
        'InOrder',
        foreign_keys='[InOrder.source_work_order_id]',
        backref=db.backref('source_work_order', lazy='select'),
    )


class WorkOrderMaterial(db.Model):
    """生产工单计划用料明细（下达时冻结多级 BOM 展开快照）。"""
    __tablename__ = 'work_order_material'
    __table_args__ = (
        db.Index('idx_wo_mat_wo', 'work_order_id'),
        db.Index('idx_wo_mat_material', 'material_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    work_order_id = db.Column(db.Integer, db.ForeignKey('work_order.id'), nullable=False)
    material_id = db.Column(db.Integer, db.ForeignKey('material.id'), nullable=False)
    unit_id = db.Column(db.Integer, db.ForeignKey('unit.id'), nullable=True)
    per_unit_qty = db.Column(db.Float, nullable=False)
    scrap_rate = db.Column(db.Float, default=0.0)
    planned_qty = db.Column(db.Float, nullable=False)
    issued_qty = db.Column(db.Float, default=0.0)
    returned_qty = db.Column(db.Float, default=0.0)
    remark = db.Column(db.String(200), nullable=True)

    material = db.relationship('Material', foreign_keys=[material_id])
    unit = db.relationship('Unit', foreign_keys=[unit_id])
