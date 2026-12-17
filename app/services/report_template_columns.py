"""Canonical report-field metadata for blank templates and the online editor."""
from models.master_data import Warehouse
from services.report_catalog import REPORT_DEFINITIONS
from services.stock_primitives import get_default_warehouse


def _report_columns_for_blank(report_type, build_report_payload):
    """取报表列定义用于生成内置模板；失败返回 None。"""
    try:
        if report_type not in REPORT_DEFINITIONS:
            return None
        warehouse = get_default_warehouse() or Warehouse.query.filter_by(
            status='active').first()
        filters = {
            'start_date': None, 'end_date': None,
            'warehouse_id': warehouse.id if warehouse else 0,
            'warehouse': warehouse.name if warehouse else '',
            'warehouse_code': '', 'business_type': '', 'material_code': '',
            'supplier_id': 0, 'supplier': '', 'customer': '', 'status': '',
            'sort_field': '', 'sort_order': 'asc', 'page': 1, 'page_size': 1,
            'hide_zero': False, 'export': '',
        }
        payload = build_report_payload(report_type, filters)
        return payload['title'], payload['columns']
    except Exception:  # noqa: BLE001 列定义不可达时由调用方给指引
        return None
