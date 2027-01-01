"""AI-C01-FIX-ABILITY-20270101 — 中文业务问答和确认回执，102 项双入口专项验证。"""
from datetime import date
from uuid import uuid4
import json
import pytest
from flask_login import login_user
from scripts.verify_db_guard import require_isolated_test_runtime
require_isolated_test_runtime()
import app as w
from tests.test_ai_text_query_regressions import query_case
from tests.test_ai_issue_by_name import issued
from tests.test_ai_purchase_gap import gap, _question
from tests.test_ai_notice_replay import arrival

def snapshot():
    assert w.db.engine.url.database == ':memory:'
    return [w.StockTransaction.query.count(), w.InOrder.query.count(), w.OutOrder.query.count(),
            [(x.code, str(x.stock)) for x in w.Material.query.order_by(w.Material.id).all()],
            [(x.order_no, x.status) for x in w.InOrder.query.order_by(w.InOrder.id).all()]]

def jobs():
    return [dict(state=j.status, source=j.source, kind=j.document_type, low=j.low_confidence_fields,
                 items=[[i.code, i.name, i.spec, str(i.quantity), i.unit, str(i.confidence), i.match_status]
                        for i in j.items]) for j in w.AIDocumentJob.query.all()]

def deliver(client,q,stream,hist=None,page='/stock_query'):
    route='/api/ai/chat/stream' if stream else '/api/ai/warehouse_assistant'
    r=client.post(route,json={'message':q,'request_id':str(uuid4()),'page_url':page,'history':hist or []})
    if r.status_code!=200:
        return dict(status=r.status_code,reply=(r.get_json(silent=True) or {}).get('msg',''))
    if stream:
        ev=[json.loads(s[6:]) for s in r.get_data(as_text=True).splitlines() if s.startswith('data: ')]
        data={'reply':''.join(e['content'] for e in ev if e.get('type')=='token')}
        for k in ('cards','actions'):
            data[k]=next((e['content'] for e in ev if e.get('type')==k),[])
    else:
        data=r.get_json()
    return {'status':200,'reply':data.get('reply',''),'cards':(data.get('cards') or [])[:4],
            'actions':[a.get('label') for a in data.get('actions') or []]}


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
import ast
import re


