"""人工复核后的物料合并。调用方持锁并负责提交或异常回滚。"""
from flask import current_app as app

from db import db
from models import MaterialImage
from services.material_merge_preview import (
    MATERIAL_MERGE_REF_TABLES, _prepare_material_merge,
    _merge_reference_values, _merge_result,
)


def merge_material_duplicates(target_id, source_id, keep_alias=True, identity_confirmed=False):
    """把 source 物料合并进 target 物料 —— **一个物料只保留一个物料编号**。

    为什么不是「停用」：停用后档案与编号仍在库里，仍是一物两码。业务口径要求
    重复的两个编码必须合成一个（2026-09-25）。

    步骤：
      1. MATERIAL-MERGE-HUMAN-001：属性差异须人工确认，系统不判断是否同物料
      2. MATERIAL_MERGE_REF_TABLES 全部改指（通用明细/流水表）
      3. location_inventory 按（仓库 + 库位）合并数量，不留同键两行
      4. 库存累加：① 总账 = target.stock + source.stock
      5. 被并掉的编码转存为物料别名 —— 现场常有人拿旧编码扫码/搜索
      6. 删除被并掉的物料档案
      7. 三账恒等式复检：① == Σ③（开库位管理时还要求 ① == Σ②）

    返回统计 dict。不可合并时抛 ValueError（调用方回滚事务）。
    """
    from services import warehouse_stock_service as stock
    from services.stock_maintenance import StockMaintenance

    # 注意：生产布局下 app 不是包，只能 `from services.xxx import`
    # （BUG-2026-09-06-003；`from app.services.xxx import` 会 ModuleNotFoundError）
    from services.warehouse_stock_service import verify_material_three_ledgers
    from utils import sync_material_primary_image

    target, source, stats, ok_before_target, ok_before_source = _prepare_material_merge(
        target_id, source_id, identity_confirmed, verify_material_three_ledgers)

    prev_target_image = target.image
    prev_source_image = source.image

    # 2) 明细 / 流水表：改指（同步冗余字段，防止合并后采购申请/BOM仍指向已删旧编码）
    for name in MATERIAL_MERGE_REF_TABLES:
        if name == "stock_transaction":  # 由集中入口和库位、期初一起改指
            continue
        tbl = db.metadata.tables.get(name)
        if tbl is None or 'material_id' not in tbl.c:
            continue
        if name == 'material_brand_identity':
            from sqlalchemy import select as sa_select
            bind_tbl = db.metadata.tables.get('material_barcode_binding')
            target_keys = {
                (row.brand_id, row.identity_type, row.normalized_value): row.id
                for row in db.session.execute(
                    sa_select(tbl.c.id, tbl.c.brand_id, tbl.c.identity_type, tbl.c.normalized_value)
                    .where(tbl.c.material_id == target.id)
                )
            }
            src_rows = list(db.session.execute(
                sa_select(tbl.c.id, tbl.c.brand_id, tbl.c.identity_type, tbl.c.normalized_value)
                .where(tbl.c.material_id == source.id)
            ))
            for src_row in src_rows:
                key = (src_row.brand_id, src_row.identity_type, src_row.normalized_value)
                if key in target_keys:
                    if bind_tbl is not None:
                        db.session.execute(
                            bind_tbl.update().where(bind_tbl.c.identity_id == src_row.id)
                            .values(identity_id=target_keys[key])
                        )
                    db.session.execute(tbl.delete().where(tbl.c.id == src_row.id))
                else:
                    db.session.execute(tbl.update().where(tbl.c.id == src_row.id).values(material_id=target.id))
            if src_rows:
                stats['tables'][name] = len(src_rows)
            continue
        update_values = _merge_reference_values(name, tbl, target)
        res = db.session.execute(
            tbl.update().where(tbl.c.material_id == source.id).values(**update_values))
        if res.rowcount:
            stats['tables'][name] = res.rowcount

    # 2b) BOM 产品编码/名称同步（与 edit_material 级联口径一致）
    bom_tbl = db.metadata.tables.get('bom')
    if bom_tbl is not None and 'product_code' in bom_tbl.c and source.code:
        bom_vals = {'product_code': target.code}
        if 'product_name' in bom_tbl.c:
            bom_vals['product_name'] = target.name
        bom_res = db.session.execute(
            bom_tbl.update().where(bom_tbl.c.product_code == source.code).values(**bom_vals))
        if bom_res.rowcount:
            stats['tables']['bom'] = bom_res.rowcount

    # 2c) 合并物料图片去重、重排并同步主图（Material.image），兼容无 material_image 记录的历史单图
    merged_images = (
        MaterialImage.query.filter_by(material_id=target.id)
        .order_by(MaterialImage.sort_order.asc(), MaterialImage.id.asc())
        .all()
    )
    seen_img_paths = set()
    kept_images = []
    for img_row in merged_images:
        norm_path = (img_row.image or '').strip()
        if norm_path and norm_path in seen_img_paths:
            db.session.delete(img_row)
            continue
        if norm_path:
            seen_img_paths.add(norm_path)
        kept_images.append(img_row)
    for idx, img_row in enumerate(kept_images):
        img_row.sort_order = idx
    db.session.flush()
    sync_material_primary_image(target)
    if not target.image:
        target.image = prev_target_image or prev_source_image

    ok, moved = stock.apply_stock_delta(target, float(source.stock or 0),
                                       transaction_type=StockMaintenance.MERGE, reference_id=source.id)
    if not ok:
        raise ValueError(moved)
    stats['tables'].update(moved)
    stats['stock_after'] = float(target.stock or 0)

    # 5) 旧编码转别名（扫码 / 搜索旧编号仍能命中保留物料）
    if keep_alias and (source.code or '').strip():
        try:
            from ai.documents.matching import _ai_learn_material_alias
            row = _ai_learn_material_alias(source.code, target.id,
                                           source='material_merge')
            stats['alias'] = source.code if row else None
        except Exception as exc:  # 别名写不进去不能连累合并本身
            app.logger.warning('合并物料后写入旧编码别名失败：%s', exc)
    alias_tbl = db.metadata.tables.get('ai_material_alias')
    if alias_tbl is not None:
        res = db.session.execute(
            alias_tbl.update().where(alias_tbl.c.material_id == source.id).values(
                material_id=target.id))
        if res.rowcount:
            stats['tables']['ai_material_alias'] = res.rowcount

    source_code = source.code
    source_id_val = source.id
    db.session.flush()

    # 6) 删除被并掉的档案
    db.session.delete(source)
    db.session.flush()

    # 7) 三账复检。只有「合并前两边都对、合并后不对」才算合并把账搞歪了 ——
    #    那必须报错。若合并前就已经对不上，只是如实记录，不阻断。
    ok, detail = verify_material_three_ledgers(target.id)
    return _merge_result(stats, ok, detail, ok_before_target, ok_before_source, source_code, source_id_val)
