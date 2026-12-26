"""AI-C09 物料候选查询。关键词和结构化意图共用规格边界匹配。"""
import re

from sqlalchemy.orm import joinedload

from ai.material_terms import _ai_extract_material_candidates, _ai_guess_keyword, _ai_spec_matches
from services.stock_primitives import get_active_warehouses
from db import db
from models import Material


def _ai_material_query(keyword, limit=8):
    keyword = (keyword or '').strip()
    query = Material.query.options(joinedload(Material.unit), joinedload(Material.category), joinedload(Material.supplier))
    if keyword:
        # FIX-2026-10-11：恢复编码精确匹配层——F3 重构（6bb3fa40 系列）删除了
        # 旧版（2ea1ea4a）的 code.ilike 三字段搜索，新版分层只搜名称/规格/
        # 备注，纯编码关键词（"A001"）必然落空（回归：test_ai_assistant_mobile_001）。
        # 编码用大小写不敏感精确 ==，不做 %..% 模糊——防 'A001' 命中 'XA0012'
        # 前缀（与新版防跨物料乱匹配的哲学一致）。
        exact_code = query.filter(
            db.func.lower(Material.code) == keyword.lower()
        ).first()
        if exact_code:
            return [exact_code]

        # 中文语音识别常见错误同音字容错映射（牌/排、的/地/得 等）
        homophone_variants = [keyword]
        homophone_pairs = [
            ('牌', '排'), ('排', '牌'),
            ('的', '地'), ('地', '的'),
            ('的', '得'), ('得', '的'),
            ('在', '再'), ('再', '在'),
            ('做', '作'), ('作', '做'),
        ]
        for old, new in homophone_pairs:
            if old in keyword:
                variant = keyword.replace(old, new)
                if variant not in homophone_variants:
                    homophone_variants.append(variant)

        # 分离规格（6*10、6x10 等）和物料名（铜排）
        import re
        spec_patterns = re.findall(r'\d+[\*xX×]\d+(?:[\-–]\d+)?', keyword)
        name_part = re.sub(r'\d+[\*xX×]\d+(?:[\-–]\d+)?', '', keyword).strip()

        # 提取颜色/属性词（红色、黄色、蓝色、绿色、白色、黑色、灰色、透明等）
        color_words = re.findall(r'(红|黄|蓝|绿|白|黑|灰|透明|橙|紫|粉|棕|银|金)色?', name_part)
        color_part = ''.join(color_words) if color_words else ''
        # 从名称中移除颜色词，得到纯物料名
        if color_part:
            name_part = re.sub(r'(红|黄|蓝|绿|白|黑|灰|透明|橙|紫|粉|棕|银|金)色?', '', name_part).strip()

        # 清理常见动词
        name_part = re.sub(r'^[查查询问一一下]+', '', name_part).strip()
        name_part = re.sub(r'[的了啊吗呢吧]+$', '', name_part).strip()

        # FIX-2026-10-10-F3：'6*10的铜排' 分离规格后 name_part='的铜排'，
        # '的' 在中间没剥导致名称条件 ILIKE '%的铜排%' 零命中 → 掉进纯规格
        # 路径返回绝缘子。剥掉中间'的'后若仍是 ≥2 字中文则作为额外变体。
        if '的' in name_part:
            de_stripped = name_part.replace('的', '').strip()
            if de_stripped and len(de_stripped) >= 2 and de_stripped != name_part:
                if de_stripped not in homophone_variants:
                    homophone_variants.append(de_stripped)

        # 优先：名称精确匹配（铜排 = 铜排）
        exact_conditions = []
        exact_rank_names = []  # FIX-2026-10-10-F3：纯文本名称，供同名最前排序
        for variant in homophone_variants:
            variant_clean = re.sub(r'\d+[\*xX×]\d+(?:[\-–]\d+)?', '', variant).strip()
            variant_clean = re.sub(r'^[查查询问一一下]+', '', variant_clean).strip()
            variant_clean = re.sub(r'[的了啊吗呢吧]+$', '', variant_clean).strip()
            if '的' in variant_clean:
                variant_de = variant_clean.replace('的', '').strip()
                if variant_de and len(variant_de) >= 2 and variant_de not in homophone_variants:
                    homophone_variants.append(variant_de)
                    variant_clean = variant_de
            if variant_clean and len(variant_clean) >= 2:
                exact_conditions.append(Material.name.ilike(f'%{variant_clean}%'))
                exact_rank_names.append(variant_clean)

        if exact_conditions:
            exact_query = query.filter(db.or_(*exact_conditions))
            # 如果有规格，进一步过滤规格
            if spec_patterns:
                spec = spec_patterns[0].replace('×', '*').replace('x', '*').replace('X', '*')
                # FIX-2026-10-10：SQL 粗筛 + Python 边界精筛，防 '6*10' 匹配 'SM76*10'
                exact_rows = exact_query.filter(Material.spec.ilike(f'%{spec}%')).order_by(Material.code.asc()).all()
                exact_rows = [m for m in exact_rows if _ai_spec_matches(m.spec, spec)]
                if exact_rows:
                    return exact_rows[:limit]
                # 规格不匹配：不降级到无规格精确（名称对但规格错时，
                # 由调用方宽松回退处理——名称硬过滤路径会给出该物料全部规格）
                exact_query = exact_query.filter(Material.spec.ilike(f'%{spec}%'))
            # 如果有颜色，在名称或规格或备注中过滤
            if color_part:
                exact_query = exact_query.filter(
                    db.or_(
                        Material.name.ilike(f'%{color_part}%'),
                        Material.spec.ilike(f'%{color_part}%'),
                        Material.remark.ilike(f'%{color_part}%')
                    )
                )
            # FIX-2026-10-10-F3：名称完全相等排最前（'铜排'优先于'铜排机感应传感器'）
            _rank_name = min(exact_rank_names, key=len) if exact_rank_names else ''
            exact_results = exact_query.order_by(
                db.case((db.func.lower(Material.name) == _rank_name.lower(), 0), else_=1),
                Material.code.asc()
            ).limit(limit).all()
            if exact_results:
                return exact_results

        # 回退：宽松模糊搜索
        # FIX-2026-10-10：有明确物料名时，名称匹配是硬条件（AND），规格/颜色
        # 只作排序参考不做 OR 放行——原写法规格条件进 OR，导致"铜排 6*10"
        # 精确无果后绝缘子 SM76*10（spec 含 6*10）顶上来，跨物料乱匹配。
        name_conditions = []
        fallback_rank_names = []  # FIX-2026-10-10-F3：纯文本名，供同名最前排序
        for variant in homophone_variants:
            variant_name = re.sub(r'\d+[\*xX×]\d+(?:[\-–]\d+)?', '', variant).strip()
            variant_name = re.sub(r'^[查查询问一一下]+', '', variant_name).strip()
            variant_name = re.sub(r'[的了啊吗呢吧]+$', '', variant_name).strip()
            variant_name_clean = re.sub(r'(红|黄|蓝|绿|白|黑|灰|透明|橙|紫|粉|棕|银|金)色?', '', variant_name).strip()
            if variant_name_clean and len(variant_name_clean) >= 2:
                name_conditions.append(Material.name.ilike(f'%{variant_name_clean}%'))
                fallback_rank_names.append(variant_name_clean)

        if name_conditions:
            # 名称硬过滤 + 可选颜色过滤；规格不匹配的物料排后（不再 OR 放行）
            fallback_query = query.filter(db.or_(*name_conditions))
            # FIX-2026-10-10-F3：名称完全相等的排最前（'铜排' == 铜排 优先于
            # '铜排机感应传感器'），否则长名前缀物料总靠 code 序占首位
            fallback_query = fallback_query.order_by(
                db.case((db.func.lower(Material.name) == (min(fallback_rank_names, key=len) if fallback_rank_names else '').lower(), 0), else_=1),
            )
            if color_part:
                fallback_query = fallback_query.filter(
                    db.or_(
                        Material.name.ilike(f'%{color_part}%'),
                        Material.spec.ilike(f'%{color_part}%'),
                        Material.remark.ilike(f'%{color_part}%')
                    )
                )
            if spec_patterns:
                spec_norm = spec_patterns[0].replace('×', '*').replace('x', '*').replace('X', '*')
                # 规格匹配的优先（CASE 排序），不匹配的仍返回（用户可能记错规格）
                fallback_query = fallback_query.order_by(
                    db.case((Material.spec.ilike(f'%{spec_norm}%'), 0), else_=1),
                    Material.code.asc()
                )
            else:
                fallback_query = fallback_query.order_by(Material.code.asc())
            return fallback_query.limit(limit).all()

        # 没有可识别的物料名：才允许纯规格/颜色搜索（如"6*10 的库存"）
        conditions = []
        for spec in spec_patterns:
            spec_norm = spec.replace('×', '*').replace('x', '*').replace('X', '*')
            conditions.append(Material.spec.ilike(f'%{spec_norm}%'))
        if color_part:
            conditions.append(Material.name.ilike(f'%{color_part}%'))
            conditions.append(Material.spec.ilike(f'%{color_part}%'))
            conditions.append(Material.remark.ilike(f'%{color_part}%'))
        if conditions:
            # FIX-2026-10-10：纯规格搜索也做边界精筛（'6*10' 不应命中 'SM76*10'）
            rows = query.filter(db.or_(*conditions)).order_by(Material.code.asc()).all()
            if spec_patterns:
                spec_norm0 = spec_patterns[0].replace('×', '*').replace('x', '*').replace('X', '*')
                strict = [m for m in rows if _ai_spec_matches(m.spec, spec_norm0)]
                if strict:
                    return strict[:limit]
            return rows[:limit]
        return []

    return query.order_by(Material.code.asc()).limit(limit).all()


