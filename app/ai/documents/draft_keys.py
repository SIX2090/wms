"""AI-R01 从原业务明细、来源和确认凭据计算草稿身份。"""


def _ai_draft_business_key_from_items(items, extra=None):
    """由解析后的物料明细构造幂等业务关键字段。

    items 为 (material, quantity) 或 (material_id, quantity) 元组列表；
    extra 用于附加仓库、订单等非明细业务字段。
    """
    normalized = []
    for entry in items or []:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            material = entry[0]
            quantity = entry[1]
            material_id = getattr(material, 'id', None) or material
            try:
                qty = round(float(quantity or 0), 6)
            except (TypeError, ValueError):
                qty = 0
            normalized.append((int(material_id or 0), qty))
    normalized.sort(key=lambda row: (row[0], row[1]))
    business = {'items': normalized}
    if extra:
        for key in sorted(extra):
            business[key] = extra[key]
    return business


def _ai_draft_identity_extra(*, extra=None, external_message_id=None, document_job_id=None,
                             confirmation_token=None, request_id=None):
    """按“同一次到货业务”构造幂等身份键（AUD-006）。

    优先级：原消息 ID > document_job_id > confirmation_token > 显式 request_id。
    有可靠身份标识时，同一通知双击/断网重试/隔天补传恒复用同一槽位，而两次独立到货各占独立槽位。
    """
    merged = dict(extra or {})
    ext_id = str(external_message_id or '').strip()
    if ext_id:
        merged['external_message_id'] = ext_id[:120]
        return merged
    if document_job_id not in (None, ''):
        try:
            merged['document_job_id'] = int(document_job_id)
            return merged
        except (TypeError, ValueError):
            pass
    tok = str(confirmation_token or '').strip()
    if tok:
        merged['confirmation_token'] = tok[:64]
        return merged
    req_id = str(request_id or '').strip()
    if req_id:
        merged['request_id'] = req_id[:120]
    return merged
