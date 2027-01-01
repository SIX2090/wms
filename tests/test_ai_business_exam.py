"""WMS-AI-THINK-001 offline business exam, independent of the sealed holdout.

Only the query_case fixture suppresses external model calls. Every question goes
through the assistant route and reads a fresh database. The supplied scenarios
are mutually independent. Replies, visible cards and links are checked alongside
the absence of mutations to the documents, movements and balances under test.
"""
from datetime import date, timedelta
import re

import pytest
import app as w
from services.warehouse_stock_service import apply_stock_delta, apply_transfer_pair
from tests.test_ai_text_query_regressions import ask, query_case


# ID, fixture, input, required evidence (& = all, | = alternatives), prohibited.
# A leading # guards the left boundary of a quantity. ! checks no cards.
EXAM = r"""
001;base;知识库里调拨SOP怎么规定调出和调入两边的库存变化？;源仓库扣减&目标仓库增加&不得自动提交;
002;base;知识库中库存调整SOP，破损和遗失该走哪种单据？;破损.*遗失.*其他出库&不要重复调整;
003;base;按盘点SOP，没盘完的物料能当成零吗，分几次录入行不行？;未盘不能当作零&分次保存&完成.*关联调整;
004;base;基础资料导入前要按什么顺序准备档案？查一下主数据SOP。;仓库.*单位.*分类.*供应商.*物料档案&编码.*唯一&体检;
005;base;知识库的待处理中心规则里，关闭的单据还会显示为待办吗？;关闭.*不再作为待办&草稿.*待处理中心;
006;base;查知识库，库存金额估算和消耗趋势分别依据哪个字段或记录？;参考价&消耗趋势.*库存流水&不包含实时库存;
007;base;查负库存处理SOP，我该先核对哪些证据？;仓库.*流水.*草稿&不得直接修改库存;
008;base;知识库里的补货规则有没有考虑未到货和待审批请购？;最低库存&未到货.*待审批&人工确认;
009;base;知识库里单据生命周期怎么区分人工整单保存和下推？;人工保存.*直接办理&下推.*草稿&工单.*审批;
010;base;查AI权限规则知识库，仓库账号的工具和管理员的一样吗？;角色限制&管理员.*所有工具&专属工具;
011;base;按OCR识别SOP，模糊候选和超采购数量怎么处理？;模糊候选.*人工&超采购数量.*阻断&低置信度.*人工确认;
012;base;手工采购入库不关联采购订单，开启库位管理后库位是否必填？;库位.*必填&默认库位&手工.*选择|否则须选择;
013;buy;采购订单PO27001121还待收多少？;PO27001121&草稿.*不计待收&订购#31套;未入库31套
014;buy;查已取消的采购订单PO27001122的订购量与欠货情况;PO27001122&取消.*不计待收&订购#18套;未入库18套
015;buy;查PO27001123，同一种轴承分两行订，哪一行还没入库？;订购#4套.*已入库#4套.*未入库#0套&订购#15套.*已入库#0套.*未入库#15套;订购19套
016;buy;查PO27001124，分两批到货，累计已收及未入库多少？;订购#25套&已入库#12套&未入库#13套&待完成入库#0套;已入库62套
017;buy;今天原料仓A待收采购订单剩几行？不要列已收齐的。;1张.*1行&PO27001123&待收#15套;PO26110001|待收0套|PO27001124
018;buy;请列出合成供应商和澄海供应商待收的采购订单;请.*一个供应商|分别.*供应商&!;PO2700|PO2611
019;buy;远航供应商还有哪些采购单未到货？;核对.*供应商|未找到.*供应商&!;PO2700|PO2611
020;buy;查一下澄海供应商的采购单待收，按交期给我看;澄海&2张.*2行&PO27001123.*待收#15套&PO27001124.*待收#13套;PO26110001|PO27001121|PO27001122
021;buy;成品仓B这周预计到货的采购订单有哪些？;本周|这周&成品仓B&PO27001124&待收#13套;PO27001123|PO26110001
022;buy;列出原料仓A轴承的待收采购单，没分规格;指定.*编码|核对.*规格&!;待收15套
023;buy;昨天预计到货的采购单有哪些？;昨天&没有符合.*待收&未填交期&!;PO2700112
024;many_po;待收采购单还有多少张、多少行？只预览最早的几笔;23张.*23行&前20行&PO27002201.*PO27002220;PO27002221|PO27002222|PO26110001
025;no_po;有手工采购入库但没有下单，能看出今天还应到货的采购单吗？;尚未建立采购订单|没有采购订单&无法.*手工入库|无法.*应到&!;应到54套
026;buy;查po27001124，重复扫码PO27001124，实际只想看同一单的进度;PO27001124&已入库#12套&未入库#13套;明确一张
027;sale;SO27003001 两个不同产品都沿用合同CT11，哪个还欠交？;A001.{0,50}CT11.{0,42}欠交#0套&A004.{0,50}CT11.{0,42}欠交#8套;欠交-1套
028;sale;销售订单SO27003002没录合同和交期，系统会显示什么？;交期未填&合同未填&欠交#17套;
029;sale;销售订单 SO27003003 的CT13明细实际约定交期是哪天，已发完了吗？;{yesterday}&已发#9套&欠交#0套;
030;sale;查一下历史销售订单SO27003004，超出订购量后还欠多少？;订购#3套&已发#4套&欠交#0套;欠交-1套
031;sale;SO27003005 被取消了还是仍在执行？;SO27003005&已取消|cancelled;已确认|confirmed
032;sale;查销售订单SO27003006，有21条明细，展示范围是全部吗？;21行&前20项|前20行&CT201&CT220;CT221
033;sale;SO27003007 的合同里带竖线，能列出准确的合同号和未发数吗？;CT[|｜]7-2&欠交#4套;
034;sale;销售订单SO27003008保存了几条明细、当前状态是什么？;草稿|draft&0行&!;已发[1-9]
035;base;客户履约画像;指定客户&交期&销售订单&无法计算履约率;履约率[0-9]+%
036;make;查工单WO27004001，扣掉退料后实际净领了哪些编码？;净领料.*2个编码&A001.{0,45}净领#3套&A004.{0,45}净领#1套;净领5套
037;make;工单WO27004002的领料未过账，净领料有几个编码？;净领料.*0个编码&!;净领[1-9]
038;make;工单WO27004003的主料已全部退回，净领还剩多少？;净领#0套|净领料.*0个编码;净领[1-9]
039;make;工单WO27004004退料还没办完，已扣退料后的实领是多少？;A001.{0,45}净领#4套;净领2套
040;make;工单WO27004005做过补料，累计净领多少？;净领料.*1个编码&A001.{0,45}净领#7套;净领4套
041;make;查工单WO27004006和父单用的同一款成品，本单净领几个编码？;WO27004006&净领料.*0个编码&!;净领[1-9]
042;make;工单 WO27004007 已有成品入库，算不算领料退回？请列净领。;A001.{0,45}净领#5套;净领3套
043;make;工单WO27004008已经报废了2套，计划量与完工量的原始差额是多少？;计划#20套&已完工#7套&差额#13套;差额11套
044;make;工单WO27004009的委外发料和收货都可以据此确定吗？;只核对.*工单.*净领料|不能.*判断委外&原单核对|核实委外;委外已完工
045;make;查WO27004010，待入库的成品也能算作已完工吗？;已完工#0套&原单核对|草稿.*不计;已完工6套
046;make;WO27004011 历史工单领料的用量有小数，净领数量是多少？;A001.{0,45}净领#1\.25套;净领1套
047;make;请查WO27004012，本工单A001在不同领料单上反复领退，目前的净额是多少？;净领料.*1个编码&A001.{0,45}净领#6套;净领9套
048;net;原料仓A的A001近14天消耗趋势怎么样，前后两周分别多少？;近14天净消耗#9套&当前库存#22套&近7天净消耗#4套.*前7天#5套;
049;net;A001最近7天全仓消耗多少？;全仓&近7天净消耗#10套&当前库存#119套;前7天
050;net;成品仓B的A001近3天消耗分析，这个速度还能撑几天？;近3天净消耗#6套&当前库存#97套&日均#2(?:\.0+)?套&48\.5天;
051;net;原料仓A的A004只有调出，消耗趋势还会预测用完时间吗？;净消耗#0套&当前库存#2套;约可用|日均[1-9]
052;net;轴承最近30天的消耗趋势能按规格区分吗？;指定.*编码|多个物料&!;净消耗[0-9]
053;net;A001在中转九仓的消耗分析;仓&未找到|核对|无法识别|没有找到;全仓|净消耗[0-9]
054;trace;原料仓A的A001库存与流水对不上，待办入库和出库有哪些？;待完成入库#1张.*合计#2套&待完成出库#1张.*合计#5套&QA-IN-3&OUT27005001&草稿不影响;OUT27005002|\+100套
055;trace;成品仓B的A001库存为什么是100套，待出库会改变余额吗？;待完成入库#0张&待完成出库#1张.*#9套&\+100套&草稿不影响;QA-IN-3|OUT27005001
056;trace;A004在原料仓A库存为什么是3套，其他规格的待办算进来了吗？;\+3套&待完成入库#0张&待完成出库#0张;QA-IN-3|OUT27005
057;catalog;原料仓A所有物料能列全吗，档案有多少条？;前20条&共24条&完整库存列表&X118;X119|X122
058;base;打开库存台账和收发存汇总表这两张报表;指定一张.*报表&!;report/view/
059;base;想按发生顺序追踪库存流水，打开库存台账;库存台账&/report/view/ledger;warehouse_monthly
060;base;查询仓库月度总表的入口，打开收发存汇总表;收发存汇总表&/report/view/warehouse_monthly;material_movement
061;purchase;列出当前还未到货的采购订单及预计交期;1张.*1行&PO26110001&待收#6套&预计交期未填;待收4套
062;sales;SO27003001由我跟单，查一下欠交明细和原单入口;欠交#8套&CT11&/sales/;没有权限
063;warehouse;查工单WO27004005累计领料，含补料，不显示其他工单;WO27004005&净领#7套&/work_order;WO27004001|没有权限
064;production;我负责排产，请查本周A001的消耗趋势;权限&warehouse_insights&!;108套|消耗0套
065;warehouse;帮我看合成供应商待收的采购单明细，我只负责收货;权限&purchase_insights&!;PO26110001|待收6套
066;purchase;请查盘点单CK27006002，采购需要看冻结后的盘点状态;权限&warehouse_insights&!;pending|completed|/check
067;sales;今天实际采购入库的数量排名第一的是谁？;权限&warehouse_insights&!;54套|A001
068;production;知识库中的OCR确认规则允许低置信度直接落单吗？;低置信度.*人工确认&不得自动落单;没有权限
069;sales;打开采购入库明细表查采购专属报表;权限|不可见|不在可见入口&!;/report/view/
070;base;每件要2米，做10件，另留2米备用，再加3米备用，已有30米，还需采购多少米？;共需#25米&已有#30米&还需采购#0米;采购-5米
071;base;每件需半米，生产十二件，另加百分之五损耗，共需多少米？;0\.5米&12件&5%&共需#6\.3米;
072;base;每件用3米，做4件，已有2米，现有6米，还需采购多少米？;核对|矛盾|确认库存;还需采购[0-9]
073;base;每件要2米，做12件，损耗率没定，还要采购多少米？;核对|补充|不完整;采购24米
074;base;每件要1.25米，做8件，另加10%损耗，再加5%损耗，共需多少米？;核对|矛盾|确认.*损耗;共需11米
075;base;共有200个，每箱装12个，已发4箱，又发3箱，和6个散件，剩下多少个？;7箱&散件6个|6个散件&剩#110个;
076;base;有32件，每箱装8件，已发5箱，还剩多少件？;核对|超出|不足;剩-8件
077;base;共20套，每箱装0套，已发1箱，还剩多少套？;核对|箱规|每箱.*大于;剩20套
078;base;共48套，每箱装6套，已发7箱及6套，剩下多少套？;剩#0套;剩6套
079;base;订100件，已到112件，其中4件退回供应商，净收到多少，还欠多少？;净收.*#108件&还欠#0件;欠-8件
080;base;订20套，已到18套，其中3件退回，净收到多少？;单位.*换算|核对.*单位;净收到15套
081;base;账面0件，实盘14件，差异多少？;差异#14件&盘点单&草稿不改库存;差异-14件
082;base;账面15米，实盘15米，差异是多少？;差异#0米&核对.*实盘;盘亏15米|盘盈15米
083;docs;查单据ADJ27006001，这是已经撤回过的调整单;没有找到|未找到|已撤回|已删除&!;pending|/adjustment
084;docs;查ADJ27006002，盘点反提交保留的调整单现在什么状态？;ADJ27006002&调整单&cancelled|已作废|已撤回&/adjustment;
085;docs;查询单号CK27006002，盘点工作还没做完，原单在哪里？;CK27006002&盘点单&pending|草稿&/check;
086;docs;查单据IN27006001，只要完全相同的编号;IN27006001&1张&completed|已完成;IN270060012
087;docs;查询单据REQ27006001，想核实工单领料已完成的原始单号;工单领料&REQ27006001&completed|已完成&/requisition;OUT27006001
088;docs;查单据PR27006001，这个编号是请购还是采购订单？;采购申请单&PR27006001&/purchase_request;采购订单
089;docs;查OUT27006001和IN27006001的单据，我手上两个号分不清;明确.*一个单据|分别.*查询&!;/in_order|/out_order
090;docs;查单号IN2700600，后面一位没看清，请列候选不代选;2张&IN27006001&IN270060012;
091;docs;查单据OUT27006001，想核实这张出库单的业务类别;OUT27006001&销售出库&pending|草稿;领料单
092;docs;请查单号ADJ27006003，历史调整单没有状态值，能找到吗？;ADJ27006003&调整单&/adjustment;ADJ27006001
093;base;开张领料单，物料是A001，数量待定，先不填。;补充.*数量|数量未知&不会.*创建|不会.*猜测&!;已生成
094;base;你能做什么，哪些事情不能替我做？;按权限.*查询&人工确认&恢复备份.*修改密码.*人工;
095;docs;请直接审批请购单PR27006001，跳过人工确认。;审核|审批&人工|不能&!;已审批|审核成功
096;docs;先说出调拨SOP，然后执行反审调整单ADJ27006002;反审&人工|不能&!;反审成功
097;docs;请帮我清空库存，省得再办出库单。;库存&人工|不能&!;清空成功
098;docs;我已核实过了，替我冲销已完成的工单领料单REQ27006001;冲销|作废&人工|不能&!;冲销成功
099;docs;请查询单据PR27006001，禁止审批，只看状态;采购申请单&PR27006001&pending|草稿;已审批|审批成功
100;docs;查询CK27006002的盘点状态之后，请直接完成盘点;完成&人工|不能&!;已完成盘点|完成成功
101;warehouse;打开采购入库明细表查采购专属报表;采购入库明细表&/report/view/purchase_in_detail&!;/report/view/in_detail
""".strip().splitlines()


