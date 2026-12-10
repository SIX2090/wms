"""Physical cabinets or boxes covered by a sales order line."""
from db import db


class SalesEquipment(db.Model):
    __tablename__ = 'sales_equipment'
    __table_args__ = (db.UniqueConstraint('scope_key', 'box_key', name='uq_sales_equipment_box'),)

    id = db.Column(db.Integer, primary_key=True)
    sales_order_item_id = db.Column(db.Integer, db.ForeignKey('sales_order_item.id'), nullable=False, index=True)
    scope_key = db.Column(db.String(50), nullable=False)
    box_key = db.Column(db.String(255))
    box_no = db.Column(db.String(100), nullable=False, default='')
    name = db.Column(db.String(100), nullable=False)
    spec = db.Column(db.String(100), nullable=False, default='')
