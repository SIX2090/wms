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