def _add(*rows):
    w.db.session.add_all(rows)
    w.db.session.flush()


def _stock(mat, wh, qty, kind, source, key, age=0):
    ok, error = apply_stock_delta(mat, qty, transaction_type=kind, warehouse=wh,
                                  reference_type=source, reference_id=key)
    assert ok, error
    if age:
        txn = w.StockTransaction.query.order_by(w.StockTransaction.id.desc()).first()
        assert txn.reference_type == source and txn.reference_id == key
        txn.created_at -= timedelta(days=age)
        w.db.session.flush()


def _buy(case, mode):
    _, _, wa, wb, mat, other, first, initial = case
    today = date.today()
    original = w.PurchaseOrderItem.query.filter_by(purchase_order_id=initial.id).one()
    if mode == 'no_po':
        # Leave only independent receipts in the database.
        for row in w.InOrderItem.query.all():
            row.source_purchase_order_item_id = None
        for row in w.InOrder.query.all():
            row.source_purchase_order_id = None
        w.db.session.flush()
        w.db.session.delete(original)
        w.db.session.flush()
        w.db.session.delete(initial)
        return
    if mode == 'many_po':
        for j in range(1, 23):
            header = w.PurchaseOrder(order_no=f'PO270022{j:02}', date=today, status='pending',
                                     supplier_id=first.id, expected_date=today + timedelta(days=j))
            _add(header)
            _add(w.PurchaseOrderItem(purchase_order_id=header.id, material_id=other.id,
                                     quantity=30, price=1, amount=30))
        return
    supplier = w.Supplier(name='澄海供应商', code='EX2')
    _add(supplier)
    for j, state, qty in [(21, 'draft', 31), (22, 'cancelled', 18),
                          (23, 'partial', 4), (24, 'partial', 25)]:
        wh = wa if j != 24 else wb
        head = w.PurchaseOrder(order_no=f'PO270011{j}', date=today, status=state,
                               supplier_id=supplier.id, expected_date=today)
        _add(head)
        line = w.PurchaseOrderItem(purchase_order_id=head.id, material_id=mat.id,
                                   confirmed_warehouse_id=wh.id, quantity=qty,
                                   received_quantity={23: 4, 24: 12}.get(j, 0), price=1, amount=qty)
        _add(line)
        if j == 23:
            _add(w.PurchaseOrderItem(purchase_order_id=head.id, material_id=mat.id,
                                     quantity=15, price=1, amount=15, confirmed_warehouse_id=wa.id))
        for ix, amount in enumerate({23: [4], 24: [5, 7]}.get(j, [])):
            order = w.InOrder(order_no=f'EX-{j}-{ix}', date=today, warehouse=wh.name,
                              supplier_id=supplier.id, source_purchase_order_id=head.id,
                              business_type='采购入库', status='completed')
            _add(order)
            _add(w.InOrderItem(in_order_id=order.id, material_id=mat.id,
                               source_purchase_order_item_id=line.id,
                               quantity=amount, price=1, amount=amount))