def _ai_query_materials_by_intent(intent, limit=8):
    """按 LLM 解析的结构化条件查询物料。"""
    if not intent or not intent.get('name'):
        return []

    query = Material.query.options(
        joinedload(Material.unit),
        joinedload(Material.category),
        joinedload(Material.supplier)
    )

    # 名称匹配（核心）
    name = intent['name']
    query = query.filter(Material.name.ilike(f'%{name}%'))

    # 颜色过滤（名称、规格、备注任一匹配）
    color = intent.get('color')
    if color:
        query = query.filter(
            db.or_(
                Material.name.ilike(f'%{color}%'),
                Material.spec.ilike(f'%{color}%'),
                Material.remark.ilike(f'%{color}%')
            )
        )

    # 规格过滤
    spec = intent.get('spec')
    if spec:
        # 规格标准化：6×10 → 6*10
        spec_norm = spec.replace('×', '*').replace('x', '*').replace('X', '*')
        # FIX-2026-10-10：SQL 粗筛（子串）+ Python 边界精筛，
        # 防 '6*10' 误匹配 'SM76*10'（绝缘子）
        rows = query.filter(Material.spec.ilike(f'%{spec_norm}%')).order_by(Material.code.asc()).all()
        return [m for m in rows if _ai_spec_matches(m.spec, spec_norm)][:limit]

    # 品牌过滤
    brand = intent.get('brand')
    if brand:
        query = query.filter(Material.brand.ilike(f'%{brand}%'))

    return query.order_by(Material.code.asc()).limit(limit).all()


