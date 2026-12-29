"""仅由库存集中入口在原维护事务内调用，不新增收发，不提交。"""
from enum import Enum, auto

from sqlalchemy import select as sa_select

from db import db
from models import StockTransaction
from services.material_merge_preview import _merged_opening_values


class StockMaintenance(Enum):
    MERGE = auto()
    RESET = auto()


def _merge_stock_facts(target, source):
    """由 apply_stock_delta 核实来源后在同一事务中改指原凭证。"""
    stats = {'tables': {}}
    moved = StockTransaction.query.filter_by(material_id=source.id).update(
        {StockTransaction.material_id: target.id}, synchronize_session='fetch')
    if moved:
        stats['tables']['stock_transaction'] = moved
    # 3) 库位账：同 (仓库 + 库位) 合并数量，否则改指
    li = db.metadata.tables.get('location_inventory')
    merged = 0
    if li is not None:
        for row in db.session.execute(
                sa_select(li).where(li.c.material_id == source.id)).fetchall():
            dup = db.session.execute(
                sa_select(li).where(
                    li.c.material_id == target.id,
                    li.c.warehouse_id == row.warehouse_id,
                    li.c.location == row.location,
                )).fetchone()
            if dup is not None:
                db.session.execute(
                    li.update().where(li.c.id == dup.id).values(
                        quantity=(dup.quantity or 0) + (row.quantity or 0)))
                db.session.execute(li.delete().where(li.c.id == row.id))
            else:
                db.session.execute(
                    li.update().where(li.c.id == row.id).values(
                        material_id=target.id))
            merged += 1
    if merged:
        stats['tables']['location_inventory'] = merged

    # 3b) 期初库存：按 (仓库 + 单据) 合并数量与金额，避免 uix_opening_stock_line_doc 唯一约束冲突（PC-P0-08）
    os_tbl = db.metadata.tables.get('opening_stock')
    os_merged = 0
    if os_tbl is not None:
        for row in db.session.execute(
                sa_select(os_tbl).where(os_tbl.c.material_id == source.id)).fetchall():
            wh_cond = (os_tbl.c.warehouse_id.is_(None) if row.warehouse_id is None
                       else os_tbl.c.warehouse_id == row.warehouse_id)
            doc_cond = (os_tbl.c.doc_id.is_(None) if row.doc_id is None
                        else os_tbl.c.doc_id == row.doc_id)
            dup = db.session.execute(
                sa_select(os_tbl).where(
                    os_tbl.c.material_id == target.id,
                    wh_cond,
                    doc_cond,
                )).fetchone()
            if dup is not None:
                # AUD-001：保持 4 位十进制精度，防止截断历史 4 位期初量导致后续回冲校验失败；
                # 并在删除源期初行前将对应 opening_stock 流水 reference_id 原子改指到目标行 dup.id。
                new_qty, new_amt, new_price = _merged_opening_values(dup, row)
                db.session.execute(
                    os_tbl.update().where(os_tbl.c.id == dup.id).values(
                        quantity=new_qty,
                        amount=new_amt,
                        price=new_price,
                    ))
                st_tbl = db.metadata.tables.get('stock_transaction')
                if st_tbl is not None:
                    db.session.execute(
                        st_tbl.update().where(
                            st_tbl.c.reference_type == 'opening_stock',
                            st_tbl.c.reference_id == row.id,
                        ).values(reference_id=dup.id, material_id=target.id)
                    )
                db.session.execute(os_tbl.delete().where(os_tbl.c.id == row.id))
            else:
                db.session.execute(
                    os_tbl.update().where(os_tbl.c.id == row.id).values(
                        material_id=target.id))
            os_merged += 1
    if os_merged:
        stats['tables']['opening_stock'] = os_merged

    return stats['tables']