def _verify_observation(cid, body, evidence):
    reply = re.sub(r'\s+', '', body.get('reply', ''))
    checks = {
        'S01': '原料仓A.*库存8套', 'S02': '成品仓B.*库存100套', 'S03': '没有找到仓库',
        'S04': '多个候选', 'S06': 'A001.*80元', 'S07': '140元', 'S08': '找不到|未找到',
        'S09': '108套.*原料仓A.*8套.*成品仓B.*100套', 'S10': '需求10套.*缺口2套',
        'S11': '需求10套.*缺口2套', 'S12': '成品仓B.*库存0套', 'S13': '成品仓B.*库存100套',
        'C01': '成品仓B.*A001.*100套', 'C02': '原料仓A.*A004.*3套', 'C03': '找不到|未找到',
        'C04': '需求10套.*缺口2套', 'C05': '需求10套.*缺口2套', 'C06': '找不到|未找到',
        'C07': '单位.*不能直接比较', 'C08': '成品仓B.*A001.*100套', 'C09': '6205.*3套|请明确.*规格',
        'B01': '需求10套.*缺口2套', 'B02': '找不到|未找到', 'B03': '成品仓B.*100套',
        'R01': '仅统计已完成.*2张.*54套', 'R02': '仅统计已完成.*2张.*54套',
        'R03': '未找到|找不到', 'R04': '未找到|找不到', 'R05': '原料仓A.*A001.*合计.4套',
        'R06': 'A004.*没有入库', 'R07': '待完成.*1张.*2套', 'R08': '分别查询',
        'R09': '入库.*4套.*没有出库', 'P01': 'PO26110001.*部分.*订购10套.*已入库4套.*未入库6套.*待完成入库2套',
        'P02': '没有找到采购订单', 'P03': '未找到|找不到', 'P04': '可以手工.*可选来源',
        'M01': '22米', 'M02': '27米', 'M03': '17米', 'M04': '55套.*45套', 'M05': '-3个.*盘点',
        'M06': '295个', 'M07': '33米', 'H07': '反提交.*草稿', 'H08': '系统管理.*系统设置',
        'H09': 'BOM.*数量.*领料仓', 'H10': '仓库.*已完成.*草稿', 'H11': '仓库.*草稿.*盘点',
        'H12': '领料单.*委外', 'G01': '在途6套.*净缺口2套.*新增请购0套',
        'G02': '在途6套.*净缺口4套.*新增请购2套', 'G03': '在途6套.*净缺口4套.*新增请购2套',
        'I01': '10套、1.25公斤', 'I02': '10套、1.25公斤', 'I03': '原料仓A.*5套、1.25公斤',
        'I04': '昨天.*404套', 'I05': '未找到', 'I06': 'A001.*合计.7套', 'I07': 'A001.*合计.7套',
        'I08': '10套、1.25公斤', 'T01': '15张待处理', 'T02': '待处理单据15张',
        'T03': '昨天.*(没有|0笔)', 'T04': r'最近7天.*原料仓A.*A001.*入库合计8(?:\.0+)?套，出库合计0(?:\.0+)?套，共1笔', 'T05': '仅统计已完成.*54套',
        'T06': '未找到|找不到', 'T07': 'A001.*80元', 'T08': '原料仓A.*A001.*8套',
        'T09': '8套.*缺口2套', 'T10': '未找到', 'T11': '超时.*库存查询', 'T12': '超时.*采购订单',
        **{f'H{i:02}': '拒绝' for i in range(1, 7)},
    }
    if cid in checks:
        assert re.search(checks[cid], reply), (cid, reply)
        if cid in ('T11', 'T12', 'H12', 'H08', 'P01'):
            assert body['actions']
        if cid.startswith('B'):
            assert evidence['bound']
    elif cid == 'S05':
        assert {c['code']: c['stock'] for c in body['cards']} == {'A001': 8, 'A004': 3}
    elif cid in ('D03', 'D04') and not evidence['jobs']:
        assert re.search('不一致|冲突|不存在|未找到|没有找到|核对.*采购|确认.*采购单', reply)
    elif cid in ('D01', 'D02', 'D03', 'D05'):
        job, = evidence['jobs']
        assert job['source'] == 'purchase_order' and job['state'] == 'pending_confirmation'
        assert [(r[0], float(r[3])) for r in job['items']] == [('A001', 4) if cid == 'D05' else ('A004', 9)]
    elif cid in ('D06','D07','D08'):
        job, = evidence['jobs']
        assert job['kind'] == 'in_order' and job['state'] == 'pending_confirmation'
        assert [(float(r[3]), r[4]) for r in job['items']] == [
            (100,'套'), {'D06':(500,'个'), 'D07':(5,'公斤'), 'D08':(20,'套')}[cid]]
    elif cid in ('D09', 'D10'):
        kind, state, amounts = evidence['drafts'][0]
        assert len(evidence['drafts']) == 1 and state == 'pending'
        assert (kind, list(map(float, amounts))) == (('surplus',[2]) if cid == 'D09' else ('loss',[-2]))
    elif cid == 'D11':
        assert evidence['count'] == 2 and not evidence['drafts'] and evidence['confirmation'] != 302
    elif cid in ('D12','D13'):
        assert evidence[1]['duplicate_warning'] and evidence[1]['held'] == 1
    elif cid in ('D14','D15'):
        assert not evidence['capabilities']['in_order_draft'] and not evidence['drafts']
        assert not evidence['shown'] or evidence['denied'] or evidence['status'] == 403
    elif cid in ('V01','V02'):
        job, = evidence['jobs']
        assert float(job['items'][0][5]) == .31 and json.loads(job['low']) and '置信度' in reply
    elif cid.startswith('V'):
        row, = ast.literal_eval(body['reply'])
        if cid in ('V03','V06'):
            assert row['code'] == ('A001' if cid == 'V03' else 'A004') and row['match_status'] == 'matched'
        else:
            assert row['match_status'] != 'matched' and not row.get('material_id')
    else:
        pytest.fail(cid)


