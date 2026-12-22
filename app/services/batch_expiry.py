"""入/出库批量导入常量与行级有效期解析（in_order、batch_import、export 共用）。"""
from datetime import date as _date, datetime as _datetime

IN_ORDER_IMPORT_TYPES = ('采购入库', '产品入库', '其他入库')
OUT_ORDER_IMPORT_TYPES = ('领料单', '其他出库')


def _parse_item_expiry_date(value):
    """P0 批次/有效期捕获：解析行级有效期（到日）。

    返回 (date_obj, err_msg)。空值归一化为 None。
    兼容从 Excel/WPS 直接复制粘贴的常见写法：
    ``2026-09-19`` / ``2026/9/19`` / ``2026.9.19`` / ``2026年9月19日``，
    并自动剥离单元格附带的时间部分（``2026/9/19 0:00``、``2026-09-19 08:30:00``）。
    非法格式返回错误提示，不静默丢弃。
    """
    if value is None:
        return None, None
    # Excel 单元格（openpyxl）常给 datetime，必须先降成日期，否则会把时间部分
    # 一起写进 db.Date 列（SQLite 宽容、MySQL/PG 会报错或截断）。datetime 是
    # date 的子类，所以这一支必须放在 isinstance(..., date) 之前。
    if isinstance(value, _datetime):
        return value.date(), None
    if isinstance(value, _date):
        return value, None
    raw = str(value).strip()
    if not raw:
        return None, None
    # Excel/WPS 单元格常带时间后缀，只取日期部分
    raw = raw.split()[0] if ' ' in raw else raw
    raw = raw.replace('年', '-').replace('月', '-').replace('日', '')
    normalized = raw.replace('/', '-').replace('.', '-')
    parts = normalized.split('-')
    if len(parts) != 3:
        return None, '有效期格式不正确，应为 YYYY-MM-DD'
    try:
        return _date(int(parts[0]), int(parts[1]), int(parts[2])), None
    except (TypeError, ValueError):
        return None, '有效期格式不正确，应为 YYYY-MM-DD'
