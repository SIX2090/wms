# 2027-01 BUG 修复与待办记录

## （新发现）货拉拉每日同步（待现场验收）

### BUG-2027-01-01-001: 零点自动任务可在完成缺单比对前获得导出授权

- **复现与影响** 411dfc7c0 的自动任务可由本机接单端在领取后直接请求 authorize。即使尚无 compare 返回的缺单结果，只要请求带有格式合法的订单且库中缺单，服务就会允许导出并登记结果未知批次。正常扩展按顺序请求，尚无现场误导出的证据。
- **根因与修正** app/services/hll_relay.py 的 _authorize 原来只在已有比对结果时校验内容。自动任务现在必须先取得同一任务的缺单结果，否则返回 409。保留单号、完成状态、实付、企业、日期、既有任务与写入校验。不改库表。
- **同类排查** 网页和扩展经 app/routes/hll_enterprise.py 唯一 relay_step 入口。tools/shipment_browser/hll-export.js 在空列表、无已完成订单时直接结束，接单扩展先核对两轮再提交比对。人工同步保留原确认协议。对 app、tools、tests、scripts 的调用检索未见移动端、AI、导入、打印或报表另行派发自动任务。发货、签收及库存不变。
- **验证** tests/test_hll_relay.py 的 test_daily_export_requires_missing_compare 模拟元旦零点领取上年末任务，核对跳过比对时拒绝且无批次。受管组 hll-midnight-baseline 为 33 过 1 败，hll-midnight-checked 为 34 过。保留用例仅撤销服务端两行的 hll-midnight-rollback 再次出现相同失败。最终相邻回归见 hll-midnight-final。
- **生效确认** 待确认。使用服务器本地时间，须在 00:00 至 00:15 前保持专用接单页在线、会话有效。自动运行标记在派发前写入，未产生运单不代表没有设置写入。正式 CI、生产服务重启与首个真实午夜核对另行验收。

### BUG-2027-01-01-002: 手机出入库明细把同物料不同数量的合同行合并

- **复现与根因** 在 675c798b4 上，同一采购入库单或领料单的同一物料分属两个工程，数量分别为 3 和 6。手机接口只按来源单和物料汇总合同，把歧义提示写进合同编号，且卡片显示了不需要的操作人。
- **修正** 手机明细沿用原单的 line_terms 成对读合同和工程。按来源单、物料和实际过账数量跨页核对，领料使用相反符号。只取最近一次反提交以后的匹配行。同数量不同工程、数量更正无法还原或找不到对应行时留空，不按顺序猜测，不写提示语。原生明细卡移除操作人，保留库位开关。无库表、库存、业务日期或权限变更。
- **同类排查** 采购入库和领料单详情页共用 line_terms，移动报表接口为 ledger_contract_terms 的唯一调用点。生产领料仍按生产任务和工程版本取数。库存台账、打印和导出不使用本次移动展示函数，未修改。首页和语音入口共用 InOutDetailItemRow。
- **回归** tests/test_mobile_in_out_detail_api.py 覆盖跨页、行序不同、同量冲突、删除、更正与反提交。tests/test_android_field_stocktake_20261203.py 和 NativeRecordReadableTest.kt 验证操作人隐藏且保留合同、工程和库位。隔离基线 42 项通过。保留测试回退实现后 4 项均复现。恢复修复后 iod-line-159-final-b 通过 61 项，安卓页面静态检查通过 27 项，提交前规则扫描 0 违规。
- **生效确认** 待确认。首轮 CI 查出台账状态漏登记，已按待确认状态补入拆分后的逐条校验，历史分布断言保持不变。生产需重启 WMS 服务生效，手机需安装 3.11.4（160）或更新版本。真机核查采购入库及领料的合同、工程和数量。

### BUG-2027-01-01-003: 扫码建档允许条码和修改后的型号冲突，重扫同码可能无响应

