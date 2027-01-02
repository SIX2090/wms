"""Bind human merge consent to the reviewed pair and current affected data."""
import hashlib
import json

from flask import current_app
from flask_login import current_user
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import select

from db import db
from models import AdjustmentOrder, AdjustmentOrderItem, BOM, BOMItem, InventoryCheck, InventoryCheckItem, Material
from services.material_lookup import _material_dedupe_key
from utils import format_quantity, round_to_2_decimals

PREVIEW_MAX_AGE = 300

# 引用 material_id 的表漏掉任何一张都会留下指向
# 已删除物料的孤儿行。新增引用表必须同步下面的常量，
# test_material_merge_covers_all_ref_tables 会拦住漏改。
MATERIAL_MERGE_REF_TABLES = (
    'adjustment_order_item',
    'after_sale_out_order_item',
    'ai_document_item',
    'bom_item',
    'in_order_item',
    'inventory_check_item',
    'inventory_check_scan_item',
    'material_image',
    'material_pack',
    'manufacturer_reference',
    'material_brand_identity',
    'material_barcode_binding',
    'out_order_item',
    'production_requisition_item',
    'project_bom_item',
    'purchase_order_item',
    'purchase_request_item',
    'sales_order_item',
    'stock_transaction',
    'subcontract_issue_item',
    'subcontract_item',
    'subcontract_receive_item',
    'transfer_order_item',
    'work_order',
    'work_order_material',
    'mrp_run_item',
)

# 需要「按维度合并数量」而不是简单改指的表：
# - location_inventory：同一 (物料, 仓库, 库位) 只允许一条；
# - opening_stock：同一 (物料, 仓库, 单据) 受唯一约束 uix_opening_stock_line_doc 限制，
#   直接改指会在同单据同仓库下触发 IntegrityError。
MATERIAL_MERGE_QUANTITY_TABLES = ('location_inventory', 'opening_stock')


class MergePreviewChanged(ValueError):
    """The previous review no longer authorizes this operation."""


def check_material_merge_bom(target, source):
    """合并两个节点会把它们之间任一方向的有向路径闭合成环。"""

    versions = {target.code: set(), source.code: set()}
    for code, version in db.session.execute(
        select(BOM.product_code, BOM.version).where(BOM.product_code.in_((target.code, source.code)))
    ):
        versions[code].add(version)
    if versions[target.code] & versions[source.code]:
        raise ValueError('合并后同一产品将存在同版本 BOM，请先核对两个物料的 BOM 版本。')
    if not any(versions.values()):
        return

    # 与普通 BOM 编辑一致，停用配方也禁止直接自引。跨级检查只沿启用及历史空状态的边。
    edges = select(BOM.product_code, Material.code).select_from(BOM).join(
        BOMItem, BOMItem.bom_id == BOM.id
    ).join(Material, Material.id == BOMItem.material_id).where(
        db.or_(BOM.status == 'active', BOM.status.is_(None),
               db.and_(BOM.product_code == source.code, BOMItem.material_id == target.id),
               db.and_(BOM.product_code == target.code, BOMItem.material_id == source.id))
    )
    children = {}
    for parent, child in db.session.execute(edges):
        children.setdefault(parent.strip().lower(), set()).add(child.strip().lower())
    a, b = source.code.strip().lower(), target.code.strip().lower()
    for start, end in ((a, b), (b, a)):
        pending = list(children.get(start, ()))
        visited = set()
        while pending:
            code = pending.pop()
            if code == end:
                raise ValueError('合并后普通 BOM 将循环引用，请先核对两个物料的上下级关系。')
            if code not in visited:
                visited.add(code)
                pending.extend(children.get(code, ()))


