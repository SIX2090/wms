"""AI-C01 复用实时库存、流水和同名物料查询。只保留调用接口，不缓存用户或仓库。"""
import re
from ai.analysis.usage_help import _ai_material_not_found_response
from ai.inventory_intents import (
    _ai_is_flow_query_question, _ai_is_stock_query_question, _ai_parse_flow_time_range,
)
from ai.inventory_replies import movement_reply, stock_reply
from ai.material_lookup import _ai_query_materials_by_intent, _materials_sharing_name
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from dataclasses import dataclass
from db import db
from flask import url_for
from models import Material
from services.stock_primitives import get_active_warehouses
from typing import Callable


@dataclass(frozen=True)
class InventoryAnswers:
    parse_intent: Callable
    complete: Callable
    find_materials: Callable
    default_warehouse: Callable
    quantities: Callable
    build_prompt: Callable

    def _ai_flow_query_response(self, message, context=None):
        """出入库流水查询：如"上周进了多少铜排""本月指示灯用了多少"。"""
        if not _ai_is_flow_query_question(message):
            return None
        if not _ai_capability_allowed('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')

        # AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
        try:
            start, end, time_label = _ai_parse_flow_time_range(message, strict=True)
        except ValueError as exc:
            return _ai_json_response(str(exc))

        # 解析物料（LLM 意图优先，回退正则）
        from ai.read_scope import _movement_materials, _warehouse
        warehouse, warehouse_error = _warehouse(message)
        if warehouse_error:
            return _ai_json_response(warehouse_error)
        selected = _movement_materials(message, warehouse)
        if selected == []:
            return _ai_json_response('请核对物料编码、规格或品牌后再查流水。')
        materials = selected or []
        parsed_intent = self.parse_intent(message) if not materials else None
        if parsed_intent and not materials:
            materials = _ai_query_materials_by_intent(parsed_intent, limit=5)
        if not materials:
            # 剥掉流水动词后找物料
            import re as _re
            msg_clean = _re.sub(r'(流水|入库|出库|进了|入了|出了|领了|用了|发了|退了|收到|多少|几笔|明细|记录|'
                                r'今天|昨天|本周|这周|上周|本月|这个月|这月|上月|上个月|最近|的|了|吗|呢|有|查|问)',
                                '', message or '')
            if msg_clean.strip():
                materials = self.find_materials(msg_clean.strip(), limit=5)
                if materials:
                    # FIX-2026-10-10-F2：短名称优先——"铜排"应优先命中「铜排」而非
                    # 「铜排机感应传感器」这类长名前缀物料（流水查询只报一个物料，
                    # 选错会漏报真实流水）
                    keyword = msg_clean.strip()
                    exact = [m for m in materials if m.name == keyword or (m.name or '').startswith(keyword)
                             and len(m.name or '') <= len(keyword) + 2]
                    if exact:
                        materials = exact
        if not materials:
            return _ai_material_not_found_response(message, parsed_intent)

        material = materials[0]

        # FIX-2026-10-10-F2：同名多规格（如 38 种「铜排」）时聚合所有同名物料流水，
        # 否则只报第一条规格的流水会漏报其他规格
        # FIX-2026-10-11：收敛到 _materials_sharing_name（判重防腐测试白名单函数）
        explicit_materials = selected
        explicit_specs = [m for m in materials if m.spec and m.spec in message]
        precise_materials = explicit_materials or explicit_specs
        same_name_ids = ([m.id for m in precise_materials] if precise_materials else
                         [m.id for m in _materials_sharing_name(material.name)])
        if len(same_name_ids) > 1 and material.id in same_name_ids:
            if len({row[0] for row in db.session.query(Material.unit_id).filter(Material.id.in_(same_name_ids))}) > 1:
                return _ai_json_response('这些物料的单位不同，请按物料编码分别查流水。')
            material_ids = same_name_ids
            scope_label = material.name
        else:
            material_ids = [material.id]
            scope_label = f'{material.name}（{material.spec or "无规格"}）'

        reply_text = movement_reply(
            message, material, material_ids, warehouse, scope_label, start, end, time_label,
            complete=self.complete,
        )
        actions = [
            {'label': '物料详情', 'url': url_for('get_material', id=material.id)},
            {'label': '库存查询', 'url': url_for('stock_query', search=material.code or material.name or '')},
        ]
        return _ai_json_response(reply_text, actions=actions)

    def _ai_stock_query_response(self, message, context=None):
        """AI 查库存工具：解析物料描述，基于实时数据生成自然语言回复。"""
        if not _ai_is_stock_query_question(message):
            return None
        if not _ai_capability_allowed('warehouse_insights'):
            return _ai_permission_denied_response('warehouse_insights')

        from ai.read_queries import _explicit_materials, _stock_response
        if (re.search(r'库存|有多少|还剩多少', message) or _explicit_materials(message) or re.search(r'\d+\s*(套|个|件|米|根|条|箱|包|kg)', message)
                or any(wh.name and wh.name in message for wh in get_active_warehouses())):
            scoped_response = _stock_response(message, [])
            if scoped_response is not None:
                return scoped_response

        # 用 LLM（DeepSeek-V4-Pro）解析用户意图，输出结构化查询条件
        parsed_intent = self.parse_intent(message)

        candidates = []
        if parsed_intent:
            # LLM 解析成功，按结构化条件精确查询
            candidates = _ai_query_materials_by_intent(parsed_intent, limit=5)

        # LLM 解析失败或未命中，回退到正则匹配
        if not candidates:
            candidates = self.find_materials(message, limit=5)

        if not candidates:
            # FIX-2026-10-10：用户明确问某物料库存但档案无此物料时，直接告知
            # 未找到（顺带给最接近的候选提示），而不是返回 None 掉进通用聊天瞎答
            return _ai_material_not_found_response(message, parsed_intent)

        # 取第一个（最匹配的）物料查库存
        material = candidates[0]
        warehouse = self.default_warehouse()
        if not warehouse:
            return _ai_json_response('系统未配置默认仓库，无法查询库存。')

        quantities = self.quantities(warehouse)
        reply_text = stock_reply(
            message, candidates, warehouse, quantities, build_prompt=self.build_prompt,
            complete=self.complete,
        )
        actions = [
            {'label': '库存查询', 'url': url_for('stock_query')},
            {'label': '物料详情', 'url': url_for('get_material', id=material.id)},
        ]
        return _ai_json_response(reply_text, actions=actions)