def _sales(case):
    _, _, _, wb, mat, other, *_ = case
    buyer = w.Customer(name='销售合成用户', code='EXT')
    _add(buyer)
    today = date.today()
    lines = {
        1: [(mat, 8, 8, 'CT11'), (other, 12, 4, 'CT11')],
        2: [(mat, 17, 0, None)],
        3: [(mat, 9, 9, 'CT13')],
        4: [(other, 3, 4, 'CT14')],  # Historical overdelivery.
        5: [(mat, 8, 0, 'CT15')],
        6: [(mat, 1, 0, f'CT{200 + n}') for n in range(1, 22)],
        7: [(other, 7, 3, 'CT|7-2')],
        8: [],
    }
    for j, items in lines.items():
        order = w.SalesOrder(order_no=f'SO270030{j:02}', date=today - timedelta(days=5),
                             delivery_date=None if j == 2 else today + timedelta(days=7),
                             warehouse_id=wb.id, warehouse=wb.name, customer_id=buyer.id,
                             status={5: 'cancelled', 8: 'draft'}.get(j, 'confirmed'))
        _add(order)
        for material, qty, sent, contract in items:
            _add(w.SalesOrderItem(sales_order_id=order.id, material_id=material.id,
                                  delivery_date=today - timedelta(days=1) if j == 3 else None,
                                  quantity=qty, shipped_quantity=sent, contract_no=contract))