def _material_merge_check_pair(target_id, source_id, identity_confirmed=False):
    """合并前校验：存在性/单位；属性差异由人工确认。返回 (target, source)。"""
    target = db.session.get(Material, target_id)
    source = db.session.get(Material, source_id)
    if not target or not source:
        raise ValueError('物料不存在')
    if target.id == source.id:
        raise ValueError('不能把物料合并到它自己')
    if target.unit_id != source.unit_id:
        raise ValueError('库存单位不一致，不能直接累加数量；需先核对换算及历史数量后另行处理。')
    from models import ManufacturerReference, MaterialBrandIdentity, MaterialPack, WorkAlternative
    # 已停用的包装和替代规则仍可能由历史行引用，禁止通过合并悄悄改指。
    pair = (target.id, source.id)
    if MaterialPack.query.filter(MaterialPack.material_id.in_(pair)).first():
        raise ValueError('物料已有包装记录，不能直接合并')
    if WorkAlternative.query.filter(db.or_(WorkAlternative.original_id.in_(pair),
                                           WorkAlternative.actual_id.in_(pair))).first():
        raise ValueError('物料已有替代料记录，不能直接合并')
    from services.brand_registry import _brand_table_ready, resolve_brand
    from services.brand_rules import material_matches_brand_identity
    from services.scan_identity import _brand, matches_schneider_spec
    references = dict(db.session.query(ManufacturerReference.material_id, ManufacturerReference.reference)
                      .filter(ManufacturerReference.material_id.in_((target.id, source.id))).all())
    if references:
        other = target if source.id in references else source
        if (len(references) != 1 or not _brand(other.brand) or
                not matches_schneider_spec(other.spec, next(iter(references.values())))):
            raise ValueError('原厂订货号未核对一致，不能合并已登记订货号的物料。')
    if _brand_table_ready():
        mbi_tbl = db.metadata.tables.get('material_brand_identity')
        mbi_rows = list(db.session.execute(
            select(mbi_tbl.c.material_id, mbi_tbl.c.brand_id, mbi_tbl.c.identity_type, mbi_tbl.c.normalized_value)
            .where(mbi_tbl.c.material_id.in_((target.id, source.id)))
        )) if mbi_tbl is not None else []
        if mbi_rows:
            by_mid = {target.id: [], source.id: []}
            for r in mbi_rows:
                by_mid[r.material_id].append(r)
            if by_mid[target.id] and by_mid[source.id]:
                t_keys = {(r.brand_id, r.identity_type, r.normalized_value) for r in by_mid[target.id]}
                s_keys = {(r.brand_id, r.identity_type, r.normalized_value) for r in by_mid[source.id]}
                if t_keys != s_keys:
                    raise ValueError('两个物料已登记的原厂品牌标识不一致，不能合并。')
            else:
                src_list = by_mid[source.id] or by_mid[target.id]
                other = target if by_mid[source.id] else source
                other_brand, _ = resolve_brand(other.brand)
                for ident in src_list:
                    if not other_brand or other_brand.id != ident.brand_id or not material_matches_brand_identity(
                        other.spec or '', other.name or '', other_brand, ident.identity_type, ident.normalized_value
                    ):
                        raise ValueError('原厂订货号未核对一致，不能合并已登记订货号的物料。')
    from services.material_merge_guard import detect_material_merge_critical_conflicts
    critical_conflicts = detect_material_merge_critical_conflicts(target, source)
    if critical_conflicts:
        raise ValueError(
            '检测到关键规格参数明显冲突，已阻止合并（即使订货号相同也禁止自动合并），请先人工核对两份档案及原厂订货号：'
            + '；'.join(critical_conflicts)
        )
    _k = _material_dedupe_key
    if not identity_confirmed and (_k(source.name), _k(source.spec), _k(source.brand)) != (
            _k(target.name), _k(target.spec), _k(target.brand)):
        raise ValueError(
            '两个物料的名称/规格/品牌不一致，需要人工确认是否同一物料。'
            '请在合并窗口核对差异并勾选人工确认，不必先修改档案。')
    engineering = db.metadata.tables.get('project_bom_item')
    if engineering is not None:
        conflict = db.session.query(engineering.c.revision_id).filter(
            engineering.c.material_id.in_((target.id, source.id)),
        ).group_by(engineering.c.revision_id).having(
            db.func.count(db.distinct(engineering.c.material_id)) > 1,
        ).first()
        if conflict:
            raise ValueError('两种物料同时出现在同一工程 BOM 版本中，不能直接合并，请核对历史用料')
    check_material_merge_bom(target, source)
    return target, source


