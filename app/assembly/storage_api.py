"""历史 SQLite 兼容入口和升级清单。"""

from sqlite_startup import _sqlite_table_has_print_job, _startup_backup_interval_seconds
from legacy_stock_tables import (
    _next_opening_stock_doc_no,
    _create_opening_stock_doc_table,
    _backfill_opening_stock_docs,
    _opening_stock_legacy_unique_index,
    _opening_stock_rebuild_table,
    _location_inventory_rebuild_table,
)
from sqlite_startup import _backfill_single_warehouse, _sync_default_print_templates
from sqlite_startup import configure_sqlite_maintenance
from sqlite_printing_schema import (
    ensure_print_job_columns,
    ensure_excel_print_template_table,
    ensure_department_table,
    ensure_outbound_department_columns,
)
from sqlite_inventory_schema import (
    ensure_stock_transaction_warehouse_id_column,
    ensure_inventory_check_columns,
    ensure_material_status_column,
    ensure_material_dedupe_unique_index,
)
from sqlite_order_schema import (
    ensure_sales_return_source_columns,
    ensure_purchase_return_source_columns,
    ensure_in_order_item_batch_columns,
)
from sqlite_opening_schema import (
    ensure_opening_stock_doc_table,
    cleanup_dangling_opening_stock_transactions,
    ensure_opening_stock_doc_columns,
)