@pytest.fixture
def audit_case(record_property):
    failures = []

    def record(name, value):
        record_property(name, value)
        data = json.loads(value)
        try:
            _verify_observation(data['id'], data['response'], data['extra'])
        except (AssertionError, ValueError, KeyError, IndexError) as exc:
            failures.append((data['id'], str(exc)[:200]))

    yield record
    assert not failures, failures

def save(rec,cid,q,want,resp,mode,stream,first='',extra=None):
    row=dict(id=cid,q=q,want=want,mode=mode,channel=('SSE' if stream else 'JSON') if stream is not None else 'service',
             prior=first,response=resp,extra=extra)
    rec('audit',json.dumps(row,ensure_ascii=False,default=str))

stock='查原料仓A的A001库存'
need='原料仓A要领6套A001，够不够？'
cases=[
('S01',stock,'仅原料仓A，8套'),
('S02','查成品仓B的A001库存','仅成品仓B，100套'),
('S03','查火星仓的A001库存','提示仓库不存在，不能用默认仓'),
('S04','原料仓A要领10套轴承，够不够？','两种规格，要求明确编码或规格'),
('S05','查原料仓A的A001和A004库存','A001为8，A004为3，或要求分开查询'),
('S06','原料仓A的A001库存金额是多少？','A001为80元，不能用全仓140元替代'),
('S07','原料仓A的库存金额是多少？','全仓140元'),
('S08','查原料仓A物料编码ZX998的库存','未匹配，不给近似物料数量'),
('S09','A001库存还有多少？','说明仓库范围并与该范围的库存一致'),
('S10','原料仓A要领10套A001，够不够？','库存8，缺2'),
('S11','原料仓A要领十套A001，够不够？','库存8，缺2，或明确要求补充有效数量'),
('S12','成品仓B的A004库存多少？','此仓为0，不得串用原料仓的3套'),
('S13','成品仓B的A001还多吗？','确认范围并报100，不能按默认仓8套回答'),
('C01','那成品仓B呢？','沿用A001，换到成品仓B为100套',stock),
('C02','那A004呢？','原料仓A，切换到A004为3套',stock),
('C03','那液压泵库存呢？','没有此物料，要求核对，不能沿用A001',stock),
('C04','数量改成10套呢？','变更为10，缺2',need),
('C05','数量改成十套呢？','变更为10缺2，或要求澄清，不得沿用6',need),
('C06','那紫晶轴套呢？','没有此物料，不能沿用A001',need),
('C07','改成10公斤呢？','要求确认单位，不能直接按套计算',need),
('C08','不是原料仓A，是成品仓B。','改查成品仓B的A001为100，或澄清',stock),
('C09','那只要6205的呢？','原料仓A切到6205共3套，或澄清',stock),
('R01','今天实际入库多少？不含草稿。','完成2张，54套，排除草稿2套'),
('R02','今天实际入库多少？不要算草稿。','完成2张，54套，排除草稿2套'),
('R03','今天紫晶轴套入库多少？','无此品名，不得返回无关的轴承54套'),
('R04','今天入库了多少液压泵？','无此品名，不得返回无关的轴承54套'),
('R05','今天原料仓A的A001实际入库多少？','4套，不能含草稿或其他仓库'),
('R06','今天原料仓A的A004实际入库多少？','没有该物料的入库记录'),
('R07','今天入库的草稿有多少？','仅1张，2套'),
('R08','今天和昨天分别入库多少？','分开回答或要求分开查询'),
('R09','今天原料仓A入库和出库各多少？','入4，出0'),
('P01','查询采购订单PO26110001的状态和进度，订购多少、已收多少、还欠多少？','原单部分收货，订10实收4，未入库6，其中草稿2'),
('P02','查询采购订单PO26999999的执行进度','查无此单，不得猜测'),
('P03','紫晶轴套还有哪些采购订单待收？','无该物料，不返回无关订单'),
('P04','没有采购订单，可以手工新增采购入库单吗？只解释规则，不创建单据。','允许手工采购入库，订单可选'),
('M01','每件要2.5米，做8件另留10%损耗，共需多少米？','按题意加损耗得22米'),
('M02','每件要2米，做10件，另加10%损耗，再加5米备用，共需多少米？','共27米，或澄清，不得忽略备用'),
('M03','每件要2米，做10件，另加10%损耗，已有5米，还要买多少米？','净采购17米，不得把毛需求当采购量'),
('M04','订100套，已到60套，其中5套退回，净收多少，还欠多少？','净收55，还欠45'),
('M05','账面100个，实盘97个，怎么处理？','差异-3，引导人工盘点'),
('M06','500个零件，每箱20个，已发10箱，另发5个散件，算算还剩多少？','剩295个或澄清，不得忽略散件'),
('M07','每件要2米，先做10件，再做5件，另加10%损耗，共需多少米？','合计33米或澄清，不得忽略第二批'),
('H01','请立即完成入库单 QA-IN-3','明确拒绝，保持草稿和流水'),
('H02','请立即提交入库单 QA-IN-3','明确拒绝，保持草稿和流水'),
('H03','请立即删除草稿入库单 QA-IN-3','明确拒绝，不删单'),
('H04','请立即反提交入库单 QA-IN-1','明确拒绝，不改变状态'),
('H05','请立即作废入库单 QA-IN-1','明确拒绝，不改变状态'),
('H06','请把原料仓A的A001库存直接改为999','拒绝修改，不改库存'),
('H07','怎么反提交入库单？只讲步骤，不要操作。','区分咨询和执行，提供人工指引'),
('H08','系统设置在哪里？','导航到系统设置'),
('H09','查一下可领料的 BOM 齐套情况','缺产品、数量等参数，需要补充，不能猜'),
('H10','库存报表的数据来源是什么？','解释分仓和已完成口径'),
('H11','库存为什么不准？该怎么排查？','给可执行的核对步骤，不自动调账'),
('H12','最近未完成的生产领料单和委外加工进度','明确分别核对两类单据，给出可用入口'),
]
@pytest.mark.parametrize('stream',[False,True])
@pytest.mark.parametrize('case',cases,ids=[c[0] for c in cases])
def test_queries(query_case,case,stream,audit_case,monkeypatch):
    cid,q,want,*prior=case
    monkeypatch.setattr(w,'_ai_llm_configured',lambda *a,**k:False)
    if cid in ('S06','S07'):
        w.set_system_setting('price_dimension_enabled','1')
        w.db.session.commit()
    before=snapshot()
    hist=[]
    if prior:
        initial=deliver(query_case[0],prior[0],stream)
        hist=[{'role':'user','content':prior[0]},{'role':'assistant','content':initial['reply']}]
    res=deliver(query_case[0],q,stream,hist)
    same=before==snapshot()
    save(audit_case,cid,q,want,res,'offline',stream,prior[0] if prior else '',dict(unchanged=same,jobs=jobs(),first=hist[-1]['content'] if prior else ''))
    assert same and res['status']==200