def material_merge_preview(target_id, source_id, allow_identity_difference=False):
    """合并前的影响面统计（**只读**）：把影响摆出来，UI 上做二次确认。

    合并会改写历史单据的物料指向（单据上显示的编号会变成保留的那一个），
    不可逆，所以必须先看得见影响、再让人点头。
    """
    from sqlalchemy import func as sa_func
    from sqlalchemy import select as sa_select

    target, source = _material_merge_check_pair(target_id, source_id, allow_identity_difference)
    tables = {}
    for name in tuple(MATERIAL_MERGE_REF_TABLES) + tuple(MATERIAL_MERGE_QUANTITY_TABLES) + ('ai_material_alias',):
        tbl = db.metadata.tables.get(name)
        if tbl is None or 'material_id' not in tbl.c:
            continue
        n = db.session.execute(
            sa_select(sa_func.count()).select_from(tbl).where(
                tbl.c.material_id == source.id)
        ).scalar() or 0
        if n:
            tables[name] = n
    bom_tbl = db.metadata.tables.get('bom')
    if bom_tbl is not None and 'product_code' in bom_tbl.c and source.code:
        bom_n = db.session.execute(
            sa_select(sa_func.count()).select_from(bom_tbl).where(
                bom_tbl.c.product_code == source.code)
        ).scalar() or 0
        if bom_n:
            tables['bom'] = bom_n
    return {
        'target': {'id': target.id, 'code': target.code, 'name': target.name,
                   'spec': target.spec or '', 'brand': target.brand or '',
                   'storage_location': target.storage_location or '',
                   'stock': float(format_quantity(target.stock or 0) or 0), 'unit': target.unit.name if target.unit else '', 'status': target.status},
        'source': {'id': source.id, 'code': source.code, 'name': source.name,
                   'spec': source.spec or '', 'brand': source.brand or '',
                   'storage_location': source.storage_location or '',
                   'stock': float(format_quantity(source.stock or 0) or 0), 'unit': source.unit.name if source.unit else '', 'status': source.status},
        'stock_after': float(format_quantity(float(target.stock or 0) + float(source.stock or 0)) or 0),
        'tables': tables,
        'total_rows': sum(tables.values()),
    }


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='material-merge-preview-v1')

def _fingerprint(preview):
    pair = sorted((preview['source']['id'], preview['target']['id']))
    digest = hashlib.sha256(json.dumps(preview, sort_keys=True, ensure_ascii=False, default=str).encode('utf-8'))
    names = (Material.__tablename__, 'ai_material_alias') + tuple(MATERIAL_MERGE_REF_TABLES) + tuple(MATERIAL_MERGE_QUANTITY_TABLES)
    for name in sorted(set(names)):
        table = db.metadata.tables.get(name)
        if table is None:
            continue
        column = table.c.id if name == Material.__tablename__ else table.c.get('material_id')
        if column is None:
            continue
        query = select(table).where(column.in_(pair)).order_by(*table.primary_key.columns)
        for row in db.session.execute(query):
            value = [name, dict(row._mapping)]
            digest.update(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode('utf-8'))
    return digest.hexdigest()

def issue_merge_preview(preview, keep_alias=True):
    """No writes: return the displayed preview with an expiring signed receipt."""
    claim = {'source': preview['source']['id'], 'target': preview['target']['id'],
             'actor': str(current_user.get_id()), 'keep_alias': bool(keep_alias),
             'fingerprint': _fingerprint(preview)}
    return dict(preview, preview_token=_signer().dumps(claim))

def require_merge_preview(token, target_id, source_id, keep_alias, identity_confirmed):
    """Verify consent and recheck under the same write transaction as merging."""
    message = '预览已变化或失效，请重新预览并确认合并影响。'
    expected = {'source': source_id, 'target': target_id,
                'actor': str(current_user.get_id()), 'keep_alias': bool(keep_alias)}
    try:
        claim = _signer().loads(token, max_age=PREVIEW_MAX_AGE)
    except (BadData, TypeError, ValueError):
        raise MergePreviewChanged(message) from None
    if not isinstance(claim, dict) or any(claim.get(key) != value for key, value in expected.items()):
        raise MergePreviewChanged(message)
    if db.session.new or db.session.dirty or db.session.deleted:
        raise MergePreviewChanged('请先保存当前修改，再重新预览合并影响。')
    # End the read-only request transaction, then reload under a real write lock.
    # This does not commit incidental user changes or release the lock before merge.
    db.session.rollback()
    if db.engine.dialect.name == 'sqlite':
        db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')
    else:
        db.session.execute(select(Material).where(Material.id.in_(sorted((target_id, source_id))))
                           .order_by(Material.id).with_for_update()).scalars().all()
    fresh = material_merge_preview(target_id, source_id, allow_identity_difference=identity_confirmed)
    if claim.get('fingerprint') != _fingerprint(fresh):
        raise MergePreviewChanged(message)


