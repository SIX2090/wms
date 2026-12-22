"""WMS-AI-THINK-001-ROUTING 只验证问法识别，不调用工具、模型或写库。"""
import datetime

import pytest

import app as wms


@pytest.mark.parametrize('name,positive,negative', [
    ('_ai_is_stock_query_question', '有没有铜排', '本月铜排出库了多少'),
    ('_ai_is_flow_query_question', '上周进了多少铜排', '铜排还有多少'),
    ('_ai_is_inventory_discrepancy_question', '帐实 不一致', '库存数量'),
    ('_ai_is_stage4_deep_analysis_question', '库存覆盖天数', '库存数量'),
    ('_ai_is_exception_workbench_question', '仓库风险', '巡检仓库'),
    ('_ai_is_agent_patrol_question', '帮我巡检', '异常总览'),
    ('_ai_is_purchase_workbench_question', '采购待办', '销售待办'),
    ('_ai_is_purchase_followup_agent_question', '采购 Agent', '催供应商'),
    ('_ai_is_purchase_request_draft_question', '低库存转请购', '生成采购入库草稿'),
    ('_ai_replenishment_triggered', '安全库存建议', '生成请购草稿'),
    ('_ai_is_supplier_profile_question', '供方评估', '催供应商'),
    ('_ai_is_supplier_followup_question', '生成催货消息', '供应商画像'),
    ('_ai_is_sales_workbench_question', '销售工作台', '采购工作台'),
    ('_ai_is_sales_followup_agent_question', '自动催发货', '催发货'),
    ('_ai_is_delivery_note_inbound_request', '生成采购入库草稿', '生成采购申请草稿'),
    ('_ai_is_master_data_health_question', '物料档案体检', '资料修复清单'),
    ('_ai_is_master_data_fix_list_question', '资料修复清单', '系统修复清单'),
    ('_ai_is_master_data_import_question', 'Excel 导入', '导出明细'),
    ('_ai_is_system_health_question', '备份检查', '基础资料检查'),
    ('_ai_is_system_fix_list_question', '系统待办', '采购待办'),
    ('_ai_is_user_permission_question', '谁有权限', '最近谁操作'),
    ('_ai_is_operation_audit_question', '最近谁操作', '角色说明'),
    ('_ai_is_vision_status_question', 'OCR 怎么配', '送货单图片'),
    ('_ai_is_system_api_question', '本机 API 列表', '本机 API key'),
    ('_ai_is_product_suggestion_question', '软件建议', '补货建议'),
    ('_ai_is_ai_benchmark_roadmap_question', 'AI 路线图', '任务清单'),
    ('_ai_is_task_list_question', '建议转任务', '采购建议'),
    ('_ai_is_page_navigation_question', '帮我打开采购', '采购待办'),
])
def test_message_predicates(name, positive, negative):
    predicate = getattr(wms, name)
    assert predicate(positive) is True
    assert predicate(negative) is False
    assert predicate(None) is False


def test_intent_overlap_preserves_dispatch_choices():
    assert wms._ai_is_stage4_deep_analysis_question('盘点差异')
    assert wms._ai_is_inventory_discrepancy_question('盘点差异')
    assert not wms._ai_is_stock_query_question('盘点差异')
    assert wms._ai_is_purchase_workbench_question('补货建议')
    assert wms._ai_replenishment_triggered('补货建议')


def test_flow_query_dates_at_leap_month_boundary(monkeypatch):
    class Clock(datetime.datetime):
        @classmethod
        def now(cls):
            return cls(2024, 3, 1, 13, 25, 59)

    monkeypatch.setattr(datetime, 'datetime', Clock)
    parse = wms._ai_parse_flow_time_range
    assert parse('昨天') == (Clock(2024, 2, 29), Clock(2024, 3, 1), '昨天')
    assert parse('上月') == (Clock(2024, 2, 1), Clock(2024, 3, 1), '上月')
    assert parse('上周') == (Clock(2024, 2, 19), Clock(2024, 2, 26), '上周')
    assert parse('流水') == (Clock(2024, 2, 24), Clock.now(), '最近7天')
    assert parse('最近0天') == (Clock(2024, 3, 1), Clock.now(), '最近1天')
    assert parse('最近999天') == (Clock(2023, 3, 2), Clock.now(), '最近366天')
