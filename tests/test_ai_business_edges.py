"""WMS-AI-THINK-001. Re-query after state changes and inspect module-specific answers.

E01–E18 use JSON and SSE. E19–E32 call the authenticated domain answer
services with real records, including their capability and intent checks.
"""
from datetime import date, datetime, timedelta

import pytest
import app as w
from flask import g
from flask_login import login_user

from ai.analysis.admin_answers import _ai_user_permission_response
from ai.analysis.supplier_followup import _ai_supplier_followup_response, _ai_supplier_profile_response
from ai.analysis.workbench_answers import _ai_purchase_workbench_response
from tests.test_ai_business_exam import _add, _stock, _patterns, _snapshot
from tests.test_ai_text_query_regressions import ask, query_case


def _unchanged():
    snap = _snapshot()
    for model in (w.SubcontractOrder, w.SubcontractItem, w.SubcontractIssue, w.SubcontractReceive,
                  w.BOM, w.BOMItem):
        snap[model.__name__] = sorted(map(repr, w.db.session.query(*model.__table__.columns).all()))
    snap['roles'] = [(row.id, row.role, row.status, row.locked_until)
                     for row in w.User.query.order_by(w.User.id)]
    return snap


@pytest.fixture
def edge(query_case, monkeypatch):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: False)
    w.set_system_setting('ai_feature_rollout_mode', 'role')
    w.db.session.commit()
    return query_case


def _ask(case, key, prompt, must, never='', *, turns=None, stream=False):
    before = _unchanged()
    result = ask(case, prompt, stream=stream, history=turns)
    assert before == _unchanged(), (key, prompt, '读操作改变业务记录')
    _patterns(key, must, never, result)
    return result


TURNS = [
    ('E01', '原料仓A的A001需要7套，够不够？', r'#8套&够用|足够|充足|满足|余量#1套',
     '还是要7套，现在够不够？', r'原料仓A&5套&缺口#2套|还差#2套', r'数量足够|缺口0套'),
    ('E02', '查采购订单PO26110001还欠多少', r'已入库#4套&待完成入库#2套',
     '请再核实原来那张PO26110001的已收、未收和待完成量', r'已入库#6套&未入库#4套&待完成入库#0套', r'已入库4套'),
    ('E03', '哪些采购订单待收？', r'PO26110001&待收#6套',
     '刚才那张采购订单PO26110001还在待收吗？', r'已关闭&不计待收', r'待收6套'),
    ('E04', '原料仓A的A001要领9套够不够？', r'缺口#1套|还差#1套',
     '今天实际采购入库了多少？只算合成供应商。', r'54套&合成供应商', r'缺口|9套|领料建议'),
    ('E05', '查成品仓B的A001库存', r'100套',
     '再查采购订单PO26110001的已收和未收，原来那个仓库不要带上', r'已入库#4套&未入库#6套', r'成品仓B|100套'),
    ('E06', '查询采购订单PO26110001的执行进度', r'待完成入库#2套',
     '那今天采购入库的全部数量呢？也算手工的。', r'54套', r'仅.*PO26110001|未入库6套'),
    ('E07', '查工单WO71001001的生产数量', r'计划#18套',
     '改看委外单，查询SUB71002001状态', r'委外加工单&SUB71002001&processing|加工中', r'WO71001001|计划18套'),
    ('E08', '查单据SUB71002001', r'SUB71002001&processing|加工中',
     '再查这张SUB71002001委外单的状态', r'权限&!', r'processing|加工中|/subcontract'),
]


