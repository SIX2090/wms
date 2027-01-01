"""复制物料编码及相似物料检索。"""

import re

from models import Material
from services.material_lookup import find_material_by_name_spec_brand


def generate_material_copy_code(source):
    """
    根据源物料生成新的物料编码：原物料分类 + 流水号。

    - 以源物料所属分类的编码为前缀，取该前缀下已存在物料的最大流水号 + 1，
      生成 `{分类编码}{三位流水号}`。例如分类编码 101，已有最大编号 101009，
      则复制生成 101010（流水号 009 → 010，可见三位补零）。
    - 原物料无分类时，退回到基于原编码的旧逻辑（末尾数字递增，或追加 -COPY 后缀）。
    """
    if source is None:
        raise ValueError("物料不能为空")

    # 优先使用原物料分类编码作为前缀
    category = getattr(source, 'category', None)
    prefix = (category.code if category and category.code else '').strip()
    if not prefix:
        # 原物料无分类：回退到基于原编码的旧逻辑
        source_code = (source.code or '').strip()
        if not source_code:
            raise ValueError("物料编码不能为空")
        match = re.match(r'^(.*?)(\d+)$', source_code)
        if match:
            old_prefix, number_text = match.groups()
            width = len(number_text)
            max_number = int(number_text)
            for (code,) in Material.query.with_entities(Material.code).filter(Material.code.like(f'{old_prefix}%')).all():
                code_match = re.match(rf'^{re.escape(old_prefix)}(\d+)$', code or '')
                if code_match:
                    max_number = max(max_number, int(code_match.group(1)))
            for next_number in range(max_number + 1, max_number + 10000):
                candidate = f'{old_prefix}{next_number:0{width}d}' if len(str(next_number)) <= width else f'{old_prefix}{next_number}'
                if not Material.query.filter_by(code=candidate).first():
                    return candidate
            raise ValueError("无法生成唯一编码，请检查数据")
        base_code = f"{source_code}-COPY"
        if not Material.query.filter_by(code=base_code).first():
            return base_code
        for index in range(2, 10000):
            candidate = f"{base_code}{index}"
            if not Material.query.filter_by(code=candidate).first():
                return candidate
        raise ValueError("无法生成唯一编码，请检查数据")

    # 有分类：按分类前缀 + 三位流水号（取该前缀下最大流水号 + 1）
    max_number = 0
    for (code,) in Material.query.with_entities(Material.code).filter(Material.code.like(f'{prefix}%')).all():
        code_match = re.match(rf'^{re.escape(prefix)}(\d+)$', code or '')
        if code_match:
            max_number = max(max_number, int(code_match.group(1)))
    for next_number in range(max_number + 1, max_number + 10000):
        candidate = f'{prefix}{next_number:03d}'
        if not Material.query.filter_by(code=candidate).first():
            return candidate
    raise ValueError("无法生成唯一编码，请检查数据")


def generate_material_copy_name(source_name, source_spec):
    base_name = (source_name or '').strip()
    if not base_name:
        return ''
    return base_name


def _material_similarity_key(value):
    """物料「软提示」键的强归一化：NFKC + 去全部空白 + 转小写。

    与硬挡键的关键差别：本函数对**存量行与待建输入两端**都执行，因此不受
    存量数据是否已归一化的影响，可以安全地做 NFKC。
    """
    import unicodedata

    text = unicodedata.normalize('NFKC', str(value or ''))
    return ''.join(text.split()).lower()


def material_name_spec_exists(name, spec, brand=None, exclude_id=None):
    """名称 + 规格 + 品牌 三者同时重复 → 判重（硬挡）。

    2026-09-25：判定实现已收敛到 find_material_by_name_spec_brand()，本函数只
    保留布尔语义，供手工建档 / Excel 导入的拦截点调用。不要再在这里改判据。

    为什么把 brand 加进键：业务上「同型号不同品牌」是两个物料（欧姆龙 vs 西门子
    的模拟量输入模块），不含品牌会把正常业务挡在门外；生产库实测已有 1 组同名同
    规格不同品牌（继电器底座 PF113A-E BY OMZ/C：104013 无品牌 / 112008 欧姆龙），
    说明现场就是按品牌区分物料的。
    """
    from services.brand_registry import _brand_table_ready, resolve_brand
    from services.brand_rules import extract_brand_identity
    from services.scan_identity import _STRICT_CROSS_NAME_BRANDS, _ids, _reference_key, find_brand_material_ids
    ref = _reference_key(brand, spec)
    if ref and any(mid != exclude_id for mid in _ids(ref)):
        return True
    brand_obj, _ = resolve_brand(brand) if brand else (None, 'none')
    if brand_obj and brand_obj.code != 'schneider':
        ev = extract_brand_identity(brand_obj, spec=spec or '', name=name or '')
        if ev.complete and ev.normalized_value:
            from models import MaterialBrandIdentity
            has_reg = bool(
                _brand_table_ready() and getattr(brand_obj, 'id', None)
                and MaterialBrandIdentity.query.filter_by(
                    brand_id=brand_obj.id, normalized_value=ev.normalized_value
                ).filter(MaterialBrandIdentity.material_id != (exclude_id or -1)).first()
            )
            if has_reg or brand_obj.code in _STRICT_CROSS_NAME_BRANDS:
                if any(mid != exclude_id for mid in find_brand_material_ids(brand_obj, ev.identity_type, ev.normalized_value)):
                    return True
    return find_material_by_name_spec_brand(
        name, spec, brand=brand, exclude_id=exclude_id) is not None


def find_similar_materials(name, spec, exclude_id=None, limit=5):
    """找出「忽略大小写 / 空格 / 全角 / 品牌后」与待建物料相同的已存在物料。

    只用于**软提示，不阻断保存**。定位：硬挡键按业务方口径放行了空格与大小写
    差异，但这类差异绝大多数是录入误差（生产库实测 6 组疑似一物多码里有 3 组
    正是这么进来的，且 3 组的 created_at 相差 0~3 毫秒，是同一次批量导入写入），
    静默放行等于放行一物多码。故提示「已存在近似物料」，保存与否交给录入人。

    实现说明：SQL 侧做不了 NFKC，且大小写/空格差异会让 name 本身就不相等、
    无从用索引粗筛；物料表量级（生产 1261 条）下取 5 列全量内存比较是毫秒级，
    而物料建档是低频人工操作，故直接内存比较换取口径准确。若将来物料涨到
    十万级，再考虑加持久化的归一化列 + 索引。
    """
    key_name = _material_similarity_key(name)
    key_spec = _material_similarity_key(spec)
    if not key_name:
        return []
    rows = Material.query.with_entities(
        Material.id, Material.code, Material.name,
        Material.spec, Material.brand,
    ).all()
    hits = []
    for mid, code, row_name, row_spec, row_brand in rows:
        if exclude_id and mid == exclude_id:
            continue
        if (_material_similarity_key(row_name) == key_name
                and _material_similarity_key(row_spec) == key_spec):
            hits.append({'id': mid, 'code': code, 'name': row_name,
                         'spec': row_spec or '', 'brand': row_brand or ''})
            if len(hits) >= limit:
                break
    return hits