- **复现与根因** bd04cdf42 的三菱 3P 80A 候选，保持原始型号并只改规格为 3P 50A，隔离接口仍返回 200。扫码弹窗消费回调后页面再次按时间丢弃结果，网页候选绑定缺少核对标志，相册多码取首项。
- **修正** 保存与绑定核实品牌、订货号和型号，拒绝关键参数冲突。两端改型号重新查重，候选需核对，多码选择，按本次扫描更新最终记录，照片失败仅补传。主动重扫开启新会话，连扫自动返回时等待同码离开。
- **同类排查** 覆盖扫码查询、新建、现有档案绑定、批量关联及共用品牌规则。入出库、盘点沿用原扫码默认参数。没有迁移、历史数据变更或自动入库。
- **回归** tests/test_multibrand_barcode_enrollment.py 覆盖型号、极数、电流、品牌、候选复核、历史简称与同产品不同序列号。ScanEnrollmentTest 覆盖手机补录、候选、重复、记录、新建和无法识别。
- **生效确认** 待确认。生产需重启 WMS 服务生效，Android 需更新客户端。上线前用仓库实物复测小码、连扫和相册多码。

### BUG-2027-01-01-004: 领料切仓后仍显示旧齐套结论，延迟响应可覆盖当前结果

- **复现与根因** 基线 b73526cdb，仓管，BOM-AUDIT 每套用 2 个。甲仓有 8 个，乙仓有 2 个。甲仓 3 套试算后切到乙仓仍显示齐套，甲仓慢响应也能覆盖乙仓缺 4 个的结果。原页面只在重开时清理，异步回填未核对请求顺序。另从工单领料的批量操作进入时，弹窗位于 extra_js，单据切页只移入正文和控制脚本，按钮找不到弹窗。只移动弹窗后，首次点击试算仍未发请求，原控制器只监听整页 DOMContentLoaded，切页不会重发此事件。
- **工单领料与 BOM 管理** requisition.html 将选料窗移回有权限的正文，requisition-bom.js 接入 WmsSheet.events，整页加载沿用原监听。requisition-bom.js 和 bom.html 在仓库、套数、BOM 或弹窗状态变化时清空结果并使待处理请求失效，旧成功、旧报错及结束回调均不能干扰新试算。空套数不按 1 套处理。BOM 管理的物料反查同步清理并校验请求顺序。
- **委外发料与库存查询** subcontract_issue.html 切单、切仓或关窗时废弃旧带料请求，保留已编辑明细。stock_query.html 采用整页筛选，切仓待查询时隐藏上次明细、翻页及打印导出，恢复原仓时恢复同一份结果。不改试算算法、库存、权限、过账或历史数据。
- **同类排查** 按 kitting、where_used、bom_issue_plan 及仓库字段追查。生产工单 work_order_add.html 的单套预览、工程用料 project-bom-operations.js、采购算料 mrp_workbench.html 的候选页、委外详情 subcontract-bom-issue.js 已使用请求序号。采购切仓同时清掉跨页勾选。移动领料和 Android 库存列表另有请求隔离。未发现 AI、脚本、打印、导入导出直接复用本次页面试算控制器。检查 51 个含 sheet_token 的模板，未找到其他同样在 extra_js 输出弹窗实体的入口。44 个外链控制器中另有 2 个产品入库脚本使用原生 DOMContentLoaded，均已有 WmsSheet 分支。
- **回归** tests/test_bom_preview_freshness.py 和 tests/bom_preview_freshness.cjs 覆盖 10 项，包括动态入口的弹窗、试算及防重复提交、切回原仓、关窗重开、请求乱序、反查、委外手填保护和库存查询切仓。kit8754-repro 在原实现上 前 9 项均因业务断言失败，首次修复和回退分别通过 92 项、复现 9 项。新增切页场景在只移动弹窗时失败（9 通过、1 失败），接入切页事件后 kit8754-sheet-green 通过 28 项。仓管离线浏览器从批量操作打开，甲仓 1 套仅发起一次生成请求，隔离内存库中草稿数量 2，库存和流水不变，乙仓 3 套需 6、可用 2、缺 4。委外切单保留手填 7，库存切仓隐藏旧结果再筛选为 2，采购跨仓不保留已选工单，生产工单清空产品后慢响应未回填。
- **生效确认** 待确认。生产需重启 WMS 服务生效。现场复核工单领料、BOM 管理、委外发料和库存查询切仓。

### BUG-2027-01-01-005: 货拉拉企业版历史订单自动同步 12 项审计整改与登录免刷新恢复（HLL-01 至 HLL-12、P0-01 至 P0-07）

