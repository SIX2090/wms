"""BUG-2026-10-07-007 契约测试：AI prompt 注入基础资料上下文

验证 `_ai_business_context_text()` 被正确调用并拼接到 LLM system_prompt。
"""

import ast
import re
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / 'app'
MODEL_REQUESTS = APP_DIR / 'ai/model_requests.py'


def test_business_context_function_exists():
    """函数定义存在"""
    content = MODEL_REQUESTS.read_text(encoding='utf-8')
    assert 'def _ai_business_context_text():' in content
    assert 'BUG-2026-10-07-007' in content
    required = {'_ai_business_context_text', '_ai_chat_effort'}
    for filename, provider in (
        ('app.py', 'assembly.model_api'),
        ('assembly/model_api.py', 'ai.model_requests'),
        ('ai/text_models.py', 'ai.model_requests'),
    ):
        imports = {
            a.name for n in ast.parse((APP_DIR / filename).read_bytes()).body
            if isinstance(n, ast.ImportFrom) and n.module == provider
            for a in n.names if (a.asname or a.name) == a.name
        }
        assert required <= imports, (filename, provider, required - imports)


def test_business_context_called_in_chat():
    """_ai_call_llm_chat 中调用"""
    content = (APP_DIR / 'ai/text_models.py').read_text(encoding='utf-8')
    # 找到 _ai_call_llm_chat 函数体
    match = re.search(r'def _ai_call_llm_chat\(.*?\n(.*?)(?=\n    def |\Z)', content, re.DOTALL)
    assert match, '_ai_call_llm_chat function not found'
    func_body = match.group(1)
    assert 'system_prompt += _ai_business_context_text()' in func_body


def test_business_context_called_in_intent():
    """_ai_call_llm_intent 中调用"""
    content = (APP_DIR / 'ai/text_models.py').read_text(encoding='utf-8')
    # 找到 _ai_call_llm_intent 函数体
    match = re.search(r'def _ai_call_llm_intent\(.*?\n(.*?)(?=\n    def |\Z)', content, re.DOTALL)
    assert match, '_ai_call_llm_intent function not found'
    func_body = match.group(1)
    assert 'system_prompt += _ai_business_context_text()' in func_body


def test_business_context_queries_warehouse():
    """函数查询仓库"""
    content = MODEL_REQUESTS.read_text(encoding='utf-8')
    match = re.search(r'def _ai_business_context_text\(\):\n(.*?)(?=\ndef |\Z)', content, re.DOTALL)
    assert match
    func_body = match.group(1)
    assert 'get_active_warehouses()' in func_body


def test_business_context_queries_category():
    """函数查询分类"""
    content = MODEL_REQUESTS.read_text(encoding='utf-8')
    match = re.search(r'def _ai_business_context_text\(\):\n(.*?)(?=\ndef |\Z)', content, re.DOTALL)
    assert match
    func_body = match.group(1)
    assert 'MaterialCategory.query' in func_body


def test_business_context_exception_safe():
    """异常时返回空字符串"""
    content = MODEL_REQUESTS.read_text(encoding='utf-8')
    match = re.search(r'def _ai_business_context_text\(\):\n(.*?)(?=\ndef |\Z)', content, re.DOTALL)
    assert match
    func_body = match.group(1)
    assert 'except Exception:' in func_body
    assert "return ''" in func_body
