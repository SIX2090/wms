"""AI-C01 确定性业务处理顺序。按需调用，命中后不执行后续工具。"""
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class AssistantActions:
    check_draft: Callable
    vision_status: Callable
    delivery_note: Callable
    excel: Callable
    purchase_draft: Callable
    suggestion: Callable
    roadmap: Callable
    dispatch: Callable
    aliases: Callable

    def candidates(self, message, context, *, stock_query):
        yield self.check_draft(message, context)
        yield self.vision_status(message, context)
        yield self.delivery_note(message, context)
        yield self.excel(message, context)
        yield self.purchase_draft(message, context)
        yield self.suggestion(message, context)
        yield self.roadmap(message, context)
        if stock_query:
            yield self.dispatch('stock_query', message, context)
        yield self.dispatch('warehouse_insights', message, context)
        yield self.dispatch('purchase_insights', message, context)
        yield self.dispatch('master_data_insights', message, context)
        yield self.dispatch('admin_insights', message, context)
        yield self.aliases(message)

    def stream_response(self, message, context, *, stock_query):
        # SSE 历史约定以 None 表示未命中，普通助手仍检查应答真值。
        for response in self.candidates(message, context, stock_query=stock_query):
            if response is not None:
                return response
        return None
