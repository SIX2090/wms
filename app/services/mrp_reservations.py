"""MRP 下推以原批次行和下游单据身份为准，保留释放记录。"""
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import selectinload
from models import MrpRun
from services.mrp_engine import compute_mrp_run_status


def _resize_push(kind, doc_id, number, quantities=None):
    """调用方已取得下游写锁。仅变更同时命中类型、主键、单号的下推，拒绝猜测旧来源。"""
    candidates = (MrpRun.query.filter(MrpRun.source_ids_json.contains(
        json.dumps(number, ensure_ascii=False), autoescape=True))
        .options(selectinload(MrpRun.items)).with_for_update().populate_existing())
    for run in candidates:
        meta = json.loads(run.source_ids_json)
        if not isinstance(meta, dict):
            continue
        history = meta.get('push_history') or {}
        changed = False
        seen = set()
        for row in run.items:
            records = history.get(str(row.id), [])
            matched = [r for r in records if (r.get('doc_type'), r.get('doc_id'), r.get('doc_no'))
                       == (kind, doc_id, number)]
            if not matched:
                continue
            if len(matched) != 1 or row.material_id in seen:
                raise ValueError(f'算料批次 {run.run_no} 的下推明细不唯一，请核对原单')
            seen.add(row.material_id)
            entry = matched[0]
            before = Decimal(str(entry['qty']))
            after = (quantities or {}).get(row.material_id, Decimal('0'))
            if after == before:
                continue
            new_total = Decimal(str(row.pushed_qty)) - before + after
            if new_total < 0 or new_total > Decimal(str(row.suggested_qty)):
                raise ValueError(f'数量与算料批次 {run.run_no} 剩余可下推量不符，请重新核对')
            changed = True
            meta.setdefault('push_changes', []).append(dict(entry, item_id=row.id,
                new_qty=float(after), changed_at=datetime.now().isoformat(timespec='seconds')))
            if after:
                entry['qty'] = float(after)
            else:
                records.remove(entry)
            row.pushed_qty = float(new_total)
            latest = records[-1] if records else {}
            row.pushed_doc_id = latest.get('doc_id')
            row.pushed_doc_no = latest.get('doc_no')
            row.pushed_doc_type = latest.get('doc_type')
        if changed:
            run.source_ids_json = json.dumps(meta, ensure_ascii=False)
            run.status = compute_mrp_run_status([dict(suggested_qty=i.suggested_qty,
                                                      pushed_qty=i.pushed_qty) for i in run.items])


def _sync_lines(kind, order, number):
    from db import db
    db.session.flush()
    db.session.expire(order, ['items'])
    quantities = defaultdict(Decimal)
    for item in order.items:
        quantities[item.material_id] += Decimal(str(item.quantity))
    _resize_push(kind, order.id, number, quantities)
