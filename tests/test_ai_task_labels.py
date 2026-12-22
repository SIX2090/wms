"""AI-C08 / AI-C11 旧任务的显示值和 Jinja 注册契约。"""
import app as wms


def test_feedback_label_exports_share_the_registered_dictionaries():
    from services.ai_feedback_labels import AI_FEEDBACK_ERROR_TYPE_LABELS, AI_FEEDBACK_RATING_LABELS

    assert wms.AI_FEEDBACK_ERROR_TYPE_LABELS is AI_FEEDBACK_ERROR_TYPE_LABELS
    assert wms.AI_FEEDBACK_RATING_LABELS is AI_FEEDBACK_RATING_LABELS
    doc_label = wms.app.jinja_env.filters['ai_doc_label']
    for code, label in AI_FEEDBACK_ERROR_TYPE_LABELS.items():
        assert doc_label(code, 'error_type') == label
    for code, label in AI_FEEDBACK_RATING_LABELS.items():
        assert doc_label(code, 'rating') == label


def test_live_document_labels_and_filters():
    labels = {
        'in_order': '入库单', 'out_order': '出库单', 'sales_out_order': '销售出库单',
        'transfer': '调拨单', 'adjustment': '调整单', 'check': '盘点单',
        'purchase_request': '采购申请',
    }
    assert wms.AI_DOC_TYPE_LABELS == labels
    filters = wms.app.jinja_env.filters
    assert filters['ai_doc_label'] is wms._ai_doc_label_zh
    assert filters['ai_agent_label'] is wms._ai_agent_label_zh
    assert filters['ai_agent_text'] is wms._ai_agent_text_zh
    for key, label in labels.items():
        assert filters['ai_doc_label'](key, 'doc_type') == label
        assert wms._ai_normalize_document_extraction({
            'document_type': key, 'items': [{'code': 'A', 'quantity': 1}],
        })['document_type'] == key
    assert filters['ai_doc_label']('draft_created', 'job_status') == '已生成草稿'
    assert filters['ai_doc_label']('unknown-code', 'job_status') == 'unknown-code'
    assert filters['ai_doc_label'](None, 'source') is None


def test_historical_task_rendering_in_jinja():
    with wms.app.app_context():
        template = wms.app.jinja_env.from_string(
            "{{ kind|ai_agent_label('agent_type') }} / {{ text|ai_agent_text }} / "
            "{{ source|ai_doc_label('source') }}"
        )
        assert template.render(
            kind='warehouse_patrol', text='Negative stock: 2; low stock: 5.', source='wechat',
        ) == '仓库巡检 / 负库存：2 项；低库存：5 项。 / 微信'
        assert wms._ai_agent_text_zh('历史自定义文本') == '历史自定义文本'
        assert wms._ai_agent_label_zh('unknown', 'task_status') == 'unknown'