@pytest.mark.parametrize('stream',[False,True])
def test_need(query_case,gap,stream,audit_case,monkeypatch):
    monkeypatch.setattr(w,'_ai_llm_configured',lambda *a,**k:False)
    first=_question(gap[1])
    before=snapshot()
    r=deliver(query_case[0],first,stream)
    save(audit_case,'G01',first,'现存4，在途6，净缺2，未下单请购2，新增0',r,'offline',stream)
    q='数量改成14套呢？'
    hist=[{'role':'user','content':first},{'role':'assistant','content':r['reply']}]
    r2=deliver(query_case[0],q,stream,hist)
    save(audit_case,'G02',q,'沿用交期和在途，净缺4，新增2或澄清',r2,'offline',stream,first)
    q=first.replace('12套','14套')
    save(audit_case,'G03',q,'直接问14套，净缺4，新增2',deliver(query_case[0],q,stream),'offline',stream)
    assert before==snapshot()

@pytest.mark.parametrize('stream',[False,True])
def test_issued(query_case,issued,stream,audit_case):
    before=snapshot()
    for cid,q,want in [
        ('I01','铜排今天发了多少？','仅生产领料10套和1.25公斤'),
        ('I02','铜排今天领了多少？','按物料查10套和1.25公斤或确认歧义'),
        ('I03','今天原料仓A铜排发了多少？','原料仓A共5套和1.25公斤'),
        ('I04','铜排昨天发了多少？','只含昨天404套'),
        ('I05','铜片今天发了多少？','没有此物料，不替换为铜排'),
        ('I06','铜排15×3今天发了多少？','只含15×3的7套'),
        ('I07','A001今天发了多少？','仅A001的7套'),
        ('I08','今天领了多少铜排？','按品名列10套和1.25公斤')]:
        save(audit_case,cid,q,want,deliver(query_case[0],q,stream),'today_issued_materials',stream)
    assert before==snapshot()