- **复现与影响** 针对货拉拉企业版历史订单同步开展专项审计与真实官网核验，发现 12 项缺陷（零点登录失效消耗当日、超 00:14 晚连不补偿、跨夜及超 7 天未入库在途单漏同步、默认空列表拒查历史日期、结果未知批次缺全集核销与人工核对解除、单笔业务差异阻断整批正常新单、明确校验拒收仍残留结果未知、compare 漏查状态与用车日期变化、登录失效仍显绿色已连接、临时官网标签未回收累积、导出记录分页核验及下载前后只查当前页）及登录后需人工刷新才继续同步（`portal.js` `started` 未复位、`hashchange` 监听残留、带 query 官方订单页被全等拒接、登录后停首页未回订单页）。
- **根因与修正** 新增 `app/services/hll_auto_schedule.py`（持久化在 `system_setting`，零新表列）并更新 `app/services/hll_relay.py`、`app/routes/hll_enterprise.py`、`app/static/js/pages/hll-relay.js`、`app/templates/hll_history.html`、`tools/shipment_browser/hll-export.js` 及扩展 `1.2.3`（`portal.js`、`worker.js`、`open-excel.js`、`wms.js`、`manifest.json`）：① 区分触发/执行/成功/等待登录/失败待重试/待核对，取消 00:14 窗口限制并支持 7 天滚动回查、分段绕过锁定日期与最长 60 天超期在途单追踪，提供 `WMS_HLL_AUTO_SYNC=0` 隔离开关；② 结果未知批次自动核销强制核对企业、日期、原始订单号全集与逐单实付金额，保留管理员填原因核对解除入口（含在途保护与已删批次保护）；③ 最终入库前逐单核验官网订单集合、状态、用车时间与精确到分实付，事务异常先完整回滚再独立记「同步失败」；④ `hll-export.js` 全分页读取导出记录并在下载前后全量核对，严禁以 `document.body.innerText` 核验企业身份；⑤ `portal.js` `cleanup()` 复位 `started` 并移除 `hashchange` 监听，4 处统一放行带 query 官方订单页、登录后停首页同源自动跳回订单页、`worker.js` 增设 `tabs.onUpdated` 及时探测并在终态回收本扩展临时标签，下载失败不重试一次性链接且不泄露 URL。保留并兼容既有运单导出与同步批次删除功能，不涉及发货、签收与库存写入。
- **同类排查** 全仓库检索 `hll_relay`、`HllImport`、`hll_history`、`verifyDownload` 确认所有集中接单、自动调度、人工核对与下载链路均经上述模块与共享 `hll-export.js` 统一处理；移动端、AI、打印及库存模块无同类写入入口。
- **验证** `tests/test_hll_audit_fixes.py`、`tests/test_hll_login_recovery.py`、`tests/test_hll_tab_ownership.py`、`tests/test_hll_pager_race.py`、`tests/test_hll_relay_failures.py`、`tests/test_hll_relay_recovery.py` 及 12 个相邻模块在受管 LPAC 隔离环境全量通过，完成分层 R8 回退验证、真实 Edge 159 30 轮资源压测及真实货拉拉官网全流程自动化验收（2026-12-31 唯一 1 次导出与下载、实付 70.61 元逐字段入库、多用户共享、重复同步防重、无单日 0 导出与 00:00 自动调度）。
- **生效确认** 待确认。生产需重启 WMS 服务并将服务器专用接单扩展更新至 1.2.3（经 `start-relay.ps1` 直连 `--no-proxy-server` 启动），以目标提交三工作流 CI 全绿及生产切换核验为准；零表结构变更，可随时切回原发布目录与 1.2.2 扩展回退。

## （新发现）AI 助手业务准确性与草稿安全专项（待验收）

### BUG-2027-01-01-890: 只读助手遗失实体、时间、状态或授权范围，误用预览数量

