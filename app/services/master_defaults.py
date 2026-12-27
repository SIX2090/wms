"""显式初始化时种入仓库和物料分类，已有资料沿用原有匹配规则。"""
from db import db
from models import MaterialCategory, Warehouse


DEFAULT_WAREHOUSES = (
    {'code': 'WH001', 'name': '材料仓', 'type': '原料仓'},
    {'code': 'WH002', 'name': '成品仓', 'type': '成品仓'},
    {'code': 'WH003', 'name': '半成品仓', 'type': '半成品仓'},
)


def ensure_default_warehouses(defaults):
    """Keep legacy document warehouse choices available in warehouse master data."""
    changed = False
    for item in defaults:
        if Warehouse.query.filter_by(name=item['name']).first():
            continue

        code = item['code']
        suffix = 1
        while Warehouse.query.filter_by(code=code).first():
            suffix += 1
            code = f'WH{suffix:03d}'

        db.session.add(Warehouse(
            code=code,
            name=item['name'],
            type=item['type'],
            status='active',
            remark='系统默认仓库'
        ))
        changed = True

    if changed:
        db.session.commit()


def _bind_category_defaults(startup_db_upgrade_disabled):
    def ensure_material_category_tree_defaults():
        """Create practical root categories and attach existing flat categories once."""
        if startup_db_upgrade_disabled():
            return

        roots = [
            ('100', '配件/耗材'),
            ('200', '组件配件'),
            ('300', '整机设备'),
            ('400', '设备成品'),
        ]
        root_by_code = {}
        changed = False
        for code, name in roots:
            root = MaterialCategory.query.filter_by(code=code).first()
            if not root:
                root = MaterialCategory.query.filter_by(name=name).first()
                if root:
                    root.code = code
                    root.parent_id = None
                    changed = True
                else:
                    root = MaterialCategory(code=code, name=name)
                    db.session.add(root)
                    db.session.flush()
                    changed = True
            root_by_code[code] = root

        mapping = {
            '1': root_by_code['100'].id,
            '2': root_by_code['200'].id,
            '3': root_by_code['300'].id,
            '4': root_by_code['400'].id,
        }
        for cat in MaterialCategory.query.order_by(MaterialCategory.code.asc()).all():
            if cat.code in root_by_code or cat.parent_id:
                continue
            parent_id = mapping.get((cat.code or '')[:1])
            if parent_id and parent_id != cat.id:
                cat.parent_id = parent_id
                changed = True

        if changed:
            db.session.commit()

    return ensure_material_category_tree_defaults