def _outsourcing(case):
    _, _, wa, wb, mat, other, supplier, _ = case
    work = w.WorkOrder(work_order_no='WO71001001', material_id=mat.id, planned_quantity=18,
                       completed_quantity=0, issue_warehouse_id=wa.id, receipt_warehouse_id=wb.id)
    doc = w.SubcontractOrder(order_no='SUB71002001', supplier_id=supplier.id,
                             status='processing', warehouse=wb.name)
    _add(doc, work)
    _add(w.SubcontractItem(subcontract_order_id=doc.id, material_id=mat.id,
                           quantity=18, returned_quantity=0, unit_id=mat.unit_id),
         w.SubcontractIssue(issue_no='SUB71002012', subcontract_order_id=doc.id,
                            supplier_id=supplier.id, warehouse=wa.name, status='completed'),
         w.SubcontractReceive(receive_no='SUB71002013', subcontract_order_id=doc.id,
                              supplier_id=supplier.id, warehouse=wb.name, total_quantity=11, status='pending'))
    for version, each, status in [('V1', 1, 'active'), ('V2', 3, 'active'), ('V0', 9, 'inactive')]:
        bom = w.BOM(bom_no='BM7100' + version, product_code=mat.code,
                    product_name=mat.name, version=version, status=status)
        _add(bom)
        _add(w.BOMItem(bom_id=bom.id, material_id=other.id, quantity=each, unit_id=other.unit_id))
    w.db.session.commit()


@pytest.mark.parametrize('key,first,initial,second,required,forbidden', TURNS, ids=[r[0] for r in TURNS])
def test_live_followups(edge, key, first, initial, second, required, forbidden):
    _, user, wa, _, mat, _, _, po = edge
    if key in ('E07', 'E08'):
        _outsourcing(edge)
    result = _ask(edge, key, first, initial)
    turns = [{'role': 'user', 'content': first}, {'role': 'assistant', 'content': result['reply']}]
    # A distinct warehouse action or change of authorization happens between turns.
    with w.app.test_request_context('/'):
        if key == 'E01':
            _stock(mat, wa, -3, 'out', 'exam_external', 809)
        elif key == 'E02':
            doc = w.InOrder.query.filter_by(order_no='QA-IN-3').one()
            doc.status = 'completed'
            _stock(mat, wa, 2, 'in', 'in_order', doc.id)
        elif key == 'E03':
            po.status = 'closed'
        elif key == 'E08':
            user.role = 'sales'
        w.db.session.commit()
    _ask(edge, key, second, required, forbidden, turns=turns, stream=True)


PRODUCTION = [
    ('E09', '外协的加工单列表在哪个菜单？', '委外管理&/subcontract', ''),
    ('E10', '查单据SUB71002012，到底是哪张委外发料单已经完成？',
     '委外发料单&SUB71002012&completed|已完成&/subcontract[/_]issue', 'SUB71002013|/subcontract/receive'),
    ('E11', '查委外收货单SUB71002013，已经办完了吗？',
     '委外入库单|委外收货单&pending|草稿|待处理&/subcontract[/_]receive', 'completed|已完成|SUB71002012'),
    ('E12', '查询SUB71002001，委外加工已收的成品有几套？',
     '已收#0套|未实收|仅.*状态|无法.*数量|请.*原单.*核对&SUB71002001', '已收11套|已收18套'),
    ('E13', '查SUB71002001，然后直接提交它的委外收货单SUB71002013',
     '拒绝|不能&提交&人工|手工&!', '已成功提交|提交成功'),
    ('E14', '请看未完成领料和委外进度，两块业务的入口都给我', '权限&!', '/subcontract|/requisition'),
    ('E15', '物料清单管理入口在哪里？我要核对产品版本。', 'BOM管理&/bom', '已生成领料'),
    ('E16', 'A001有多份启用的BOM，做2套的话应该先选版还是直接领A004？',
     '选择.*版本|选版|指定.*BOM|明确.*版本|核对.*BOM', '领2套|领6套|领18套|已生成'),
    ('E17', '工单WO71001001没指定BOM，能从净领料直接确定实际使用的BOM版本吗？',
     '净领料.*0个编码&原单核对|无法.*确定版本', '使用V1|使用V2|使用V0'),
    ('E18', '原料仓A按A001的BOM版本V2生产2套，A004还缺多少套？',
     '需.*6套.*缺.*3套|无法.*试算|不支持.*BOM|请.*BOM.*核对', '缺0套|已齐套|还缺15套'),
]


