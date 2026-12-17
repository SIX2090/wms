"""Excel 模板启停状态读取，供模板模型和打印服务共用。"""
DISABLED_PRINT_TEMPLATE_SETTING_KEY = 'disabled_print_template_ids'


def get_disabled_print_template_ids():
    """读取已停用的 ExcelPrintTemplate ID 集合（复用现有 SystemSetting，零 DDL）。"""
    import json
    try:
        from core.setting_record import SystemSetting
        row = SystemSetting.query.filter_by(key=DISABLED_PRINT_TEMPLATE_SETTING_KEY).first()
        if not row or not (row.value or '').strip():
            return set()
        data = json.loads(row.value)
        if not isinstance(data, list):
            return set()
        result = set()
        for item in data:
            try:
                tid = int(item)
            except (TypeError, ValueError):
                continue
            if tid > 0:
                result.add(tid)
        return result
    except Exception:  # noqa: BLE001 - 无应用上下文或表缺失时视作全部启用
        return set()


def is_print_template_active(template_or_id, disabled_ids=None):
    """判断打印模板是否处于启用状态。"""
    tid = getattr(template_or_id, 'id', template_or_id)
    if tid is None:
        return True
    try:
        tid_int = int(tid)
    except (TypeError, ValueError):
        return True
    disabled = get_disabled_print_template_ids() if disabled_ids is None else disabled_ids
    return tid_int not in disabled
