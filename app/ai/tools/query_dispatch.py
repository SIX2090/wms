"""AI-C02 只读工具选择、参数验证与快速路由。处理器按请求解析，模型不能指定任意函数。"""
from ai.query_tools import AI_QUERY_TOOLS, build_tool_call_prompt, validate_tool_call
from dataclasses import dataclass
from logging import Logger
from typing import Callable


@dataclass(frozen=True)
class QueryRouter:
    allowed: Callable
    is_flow: Callable
    is_stock: Callable
    flow: Callable
    stock: Callable
    analysis: Callable
    complete: Callable
    logger: Logger

    def _ai_fast_route_response(self, message, context=None):
        """P3-2026-10-12：规则快速路径（SuperSonic 双路解析器模式）。

        模式化问题（约 80% 的仓库查询：库存/够不够/流水）先走现有意图
        判定函数直接路由，不调 LLM——零 token、毫秒级。现有 handler 内部
        的 LLM（意图解析/回复润色）有自己的回退链路，LLM 不可用时机械
        输出，与本层无关。
        返回 None 表示未命中快速路径模式（问题复杂或与仓库无关），
        由调用方继续走 P2 调度层。
        """
        if not self.allowed('warehouse_insights'):
            return None
        try:
            if self.is_flow(message):
                self.logger.info('AI fast route: stock_flow_query')
                return self.flow(message, context)
            # AI-C01-FIX-PRICE-20261216-001。明确请求呆滞分析时不能把“呆滞库存”当物料名。
            compact = (message or '').replace(' ', '')
            if '分析' in compact and '库存' in compact and any(
                word in compact for word in ('呆滞', '滞销', '慢动销')
            ):
                return self.analysis(message, context)
            if self.is_stock(message):
                self.logger.info('AI fast route: stock_query')
                return self.stock(message, context)
        except Exception as exc:
            self.logger.warning('AI fast route failed, fallback to LLM: %s', exc)
            return None
        return None

    def _ai_tool_call_dispatch_response(self, message, context=None):
        """P2-2026-10-11：Tool Calling 调度层。

        LLM 从注册表（ai/query_tools.py）中选择工具并提取参数，输出结构化
        JSON {"tool": ..., "params": ...}；应用层校验后复用现有 handler 执行。
        设计（调研结论落地）：
        - LLM 不可用 / 输出非法 JSON / 未知工具 / tool=none → 返回 None，
          落回原有正则 + 机械链路（F1-F3 行为不变）
        - 参数校验通过后，把 params 里的物料条件合成到 message 传给现有
          handler，物料匹配仍走已验证的候选词 + ILIKE + 规格边界链路
        - 只读：注册表内只有查询类工具，写操作请求直接说明不支持
        """
        if not self.allowed('warehouse_insights'):
            return None  # 权限拒绝交给原链路的统一入口处理，避免双报
        # 快速短路：明显与仓库查询无关的短消息不浪费 LLM 调用
        text = (message or '').strip()
        if not text or len(text) < 4:
            return None
        try:
            import json as _json
            from ai.query_memory import memory_examples_text, record_query_memory
            memory_text = memory_examples_text(text)
            if memory_text:
                self.logger.info('AI query memory: injected few-shot examples')
            prompt = build_tool_call_prompt(text, memory_text=memory_text)
            reply = self.complete(prompt)
            if not reply:
                return None
            raw = reply.strip()
            if '```json' in raw:
                raw = raw.split('```json')[1].split('```')[0].strip()
            elif '```' in raw:
                raw = raw.split('```')[1].split('```')[0].strip()
            data = _json.loads(raw)
            if not isinstance(data, dict):
                return None
            if data.get('tool') in (None, 'none', 'NONE', 'None'):
                return None
            tool_name, params = validate_tool_call(data)
            if tool_name is None:
                self.logger.info('AI tool call rejected: %s', params)  # params 此时是错误原因
                return None
            spec = AI_QUERY_TOOLS[tool_name]
            handler = {
                '_ai_stock_query_response': self.stock,
                '_ai_flow_query_response': self.flow,
            }.get(spec['handler'])
            if handler is None:
                return None
            # 合成 enriched message：原问题 + LLM 提取的结构化条件。
            # 不直接替换 message，保留原句让现有意图判断/回退链路继续可用。
            parts = [text]
            name = params.get('material_name')
            if name:
                parts.append(f'（物料：{name}）')
            spec_v = params.get('spec')
            if spec_v:
                parts.append(f'（规格：{spec_v}）')
            color_v = params.get('color')
            if color_v:
                parts.append(f'（颜色：{color_v}）')
            brand_v = params.get('brand')
            if brand_v:
                parts.append(f'（品牌：{brand_v}）')
            qty_v = params.get('required_qty')
            if qty_v is not None:
                parts.append(f'（需要数量：{qty_v}）')
            enriched = ' '.join(parts)
            response = handler(enriched, context)
            if getattr(response, 'status_code', None) == 200:
                try:
                    record_query_memory(text, tool_name, params)
                except Exception:
                    pass
            return response
        except Exception as exc:
            self.logger.warning('AI tool call dispatch failed: %s', exc)
            return None