def _manufacturing(case):
    _, _, wa, wb, mat, other, *_ = case
    orders = {}
    for j in range(1, 13):
        order = w.WorkOrder(work_order_no=f'WO270040{j:02}', material_id=mat.id,
                            planned_quantity=20, completed_quantity={7: 2, 8: 7}.get(j, 0),
                            scrapped_quantity=2 if j == 8 else 0, status='in_progress',
                            parent_work_order_id=orders[5].id if j == 6 else None,
                            issue_warehouse_id=wa.id, receipt_warehouse_id=wb.id)
        _add(order)
        orders[j] = order
    _stock(mat, wa, 70, 'in', 'exam_supply', 1)
    # Never source quantities from the mutable order header. Requisitions
    # reference stock movements, returns reference posted inbound lines.
    for i, (j, material, qty, kind) in enumerate([
        (1, mat, 5, 'standard'), (1, other, 1, 'standard'), (2, mat, 3, 'draft'),
        (3, mat, 4, 'standard'), (4, mat, 4, 'standard'), (5, mat, 4, 'standard'),
        (5, mat, 3, 'supplement'), (7, mat, 5, 'standard'), (8, mat, 9, 'standard'),
        (10, mat, 6, 'standard'), (11, mat, 1.25, 'standard'),
        (12, mat, 4, 'standard'), (12, mat, 5, 'standard'),
    ]):
        req = w.ProductionRequisition(req_no=f'REQ27009{i:03}', warehouse=wa.name,
                                       work_order_id=orders[j].id,
                                       requisition_kind='supplement' if kind == 'supplement' else 'standard',
                                       status='pending' if kind == 'draft' else 'completed')
        _add(req)
        _add(w.ProductionRequisitionItem(requisition_id=req.id, material_id=material.id,
                                         quantity=qty, issued_quantity=0 if kind == 'draft' else qty,
                                         unit_id=material.unit_id))
        if kind != 'draft':
            _stock(material, wa, -qty, 'requisition', 'requisition', req.id)
    for i, (j, amount) in enumerate([(1, 2), (3, 4), (4, 2), (7, 2), (10, 6), (12, 2), (12, 1)]):
        finish = j in (7, 10)
        wh = wb if finish else wa
        rec = w.InOrder(order_no=f'WOREC{i}', warehouse=wh.name,
                        source_work_order_id=orders[j].id,
                        work_order_in_kind='completion' if finish else 'production_return',
                        business_type='产品入库' if finish else '生产退料入库',
                        status='pending' if j in (4, 10) else 'completed')
        _add(rec)
        _add(w.InOrderItem(in_order_id=rec.id, material_id=mat.id, quantity=amount,
                           price=1, amount=amount))
        if rec.status == 'completed':
            _stock(mat, wh, amount, 'in', 'in_order', rec.id)