def _ai_find_materials_from_message(message, limit=8):
    candidates = _ai_extract_material_candidates(message)

    # 首先：尝试整体消息作为 keyword 查询（保留组合关系，如"指示灯红色"）
    if message and len(message.strip()) >= 2:
        exact = Material.query.options(joinedload(Material.unit), joinedload(Material.category), joinedload(Material.supplier)).filter(
            db.func.lower(Material.code) == message.strip().lower()
        ).first()
        if exact:
            return [exact]

        # 整体模糊查询：名称+规格+备注
        msg_clean = re.sub(r'^[查查询问一一下]+', '', message.strip()).strip()
        msg_clean = re.sub(r'[的了啊吗呢吧]+$', '', msg_clean).strip()
        # FIX-2026-10-10-F3：剥尾部查询词（'6*10的铜排库存'→'6*10的铜排'），
        # 否则整体查询无果后逐词查询让纯规格词（6*10→绝缘子）抢占排序
        msg_clean = re.sub(
            r'(的)?(库存|存量|存货|有多少|还剩多少|还有多少|还多吗|还够吗|够不够|够用)$',
            '', msg_clean).strip()
        if msg_clean and len(msg_clean) >= 2:
            combined_results = _ai_material_query(msg_clean, limit=limit)
            if combined_results:
                return combined_results

    # 回退：逐个候选词查询（FIX-2026-10-10-F3：中文词优先——纯规格词排后，
    # 防止 '6*10'（绝缘子）抢在 '铜排' 前面）
    def _is_chinese_word(w):
        return bool(w) and all('\u4e00' <= ch <= '\u9fff' for ch in w)
    candidates = sorted(candidates, key=lambda w: 0 if _is_chinese_word(w) else 1)
    found = []
    seen_ids = set()
    for keyword in candidates:
        for material in _ai_material_query(keyword, limit=limit):
            if material.id in seen_ids:
                continue
            seen_ids.add(material.id)
            found.append(material)
            if len(found) >= limit:
                return found
    return found


