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

## （新发现）AI 助手业务准确性与草稿安全专项（待验收）

### BUG-2027-01-01-890: 只读助手遗失实体、时间、状态或授权范围，误用预览数量

- **关联** AI-C01-FIX-ABILITY-20270101。以 b73526cdb 为开发基线。固定分类、无模型、超时和真实业务服务分别验证，合成账号和多仓隔离数据。
- **复现与根因** 仓库与品名被同时解析，未知条件被当作无条件，历史末轮替换不完整。单品金额套用整仓合计，流水退化成结存，未完成被视作执行，待办及画像先限条后计数，单据类别和编号被模糊匹配替代。影响历史 S、C、B、R、P、I、T、H、G 组。
- **修正与同类排查** 普通和流式入口共用 read_queries、read_scope、stock_context、business_reads。沿 intent_dispatch 追到 material_intent、inventory_answers、inventory_replies、inventory_intents、order_lookup、supplier_followup、supplier_profile、admin_answers。复用采购执行、按期供需、齐套试算和分仓库存服务。补充 text_models 的纠正及只读限制、question 超时入口、policies 状态和动作区分、help_intents 导航。业务表、过账、导入、打印、客户端协议和实际报表授权均不变。
- **回归** tests/test_ai_ability_contract.py、test_ai_business_exam.py、test_ai_business_edges.py、test_ai_scope_upgrade.py、test_ai_flow_periods.py、test_ai_intent_exam.py。隔离回退 astra-up-undo 中历史问答及相关组复现，复验情况见专项报告。自编 B069 原假设与仓管报表权限冲突，保留失败记录，用销售拒绝和仓管正确入口双向复核。
- **独立复核** 首次留出卷 83/100，原始基线 84/100，6 项改善、7 项新失败、10 项两次失败。两项疑似评分器合并规格和数量，保留原判。补查换仓时丢失需求、料号末位与数量连写、物料定语未命中、整仓估价、低库存计数、分类计量单位、预警卡片和流程咨询。检查 reply_cards、analysis/usage_help、analysis/material_intent、analysis/inventory_answers、intent_dispatch，共用预警阈值和分仓数量。见 tests/test_ai_read_integrity.py。首次成绩和后续复测分列。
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
- **生效确认** 待确认。未部署，现场语音转写未验证。