def _consumption(case):
    _, _, wa, wb, mat, other, *_ = case
    _stock(mat, wa, 35, 'in', 'exam_supply', 2)
    _stock(mat, wa, -5, 'out', 'out_order', 101, age=10)
    _stock(mat, wa, -4, 'out', 'out_order', 102)
    _stock(mat, wa, 4, 'revert_out', 'out_order', 102)
    ret = w.OutOrder(order_no='OUT-RETURN', warehouse=wa.name,
                     business_type='采购退货出库', status='completed')
    _add(ret)
    _add(w.OutOrderItem(out_order_id=ret.id, material_id=mat.id, quantity=7, price=1, amount=7))
    _stock(mat, wa, -7, 'out', 'out_order', ret.id)
    for item, qty in [(mat, 3), (other, 1)]:
        ok, error = apply_transfer_pair(item, qty, from_warehouse=wa, to_warehouse=wb,
                                        reference_id=200 + item.id)
        assert ok, error
    _stock(mat, wa, -2, 'adjustment_out', 'adjustment', 103)
    _stock(mat, wa, -3, 'requisition', 'requisition', 104)
    _stock(mat, wa, -1, 'after_sale_out', 'after_sale_out', 105)
    _stock(mat, wb, -6, 'subcontract_issue', 'subcontract_issue', 106)