- **关联** AI-C01-FIX-ABILITY-20270101。以 b73526cdb 为开发基线。固定分类、无模型、超时和真实业务服务分别验证，合成账号和多仓隔离数据。
- **复现与根因** 仓库与品名被同时解析，未知条件被当作无条件，历史末轮替换不完整。单品金额套用整仓合计，流水退化成结存，未完成被视作执行，待办及画像先限条后计数，单据类别和编号被模糊匹配替代。影响历史 S、C、B、R、P、I、T、H、G 组。
- **修正与同类排查** 普通和流式入口共用 read_queries、read_scope、stock_context、business_reads。沿 intent_dispatch 追到 material_intent、inventory_answers、inventory_replies、inventory_intents、order_lookup、supplier_followup、supplier_profile、admin_answers。复用采购执行、按期供需、齐套试算和分仓库存服务。补充 text_models 的纠正及只读限制、question 超时入口、policies 状态和动作区分、help_intents 导航。业务表、过账、导入、打印、客户端协议和实际报表授权均不变。
- **回归** tests/test_ai_ability_contract.py、test_ai_business_exam.py、test_ai_business_edges.py、test_ai_scope_upgrade.py、test_ai_flow_periods.py、test_ai_intent_exam.py。隔离回退 astra-up-undo 中历史问答及相关组复现，复验情况见专项报告。自编 B069 原假设与仓管报表权限冲突，保留失败记录，用销售拒绝和仓管正确入口双向复核。
- **独立复核** 首次留出卷 83/100，原始基线 84/100，6 项改善、7 项新失败、10 项两次失败。两项疑似评分器合并规格和数量，保留原判。补查换仓时丢失需求、料号末位与数量连写、物料定语未命中、整仓估价、低库存计数、分类计量单位、预警卡片和流程咨询。检查 reply_cards、analysis/usage_help、analysis/material_intent、analysis/inventory_answers、intent_dispatch，共用预警阈值和分仓数量。见 tests/test_ai_read_integrity.py。首次成绩和后续复测分列。
- **第二套独立复核** 在 b4151c5f2 上首次 71/100，原判不变。按两个问答入口追查 read_queries、stock_context、read_scope、business_reads、document_delete 和 policies。改善换量换仓和同单位沿用、未知日期及实收与计划的澄清、按单号列明细、同类领料、供应商按单位汇总、整仓计价、订单日期、对账报表简称权限和带仓库的删单拒绝。入库反提交咨询与识单操作分离。未改仓库选择器、正式报表权限、过账、单据、库存服务、导入导出和打印。原卷 99 题完成业务快照检查，一题接口 503 未完成比对。两题历史单据无配套流水，不作实际漏账结论。
- **回归与回退** tests/test_ai_scope_followup.py 与 test_ai_delete_scope、test_ai_report_center_1222。astra-up-unseen-red 新增 18 项有 15 项失败，含金额夹具未明确开关。astra-up-unseen-green 原卷复测 100/100，新增变体仍有价格开关和提示措辞两项失败。补测开关双向和明确日期提示。最终隔离结果、回退及完整 CI 按专项验收报告查证，首次卷和复测分列。
- **生效确认** 待确认。实际模型分类、现场权限设置和设备未核验，未部署。

### BUG-2027-01-01-891: 文本识单丢行、盘盈方向错误、来源偏移及越权其他入库

- **关联** AI-R08-F02-FIX-ABILITY-20270101。D01–D15、V01–V07。原始方向、行单位、低置信和来源未贯穿确认页，长消息用截断摘要查重，最终类型未重查能力。
- **修正与同类排查** app/ai/documents 从 assistant_inputs、purchase_context、message_extraction、pasted_table 到 matching、recognition_jobs、review_evidence、确认载荷及落稿服务。核对 ai_document_jobs 重试、ai_document_confirmation、ai_document_confirm 与 ai_document_job_detail 模板、普通和流式入口、识别后人工重开。按原文摘要值去重，锁内复核实际草稿类型权限，阻断不完整选择。无历史原文时不重建尾文。人工单据和库存服务不变。
- **回归** tests/test_ai_document_upgrade.py 67 项、test_pc_desktop_audit_fixes_20261126.py 的原确认门禁一项和临时页面探针六项在 astra-up-scope2 通过。原仓管夹具启用真实角色配置，保留原断言，另测开关关闭。Edge 离线检查两种宽度各八个视图。astra-up-undo 单据组 53/67 复现失败。真实图像、微信截图、手机和现场办理待验。
- **生效确认** 待确认。生产需重启 WMS 服务生效。未部署、未重启。

### BUG-2027-01-01-892: 题面用量、损耗、备用、包装与已收退回量计算漏条件

