"""显式初始化时种入仓库和物料分类，空表才种入系统预设，已有档案由使用人维护。"""
from db import db
from models import MaterialCategory, Warehouse


DEFAULT_WAREHOUSES = (
    {'code': 'WH001', 'name': '材料仓', 'type': '原料仓'},
    {'code': 'WH002', 'name': '成品仓', 'type': '成品仓'},
    {'code': 'WH003', 'name': '半成品仓', 'type': '半成品仓'},
)


def ensure_default_warehouses(defaults):
    """Keep legacy document warehouse choices available in warehouse master data."""
    # 系统预设仅在空库播种。明确指定的兼容导入列表仍需逐项校验编码和名称。
    if defaults == DEFAULT_WAREHOUSES and Warehouse.query.first() is not None:
        return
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
        """仅在空分类表中建立初始根。启动不能根据编号推断现有分类的层级。"""
        if startup_db_upgrade_disabled() or MaterialCategory.query.first() is not None:
            return

        roots = [
            ('100', '配件/耗材'),
            ('200', '组件配件'),
            ('300', '整机设备'),
            ('400', '设备成品'),
        ]
        db.session.add_all(MaterialCategory(code=code, name=name) for code, name in roots)
        db.session.commit()

    return ensure_material_category_tree_defaults
