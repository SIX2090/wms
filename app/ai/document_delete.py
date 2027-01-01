"""Identify a request for document deletion. This is not an authorization check."""
# AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-004
import re

from services.print_registry import PRINT_DOC_SPECS


# Keep the same vocabulary for both word orders. Some pages have no print
# template; some print labels cover multiple document types.
_PRINT_NAMES = {name for spec in PRINT_DOC_SPECS.values()
                for name in spec['label'].split('（')[0].lower().split('与')}
_PRINT_NAMES.update(spec['label'].lower() for spec in PRINT_DOC_SPECS.values())
_PAGE_NAMES = set("""
    采购入库 产品入库 其他入库 销售退货入库 销售出库 其他出库 采购退货出库 售后出库 生产出库
    领料出库 委外发料 委外收货 采购申请 销售报价 发货登记 发货信息 发货记录 mrp计划
""".split())
_ALIASES = set("""
    单据 单子 业务单 订单 工单 退料单 补料单 退货单 采购单 请购单 报价单 发货单 收货单
    发料单 委外单 调整单 退库单 出货单 进货单 送货单 收料单 领用单 申请单 报废单
    采购退货单 销售退货单 销售单 生产订单 工单领料 期初单 物料清单 bom物料清单 物料需求计划
    库存调整草稿 草稿 待办 待办事项 待办列表 待处理单据 已办 已办单据
""".split())
_NAMES = _PRINT_NAMES | _PAGE_NAMES | {name + '单' for name in _PAGE_NAMES} | _ALIASES
_NUMBER = r'[零一二两三四五六七八九十百千万几0-9]+'
_REFERENCE = rf'(?:这|那|该|此|上述|当前|所选|选中|本)(?:{_NUMBER})?[张笔个条批]?单(?:据|子)?(?!位|价|词)'
_DRAFT_NUMBER = r'(?<![a-z0-9_-])(?:[a-z][a-z0-9]{0,15}[-_])?draft[-_][0-9]{1,20}(?![a-z0-9_.-])'
_DOC_NUMBER = (
    rf'(?:{_DRAFT_NUMBER}|'
    r'(?:rk|ck|in|ou|out|oi|pi|aso|po|pr|so|sq|wo|req|sc|sf|sr|sub|tf|adj|pd|db|tz|bom|mrp)'
    r'(?:[-_][a-z0-9_-]{1,50}|\d[a-z0-9_-]{0,50}))'
)
_OBJECT = re.compile('|'.join([*map(re.escape, sorted(_NAMES, key=len, reverse=True)), _REFERENCE, _DOC_NUMBER]))
_ACTION = re.compile(r'(?:加入|放入|移入)待删除队列|删除|删掉|删去|删了|清除|清空|清理|移除|删|delete')

# Consume only recognized qualifiers. Never bridge arbitrary text such as
# “删除附件并查询入库单” or “删除物料的采购订单号字段”.
_QUANTITY = re.compile(rf'(?:前|后|第|最后)?{_NUMBER}[张笔个条份批页]')
_PERIOD = re.compile(rf'(?:上上?|本|这|下|当|{_NUMBER})个?(?:年|季度|月|(?:周|星期)[一二三四五六日天]?|天|日|小时)')
_WAREHOUSE_SCOPE = re.compile(rf'(?:{_NUMBER}号|原料|成品|半成品|辅料)仓(?:库)?[a-z0-9]?(?=的|库存调整|草稿|入库|出库)')
_SCOPE = """
    一下 所有 全部 这些 那些 这批 这张 这个 那个 这 那 该 当前 此 上述 以上 所选 选中 勾选 选定 范围内
    本仓 全仓 各仓 仓库 历史 最近 过去 近 昨天 今天 前天 昨日 今日 以前 之前 以内 内
    已完成 未完成 过期 待处理 待审核 已提交 未提交 未审核 已过账 刚刚 刚才 刚 新建 建立 创建 录入 建 旧 新 的
    销售 采购 生产 委外 库存 售后 其他 产品 退货 完工 业务 订单号 单号 编号 : ： #
""".split()
_WAY = '请 帮我 替我 给我 直接 马上 立即 批量 全部 都 全 一并 统统 一起 作 做 进行 执行 予以 彻底 永久'.split()