- **关联** AI-C01-FIX-QUANTITY-20270101。原先局部捕获数字，后续条件可能被忽略，中文数量未进入需求计算。
- **修正与同类排查** app/ai/quantity_reasoning.py 逐项解析可核对的题面，使用十进制计算，冲突或不支持的条件需澄清。read_queries 与 stock_context 共用数量处理，识单仍保留原文，实际库存和采购用业务服务。检查语音转写后入口、JSON/SSE 和同类领料数量，不改正式单据精度。
- **回归** tests/test_ai_quantity_reasoning.py、test_ai_math_exam.py、test_ai_scope_upgrade.py、历史 M01–M07。隔离回退 astra-up-undo 的 M02 等复现漏项。实测结果及限制见专项报告。
- **独立复核** 首次出现四项原可计算的完整算式被退回。核对题面中次序、口语前缀、并列提问与差异处理问句，扩展同一逐项解析器，保留冲突数量、重复用量和未知条件的拒算测试。见 tests/test_ai_read_integrity.py。
- **第二套独立复核** 两批到货再退回的题面原先被拆到库存问答。quantity_reasoning 在同一解析入口按同单位两批合计减退回求净收，再核对待收。数量冲突、单位不一致或退回超出收到数量要求澄清。test_ai_scope_followup.py 覆盖两批实收、不同单位和超量退回，实际采购执行仍按原业务服务。
- **生效确认** 待确认。未部署，现场语音转写未验证。

## （新发现）扫码建档（待现场验收）

### BUG-2027-01-02-018: 宝胜电线合格证卷码未识别品牌

- **复现与根因** 原品牌表缺少宝胜，合格证二维码进入未知网址分支。相同规格的两卷电线有不同的查询链接，链接本身没有完整规格。
- **修正** 仅识别已核对的宝胜卷码格式，提示拍合格证或补充规格。登记单芯电线时按品牌、完整型号、额定电压、导体截面和线色查重。优先推荐已有专属分类或电线分类及米制单位。卷码不作订货号或商品码，不请求外部网址。
- **同类排查** 兼容历史名称和规格栏写法，关键参数不全的疑似旧档须先核对。规格不同的档案分开，库存、单据和历史资料不作批量修改。手机网页与原生客户端复用扫码接口，标签识别仍需原有权限和人工确认。
- **回归** tests/test_multibrand_barcode_enrollment.py 覆盖同规格不同卷、名称和型号变体、历史短规格、颜色与电压冲突、停用物料、重复提交、卷码绑定拒绝和零库存。
- **生效确认** 待确认。厂家查询页本次返回 HTTP 405，不能据此自动回填产品。上线后需在手机上核验实物扫码和标签识别。

### BUG-2027-01-02-019: 小图跳过增强，三菱断路器和施耐德指示灯外箱缺少条码映射

- **复现与根因** 2027.01.18 的相册只对长边至少 720 像素的图片放大。669×612 的三菱包装经离线解码器放大两倍可读，568×560 的施耐德 ITF-14 原图可读。三菱目录有 NF125-SXV 3P 16A 型号但没有对应 G/C，施耐德目录未收录此外箱码。隔离重放原服务返回 unknown。
- **扫码建档** Android 小图增加整图放大及局部识码，建档相机优先请求 1920×1080，其他出入库扫码不变。相册保留多码选择。手机和网页共用服务端查重。
- **候选核对** 仅按完整 G/C V1SX32F 或校验通过的 13606480989121 提供单样本候选，优先使用已有绑定、目录和授权查询。原厂序列号不参与匹配，十只装只表示包装数量，核对建档后不自动绑定。
- **回归** test_multibrand_barcode_enrollment.py 覆盖两种包装、规格冲突、历史档案、人工确认和零库存。ScanEnrollmentTest 覆盖小图放大与大图分区。
- **生效确认** 待确认。离线解码不代表 Android 真机识别效果，需现场用两款包装复核相机及相册。

### BUG-2027-01-02-020: 扫码建档错误依赖仓库选择

- **复现与根因** Android 和手机网页没有可选仓库时无法开始扫码，查询、保存也强制要求传仓库。物料唯一性由品牌和产品标识决定。
- **修正** 两端只请求物料基础资料，直接扫码、查重、保存、绑定和解绑，不选择仓库，不显示库存。查重服务只返回物料档案及启停状态。旧客户端显式请求仓库时由接口兼容原库存显示和参数校验。
- **回归** test_material_enrollment_without_warehouse 覆盖无启用仓库、重复保存、停用档案和绑定解绑，保留旧客户端回归。两种实物候选也按无仓库流程验证。出入库扫码未改。
- **生效确认** 待确认。需先上线兼容服务端，再更新 Android 和手机网页。