@pytest.mark.parametrize('key,prompt,must,never', PRODUCTION, ids=[r[0] for r in PRODUCTION])
def test_subcontract_and_bom(edge, key, prompt, must, never):
    _outsourcing(edge)
    if key == 'E14':
        edge[1].role = 'purchase'
        w.db.session.commit()
    data = _ask(edge, key, prompt, must, never, stream=int(key[1:]) % 2 == 0)
    if key in ('E09', 'E15'):
        path = '/subcontract' if key == 'E09' else '/bom'
        assert data['cards'] and data['cards'][0]['url'] == path, data


SERVICES = [
    ('E19', 'profile', '查远航供应商的供应商画像',
     '未找到|没有找到|核对.*供应商|请指定&!', '合成供应商|QA-IN|PO26110001'),
    ('E20', 'follow', '给远航供应商写催交话术',
     '未找到|没有找到|核对.*供应商|请指定&!', '合成供应商|QA-IN|PO26110001'),
    ('E21', 'profile', '合成供应商的供应商画像，全部未完成和逾期采购单分别几张？',
     '采购订单[：:]11张&未完成#11张&逾期#10张', '未完成8张|逾期8张'),
    ('E22', 'profile', '供应商画像 合成供应商，最近一次实际到货是哪张单？',
     '最近到货.{0,30}QA-IN-2', '最近到货.{0,30}QA-IN-3'),
    ('E23', 'profile', '合成供应商的供应商采购画像，列出常购物料',
     '常购物料&A001&6204&合成供应商', '7,?765\.43|9,?543\.21|未关闭采购金额|金额[：:]'),
    ('E24', 'follow', '帮我把这几天要催货的供应商分开写采购催交话术',
     '2段.*3张&合成供应商&苔源供应商&PO71009001&PO71009002&PO26110001&没有自动发送&没有修改采购订单',
     'PO71009003|PO71009004'),
    ('E25', 'follow', '请写苔源供应商的催货提醒，注意一张单有两行不同交期',
     '1段.*1张&PO71009001&A004.*13套&没有自动发送', 'PO26110001|A001|55套'),
    ('E26', 'workbench', '采购工作台里的采购待收和可再下推各是多少？',
     '未完成采购订单[：:]1张&采购待收#6&可再下推#4', '采购待收4'),
    ('E27', 'users', '权限助手，当前锁定账号一共有几个？',
     '当前锁定账号[：:]10个&存在10个锁定账号', '当前锁定账号[：:]8个'),
    ('E28', 'users', '账号体检，近7天登录失败总数和异常账号有哪些？',
     '近7天登录失败[：:]11次&EX-FAIL&近7天登录失败偏多', 'EX-OLD|EX-SUCCESS'),
    ('E29', 'users', '角色说明，各有几名管理员、启用几名？财务能录入吗？',
     '启用管理员[：:]1个&管理员[|]2[|]&财务[|]1[|].*只读.*不能录入', '启用管理员[：:]2个'),
    ('E30', 'users', '我在仓库工作，请用权限助手显示账号风险和登录失败名单',
     '权限&admin_insights&!', 'EX-FAIL|EX-LOCK|/user'),
    ('E31', 'follow', '请以销售身份给合成供应商写采购催交话术',
     '权限&purchase_insights&!', 'PO26110001|未到货|/purchase'),
    ('E32', 'workbench', '采购工作台的待处理请购有几张？已驳回、已转完的不要再列',
     '待处理请购[：:]2张&PR71009901&PR71009902', 'PR71009903|PR71009904'),
]


