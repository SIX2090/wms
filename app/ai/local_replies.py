"""WMS-AI-THINK-001-ROUTING 本地时钟与 WMS-AI-THINK-001-IDENTITY 助手身份应答。"""
import re
from ai.reply_cards import _ai_json_response
from datetime import datetime


# AI_FIX_TASK: WMS-AI-THINK-001-ROUTING
def _ai_clock_response(message, intent=None):
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    text = re.sub(r'\s+', '', message or '')
    if re.search(r'库存|物料|单据|入库|出库|盘点|到货|发货|交期|考勤|审批|创建|更新', text):
        return None
    clock_intent = (intent or {}).get('intent') == 'current_time'
    if intent and intent.get('intent') not in ('current_time', 'general_chat'):
        return None
    if not clock_intent and not re.search(r'^什么时间[?？]?$|几点(?:了|钟)?[呢吗啊？?。!！]*$|(?:现在|当前).*时间[呢吗啊？?。!！]*$|今天几号|今天日期|现在日期|当地时间|^.{1,10}时间是多少', text):
        return None
    locations = (
        ('华盛顿州', 'America/Los_Angeles'), ('华盛顿', 'America/New_York'),
        ('纽约', 'America/New_York'), ('洛杉矶', 'America/Los_Angeles'),
        ('西雅图', 'America/Los_Angeles'), ('伦敦', 'Europe/London'),
        ('东京', 'Asia/Tokyo'), ('北京', 'Asia/Shanghai'), ('上海', 'Asia/Shanghai'),
        ('中国', 'Asia/Shanghai'),
    )
    for place, zone in locations:
        if place in text:
            label = '华盛顿特区' if place == '华盛顿' else place
            break
    else:
        plain = re.sub(r'你好|您好|请问|请告诉我|帮我查一下|今天|日期|几号|现在|当前|本地|时间|几点|多少|[的是什么钟了呢吗啊，,。！？?!]', '', text)
        if not plain:
            label, zone = '北京', 'Asia/Shanghai'
        else:
            zone = str(((intent or {}).get('params') or {}).get('timezone') or '')
            if plain in ('美国', '加拿大', '澳大利亚', '俄罗斯') or not re.fullmatch(r'[A-Za-z]+(?:/[A-Za-z_-]+){1,2}', zone):
                return _ai_json_response('请明确要查询的城市或时区，例如美国华盛顿特区或华盛顿州。')
            label = zone
    try:
        now = datetime.now(ZoneInfo(zone))
    except (ZoneInfoNotFoundError, ValueError):
        return _ai_json_response('暂时无法确认该时区，请提供具体城市。')
    if '几号' in text or '日期' in text:
        return _ai_json_response(f'{label}今天是 {now:%Y-%m-%d}。')
    return _ai_json_response(f'{label}现在是 {now:%Y-%m-%d %H:%M:%S}（{now:%Z}）。')


# AI_FIX_TASK: WMS-AI-THINK-001-IDENTITY
def is_identity_question(message):
    # 本地只匹配完整的自称问题，避免截断“物料叫什么名字”等业务请求。
    text = re.sub(r'\s+', '', message or '')
    return re.fullmatch(
        r'(?:(?:你好|您好|嗨|请问|请问一下|请告诉我|请|hello|hi)[，,。！!：:]*)*'
        r'(?:[你您](?:是谁|叫什么(?:名(?:字)?)?|的?名字(?:是什么|叫什么)?|怎么称呼)'
        r'|(?:我(?:应该|该|可以|能)?|应该)?(?:怎么|如何)称呼[你您]'
        r'|(?:简单)?(?:介绍一下[你您]自己|自我介绍(?:一下)?))'
        r'[吗呢呀啊吧，,。！!？?～~]*', text, re.I,
    ) is not None


def _ai_identity_response(message, intent=None):
    if intent == 'assistant_identity' or is_identity_question(message):
        return _ai_json_response('你好，我是 WMS AI 助手。')
    return None