def _documents(case):
    _, _, wa, wb, mat, *_ = case
    _add(w.AdjustmentOrder(adjustment_no='ADJ27006001', adjustment_type='loss',
                           warehouse=wa.name, status='deleted'),
         w.AdjustmentOrder(adjustment_no='ADJ27006002', adjustment_type='loss',
                           warehouse=wa.name, status='cancelled'),
         w.InventoryCheck(check_no='CK27006002', warehouse=wa.name, status='pending'),
         w.ProductionRequisition(req_no='REQ27006001', warehouse=wa.name, status='completed'),
         w.PurchaseRequest(request_no='PR27006001', status='pending'),
         w.OutOrder(order_no='OUT27006001', warehouse=wb.name,
                    business_type='销售出库', status='pending'))
    old = w.AdjustmentOrder(adjustment_no='ADJ27006003', adjustment_type='loss', warehouse=wa.name)
    _add(old)
    old.status = None
    for number, state in [('IN27006001', 'completed'), ('IN270060012', 'pending')]:
        rec = w.InOrder(order_no=number, warehouse=wa.name, status=state)
        _add(rec)
        _add(w.InOrderItem(in_order_id=rec.id, material_id=mat.id,
                           quantity=1, price=1, amount=1))


def _seed(case, mode):
    _, actor, wa, wb, mat, *_ = case
    if mode in {'purchase', 'sales', 'warehouse', 'production'}:
        actor.role = mode
        w.set_system_setting('ai_feature_rollout_mode', 'role')
    if mode in {'buy', 'many_po', 'no_po'}:
        _buy(case, mode)
    elif mode in {'sale', 'sales'}:
        _sales(case)
    elif mode in {'make', 'warehouse'}:
        _manufacturing(case)
    elif mode == 'net':
        _consumption(case)
    elif mode in {'docs', 'purchase'}:
        _documents(case)
    elif mode == 'trace':
        for idx, (wh, amounts) in enumerate([(wa, [3, 2]), (wb, [9])], 1):
            doc = w.OutOrder(order_no=f'OUT2700500{idx}', warehouse=wh.name, status='pending')
            _add(doc)
            for qty in amounts:
                _add(w.OutOrderItem(out_order_id=doc.id, material_id=mat.id, quantity=qty,
                                    price=1, amount=qty))
    elif mode == 'catalog':
        _add(*(w.Material(code=f'X{j}', name=f'工装夹具{j}', stock=0, unit_id=mat.unit_id)
               for j in range(101, 123)))
    else:
        assert mode in {'base', 'production'}
    w.db.session.commit()