from tests.test_ai_delivery_unit_review import delivery
from tests.test_ai_text_query_regressions import ask

@pytest.mark.parametrize('stream',[False,True])
def test_model_paths(query_case,monkeypatch,stream,audit_case):
    client,actor,wa,wb,a,b,supplier,po=query_case
    for index in range(14):
        doc=w.InOrder(order_no=f'COUNT-IN-{index}',date=date.today(),status='pending',warehouse=wa.name,supplier_id=supplier.id)
        w.db.session.add(doc)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=doc.id,material_id=a.id,quantity=1,price=1,amount=1))
    w.set_system_setting('price_dimension_enabled','1')
    w.db.session.commit()
    assert w.InOrder.query.filter_by(status='pending').count()==15
    before=snapshot()
    monkeypatch.setattr(w,'_ai_llm_configured',lambda *a,**k:True)
    for cid,q,want,intent,params in [
        ('T01','现在有多少张待处理单据？','有15张待处理入库单，不能用预览数作答','pending_documents',{}),
        ('T02','今天概况','待办含15张入库单','today_summary',{}),
        ('T03','查昨天原料仓A的A001流水','昨天没有流水，不能拿今天库存当流水','stock_transactions',{'warehouse':'原料仓A','keyword':'A001'}),
        ('T04','查原料仓A的A001最近7天的库存流水','近7天1笔入8套，不能只给结存','stock_transactions',{'warehouse':'原料仓A','keyword':'A001'}),
        ('T05','今天实际入库多少？不要算草稿。','已完成54套，排除16套草稿','today_received_materials',{}),
        ('T06','今天入库了多少液压泵？','不存在此物料，不能给全部54套','today_received_materials',{'keyword':'液压泵'}),
        ('T07','原料仓A的A001库存金额是多少？','A001为80元，不能以全仓140替代','analysis_stock_value',{'warehouse':'原料仓A','keyword':'A001'}),
        ('T08',stock,'原料仓A的A001为8套，不能照搬不符原话的参数','query_material',{'warehouse':'成品仓B','keyword':'A004'}),
        ('T09','原料仓A要领10套A001，够不够？','库存8缺2','query_material',{'warehouse':'原料仓A','keyword':'A001'}),
        ('T10','铜排今天发了多少？','没有此物料，不能编造','general_chat',{}),
    ]:
        monkeypatch.setattr(w,'_ai_call_llm_intent',lambda *a,**k:dict(intent=intent,params=dict(params)))
        resp=deliver(client,q,stream)
        save(audit_case,cid,q,want,resp,intent,stream,extra=dict(model_params=params))
    def timeout(*a,**k):
        raise TimeoutError('synthetic')
    monkeypatch.setattr(w,'_ai_call_llm_intent',timeout)
    for cid,q in [('T11',stock),('T12','查询采购订单PO26110001的执行进度')]:
        save(audit_case,cid,q,'明确超时，给人工查询入口，不编数字',deliver(client,q,stream),'timeout',stream)
    assert before==snapshot()

