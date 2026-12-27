"""AI-C01 本地技能目录和顺序调用。读取装配完成后的同一份注册表。"""
from flask import url_for

from ai.reply_cards import _ai_json_response


def _bind_local_skills(skills):
    def _ai_skill_catalog_response(message):
        compact = (message or '').strip().replace(' ', '').lower()
        if not compact:
            return None
        skill_words = ('技能', '能力', '会什么', '能做什么', '可以做什么', '你会干什么', '功能清单', '能力清单')
        if not any(word in compact for word in skill_words):
            return None

        cards = [
            {'title': skill['title'], 'meta': skill['description']}
            for skill in skills()
            if skill['name'] != 'skill_catalog'
        ]
        return _ai_json_response(
            '我现在先按本地技能表处理确定性仓库问题，命中不了再交给大模型理解。已接入的本地技能如下，后续可以继续按业务场景扩展。',
            cards,
            [
                {'label': '库存查询', 'url': url_for('stock_query')},
                {'label': '待处理中心', 'url': url_for('pending_documents')},
                {'label': '系统设置', 'url': url_for('system_settings_page')},
            ],
        )

    def _ai_try_local_skills(message, context=None):
        for skill in skills():
            try:
                response = skill['handler'](message, context)
            except TypeError:
                response = skill['handler'](message)
            if response:
                return response, skill['name']
        return None, ''

    return _ai_skill_catalog_response, _ai_try_local_skills


