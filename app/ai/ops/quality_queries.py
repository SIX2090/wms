"""AI-R15 质量样本及 AI-R17-F02 单日指标查询，保留原始日期边界。"""
from datetime import datetime, timedelta
import logging

from db import db
from models import (
    AdjustmentOrder, AfterSaleOutOrder, InOrder, InventoryCheck, OutOrder,
    PurchaseRequest, TransferOrder, User,
)
from models.ai import AIDraftIdempotency, AIFieldFeedback


def _parse_iso_cutoff(iso_str: str):
    """解析截止日期 ISO8601 字符串。"""
    if not iso_str:
        return None
    try:
        s = iso_str
        if s.endswith('Z'):
            s = s[:-1] + '+00:00'
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _ai_bq_query_samples(filter_dict=None, *, strict=False):
    """AI-R15 查询业务质量样本（按天 + 维度聚合）。

    样本聚合单元：(day, role, source, model, prompt_hash, schema_version)
    - 字段级指标（classification/header/line/material/correction）来自 AIFieldFeedback
    - 草稿/拦截指标（draft_adoption/duplicate_interception）来自 AIDraftIdempotency
    - 草稿数据无 model/prompt_hash/schema_version，独立成样本（这些维度为空字符串）

    应用入口将此查询注入质量路由，纯指标测试可直接构造样本。
    """
    from ai.ops.business_quality import QualitySample

    filter_dict = filter_dict or {}
    samples: list[QualitySample] = []
    try:
        # ---- 1. 聚合 AIFieldFeedback（字段级指标）----
        fb_query = AIFieldFeedback.query
        if filter_dict.get('role'):
            fb_query = fb_query.join(User, AIFieldFeedback.user_id == User.id).filter(User.role == filter_dict['role'])
        if filter_dict.get('source'):
            fb_query = fb_query.filter(AIFieldFeedback.source == filter_dict['source'])
        if filter_dict.get('model'):
            fb_query = fb_query.filter(AIFieldFeedback.model == filter_dict['model'])
        if filter_dict.get('prompt_hash'):
            fb_query = fb_query.filter(AIFieldFeedback.prompt_hash == filter_dict['prompt_hash'])
        if filter_dict.get('schema_version'):
            fb_query = fb_query.filter(AIFieldFeedback.schema_version == filter_dict['schema_version'])
        if filter_dict.get('time_start'):
            ts = _parse_iso_cutoff(filter_dict['time_start'])
            if ts:
                fb_query = fb_query.filter(AIFieldFeedback.created_at >= ts)
        if filter_dict.get('time_end'):
            te = _parse_iso_cutoff(filter_dict['time_end'])
            if te:
                fb_query = fb_query.filter(AIFieldFeedback.created_at <= te)

        fb_rows = fb_query.all()

        # 字段分类常量（与 field_feedback.py 对齐）
        _CLASSIFICATION_FIELDS = ('document_type',)
        _HEADER_FIELDS = ('supplier', 'customer', 'order_no', 'date')
        _MATERIAL_FIELDS = ('code', 'name')

        fb_groups: dict[tuple, dict[str, int]] = {}
        for row in fb_rows:
            day = row.created_at.strftime('%Y-%m-%d') if row.created_at else 'unknown'
            role = (row.user.role if row.user else '') or ''
            key = (day, role, row.source or '', row.model or '', row.prompt_hash or '', row.schema_version or '')
            g = fb_groups.setdefault(key, {
                'classification_total': 0, 'classification_correct': 0,
                'header_total': 0, 'header_correct': 0,
                'line_expected': 0, 'line_recalled': 0,
                'material_total': 0, 'material_matched': 0,
                'field_total': 0, 'field_corrected': 0,
            })
            fname = (row.field_name or '').lower()
            # adopted=False 表示用户未修正（原值正确）；adopted=True 表示被修正（原值错误）
            is_correct = 0 if row.adopted else 1
            is_corrected = 1 if row.adopted else 0

            if fname in _CLASSIFICATION_FIELDS:
                g['classification_total'] += 1
                g['classification_correct'] += is_correct
            if fname in _HEADER_FIELDS:
                g['header_total'] += 1
                g['header_correct'] += is_correct
            if row.line_index is not None and row.line_index >= 0:
                g['line_expected'] += 1
                g['line_recalled'] += is_correct
                if fname in _MATERIAL_FIELDS:
                    g['material_total'] += 1
                    g['material_matched'] += is_correct
            g['field_total'] += 1
            g['field_corrected'] += is_corrected

        for key, g in fb_groups.items():
            samples.append(QualitySample(
                sample_id=f'fb-{key[0]}-{key[1]}-{key[2]}-{key[3]}',
                occurred_at=key[0],
                role=key[1], source=key[2], model=key[3],
                prompt_hash=key[4], schema_version=key[5],
                classification_total=g['classification_total'],
                classification_correct=g['classification_correct'],
                header_total=g['header_total'],
                header_correct=g['header_correct'],
                line_expected=g['line_expected'],
                line_recalled=g['line_recalled'],
                material_total=g['material_total'],
                material_matched=g['material_matched'],
                field_total=g['field_total'],
                field_corrected=g['field_corrected'],
                draft_total=0, draft_adopted=0,
                request_total=0, request_intercepted=0,
            ))

        # ---- 2. 聚合 AIDraftIdempotency（草稿采用 + 重复拦截）----
        di_query = AIDraftIdempotency.query
        if filter_dict.get('role'):
            di_query = di_query.join(User, AIDraftIdempotency.user_id == User.id).filter(User.role == filter_dict['role'])
        if filter_dict.get('source'):
            di_query = di_query.filter(AIDraftIdempotency.source == filter_dict['source'])
        if filter_dict.get('time_start'):
            ts = _parse_iso_cutoff(filter_dict['time_start'])
            if ts:
                di_query = di_query.filter(AIDraftIdempotency.created_at >= ts)
        if filter_dict.get('time_end'):
            te = _parse_iso_cutoff(filter_dict['time_end'])
            if te:
                di_query = di_query.filter(AIDraftIdempotency.created_at <= te)

        di_rows = di_query.all()
        draft_model_map = {
            'in_order': InOrder,
            'purchase_receive': InOrder,
            'out_order': OutOrder,
            'sales_outbound': OutOrder,
            'voice_out': OutOrder,
            'after_sale_out': AfterSaleOutOrder,
            'transfer': TransferOrder,
            'check': InventoryCheck,
            'adjustment': AdjustmentOrder,
            'purchase_request': PurchaseRequest,
        }
        existing_draft_ids = {}
        ids_by_model = {}
        for row in di_rows:
            if row.status == 'completed' and row.draft_id:
                model_cls = draft_model_map.get((row.draft_type or '').strip().lower())
                if model_cls is not None:
                    ids_by_model.setdefault(model_cls, set()).add(row.draft_id)
        for model_cls, draft_ids in ids_by_model.items():
            found = db.session.query(model_cls.id).filter(model_cls.id.in_(list(draft_ids))).all()
            existing_draft_ids[model_cls] = {item[0] for item in found}

        di_groups: dict[tuple, dict[str, int]] = {}
        for row in di_rows:
            day = row.created_at.strftime('%Y-%m-%d') if row.created_at else 'unknown'
            role = (row.user.role if row.user else '') or ''
            # 草稿数据无 model/prompt_hash/schema_version，用空字符串
            key = (day, role, row.source or '', '', '', '')
            g = di_groups.setdefault(key, {
                'draft_total': 0, 'draft_adopted': 0,
                'request_total': 0, 'request_intercepted': 0,
            })
            # request 指标：所有幂等记录都算一次请求
            g['request_total'] += 1
            # intercepted：status=replayed 表示命中幂等拦截（重复请求）
            if row.status == 'replayed':
                g['request_intercepted'] += 1
            # draft 指标：仅 completed 状态算有效草稿
            if row.status == 'completed':
                g['draft_total'] += 1
                # adopted：已映射实体类型须反查单据仍存在（未被人工删除弃用）；未映射类型沿用 draft_id 非空
                if row.draft_id:
                    model_cls = draft_model_map.get((row.draft_type or '').strip().lower())
                    if model_cls is None or row.draft_id in existing_draft_ids.get(model_cls, set()):
                        g['draft_adopted'] += 1

        for key, g in di_groups.items():
            samples.append(QualitySample(
                sample_id=f'di-{key[0]}-{key[1]}-{key[2]}',
                occurred_at=key[0],
                role=key[1], source=key[2], model='',
                prompt_hash='', schema_version='',
                classification_total=0, classification_correct=0,
                header_total=0, header_correct=0,
                line_expected=0, line_recalled=0,
                material_total=0, material_matched=0,
                field_total=0, field_corrected=0,
                draft_total=g['draft_total'],
                draft_adopted=g['draft_adopted'],
                request_total=g['request_total'],
                request_intercepted=g['request_intercepted'],
            ))
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R15 查询样本异常: {exc}')
        if strict:
            raise
        return []
    return samples


def _ai_f02_query_daily_quality(target_date):
    """AI-R17-F02 ORM adapter：查询指定日期的七项质量指标聚合。

    复用 _ai_bq_query_samples 的口径，但按单日筛选。
    返回 {metric: {numerator, denominator, rate}}。
    """
    from ai.ops.business_quality import ALL_METRICS, compute_business_quality
    day_start = datetime.strptime(target_date, '%Y-%m-%d')
    day_end = day_start + timedelta(days=1)
    result = {}
    try:
        samples = _ai_bq_query_samples({
            'time_start': day_start.isoformat(),
            # Shared quality filters include their end point. Keep this
            # natural-day consumer strictly before the following midnight.
            'time_end': (day_end - timedelta(microseconds=1)).isoformat(),
        }, strict=True)
        # ORM adapter returns QualitySample counters, not per-metric dicts.
        metrics = compute_business_quality(samples).metrics
        for metric in ALL_METRICS:
            value = metrics[metric]
            result[metric] = {
                'numerator': value.numerator,
                'denominator': value.denominator,
                'rate': round(value.rate, 6),
            }
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 单日质量指标查询异常: {exc}')
        result = {}  # Missing measurements must remain unknown, not synthetic zeros.
    return result