def _check_shared_inventory_documents(target, source):
    shared_checks = (
        db.session.query(InventoryCheck.check_no)
        .join(InventoryCheckItem, InventoryCheckItem.inventory_check_id == InventoryCheck.id)
        .filter(InventoryCheckItem.material_id.in_((target.id, source.id)))
        .group_by(InventoryCheck.id, InventoryCheck.check_no)
        .having(db.func.count(db.distinct(InventoryCheckItem.material_id)) > 1)
        .limit(5)
        .all()
    )
    if shared_checks:
        nos = '、'.join(row[0] for row in shared_checks if row[0])
        raise ValueError(
            f'两个物料同时存在于同一张盘点单（{nos}），直接合并会导致盘点账面与差异失真；请先处理相关盘点单后再合并'
        )
    shared_adjustments = (
        db.session.query(AdjustmentOrder.adjustment_no)
        .join(AdjustmentOrderItem, AdjustmentOrderItem.adjustment_order_id == AdjustmentOrder.id)
        .filter(
            AdjustmentOrder.status == 'pending',
            AdjustmentOrderItem.material_id.in_((target.id, source.id)),
        )
        .group_by(AdjustmentOrder.id, AdjustmentOrder.adjustment_no)
        .having(db.func.count(db.distinct(AdjustmentOrderItem.material_id)) > 1)
        .limit(5)
        .all()
    )
    if shared_adjustments:
        nos = '、'.join(row[0] for row in shared_adjustments if row[0])
        raise ValueError(
            f'两个物料同时存在于同一张待审库存调整单（{nos}），直接合并会导致调整校验失败；请先完成或撤回相关草稿后再合并'
        )


def _merged_opening_values(dup, row):
    from decimal import Decimal, ROUND_HALF_UP
    new_qty = float((
        Decimal(str(dup.quantity or 0)) + Decimal(str(row.quantity or 0))
    ).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP))
    new_amt = round_to_2_decimals((dup.amount or 0) + (row.amount or 0))
    new_price = (round_to_2_decimals(new_amt / new_qty) if new_qty > 0
                 else round_to_2_decimals(dup.price or row.price or 0))
    return new_qty, new_amt, new_price


def _prepare_material_merge(target_id, source_id, identity_confirmed, verify_ledgers):
    target, source = _material_merge_check_pair(target_id, source_id, identity_confirmed)
    # 防止同张盘点单或待审调整单内主/副物料并存导致合并后账面失真或调整校验死锁
    _check_shared_inventory_documents(target, source)
    stats = {'tables': {}, 'stock_before': float(target.stock or 0),
             'stock_source': float(source.stock or 0), 'alias': None}

    # 先记下合并前两边的三账状态：存量库可能有本来就对不上的历史行，那不是
    # 本次合并造成的，不能拿它卡住合并（否则重复编号永远清不掉），只记录。
    ok_before_target, _ = verify_ledgers(target.id)
    ok_before_source, _ = verify_ledgers(source.id)
    return target, source, stats, ok_before_target, ok_before_source


def _merge_reference_values(name, tbl, target):
    update_values = {'material_id': target.id}
    if name == 'purchase_request_item':
        if 'material_code' in tbl.c:
            update_values['material_code'] = target.code
        if 'material_name' in tbl.c:
            update_values['material_name'] = target.name
        if 'spec' in tbl.c:
            update_values['spec'] = target.spec
    return update_values


def _merge_result(stats, ok, detail, ok_before_target, ok_before_source, source_code, source_id_val):
    stats['ledger_ok'] = ok
    stats['ledger_detail'] = detail
    stats['ledger_before'] = {'target': ok_before_target, 'source': ok_before_source}
    stats['ledger_regressed'] = (not ok) and ok_before_target and ok_before_source
    stats['source_code'] = source_code
    stats['source_id'] = source_id_val
    return stats
