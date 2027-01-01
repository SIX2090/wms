# -*- coding: utf-8 -*-
"""全品牌智能扫码建档与品牌条码管理数据模型（纯增量，与原有施耐德三表完全兼容）。"""
from datetime import datetime

from db import db


class BrandMaster(db.Model):
    """标准品牌及识别规则配置表。"""
    __tablename__ = 'brand_master'
    __table_args__ = (
        db.Index('idx_brand_master_priority', 'priority', 'code'),
    )

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(64), unique=True, nullable=False)
    name = db.Column(db.String(80), unique=True, nullable=False)
    english_name = db.Column(db.String(120), default='', nullable=False)
    category_group = db.Column(db.String(40), default='扩展品牌', nullable=False)
    aliases_json = db.Column(db.Text, default='[]', nullable=False)
    ambiguous_aliases_json = db.Column(db.Text, default='[]', nullable=False)
    match_strategy = db.Column(db.String(32), default='order_code_or_model', nullable=False)
    case_sensitive = db.Column(db.Boolean, default=False, nullable=False)
    required_params_json = db.Column(db.Text, default='[]', nullable=False)
    extract_regex = db.Column(db.String(200), default='', nullable=False)
    priority = db.Column(db.Integer, default=100, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    is_builtin = db.Column(db.Boolean, default=False, nullable=False)
    remark = db.Column(db.String(300), default='', nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class BrandProductCatalog(db.Model):
    """多品牌本地产品目录（与正式物料档案分离，导入不自动建档）。"""
    __tablename__ = 'brand_product_catalog'
    __table_args__ = (
        db.Index('idx_bpc_brand_order', 'brand_id', 'normalized_order_code'),
        db.Index('idx_bpc_brand_model', 'brand_id', 'normalized_model'),
        db.Index('idx_bpc_barcode', 'barcode'),
        db.Index('idx_bpc_outer_barcode', 'outer_barcode'),
    )

    id = db.Column(db.Integer, primary_key=True)
    brand_id = db.Column(db.Integer, db.ForeignKey('brand_master.id'), nullable=False, index=True)
    order_code = db.Column(db.String(100), default='', nullable=False)
    normalized_order_code = db.Column(db.String(100), default='', nullable=False)
    model = db.Column(db.String(160), default='', nullable=False)
    normalized_model = db.Column(db.String(160), default='', nullable=False)
    product_name = db.Column(db.String(160), default='', nullable=False)
    series = db.Column(db.String(80), default='', nullable=False)
    specs_json = db.Column(db.Text, default='{}', nullable=False)
    category_hint = db.Column(db.String(80), default='', nullable=False)
    unit_hint = db.Column(db.String(30), default='', nullable=False)
    barcode = db.Column(db.String(64), default='', nullable=False)
    outer_barcode = db.Column(db.String(64), default='', nullable=False)
    barcode_type = db.Column(db.String(32), default='GTIN-14', nullable=False)
    package_type = db.Column(db.String(32), default='单品', nullable=False)
    package_qty = db.Column(db.Integer)
    data_source = db.Column(db.String(64), default='人工导入', nullable=False)
    source_version = db.Column(db.String(64), default='', nullable=False)
    status = db.Column(db.String(20), default='active', nullable=False)
    remark = db.Column(db.String(300), default='', nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)

    brand = db.relationship('BrandMaster')


class MaterialBrandIdentity(db.Model):
    """正式物料与多品牌唯一原厂标识关联表。"""
    __tablename__ = 'material_brand_identity'
    __table_args__ = (
        db.UniqueConstraint('brand_id', 'identity_type', 'normalized_value', name='ux_mbi_brand_type_norm'),
        db.Index('idx_mbi_material', 'material_id'),
        db.Index('idx_mbi_brand_norm', 'brand_id', 'normalized_value'),
    )

    id = db.Column(db.Integer, primary_key=True)
    material_id = db.Column(db.Integer, db.ForeignKey('material.id'), nullable=False)
    brand_id = db.Column(db.Integer, db.ForeignKey('brand_master.id'), nullable=False)
    identity_type = db.Column(db.String(24), default='order_code', nullable=False)
    identity_value = db.Column(db.String(160), nullable=False)
    normalized_value = db.Column(db.String(160), nullable=False)
    order_code = db.Column(db.String(100), default='', nullable=False)
    full_model = db.Column(db.String(160), default='', nullable=False)
    recognition_source = db.Column(db.String(32), default='人工', nullable=False)
    confirm_status = db.Column(db.String(20), default='confirmed', nullable=False)
    created_by = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)

    material = db.relationship('Material')
    brand = db.relationship('BrandMaster')


class MaterialBarcodeBinding(db.Model):
    """多品牌原厂商品码、外箱码及可靠厂家码绑定表。"""
    __tablename__ = 'material_barcode_binding'
    __table_args__ = (
        db.UniqueConstraint('barcode', name='ux_mbb_barcode'),
        db.Index('idx_mbb_material', 'material_id'),
        db.Index('idx_mbb_brand', 'brand_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    barcode = db.Column(db.String(128), nullable=False)
    raw_barcode = db.Column(db.String(512), default='', nullable=False)
    barcode_type = db.Column(db.String(32), default='GTIN-14', nullable=False)
    brand_id = db.Column(db.Integer, db.ForeignKey('brand_master.id'))
    material_id = db.Column(db.Integer, db.ForeignKey('material.id'), nullable=False)
    identity_id = db.Column(db.Integer, db.ForeignKey('material_brand_identity.id'))
    order_code = db.Column(db.String(100), default='', nullable=False)
    full_model = db.Column(db.String(160), default='', nullable=False)
    package_type = db.Column(db.String(32), default='单品', nullable=False)
    package_qty = db.Column(db.Integer)
    catalog_source = db.Column(db.String(64), default='人工', nullable=False)
    recognition_source = db.Column(db.String(32), default='条码', nullable=False)
    confirm_status = db.Column(db.String(20), default='confirmed', nullable=False)
    created_by = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)

    material = db.relationship('Material')
    brand = db.relationship('BrandMaster')
    identity = db.relationship('MaterialBrandIdentity')


class BrandBarcodeConflict(db.Model):
    """同码不同产品、重复档案、规格不完整及歧义品牌待处理记录。"""
    __tablename__ = 'brand_barcode_conflict'
    __table_args__ = (
        db.Index('idx_bbc_status_type', 'status', 'conflict_type'),
        db.Index('idx_bbc_barcode', 'barcode'),
    )

    id = db.Column(db.Integer, primary_key=True)
    conflict_type = db.Column(db.String(40), nullable=False)
    brand_id = db.Column(db.Integer, db.ForeignKey('brand_master.id'))
    barcode = db.Column(db.String(128), default='', nullable=False)
    order_code = db.Column(db.String(100), default='', nullable=False)
    full_model = db.Column(db.String(160), default='', nullable=False)
    payload_json = db.Column(db.Text, default='{}', nullable=False)
    status = db.Column(db.String(20), default='open', nullable=False)
    resolution_note = db.Column(db.String(300), default='', nullable=False)
    created_by = db.Column(db.Integer)
    resolved_by = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    resolved_at = db.Column(db.DateTime)

    brand = db.relationship('BrandMaster')


class BrandCatalogImportLog(db.Model):
    """目录导入版本、异常报告及品牌条码管理操作日志。"""
    __tablename__ = 'brand_catalog_import_log'
    __table_args__ = (
        db.Index('idx_bcil_action_created', 'action', 'created_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    brand_id = db.Column(db.Integer, db.ForeignKey('brand_master.id'))
    action = db.Column(db.String(40), nullable=False)
    source_name = db.Column(db.String(200), default='', nullable=False)
    source_version = db.Column(db.String(64), default='', nullable=False)
    total_rows = db.Column(db.Integer, default=0, nullable=False)
    inserted_rows = db.Column(db.Integer, default=0, nullable=False)
    updated_rows = db.Column(db.Integer, default=0, nullable=False)
    duplicate_rows = db.Column(db.Integer, default=0, nullable=False)
    conflict_rows = db.Column(db.Integer, default=0, nullable=False)
    error_rows = db.Column(db.Integer, default=0, nullable=False)
    report_json = db.Column(db.Text, default='{}', nullable=False)
    actor_id = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=datetime.now, nullable=False)

    brand = db.relationship('BrandMaster')