def _build_local_skills(
    *,
    skill_catalog_response,
    stage4_deep_analysis_response,
    vision_status_response,
    purchase_order_receive_response,
    basic_conversation_response,
    excel_table_document_response,
):
    """AI-C01 按原优先级匹配技能，每个应用实例持有独立的可变列表。"""
    from ai.analysis.admin_answers import _ai_user_permission_response, _ai_operation_audit_response
    from ai.analysis.master_data_answers import (
        _ai_master_data_health_response,
        _ai_master_data_fix_list_response,
        _ai_master_data_import_response,
    )
    from ai.analysis.suggestions import (
        _ai_product_suggestion_response,
        _ai_benchmark_roadmap_response,
        _ai_task_list_response,
    )
    from ai.analysis.supplier_followup import _ai_supplier_profile_response, _ai_supplier_followup_response
    from ai.analysis.task_list import _ai_exception_workbench_response
    from ai.analysis.usage_help import (
        _ai_knowledge_response,
        _ai_stock_shortage_help_response,
        _ai_usage_help_response,
    )
    from ai.analysis.workbench_answers import (
        _ai_agent_patrol_response,
        _ai_sales_workbench_response,
        _ai_purchase_workbench_response,
    )
    from ai.api_catalog import _ai_system_api_catalog_response
    from ai.documents.purchase_prompts import (
        _ai_create_purchase_request_draft_response,
        _ai_delivery_note_inbound_response,
    )
    from ai.navigation import _ai_page_navigation_response
    from ai.ops.health_answers import _ai_system_health_response, _ai_system_fix_list_response

    return [
        {
            'name': 'skill_catalog',
            'title': 'AI技能清单',
            'handler': skill_catalog_response,
            'description': '说明当前 AI助手已接入哪些本地技能。',
        },
        {
            'name': 'system_api_catalog',
            'title': '当前系统API清单',
            'handler': _ai_system_api_catalog_response,
            'description': '回答当前 WMS 系统 API、接口、路由、endpoint 问题。',
        },
        {
            'name': 'knowledge_base',
            'title': 'WMS知识库和SOP',
            'handler': _ai_knowledge_response,
            'description': '解释采购入库、领料出库、盘点、基础资料、单据状态和库存报表口径，并定位页面入口。',
        },
        {
            'name': 'stage4_deep_analysis',
            'title': '阶段4深度分析',
            'handler': stage4_deep_analysis_response,
            'description': '分析预计可用天数、滞销/呆滞、缺料补货缺口、供应商履约和盘点差异。',
        },
        {
            'name': 'vision_status',
            'title': '识字识图能力自检',
            'handler': vision_status_response,
            'description': '检查送货单图片识别、大模型视觉配置、上传规范和测试入口。',
        },
        {
            'name': 'stock_shortage_help',
            'title': '库存短缺处理',
            'handler': _ai_stock_shortage_help_response,
            'description': '处理库存不足、低库存、负库存、缺料、缺货等问题。',
        },
        {
            'name': 'purchase_order_receive',
            'title': '采购单生成入库单',
            'handler': purchase_order_receive_response,
            'description': '在采购单详情页或指定采购单号时，生成采购入库单草稿。',
        },
        {
            'name': 'usage_help',
            'title': '业务操作导航',
            'handler': _ai_usage_help_response,
            'description': '回答入库、出库、采购、扫码、盘点、基础资料等怎么操作的问题。',
        },
        {
            'name': 'basic_conversation',
            'title': '基础对话和模型状态',
            'handler': basic_conversation_response,
            'description': '回答问候、模型状态、是否接入大模型等问题。',
        },
        {
            'name': 'exception_workbench',
            'title': '仓库异常工作台',
            'handler': _ai_exception_workbench_response,
            'description': '汇总负库存、低库存、90天未出库和待处理单据，给仓库主管优先处理清单。',
        },
        {
            'name': 'agent_patrol',
            'title': 'Agent仓库巡检',
            'handler': _ai_agent_patrol_response,
            'description': '自动读取库存风险、待处理单据、采购到货和草稿阻塞，输出巡检步骤和下一步入口。',
        },
        {
            'name': 'sales_workbench',
            'title': '销售工作台',
            'handler': _ai_sales_workbench_response,
            'description': '汇总待发货、逾期、部分停滞、缺货、客户催发货话术、合并发货候选和客户跟进清单，给销售优先处理清单。',
        },
        {
            'name': 'purchase_workbench',
            'title': '采购工作台',
            'handler': _ai_purchase_workbench_response,
            'description': '汇总逾期采购、即将到货、待处理请购、低库存补货和采购价异常，给采购优先处理清单。',
        },
        {
            'name': 'purchase_replenishment_draft',
            'title': '低库存补货请购草稿',
            'handler': _ai_create_purchase_request_draft_response,
            'description': '按低库存预警生成待审批采购申请草稿，扣减未完成采购待到货并跳过已有待处理请购。',
        },
        {
            'name': 'supplier_profile',
            'title': '供应商采购画像',
            'handler': _ai_supplier_profile_response,
            'description': '按供应商汇总采购订单、未到货、逾期、最近到货、常购物料和跟进建议。',
        },
        {
            'name': 'supplier_followup',
            'title': '采购催交话术',
            'handler': _ai_supplier_followup_response,
            'description': '按逾期和即将到货采购订单生成分供应商催交话术，不自动发送。',
        },
        {
            'name': 'master_data_health',
            'title': '基础资料AI体检',
            'handler': _ai_master_data_health_response,
            'description': '检查物料、供应商、客户、仓库、单位、分类的完整性、重复线索和库存预警基础。',
        },
        {
            'name': 'master_data_fix_list',
            'title': '基础资料修复清单',
            'handler': _ai_master_data_fix_list_response,
            'description': '列出需要优先补全的物料、供应商、客户和重复物料线索，只定位不自动修改。',
        },
        {
            'name': 'system_health',
            'title': '系统管理AI体检',
            'handler': _ai_system_health_response,
            'description': '检查AI配置、图片识别、登录安全、数据库备份、关键业务控制参数和近期操作风险。',
        },
        {
            'name': 'system_fix_list',
            'title': '系统管理修复清单',
            'handler': _ai_system_fix_list_response,
            'description': '列出AI配置、备份、登录安全、危险业务参数等系统管理待处理项，只定位不自动修改。',
        },
        {
            'name': 'master_data_import_assistant',
            'title': '基础资料导入助手',
            'handler': _ai_master_data_import_response,
            'description': '给出基础资料Excel导入顺序、清洗规则、模板入口和导入后体检建议，不自动写库。',
        },
        {
            'name': 'user_permission_assistant',
            'title': '权限账号助手',
            'handler': _ai_user_permission_response,
            'description': '汇总用户角色、登录失败、锁定/停用账号并解释权限边界，不自动改账号。',
        },
        {
            'name': 'operation_audit_assistant',
            'title': '操作日志审计助手',
            'handler': _ai_operation_audit_response,
            'description': '汇总近7天操作日志、删除/审核/备份类动作、活跃用户和风险样本，只读审计不处理日志。',
        },
        {
            'name': 'product_suggestion_assistant',
            'title': '软件改进建议助手',
            'handler': _ai_product_suggestion_response,
            'description': '基于当前WMS模块、数据状态、待办、报表和AI配置提出软件功能改进建议。',
        },
        {
            'name': 'ai_benchmark_roadmap',
            'title': 'AI能力对标路线图',
            'handler': _ai_benchmark_roadmap_response,
            'description': '对标Microsoft Copilot、SAP Joule、Oracle AI Agent和金蝶用友，输出AI能力差距和开发路线图。',
        },
        {
            'name': 'ai_task_list',
            'title': 'AI任务清单',
            'handler': _ai_task_list_response,
            'description': '把库存、采购、单据、基础资料、系统管理和审计风险整理成可人工确认的执行清单。',
        },
        {
            'name': 'page_navigator',
            'title': '自然语言打开功能',
            'handler': _ai_page_navigation_response,
            'description': '按“打开采购订单、进入操作审计、去物料管理”等自然语言返回系统页面入口，不执行写操作。',
        },
        {
            'name': 'excel_table_document',
            'title': 'Excel表格转单据',
            'handler': excel_table_document_response,
            'description': '识别从Excel复制出来的表格明细，按单据类型生成草稿或提示补充单据类型。',
        },
        {
            'name': 'delivery_note_inbound',
            'title': '送货单入库Agent',
            'handler': _ai_delivery_note_inbound_response,
            'description': '引导用户上传送货单图片，并走图片识别、采购订单匹配、采购入库草稿生成流程。',
        },
    ]