### BUG-2027-01-02-021: 三菱批号型二维码与施耐德琥珀色指示灯外箱未命中

- **复现与根因** 三菱 4 型二维码把 L/N 批号置于第二段，旧解析器仅识别 3 型数字序列号，导致整串退回普通条码。施耐德整箱码可解码，但目录缺少相应记录。
- **修正** 区分三菱两种动态字段，只用完整 G/C 查档和绑定。NFC 系列须核对极数和电流。按实物原厂标签补充 CC2H33F 与 13606480989138 两条待核对候选，保留绑定及正式目录优先级。未确认不绑定，不按数字顺序推算其他产品。
- **回归** test_mitsubishi_lot_qr_and_amber_carton 覆盖不同批次、格式异常、相邻规格、无仓库查档和人工确认绑定。test_package_candidate_requires_review_and_separate_binding 覆盖防重和零库存。
- **生效确认** 待确认。需用三菱 NFC60-HMXA 3P 20A 及施耐德 XA2EVM5LC 十只装复核已有档案。

### BUG-2027-01-02-022: Android 扫码入口等待建档选项

- **复现与根因** 进入页面时基础资料请求占用扫码操作状态，下载完成前相机、相册和扫码枪都不可用。新客户端还会收到仅管理端使用的品牌规则。
- **修正** 选项与查档独立加载。未取得权限时仅开放扫码查询，失败可重连。资料晚到时补齐推荐分类和单位，不重置已查到的物料。精简物料专用选项，保留老客户端接口。
- **回归** readerCanFindExistingMaterialWhileOptionsAreStillLoading 阻塞选项响应，在权限返回前扫码查档，核对权限返回后才允许绑定。test_material_enrollment_without_warehouse 校验新旧接口。
- **生效确认** 待确认。需在手机弱网下复核首屏和连续扫码。

## （已修复）全系统单据多标签打开机制专项整改

### BUG-2027-01-02-023: 全系统单据多标签打开受旧菜单复用、查找原位覆盖、空白单草稿串用与跨日期隐蔽筛选阻断

- **复现与根因**
  1. `app/static/js/app.js` 中 `WmsTabs.open` 在 `intent === 'menu'` 时走 `menuTab` / `WmsWorkspace.keepsMenu`，且 `findTab` 对空白单按 `tab.url === normalized` 合并，导致重复点击业务菜单无反应、同类型无法多开空白单、打开已完成历史单后再点菜单无法新开空白单；
  2. `app/static/js/document-browse.js` 的 `open()` 在「查找单据」选单时走 `'replace'` 原位覆盖当前标签，且工具栏「新增」在空白单上隐藏或清空原单；
  3. `app/static/js/document-browse.js` 与 `app/static/js/app.js` 的 `showDocumentSearchModal` 隐蔽继承原列表日期等筛选条件且无范围展示与扩大范围入口，导致从按日筛选列表进单后误以为跨日期单据不存在；
  4. `app/static/js/document-draft-autosave.js` 的 `pageScope()` 仅按顶层 `sessionStorage` 隔离，同窗口多张同类型空白单共用本地自动保存草稿键，且 `persistTabs`/`restore` 未保存空白单独立 `tabId` 与序号导致 F5 刷新合并串单；
  5. `app/static/js/document-toolbar.js` 在选取全局新增按钮后未隐藏标题行备用 `[data-doc-create]`，`app/static/js/document-workspace.js` 的 `navigate` 拦截器在旧表单空白单保存跳转时可能误开第二个标签。