def _ai_intent_material_params(message, intent, intent_payload):
    params = intent_payload.get('params') or {}
    keyword = str(params.get('keyword') or '').strip() or _ai_guess_keyword(message)
    # 如果 keyword 找不到物料，尝试从消息中提取更完整的候选词（如 60×10）
    if keyword and not _ai_material_query(keyword, limit=1):
        candidates = _ai_extract_material_candidates(message)
        for candidate in candidates:
            if _ai_material_query(candidate, limit=1):
                keyword = candidate
                break
    # 处理 × 和 * 的规格匹配
    if '×' in keyword:
        alt_keyword = keyword.replace('×', '*')
        if _ai_material_query(alt_keyword, limit=1):
            keyword = alt_keyword
    # BUG-2026-10-07-006：LLM 未填 warehouse 时，用规则从消息里识别仓库。
    # 策略：遍历 active 仓库，消息里包含仓库名/编码（可加「仓/仓库」后缀）即识别。
    if not str(params.get('warehouse') or '').strip() and intent in {'query_material', 'stock_transactions', 'stock_alerts'}:
        msg_compact = (message or '').replace(' ', '')
        matched_wh = None
        matched_alias = ''
        for wh in get_active_warehouses():
            aliases = [wh.name, wh.code]
            # 也接受「X仓」「X仓库」「X库房」的扩展形式
            aliases.extend([f'{wh.name}仓', f'{wh.name}仓库', f'{wh.name}库房'])
            for alias in aliases:
                if alias and len(alias) >= 2 and alias in msg_compact:
                    # 取最长匹配（避免「铜排仓」优先于「铜排」）
                    if not matched_wh or len(alias) > len(matched_alias):
                        matched_wh = wh
                        matched_alias = alias
        if matched_wh:
            params['warehouse'] = matched_wh.name
            # 把消息里匹配到的仓库部分剔除，看剩下还有没有其他物料关键词
            cleaned = msg_compact.replace(matched_alias, ' ', 1)
            cleaned_kw = _ai_guess_keyword(cleaned)
            if not cleaned_kw or not _ai_material_query(cleaned_kw, limit=1):
                keyword = ''
            else:
                keyword = cleaned_kw
    return params, keyword


def _materials_sharing_name(name):
    """同名物料全集（流水聚合展示用，非判重口径）。

    FIX-2026-10-11：从 _ai_flow_query_response 抽出具名收敛——同名多规格
    聚合（FIX-2026-10-10-F2）按 Material.name 精确相等取同名物料集。
    判重/查重请用 find_material_by_name_spec_brand()（含去空格、大小写
    归一与品牌维度）；本函数刻意保持精确 ==（展示聚合语义，不做归一），
    两者用途不同，均已登记 tests/test_material_dedupe_name_spec_brand.py
    的 ALLOWED 白名单。
    """
    return Material.query.filter(Material.name == name).all()