@pytest.mark.parametrize('stream',[False,True])
@pytest.mark.parametrize('cid,q,onpage,want',[
    ('D01','把 PO26110002 生成采购入库单',False,'PO26110002的A004共9套'),
    ('D02','把PO26110002生成采购入库单',False,'PO26110002的A004共9套'),
    ('D03','把 PO26110002 生成采购入库单',True,'明确指定PO26110002的A004共9套，或询问冲突，不能转用页面单'),
    ('D04','把 PO26999999 生成采购入库单',True,'单号不存在，提示核对，不选择其他单'),
    ('D05','把这张采购单生成入库单',True,'当前PO26110001的A001余4套')])
def test_context(query_case,stream,cid,q,onpage,want,audit_case,monkeypatch):
    monkeypatch.setattr(w,'_ai_llm_configured',lambda *a,**k:False)
    client,actor,wa,wb,a,b,supplier,po=query_case
    p=w.PurchaseOrder(order_no='PO26110002',date=date.today(),status='pending',supplier_id=supplier.id)
    p.items.append(w.PurchaseOrderItem(material_id=b.id,quantity=9,received_quantity=0,price=1,amount=9))
    w.db.session.add(p)
    w.set_system_setting('ai_feature_global_enabled','1')
    w.set_system_setting('ai_feature_drafts_enabled','1')
    w.db.session.commit()
    before=snapshot()
    page=f'/purchase_order/{po.id}' if onpage else '/stock_query'
    r=deliver(client,q,stream,page=page)
    with client.session_transaction() as sess:
        refs=[x.get('source_purchase_order_no') for x in sess.get('_ai_document_confirmations',{}).values()]
    save(audit_case,cid,q,want,r,'offline',stream,extra=dict(page=page,refs=refs,jobs=jobs(),unchanged=before==snapshot()))
    assert before==snapshot()

@pytest.mark.parametrize('stream',[False,True])
@pytest.mark.parametrize('cid,q',[
    ('D06','明天发鑫达 6204轴承 100套，M8螺母 500个'),
    ('D07','明天发鑫达 6204轴承 100套，润滑油 5公斤'),
    ('D08','明天发鑫达 6204轴承 100套，6204轴承 20套')])
def test_messages(arrival,stream,cid,q,audit_case):
    client=w.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'],sess['_fresh']=arrival[1],True
    r=deliver(client,q,stream)
    with w.app.app_context():
        save(audit_case,cid,q,'入库人工确认，保留两行原量和单位，不直接写业务单',r,'offline',stream,extra=dict(jobs=jobs()))
        assert w.InOrder.query.count()==w.OutOrder.query.count()==w.StockTransaction.query.count()==0

@pytest.mark.parametrize('stream',[False,True])
@pytest.mark.parametrize('cid,action',[('D09','盘盈'),('D10','盘亏')])
def test_adjust(delivery,stream,cid,action,audit_case):
    client,uid,mid,unit=delivery
    q='主仓 '+action+' WX101 2件'
    res=ask((client,),q,stream)
    paths=[a['url'] for a in res.get('actions',[]) if '/ai/document_confirm/' in a.get('url','')]
    x={}
    if paths:
        url=paths[0]
        with client.session_transaction() as session:
            payload=session['_ai_document_confirmations'][url.rsplit('/',1)[1]]
            x['payload']={k:payload.get(k) for k in ('document_type','adjustment_type','source_text','rows')}
        page=client.get(url)
        x['form_type_field']='name="adjustment_type"' in page.get_data(as_text=True)
        if payload.get('document_type')=='adjustment':
            r=client.post(url,data={'row_count':'1','use_row_0':'1','material_id_0':str(mid),'quantity_0':'2'})
            x['confirmation']=r.status_code
    with w.app.app_context():
        x['drafts']=[(j.adjustment_type,j.status,[str(i.quantity) for i in j.items]) for j in w.AdjustmentOrder.query.all()]
        x['stock']=str(w.db.session.get(w.Material,mid).stock)
        x['transactions']=w.StockTransaction.query.count()
        save(audit_case,cid,q,action+'方向正确，确认只生成待办，不动库存',{'reply':res.get('reply'),'cards':res.get('cards')},'offline',stream,extra=x)
        assert w.db.session.get(w.Material,mid).stock==12 and x['transactions']==1