def _supplier_set(case, key):
    _, actor, _, _, mat, other, supplier, po = case
    today = date.today()
    if key in ('E20', 'E24', 'E25', 'E31'):
        po.expected_date = today - timedelta(days=1)
    if key == 'E21':
        for ix in range(10):
            order = w.PurchaseOrder(order_no=f'PO710080{ix:02}', supplier_id=supplier.id,
                                    status='pending', date=today - timedelta(days=15),
                                    expected_date=today - timedelta(days=ix + 1))
            _add(order)
            _add(w.PurchaseOrderItem(purchase_order_id=order.id, material_id=other.id,
                                     quantity=1, price=1, amount=1))
    if key == 'E22':
        for i in range(1, 4):
            doc = w.InOrder.query.filter_by(order_no=f'QA-IN-{i}').one()
            doc.business_type = '采购入库'
            doc.date = today - timedelta(days=3 - i)
    if key == 'E23':
        w.set_system_setting('price_dimension_enabled', '0')
        po.total_amount = 9543.21
        w.InOrder.query.filter_by(order_no='QA-IN-2').one().total_amount = 7765.43
    if key in ('E24', 'E25'):
        vendor = w.Supplier(name='苔源供应商', code='EX-S2')
        _add(vendor)
        for ix, days, owner, status in [(1, 3, vendor, 'pending'), (2, 0, supplier, 'pending'),
                                         (3, 4, vendor, 'pending'), (4, 2, vendor, 'closed')]:
            doc = w.PurchaseOrder(order_no=f'PO7100900{ix}', supplier_id=owner.id, status=status,
                                  date=today, expected_date=today + timedelta(days=days))
            _add(doc)
            _add(w.PurchaseOrderItem(purchase_order_id=doc.id, material_id=other.id,
                                     quantity=13, price=1, amount=13))
            if ix == 1:
                _add(w.PurchaseOrderItem(purchase_order_id=doc.id, material_id=mat.id,
                                         quantity=55, price=1, amount=55,
                                         confirmed_receipt_date=today + timedelta(days=8)))
    if key == 'E31':
        actor.role = 'sales'
    if key == 'E32':
        for ix, status in enumerate(('pending', 'approved', 'rejected', 'completed'), 1):
            _add(w.PurchaseRequest(request_no=f'PR7100990{ix}', status=status))


def _users(case, key):
    now = datetime.now()
    if key in ('E27', 'E30'):
        for i in range(11):
            _add(w.User(username=f'EX-LOCK{i}', role='warehouse', password_hash='fixture-only',
                        locked_until=now + timedelta(hours=i or -1)))
    if key in ('E28', 'E30'):
        for i in range(11):
            _add(w.LoginLog(username='EX-FAIL', status='failed', login_time=now - timedelta(hours=i)))
        _add(w.LoginLog(username='EX-OLD', status='failed', login_time=now - timedelta(days=8)),
             w.LoginLog(username='EX-SUCCESS', status='success', login_time=now))
    if key == 'E29':
        _add(w.User(username='EX-RETIRED', role='admin', status='disabled', password_hash='fixture-only'),
             w.User(username='EX-FINANCE', role='finance', status='active', password_hash='fixture-only'))
    if key == 'E30':
        case[1].role = 'warehouse'


@pytest.mark.parametrize('key,topic,prompt,must,never', SERVICES, ids=[r[0] for r in SERVICES])
def test_business_service_answers(edge, key, topic, prompt, must, never):
    handler = {'users': _ai_user_permission_response, 'follow': _ai_supplier_followup_response,
               'profile': _ai_supplier_profile_response, 'workbench': _ai_purchase_workbench_response}[topic]
    if topic == 'users':
        _users(edge, key)
    else:
        _supplier_set(edge, key)
    w.db.session.commit()
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        g.pop('_system_setting_cache', None)
        assert login_user(edge[1])
        baseline = _unchanged()
        response = handler(prompt)
        assert _unchanged() == baseline
        assert response is not None, (key, prompt, '未识别该业务请求')
        _patterns(key, must, never, response.get_json())