- **公共层统一修正**
  1. `app/static/js/app.js`、`app/static/js/document-workspace.js`：移除桌面端 `menuTab` 复用与 `mousedown` 阻断；已保存单据严格按 `业务模块:真实单据ID`（含 `wmsTurningTo`）去重激活，不同模块同 ID 独立；空白新单每张分配独立 `wmsTabId`（不拼 URL）与分组序号（如 `新增领料单①`、`新增领料单②`），保存成功后自动转为真实单据身份；`persistTabs`/`restore` 按 `owner` 隔离账号并完整恢复多张空白单 `tabId`/序号与精确激活项；保留 15 标签上限与未保存关闭确认保护，后台慢加载不抢占前台焦点。
  2. `app/static/js/document-draft-autosave.js`、`app/static/js/pages/in-order-draft.js`：将 `frameElement.dataset.wmsTabId` 纳入 `pageScope` 动态草稿作用域，并提供 `syncTabId()` 同步迁移能力（先写新键、写入成功后再删旧键，配额满写入失败时保留旧键防丢）；当历史单翻回空白单或「保存并新增」在 `DOMContentLoaded` 之后由 `syncDocument` 轮换 `wmsTabId` 时，即时撤除旧身份残留提示或无损迁移抢先录入至新身份，确保刷新后 100% 恢复不丢草稿。
  3. `app/static/js/document-browse.js`、`app/static/js/app.js`、`app/static/js/document-toolbar.js`：桌面端「查找单据」选单走 `WmsWorkspace.openLinked` 独立标签打开（已打开则激活不覆盖原单），上下翻单命中已独立打开标签直接激活不误覆盖；查找弹窗新增 `#cbDocumentSearchScope` 明确展示当前查找范围并提供一键「扩大查询范围（清除列表筛选）」/「恢复原列表范围」（严格保留 `nav_scope=1` + 当前业务类型 + 仓库约束 + 角色权限）；空白单与已保存单工具栏唯一「新增」均支持独立新开空白单且不清空原单。
  4. 同步更新 `docs/agent/DOCUMENT_PAGE.md`、`docs/DOCUMENT_WORKSPACE.md`、`docs/agent/BUSINESS.md` 废止冲突旧规则，更新历史冲突测试 `tests/frontend_tabs_restore_capacity.cjs`、`tests/menu_reentry.cjs`。
- **全系统同类点排查与证据**
  - 公共层与 23 个开单菜单（采购申请/采购订单/采购入库/采购退货/销售报价/销售订单/销售出库/销售退货/发货信息/普通领料/工单领料/生产工单/产品入库/其他入库/其他出库/售后出库/库存调拨/库存调整/库存盘点/期初库存/BOM/委外订单/委外发料/委外收货）｜已修（公共层统一生效）｜`app/static/js/app.js`、`document-workspace.js`、`document-browse.js`、`document-toolbar.js`、`document-draft-autosave.js`、`pages/in-order-draft.js`｜隔离 Chrome 全量 23 菜单双开实测通过。
  - 26 个单据列表及单号链接、工程用料总表、MRP、上下游联查、报表/台账/首页/审批/AI 助手入口｜已修（公共层统一生效）｜隔离 Chrome 全量 26 列表与单号去重实测通过。
  - 后端单据导航权限与库存过账｜排除无需改业务写路径｜`app/routes/document_navigation.py` 已内置 `_visible`/`_business_filter`/仓库边界校验；`test_multi_tab_documents.py` 验证扩大范围不突破仓库、业务类型和角色权限；库存/账务/历史数据不受影响。
  - 手机网页与 Android 独立导航｜排除保持原行为｜隔离 Chrome 手机视口 390×844 验证正常。
- **回归与验证**
  - 新增 `tests/frontend_multi_tab_documents.cjs`、`tests/test_multi_tab_documents.py`，完成 R8 隔离回退验证（回退后 5 项业务断言精确失败，恢复后 6/6 全通过）；
  - 通过 `tests/frontend_tabs_restore_capacity.cjs`、`tests/frontend_document_draft_autosave.cjs`、`tests/frontend_continuous_browse.cjs`、`tests/frontend_document_search_runtime.cjs`（55/55）、`scripts/lint_wms_rules.py`（0 违规）、`scripts/lint_no_raw_post_fetch.py`；
  - 完成 Windows LPAC 隔离沙箱回归与全系统 Chrome 真实浏览器验收（6 类角色、10 张历史单、3 张未保存新单、双单真实保存 R2 核账一致、跨日期查找扩大范围、15 标签上限、F5 刷新、账号切换隔离、手机视口）。
- **生效确认** 待确认。生产需重启或更新至已验收发布版本后现场核验（当前仅改 JS 与文档，未修改生产数据库或重启生产服务）。
