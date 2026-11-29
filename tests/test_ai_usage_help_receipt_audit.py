"""The ordinary desktop issue action and AI-created drafts have different states."""

import app as w
from ai.prompts import get_prompt_spec


def test_ai_receipt_audit_requisition_help_describes_when_inventory_changes():
    with w.app.test_request_context('/'):
        reply = w._ai_usage_help_response('领料怎么操作').json['reply']
        assert '点击“保存”会继续执行完成' in reply
        assert '完成成功后立即扣减所选仓库的库存' in reply
        assert '先生成草稿' in reply
    prompt = get_prompt_spec().system_prompt
    assert '普通领料的“保存”按钮会继续发起完成' in prompt
    assert 'AI建单只保存草稿' in prompt