def _consume(text, words, *patterns):
    """Stop at the first unrecognized token, including an unrelated object."""
    while text:
        word = next((w for w in words if text.startswith(w)), '')
        if word:
            text = text[len(word):]
            continue
        for pattern in patterns:
            match = pattern.match(text)
            if match:
                text = text[match.end():]
                break
        else:
            break
    return text


_NEGATIVE = '不要 不能 不许 不准 无需 不用 禁止 别 请勿 不得 不想 不可 切勿 避免 误删 误点 不小心 撤回 误操作'.split()
_QUESTION = '如何 怎么 为什么 请问 可否 能否 是否 手工 手动 查询 查看 查一下 规定 规则 解释 示例 名称 叫做 名为 名叫 包含 谁 何时 查找 哪些 历史记录 “ 「 《'.split()
_DETAILS = """
    历史 记录 权限 规定 规则 操作 流程 方法 说明 失败 报错 原因 如何 怎么 有什么 可以吗 后 前 时
    备注 附件 图片 字段 明细 筛选 条件 提醒 设置 列表 箱 按钮 名称 模板 日志 功能 链接 电话 地址
    文件 行 选项 缓存 步骤 错了 恢复
""".split()
_OTHER = re.compile(r'(?:物料|商品|文件|图片|附件|目录|模板|标签|备注|消息|邮件)(?:编号|编码|号)?[:：]?$')


def _is_instruction(prefix, suffix):
    if prefix.endswith(('误', '不小心')) or any(word in prefix for word in _NEGATIVE) or _OTHER.search(prefix):
        return False
    if prefix.startswith(('查', '请查')) or any(word in prefix for word in _QUESTION):
        if not re.search(r'(?:然后|再|接着|后请)(?:帮我|替我|请|直接|自动|批量|把|将)*$', prefix):
            return False
    if suffix == '吗':
        return any(word in prefix for word in ('帮我', '替我', '给我'))
    if suffix.lstrip('的上里中内').startswith(tuple(_DETAILS)) or re.match(rf'的?第?{_NUMBER}行', suffix):
        return False
    return not any(word in suffix for word in ('历史记录', '删除历史', '规定', '规则', '权限', '流程',
                                               '方法', '如何', '怎么', '为什么', '哪些', '多少'))


def _clauses(message):
    # A pronoun needs an adjacent document topic, never a prior chat turn.
    for sentence in re.split(r'[。；;！？?!\n|]', message.lower()):
        topic = False
        for clause in re.split('[，,]', sentence):
            text = ''.join(clause.split())
            if topic:
                text = re.sub(r'它们?|[这那]张$', '该单', text)
            yield clause, text
            topic = any(m.end() == len(text) and not _OTHER.search(text[:m.start()])
                        for m in _OBJECT.finditer(text))


def _document_delete_request(message):
    for clause, text in _clauses(message):
        if re.match(r'\s*(?:please\s+)?delete\s+(?:all\s+)?(?:orders?|documents?|drafts?)\b', clause):
            return True
        for action in _ACTION.finditer(text):
            left = text[max(0, action.start() - 96):action.start()]
            right = text[action.end():action.end() + 96]
            # Verb first. Stop as soon as a document is found; its details
            # can be the real target (e.g. an attachment or a filter).
            target = _OBJECT.search(right)
            if target and not _consume(right[:target.start()], _SCOPE, _QUANTITY, _PERIOD, _WAREHOUSE_SCOPE):
                if _is_instruction(left, right[target.end():]):
                    return True
            if action.group() == '删' and re.match(r'单(?!位|价|词)', right) and _is_instruction(left, right[1:]):
                return True
            # Object first. Only manner words may separate it from the verb.
            for target in _OBJECT.finditer(left):
                if not _consume(left[target.end():], _WAY) and _is_instruction(left[:target.start()], right):
                    return True
    return False