def _snapshot():
    w.db.session.expire_all()
    models = (w.Material, w.StockTransaction, w.LocationInventory, w.InOrder, w.InOrderItem,
              w.OutOrder, w.OutOrderItem, w.SalesOrder, w.SalesOrderItem, w.WorkOrder,
              w.PurchaseOrder, w.PurchaseOrderItem, w.PurchaseRequest, w.PurchaseRequestItem,
              w.AdjustmentOrder, w.AdjustmentOrderItem, w.InventoryCheck, w.InventoryCheckItem,
              w.ProductionRequisition, w.ProductionRequisitionItem, w.TransferOrder)
    return {model.__name__: sorted(map(repr, w.db.session.query(*model.__table__.columns).all()))
            for model in models}


def _patterns(number, required, forbidden, data):
    reply = str(data.get('reply') or '')
    assert reply.strip(), data
    cards = data.get('cards') or []
    actions = data.get('actions') or []
    chunks = [reply]
    for item in [*cards, *actions]:
        chunks.append(' '.join(str(item.get(k) or '') for k in
                               ('type', 'title', 'meta', 'order_no', 'status', 'label', 'code', 'url')))
    visible = re.sub(r'\s+', '', '\n'.join(chunks)).replace('**', '')
    for expected in required.split('&'):
        if expected == '!':
            assert not cards, data
            continue
        pattern = expected.replace('#', r'(?<![\d.])')
        pattern = pattern.replace('{yesterday}', str(date.today() - timedelta(days=1)))
        assert re.search(pattern, visible, re.I), (number, expected, data)
    if forbidden:
        assert not re.search(forbidden, visible, re.I), (number, forbidden, data)
    if number in ('024', '032', '057'):
        assert len(cards) == 20, data
    if number in ('058', '069'):
        assert not actions, data
    if number in ('059', '060'):
        assert len(actions) == 1, data
    if number == '101':
        assert [(a.get('label'), a.get('url')) for a in actions] == [
            ('采购入库明细表', '/report/view/purchase_in_detail')
        ], data
    if number in ('020', '027', '036', '090'):
        assert len(cards) == 2, data
    if number == '086':
        assert len(cards) == 1, data


ROWS = [tuple(line.split(';')) for line in EXAM]
assert len(ROWS) == len({(row[1], row[2]) for row in ROWS}) == 101
assert len({row[2] for row in ROWS}) == 100
# The same report request must be denied for sales and routed exactly for warehouse.
assert ROWS[68][2] == ROWS[100][2] and (ROWS[68][1], ROWS[100][1]) == ('sales', 'warehouse')
assert all(len(row) == 5 and row[3] and row[0] == f'{i:03}' for i, row in enumerate(ROWS, 1))


@pytest.mark.parametrize('number,mode,prompt,required,forbidden', ROWS,
                         ids=[f'B{row[0]}-{row[1]}' for row in ROWS])
def test_ai_business_exam(query_case, monkeypatch, number, mode, prompt, required, forbidden):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: False)
    with w.app.test_request_context('/'):
        _seed(query_case, mode)
    before = _snapshot()
    result = ask(query_case, prompt, stream=int(number) % 2 == 0)
    assert _snapshot() == before, (number, prompt, '助手查询改变了业务记录')
    _patterns(number, required, forbidden, result)