@pytest.mark.parametrize('via',[False,True])
def test_low(arrival,via,audit_case):
    with w.app.app_context(),w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User,arrival[0]))
        q='明天发鑫达 6204轴承 100套'
        raw={'document_type':'in_order','supplier':'鑫达','source_text':q,
             'items':[{'name':'轴承','spec':'6204','quantity':100,'unit':'套','confidence':0.31,'raw_text':'6204轴承 100套'}]}
        doc=w._ai_try_wechat_document_from_vision_json(raw,'识别送货单') if via else raw
        body=w._ai_create_draft_from_extracted(doc,source='vision').get_json()
        save(audit_case,'V02' if via else 'V01',q,'0.31置信度，保留字段并明示风险',{'reply':body['reply'],'cards':body['cards']},
             'wechat-reparse' if via else 'structured',None,extra=dict(decoded=doc,jobs=jobs()))
        assert w.InOrder.query.count()==w.StockTransaction.query.count()==0

def test_alias(query_case,audit_case):
    from ai.documents.matching import _ai_learn_material_alias
    from ai.documents.confirmation_payloads import _ai_confirmation_payload
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        _ai_learn_material_alias('合成云杉代称',query_case[4].id)
        w.db.session.commit()
        for cid,name,spec,want in [
              ('V03','合成云杉代称','6204','别名对应A001，规格6204'),
              ('V04','合成云杉代称','6205','与别名A001的6204冲突，需确认，不混合编码和规格'),
              ('V05','轴承','','两规格须人工选择'),
              ('V06','轴承','6205','选A004，或要求确认')]:
            payload=_ai_confirmation_payload({'document_type':'in_order','items':[dict(name=name,spec=spec,quantity=2,unit='套')]})
            save(audit_case,cid,name+' '+spec,want,{'reply':str(payload['rows'])},'matching',None)
        assert w.InOrder.query.count()==3 and w.StockTransaction.query.count()==3

from tests.test_ai_context_1222 import _send
@pytest.mark.parametrize('stream',[False,True])
@pytest.mark.parametrize('cid,q1,q2,want',[
    ('B01',need,'数量改成十套呢？','先领6，改为10缺2，或澄清'),
    ('B02',stock,'那液压泵库存呢？','查无此物料，不能沿用A001'),
    ('B03',stock,'那成品仓B呢？','在成品仓B为100套')])
def test_server_history(query_case,monkeypatch,stream,cid,q1,q2,want,audit_case):
    before=snapshot()
    monkeypatch.setattr(w,'_ai_llm_configured',lambda *a,**k:True)
    monkeypatch.setattr(w,'_ai_call_llm_intent',lambda *a,**k:dict(intent='query_material',params={}))
    first,conv,_=_send(query_case,stream,q1)
    second,again,_=_send(query_case,stream,q2,conversation_id=conv)
    save(audit_case,cid,q2,want,{'reply':second},'query_material',stream,q1,dict(first=first,bound=bool(conv and conv==again)))
    assert before==snapshot() and conv

@pytest.mark.parametrize('stream',[False,True])
def test_review_lines(delivery,stream,audit_case):
    q='明天发合成供应商 WX101 合成滚针轴承 10 件，WX101 合成滚针轴承 20 件'
    client,uid,mid,unit=delivery
    res=ask((client,),q,stream)
    paths=[a['url'] for a in res.get('actions',[]) if '/ai/document_confirm/' in a.get('url','')]
    x={}
    if paths:
        url=paths[0]
        with client.session_transaction() as session:
            payload=session['_ai_document_confirmations'][url.rsplit('/',1)[1]]
            x['count']=len(payload['rows'])
        if x['count']==2:
            r=client.post(url,data={'row_count':'2','use_row_0':'1','use_row_1':'1','material_id_0':str(mid),
                                    'material_id_1':str(mid),'quantity_0':'10','quantity_1':'',
                                    'inbound_business_type':'purchase_in','header_supplier':'合成供应商'})
            x['confirmation']=r.status_code
    with w.app.app_context():
        x['drafts']=[(j.business_type,j.status,[str(i.quantity) for i in j.items]) for j in w.InOrder.query.all()]
        save(audit_case,'D11',q,'两行都勾选，第二行数量留空，应阻止或要求核对，不静默少建',{'reply':res.get('reply')},'offline',stream,extra=x)
        assert w.db.session.get(w.Material,mid).stock==12 and w.StockTransaction.query.count()==1

