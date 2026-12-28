"""跨越企业运单快照与同步覆盖范围。"""
from db import db

__all__ = ["KyeWaybill", "KyeSyncStatus"]


class KyeWaybill(db.Model):
    """企业运单快照。不代替发货单，不确认费用或纸质签回。"""
    __tablename__ = 'kye_waybill'
    __table_args__ = (db.UniqueConstraint('scope', 'waybill'),)
    id = db.Column(db.Integer, primary_key=True)
    scope = db.Column(db.String(64), nullable=False)
    waybill = db.Column(db.String(32), nullable=False)
    pickup = db.Column(db.DateTime, nullable=False)
    sender = db.Column(db.String(100), nullable=False)
    recipient = db.Column(db.String(100), nullable=False)
    origin = db.Column(db.String(200), nullable=False)
    destination = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(40), nullable=False)
    channel = db.Column(db.String(12), nullable=False)
    transport = db.Column(db.String(12), nullable=False)
    # 仅保存查件所需的已校验字段。历史空值由分段同步补齐。
    tracking = db.Column(db.JSON)


class KyeSyncStatus(db.Model):
    __tablename__ = 'kye_sync_status'
    scope = db.Column(db.String(64), primary_key=True)
    last_success = db.Column(db.DateTime)
    range_start = db.Column(db.Date)
    range_end = db.Column(db.Date)
    history_from = db.Column(db.Date)
    history_through = db.Column(db.Date)
    error = db.Column(db.String(160), nullable=False, default='')