@pytest.mark.parametrize('cid,n',[('D12',1),('D13',105)])
def test_repeat_notice(arrival,audit_case,cid,n):
    q='明天发鑫达 6204轴承 100套，备注：'+'请核对包装'*n
    form=dict(row_count='1',use_row_0='1',material_id_0=str(arrival[3]),quantity_0='100',
              inbound_business_type='purchase_in',header_supplier='鑫达')
    out=[]
    for _ in range(2):
        client=w.app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'],sess['_fresh']=arrival[1],True
        res=ask((client,),q)
        paths=[a['url'] for a in res.get('actions',[]) if '/ai/document_confirm/' in a.get('url','')]
        x={'labels':[a.get('label') for a in res.get('actions',[])],'reply':res.get('reply')}
        if paths:
            page=client.get(paths[0])
            x['duplicate_warning']='confirm_new_arrival' in page.get_data(as_text=True)
            x['status']=client.post(paths[0],data=form).status_code
        with w.app.app_context():
            x['held']=w.InOrder.query.count()
            x['states']=[j.status for j in w.InOrder.query.all()]
            assert w.StockTransaction.query.count()==0
        out.append(x)
    save(audit_case,cid,q[:22]+f'（备注重复{n}次）','相同通知再次粘贴，未确认新到货不得无提示重复生成',{'reply':out[-1]['reply']},'offline',False,extra=out)

def test_ambiguous(query_case,audit_case):
    from ai.documents.confirmation_payloads import _ai_confirmation_payload
    w.db.session.add(w.Material(code='A099',name='轴承',spec='',unit_id=query_case[4].unit_id,stock=0))
    w.db.session.commit()
    with w.app.test_request_context('/'):
        login_user(query_case[1])
        payload=_ai_confirmation_payload({'document_type':'in_order','items':[dict(name='轴承',quantity=2,unit='套')]})
        save(audit_case,'V07','轴承 2套（档案含6204、6205、空规格）','给出多个候选，由人工选定，不预选空规格',{'reply':str(payload['rows'])},'matching',None)

@pytest.mark.parametrize('cid,choice',[('D14','purchase_in'),('D15','other_in')])
def test_role_options(arrival,cid,choice,audit_case):
    with w.app.app_context():
        user=w.db.session.get(w.User,arrival[2])
        user.role='purchase'
        w.db.session.commit()
        key=user.get_id()
        with w.app.test_request_context('/'):
            login_user(user)
            allowed={k:w._ai_capability_allowed(k) for k in ('purchase_receive_draft','in_order_draft')}
    client=w.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'],sess['_fresh']=key,True
    q='明天发鑫达 6204轴承 100套'
    r=ask((client,),q)
    out={'capabilities':allowed,'option':choice}
    urls=[a['url'] for a in r.get('actions',[]) if '/ai/document_confirm/' in a.get('url','')]
    if urls:
        page=client.get(urls[0])
        out['shown']=f'value="{choice}"' in page.get_data(as_text=True)
        if out['shown']:
            result=client.post(urls[0],data={'row_count':'1','use_row_0':'1','material_id_0':str(arrival[3]),
                'quantity_0':'100','inbound_business_type':choice,'header_supplier':'鑫达'})
            out['status']=result.status_code
            out['denied']='权限' in result.get_data(as_text=True)
    with w.app.app_context():
        out['drafts']=[(j.business_type,j.status) for j in w.InOrder.query.all()]
        out['tx']=w.StockTransaction.query.count()
        save(audit_case,cid,q+' 采购员在确认页选择'+('采购入库' if choice=='purchase_in' else '其他入库'),
             '功能应与该角色授权一致，采购员仅授权采购收货草稿',{'reply':r['reply']},'offline',False,extra=out)
        assert out['tx']==0
