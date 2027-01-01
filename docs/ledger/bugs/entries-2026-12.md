# 2026-12 BUG 修复与待办记录

## 已修复并纳入回归

### BUG-2026-12-01-001: 委外批量操作失败时部分单据已提交，且可完结已取消单据

- 审计编号：IM-27、IM-28。隔离浏览器已复现混选后提示失败却取消其中一张单据，以及批量完成已取消单据。隔离库库存及流水没有变化。
- 根因：批量状态更新在循环中逐张提交，后续校验失败无法回滚前面的写入。批量完结遗漏单张完结已有的取消状态门禁。
- 修复：按同一批锁定并核对选中单据。在一个事务内更新状态、删除自动完结记录及保存审计。选中单不存在或状态不允许时整批退回，保留单张完结和反完结的状态门禁。
- 验证：隔离原版回归 3 失败、2 通过。候选运行新增用例及相邻委外过账、收货管控和前端请求测试，168 项通过。
- 生效确认：隔离回归通过，浏览器复测、目标 CI 和生产发布待核验。

### BUG-2026-12-01-002: 库存导航菜单被窗口裁切且重复列表入口重新出现

- 审计编号：IM-17、IM-24。仓管在 1366 × 768 的 Chromium 中打开库存管理菜单，旧版菜单最下方超出视口。旧版管理员及仓管的库存、采购、销售菜单重新出现用户要求隐藏的六个重复列表入口。
- 修复：按视口可用高度布局展开菜单，小窗口可在菜单内滚动，保留键盘访问。隐藏六个重复菜单链接，保留表单返回列表、报表、直接链接与原页面授权规则。
- 验证：Chromium 使用真实模板、CSS 和 JS 复测六种窗口和角色组合。1366 × 768 的仓管菜单底部由 956 降至 754 像素，管理员和仓管重复菜单链接由六个降至零。九类角色菜单检查及隔离后端的仓管菜单和产品入库页面实点已运行。相关导航、模板和导入测试未出现失败。
- 生效确认：候选已通过上述隔离验证，目标 CI 和生产发布待核验。

### BUG-2026-12-01-003: 库存列表导入模板和后台写入类型不一致

- 审计编号：IM-14、IM-15。旧版其他出库列表导入会建成领料单，其他入库下载的模板默认填采购入库。后台按原有默认类型处理通用入口，列表来源没有传入业务类型。
- 修复：库存列表的模板示例、上传范围和保存类型一致。错类型在写入前报告 Excel 行号，整批无写入。销售出库、采购退货出库及销售退货入库保留各自业务入口，隐藏无法办理该类整单的通用导入。其他出库继续校验仓管或管理员操作权限。
- 验证：同一套隔离回归旧版 12 失败、1 通过，候选 13 通过。仓管从实际菜单的各业务表单返回列表，下载和上传五种模板，产品、其他及采购入库、领料及其他出库分别生成合成草稿 ID 4、5、6、3、4，全部为审计甲仓，流水为零。其他入库混合类型在 Excel 第 3 行报错，未创建单据。销售出库及采购退货列表整单导入控件数量为零。
- 生效确认：隔离回归及浏览器核验通过，目标 CI 和生产发布待核验。

### BUG-2026-12-01-005: 出入库详情返回及删草稿后丢失列表筛选

- 审计编号：IM-18。详情只传业务默认列表，返回后搜索清空且非默认仓切回默认仓。
- 修复：单号、详情和编辑使用同一个链接记录来源列表，按允许范围保留路径、仓库、业务类型、搜索、日期、状态和分页。详情返回与两种删除入口沿用这个地址。
- 验证：八类出入库单据的隔离回归均通过。真实浏览器从四类列表进入详情并返回，页面保留仓库和单号。其他出库删草稿后仍回原乙仓及单号筛选。
- 生效确认：隔离回归及浏览器核验通过，目标 CI 和生产发布待核验。

### BUG-2026-12-01-006: 出库批量反馈业务名错误，其他入库用途误标客供料

- 审计编号：IM-08、IM-16。批量完成或删除其他出库原来提示领料单。其他入库原来无条件沿用客供料用途。
- 修复：出库按本次所选单据类型展示结果，并在混选时给出通用出库提示。其他入库按明细是否客供区分用途，保留人工输入用途。
- 验证：隔离用例覆盖四类出库、混选、失败和库存流水。浏览器完成其他出库仅扣一次，删除另一个草稿没有流水。其他入库实际办理自有、全客供、混合，详情和入库明细 Excel 的用途及逐行客供标记一致。
- 生效确认：隔离回归及浏览器核验通过，目标 CI 和生产发布待核验。

### BUG-2026-12-01-004: 调拨列表全选混入已完成单据，且跳过结果不可见

- 独立浏览器补测复现，调拨全选混入已完成单，后台拒绝后草稿均未删除。两账号同时处理时，一张草稿已由另一账号删除，旧页面收到删除一张、跳过一张的响应，随后刷新吞掉结果。
- 修复：仅可删除草稿可以勾选和单删。批量完成后显示实际删除数、跳过数及原因，再刷新列表。保留后端状态和权限校验。
- 验证：Chromium 复测草稿和已完成混选，只提交草稿 ID。跨账号复测先显示删除一张、跳过一张，再刷新列表。盘点及调整同类按钮结果正常。隔离库总库存 14（甲仓 9，乙仓 5），5 条流水逐字段未变。当前页面脚本及相邻按钮的 99 项模拟响应回归通过。
- 生效确认：隔离回归及浏览器核验通过，目标 CI 和生产发布待核验。

### BUG-2026-12-01-007: 手机查库存结果被无权限提示覆盖

- 审计编号：IM-09。旧版在正确完成只读查询后，又调用写操作权限的扫码入口，七类查询角色被误提示无权限。
- 修复：查询只调用仓库库存读取接口。切仓和修改编码时丢弃旧请求结果。移动写操作按原入口及角色校验处理。
- 验证：原版实际浏览器走完九类角色，复现七类。候选管理员、仓管、采购只发 GET 并显示原数量，其余六类候选浏览器待补。46 项页面脚本模拟回归通过，隔离 Flask 验证查看员可查询乙仓而拒绝出库，单据及库存流水没有新增。
- 生效确认：本地回归通过，尚待其余角色浏览器复验、目标 CI 和生产发布。

### BUG-2026-12-01-008: 出库明细范围、盘点零库存和库位所属仓库显示不准确

- 审计编号：IM-10、IM-11、IM-12。全部出库明细默认仅查领料，盘点重开时零账面空白，智能库位推荐未区分不同仓的同名库位。
- 修复：全部出库页面默认明确查询全部类型，保留专用领料报表过滤。盘点明确显示零并保留实盘未填写状态。库位分布和推荐均显示所属仓库，AI 提示也带仓库。
- 验证：与委外追溯修复合跑，原版 6 失败、36 通过，候选 42 通过。隔离查询及 Excel 对照通过。盘点和库位新增用例执行真实页面脚本，使用测试 DOM 或模拟业务响应。
- 2026-12-01 续查 IM-11。仓管在已选仓库的盘点草稿选中零库存物料，再切换到另一个零库存仓。修复前两次当前库存和账面均为空白，修复后两列均显示零，未盘的实盘仍为空白。已冻结的账面在刷新候选时保留原值。两项定向运行时用例先失败后通过，隔离浏览器同一操作前后复验通过。
- 生效确认：隔离回归通过，尚待候选浏览器、目标 CI 和生产发布。

### BUG-2026-12-01-009: 委外加工详情缺发料收货追溯，报表显示英文状态

- 审计编号：IM-25、IM-26。加工单详情仅列明细，缺少发料或收货的单号及状态。报表和 Excel 将加工中显示成 processing。
- 修复：加工单显示每张发料与收货的单号和状态，链接打开相应详情并显示单号。委外报表、预览及 Excel 使用加工单状态中文名称。
- 验证：两类明细链接及报表、打印预览、普通导出和模板打印的隔离回归通过，计入同批 42 项通过。
- 生效确认：隔离回归通过，尚待候选浏览器、目标 CI 和生产发布。

### BUG-2026-12-01-010: 空规格显示 None，编辑出库把空经办人存为文字 None

- 审计编号：IM-07、IM-20。可空规格直接渲染为英文 None。出库编辑的空经办人渲染进输入框，保存其他修改时误写回字符串。同根因还影响工单领料的可空文字字段。
- 修复：可空规格按当前页面占位规则显示，编辑字段空值保持为空。入出库列表两处规格修复随 BUG-2026-12-01-003 提交，其余同根因入口在本批提交。
- 验证：隔离原版 6 项失败、3 项通过，候选 9 项通过。浏览器核对入出库列表空规格和原非空规格，其他出库数量 1 改 2，刷新重开经办人保持为空、备注保持，持久化结果与界面一致。
- 生效确认：隔离回归及所列浏览器复验通过，目标 CI 和生产发布待核验。

### BUG-2026-12-01-011: 入库、工单领料、委外及售后页面显示无权操作的按钮

- 审计编号：IM-01 至 IM-04。部分查看或仓库角色从行内按钮、表单或统一工具栏可进入后台不允许的编辑。售后新增表单的可用返回也被全局栏样式遮挡。
- 修复：按实际后台读写权限呈现新增、明细、打印及编辑操作。复用统一工具栏的只读状态。保留生产角色能办理的普通领料草稿及售后表单返回。
- 验证：隔离权限回归包含九类角色、正确单据和禁止写入结果。相邻回归记录 424 项通过、4 项跳过，2 项旧链接断言因新增来源筛选参数失败，现已改为核对准确目标和筛选，待同一快照复验。
- 生效确认：隔离权限回归通过，最新浏览器、相邻回归、目标 CI 和生产发布待核验。

### BUG-2026-12-01-012: 旧库存单据不能查另一账号新建物料，BOM 单位下拉保留旧名称

- 审计编号：IM-22、IM-23。工单领料、盘点、调拨、调整、BOM、售后出库的选择器依赖打开页面时的物料列表。BOM 部分刷新没有同时更新单位选项。
- 修复：六个旧页面复用当前仓库范围和请求顺序受校验的实时搜索。BOM 更新单位名称、保留原选择的单位 ID，支持后端返回的名称和 ID 形式。
- 验证：六个页面脚本原版均未发实时搜索，候选 6 项通过，另 7 项选料键盘、仓库、分页和单位相邻用例通过。验证含旧响应迟到、最新单位名称和保留原选择。
- 生效确认：页面脚本回归通过，真实浏览器跨账号保存、目标 CI 和生产发布待核验。

### BUG-2026-12-01-013: 需求预测和供应商评估错误显示权限及空结果

- 审计编号：IM-05、IM-06。无权限时页面把 AI 对话格式当作分析结果，显示格式错误。零物料时预测误报库存充足。同根因涉及库位推荐的拒绝响应。
- 修复：分析页面的服务返回带可读原因的权限失败。需求预测区分无候选与无出库历史，并按本次分析范围描述补货结果。
- 验证：隔离回归覆盖仓管访问权限、三条分析服务、无候选/无历史及有出库但无补货缺口。定向合跑 74 项通过。
- 生效确认：隔离回归通过，候选浏览器、目标 CI 和生产发布待核验。

### BUG-2026-12-01-014: 库存等于阈值被显示成低于阈值

- 审计编号：IM-13。现行预警包含等于阈值，页面状态与 Excel 文案错误。
- 修复：低于和等于分别显示，筛选和卡片说明其范围含等于，沿用现行预警条件。
- 验证：隔离复验库存 4、5、6、7、8 对最低库存 5、安全库存 7 的页面分类及 Excel 文案一致。
- 生效确认：隔离回归通过，候选浏览器、目标 CI 和生产发布待核验。

### BUG-2026-12-01-015: 内部 ID 重用时详情混入已删除单据日志

- 审计编号：IM-19。新单继承 SQLite 删除后复用的 ID，旧和新单按同一 ID 查日志。
- 修复：详情日志使用当前单据建档时间限定范围。删除日志记录实际删除时间，并保留全局审计中的旧操作。
- 验证：隔离数据库复现单删、批量删及内部 ID 重用，即使旧删除日志等待新单出现后才保存，也只在审计记录保留。原版对应 5 项失败，候选全部通过，含在定向 74 项中。
- 生效确认：隔离回归通过，目标 CI 和生产发布待核验。

### BUG-2026-12-01-016: 停用仓库后无法筛选历史单据

- 审计编号：IM-21。库存单据查询使用只接受启用仓库的选择和解析规则。
- 修复：历史出入库、盘点、调整、期初库存及相关导出支持原仓，选择项标注已停用。新增和库存业务操作沿用启用仓校验。
- 验证：隔离回归覆盖停用仓的四类出入库列表、盘点、调整、期初与报表，核对历史查询与新增仓库选择；定向合跑 74 项通过。
- 生效确认：隔离回归通过，候选浏览器、目标 CI 和生产发布待核验。

### BUG-2026-12-01-017: 只读账号在调拨列表看到复制和反提交

- 审计编号：IM-29。财务、查看员、采购、销售、生产、经理和普通用户查看调拨草稿时，行内显示编辑、复制，已完成行显示反提交，工具栏还提供新增、删除、导入。
- 根因与修复：调拨列表未按维护权限过滤共享工具栏和行内按钮。统一使用现有仓管及管理员权限，同时保留查看、打印与导出。同类点已排查，调拨、盘点、工单领料、售后出库的只读详情标题也按实际权限显示。
- 验证：九类角色真实浏览器核对同一张已完成单和另一张草稿。七类只读账号行内仅查看、打印，九类均可见导出。单据、物料、明细与流水在浏览前后逐表一致。隔离权限套件修复前 8 项失败，修复后与相邻套件合跑 63 项通过。
- 生效确认：本地隔离验证通过，生产需重启 WMS 服务生效，尚未部署。

### BUG-2026-12-01-018: 库存调拨等单据按列排序后导出 Excel 顺序错误

- 审计编号：IM-30。仓管从真实菜单打开调拨列表，按单号升序后页面为 TF26120001、TF26120002，下载的 Excel 两张单顺序相反。
- 根因与修复：页面导出链接遗漏排序字段和方向。调拨导出还漏了调出仓、调入仓排序。采购订单、销售订单、销售出库的导出另有固定排序。对齐各自列表与导出的排序字段、方向和相关稳定次序。
- 同类点已排查：库存调拨、盘点、调整、售后出库、采购申请、采购订单、销售订单、销售出库共八个列表，保留原筛选和后台权限。工单领料共用工具栏会携带当前查询参数，委外单据的原有导出链接已传排序。
- 验证：八个页面同一组导出链接用例修复前全失败。修复后逐个核对两个方向的页面、Excel 实际单号，并覆盖调出仓、调入仓排序。定向与相邻套件共 167 项通过，107 项跳过。真实浏览器修复后重新下载的文件与页面均为 0001、0002。
- 生效确认：本地隔离验证通过，生产需重启 WMS 服务生效，尚未部署。

### BUG-2026-12-01-019: 调拨和同类库存单据打印时状态显示英文代码

- 审计编号：IM-31。九类账号在调拨列表点击第二行打印，选单和预览均是该行，但内置 Excel 预览的状态为 pending，页面显示草稿。
- 根因与修复：库存单据打印的数据源将数据库状态直接写入工作簿，预览从同一个文件取值。渲染时采用现有中文状态，按业务区分调拨、盘点、工单领料、库存调整、委外加工、委外发料和委外收货。同类点已排查，保留库存调整已撤回及售后出库待完成的原口径。
- 验证：同一套内置模板测试修复前 12 失败、37 通过，修复后打印及相邻套件 94 通过（另有 6 个子测试通过）。九类账号重新打开调拨第二行的预览均显示对应单号和草稿。业务状态仍保存在原字段。
- 生效确认：本地隔离验证通过，尚未推送或部署。

### BUG-2026-12-01-020: 在调拨等库存列表打开详情后返回丢失筛选

- 审计编号：IM-32，属于 IM-18 出入库筛选丢失的同类问题。七类只读角色在独立调拨列表从 22 张单筛出 PAGE-TF-009，新标签打开详情再点返回，原标签保留筛选，返回的标签却列出全部。仓管主菜单标签在此前记录中可自行恢复。
- 根因与修复：单号及行内详情链接未带来源。复用原出入库对来源列表路径和筛选参数的校验；从调拨、盘点、调整、工单领料、委外加工、售后出库及 BOM 进入详情时保留实际筛选、排序和页码，售后详情进入编辑后也可按原条件返回。
- 验证：这七类页面在隔离后端原用例全部失败。修复后含实际详情与返回及相邻流程的 133 项通过。七类只读账号用相同的 22 张测试调拨单重试，返回时均只看到 PAGE-TF-009，数据快照无变化。
- 生效确认：本地隔离验证通过，生产需重启 WMS 服务生效，尚未部署。

### BUG-2026-12-01-021: 库存预警按行状态搜索时混入刚好达到阈值的物料

- 复现：隔离仓中设最低库存 5、安全库存 7，分别存入 4、5、6、7、8 件。输入“低于最低库存”后同时显示了 4 件和 5 件两行。
- 根因与修复：搜索使用旧的分组标签，显示使用每行的实际状态。精确输入低于或等于某一阈值时，现在按该行显示的状态匹配；库存不足等原有分组词仍可用。
- 验证：同一隔离后端用例修复前失败，修复后四种精确关键词各返回对应的一行，阈值、导出和入口相邻回归共 10 项通过。
- 生效确认：本地隔离验证通过，生产尚未部署。

### BUG-2026-12-01-022: 报表清空仓库后仍显示上个仓库的数量

- 复现：隔离仓管在库存报表查甲仓 10 件，再清空仓库。页面保留 10 件及 50 元，点击查询后浏览器要求选仓，原数量仍可见。库存报表和仓库月报的接口在请求漏传仓库时也会自动返回默认甲仓数据。
- 业务决定：2026-12-01 使用人确认漏传时提示选仓，选好后再显示数量。普通打开页面时仍可预选默认仓。
- 修复：库存报表和仓库月报的查询、导出和打印校验所选仓库，清空下拉时同步清除旧明细、汇总和翻页状态。
- 验证：修前的 16 项隔离后端检查与 1 项页面交互检查失败。修后，两张报表的查询、导出、打印和预览均拒绝缺仓请求，涵盖库位开关；页面的 5 项 Node 回归通过，包括清空仓库后延迟返回的旧查询不能重新填入数字。
- 生效确认：生产需重启 WMS 服务生效，本批未执行生产部署。

### BUG-2026-12-01-023: 手机待确认页向只读账号显示确认入库并打印

- 复现：查看员从手机首页进入待确认，选择乙仓，点合成入库草稿 REF-LINE-IN 的“确认入库并打印”。接受弹窗后系统返回 403，单据、库存和流水在操作前后均相同。
- 根因：手机草稿列表为所有可查看账号渲染了过账按钮，后台只允许管理员和仓管确认。同页的出入库草稿共用卡片。
- 修复与验证：草稿卡片按手机页面已有的维护权限渲染。只读账号仍能查看草稿。使用真实模板的 Node 回归覆盖各一张出入库草稿，修复前只读账号看到两个确认按钮，修复后为零，有权账号仍有两个。后端继续按原权限办理。
- 生效确认：生产需重启 WMS 服务生效，本批未执行生产部署。

### BUG-2026-12-01-024: 普通领料的统一工具栏未显示生产账号只能保存草稿

- 复现：生产账号新增普通领料，在统一工具栏看到“保存”。原表单的按钮写有“保存草稿”，启用工具栏后被隐藏。实点工具栏生成草稿 OU26120001，数量 1.25，库存和流水没有变化。同一页面仓管的保存动作可以继续完成并扣库存。
- 根因：统一工具栏代理原生保存操作时固定使用“保存”作为文案，丢失了原表单明确的“保存草稿”提示。
- 修复：统一工具栏保留普通保存按钮明确标出的“保存草稿”。使用原表单的点击处理，仓管的领料完成动作继续沿用原流程。
- 验证：修复前用实际工具栏构建器复现缺少草稿提示。修复后，生产制草稿、一般保存、保存并完成等 7 项定向对照通过。
- 生效确认：本批未执行生产部署。

### BUG-2026-12-01-025: 查看本人 AI 任务时出现没有运行权限的按钮

- 复现：查看员、经理、普通用户、销售和生产账号在本人 AI 任务页都能看到“运行仓库巡检”和“运行采购跟进”。点这两个按钮都会被后台拒绝。读取本人任务及步骤可以成功。
- 根因：列表模板无条件显示两个运行表单，两项操作各有运行权限。
- 修复：任务列表分别检查运行仓库巡检、采购跟进的现有权限及开关。已授权账号仍能查看本人的任务与步骤。
- 验证：12 项新增回归在修前有 10 项失败，修后连同相邻模块共 133 项通过。隔离浏览器验证仓管运行巡检、采购运行跟进、管理员运行巡检，五个只读角色可以查看自己的任务。财务账号沿用原有页面限制。
- 生效确认：生产需重启 WMS 服务生效，本批未执行生产部署。

### BUG-2026-12-01-026: 需求预测遗漏编码靠后且实际领用过的物料

- 复现：隔离库中的 AUD-MAT 有普通领料和销售出库流水。另有 55 种编码排在它前面的物料没有消耗。选择所有分类时，页面提示近 180 天没有出库记录。
- 根因：预测先按编码截取物料，再检查其中是否有消耗，排在限制范围之外的领用记录没有参与预测。
- 修复：先汇总有实际消耗的启用物料，再按原规则选最多 50 种。有来源单据的出库与其反提交对冲，反提交后再次完成按剩余有效数量预测。没有来源单号的历史冲回不抵扣其他单据。
- 验证：同一隔离回归修前 5 项失败、2 项通过，修后 7 项均通过。覆盖分类、105 种无消耗物料排在前面、50 种有效物料的上限、跨仓领用和跨 180 天反提交后重新完成 4 件。
- 生效确认：生产需重启 WMS 服务生效，本批未执行生产部署。

### BUG-2026-12-02-001: 盘点、调整及同类列表对只读账号隐藏导出按钮

- 审计编号：A-DIFF-01。采购、销售、财务、查看员、生产、经理、普通用户 7 类只读账号可查看并打印盘点和调整列表，后端 `/adjustment/export` 与 `/check/export` 均返回 200，但页面将整个 `.wms-entry-toolbar`（含导出按钮）包在管理员/仓管判断内导致找不到导出入口。
- 根因与同类排查：模板未将只读可访问的列表导出按钮与写操作按钮分开控制；同仓扫描全部带 `/export` 的列表模板，另发现 `after_sale_out.html` 与 `sales_order.html` 存在同样把导出按钮包在窄角色块内的问题。
- 修复：拆分 `adjustment.html`、`check.html`、`after_sale_out.html`、`sales_order.html` 工具栏，使有导出权限的只读角色可见列表导出按钮并继续隐藏全部写操作按钮；`adjustment.html`、`check.html` 的只读 `body_class` 对齐 `transfer.html` 使用 `wms-read-only-actionbar`。
- 验证：隔离回归测试 `tests/test_inventory_audit_20261202_four_fixes.py` 覆盖 9 类角色与 4 个列表；隔离 Chromium 用财务、查看员、采购、普通用户在 `/adjustment`、`/check` 筛选甲仓 `R&D+1` 并点击页面导出下载 8 份工作簿，均含甲仓记录且 0 混入乙仓对照单 `OTHER-B`，只读写接口仍 403 且库存零变动。
- 生效确认：本地隔离验证通过，生产需重启 WMS 服务生效，尚未推送或部署。

### BUG-2026-12-02-002: 结构化 AI 补货与库存健康度接口拒权时误返 HTTP 200 成功状态

- 审计编号：C-DEF-01。销售、查看员、生产、经理、普通用户以及灰度 `off` 下的仓管、采购调用 `POST /api/ai/replenishment_suggestions` 与 `POST /api/ai/inventory_health` 时，响应返回 HTTP 200 且 `status='success'`，正文才提示无权限（未泄露受限物料数据），与同族 AI 分析接口返回 403 不一致。
- 根因与同类排查：全仓 31 处 `_ai_permission_denied_response` 调用中，29 处为聊天会话处理器，仅上述 2 处属于独立结构化 POST API 却复用了聊天流 HTTP 200 拒权封装。
- 修复：将 `/api/ai/replenishment_suggestions` 与 `/api/ai/inventory_health` 能力/灰度拒权返回改为 `api_error(_ai_permission_denied_text(...), 403)`；完整保留聊天流（如 `/api/ai/warehouse_assistant`）原有 HTTP 200 会话拒权契约。
- 验证：隔离 `pytest` 验证上述无权及 `off` 场景全部返回 HTTP 403 与 `status='error'` 且无数据泄露，切 `all` 后授权角色返 200，聊天流“补货建议”仍返 200 会话拒权提示；隔离浏览器实测一致。
- 生效确认：本地隔离验证通过，尚未推送或部署。

### BUG-2026-12-02-003: 仓库、采购、销售 AI 工作台页面未校验角色，无权账号先看空壳页再报 403

- 审计编号：C-DEF-02。无权角色直达 `/ai/warehouse_workbench`、`/ai/purchase_workbench` 时页面返回 200 渲染标题与空壳，随后加载数据接口才报 403。
- 根因与同类排查：排查全部 `/ai/*_workbench` 页面路由，确认 `/ai/warehouse_workbench`、`/ai/purchase_workbench` 以及同构的 `/ai/sales_workbench` 均仅挂 `@login_required`，未与各自数据 API 的角色集合对齐；`base.html` 窄屏侧边栏中采购/销售工作台的角色包裹条件亦不对称。
- 修复：为 `/ai/warehouse_workbench` 补 `@require_role('warehouse')`、`/ai/purchase_workbench` 补 `@require_role('purchase', 'warehouse')`、`/ai/sales_workbench` 补 `@require_role('sales', 'warehouse')`，并同步修正 `base.html` 窄屏侧边栏显示条件，统一菜单、页面与 API 三端授权集合。
- 验证：隔离 `pytest` 与真实 Chromium 遍历 9 类角色验证三个工作台的菜单、HTML 页面、XHR 请求与数据 API 均三端一致，无权角色不再呈现空壳页，授权角色正常加载。
- 生效确认：本地隔离验证通过，生产需重启 WMS 服务生效，尚未推送或部署。

### BUG-2026-12-02-004: AI 灰度关闭时，分析页面入口、菜单与执行 API 门禁不一致

- 审计编号：C-DEF-03。`ai_feature_rollout_mode='off'` 时，仓管可打开供应商评估、库位推荐、需求预测页面（200），采购可打开供应商评估、需求预测页面（200），点击执行后才被 POST API 返回 403。
- 根因与修复：扩充 `app/app.py` 上下文处理器 `ai_menu_capabilities` 纳入 `supplier_evaluation`、`location_recommendation`、`demand_forecast`；为对应 3 个页面路由统一补齐 `_ai_capability_allowed(..., source='page')` 门禁（页面重定向首页并提示危险消息，XHR/JSON 返 403）；在 `base.html` 增加三项菜单能力守卫并嵌套保留 `{% if location_management_enabled %}`，不误伤纯规则页 `/ai/replenishment_live` 与 `/ai/inventory_health_live`。
- 验证：隔离 `pytest`（新增 64 项 + 14 个相邻权限/菜单/AI 策略模块 354 项，合计 418 项全通过）与真实 Chromium 在 `off`/`all` 灰度切换及库位管理开关下端到端实测通过，验收前后隔离库业务快照零变动。
- 生效确认：本地隔离验证通过，生产需重启 WMS 服务生效，尚未推送或部署。

## 已修复并纳入回归 · 库存报表补测

以下四项在 `07d140b217996009e2b8bb56790745d7ac022ff0` 的隔离浏览器实测均失败，修复后用相同场景复验，4 项全部通过。前后对照位于 `C:/wms_test_tmp/inventory-repairs-07d140b2-20261202/` 下的 `before/evidence/four-case-verdict.json` 和 `after/evidence/four-case-verdict.json`，两处 `new-downloads/` 保存实际下载文件。报表查询、打印和导出前后，隔离库甲仓仍为 8 件，乙仓仍为 3 件，核对的六张业务表均无变化。

### BUG-2026-12-02-005: 普通领料单未选部门时，报表把领料用途显示为部门

- 审计编号 INV-R01。隔离单据的部门 ID 为空，用途为“报表补测”。领料明细、全部出库明细及下载的 Excel 把“报表补测”填入部门列。
- 根因是出库报表以领料用途回填空部门。修复后部门、用途分别取值。复验时领料明细和全部出库明细的部门显示 `-`，下载的 Excel 部门单元格为空，原单用途仍是“报表补测”。
- 生效确认：隔离验收通过，业务提交 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 已通过三个工作流验收，生产已于北京时间 2026-12-02 17:22:16 运行版本 2026.12.10，部署提交 `aae3c172c42139aace9ced106e0dfb440d4b89a7`。部署与线上只读验收见 `C:/wms_test_tmp/wms-20261202-inventory-price-aae3c172-deploy/post-deployment.json`。

### BUG-2026-12-02-006: 入库列表勾选两张单据后，批量导出的单据顺序与页面相反

- 审计编号 INV-R02。页面依次显示 `PI26120004`、`PI26120003`。勾选后导出，Excel 先列 `PI26120003` 的 13 件，再列 `PI26120004` 的 27 件。
- 根因是按选中 ID 集合取数后未按页面行序输出。修复后按选择列表的实际顺序输出单据明细。实点批量导出，Excel 依次列 `PI26120004` 的 27 件、`PI26120003` 的 13 件，与列表一致。
- 生效确认：隔离验收通过，业务提交 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 已通过三个工作流验收，生产已于北京时间 2026-12-02 17:22:16 运行版本 2026.12.10，部署提交 `aae3c172c42139aace9ced106e0dfb440d4b89a7`。部署与线上只读验收见 `C:/wms_test_tmp/wms-20261202-inventory-price-aae3c172-deploy/post-deployment.json`。

### BUG-2026-12-02-007: 当前仓库存恰好达到最低库存时，库存分析误报低于最低库存

- 审计编号 INV-R03。隔离库乙仓有 3 件，最低库存为 3 件。库存分析显示“低于最低库存”，库存预警页显示“等于最低库存”。
- 根因是阈值文案将小于和等于归在同一分支。修复后区分低于和等于。复验时乙仓库存及最低库存均为 3 件，库存分析与库存预警两个页面均显示“等于最低库存”。
- 生效确认：隔离验收通过，业务提交 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 已通过三个工作流验收，生产已于北京时间 2026-12-02 17:22:16 运行版本 2026.12.10，部署提交 `aae3c172c42139aace9ced106e0dfb440d4b89a7`。部署与线上只读验收见 `C:/wms_test_tmp/wms-20261202-inventory-price-aae3c172-deploy/post-deployment.json`。

### BUG-2026-12-02-008: 关闭价格后，仓库月报的查询和导出仍提供金额

- 审计编号 INV-R04。关闭价格时查询结果仍带单价、收发金额、库存金额及估值，实际下载的 Excel 仍带金额列。隔离样本入库 12 件、出库 4 件、期末 8 件。
- 根因是月报在构造数据、组装表列和准备打印模板时使用不同的字段集合。修复后查询与输出均按价格开关选用字段。关闭价格时，浏览器、Excel 和打印预览均隐藏金额，仍可核对收 12 件、发 4 件、结存 8 件。新增月报回归在库位开启与关闭时分别切换价格，核对真实零价、内置及自定义打印模板，4 项均通过。
- 生效确认：隔离验收通过，业务提交 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 已通过三个工作流验收，生产已于北京时间 2026-12-02 17:22:16 运行版本 2026.12.10，部署提交 `aae3c172c42139aace9ced106e0dfb440d4b89a7`。部署与线上只读验收见 `C:/wms_test_tmp/wms-20261202-inventory-price-aae3c172-deploy/post-deployment.json`。

## 已修复并纳入回归 · 入库单列表价格显示

### BUG-2026-12-02-009: 关闭显示价格后入库单列表仍展示单价与金额

- 库存审计观察项 INV-OBS01。隔离库样本入库 27 件、单价 5 元，关闭显示价格后勾选导出的 Excel 金额为空，列表仍显示 135 元。2026-12-02 使用人确认列表也应隐藏金额。
- 入库单共用列表模板直接输出单价和金额表头、明细单元格。验收覆盖全部、采购、产品、其他及销售退货入库列表。关闭显示价格后，数量仍可查，表格和栏目设置均不应出现单价或金额。重新打开后可查看原值，仍可核对勾选导出的数量和排序。生产需重启 WMS 服务生效。
- 隔离浏览器中的产品入库单 `PI26120001` 共 27 件。关闭价格后，列表与栏目设置均无单价、金额，勾选下载的 Excel 两格为空。重新打开价格后，列表和 Excel 均恢复单价 5 元、金额 135 元。切换前后原单明细与库存快照一致。
- 生效确认：隔离验收通过，业务提交 `6a800ff577992a4d721dc9fdcfd77b2f5256288e` 的三个工作流已验收，生产已于北京时间 2026-12-02 17:22:16 运行版本 2026.12.10，部署提交 `aae3c172c42139aace9ced106e0dfb440d4b89a7`。生产入库列表模板与隔离浏览器验证的模板一致，见 `C:/wms_test_tmp/wms-20261202-inventory-price-aae3c172-deploy/price-acceptance.json`。登录后的按钮和导出在隔离库实测。

## 已修复并纳入回归 · 销售管理审计修复（2026-12-02）

以下 5 项审计确认缺陷与 1 项待处理草稿界面上限补齐，均基于销售管理审计基线 `07d140b217996009e2b8bb56790745d7ac022ff0`（版本 `2026.12.8`）在 LPAC + WFP 断网沙箱与内存库完成修前复现与修后同口径复验。另有原报 `SALES-DEF-02`（开启“销售出库必须关联订单”后过账核实）经独立等价草稿实测已排除：全无来源与同料多价歧义草稿在单张（含 `?force=true`）、批量和手机确认（`order_type='out'`）三条路径均返 400 零扣库，唯一可恢复历史单 `SO26120009` 准确回写 `shipped_quantity=2`，已纳入 `tests/test_sales_audit_20261202_fixes.py` 回归锁定。完整证据见 `C:/wms_test_tmp/sales-fix-07d140b2-20261202/销售管理审计问题修复与复验报告.md`。

### BUG-2026-12-02-010: 销售退货入库未校验客户 ID 一致，允许跨客户退货

- 审计编号：SALES-DEF-01。隔离复现客户乙可对客户甲销售订单 `SO26120001` 生成并完成退货 `SR26120002`（HTTP 200）；同名不同 ID 客户、混选两客户来源行、以及编辑草稿单头改客户后走批量/手机完成均被放行并改动库存。
- 根因与修复：`app/routes/in_order.py` 新增/编辑销售退货及 `app/app.py` 共用写锁校验 `sales_return_remaining_check` 原先仅核对可退数量，未核对单头 `customer_id` 与来源销售订单及来源行所属 `customer_id`。现于保存前及写锁内统一按 `customer_id` 严格比对并拒绝混客户退货，保留同一客户 A 仓发货、B 仓退货及分次退/反提交正例，兼容原有桩对象单元测试。
- 验证：修后上述 4 组负例在新增、编辑、单张/批量/手机完成均返 HTTP 400，单据保持 `pending`、库存与流水零变动；正例 `SO26120001`（发 10 件/¥113.00）退 2 件到 B 仓（`SR26120001`/¥22.60，净发 8 件/¥90.40）正常完成。
- 生效确认：隔离浏览器与 25 个销售相关测试文件（218 项）全绿，业务修复合并发布提交 `282de548ffad58c5ebd650eb708661f42a4b4e46` 已通过 [WMS CI](https://github.com/SIX2090/wms/actions/runs/46881652083)、[WMS AI Verification](https://github.com/SIX2090/wms/actions/runs/46881652460)（Android 输入无变化，复用严格祖先 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 的 [Android APK Build](https://github.com/SIX2090/wms/actions/runs/46842077397)），生产已于北京时间 2026-12-02 20:58:05 运行版本 `2026.12.12`（PID 12100），本地及公网只读验收通过，证据见 `C:/wms_test_tmp/wms-20261202-sales-fixes-282de548-deploy/post-deployment.json`。

### BUG-2026-12-02-011: 跨订单合并发货后销售对账漏计行级出库明细并误报不一致

- 审计编号：SALES-DEF-03。`SO26120010`（先发 3 件 + 合并发 6 件 = 9 件/¥130.00）与 `SO26120011`（合并发 3 件/¥45.00）经合并出库单 `OU26120006` 完成后，修前销售对账页面、打印预览与导出 Excel 将两单分别算成 3 件、0 件并报「不一致」，订单详情也漏列跨单合并出库单。
- 根因与修复：对账上下文 `sales_reconciliation_context` 与导出路由 `export_sales_reconciliation_report` 仅按单头 `OutOrder.source_sales_order_id` 取数，遗漏单头为空、仅行级关联 `OutOrderItem.source_sales_order_item_id` 的跨单合并出库。新增 `_reconciliation_completed_items_by_order` 按行级来源归属并去重计次（兼容旧单头无行级来源历史明细），精确拆分跨单同料库存流水；同步补齐 `sales_order_detail` 关联出库单列表及内存对账 AST 测试符号与沙箱 `TEMP` 透传。
- 验证：修后对账页 7/7 全部通过（100.0%），导出 Excel 中 `SO26120010` 为 9/9/¥130「通过」、`SO26120011` 为 3/3/¥45「通过」，详情页显示 `OU26120006`；反提交/重完成流水不双计，`test_reconciliation_in_explicit_guarded_child` 24 个子测试全绿。
- 生效确认：隔离验收、目标 SHA `282de548ffad58c5ebd650eb708661f42a4b4e46` 三项门禁工作流及生产 `2026.12.12` 本地/公网只读验收均通过，证据见 `C:/wms_test_tmp/wms-20261202-sales-fixes-282de548-deploy/post-deployment.json`。

### BUG-2026-12-02-012: 只读角色查看销售订单详情及列表时误显写按钮且详情缺返回与打印

- 审计编号：SALES-DEF-04。`finance`/`viewer`/`production`/`manager`/`user` 五类只读角色打开 `/sales/<id>?embedded=1` 时顶部全局工具栏误显「新增/删除/导入」，独立页与内嵌页均缺「返回列表」与「打印」按钮。同类排查发现 `sales_order.html` 与 `sales_outbound_list.html` 亦漏加只读工具栏类。
- 根因与修复：`sales_order_detail.html`、`sales_order.html`、`sales_outbound_list.html` 按实际写权限补充 `wms-read-only-actionbar` body class；`sales_order_detail.html` 将「打印」与「返回列表」移出写角色分支，保留写角色原有按钮与后端 403 门禁。
- 验证：隔离浏览器遍历 5 类只读角色与 2 类写角色，只读角色独立页和内嵌页均零写按钮且均见「打印」「← 返回列表」，后端删单仍返 403。
- 生效确认：隔离验收、目标 SHA `282de548ffad58c5ebd650eb708661f42a4b4e46` 三项门禁工作流及生产 `2026.12.12` 重启后本地/公网只读验收均通过，证据见 `C:/wms_test_tmp/wms-20261202-sales-fixes-282de548-deploy/post-deployment.json`。

### BUG-2026-12-02-013: 销售订单执行报表导出 Excel 状态列输出英文枚举

- 审计编号：SALES-DEF-05。修前 `/sales/execution_report/export` 导出工作簿的状态列直接写入 `closed`/`confirmed`，与页面及打印预览的中文状态不一致。
- 根因与修复：`app/routes/sales.py` 中 `export_sales_execution_report` 未调用共享状态映射 `sales_status_label(order.status)`；修复后页面、打印预览与 Excel 三端统一输出中文（「已完成」「已确认」等）。
- 验证：修后导出 `sales_execution.xlsx` 全部 7 条记录均为中文状态，零英文枚举，隔离回归通过。
- 生效确认：隔离验收、目标 SHA `282de548ffad58c5ebd650eb708661f42a4b4e46` 三项门禁工作流及生产 `2026.12.12` 本地/公网只读验收均通过，证据见 `C:/wms_test_tmp/wms-20261202-sales-fixes-282de548-deploy/post-deployment.json`。

### BUG-2026-12-02-014: 从带筛选销售订单列表进入详情后点返回丢失筛选与分页条件

- 审计编号：SALES-DEF-06。列表链接未携带来源查询参数，详情页返回按钮写死 `/sales`，且 `document_list_return` 白名单遗漏 `customer_id`/`salesperson_id`/`shipment_status`。
- 根因与修复：`sales_order.html` 详情与编辑链接改用 `filtered_detail_url`，`sales_order_detail.html` 返回按钮及删稿跳转统一透传 `filtered_list_return('/sales')`（并对独立 Jinja 渲染测试补齐未定义回退守卫），`app/services/document_detail.py` 补全白名单参数。
- 验证：隔离浏览器在桌面壳页、内嵌页、双不同筛选标签页实点「返回列表」均准确还原各自 `status`/`search`/`page` 且互不串条件；直接打开详情回落 `/sales`。
- 生效确认：隔离验收、目标 SHA `282de548ffad58c5ebd650eb708661f42a4b4e46` 三项门禁工作流及生产 `2026.12.12` 重启后本地/公网只读验收均通过，证据见 `C:/wms_test_tmp/wms-20261202-sales-fixes-282de548-deploy/post-deployment.json`。

### BUG-2026-12-02-015: 销售订单存在待处理出库草稿时详情页未提示占用且输入上限仍按未发总量显示

- 审计编号：销售审计第 7 项。订单 10 件、已有 4 件待处理销售出库草稿且实际已发 0 时，详情页原输入框 `max="10.0"` 且缺少待处理草稿占用与复用提示。
- 根因与修复：`app/routes/sales.py` 的 `sales_order_detail` 汇总该单待处理销售出库草稿占用量并计算可新建余量；`sales_order_detail.html` 顶部展示带直达链接的黄色提示横幅说明复用规则，明细输入上限改为可新建余量并标注「草稿占 X，可新建 Y」。
- 验证：隔离浏览器与回归测试确认 10 件单下推 4 件草稿后页面展示横幅、`max="6.0"` 与「草稿占 4.0，可新建 6.0」；详情两种下推复用原草稿、选单返 400、列表批量返 `existing=true`。
- 生效确认：隔离验收、目标 SHA `282de548ffad58c5ebd650eb708661f42a4b4e46` 三项门禁工作流及生产 `2026.12.12` 重启后本地/公网只读验收均通过，证据见 `C:/wms_test_tmp/wms-20261202-sales-fixes-282de548-deploy/post-deployment.json`。

### BUG-2026-12-02-016: 采购退货出库未核对供应商稳定标识、原仓、来源行及物料一致性

- 审计编号：采购审计 D-01（第一批）。修前选择供应商甲在 B 仓的采购入库来源行却填退给供应商乙、或仍沿用 A 仓提交，保存与完成均返回 200 放行，发生跨供应商退货与跨仓误扣库存；且 `out_order` 仅存供应商名称文本 `customer`，供应商改名后无法稳定核对身份。
- 根因与同类排查：`purchase_return_remaining_check` 原先只按 `source_in_order_item_id` 校验超退数量，未核对退货供应商、原入库供应商、原入库仓库、表头与行来源单归属及物料一致。全系统同类排查覆盖 `out_order`（保存、单头编辑、行数量编辑、复制、单张完成、批量完成）、移动端 `mobile_scan_draft_confirm`、`supplier` 删除保护与 3 处结构迁移入口；确认 Android、`native_api.py` 与 `app/ai` 无独立采购退货写入口。
- 修复：`OutOrder` 新增可空列 `supplier_id`（历史单据留空不批量改旧账），同步 `auto_migrate_database`、`ensure_purchase_return_source_columns` 与 `fix_db_columns.py`；新增 `app/services/purchase_return_validation.py` 集中实现 `resolve_purchase_return_supplier` 与 `validate_purchase_return_order`（优先按稳定 `supplier_id` 核对覆盖供应商改名，并校验原单类型/状态、供应商一致、原仓一致、来源行归属、物料一致、禁止混单/混仓与可退量聚合）；`out_order.py` 与 `mobile.py` 全写入口统一接入，`supplier.py` 删除供应商增加关联采购退货拦截。
- 验证：R8 修前基线 `ca64c9c31` 上 `tests/test_purchase_return_audit_batch1_20261202.py` 10 项全失败；修后 LPAC 断网沙箱新增 10 项、既有采购退货 6 文件 56 项、前端与通用消费者 7 文件 189 项及静态门禁 `lint_wms_rules.py` 0 违规全通过；真实 Chrome 隔离实测与 4 组并发回归（采购下推/入库完成/退货额度/库存扣减各精确 1 成功 1 拒绝）通过，证据见 `C:/wms_test_tmp/purchase-fix-batch1-20261202/`。
- 生效确认：待确认（生产需按 `docs/SCHEMA_UPGRADE.md` 显式升级新增可空列 `out_order.supplier_id` 并重启 WMS 服务生效；历史单据保留原名称快照单列待确认，不批量改旧账）。

### BUG-2026-12-02-017: 开启采购退货必须关联订单后完成入口未重检旧无来源草稿

- 审计编号：采购审计 D-02（第一批）。`purchase_return_requires_order` 仅在新增保存拦截无来源单据；开启开关后，开关打开前遗留的无来源退货草稿在单张完成（含 `force=true`）、批量完成和手机确认时均被直接放行扣库存。
- 根因与同类排查：`purchase_return_remaining_check` 遇无来源明细直接 `return True, ''`，且单张/批量/手机三个完成入口均未传入开关重检要求。全系统同类排查覆盖 `complete_out_order`、`batch_complete_out_order`、`mobile_scan_draft_confirm`、`add_out_order`、`update_out_order`、`update_out_order_item`，并与手工无采购订单的采购入库来源单口径交叉核对。
- 修复：`purchase_return_remaining_check(out_order, check_requires_order=True)` 在开关开启时强制要求单头与每条明细均关联有效已完成采购入库单/行（允许来源采购入库单本身为手工无采购订单入库），拒绝后事务回滚保证单据状态、库存、流水与可退量零变动；关闭开关时保留合法手工无来源退货能力；同步更新 `test_bug_2026_09_22_005_batch_complete_purchase_return_gate.py` 按开/关双态验证。
- 验证：R8 修前复现及修后 LPAC 回归、真实 Chrome 与隔离接口测试均验证三入口在开关开启下拦截旧无来源草稿且单据保持 `pending`、库存与流水零变动，来源为手工无 PO 采购入库单正常完成，关闭开关后手工无来源草稿正常完成。
- 生效确认：待确认（待本批目标 SHA 远端 CI 验收完成后另行安排生产升级与重启 WMS 服务生效）。

### BUG-2026-12-02-018: 采购退货页面复用客户搜索框且选源后未切回原仓或展示可退明细

- 审计编号：采购审计 D-05（第一批页面问题）。修前采购退货新增页复用客户下拉数据（会把客户混入退货供应商候选），且选中 B 仓采购入库来源单后不显示原供应商、原仓与各行剩余可退量，表头仓库仍悄悄沿用默认 A 仓；详情页编辑退货单头亦为裸文本客户框。
- 根因与同类排查：`out_order_add_page` 与 `out_order_detail` 未传供应商列表与 `supplier_id` 预填；`/api/purchase_in_order/selectable` 未返回 `warehouse_id`；`out_order_add.html` 将采购退货与销售出库共用客户搜索逻辑且缺少来源单可退明细面板与原仓自动切换。全系统同类排查覆盖 `out_order_add.html`、`out_order_detail.html` 与 `test_document_validation_feedback.py` Node VM 前端脚本消费者。
- 修复：`/api/purchase_in_order/selectable` 补返回 `warehouse_id`；`out_order_add.html` 采购退货模式改用供应商数据源并提交隐藏 `supplier_id`，新增 `#sourceInOrderPanel` 展示原供应商、原仓及每行原入库量/已退量/剩余可退量并支持仓管按行勾选与填写本次退货数，选源后自动切换 `[name="warehouse_id"]` 至原仓并在人为改错供应商或仓库时显式警示；`out_order_detail.html` 退货编辑弹窗同步改为供应商下拉（兼容历史名称快照）。
- 验证：Node VM 前端脚本回归、`test_document_validation_feedback.py` 与真实 Chrome 5 张截屏复核（`C:/wms_test_tmp/purchase-fix-batch1-20261202/screenshots/01_supplier_selector.png`～`05_partial_return_2_of_6_completed.png`）证明：供应商下拉不混客户、选 B 仓源单自动切至 B 仓并显可退量 6.00、甲货退乙与跨仓退货均 400 拦截、原收 6 件部分退 2 件完成精确扣减 B 仓 2 件且 A 仓零变化。
- 生效确认：待确认（含 Jinja 模板改动，生产需重启 WMS 服务生效）。

## 已修复并纳入回归 · Android 原生 APP 现场专项审计第一批（2026-12-02）

本批围绕现场专项审计报告（`C:/wms_test_tmp/android-audit-76227a2a-20261202/Android原生WMS_APP现场专项审计报告.md`）已拍板的三大业务决定推进第一批修复，覆盖 `AND-DEF-01` 与 `AND-DEF-03`；`AND-DEF-02`（采购退货防错）按指示并入采购审计 `D-01/D-02` 原任务（见上方 `BUG-2026-12-02-016`/`017`），未另写一套。本批未执行生产部署、WMS 服务重启与 APK 分发。

### BUG-2026-12-02-019: production 角色可通过 Android 直接完成普通扫码出库并扣减库存

- 审计编号：AND-DEF-01。修前 `POST /api/outbound/preflight` 与 `POST /api/outbound` 允许 `production` 角色直接执行普通扫码出库并实时扣减库存，且 Android 原生首页与底部导航均向 `production` 展示「出库」直接过账入口。
- 根因与同类排查：`app/routes/native_api.py` 上述两接口挂 `@api_role_required('warehouse', 'production')`；Android `NavGraph.kt` 底部导航和 `HomeScreen.kt` 首页快捷瓷砖未按用户角色区分直接出库权限。同步核对 `OfflineQueueManager.kt`（L254-260, L367）与 `WmsRepository.kt`：服务端返 403 时离线队列立即转 `STATUS_AUTH_REQUIRED` 停止自动重试，在线直调返业务错误不入队列、不误显「已过账」。
- 修复：后端将 `/api/outbound/preflight` 与 `/api/outbound` 收紧为 `@api_role_required('warehouse')`（仅管理员/仓管可直扣，工单领料仍走独立流程，普通领料草稿保留电脑端建稿能力）；Android `NavGraph.kt` 新增 `canDirectOutboundForRole`/`bottomTabsForRole` 对 `production` 隐藏底部「出库」页签并在 `Screen.Outbound` 增加只读权限守卫，`HomeScreen.kt` 对 `production` 隐藏「出库」快捷卡片并将「今日出库」改跳只读单据列表；新增 Kotlin 单元测试 `ProductionOutboundRoleGuardTest.kt` 与后端回归 `tests/test_android_audit_batch1_20261202.py`。
- 验证：后端 LPAC 断网沙箱实测 `production` 调预检与提交均返 HTTP 403，单据、对应仓库余额与库存流水零变动；仓管正常扫码出库仍精确扣减 1 次。GitHub `Android APK Build #951`（`b9e54b69d`）编译并通过 `ProductionOutboundRoleGuardTest`（含 403 转 `STATUS_AUTH_REQUIRED` 后再次 `doSync()` 零重放验证）；真机实装 UI 与断网切网表现列为真机待验项。
- 生效确认：代码提交 `b786571a0` / `b9e54b69d` 已纳入 `74884e186` 通过全部三项 CI 门禁（`Android APK Build #951`、`WMS CI #2520`、`WMS AI Verification #2814`）；生产服务重启与新版 APK 分发待另行确认。

### BUG-2026-12-02-020: 手机网页确认出入库草稿未校验单据版本，他人改数后仍按旧认知直接过账

- 审计编号：AND-DEF-03。仓管乙在 `/mobile` 打开数量为 3 的草稿后，甲在电脑将数量改为 30（或在乙已弹出确认框后才改数），乙继续点击确认时，后端未复核用户所见版本即按 30 直接完成过账；同时 `document_row_revision` 原将版本缓存挂在 `app_context` 级 `flask.g`，同一上下文跨请求可能复用旧版本号。
- 根因与同类排查：`app/routes/mobile.py` 的 `scan_batch_draft` 未下发单据版本，`scan_draft_confirm` 在 `_acquire_order_write_lock` 写锁内未校验 `document_revision`；`app/templates/mobile_scan.html` 卡片未展示合计数量且点击确认前未锁定所见版本；`app/services/document_edit_guard.py` 缓存挂在 `flask.g` 且未支持 Bearer Token 用户标识。同步检查 `native_api.py` 移动端出入库列表/详情接口，补充对 `pending` 草稿返回 `document_revision` 与 `total_quantity`。
- 修复：`document_edit_guard.py` 改用请求级 `flask.request` 缓存并支持可选 `user_id`；`mobile.py` 在草稿列表返回 `document_revision`、`scan_draft_confirm` 在过账写锁内校验 `document_revision`（兼容请求体与 `X-WMS-Document-Revision` 请求头），版本不一致返 HTTP 409 `DOCUMENT_EDIT_CONFLICT` 且不改库存；`mobile_scan.html` 展示草稿合计数量、点击后在 `window.confirm` 弹出前将所见版本锁定至 `btn.dataset.lockedRevision` 并随请求透传，遇 409 清旧 `requestId`、提示重新核对并自动刷新列表。
- 验证：后端 LPAC 断网沙箱与 Node 虚拟 DOM 实测覆盖入库/出库草稿「甲把 3 改成 30 后乙旧页提交」及「确认框打开后才改数」两场景均返 409 且单据/余额/流水零变动，刷新获取新版本后正常完成；关联 15 模块回归 349 通过、3 跳过、0 失败，`test_material_mobile_api_transport.py` 212 项与 `lint_wms_rules.py` 0 违规全通过。另定位既有基线 `test_mobile_scan_draft_flow.py` 2 项 `PrintJob is None` 失败系 LPAC 沙箱注入 `WMS_EXTERNAL_OPERATIONS_PAUSED=1` 触发 `auto_print_on_submit_enabled() -> False` 所致，解除暂停后验证正常创建 `PrintJob`。
- 生效确认：代码提交 `b786571a0` / `b9e54b69d` 已纳入 `74884e186` 通过全部三项 CI 门禁（`Android APK Build #951`、`WMS CI #2520`、`WMS AI Verification #2814`）；含 `mobile_scan.html` 模板改动，生产需重启 WMS 服务生效，待另行确认。

## 已修复并纳入回归 · Android 原生 APP 现场专项审计第二批（2026-12-03）

本批按已拍板顺序处理盘点扫码防线（`AND-DEF-07`）、三张库存报表统一业务日期/入库更正口径与漏仓提示及单据默认仓回归（`AND-DEF-04/06`）、AI 入库草稿供应商保留（`AND-DEF-10`）以及出库备注与来源标记分离（`AND-DEF-11`）。本批未执行生产部署、生产服务重启与 APK 分发。

### BUG-2026-12-03-001: 移动盘点扫码优先采信客户端账面数且放行停用物料新录入

- 审计编号：AND-DEF-07。修前在 LPAC 沙箱完整实跑四步链路确认：① 扫码记录 `InventoryCheckScanItem` 采信了客户端伪造的 `system_stock=999`（记为 `system=999, actual=7, diff=-992`）且放行不在盘点单中的停用新料（`actual=2`）；② 挂回盘点明细 `InventoryCheckItem` 时服务端冻结数纠正了正常料账面（`10→7, diff=-3`），但停用新料被新增进盘点单（`0→2, diff=+2`）；③ 完成盘点生成 2 张 `pending` 调整草稿（含停用新料盘盈 `+2`）；④ 完成调整单过账后，正常料按真实差异 `-3` 扣减（未按 `-992` 改错库存），但停用新料一路穿透入账 `+2` 库存。
- 根因与同类排查：`app/routes/native_api.py` 的 `POST /api/stocktake` 使用 `parse_float_value(line.get('system_stock'), default_book)` 且未校验停用物料；同类排查发现 `app/routes/mobile.py` 的 `/mobile/api/scan_submit`（`mode='check'`）同样未拦截停用新料，与电脑端 `check.py:635` 不一致。
- 修复：`POST /api/stocktake` 完全忽略入参 `system_stock`，始终由服务端按批次冻结数或仓级账面确定 `InventoryCheckScanItem.system_stock`；`native_api.py` 与 `mobile.py` 盘点入口统一按 `existing_material_ids` 区分新录入停用料（400 拒绝）与既有历史盘点行（允许继续盘点清零）。
- 验证：LPAC 断网沙箱修前复现与修后四步全链路复验（`tests/test_android_audit_batch2_20261203.py::test_and_def_07_stocktake_four_step_pipeline_and_inactive_guard`）：停用新料在两条入口均 400 拒绝零入库；传伪造 `system_stock=999/888` 时步骤①扫码记录与步骤②盘点明细均为服务端冻结数（`10/4`），步骤③生成 `pending` 调整草稿（`-3/-4`、库存不变），步骤④过账后仓余额、总账与调整流水精确落为 `7.0/0.0`（既有历史停用料允许清零）。
- 生效确认：待确认（本批未执行生产部署）。

### BUG-2026-12-03-002: Android 三张库存报表漏仓校验不统一且台账/明细将入库更正误显为出库

- 审计编号：AND-DEF-04 / AND-DEF-06 + 业务决定第 3 条。修前 `stock_daily` 与 `in_out_detail` 漏传仓库仍静默回退默认仓（与 `stock_ledger` 分裂）；`TRANSACTION_TYPE_LABELS` 与 `_collect_ledger_rows` 未对 `adjust_in_item`/`delete_in_item`/`add_in_item` 标明「入库更正」；`mobile_api_report_stock_ledger` 将 `-2` 入库更正塞进 `out_quantity=2`；Android `InOutDetailReportScreen.kt` 用 `item.quantity < 0` 将负向入库更正标成「出库方向」。
- 根因与同类排查：`native_api.py` 两张报表调用默认 `allow_default=True`；`stock_ledger` 为迁就旧客户端把负向入库更正改写成正数 `out_quantity`。同时按既定口径核查单据写入接口（`inbound`/`outbound`/`stocktake`/`inbound_draft`）：保留现行「有默认仓允许回退、无默认仓拒绝」规则，重点核验选 B 仓不串默认 A 仓与离线队列重放保留原仓。
- 修复：`stock_daily` 与 `in_out_detail` 改用 `resolve_request_warehouse(request.args, allow_default=False)` 统一漏仓返 400「请选择仓库」；`app.py` 补齐 `TRANSACTION_TYPE_LABELS` 入库更正标签并在 `_collect_ledger_rows` 标注 `（入库更正）`；`stock_ledger` 透传原业务方向有符号 `in_quantity`/`out_quantity`（入库更正 `-2` 为 `in_quantity=-2, out_quantity=0`）；Android `StockLedgerReportScreen.kt` 与 `InOutDetailReportScreen.kt` 新增更正展示判定，绝不将入库更正标成出库方向；同步更新 `INVENTORY_TRUTH.md` 行号引用与 `test_stock_report_original_period_20261128.py`。
- 验证：LPAC 隔离实测覆盖 11 月入 10 / 12 月更正为 8（11 月期末 8、入库更正标明「入库更正」且 `out_quantity=0`）与 11 月收 10 / 12 月真退 2（11 月期末 10、12 月退 2），三表漏仓均返 400；单据选 B 仓、同幂等键重放与无默认仓拒单全部通过；Android Kotlin 单测 `Batch2ReportAndDraftContractTest` 验证两张报表更正渲染及离线队列重放严格保留 `WHB`。
- 生效确认：待确认（需后端重启与新版 Android APK 分发后生产生效）。

### BUG-2026-12-03-003: 移动端 AI 入库草稿丢弃用户确认的供应商且缺少同名/未匹配人工留白机制

- 审计编号：AND-DEF-10。修前 `POST /api/mobile/inbound_draft` 与 Android `InboundDraftRequest`/`AiViewModel`/`AiScreens` 均未传递或处理供应商字段，OCR 识别到的供应商在生成草稿瞬间被静默丢弃（`InOrder.supplier_id` 恒为 `None`）。
- 根因与同类排查：前后端入参模型缺少 `supplier_id`/`supplier_name`，且后端无同名/简称多候选/未建档消歧留白策略。与已修微信型号丢行（`AUD-004a/b`）分开独立验收。
- 修复：后端 `InboundDraftRequest` 新增可选 `supplier_id`/`supplier_name`/`supplier`：有效 `supplier_id` 或精确唯一匹配写入 `InOrder.supplier_id`；无效 `supplier_id` 返 400；大小写重名、编码名称冲突、简称多候选或未建档无法唯一匹配时不乱选，`supplier_id` 留空、备注附注原识别供应商名称待人工选择，并在响应透传 `supplier_match_status`、`supplier_candidates` 与 `supplier_message`；Android `InboundDraftModels.kt`/`AiViewModel.kt`/`AiScreens.kt` 自动带出识别供应商、支持核对修改并展示关联/待人工选择提示。
- 验证：LPAC 隔离实测覆盖唯一匹配写入 `supplier_id`、简称多候选与忽略大小写重名返回 `ambiguous` + 候选列表、未建档返回 `unmatched` 保留原名、非法 `supplier_id` 返 400，并单独验收同品名不同规格（`6204`/`6205`）双行保留与零库存变动；Android Kotlin 单测验证 `supplier_name` 序列化。
- 生效确认：待确认（需后端更新与新版 Android APK 分发后生产生效）。

### BUG-2026-12-03-004: 移动端出库接口硬编码覆盖用户备注，未将来源标记与用户备注分离

- 审计编号：AND-DEF-11。修前 `POST /api/outbound` 将 `OutOrder.remark` 硬编码为 `'Android原生端提交'`，直接丢弃调用方提交的用户备注；同类排查发现 `POST /api/mobile/voice_out_draft` 缺少 `remark` 入参，且 `app/routes/mobile.py` 的 `/mobile/api/scan_batch_draft`（`mode='out'`）把用户备注塞进 `purpose` 而把 `remark` 硬编码为 `'手机端扫码提交，待确认'`。
- 根因与修复：三个移动端出库入口统一将来源标记固定记录在 `purpose`（`'Android原生端提交'` / `'语音建单（待确认）'` / `'手机扫码出库（待确认）'`），`remark` 优先保留用户传入备注（trim 截断至 200 字），留空时才写入原默认兜底文案；Android `ScanRequests.kt` 的 `OutboundRequest` 补齐可选 `remark` 字段。
- 验证：LPAC 隔离实测覆盖 `/api/outbound`、`/api/mobile/voice_out_draft` 与 `/mobile/api/scan_batch_draft`（`mode='out'`）均完整保留用户备注且 `purpose` 独立保存来源标记；关联 13 模块回归 113 通过、2 跳过、0 失败；Android Kotlin 单测验证 `OutboundRequest.remark` 序列化。
- 生效确认：待确认（本批未执行生产部署）。

## 已修复并纳入回归 · 采购管理功能审计第二批（2026-12-03）

### BUG-2026-12-03-005: 采购订单有未完成入库草稿仍可关单，且已关闭订单的遗留草稿仍可穿透完成入库

- 审计编号：采购审计 D-04（第二批）。修前 `POST /purchase_order/<id>/close` 未校验是否存在未完成关联采购入库草稿（单单表头或跨单行级关联），直接将采购单置为 `closed`；历史已关闭采购单遗留的未完成入库草稿在单张完成（含 `?force=true`）、批量完成、手机端草稿确认及修改数量时均未被拦，直接增加库存却不改变已关闭状态；采购员关单与仓管同时完成收货并发执行会两边同时返回 200 留下矛盾状态。
- 根因与同类排查：`close_purchase_order` 缺少未完成关联草稿锁前/锁后核对与已完成实收签名比对；各入库完成与数量修改入口未在写锁内复核关联采购订单最新状态。全系统同类排查覆盖 `purchase_order.py`（关单、下推）、`in_order.py`（单张完成、批量完成、明细改数）、`mobile.py`（`mobile_scan_draft_confirm`）、`app.py`（`_create_in_order_from_purchase_order_core` 锁后刷新），并核实 `native_api.py` 原生入库不关联采购订单。
- 修复：`app/services/in_order_completion.py` 新增 `find_pending_in_orders_for_purchase_order`、`get_purchase_order_completed_receipt_signature` 与 `check_purchase_order_not_closed_for_inbound`；`close_purchase_order` 在锁前与写锁内双重阻止存在未完成关联草稿的关单并返回草稿单号列表，同时校验已完成实收签名防 `partial -> partial` 并发双成功；单张完成、批量完成、手机草稿确认与草稿改数统一在写锁内阻断已关闭采购单遗留草稿并提示「请先重新打开采购单后再完成入库」（不自动删草稿、不自动重开采购单）；`purchase_order_detail.html` 延长关单错误提示展示时长。
- 验证：R8 修前基线 `843192934` 上 `tests/test_purchase_audit_batch2_20261203.py` 8 项全失败（实测复现关单 200 与并发双成功矛盾）；修后 LPAC 沙箱 8/8 通过、相邻回归 247 项全通过；独立隔离实例（`http://127.0.0.1:18972`，`batch2_verify.db`）真实 Chrome 实点与多线程 HTTP 并发（`pending`/`partial` 双初态关单 vs 收货互斥 + 保留的 4 组并发回归）全部通过、三账恒等，证据见 `C:/wms_test_tmp/purchase-fix-batch2-20261203/`。
- 生效确认：待确认（含 Jinja 模板改动，生产需重启 WMS 服务生效，未执行生产部署）。

### BUG-2026-12-03-006: 采购工作台、履约分析与采购单汇总卡片未统一区分采购待收与可再下推双口径

- 审计编号：采购审计 D-03 / 全栈复核 AUD-009a 收口（第二批，基于 `bea1bf665` 补全全部遗漏消费点）。修前在两单订 10 和 8、仅建 4 件入库草稿且实收 0 的样本下，AI 聊天「采购工作台」与采购跟进任务仍将扣草稿占用后的 `remaining_qty`（14）输出为「未入库数量合计/剩余数量」，供应商履约分析将未到货数量算成 14，`/ai/purchase_workbench` 顶部缺少全盘「采购待收（18）」与「可再下推（14）」汇总且超收明细将未完成超量草稿误报为「已到超收」，采购单管理顶部卡片仅把 4 件草稿标为「待入库数量」。
- 根因与同类排查：`bea1bf665` 已将补货预测、短交业务依据与 `get_purchase_in_transit` 收口为未完成实收口径，但上述 5 处消费点仍直接读取 `remaining_qty` 或 `PurchaseOrderItem.received_quantity`。本次继续保持 `PurchaseOrderItem.received_quantity` 草稿占用语义不变，防止重复下推。
- 修复：AI 采购工作台与采购跟进任务明确并列展示 `采购待收`（`pending_receipt_qty`）与 `可再下推`（`remaining_qty`）；`/api/ai/purchase_followup_workbench` 与 `ai_purchase_workbench.html` 顶部新增「采购待收」与「可再下推」卡片，待到货/延期明细逐单展示待收与可再下推；`_ai_pf_query_over_receive` 与 `_ai_stage4_supplier_performance_report` 改用 `_purchase_item_effective_received_map` 按已完成实收判定；`purchase_order.html` 顶部卡片主值展示「采购待收（未实收）」并附注「草稿待入库 · 可再下推」（保留原有 `summary['pending_receive_qty']` 键兼容既有测试）；同步 `INVENTORY_TRUTH.md` 行号。
- 验证：LPAC 隔离回归与真实 Chrome 截屏（`01_purchase_order_list_18_and_14.png`、`02_ai_replenishment_18.png`、`03_ai_purchase_workbench_18_and_14.png`）核验两单 10+8/4 件草稿原样本在补货预测、首页待办、采购单列表、采购到货 AI 工作台、AI 聊天采购工作台与供应商履约分析统一呈现待收 18、可再下推 14、短交 0、超收 0；尝试超可下推量再下推 7 件被 400 拦截；退货后订单毛收 4 / 报表净收 2 / 退货 2 / 可再下推 6 口径保持独立清晰。
- 生效确认：待确认（含 Jinja 模板改动，生产需重启 WMS 服务生效，未执行生产部署）。

## 已修复并纳入回归 · Android 原生 APP 现场专项审计第三批（2026-12-03）

本批按已拍板顺序完成第三批 Android 客户端专项修复，优先落地三态清晰区分（`AND-DEF-09`）、按角色与真实 AI 灰度显隐入口（`AND-DEF-08`，不扩权）以及同服务器同名重建账号草稿归属隔离与旧草稿安全迁移（`AND-DEF-12`）；`AND-DEF-05`（连续扫码去重）按指示保持 `ScannerDialog.kt` 未改，留待真机实测「镜头停留 2 秒」与「连续扫两件同码实物」后再定。本批未执行生产部署、生产服务重启与 APK 分发。

### BUG-2026-12-03-007: Android 扫码提交未在界面上清晰区分「已过账有单号」「已保存草稿」「已暂存手机待同步」三态

- 审计编号：AND-DEF-09。修前客户端虽已区分离线入队与暂存失败并有 `PendingSyncBanner`，但断网入队借用 `ScanUiState.success` 走短提示且文案仅写「已暂存，联网后自动提交」，在线成功仅写「入库成功/出库成功」，AI 草稿卡片仅写「草稿已创建」，现场易混淆是否已经真正过账。
- 根因与修复：实核断网入队、联网补传、暂存失败与在线过账/建草稿路径后精准收敛提示语义：`WmsRepository.OfflineQueuedException` 与 `PendingSyncBanner` 明确写明「已暂存手机，尚待同步（尚未过账）」；`OfflineQueueManager.buildSummary` 明确区分为「已同步过账 N 条离线记录」与「仍暂存本机（未过账）待处理」；`ScanViewModel` 新增独立状态字段 `offlineQueuedNotice` 与 `clearOfflineQueuedNotice()`，在线过账写明「已过账（入库单号/出库单号: ...）」、盘点写明「已挂盘点批次（扫码单号: ...）」，断网入队置 `success = null` 并写入 `offlineQueuedNotice`；`ScanScreens.kt` 三页以 `SnackbarDuration.Long` 独立展示待同步提示并将打印弹窗标题改为「已过账，单据已生成」；`AiScreens.kt` 将草稿生成卡片标题改为「已保存草稿（未过账）」。
- 验证：静态契约测试 `tests/test_android_audit_batch3_20261203.py` 与新增 Robolectric/Compose 单元测试 `Batch3UxCapabilitiesAndDraftTest` 覆盖 `OfflineQueuedException` 文案、`PendingSyncBanner` 渲染及 `OfflineQueueManager.doSync()` 联网补传后「已同步过账 1 条」提示；真机断网/切网与暂存失败交互列为真机待验项。
- 生效确认：待确认（需新版 Android APK 构建与分发后生效，本批未执行生产部署或分发）。

### BUG-2026-12-03-008: Android 首页与底部导航未按账号角色及服务端真实 AI 灰度显隐入口

- 审计编号：AND-DEF-08。修前 `finance`/`viewer`/`purchase`/`production` 等非仓管账号在首页和底部导航仍可见无权使用的入库/盘点/盘点记录卡片，且在 AI 灰度保持 `admin_only` 时，仓管等非管理员仍能点击 AI 识单、识物与助手入口并在提交后遭遇 HTTP 403。
- 根因与修复：坚守「不为消除 403 而扩大后端授权」红线，后端 `app/routes/native_api.py` 新增只读评估函数 `_mobile_media_capability_allowed`（与 `mobile_ai_access._media_access_error` 同源）与 `_mobile_user_capabilities`，在 `POST /api/login` 与 `GET /api/mobile/profile` 响应 `data` 补充 `capabilities`；Android `LoginData.kt`/`WmsApiService.kt`/`WmsRepository.kt`/`AuthViewModel.kt` 持久化并在会话恢复后静默刷新 `capabilities`；`NavGraph.kt` 新增 `MobileCapabilities.resolve` 与 `canDirectInboundForRole`，对非 `admin`/`warehouse` 隐藏入库与出库底栏 Tab 并补齐 `Screen.Inbound`/`Screen.Stocktake` 路由守卫；`HomeScreen.kt` 按 `MobileCapabilities` 动态过滤首页三大区块卡片及顶部今日出入库点击目标（保留 `role` 为空默认全显以兼容既有 UI 基线测试）。
- 验证：LPAC 断网沙箱 `tests/test_android_audit_batch3_20261203.py` 覆盖 6 角色 × `admin_only`/`all` 双灰度验证登录与个人中心 `capabilities` 一致，且实测 `admin_only` 下仓管调用 `/api/mobile/assistant_chat` 与 `/api/mobile/voice_out_draft` 仍严格返 403（零扩权）；Android 单测 `Batch3UxCapabilitiesAndDraftTest` 验证 `warehouse`（`admin_only`）、`finance` 与 `purchase`（`all`）三类入口显隐；真机实装交互列为真机待验项。
- 生效确认：待确认（需后端更新重启与新版 Android APK 分发后生产生效，本批未执行生产部署）。

### BUG-2026-12-03-009: Android 编辑草稿键未绑定稳定 userId，同服务器重建同名账号可能串读前任未提交草稿

- 审计编号：AND-DEF-12。核实原有 `editDraftKey()` 虽已包含服务器地址（更正原审计报告表述），但仅以 `(server, username, operation)` 生成键而未像 `stocktakeDraftKey()` 那样纳入稳定 `userId`；若同服务器删除旧账号并重建同名新账号，新账号登录将命中同一草稿键并恢复前任未提交入/出库清单。
- 根因与修复：`WmsRepository.kt` 将 `editDraftKey(operation)` 升级为存在稳定 `userId` 时使用 `listOf(server, "uid:$stableUserId", operation)`（仍保留 `scan_edit_` 前缀；无 `userId` 时回退 `username` 兼容既有测试），并新增 `legacyUsernameEditDraftKey` 与 `migrateLegacyEditDraftIfOwned`：老版本升级用户首次恢复时一次性将旧 `username` 键草稿迁移至 `uid:$stableUserId` 并通过 `${legacyKey}_owner` 锁定归属，防止后续同名重建新 `userId` 认领；`ScanViewModel.restoreEditDraft` 读取前先执行安全迁移。
- 验证：静态契约测试 `tests/test_android_audit_batch3_20261203.py`、`tests/test_bug_2026_09_13_020_edit_draft.py` 及新增 Robolectric 单测 `Batch3UxCapabilitiesAndDraftTest` 验证 `uid=5` 老草稿一次性恢复迁移与旧键清理，并证实同服务器重建同名 `uid=9` 账号草稿键完全隔离且无法认领旧草稿；真机冷启动恢复列为真机待验项。
- 生效确认：待确认（需新版 Android APK 构建与分发后生效，本批未执行生产部署或分发）。

## 已修复并纳入回归 · 采购管理功能审计第三批（2026-12-03）

### BUG-2026-12-03-010: 采购订单与采购申请负单价被静默改写、停用物料可建采购申请且人工终结申请仍可继续转单

- 审计编号：采购审计 D-06（第三批）。修前采购订单与采购申请（含 Excel 导入）传入负单价时经 `parse_float_value` 静默回退为物料默认价或 0 并返回 200 落库；停用物料在采购申请新增页未过滤且 `POST /purchase_request/add` 放行落库；人工点击「完成」终结（`status='completed'`）的采购申请仍可调用 `create_purchase_order` 继续生成新采购单。
- 根因与同类排查：`parse_float_value` 遇负数返回默认值，导致 `purchase_order.py` 与 `purchase_request.py` 的保存及导入路径静默吞掉负价；`purchase_request.py` 缺少停用物料计数拦截；`create_purchase_order_from_request` 与 `purchase_request_detail.html` 将 `completed` 与 `approved` 一并放行。全系统同类排查覆盖采购单/采购申请手工保存、编辑、导入、前端表单与详情下推入口，核实合法分批转单仅在 `approved` 状态按行核对 `remaining_to_order` 推进，并保留既有全量下推后零新建的契约。
- 修复：`app/utils.py` 新增 `parse_non_negative_price`（空值按默认、零价合法保留 `0.0`、负价与非有限数返 400 报错）；`purchase_order.py` 与 `purchase_request.py` 的保存与导入统一接入，并在 `purchase_request_add.html` 增加前端负预估单价校验；`purchase_request_add_page` 过滤停用物料，`add_purchase_request` 参照 `purchase_order.py` 拦截新增停用物料行；`create_purchase_order_from_request` 收紧为仅允许 `approved`（加锁亦仅锁 `approved`），明确拒绝人工终结的 `completed` 申请并保留合法分批按行剩余量校验；`purchase_request_detail.html` 对 `completed` 申请隐藏下推控件。
- 验证：R8 修前基线 `7cb5586ba`（等价基线 `81aa9e533`）上 `tests/test_purchase_audit_batch3_20261203.py` 对应 3 项用例全失败；修后 LPAC 断网沙箱与独立隔离 Chrome 实测确认采购单/申请及导入的空价、零价、负价三态准确、停用物料禁请购、人工终结禁转单、已审批申请分批转 4 件 → 超量 7 件拒 400 → 补转 6 件成功且已全转后零新建；相邻 10 个测试文件 161 项全绿。
- 生效确认：待确认（含 Jinja 模板改动，生产需重启 WMS 服务生效，未执行生产部署）。

### BUG-2026-12-03-011: 采购申请、采购订单与采购入库三路导入遇错编码静默新建无名称无单位物料

- 审计编号：采购审计 D-07（第三批）。修前在采购申请、采购订单、采购入库三类 Excel 导入中填入系统不存在的错编码（如 `NO-SUCH-MAT-999`、`NO-SUCH-MAT-888`、`BAD-MAT-777`）且无名称无单位时，三条入口均返回 200 静默建出「名称=编码、无单位、单价=0」的垃圾物料并建单。
- 根因与同类排查：三条导入路由在落库循环中直接调用 `_find_or_create_material` 或构造 `Material(code=..., name=material_name or material_code)`，缺乏导入前只读未知编码预检与人工确认闸门。全系统同类排查覆盖 `purchase_request.py`、`purchase_order.py`、`batch_import.py`（`/import/in_order`）及四个前端导入入口（`purchase_request.html`、`purchase_order.html`、`in_order.html`/`in-order-list.js`、`batch_import.html`），并核对既有 `test_p0_batch_import_in_order_batch_expiry.py` 与 4 组 Node VM 传输测试契约。
- 修复：新增 `app/services/import_material_guard.py` 提供 `inspect_import_unknown_materials`（复用唯一判重函数 `find_material_by_name_spec_brand`）与 `build_unknown_materials_confirm_response`；三路后端支持 `preview=1` 只读预览与默认拦截（返回 HTTP 400 `UNKNOWN_MATERIALS_REQUIRE_CONFIRM` + 逐行未知编码清单，零建单零建垃圾物料；入库单接口同时在网页端带 `strict_unknown_material_check=1` 拦截全部未知编码、老直调接口按独立合法名称保持向后兼容），显式传 `confirm_create_materials=1` 时保留合法自动建档流程，绝不自动清理历史物料；`app/static/js/app.js` 新增共享预览确认弹窗 `WMS.handleImportUnknownMaterialsConfirm`（逐行表列未知编码与缺失字段、默认推荐取消修正、勾选确认后方允许自动建档导入）并接入四个网页导入入口。
- 验证：R8 修前复现及修后 LPAC 沙箱全通过；真实 Chrome 截屏（`01_d07_unknown_material_preview_modal.png`）实测选择含 `NO-SUCH-MAT-999` 的 `.xlsx` 弹出逐行预览框，默认取消零建单零建垃圾料，勾选确认后成功建档且历史物料 `B3-HIST-OLD` 完好保留。
- 生效确认：待确认（含前端脚本与 Jinja 模板改动，生产需重启 WMS 服务生效，未执行生产部署）。

### BUG-2026-12-03-012: 无写权限角色访问采购相关新增页误显保存/导入/加行按钮，且入出库打印路由 Web 会话漏校角色矩阵

- 审计编号：采购审计 D-08（第三批）。修前非 `admin`/`purchase` 角色访问 `/purchase_request/add`（及 `/edit`）时误显全局「新增/保存/导入/导入导出模板」与「添加物料」按钮；`warehouse`/`finance` 访问 `/purchase_order/add`、`production`/`finance` 访问 `/in_order/add`、`finance` 访问 `/out_order/add?type=purchase_return` 时仍渲染 `.tplus-toolbar` 写工具栏；同时 `/in_order/<id>/print` 与 `/out_order/<id>/print` 仅挂 `@print_token_or_login_required` 而未对 Web 登录态执行既有详情/打印角色矩阵（`viewer`/`manager`/`user` 可绕过详情 403 直访打印页）。
- 根因与同类排查：按用户要求拆成「谁能导出」「能看哪些金额」「无写权限新增页是否显写按钮」三项核查：既有测试 `test_toolbar_role_visibility.py` 明确要求多类只读账号可访问 `/purchase_request/export`，故保持现有导出矩阵不变，新增金额限制单列待确认；对 4 个新增页模板与 `print_token_or_login_required` 进行全角色矩阵排查。
- 修复：`purchase_request_add.html` 补齐 `can_manage_purchase_request`、`wms-no-global-actionbar`、只读提示、`<fieldset disabled>` 并按写权限显隐顶部保存与 `.tplus-toolbar`；`purchase_order_add.html`、`in_order_add.html`、`out_order_add.html` 将 `.tplus-toolbar` 包入对应写权限分支；`app/utils.py` 为 `print_token_or_login_required` 增加可选 `roles` 参数（保留 `ptoken` 打印代理免登绑定机制，Web 登录态对齐 `@require_role` 矩阵），并在 `/in_order/<id>/print` 与 `/out_order/<id>/print` 传入现有角色矩阵 `('warehouse', 'finance', 'purchase', 'production', 'sales')`。
- 验证：LPAC 沙箱新测试及 `test_toolbar_role_visibility.py`、`test_purchase_order_read_permissions.py`、`test_archive_purchase_menu_permissions.py`、`test_inventory_audit_permissions.py`、`test_finance_role_readonly.py`、`test_bug_2026_08_24_002_ptoken_resource_binding.py` 全部通过（201 通过 / 2 跳过 / 0 失败）；真实 Chrome 截屏（`02_d08_finance_pr_add_readonly.png`）及 9 角色 HTTP 矩阵验证通过。
- 生效确认：待确认（含 Jinja 模板改动，生产需重启 WMS 服务生效，未执行生产部署；新增金额限制另行确认）。

### BUG-2026-12-03-013: 采购执行表与采购申请导出/打印泄露英文状态，且执行表内置模板缓存导致开启价格维度后仍缺价格列

- 审计编号：采购审计 D-09（第三批）。修前 `purchase_order_execution` 导出的 Excel 与打印预览状态列输出英文 `closed`/`partial`，`/purchase_request/export` 输出英文 `approved`；且在 `price_dimension_enabled='0'` 触发首次内置模板缓存后，再切换 `price_dimension_enabled='1'` 导出 `/print_excel` 或查看 `/print_preview` 仍复用旧无价格列静态模板，导致页面 API 有价格而 Excel/打印预览缺单价与金额列。
- 根因与同类排查：`app/app.py` 的 `STATUS_LABELS` 仅含 5 个基础状态，缺失 `partial`/`closed`/`approved`/`rejected` 等采购与通用状态；`app/doc_print_excel.py` 的 `_dynamic_report_template` 与 `_report_builtin_abspath` 遗漏 `purchase_order_execution`、`supplier_purchase_summary`、`material_purchase_summary` 的 `price`/`quantity` 双变体动态内置模板分支。`price_dimension_enabled` 是否新增 `/system_settings` 网页入口按指示单列，不并入本批报表修复。
- 修复：在 `app/app.py` 的 `STATUS_LABELS` 补齐 `partial`（部分入库）、`closed`（已关闭）、`approved`（已审批）、`rejected`（已驳回）等中文映射（保留 JSON API 原始英文状态码不变），同步更新 `INVENTORY_TRUTH.md` 3 处行号引用；`app/routes/export.py` 采购申请导出同步中文化状态与紧急程度；`app/doc_print_excel.py` 为采购执行表及同族供应商/物料采购汇总表补齐 `default`/`price`/`quantity` 动态模板识别与 `price`/`quantity` 独立内置模板路径。
- 验证：R8 修前复现及修后 LPAC 沙箱全通过；真实 Chrome 截屏（`03_d09_price_off_page.png`、`04_d09_price_on_page.png`、`04_d09_price_on_print_preview.png`、`05_d09_price_off_again_page.png`）与实际下载 `.xlsx`（`?export=excel` 及 `/print_excel`）对照同一订单 `PO26120005` 证明：关→开→关三态切换下页面、直接 Excel、模板打印 Excel、打印预览四端价格列与金额（11.30 / 113.00 / 45.20 / 67.80）及中文状态（部分入库/已关闭/已审批/已完成/待处理）完全一致，JSON API 保持原英文状态码。证据见 `C:/wms_test_tmp/purchase-fix-batch3-20261203/`。
- 生效确认：待确认（生产需重启 WMS 服务生效，未执行生产部署；是否新增价格开关网页设置入口单列待确认）。

## 已修复并纳入回归 · Android 现场审计单据版本（2026-12-03）

### BUG-2026-12-03-014: 入出库完成再反提交会恢复旧页面的确认版本

- 审计编号：AND-DEF-21。手机网页和电脑共用的修订指纹只依赖可恢复的头行内容，完成、反提交后旧确认页再次有效。
- 修复及同类排查：将单据事务内的最新审计序号纳入修订指纹，草稿保存也递进版本。批量预取每单审计序号，覆盖 H5 确认、电脑单张及批量版本检查、委外收发、采购申请、采购与委外状态变更和原生单据只读版本。沿用已有审计表。
- 回归：隔离 LPAC 的旧实现分别命中 4 项收发与保存往返、4 项其他单据状态往返；修后 11 个模块 138 项通过。入库和出库均验证旧确认被拒、原仓余额及流水不动、刷新后允许完成。证据目录 C:/wms_test_tmp/and_def_21_repair_3ea7d61/。
- 生效确认：待确认（生产服务、生产库与 APK 均未操作）。

## 已修复并纳入回归 · Android 现场作业（2026-12-03）

### BUG-2026-12-03-015: 收发或盘点提交后丢回包时误报尚未过账

- 审计编号：AND-DEF-22。按连接与请求发出阶段区分未送出和结果待核；补传沿用原账户、仓与请求键。
- 同类范围：提交阶段、入出库单与盘点记录、Room 重放、暂存失败。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-016: 队列清空后无法查到补传的单号和结果

- 审计编号：AND-DEF-23。回执随账户实例与服务器分区，保留最近二十条。取得单号并保存回执后移除队列行，盘点与收发分别显示结果。
- 同类范围：入出库、扫码盘点、队列重试、账号切换、结果详情。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-017: 从首页进入空作业会丢失所选仓库

- 审计编号：AND-DEF-24。沿用首页当前仓。恢复清单时带回草稿原仓并明确提示，已有明细时锁仓，可保存或清空。
- 同类范围：首页、底部导航、查询返回、已有草稿、会话内切仓。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-018: 未知或停用条码先被计入成功明细

- 审计编号：AND-DEF-25。查询状态及有效历史盘点行，确认物料后再计入；离线未验证单独提示。允许登记停用物料的实际期初余额。
- 同类范围：相机回调、手输、批量、识物预填、期初、既有盘点行。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-019: 分卡板盘点重复扣减同一个冻结数

- 审计编号：AND-DEF-26。每张扫码记录显示本卡板实盘，按批次和物料合计后算一次差异；未盘齐以及调整撤回分别显示。
- 同类范围：原生列表、明细、电脑批次汇总及调整状态。优先显示整批调整；没有整批调整时，仅对应扫码记录显示其历史调整草稿。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-020: 出入库明细按操作日显示更正

- 审计编号：AND-DEF-27。界面分别标明业务日期与操作时间，更正沿用原业务日。
- 同类范围：明细响应、Kotlin DTO、列表及跨月样本。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-021: 采购退货对方被标为领料部门

- 审计编号：AND-DEF-28。出库头按业务类型提供往来方名称和类型，department 只传实际部门。
- 同类范围：采购退货、销售出库、领料出库、其他出库及旧客户端。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-022: 盘点识物子入口绕过首页能力显示

- 审计编号：AND-DEF-29。盘点页、导航与子路由共同使用服务端能力，回前台和收到当前会话 403 时重新读取个人能力；旧请求尚未结束时保留一次后续刷新，按会话代际区分。
- 同类范围：首页、盘点识物、语音、识单、助手、能力缓存与换号。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-023: 识别入库草稿确认保存未核对灰度

- 审计编号：AND-DEF-30。保存与展示共用当前角色、识别灰度及草稿开关，服务端在处理或复用回执前重新校验。
- 同类范围：识别草稿、OCR、Excel、语音和手工制单。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-024: 只读角色可见档案上传、删除和打印按钮

- 审计编号：AND-DEF-31。服务端分别下发档案图片写入和打印能力，详情按实时能力显示按钮；预览保留。
- 同类范围：图库、空状态、长按与打印入口、六个角色。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-025: 库存查询漏传仓库时返回默认仓数量

- 审计编号：AND-DEF-32。库存查询、期初明细、预警、日报及看板的库存读操作要求显式仓库，保留单据写入约定。
- 同类范围：各报告、单据列表和详情、选项查询及写入解析器。看板原有全仓筛选显式传 `all`，漏传仓库返回 400。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-026: 相同 Android 版本编号可发布不同文件

- 审计编号：AND-DEF-33。候选登记与晋级核对版本编号及 APK SHA-256；客户端识别同号冲突。82、83、84 号版本仅验收构建，均保留分发。
- 同类范围：候选、独立发布、latest、stable、工作流及 Android 更新判断。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。
- 2026-12-17 发布复验。手动构建 50005821011 重建 Android 3.10.2（128）得到不同摘要，既有防覆盖校验正确拒绝。保留 v128 原绑定，改用 3.10.3（129）及 WMS 2026.12.358。已排查构建、候选摘要登记、推送和定时任务、稳定通道及客户端版本检查。补充 workflow_dispatch 同号异包拒绝写入的回归，旧版有 2 项版本断言失败，新版 71 项及 75 个子用例通过。生效确认以同提交的远端构建、摘要标签和通道记录为准，未执行真机安装。

### BUG-2026-12-03-027: 清理无业务历史且已登录的停用账号时报错

- 审计编号：AND-DEF-34。检查历史业务后在同一事务中撤销该账号令牌；保留具有历史单据或业务回执的账号。
- 同类范围：无令牌、有令牌、历史单据、旧 bearer、同名重建。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-028: 最后确认页无法逐行核对物料

- 审计编号：AND-DEF-35。收、发、盘点确认可查看编码、规格、数量、单位，零实盘明确显示。
- 同类范围：单行、多行、同名异规、盘零及大字体。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-029: 关闭库位时把仓库名当作实际库位显示

- 审计编号：AND-DEF-36。报表区分仓库与实际库位，按管理开关展示；启用库位的流水写入真实库位。
- 同类范围：出入明细、台账、启用与关闭库位、旧流水。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-030: 出库现场备注与来源混用

- 审计编号：AND-DEF-37。普通出库可填写备注；编辑恢复及重放保留原值。无备注时留空，来源保存在用途字段。
- 同类范围：普通出库、离线、语音草稿、手机网页扫码收发。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-031: 同名重建账号可能领取归属无法证明的历史本机记录

- 审计编号：身份迁移线索（〇-4）。服务端下发账号实例，客户端区分服务器与实例，旧用户名或数字 ID 单独保留，无法核实的记录由人工处置。
- 同类范围：编辑草稿、待确认请求和 Room 离线行分别验证；同一账号重新登录及补传回执。
- 生效确认：待确认。隔离证据和真机待验项目见本轮专项报告。

### BUG-2026-12-03-032: 返回扫码盘点单后重新读取库位设置会改写卡板区域

- 关联审计：AND-DEF-25、26 的识物盘点与分卡板明细复验。已选 A 仓、盘点单 11、区域 AREA-7，识物加入 3 件后返回；关闭库位管理的配置回包能清空区域及已录明细的区域。
- 修复：盘点按各行保留实盘区域。普通出入库沿用整单库位规则，关闭库位管理时清理其库位。
- 验证：核对返回原仓原单、手填区域、原行数量及不同卡板的区域；两张卡板按原区域挂到同一盘点单的事务使用隔离库验证。
- 生效确认：待确认。手机实机与生产未验。

### BUG-2026-12-03-033: 手机检查更新遇到连接关闭后只能反复重试

- 现场证据。20:18 手机截图显示 3.9.57（81），提示“更新未完成：connection closed”。当时公开稳定版也为 81。用这版更新代码模拟查询连接关闭，重现相同提示。截图无法定位关闭连接的具体网络节点。
- 与 BUG-2026-11-15-008 的关系。旧修复使用静态清单避开 GitHub 匿名 API 限流，81 已含该修复。静态清单、备用 API 及候选 APK 仍依赖 GitHub。官网安装入口当时提供 3.9.45（69）。
- 修复。3.9.61 在远端更新查询或下载中断时可访问 WMS 官网的稳定清单和按摘要存储的 APK。继续核对完整提交、版本、包名、长度、摘要和签名。失败时可读到中文提示并打开官网手动下载。
- 回归。覆盖版本发现中断、下载时断流、拒绝错误的包和更新来源，以及“我的”页面的重试与手动下载。发布时从两个公开入口分别核对实际 APK。
- 生效确认。发布版本和公网回执保存在本轮发布证据目录。截图中的手机需要实际安装后才能验证该设备的更新结果。

### BUG-2026-12-03-034: 手机作业页面说明重复，常用操作难找

- 现场证据。“我的”截图中的“用于连续扫码时的操作反馈”和两个“区分成功与失败”占用整行。首页三个业务分组初次全部展开。收发与盘点页的页头、空清单和操作按钮重复说明录入方式。
- 修复。首页优先显示当前仓、待处理和常用作业。扫码页保留仓库、物料、数量和主要按钮，填过的选填信息才显示摘要。盘点、期初、报表、档案和识别页面按具体操作保留所需信息。“我的”把版本与更新放在一起，声音和震动各占一行。
- 回归。逐项核对原生导航、角色入口、确认明细、数量修改、状态提示、字号放大和折叠后重新进入。覆盖范围按发布回执中的 Compose 和设备证据区分。
- 生效确认。3.9.61 仅生成候选包，台账回归未通过；同批界面改动随 3.9.63 一起验收。手机安装情况以设备显示版本为准。

### BUG-2026-12-03-035: 安卓查库存切仓时旧列表可能显示在新仓下

- 现场。使用人反馈在手机「查库存」切仓后数量或结果不对。截图显示项目仓、“全部”、1833 条和零库存物料。该计数包含符合条件的物料档案，无法单凭该图核对现场余额。
- 根因。换仓只在旧列表已加载完成时重新请求。旧仓第一页在途时，清空操作未使旧请求失效，返回的数据仍能回填。翻页、数量汇总和截止时间也需要随查询上下文清理。
- 修复。切仓先使旧请求失效，再按新仓查询；列表与详情使用所选仓。选择仓库即加载本仓全部物料（含本仓领完、已登记期初或有库位行的零余额）。旧接口从全公司档案分页；现统一按本仓库存记录限定候选、数量、排序、筛选与分页。仅其他仓有记录、仅建档或误收后已完全冲回且无其他本仓依据的物料不会混入。查询物料档案单独进入。
- 回归。隔离接口按 A→B→A 核对同一物料，两仓余额分别为 2 和 13。Android 回归覆盖旧仓首页和下一页迟到、用户手选条件、当前仓列表及单料详情。生产手机安装后的现场结果由使用人核对。
- 生效确认。3.9.63 原生页面和 2026.12.40 后端分别按正式更新通道及线上健康响应核对。现场手机安装情况待设备确认。

### BUG-2026-12-06-001: 手机端入库/出库手动添加物料弹窗及同类数量步进器按钮与输入框未对齐

- 现场证据：用户反馈手机 WMS Android App 入库与出库「手动添加」物料弹窗中，数量行左右 `-`、`+` 按钮与「数量」输入框未垂直对齐（按钮明显偏下），且中间提示语“数量必须大于 0，支持小数”被挤成两行。
- 根因：两层叠加。① `ScanScreenBase.kt` 与 `OpeningStockScreen.kt` 手动添加弹窗将 `supportingText` 放在 `OutlinedTextField` 内部，在窄弹窗下被左右按钮挤压折行并将输入框底部向下撑高 ~43dp（1.5x 大字号下 ~98dp），导致 `Row(Alignment.CenterVertically)` 把按钮拉到整个含提示区域的中心而明显偏下；② Material 3 带浮动 `label` 的 `OutlinedTextField` 顶部固定保留 `8.dp` 标签溢出区（`OutlinedTextFieldTopPadding`），无顶边距补偿时按钮中心会相对边框中心偏上 `4.dp`。
- 同类点已排查：全仓库排查 Android 全部页面及移动端网页（`mobile_*.html`）。共确认 5 处同根因消费点并同步修复：`ScanScreenBase.kt`（入库/出库/盘点共用手动添加弹窗）、`OpeningStockScreen.kt`（期初手动添加弹窗、编辑已建账明细弹窗、修改数量弹窗共 3 处）与 `AiScreens.kt`（识物盘点实盘数量步进器）。其余 `ScanQuantityStepper.kt`（48dp 等高 `Surface + BasicTextField`）、各报表/档案/AI 聊天搜索行（仅 `placeholder` 无 `label`/`supportingText`）及 H5 移动端模板均无此问题。
- 修复：在 `WmsComponents.kt` 新增 `QuantityStepperButtonTopOffset = 8.dp` 与 `QuantityStepperSupportingText` 全宽提示组件；将 `ScanScreenBase.kt`、`OpeningStockScreen.kt` 手动添加弹窗的提示/错误文案移出 `OutlinedTextField` 至步进器行下方全宽显示，并给全部 5 处步进器的 `-`/`+` 按钮前置 `.padding(top = QuantityStepperButtonTopOffset)`（保持 `48.dp` 触控尺寸），使按钮视觉中心在任意系统字体缩放下严格对齐输入框边框中心。同步升版至 `v3.9.84 (108)` / `2026.12.72`。
- 回归：新增 Android Robolectric 真实渲染几何单测 `NativeManualQuantityStepperAlignmentTest`（覆盖 `ScanScreenBase` 默认/1.5x 字号、`OpeningStockScreen` 手动添加及 `AiScreens` 识物盘点，断言左右按钮与输入框边框中心偏差 ≤ 1dp 且提示在输入框下方独立成行）与 Python 静态契约测试 `tests/test_bug_2026_12_06_001_android_stepper_alignment.py`；已完成 R8 文件备份法回退验证（回退后 Python 2 项失败、Android 几何单测 4/4 失败，恢复后全绿）。
- 生效确认：待确认（待推送目标 SHA 的完整 CI 及新 APK 安装到现场手机后核验）。

### BUG-2026-12-09-001: 全系统报表深度审计批次 1——权限补齐、价格维度模板打印 500 崩溃与遗留打印路由混账修复

- 根因：全系统报表审计发现多处高危权限穿透、价格维度脱敏遗漏及打印导出错位：① 销售 18 个报表/工作台/导出/打印路由、`/subcontract/progress`、`/export/after_sale_out` 仅挂 `@login_required` 缺 `@require_role`；② 关闭 `price_dimension_enabled=0` 时，自定义模板含金额占位符在 `report_print_preview` 被校验阻断、在 `report_print_excel` 抛未捕获 `PrintFieldError` 返回 HTTP 500，且 `inventory`/`inventory_analysis`/`summary`/`requisition`、销售模板打印预览/Excel 及仪表盘入库/领料与 6 个月柱状图仍泄露金额；③ `report_print_preview` 漏掉 `requisition_detail`/`other_out_detail` 分单位合计、`report_print_excel` 漏掉盘点报表 `check` 中文状态翻译、销售 `outflow` 打印状态误用销售订单状态表输出英文；④ 遗留 `/report/inout/print` 裸调用将销售出库/其他出库/采购退货出库混入「领料统计」Sheet；遗留 `/report/stock/print` 走 `render_table_excel_print` 旧分支遇改名 Sheet 静默导出 0 行且绕过校验；⑤ 报表中心 `report.html` 对 `ledger` 直出导出必触发 400，对采购 4 表直导按单默认仓与预览公司口径不一致。
- 同类点已排查：覆盖 PC Web 报表路由（`app/routes/report.py`、`app/routes/sales.py`、`app/routes/subcontract.py`、`app/routes/export.py`）、打印预览与 Excel 填充引擎（`app/services/report_print_preview.py`、`app/services/sales_report_print.py`、`app/services/stock_print_preview.py`、`app/doc_print_excel.py`）、仪表盘与报表中心模板（`app/templates/report.html`、`app/templates/report_dashboard.html`）及 `_requisition_columns`。保留 `/purchase_request/export`（`test_purchase_audit_batch3_20261203`）、`/export/after_sale_out` 价格字段（`test_after_sale_print_history_20261113`）及 `/sales/reconciliation/export` 金额字段（`test_sales_audit_20261202_fixes`）等既有锁死测试契约；未改动其余批次范围。
- 修复：① 补齐销售 18 路由 `@require_role('warehouse', 'sales', 'finance', 'viewer')`、`/subcontract/progress` `@require_role('warehouse', 'production', 'finance', 'viewer')`、`/export/after_sale_out` `@require_role('warehouse', 'sales', 'finance')`；② 抽离共享 `strip_price_placeholders_from_sheet`，在 `build_report_print_preview`、`render_report_excel_print`、`render_sales_report_excel`、`build_stock_excel_print` 统一按全字段白名单校验模板、关闭价格维度时隐藏数据列并剥离价格占位符，`report_print_excel` 捕获 `PrintFieldError` 返回 400 且统一按 `type=='status'` 翻译状态；③ 补齐 `requisition_detail`/`other_out_detail` 预览分单位合计、`outflow` 打印中文状态、`/report/stock/print_preview` 查询范围，`_requisition_columns` 补 `type='money'`；④ `/report/inout/print` 对 `kind=='out_order'` 默认应用 `OutOrder.requisition_filter()`；`/report/stock/print` 废除 `render_table_excel_print` 旧分支统一走 `build_stock_excel_print`；⑤ `report_dashboard.html` 与 `report_dashboard_ai_insights` 完整响应 `price_dimension_enabled`；`report.html` 禁用台账直导并将采购 4 表直导改为 `warehouse_id=0`。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.126`。
- 回归：新增 `tests/test_report_audit_batch1_20261209.py`（含 A9 单测 `test_strip_price_placeholders_from_sheet`、Part A AST/模板契约及 Part B 隔离端到端集成用例）；本地通过 `py_compile`、Jinja2 解析、`scripts/lint_wms_rules.py`（0 违规）、`test_inventory_truth_line_refs.py`（23/23）及 R8 文件备份法回退验证（回退 3 failed → 恢复 3 passed）；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` / `Android APK Build` 验收。
- 生效确认：目标 SHA `f75efd9b1e8991feddf324610cf8c0585a70ba26` 三工作流 CI 全绿已验收，生产重启核验待确认。

### BUG-2026-12-09-002: 全系统报表深度审计批次 2——库存核心报表、本仓预警范围、月报台账、呆滞料、周转率、盘点、期初进度与仪表盘统一修复

- 根因：全系统报表审计批次 2 发现库存域多处口径漂移、逻辑失效与大库风险：① 电脑首页 `/` 单仓预警未做本仓业务范围过滤，与 `/alert` 和手机端预警列表计数打架；PC `/alert` 与手机端原各自维护的本仓范围判定仅检查 `total > 0` 与裸 `out` 流水，既漏报负库存和历史 `warehouse_id IS NULL` 流水，又把误录出库后已反提交的物料误判为“真用光”，且忽略 `requisition`/`subcontract_issue`/`after_sale_out`/`transfer_out`/`adjustment_out`；② 库存台账（`ledger`）未禁排序，点击表头或传 `sort_field` 会打乱时间顺序、把「期初结存」和「本期合计」排入流水中间并破坏逐笔累计结存；③ 仓库月报（`warehouse_monthly`）缺原价时把整行 `in_amount`/`out_amount` 置空导致已核实单据金额丢失，且 `warehouse_monthly`/`material_movement` 未纳入 SQLite 快照读；④ 呆滞料分析（`inventory_analysis`）缺 `revert_transfer_in`/`revert_transfer_out`/`delete_in_item`/`adjust_in_item`/`add_in_item` 冲回排除导致错单更正洗白呆滞天数，`_abc_classes` 未过滤负库存导致负金额拉低总资金分母使 ABC 分类崩坏，前端 `report_view.html` 缺 `hide_zero` 复选框；⑤ 库存周转率（`inventory_turnover`）未防护负期初/负期末/负发出；⑥ 盘点报表（`check`）将老版本已完成无差异历史行（`counted_at` 为空）误判为“未盘/待盘齐”；⑦ 期初建账进度（`/opening_stock/progress`）用 `Material.id.notin_(built_material_ids)` 会在大库触发 SQLite 绑定变量上限 500 崩溃；⑧ 库存查询（`/stock_query`）分类筛选仅等值匹配不支持父分类下钻及未分类、行高亮漏掉 `reorder_point`（danger 档）且缺安全库存列；报表仪表盘存在浮点残渣、中文/英文「Uncategorized」混杂及负库存混入 Top 10；首页待完成领料单未优先显示领料部门；出入库日汇总（`summary`）缺分向汇总字段且 `out_detail` 未放行 `business_type=requisition`。
- 同类点已排查：抽离全系统公共底座 `app/services/stock_consumption.py` 与 `app/services/warehouse_material_scope.py`，同步接入 PC 首页 `/`、PC `/alert`、移动端 `/api/mobile/alert/list` 与 `/api/mobile/dashboard`；`sort_report_rows` 同时覆盖在线查询与导出两路径；`InventoryCheckItem.has_actual_count` 与 `stocktake_report_totals` 同步兼容已完成历史盘点单；`stock_query` 分类递归同步覆盖页面查询与打印导出（复用 `build_stock_material_query`）。严格保留既有锁死测试契约：仓库月报缺价仍保持 `in_amount=None`/`out_amount=None` 并新增 `in_verified_amount`/`out_verified_amount`；`summary` 保留 `quantity`/`amount` 兼容键并新增分向汇总键；`/stock_query` 单仓 `stock_filter=low` 保持与 `normal` 全量互补（`test_bug_2026_08_17_005`）；`inventory_analysis` 保留无 `hide_zero` 全量行与建档起算契约；`opening_stock.py` 保持 R6 静态门禁洁净。
- 修复：① 新建 `app/services/stock_consumption.py`（`is_non_consumption_reversal`、`net_warehouse_outflow_material_ids`）与 `app/services/warehouse_material_scope.py`（`get_warehouse_scoped_material_ids`），统一接入 `inventory_alert.py`、`native_api.py` 与 `app.py::index`；② 新增 `sort_report_rows` 禁止 `ledger` 重排，并在 `report_view.html` 禁用台账表头点击重排；③ `warehouse_monthly_report.py` 补充 `in_verified_amount`/`out_verified_amount`，`_build_report_filters` 将 `warehouse_monthly`/`material_movement` 纳入 `_begin_report_read()` 快照读，`report_view.html` 修正收发存期初矛盾文案；④ 呆滞料 `_REVERSAL_TXN_TYPES` 改引 `NON_CONSUMPTION_REVERSAL_TYPES`、`_abc_classes` 仅对正金额计入总分母、`report_view.html` 补 `inventory_analysis` 的 `hide_zero` 复选框；⑤ `inventory_turnover_report.py` 对 `opening < 0 or closing < 0 or outgoing < 0` 将周转率/天数置空；⑥ `InventoryCheckItem.has_actual_count` 与 `stocktake_report_totals` 对 `completed` 盘点单历史行兼容已盘；⑦ `app.py` 新增 `_opening_stock_progress_unbuilt_clause`（SQL `~exists`），替换 `opening_stock.py` 的大列表 `notin_`；⑧ `stock_query.py`/`stock_query.html` 复用 `report_category_clause`、支持未分类、补两档红/黄高亮与安全库存列；`build_report_dashboard_context` 修复浮点阈值、中文「未分类」与 Top 10 正库存过滤；`index.html` 待完成领料单优先展示 `order.department.name`；`_sql_paged_summary_report` 补分向汇总字段且 `out_detail` 放行 `business_type=requisition`。同步更新 `INVENTORY_TRUTH.md` 行号引用。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.127`。
- 回归：新增 `tests/test_report_audit_batch2_20261209.py`（含全部新公共函数 A9 精确单测、Part A 离线契约及 Part B 隔离端到端集成用例）；本地通过 `py_compile`、Jinja2 解析、`pytest --noconftest`（`test_report_audit_batch2_20261209.py` + `test_report_audit_batch1_20261209.py` + `test_inventory_truth_line_refs.py` 全绿）、`scripts/lint_wms_rules.py`（0 违规）及 R8 文件备份法回退验证（回退 5 failed → 恢复 7 passed）；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` / `Android APK Build` 验收。
- 生效确认：目标 SHA `f75efd9b1e8991feddf324610cf8c0585a70ba26` 三工作流 CI 全绿已验收，生产重启核验待确认。

### BUG-2026-12-09-003: 全系统报表深度审计批次 3——采购 4 表退货闭环与排序/价格修正、委外进度错标与取消单过滤、入出库明细业务分项与工单领料口径收口

- 根因：全系统报表审计批次 3 发现采购、委外、工单领料与入出库明细存在多处核心业务口径漏洞与错标：① 采购全收后做「采购退货出库」完成或反提交时，`update_purchase_order_status` 未扣除采购退货且 `out_order.py` 三处过账入口未刷新来源采购单状态，导致采购订单锁死在 `completed`、`get_purchase_in_transit` / `get_purchase_in_transit_by_material` / `build_purchase_order_todo_summary` 与采购报表口径打架；且 `_purchase_completed_receipts_subquery` 退货子查询未受 `end_date` 截断；② 已关闭（`closed`）采购订单在执行表、供应商汇总与物料汇总 3 张表中仍保留虚高未入库量与未入库金额；执行表按 `overdue_days` 排序在 SQL 层用 `expected_date` 反向代排，逾期降序把最晚预计到货排到最前；采购价格分析表既缺「单位」列和跨单位汇总保护，又按明细行数而非采购订单去重计算 `purchase_times`，且将 0 价赠品行混入最低价/均价拉低真实采购价；③ `/subcontract/progress` 委外进度页把 `SubcontractOrder.total_amount`（计划委外参考货值）错标为「总发料金额」，未排除 `cancelled` 已取消单且无视 `price_dimension_enabled` 开关；委外报表（`subcontract`）默认混入 `cancelled` 单且 `end_date` 未截断子单发料/收货；④ 入/出库明细汇总把退货单（`销售退货入库`/`采购退货出库`）与正向单据直接相加缺乏分业务类型小计与净额；`report_view.html` 中工单领料默认混入草稿、`subcontract` 缺 `cancelled` 选项、采购汇总/价格表缺 `partial`/`closed` 筛选、且关闭价格维度时 `#reportAmountCard` 未隐藏 `requisition`/`inventory`/`inventory_analysis`/`summary` 金额卡。
- 同类点已排查：新建公共服务 `app/services/report_detail_summary.py`（`summarize_detail_by_business_type`、`sync_purchase_orders_for_return_out_order`），统一接入 `out_order.py` 的单张完成、反提交、批量完成 3 处过账入口及入/出库明细 SQL 路径；采购 `closed` 未入库清零同步覆盖内存行 `_purchase_execution_row` 与 3 个 SQL builder；采购价格分析的单位列、订单去重与正价过滤同步覆盖内存与 SQL 双路径以保 `test_T7` 一致。严格遵守既有锁死测试契约：仅 `_purchase_order_execution_columns` 保留 `returned_quantity` 列（供应商/物料汇总列定义不变以兼容 `test_purchase_detail_and_reports_audit_fixes_20261127`）；工单领料后端 API 保持空 `status` 返回全部并保留 `summary['amount']`（兼容 `test_bug_2026_09_07_017::test_T6`），由网页默认选 `completed` 与页面层隐藏金额卡收口；委外子单保持跨仓发料口径与 `summary['amount']` 锁死语义（兼容 `test_bug_2026_09_07_018`）。
- 修复：① 新建 `app/services/report_detail_summary.py`，并在 `out_order.py` 三处出库状态变更后刷新来源采购订单；② `app.py` 修正 `update_purchase_order_status` 扣除已完成采购退货，`get_purchase_in_transit`/`get_purchase_in_transit_by_material`/`build_purchase_order_todo_summary` 统一 `deduct_returns=True`，`_purchase_completed_receipts_subquery` 退货子查询补充 `OutOrder.date <= filters['end_date']`；③ 采购执行/供应商汇总/物料汇总 3 表 `closed` 单未入库量与金额清零，执行表新增真 SQL `overdue_days_expr` 排序，价格分析表补 `unit` 列、`_apply_mixed_unit_summary` 跨单位保护、按 `order_id` 去重 `purchase_times` 与仅正价（`price > 0`）统计极值/均价；④ `subcontract.py` 与 `subcontract_progress.html` 排除 `cancelled` 单、改为统计真实「已完成加工费合计」（附注计划参考货值）并按 `price_dimension_enabled` 脱敏隐藏金额列/金额卡；`_sql_paged_subcontract_report` 默认排除 `cancelled` 且按 `end_date` 截断发料/收货；⑤ 入/出库明细汇总补 `by_business_type`/`has_returns`/`net_amount`/`net_unit_totals` 并在关闭价格维度时同步脱敏；`report_view.html` 完善四套出库表与工单领料副标题、状态下拉默认项与选项，补齐 `#reportAmountCard` 脱敏清单；同步校准 `INVENTORY_TRUTH.md` 行号引用。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.132`。
- 回归：新增 `tests/test_report_audit_batch3_20261209.py`（含 A9 单测 `test_summarize_detail_by_business_type`、`test_sync_purchase_orders_for_return_out_order`，Part A 离线契约及 Part B 隔离端到端集成用例）；本地通过 `py_compile`、Jinja2 模板解析、`pytest --noconftest`（含 `test_report_audit_batch3_20261209.py`、`test_inventory_truth_line_refs.py` 23/23、`test_field_settings_reset_runtime.py` 50/50、`test_f4_4_ledger_split.py`、`test_purchase_detail_and_reports_audit_fixes_20261127.py` 及批次 1/2 回归）、`scripts/lint_wms_rules.py`（0 违规）及 R8 文件备份法回退验证（回退 2 failed → 恢复 4 passed）；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` / `Android APK Build` 验收。
- 生效确认：目标 SHA `cabdc23cc25f784dc46d189d73809719d4d78bfa` 的 `WMS CI`（#2664）与 `WMS AI Verification`（#2958）已双绿验收，生产重启核验待确认。

### BUG-2026-12-09-004: 采购模块原挂「全部入库明细报表」越界且口径错位，重构为独立「采购入库明细表（purchase_in_detail）」

- 根因：使用人指出采购管理菜单下的「全部入库明细报表」不符合采购业务需求。源码审计发现 5 处结构性缺陷：① 采购管理菜单（`base.html:497`）、`/purchase_report` 卡片区（`report.py:143`）与顶部按钮（`purchase_report.html:109`）三处分裂，分别跳向通用 `in_detail` 或带 `business_type=采购入库` 参数（标题未同步且可切出产品/其他/销售退货入库）；② `purchase` 角色可借 `in_detail` 查看产品入库、其他入库（含客户与客供料）和销售退货入库，突破采购域权限边界；③ 缺采购入库最核心的「来源采购单号（含跳转链接）」「已退货数量」「净入库数量」「净入库金额」，反冗余展示业务类型/客户/客供三列；④ `in_detail` 强制单仓，无法与采购其余 4 表的「全部仓库（`warehouse_id=0`）」对平；⑤ 缺少按入库单号、来源采购单号、采购来源方式（关联采购单/无来源手工入库）及「仅看有采购退货行」筛选。
- 同类点已排查：完整核对采购管理、库存管理、财务菜单及报表中心，保留「库存管理 → 报表」与「财务 → 报表」的「全部入库明细报表（`in_detail`）」原入口与行为不变（兼容 `test_menu_report_queries.py`），仅将采购模块全部入口切换为独立 `purchase_in_detail`；同步纳入 `_PURCHASE_ONLY_REPORTS` 权限拦截、`report_print_preview.py` 打印预览、`doc_print_excel.py` 动态内置模板打印与 `report.html` 卡片全仓导出。
- 修复：① 新建 `app/services/purchase_in_detail_report.py`（`purchase_in_detail_columns`、`compute_purchase_in_line_metrics`、`summarize_purchase_in_unit_rows`），精准计算采购入库行级退货冲减、净数量/净金额（无退货保原尾差）与多单位分单位汇总；② `app/app.py` 新增独立报表 `purchase_in_detail`（注册 `REPORT_DEFINITIONS`、`REPORT_TYPE_ORDER`、`REPORT_BUILDERS`、`SQL_PAGED_REPORT_BUILDERS` 及 `_build_report_filters` 专项过滤），严格限定采购入库单（含历史空业务类型），支持默认全仓（`warehouse_id=0`）与单仓、行级/单头级来源采购单号联查、`end_date` 截断退货子查询、全列 SQL 排序及关闭价格维度全链路脱敏；③ `app/routes/report.py` 将 `purchase_in_detail` 纳入 `_PURCHASE_ONLY_REPORTS`（限 `admin`/`warehouse`/`finance`/`purchase`）并替换 `/purchase_report` 卡片；④ `base.html`、`purchase_report.html`、`report.html`、`report_view.html` 统一采购入库明细表入口、专属筛选器、5 卡汇总区及返回导航；`report_print_preview.py` 与 `doc_print_excel.py` 接入分单位合计与独立内置打印模板；同步更新 `INVENTORY_TRUTH.md` 行号（`32331`）。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.135`。
- 回归：新增 `tests/test_purchase_in_detail_report.py`（含 3 项 A9 纯逻辑单测、菜单/权限/打印离线契约及 Part B 隔离端到端集成测试）；本地通过 `py_compile`、4 模板 Jinja2 语法检查、`pytest --noconftest`（含 `test_purchase_in_detail_report.py`、`test_menu_report_queries.py`、`test_field_settings_reset_runtime.py`、`test_inventory_truth_line_refs.py`、`test_purchase_detail_and_reports_audit_fixes_20261127.py`、`test_requisition_audit_batch2_20261128.py`、`test_f4_4_ledger_split.py` 及批次 1/2/3 离线回归）、`scripts/lint_wms_rules.py`（0 违规）及 R8 文件备份法回退验证（回退 1 failed → 恢复 4 passed）；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` / `Android APK Build` 验收。
- 生效确认：目标 SHA `cabdc23cc25f784dc46d189d73809719d4d78bfa` 的 `WMS CI`（#2664）与 `WMS AI Verification`（#2958）已双绿验收，生产重启核验待确认。

### BUG-2026-12-09-005: 全系统报表深度审计批次 4——销售全系 9 类报表、三单勾稽对账与销售工作台统一重构

- 根因：全系统报表审计批次 4 发现销售模块工作台、异常看板、对账及 6 类报表/导出存在严重口径错账、网页与导出分裂及多仓/价格维度漏洞：① 销售工作台（`/sales/dashboard`）、列表汇总（`/sales`）与异常工作台（`/sales/exceptions`）将 `draft` 草稿和 `closed` 结案尾差单计入本月订单、待发货与逾期订单，`pending_amount` 与客户排行待发额误累加整单总额 `total_amount` 而非未发余额 `remaining_amount`，缺货仅按单行孤立比对漏报多单叠加缺货；② 销售对账（`/sales/reconciliation`）虽计算了 `inventory_qty` 却未纳入 `ok` 判定也未在页面/打印/导出展示，循环内存在 N+1 查询，跨单合并出库流水不足时各订单各自 `min(net_out, own_qty)` 重复认领同一笔流水，且遇 1 条异常 `None` 导致图表全部失效；③ 网页与导出严重分裂：`/sales/outflow_report/export` 不过滤草稿且漏查行级来源（跨单税率全退 13%、合同/工程空白）、`/sales/trend_report/export` 含草稿且用 `months_back * 31` 漂移多算 1 个月且未封顶当日、两端趋势均跳空月直接拿 3 月比 1 月算环比、`/sales/price_analysis/export` 写死算术平均与网页加权均价矛盾；④ 订单执行表与价格分析按 `material_code` 筛选时把同单全部其他物料一起算入合计，`closed` 结案单仍挂待发货量/额，零价样品单发完货执行率恒 `0.00%`，0 价赠品拉低最低成交价至 `¥0.00`；⑤ 全系销售报表均未体现 `销售退货入库` 扣减净额、未标注多币别/多单位警示、侧边栏漏挂销售趋势入口，6 张销售报表前端下拉展示虚假「全部仓库」，且 5 张销售 HTML 报表与对账导出未完整响应 `price_dimension_enabled=0` 价格维度开关。
- 同类点已排查：新建纯函数服务 `app/services/sales_report_analytics.py`（A9 可离线单测），统一覆盖销售工作台、销售列表页汇总、异常工作台、三单勾稽对账、销售汇总、销售出库明细、销售趋势分析、销售订单执行、销售价格分析、`/sales/outbound/export` 仓库编码兼容与跨单来源补全、以及 `doc_print_excel.py` 销售报表打印规格。严格保留既有锁死契约：销售对账无流水合成内存库测试（`test_sales_reconciliation_memory_20261109`、`test_sales_report_print`）在库内 0 条 `StockTransaction` 时不误杀 `ok` 而在真实流水库强制三单一致，并保持对账/出库明细/执行表导出前若干列历史兼容顺序及 `test_sales_zero_financial_contract_20261113` 表达式契约；保留 `_require_report_warehouse()` 仓库必填门禁（`test_sales_audit_007`）；同步修正 `test_sales_audit_009` T5 出库报表导出测试数据为 `status="completed"`（保留全部字段断言）。
- 修复：① 新建 `app/services/sales_report_analytics.py`，抽离 `compute_sales_return_metrics`、`compute_sales_execution_metrics`、`filter_sales_items_by_material_keyword`、`compute_sales_price_analysis_rows`、`compute_sales_trend_growth`、`compute_cumulative_shortage_items`、`allocate_merged_outbound_inventory`、`evaluate_reconciliation_inventory_check`；② 重构 `app/services/sales_report_print.py`：对账改为批量 `GROUP BY` 流水查询 + 跨单真实切分防重复认领 + 流水校验纳入 `ok` + 过滤 `None` 保图表可用 + 补日期/客户筛选；销售汇总/出库明细/趋势/执行表全面补充同期已完成「销售退货入库」扣减与净额、多币别/多单位提示及无源直接销售出库摘要；出库明细批量预载行级来源补合同/工程字段；趋势封顶 `date <= today` 并按连续自然月算环比；执行表与价格分析按 `material_code` 行级过滤、`closed` 清零、零价单数量执行率、价格分析排 0 价拉低最低价并按 `(material_id, currency)` 分组；③ 重构 `app/routes/sales.py`：工作台/列表/异常排除 `draft`/`closed` 逾期并接入跨单叠加缺货与未发余额 `remaining_amount`；`/sales/reconciliation/export`、`/sales/trend_report/export`、`/sales/execution_report/export`、`/sales/price_analysis/export` 直接复用对应 `context` 函数，`/sales/outflow_report/export` 默认滤 `completed` 并同步行级来源税率与合同/工程字段，`/sales/outbound/export` 兼容历史仓库编码与行级来源；④ 更新 `base.html`（销售菜单补挂 `/sales/trend_report`）、`doc_print_excel.py` 及 7 个销售模板（移除假「全部仓库」、展示库存流水与流水差异、接入 `price_dimension_enabled` 脱敏、展示退货净额与叠加缺货标记）。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.138`。
- 回归：新增 `tests/test_report_audit_batch4_20261209.py`（含 6 项 A9 纯逻辑单测、模板/菜单/导出复用契约及 4 项 Part B 隔离端到端集成测试）；本地通过 `py_compile`、8 模板 Jinja2 语法校验、`pytest --noconftest`（含批次 4、3 项销售孤立 AST 沙箱测试、`test_sales_zero_financial_contract_20261113`、`test_independent_report_toolbars`、`test_menu_report_queries`、`test_inventory_truth_line_refs`、`test_f4_4_ledger_split` 及批次 1/2/3 回归）、`scripts/lint_wms_rules.py`（0 违规）及 R8 文件备份法回退验证；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` 验收。
- 生效确认：目标 SHA `288017a600af24d13a4a6b26c2781ada0aee5561` 的 `WMS CI`（#2666）与 `WMS AI Verification`（#2960）已双绿验收，生产重启核验待确认。

### BUG-2026-12-09-006: 全系统报表“去重收敛 + 缺失补齐”专项子批 1（含原批次 5）——AI 补货 4→1、健康度 3→1、供应商评估/需求预测/质量看板与重复报表边界收口

- 根因：报表体系审计阶段 A 与原批次 5 发现多套 AI/规则报表存在严重重复造轮子与算法失真：① 补货建议存在 4 套独立实现（`/ai/replenishment`、`/ai/replenishment_smart`、`/ai/replenishment_live`、`/api/ai/replenishment_suggestions`），核心引擎把 `max_stock` 错当必补线、用裸 `quantity < 0` 混入调拨/盘亏/采购退货与入库冲回、忽略已确认销售订单占用、用 `has_pending_request` 布尔值掩盖大缺口、未过滤停用料且 30 天标准样本置信度恒 0.3 全员标黄；② 库存健康度存在 3 套独立实现（`/ai/inventory_health`、`/api/ai/inventory_health`、`app/ai/tools/inventory.py::inventory_health`），API 端按 `Material.stock > 0` 漏掉全部 0/负库存断货，老料刚入库当天被判 90 天呆滞，AI 对话工具按绝对个数扣分大库直接扣成 0 分；③ 供应商评估将昨日刚交 1 单算出 30 次/月、按明细行重复入表平方加权压低高波动 CV、单次采购缺样本误标「稳定」、未扣采购退货且未算准时交付率，`_ai_analysis_supplier` 漏过滤草稿和业务类型；④ 需求预测选 7 天窗口备货 8.75 天即误报「库存积压」，缺少销售占用、采购在途与可选分仓；⑤ AI 业务质量看板将 `duplicate_interception_rate` 反向当正向指标（0% 重复亮红灯）、无样本触发假回归、`draft_adoption_rate` 对已删草稿仍恒计 100%、钻取未聚焦人工修正记录，`_ai_call_llm_chat` 按 1000 字符截断长报表 Prompt 且未写入 `AIRun` 观测台账，`/report/dashboard/ai_insights` 未响应 `ai_feature_rollout_mode='off'`；⑥ 出入库日汇总（`summary`）与全口径收发存边界不清，销售出库列表导出（`/sales/outbound/export`）与正式实绩报表名称易混淆，且 AI 补货/健康度/供应商评估页面未接入 `price_dimension_enabled` 价格脱敏。
- 同类点已排查：新建 A9 离线纯函数服务 `app/services/ai_report_analytics.py`（7 个公开函数），统一服务于 4 套补货入口、3 套健康度入口、供应商评估、需求预测与业务质量版本对比；复核遗留 `/report/inout/print`、`/report/inout/export`、`/report/stock/print` 均已在批次 1/2 完整收口权限/价格开关/统一打印引擎。严格保留全部既有锁死契约：菜单保留 `/ai/replenishment` 与 `/ai/replenishment_smart`（`test_ai_menu_governance`）；`all_warehouse_activity` 保持既有出库日期呆滞口径（`test_bug_2026_10_05_003`）；纯规则页 `/ai/replenishment_live`/`/ai/inventory_health_live` 灰度关闭时仍对仓管可用（`test_inventory_audit_20261202_four_fixes`）；`demand_forecast_history` 默认类型白名单和 180 天算法不变（`test_inventory_audit_demand_forecast_history`）；`_ai_call_llm_chat(message)` 保持单位置参数签名兼容所有 `monkeypatch` 单测；`ai_business_quality.html` 严守 XSS 正则与脱敏规范。
- 修复：① 新建 `app/services/ai_report_analytics.py`（`compute_replenishment_metrics`、`compute_material_health_metrics`、`compute_portfolio_health_score`、`compute_supplier_evaluation_metrics`、`classify_demand_forecast_action`、`is_lower_better_quality_metric`、`evaluate_quality_metric_regression`）；② `app/ai/ops/business_quality.py` 接入 `evaluate_quality_metric_regression`，`app/ai/tools/inventory.py` 过滤停用料并改用比例归一化 `compute_portfolio_health_score`；③ `app/app.py` 新增统一净消耗 `_ai_net_consumption_by_material`、近 N 天真实入库 `_ai_recent_inbound_material_ids`、销售占用 `_ai_sales_committed_qty_by_material`（单仓复用 `get_committed_quantities`）与真实待审请购量 `_ai_pending_request_qty_by_material`，全面收敛 `_ai_smart_replenishment_report`/`_ai_replenishment_report`/`/api/ai/replenishment_suggestions` 与 `_ai_inventory_health_report`/`/api/ai/inventory_health` 并接入可选分仓与价格脱敏；重构 `_ai_analysis_supplier` 与 `/api/ai/supplier_evaluation`（仅已完成采购入库净扣已完成采购退货、准时率、去重 CV 与样本不足）；升级 `/api/ai/demand_forecast`、`app/request_input.py::ForecastInput` 与 `app/services/demand_forecast_history.py` 支持可选分仓、销售占用/在途与 7 天积压判定修复；扩 `_ai_call_llm_chat` 窗口至 6000 字符并容错写 `AIRun`；修复 `_build_quality_samples` 草稿实体存在性校验与 `api_ai_business_quality_drilldown` 默认聚焦人工修正样本；④ `app/routes/report.py` 为 `report_dashboard_ai_insights` 补 `ai_feature_rollout_mode='off'` 门禁与低库存上下文；`app/routes/sales.py`、`sales_outbound_list.html` 与 `report_view.html` 清晰区分销售出库单列表导出与日汇总边界；更新 `ai_business_quality.html`、`ai_replenishment.html`、`ai_replenishment_smart.html`、`ai_inventory_health.html`、`ai_supplier_evaluation.html` 补分仓筛选、价格脱敏与反向指标修正；校准 `INVENTORY_TRUTH.md` 行号（`32497`）。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.142`。
- 回归：新增 `tests/test_report_audit_batch5_20261209.py`（7 项 A9 纯逻辑单测、源码/模板离线契约及 2 项 Part B 隔离端到端集成用例）；本地通过 `py_compile`、7 模板 Jinja2 语法校验、`pytest --noconftest`（含子批 1、全部 AI 契约/XSS/命名/菜单/金额乘法消费点/行号/台账拆分及前 4 批回归）、`scripts/lint_wms_rules.py`（0 违规）、`scripts/lint_no_raw_post_fetch.py` 及 R8 文件备份法回退验证；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` 验收。
- 生效确认：目标 SHA `99a4b965ca1963304f0609e1151f3d9b11d03324` 的 `WMS CI`（#2670）与 `WMS AI Verification`（#2964）已双绿验收，生产重启核验待确认。

### BUG-2026-12-09-007: 全系统报表“去重收敛 + 缺失补齐”专项子批 2——补齐供应商/客户月度对账单、全口径出库明细表及实际采购入库汇总表

- 根因：报表体系阶段 B 第 1–3 项缺失核心往来对账与全口径单据汇总视角：① 销售仅有内部三单勾稽（`/sales/reconciliation`），缺少按金蝶/用友口径给外部供应商、客户核对盖章的《供应商月度采购对账单》（正数采购入库 − 红字采购退货）与《客户月度销售对账单》（含无源直接销售出库、合同号/工程名称、税率拆分未税/税额/含税金额及销售退货红字冲减）；② 现有 `out_detail` 仅覆盖 `OutOrder`，漏掉独立表 `ProductionRequisition`（工单领料）、`AfterSaleOutOrder`（售后出库）与 `SubcontractIssue`（委外发料），无法一口径盘清全公司出库实绩；③ 现有采购 4 表均为采购订单驱动，把不走采购订单的手工直接采购入库彻底遗漏，缺少「已完成采购入库 − 已完成采购退货」按供应商与按物料的实际采购入库汇总表。
- 同类点已排查：新建零耦合纯函数服务 `app/services/reconciliation_reports.py`（11 个公开函数），供网页查询、分批流式 Excel 导出、打印预览及内置动态 Excel 模板共用同一套列定义、红字符号、含税拆分、分单位/分币别汇总与分类小计。保留既有 `/sales/reconciliation` 三单勾稽、既有 `purchase_in_detail` 及采购 4 表不变；保留 `_deny_purchase_report_access` 原样以兼容 `test_purchase_detail_and_reports_audit_fixes_20261127` AST 沙箱，并行新增 `_deny_restricted_report_access` 覆盖新报表 RBAC。
- 修复：① 新建 `app/services/reconciliation_reports.py`（`supplier_statement_columns`、`customer_statement_columns`、`all_outbound_detail_columns`、`actual_purchase_in_columns`、`signed_statement_line`、`split_tax_inclusive`、`classify_outbound_category`、`summarize_statement_rows`、`summarize_outbound_rows`、`aggregate_actual_purchase_in`、`summarize_actual_purchase_rows`）；② `app/app.py` 在 `REPORT_DEFINITIONS`、`REPORT_TYPE_ORDER`、`_build_report_filters` 与 `REPORT_BUILDERS` 注册 `supplier_reconciliation`、`customer_reconciliation`、`all_outbound_detail`、`actual_purchase_in_by_supplier`、`actual_purchase_in_by_material` 5 张报表并实现统一只读快照查询（含私有辅助函数 `_scope_statement_query`、`_append_customer_statement_row`、`_append_all_outbound_row`），全面支持全仓/单仓切换、红字退货、无来源销售直接出库、4 套出库单据聚合与按 `out_category` 过滤、不同单位/币别分项汇总及 `price_dimension_enabled` 脱敏；③ `app/routes/report.py` 新增 `_RESTRICTED_REPORT_ROLES` / `_can_view_report` / `_deny_restricted_report_access` 收口权限（采购对账及实际入库限 `admin`/`warehouse`/`finance`/`purchase`，客户对账限 `admin`/`warehouse`/`finance`/`sales`，全口径出库限 `admin`/`warehouse`/`finance`）并在 `/purchase_report` 增设卡片入口；④ `app/doc_print_excel.py` 与 `app/services/report_print_preview.py` 打通 5 张报表打印预览与价格开/关双版内置 Excel 模板；⑤ `app/templates/report_view.html`、`app/templates/report.html`、`app/templates/base.html` 接入菜单入口（采购/销售/库存/财务）、默认全仓下拉、`out_category` 筛选、明细小计摘要条 `#summaryBreakdown` 与金额卡脱敏；⑥ 修正 `tests/test_report_audit_batch6_sub2_20261209.py` 中 Part B 夹具 `BOM.product_code` 必填字段并显式传入测试查询日期窗口（解决提交 `1976d09a` 的 `WMS CI #2671` 失败）；同步校准 `INVENTORY_TRUTH.md` 行号（`32638`）。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.144`。
- 回归：新增 `tests/test_report_audit_batch6_sub2_20261209.py`（11 项 A9 纯函数单测覆盖正常/零/负/跨单位/跨币别/异常输入，Part A 离线契约测试及 3 项 Part B 隔离内存库端到端集成用例覆盖 RBAC、多仓隔离、价格开关、四表出库聚合与网页=导出=打印一致）；本地通过 `py_compile`、Jinja2 语法校验、`pytest --noconftest`（含子批 2、历史菜单/权限/打印/行号/台账拆分及前序报表回归）、`scripts/lint_wms_rules.py`（0 违规）、`scripts/lint_no_raw_post_fetch.py` 及 R8 文件备份法回退验证；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` 验收。
- 生效确认：目标 SHA `10a244fa29020d9a39ce0d9f97f6bd1e17c2c9f4` 的 `WMS CI`（#2672）与 `WMS AI Verification`（#2966）已双绿验收，生产重启核验待确认。

### BUG-2026-12-09-008: 修复 `Android APK Build` 每日定时运行因已占位 `versionCode` 与 APK 非字节级确定性引发的哈希冲突及连带 `Windows Portable Release` / 通道晋升阻断

- 根因：① `Android APK Build`（`.github/workflows/android-build.yml`）每日凌晨 `schedule` 在上次提交上重新编译校验 APK；由于上次 `push`（如 `#999`）已通过不可变 Git tag `android-apk-digest-v<code>` 占用当前 `versionCode` 的首次构建 SHA-256，而 Gradle Release 构建产物在重编时并非字节级完全确定，`scripts/android_update_release.py` 未区分 `schedule` 定时复检与新版本发布，`_candidate_distributable` 调用 `_reserve_version` 对比后必然抛出 `APK SHA-256 conflict` 报错（导致 `#997`/`#998`/`#1000` 接连失败）；② `Windows Portable Release #687` 调用 `scripts/check_ci_green.py` 检查三主工作流时因最新 `Android APK Build #1000` 为 `failure` 而连带阻断；③ 若 `schedule` 通过且按预期跳过重复 candidate release 上传，后续 `Android Stable Update Promotion` 的 `_promote` 必须能识别该场景，否则会因查不到 `android-apk-<run_number>-attempt-<attempt>` 候选 release 而抛 HTTP 404。
- 同类点已排查：核查 `.github/workflows/android-build.yml`、`.github/workflows/android-update-promote.yml`、`scripts/android_update_release.py`、`scripts/android_update_channel.py`、`scripts/check_ci_green.py` 与 `tools/windows_release.py` 全链路，并完整保留既有发布安全不变量：仅允许 `event == 'schedule'` 且远端 `android-apk-digest-v<code>` 已合法占位并完整通过 `_candidate` 包结构与固定签名校验时返回 `publish=false` 跳过重复上传；`push`/`workflow_dispatch` 以及 `schedule` 下尚未占位的 `versionCode` 仍严格执行版本防碰撞与正常发布。另因提交 `9e4d7a6f3` 在 `Android APK Build #1001` 的 `unit-test` 阶段发生偶发失败（同日 `build`/`lint` 与本机全量 `testReleaseUnitTest` 均通过，且 `build` 已占用 `v111` 摘要标签），全仓排查 `app/android-native-wms/app/src/test` 中 `@Config(sdk = [31])` 测试类，定位 6 个遗漏隔离 `WmsApplication` 后台预热协程的 Robolectric 测试（与 `3ebc44a22` 同根因）。
- 修复：① `scripts/android_update_release.py` 抽离 `_read_reserved_digest` 校验并读取已占位 tag；更新 `_candidate_distributable(..., event=None)` 在 `event == 'schedule'` 且当前 `versionCode` 已合法占位时返回 `False` 跳过重复上传（不抛冲突），同时保持对 `HELD_VERSION_CODES` 零 API 调用；更新 `_promote(..., checkout_version_code=None)` 在 `android-build.yml` 为 `schedule` 触发、candidate release 404 且 `checkout_version_code` 已占位时安全返回 `already_stable_or_older`；更新 `_main()` 支持 `--event` 参数并传递 `checkout_version_code`；② `.github/workflows/android-build.yml` 在 `Verify candidate APK and generate bound metadata` 步骤注入 `EVENT_NAME: ${{ github.event_name }}` 与 `--event "$EVENT_NAME"`；③ 隔离遗漏的 6 个 Robolectric 测试类（`DataStoreTimeoutTest`、`EditDraftPersistenceTest`、`LocationSelectionTest`、`OutboundPreflightTest`、`RetrofitClientSessionTest`、`ScanFeedbackTest`）添加 `application = Application::class`，并为 `ScanFeedbackTest` 补充 `@After` 清理 `ScanViewModel`；④ `app/android-native-wms/app/build.gradle.kts` 递增 `versionCode` 至 `112`（`versionName = "3.9.88"`），同步更新 `tests/test_mobile_stock_ledger_page.py` 版本基线断言。版本号递增至 `2026.12.146`。
- 回归：在 `tests/test_android_version_code_distribution.py` 新增 4 项离线测试覆盖 `schedule` 跳过已占位、未占位仍发布、损坏 tag 拦截、`promote` 安全识别定时体检及工作流 `--event` 传参；本机离线通过 6 个隔离后的 Android JVM 单测及全量 `testReleaseUnitTest`；本地通过 `py_compile`、`pytest --noconftest`（含 Android 发行/通道/签名/版本号、CI 门禁、Windows 发布绑定及台账拆分测试）、`scripts/lint_wms_rules.py`（0 违规）及 R8 文件备份法回退验证。
- 生效确认：目标 SHA `1b810358fa94a55acbd11ec3dfea61b34ded335a` 的 `Android APK Build`（#1002）、`WMS CI`（#2674）、`WMS AI Verification`（#2968）与 `Android Stable Update Promotion`（#1127）已全部绿色验收。

### BUG-2026-12-09-009: 修复 `Windows Portable Release` 打包编译 `WMS.exe` 触发 `0x80131515` 及静默安装参数权限覆盖不匹配

- 根因：① `tools/build_portable_dist.ps1` 第 214 行调用 `Add-Type -TypeDefinition $exeSource -CompilerParameters $compilerParams` 生成 `WMS.exe` 后，`Add-Type` 在 PowerShell/.NET 4.8 下默认调用 `CompilerResults.get_CompiledAssembly()` 将新编译的 `WMS.exe` 载入当前 PowerShell 进程，触发 `System.NotSupportedException` / `HRESULT: 0x80131515`（`Could not load file or assembly ... WMS.exe`），导致 `Windows Portable Release #689` 第 6 步直接失败（实际 `WMS.exe` 已生成）；② 排查同步发现 `tools/wms_installer.iss` 第 28 行仅配置 `PrivilegesRequiredOverridesAllowed=dialog`，未包含 `commandline`，与 `tools/build_windows_installer.ps1` 第 104 行静默校验传递的 `/CURRENTUSER` 参数不一致。
- 同类点已排查：核查 `tools/build_portable_dist.ps1`、`tools/build_windows_installer.ps1`、`tools/check_portable_runtime.py`、`tools/wms_installer.iss` 与 `.github/workflows/windows-release.yml` 全链路；`Add-Type` 在 `tools/` 下仅此 1 处使用；确认 `wms_launcher.cs` 图标编译与 `wms-release.json` 清单封存、静默安装清理及生产数据库零触碰约束完好无损。
- 修复：① `tools/build_portable_dist.ps1` 改用 `Microsoft.CSharp.CSharpCodeProvider` 配合 `GenerateInMemory = $false` 调用 `CompileAssemblyFromSource` 仅落地编译 `WMS.exe` 并显式检查 `Errors.HasErrors`，彻底避免反向加载可执行程序集触发 `0x80131515`；② `tools/wms_installer.iss` 将 `PrivilegesRequiredOverridesAllowed` 补全为 `dialog commandline`，与 `/CURRENTUSER` 静默校验契约一致；③ 在 `tests/test_windows_one_click_installer_20261209.py` 增加 `CSharpCodeProvider` 防回归与 `dialog commandline` 契约断言。版本号递增至 `2026.12.147`。
- 回归：本地通过 `pytest --noconftest -q tests/test_windows_one_click_installer_20261209.py tests/test_windows_release_binding.py tests/test_f4_4_ledger_split.py`、R8 文件备份法回退演练、`scripts/lint_wms_rules.py`（0 违规），以及推送前本机完整第 6 步隔离端到端实测（`build_portable_dist.ps1` -> `check_portable_runtime.py` -> `build_windows_installer.ps1 -VerifySilentInstall` 全部通过并彻底清理临时目录）。
- 生效确认：目标 SHA `18af390203b10d486884b81542390e3edb85bb7b` 的 `WMS CI`（#2675）、`WMS AI Verification`（#2969）、`Android APK Build`（#1002）、`Android Stable Update Promotion`（#1129）与 `Windows Portable Release`（#690）五工作流已全部绿色验收。

### BUG-2026-12-09-010: 全系统报表“去重收敛 + 缺失补齐”专项子批 3——销售实发净额视图、委外加工报表与加工费对账、工单领退料超领分析及盘点扫码闭环

- 根因：报表体系阶段 B 第 4–7 项缺失经营实绩与闭环核算视角：① 销售报表（`/sales/report`）仅有按销售订单接单金额口径，缺少「实际发货净额（已完成销售出库 − 销售退货入库，含无源直接销售出库）」及发出参考估值切换视图；② 委外加工报表（`subcontract`）缺计划委外量、报废/损耗量、余料退回量、已完成加工费金额及子单 `start_date` 日期筛选，且缺少面向委外厂商月结的《委外加工费对账单》（支持反提交冲减与单价金额开关）；③ 工单领料报表（`requisition`）缺少生产工单号、领料人、精确关联生产退料与净领用量，且缺少「多级 BOM 计划用量 vs 实际净领用」超领/节料分析报表；④ 盘点报表（`check`）未纳入未挂钩电脑盘点批次的手机独立扫码盘点单（`InventoryCheckScan`，排除 `void` 作废单），且缺少关联 `AdjustmentOrder` 单号/过账状态与参考盈亏金额闭环汇总。
- 同类点已排查：新建零耦合纯函数服务 `app/services/operations_reports.py`（7 个公开函数），供网页查询、分批流式 Excel 导出、打印预览及内置动态 Excel 模板共用同一套核算、多级 BOM 展开、跨单位/跨币别分项汇总与价格脱敏口径。保留既有销售订单接单默认口径、`subcontract.amount`（收货数量）、`requisition.amount`（兼容 `test_bug_2026_09_07_017::test_T6`）与盘点 `check` 既有前 13 列及多卡板首次净差异语义不变。
- 修复：① 新建 `app/services/operations_reports.py`（`aggregate_sales_actual_shipment`、`subcontract_fee_columns`、`summarize_subcontract_fee_rows`、`expand_bom_requirements`、`requisition_variance_columns`、`compute_requisition_variance`、`summarize_stocktake_rows`）；② `app/services/sales_report_print.py`、`app/routes/sales.py` 与 `app/templates/sales_report.html` 新增 `basis=shipment` 口径切换，支持无源直接销售出库、销售退货冲减、参考估值发出成本与参考毛利（含完整参考估值口径提示 `cost_basis_note`）、三 Sheet 导出、打印、分页/钻取链接传参（`basis`）及 `price_dimension_enabled` 脱敏（对齐 `test_money_product_consumers_20261109` 沙箱命名 `line`）；③ `app/app.py` 升级 `_sql_paged_subcontract_report`（含 `_subcontract_extra_return_map` 精准前缀匹配余料退回与 `fee_amount` 脱敏）、`_sql_paged_requisition_report`（含 `_requisition_return_map` 精确生产退料匹配与工单号筛选）、`_sql_paged_check_report`（含 `_independent_check_scan_rows` 与 `_check_adjustment_lookup` 及 `diff_amount` 脱敏，并通过 `_build_report_filters` 传入 `include_stocktake_closure` 控制增强汇总以兼容 `test_stocktake_adjustment_controls` 既有精确字典断言），并在 `REPORT_DEFINITIONS`/`REPORT_TYPE_ORDER`/`REPORT_BUILDERS`/`_build_report_filters` 注册 `subcontract_fee_reconciliation` 与 `requisition_variance`；④ `app/routes/report.py` 将两张新表纳入 `_RESTRICTED_REPORT_ROLES` RBAC 拦截；`app/doc_print_excel.py` 与 `app/services/report_print_preview.py` 注册 `_STATEMENT_PRINT_REPORT_TYPES` 并将 `check`/`requisition`/`subcontract` 动态内置模板升级为 `v4_price`/`v4_quantity` 双版式；⑤ 更新 `app/templates/base.html`、`app/templates/report.html`、`app/templates/report_view.html` 补齐入口、生产工单号筛选与摘要条；同步校准 `INVENTORY_TRUTH.md` 行号（`32744`）。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.150`。
- 回归：新增 `tests/test_report_audit_batch6_sub3_20261209.py`（A9 纯函数单测全覆盖 7 个公开函数、Part A 离线源码/RBAC/模板契约及 4 项 `_IS_LINUX_ISOLATED` Part B 隔离端到端集成测试，已校准 `OutOrder`/`InOrder`/`InventoryCheckItem` 夹具列与真实打印路由 `/sales/summary/print_preview`、`/sales/summary/print_excel`）；本地通过 `py_compile`、全模板 Jinja2 语法校验、`pytest --noconftest`（含子批 3、`test_money_product_consumers_20261109`、`test_filter_params_follow`、销售/菜单/打印/布局/前序 5 批回归、`test_inventory_truth_line_refs.py` 与 `test_f4_4_ledger_split.py`）、`scripts/lint_wms_rules.py`（0 违规）、`scripts/lint_no_raw_post_fetch.py` 及 R8 文件备份法回退演练；完整应用与 Part B 集成测试交由目标 SHA 的 `WMS CI` / `WMS AI Verification` 验收。
- 生效确认：目标 SHA `3c64f68bfed755395ae0aed92cafda5098594a04` 的 `WMS CI`（#2679）、`WMS AI Verification`（#2973）与 `Android APK Build`（#1002 祖先复用）已全部绿色验收，生产重启核验待确认。

### BUG-2026-12-09-011: 全系统报表“去重收敛 + 缺失补齐”专项子批 4（收官）——《库存库龄分布表》《退货质量分析表》及移动端 7 接口与 Android 原生报表修复

- 根因：① 仓库端缺少按 FIFO 入库批次倒推的 4 档库龄数量与资金占比视图，且缺联动呆滞天数阈值与负库存异常识别；② 往来质控缺少汇集采购退货（供应商）与销售退货（客户）的退货次数、退货率（对比同期收/发总量）与高频退货原因分布视图；③ 移动端 7 个报表/查询/看板接口与 Android 客户端存在多处缺陷：`/api/mobile/dashboard` 未过滤停用料告警且缺分单位今日出入库统计；`/api/mobile/stock/query` 把负库存错归 `zero` 且搜不到 `brand`/`purpose`；`/api/mobile/alert/list` 未过滤停用料且缺口升序排反写（小缺口排在前面）；`/api/mobile/report/daily_detail`/`stock_daily`/`in_out_detail`/`stock_ledger` 缺少 `@web_or_api_role_required` 角色门禁，且 `daily_detail` 未接 `price_dimension_enabled()` 脱敏、允许未来日期、未使用 `OutOrder.requisition_filter()`、`agg` 漏 join `Material`、`pending_orders` 未过滤 `type_filter`；`stock_daily` 未加 `_begin_report_read()` 快照、未传入 `verify_transfer_scope` 且 `query_date == today` 时漏回推未来预录流水；`in_out_detail` 缺 `reference_no` 与精准反提交标签；④ Android 端 `StockLedgerItem` 未渲染期初建账行、`StockDailyPager.hasMore` 在服务端 0 条时仍为 `true`、`InOutDetailDateLogic` 共享 `SimpleDateFormat` 非线程安全且页面 `remember { today() }` 跨天锁死、`InOutDetailMovementDisplay` 零数量显示 `+0`、每日报表模型缺可空金额适配与容错。
- 同类点已排查：新建零耦合纯函数服务 `app/services/aging_return_reports.py`（7 个公开函数），供 PC 网页查询、分批流式 Excel 导出、打印预览、内置双版动态 Excel 模板与移动端分单位格式化共享同一套口径，严禁跨单位物理相加。同步校准 `tests/test_mobile_report_daily_detail.py::_seed()` 显式开启 `price_dimension_enabled='1'`（保持既有金额断言不受默认 `'0'` 影响）；Android 保留 `DailyReportItemRow` 不展示金额的既定 UI 契约（仅模型可空兼容）。
- 修复：① 新建 `app/services/aging_return_reports.py`（`inventory_aging_columns`、`compute_fifo_aging_buckets`、`summarize_inventory_aging_rows`、`return_quality_columns`、`aggregate_return_quality_rows`、`summarize_return_quality_rows`、`format_mobile_unit_totals`）；② `app/app.py` 注册 `inventory_aging` 与 `return_quality_analysis` 定义、排序、过滤器、`_build_inventory_aging_report` 与 `_build_return_quality_analysis_report`，并补齐 `TRANSACTION_TYPE_LABELS` 7 项（`check_in`、`check_out`、`requisition`、`subcontract_issue`、`subcontract_receive`、`revert_subcontract_issue`、`revert_subcontract_receive`）；③ `app/routes/report.py`、`app/doc_print_excel.py`、`app/services/report_print_preview.py` 纳入 `_RESTRICTED_REPORT_ROLES` RBAC、`_STATEMENT_PRINT_REPORT_TYPES` 动态双版打印及 `stock_value`/`return_amount` 金额字段兼容；更新 `base.html`、`report.html`、`report_view.html` 接入菜单、全仓/分仓筛选与退货方向选择器；④ 重构 `app/routes/native_api.py` 移动端 7 个接口（RBAC 门禁、停用料过滤、负库存修正、`brand`/`purpose` 搜索、按危急度+缺口降序、价格开关脱敏、未来预录流水回推、`_begin_report_read()` 快照读、`reference_no` 与反提交标签、分单位汇总）；⑤ 修复 Android `StockLedgerReportModels.kt`、`StockLedgerReportScreen.kt`、`StockDailyReportViewModel.kt`、`InOutDetailReportViewModel.kt`、`InOutDetailReportScreen.kt`、`ReportModels.kt`、`ReportViewModel.kt`、`StockDailyPagerTest.kt`，新增 `Batch6Sub4MobileReportFixTest.kt`，递增 `app/build.gradle.kts` 至 `versionCode = 114 / versionName = "3.9.90"`（同步更新 `tests/test_mobile_stock_ledger_page.py` 基线）；⑥ 收口 `WMS CI #2680`（`b3e9f492`）3 处回归：将 `_build_inventory_aging_report` 改用 `stock_report_flow` 替代不存在的 `is_inbound_transaction`、恢复 `_build_report_filters` 中 `report_type == 'in_detail'` 字面契约、并在 `InOutDetailItemRow` 保留 `formatQty(` 显式调用；同步校准 `INVENTORY_TRUTH.md` 行号（`32805`）。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.152`。
- 回归：新增 `tests/test_report_audit_batch6_sub4_20261209.py`（A9 纯函数单测全覆盖 7 个公开函数、Part A 离线源码/RBAC/打印/Android 契约及 2 项 `_IS_LINUX_ISOLATED` Part B 隔离集成测试）；本机通过 `.\gradlew.bat testReleaseUnitTest`（全量 897 用例及修复后定向单测）、`py_compile`、全模板 Jinja2 语法校验、`pytest --noconftest`（含子批 4、`test_android_native_ui_20261114.py`、`test_requisition_audit_batch2_20261128.py`、全系列报表专项、`test_inventory_truth_line_refs.py`、`test_f4_4_ledger_split.py`、`verify_daily_report_contract_ui.py`、`test_mobile_stock_ledger_page.py`）、`scripts/lint_wms_rules.py`（0 违规）、`scripts/lint_no_raw_post_fetch.py` 及 R8 文件备份法回退演练；完整应用、Part B 与 APK 构建交由目标 SHA 远程 CI 验收。
- 生效确认：目标 SHA `0a320be5ccd2447864115580d230cbee45906b2d` 三工作流 CI（`WMS CI` #2681、`WMS AI Verification` #2975、`Android APK Build` #1004）全绿验收，并已封存不可变目录上线生产运行。

### BUG-2026-12-09-012: 全系统报表标准更名与重复入口收敛——对齐金蝶云星空 / 用友 T+ / 鼎捷易飞命名并二合一收发存月报

- 根因：报表体系子批 1–4 补齐新表后，存在“开发视角生造词”与“菜单/报表中心重复入口并列”问题：① 菜单同时出现《出入库汇总报表》（`summary`）与《仓库月报表》（`warehouse_monthly`），实质均为收发存维度；② 同时挂出《全部出库明细报表》（`out_detail`）与《全口径出库明细表》（`all_outbound_detail`）；③ 采购统计拆出 5 张平行汇总入口（`purchase_order_execution`/`supplier_purchase_summary`/`material_purchase_summary`/`actual_purchase_in_by_supplier`/`actual_purchase_in_by_material`），且出现《全口径出库明细表》《实际采购入库汇总表》《供应商月度采购对账单》《客户月度销售对账单》《库存库龄分布表》《退货质量分析表》等非行业通用名称；④ `/purchase_report` 聚合并未收敛且缺少《委外加工费对账单》和《退货分析表》卡片，部分销售模板页头与菜单未统一。
- 同类点已排查：完整核查 `app/app.py`（`REPORT_DEFINITIONS`）、`app/routes/report.py`、6 个销售模板、`app/doc_print_excel.py` 及 `tests/` 全仓既有契约，100% 保留原有后端 URL（`/report/view/<type>`、`/report/api/<type>`、导出、打印）向后兼容；保持既有硬锁名称（`呆滞料分析报表`、`库存周转率报表`、`领料明细报表`、`其他出库明细报表`、Excel Sheet 名 `'销售对账'` 与 `'销售订单执行'`）及 `base.html` 内联 `<script>` CSP Hash 不变。
- 修复：① `app/app.py` 将 `REPORT_DEFINITIONS` 标准更名为《入库明细表》《收发存汇总表》《出库明细表》《库龄分析表》《采购订单执行明细表》《采购汇总表》《采购汇总表（按物料）》《供应商往来对账单》《客户往来对账单》《退货分析表》《工单领退料明细表》《工单用料分析表》《委外加工执行表》（保持行数不变以免影响 `INVENTORY_TRUTH.md` 行号）；② `app/routes/report.py` 新增 `_REPORT_CENTER_CONSOLIDATED_HIDDEN` 在 `/report` 报表中心过滤次级视角卡片（`summary`、`out_detail`、`supplier_purchase_summary`、`material_purchase_summary`、`actual_purchase_in_by_material`），并将 `/purchase_report` 卡片精简对齐为 7 张标准核心采购报表；③ `app/templates/base.html` 全面收敛采购/销售/库存/财务导航入口与标准名称；④ `app/templates/report_view.html` 将收发存切换升级为「按月汇总（含金额）｜按任意日期（纯数量）｜按日期汇总（普通出入库）」三切栏，并新增采购订单执行三切栏与采购汇总双切栏；⑤ 对齐 `app/doc_print_excel.py`（`销售三单对账表`）及 7 个销售模板标题，同步更新 5 处菜单/名称契约测试，新增 `tests/test_report_standard_naming_consolidation_20261209.py`；⑥ 收口 `WMS CI #2683`（`bffde3b3`）4 处回归：将收发存第三按钮恢复含 `'按日期汇总'` 子串的 `按日期汇总（普通出入库）`、将 `test_audit_authorized_secondary_entries.py` 拆分为主卡与已收口次级视图两层 RBAC 校验、`test_document_sidebar_navigation.py` 区分 `/in_order` 与 `/report/view/in_detail` 新菜单标签、`test_report_audit_batch1_20261209.py` 改为仅检查打印预览 `body.get_text()` 排除 `<head>` 静态资源时间戳数字碰撞。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.154`。
- 回归：新增 `tests/test_report_standard_naming_consolidation_20261209.py`（Part A 离线规范/菜单去重/切换栏/CSP Hash 契约及 Part B 隔离内存库向后兼容集成校验）；本地通过 `py_compile`、Jinja2 模板解析、`pytest --noconftest`（含新增专项、菜单/领料/采购/销售/台账/行号及全系列报表测试）、`scripts/lint_no_raw_post_fetch.py`、`scripts/lint_wms_rules.py`（0 违规）及 R8 文件备份法回退演练；完整集成测试交由目标 SHA 远程 CI 验收。
- 生效确认：目标 SHA `67c83ae44f5be47942d64f854a58b37bb3e24719` 三工作流 CI（`WMS CI` #2684、`WMS AI Verification` #2978、`Android APK Build` #1004 复用）全绿验收，并已部署上线运行。

### BUG-2026-12-09-013: 补齐「生产工单管理（WorkOrder / MO）+ 轻 MRP」批 1——生产工单主骨架、Schema 迁移与销售订单下推对接

- 根因：系统长期缺少正式生产工单（MO）主控模块，BOM 只能做单张齐套试算，`ProductionRequisition.production_order` 仅为手填 `String(50)` 自由字符串，无法追踪每张工单的计划数量、下达冻结用料、已完工数量与逾期状态，也无法从已确认销售订单直接下推生产工单，后续轻 MRP 更缺少工单在产供应与未领料占用底座。
- 同类点已排查：严格遵守批 1 只管工单主骨架、状态与计划快照、**绝不直接写入库存**的设计边界；复用现有 `generate_order_no('WO')` 与 `retain_document_sequences` 保留删单编号；新增列均保持可空或带固定默认值，同时覆盖 `app/models/`、`app/fix_db_columns.py` 与 `scripts/upgrade_schema.py` 模型驱动显式迁移；`sales_order_detail.html` 仅向 `admin`/`warehouse`/`production`/`sales` 显示下推按钮并严禁向 `finance`/`viewer` 暴露写控件；同步更新因 `app/app.py` 顶部新增导入与注册导致的 `INVENTORY_TRUTH.md` 10 处行号引用。
- 修复：① `app/models/master_data.py` 新增可空列 `Material.supply_type`、`Material.lead_time_days`；`app/models/documents.py` 新增 `BOMItem.scrap_rate`、`ProductionRequisition.(work_order_id, requisition_kind, over_issue_reason)`、`InOrder.(source_work_order_id, work_order_in_kind)` 及核心表 `WorkOrder`、`WorkOrderMaterial`（含 `__all__` 显式导出）并登记 `'WO'` 序列保留；`app/fix_db_columns.py` 补齐 `_ensure_work_order_extension_columns`；② 新建零耦合纯函数服务 `app/services/work_order_service.py`（7 个公开函数覆盖状态机 `draft/released/in_progress/completed/closed`、BOM 多级损耗展开快照、防环/最大深度拦截、进度/齐套/超领计算与销售下推余量扣减）；③ 新建 `app/routes/work_order.py`（列表、Excel 导出、新建草稿、编辑、详情、下达冻结、反下达、结案、反结案、删除草稿与 `POST /sales/<id>/create_work_order`，全 POST 入口接入 Pydantic 校验与 RBAC/操作审计）；`app/routes/sales.py` `sales_order_detail` 透传关联工单与可下推余量；`app/app.py` 注册路由、`'WO'` 编号前缀并将 `'work_order'`/`'work_order_material'` 纳入 `MATERIAL_MERGE_REF_TABLES` 防孤儿清单；④ 新建 `work_order_list.html`、`work_order_add.html`、`work_order_detail.html`（声明 `uses_date_picker` 及记录链接 `target="_blank" rel="noopener"`），增强 `sales_order_detail.html` 下推入口与关联卡片，并在 `base.html` 库存/生产/财务导航挂载 `/work_order`（保持内联 `<script>` CSP Hash 不变）；⑤ 同步 `verify_document_number_conflicts_20261108.py`、`test_document_number_selection_20261109.py` 合成 `'WorkOrder'` 映射及 `INVENTORY_TRUTH.md` 行号，版本号递增至 `2026.12.157`。
- 回归：新增 `tests/test_work_order_batch1_20261209.py`（Part A1 全 7 个纯函数 A9 单测、Part A2 菜单/RBAC/CSP Hash 与 `upgrade_schema.py` 合成存量库建表加列幂等校验、Part B `_IS_LINUX_ISOLATED` 隔离内存库端到端集成测试）；本地通过 `py_compile`、全模板 Jinja2 校验、`pytest --noconftest`、`scripts/lint_no_raw_post_fetch.py`、R8 文件备份法回退演练及 `scripts/lint_wms_rules.py --staged`（0 违规）；完整端到端集成测试交由目标 SHA 远程 CI 验收。
- 生效确认：随后续生产基线合并上线；当前已随 `v2026.12.171`（`3687c823b460f8196e73f790826b518d8099c92d`）完成远端三工作流 CI 全绿验收（`WMS CI` #2701、`WMS AI Verification` #2995、`Android APK Build` #1004），并封存上线生产运行（`C:\wms_releases\20261210_prod_trial2_3687c823`）且通过 6 步真机全流程复验。
- 收口补充（`2026.12.158` → `2026.12.159`）：`tests/test_work_order_batch1_20261209.py` 将销售详情页按钮权限检查改为 `BeautifulSoup` 精确 DOM 匹配（`button[onclick="createWorkOrders()"]`）与只读角色 POST 403 双重校验，并在尾部增加 `w.db.session.remove()` 清理收口 `WMS CI #2687`；同时保持 `app/services/document_edit_guard.py::NEW_DOCUMENT_INTENTS` 原有 15 项锁死契约不变（使 `/sales/<id>/create_work_order` 保持纳入页面修订版本检查），版本递增至 `2026.12.159`。

### BUG-2026-12-09-014: 补齐「生产工单管理（WorkOrder / MO）+ 轻 MRP」批 2——独立「生产管理」一级模块及领退料/完工入库原子联动闭环

- 根因：① 原 `app/templates/base.html` 缺少独立的「生产管理」一级模块，将「生产工单」「工单领料」「委外管理」混在「库存管理」之下（且 `production` 角色菜单标题也误写为「库存管理」）；② 生产工单尚无法一键下推「工单领料（标准/超领补料）」「生产退料」与「完工产品入库」草稿，且在各单据完成、反提交及修改已完成入库数量时未在同一事务内回写工单已领、已退、已完工量与工单状态；③ 《工单领退料明细表》《工单用料分析表》尚未按关联工单冻结 BOM 快照和直接工单退料单聚合并列示超领偏差。
- 同类点已排查：完整排查全部 `ProductionRequisition`（`complete_requisition`、`revert_requisition`、`create_requisition_return_draft`）与 `InOrder`（`complete_in_order`、`batch_complete_in_order`、`update_completed_in_order`、`revert_in_order`、`batch_revert_in_order` 及手机确认 `mobile_scan_draft_confirm`）过账/反提交/改数写入通道，统一在同一写锁事务内前置校验工单状态并在提交前调用 `sync_work_order_execution_from_db`（只 `flush()` 不私自 `commit()`）；严守所有下推一律生成 `pending` 草稿、扣增库存 100% 沿用既有 `apply_stock_delta` 三账引擎，绝不另开库存写入口；`BOM表管理` 按既有导航契约继续保留在「基础资料」。
- 修复：① `app/templates/base.html` 新增独立「生产管理」一级模块（含 `/work_order`、`/requisition`、`/subcontract` 及《工单领退料明细表》《工单用料分析表》《委外加工执行表》，按 RBAC 向 `admin`/`warehouse` 展示《委外加工费对账单》），并从「库存管理」彻底移除全部生产单据与生产/委外报表及伪装标题，保持内联脚本 CSP Hash 不变；② `app/services/work_order_service.py` 扩展 4 个纯函数（`compute_work_order_pushable_issue_lines`、`validate_work_order_issue_request`、`compute_work_order_pushable_return_lines`、`recompute_work_order_state`），并新建 `app/services/work_order_sync.py`（`check_work_order_allows_execution_change`、`sync_work_order_execution_from_db`）在事务内聚合计算 `issued_qty`/`returned_qty`/`completed_quantity`、计划外超领自动补行与状态机（`released` ↔ `in_progress` ↔ `completed`、`closed` 拦截）；③ `app/routes/work_order.py` 与 `app/templates/work_order_detail.html` 开放 `POST /work_order/<id>/create_requisition`（超领强制填写 `over_issue_reason`）、`/create_return_in` 与 `/create_finished_in` 及配套交互弹窗，全部采用 Pydantic 与 `WMS.api.postRaw`；④ `app/routes/requisition.py`、`app/routes/in_order.py` 与 `app/routes/mobile.py` 全量接入事务内工单状态门禁与回写同步；⑤ `app/app.py` 新增 `_collect_work_order_return_map`（排除已按原领料单匹配的退料防重复计数）并升级 `_build_requisition_variance_report`（优先按工单冻结计划用量核对超领/节料）与 `_sql_paged_requisition_report`。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.160`。
- 回归：新增 `tests/test_work_order_batch2_20261209.py`（Part A1 全 6 个新增服务函数 A9 独立单测、Part A2 独立「生产管理」菜单角色隔离/CSP Hash 与零裸 fetch 契约、Part B `_IS_LINUX_ISOLATED` 端到端全闭环及反提交/结案拦截集成测试）；本地通过 `py_compile`、Jinja2 模板语法校验、`pytest --noconftest`（含批 2、批 1、报表更名、`test_inventory_truth_line_refs`、前端与导航契约）、`scripts/lint_no_raw_post_fetch.py`、R8 文件备份法回退演练及 `scripts/lint_wms_rules.py --staged`（0 违规）；完整端到端集成测试交由目标 SHA 远程 CI 验收。
- 生效确认：已随 `v2026.12.171`（`3687c823b460f8196e73f790826b518d8099c92d`）完成远端三工作流 CI 全绿验收（`WMS CI` #2701、`WMS AI Verification` #2995、`Android APK Build` #1004），并封存上线生产运行（`C:\wms_releases\20261210_prod_trial2_3687c823`）且通过 6 步真机全流程复验。
- 收口补充（`2026.12.161`）：① `app/models/documents.py` 在 `WorkOrder.requisitions` 与 `WorkOrder.in_orders` 补齐 `backref=db.backref('work_order' / 'source_work_order', lazy='select')`，修复 `_build_requisition_variance_report` 调用 `joinedload(ProductionRequisition.work_order)` 引发 500 错误；② 清理 `app/routes/in_order.py::delete_in_order` 误插入的同步检查，并将 `in_order.py`、`requisition.py`、`mobile.py` 中的 `from services.work_order_sync import ...` 收进 `work_order_id`/`source_work_order_id` 非空判断分支内按需导入，零改动兼容全部 5 个 AST 孤立沙箱子进程测试；③ `tests/test_work_order_batch2_20261209.py` 补充模型反向关系离线断言。


### BUG-2026-12-10-001: 生产工单与轻 MRP（批 3）——轻 MRP 批次算料引擎、结果模型与三类草稿下推闭环

- 审计编号：MO-MRP-BATCH3。既有 WMS 仅具备单仓手工安全库存预警（不展开 BOM、不扣半成品现存、无法生成工单/委外草稿），缺乏面向制造厂的物料需求计划（MRP/LRP）能力。
- 根因：以台湾鼎捷「易飞 ERP」批次需求计划（LRP）为业务样板，建立零耦合逐阶低层码净需求递推底座，把销售订单、生产工单、现存、已分配占用、在途供给与多级 BOM 串联为可审计、可追溯、可分批下推草稿的轻 MRP 工作台；新增引用物料表同步登记 `MATERIAL_MERGE_REF_TABLES`，严格保持单据草稿铁律与 R2 多仓隔离。
- 修复：① `app/models/documents.py` 与 `app/app.py` 新增 `MrpRun`、`MrpRunItem` 数据模型、`MRP` 单号序列，并将 `mrp_run_item` 纳入 `MATERIAL_MERGE_REF_TABLES`；② 新建零耦合纯函数引擎 `app/services/mrp_engine.py`（`compute_mrp_low_level_codes`、`run_mrp_calculation`、`validate_mrp_push_items`、`compute_mrp_run_status`），实现低层码汇聚、半成品现存抵扣不重复展开子件、负库存缺口吸收、BOM 环路/最大层深拦截、提前期倒排与需求溯源；③ 新建路由 `app/routes/mrp.py` 与前端模板 `mrp_workbench.html`、`mrp_detail.html`、`base.html` 菜单入口，支持按销售订单/工单/全量去重混合/手工试算 4 种范围算料、分批勾选下推采购申请/生产工单/委外订单草稿、Excel 导出（带 `price_dimension_enabled` 脱敏）与未下推批次删除。改动涉及模板，**生产需重新打包重启 WMS 服务并执行 `upgrade_schema.py` 升级两张新表后生效**。版本号递增至 `2026.12.163`。
- 验证：新增 `tests/test_mrp_batch3_20261210.py`（Part A1 纯函数 A9 单测、Part A2 菜单/CSP/模板/ORM/`schema_upgrade` 离线契约、Part B `_IS_LINUX_ISOLATED` 端到端集成测试）；本地通过 `py_compile`、Jinja2 模板语法校验、`pytest --noconftest`、R8 文件备份法回退演练及 `scripts/lint_wms_rules.py --staged`（0 违规）；完整应用与 Part B 集成测试交由目标 SHA 远程 CI 验收。
- 生效确认：已随 `v2026.12.171`（`3687c823b460f8196e73f790826b518d8099c92d`）完成远端三工作流 CI 全绿验收（`WMS CI` #2701、`WMS AI Verification` #2995、`Android APK Build` #1004），并封存上线生产运行（`C:\wms_releases\20261210_prod_trial2_3687c823`）且通过 6 步真机全流程复验。
- 收口补充（`2026.12.164`）：修复 CI `#2693` 暴露的 5 项既有契约兼容项——① `mrp_detail.html` 补齐 `{% set uses_date_picker = true %}` 并为导出链接携带全部筛选参数 `only_shortage`/`supply_type`/`search`，同步升级 `app/routes/mrp.py::mrp_export` 支持按 `supply_type`/`search` 筛选导出；② `mrp_workbench.html` 记录级 `mrp_detail` 链接补齐 `target="_blank" rel="noopener"`，`mrp_detail.html` 重置筛选改为 `<button type="button">` 同页重载；③ `tests/test_document_number_selection_20261109.py` 与 `tests/verify_document_number_conflicts_20261108.py` 沙箱模型表同步补充 `'MrpRun': 'run_no'` / `'MRP'` 序列契约。

### BUG-2026-12-10-002: 生产管理模块只读审计（修复批 A）——清零 11 项 P0 阻断及核心并发/多仓/环路/真闸缺陷

- 审计编号：PROD-AUDIT-BATCH-A（覆盖 `PROD-P0-01`~`PROD-P0-11`、`PROD-P1-01`/`03`/`06`/`07`）。
- 根因：① 主数据 `Material.supply_type` / `lead_time_days` 与 `BOMItem.scrap_rate` 仅建表列未开放表单/保存/导入导出，致 MRP→委外下推死锁且提前期/损耗率恒为 0；BOM 删前漏查 `WorkOrder` 且缺多级环路与停用料导入拦截；② 轻 MRP 存在多级环路抬高祖先层级致下游子树静默丢失、单仓算料串入无仓库 PO/PR 在途、`draft` 草稿工单计入在途、`mixed` 模式对 MRP 下推在制工单双重算料、跨仓工单未按收/发仓分仓、预写草稿 `wo.materials` 污染改单与二次算料；③ 轻 MRP（`limit(600)`）与新建工单/超领（`limit(800/500)`）静默截断，切料不清空旧 BOM；④ 工单与 MRP 全系下推/变更缺并发写锁/幂等/防抖；已完成入库增删行后 ORM 集合缓存陈旧致 `sync_work_order_execution_from_db` 与库存脱节；领料/退料草稿改数或完成过账缺超领原因与防超退真闸、领料反提交不拦已退料；⑤ `sales` 下推工单跳转 403、`warehouse` 下推领料/委外单后无权编辑与发收货过账；《工单领退料明细表》在 `price_dimension_enabled=0` 时网页与导出仍泄露金额。
- 同类点已排查：完整核查 `app/routes/material.py`、`bom.py`、`export.py`、`mrp.py`、`work_order.py`、`requisition.py`、`in_order.py`、`mobile.py`、`subcontract.py`、`app/services/mrp_engine.py`、`work_order_sync.py`、`app/app.py`、`utils.py` 及 12 个模板/JS；严格保持 `material.html` 列表列序、BOM 假 ORM/Node VM 20 项历史契约、`base.html` 内联脚本 CSP Hash 与零裸 `fetch(`。按用户拍板（方案 1）向 `warehouse` 开放工单领料与委外发/收货执行过账权限（委外单头保持 `production` 管辖）并同步更新 `test_inventory_audit_permissions.py` 与 `test_document_table_transport_runtime.py`。
- 修复：① 开放物料 `supply_type`/`lead_time_days` 与 BOM `scrap_rate` 全链路表单、导入导出、序列化，并补 `WorkOrder` 删前引用、多级环路与停用料拦截；② 修复 `mrp_engine.py` 环路不抬高祖先层级及扫描切断回边、保留下游非环子树；③ 修复 `mrp.py` 单仓不串无仓 PO/PR、排除 `draft` 工单在途、`mixed` 防 MRP 下推工单双重算料与跨仓严格分仓、不预写草稿 `wo.materials`；④ 轻 MRP 工作台、新建工单与超领补料全面切换 `WMS.MaterialPicker.create` 异步选料（`/api/material/search`）并强制校验 `bom.product_code == material.code`；⑤ 为 `mrp.py` 与 `work_order.py` 全写/下推路由补齐 `_acquire_order_write_lock` + `@web_document_command_idempotent` + 前端防抖，在 `work_order_update` 复核销售剩余可推量；⑥ `work_order_sync.py` 加 `.populate_existing()`、`in_order.py` 加 `expire(order, ['items'])` 并接入统一三道执行真闸（`check_work_order_requisition_over_issue`、`check_work_order_return_remaining`、`check_work_order_requisition_revert_allowed`）；⑦ `sales` 放行只读工单、`warehouse` 与 `production` 共享领料及委外发收货过账，并补全 `_sql_paged_requisition_report`/`_build_report_filters`/`_build_report_excel_download`/`_build_report_payload` 价格脱敏。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.165`。
- 验证：新增 `tests/test_production_audit_batch_a_20261210.py`（Part A 离线与 Part B `_IS_LINUX_ISOLATED` 集成全闭环）；本地通过 `py_compile`、12 模板 Jinja2 语法校验、`pytest --noconftest`（164 passed / 0 failed）、`node tests/test_bom_history_browser_20261113.cjs`（20/20 passed）、`scripts/lint_wms_rules.py`（0 违规）、`scripts/lint_no_raw_post_fetch.py`（0 违规）及 R8 文件备份法回退演练（4/4 核心断言回退即失败）；完整 Part B 与关联全量回归交由目标 SHA 远程 CI 验收。
- 生效确认：已随 `v2026.12.171`（`3687c823b460f8196e73f790826b518d8099c92d`）完成远端三工作流 CI 全绿验收（`WMS CI` #2701、`WMS AI Verification` #2995、`Android APK Build` #1004），并封存上线生产运行（`C:\wms_releases\20261210_prod_trial2_3687c823`）且通过 6 步真机全流程复验。

### BUG-2026-12-10-003: 修复批 A `WMS CI #2695` 回归收口——BOM 导入缩进修复、AST 沙箱解耦与既有测试契约同步

- 审计编号：PROD-AUDIT-BATCH-A-CI-FIX。收口 `8916b054` 提交后 `WMS CI #2695` 暴露的 5 类失败：① `app/routes/bom.py::_prepare_bom_items` 调用新增模块级 `_parse_bom_scrap_rate`，触发 `tests/test_document_command_family_source_20261114.py` 源函数 AST 沙箱 `NameError`；② `app/routes/requisition.py::revert_requisition` 把 `from services.work_order_sync import check_work_order_requisition_revert_allowed` 放在 `work_order_id` 条件块外，导致 `tests/test_four_domain_recorded_quantity_20261113.py` 39 个普通领料沙箱用例因缺少该服务模块抛出 `ModuleNotFoundError`；③ `app/routes/bom.py::import_bom` 将单位/单价校验错放在无 `material_code` 的 `else:` 分支，导致三列老格式 BOM 导入及混合行 `UNKNOWN-M` 校验均失败返回 400（`tests/test_bom_lifecycle_audit.py` L138/165/194）；④ 两处既有测试随批 A 已拍板规则产生预期语义漂移（`tests/test_requisition_bom_picker.py` 仍期待 `warehouse` 不可见 `#openBomRequisition`，与方案一冲突；`tests/test_bug_2026_09_07_017_requisition_sql_pagination.py::test_T6` 未在测试夹具显式启用 `price_dimension_enabled='1'` 导致 `/report/api/requisition` 脱敏后报 `KeyError: 'amount'`）；⑤ `tests/test_production_audit_batch_a_20261210.py` Part B 缺 `X-Requested-With: XMLHttpRequest`、`/requisition/save_table` 与 `/in_order/<id>/update_completed` 缺 `X-WMS-Document-Revision`、`mixed` 模式未清除阶段 1 手工干扰草稿、以及 `/report/api/requisition` 返回键误写为 `key`/`rows`。
- 同类点已排查：核查 `in_order.py`、`requisition.py` 与 `mobile.py` 全部 `from services.work_order_sync import ...` 调用点均严格受工单关联或已完成直推退料前提条件保护，确保不影响零依赖 AST 沙箱提取；保留 `app/routes/bom.py` 四函数提取签名及 `test_requisition_bom_picker.py` 对只读角色（`viewer`）的负向断言。
- 修复：① `app/routes/bom.py` 在 `_prepare_bom_items` 内局部解析并校验 `scrap_rate`，恢复 `import_bom` 中 `if material_code:` 与三列老格式的分支缩进；② `app/routes/requisition.py::revert_requisition` 仅在关联工单或存在已完成直推退料单时延迟导入并校验 `check_work_order_requisition_revert_allowed`；③ 同步 `tests/test_requisition_bom_picker.py`（`warehouse -> True`、`viewer -> False`）与 `tests/test_bug_2026_09_07_017_requisition_sql_pagination.py`（`test_T6` 通过 `set_system_setting('price_dimension_enabled', '1')` 启用价格维度）；④ 将 `tests/test_production_audit_batch_a_20261210.py` Part B 拆分为职责清晰的独立闭环用例，补齐 `XMLHttpRequest`、`document_post` 修订头、净需求 `mixed` 隔离、`set_system_setting('price_dimension_enabled', '0')`、Excel 表头无金额与 `#reportAmountCard[hidden]` DOM 隐藏断言。版本号递增至 `2026.12.168`。
- 验证：本地通过 `py_compile`、`pytest --noconftest`（`test_document_command_family_source_20261114.py`、`test_four_domain_recorded_quantity_20261113.py` 157 用例、`test_bom_history_contract_20261113.py`、`test_production_audit_batch_a_20261210.py`、`test_mrp_batch3_20261210.py`、`test_f4_4_ledger_split.py`、`test_inventory_truth_line_refs.py` 全过）、`node tests/test_bom_history_browser_20261113.cjs`（20 passed）、`scripts/lint_wms_rules.py --staged` 与 `scripts/lint_no_raw_post_fetch.py`（0 违规）；完整 Linux 隔离测试与全分片回归交由目标 SHA 远程 CI 验收。
- 生效确认：已随 `v2026.12.171`（`3687c823b460f8196e73f790826b518d8099c92d`）完成远端三工作流 CI 全绿验收（`WMS CI` #2701、`WMS AI Verification` #2995、`Android APK Build` #1004），并封存上线生产运行（`C:\wms_releases\20261210_prod_trial2_3687c823`）且通过 6 步真机全流程复验。

### BUG-2026-12-10-004: 生产模块 v2026.12.168 现场试跑卡点专项修复（超领原因框、MRP 非锁死与选料浮层、领退料明细口径对齐、价格维度开关与壳层标签跳转）

- 审计编号：PROD-TRIAL-FIXES-20261210。在隔离浏览器真机全流程（新建含属性物料 → 建含损耗 BOM → 轻 MRP → 下推并执行工单领退料与完工入库 → 查看报表与系统设置）实操试跑中暴露 4 项卡点：① 工单下推的领料单编辑页 `/requisition/<id>` 未渲染 `over_issue_reason` 录入框，操作员改大领料触发超领拦截后无法就地补原因；② 轻 MRP 工作台 `/mrp` 中 `submitMrpRun()` 调 `WMS.api.postRaw` 缺 `.catch/.finally` 报错后 `#btnRunMrp` 永久锁死，且手工试算选料 `.material-dropdown` 被表格容器裁切；③ 《工单领退料明细表》未折算关联工单直推生产退料，多单领料场景下退料仍记 0 导致与《工单用料分析表》净领口径差；④ `/system_settings` 未开放 `price_dimension_enabled` 开关，且桌面壳层 iframe 内打开 `/mrp/<id>` 点击已下推单据链接无反应。
- 同类点已排查：完整核查 `mrp_detail.html`、`work_order_add.html`、`work_order_detail.html` 全部 `WMS.api.postRaw` 调用，补全 `work_order_detail.html`（`woDeleteDraft`、`submitCloseWo`、`workOrderEditForm`）`.catch()` 异常恢复；保留 `document_table_form.html` 普通领料提交与 `test_bom_history_browser_20261113.cjs` 20 项 Node VM 契约；保持 `base.html` 内联 `<script>` CSP Hash 未改动，且所有前端脚本保持零裸 `fetch(`。
- 修复：① `app/app.py::_render_requisition_form` 透传 `work_order_id`、`requisition_kind`、`over_issue_reason`，`app/templates/document_table_form.html` 在关联工单或补充领料场景展示 `name="over_issue_reason"`，且 `collectHeader()` 仅当 DOM 存在该控件时写入 payload；② `app/templates/mrp_workbench.html` 将 `.mrp-floating-dropdown` 挂到 `document.body` 动态 `fixed` 定位并在删行时清理，`submitMrpRun()` 加前置空选校验 + `.catch()` + `.finally(btn.disabled = false)`，`deleteMrpRun()` 与 `work_order_detail.html` 同步补齐 `.catch()`；③ `app/services/operations_reports.py` 新增 `allocate_work_order_returns_to_requisitions()`，`app/app.py` 新增 `_work_order_return_totals_by_wo_id()` 并在 `_sql_paged_requisition_report`（含内存导出路径）按工单内领料 `(date, id)` 倒序分摊直推退料并对齐净领口径；④ `app/app.py::SYSTEM_SETTING_GROUPS` 开放 `price_dimension_enabled`（默认 `'0'`，仅 `admin` 可存），`app/static/js/app.js` 新增桌面壳层内点击站内非导出/打印 `target="_blank"` 链接委托 `window.parent.WmsTabs.open`。同步校准 `INVENTORY_TRUTH.md` 行号引用。改动涉及模板与前端 JS，**生产需按需部署并重启 WMS 服务后生效**。版本号递增至 `2026.12.169`。
- 验证：新增 `tests/test_production_trial_fixes_20261210.py`（Part A 纯函数 A9 单测与模板/JS 契约 + Part B `_IS_LINUX_ISOLATED` 端到端 HTTP 验证）；本地通过 `py_compile`、Jinja2 模板语法校验、`pytest --noconftest` 关联回归套件（含 `test_inventory_truth_line_refs.py` 23 passed、`test_f4_4_ledger_split.py`、`test_document_command_family_source_20261114.py`、`test_four_domain_recorded_quantity_20261113.py` 等）、`node tests/test_bom_history_browser_20261113.cjs`（20/20 passed）、R8 文件备份法回退验证（旧版 4 failed / 恢复新版 4 passed）及 `scripts/lint_wms_rules.py --staged` / `scripts/lint_no_raw_post_fetch.py`（0 违规）；完整 Part B 与全分片测试交由目标 SHA 远程 CI 验收。
- 生效确认：目标 SHA `3687c823b460f8196e73f790826b518d8099c92d`（`v2026.12.171`）三工作流 CI（`WMS CI` #2701、`WMS AI Verification` #2995、`Android APK Build` #1004）全绿验收，已完成冷备并在 `18088` 隔离环境与生产环境 `C:\wms_releases\20261210_prod_trial2_3687c823` 完成 6 步真机全流程复验上线。
- 收口补充（`2026.12.170`）：修复 CI `#2699` 暴露的 2 项契约检查——① 将桌面壳层 iframe 嵌入态 `target="_blank"` 点击委托 IIFE 从 `app/static/js/app.js` 迁移至已加载的拆分模块 `app/static/js/document-share-and-visits.js`（零改动 `base.html`），使 `app.js` 严格保持在 4200 行预算以内；② `tests/test_production_trial_fixes_20261210.py::test_part_b_requisition_edit_page_over_issue_reason_http` 改用 `BeautifulSoup(...).select_one('input[name="over_issue_reason"]')` 精准校验普通领料与工单领料表单控件，避免被页尾 JS 选择器文本误判。
- 现场试跑收口补充（`2026.12.171`）：针对 `18088` 隔离库 6 步真机试跑暴露的两处真实体验缺陷完成收口——① `app/templates/mrp_detail.html` 下推状态与单号列增加 `text-nowrap`、`d-inline-block text-nowrap fw-semibold` 防止长单号折行造成中点点击落空（命中 `<td>` 而未触发 `<a>` 与壳层新页签），并在 `mrp_workbench.html` 算料跳转与 `mrp_detail.html` 筛选/重置处保留 `?embedded=1` 嵌入上下文；② `app/templates/report_view.html` 对 `requisition`/`inventory`/`inventory_analysis`/`summary` 在 AJAX `loadData()` 后同步更新 `reportAmountCard.hidden`，关闭价格维度切回旧页签直接点「查询」立即隐藏汇总卡片不再残留 `-`。

### BUG-2026-12-10-005: 生产管理模块只读审计（修复批 B）与轻量收尾——委外 BOM 自动带料、轻 MRP 多次追溯/改属性、工单打印分页与子母追溯及 BOM 损耗提示

- 审计编号：PROD-AUDIT-BATCH-B（覆盖 `PROD-P1-02`/`04`/`05`、`PROD-P2-01`~`07`）。
- 根因：① 委外订单发料无法按成品启用 BOM 自动展开待发原料并扣除已发/待发草稿，一线需逐行手工录入；② 轻 MRP 仅单字段 `pushed_doc_id`/`pushed_doc_no` 记录最后一次下推，分批或拆单下推会覆盖前序单号追溯，且不支持按单行临时将自制/外购/委外属性互调；③ 生产工单列表缺标准分页、详情缺默认打印模板与半成品子母工单追溯下推，桌面壳层切回工单详情页签亦未自动刷新执行进度；④ BOM 明细表 `scrap_rate` 占位仅提示 `0 或 2%`，操作员易按纯数字 `5` 输入而触发 400。
- 同类点已排查：严格保持零 DDL（轻 MRP 全历史下推通过 `MrpRun.source_ids_json.push_history` 向后兼容存储）、零改动 `app/app.py`、`base.html` 与 `app/static/js/app.js`（保持 CSP Hash 与 `app.js <= 4200` 行预算，委外按 BOM 发料弹窗逻辑拆入 `app/static/js/subcontract-bom-issue.js` 避免触碰 `test_subcontract_transport_runtime.py` 内联脚本 `postRaw` 计数锁）；工单打印页复用 `_render_generic_document_print` 并显式传入 `total_amount=None` 与中文状态不泄露金额；母工单有子工单时同步锁死反下达/删除防止孤儿子单；回填 `BUG-2026-12-09-013`~`BUG-2026-12-10-004` 生产上线生效确认，并完成手机端生产入口现状只读盘点。
- 修复：① `app/services/work_order_service.py` 新增 `compute_subcontract_bom_issue_plan`、`collect_child_work_order_candidates`，`app/services/mrp_engine.py` 新增 `extract_mrp_item_push_history`、`append_mrp_push_history`、`can_override_mrp_item_supply_type`（全零耦合 A9 纯函数）；② `app/routes/subcontract.py`、`app/static/js/subcontract-bom-issue.js`、`app/templates/subcontract_detail.html`、`app/templates/subcontract_issue.html` 开放 `GET /subcontract/<id>/bom_issue_plan` 与 `POST /subcontract/<id>/create_bom_issue_draft`，支持委外详情与发料新增模态框按 BOM 一键展开并生成 `pending` 发料草稿（排除停用料、扣除已发与待发草稿、守卫库位）；③ `app/routes/mrp.py` 与 `app/templates/mrp_detail.html` 打通 `POST /mrp/<id>/item/<item_id>/supply_type` 临时调属性（仅影响本行不改物料主档）与多次下推全历史单号列表/Excel 多单号导出；④ `app/routes/work_order.py`、`app/templates/work_order_list.html`、`app/templates/work_order_detail.html` 开放 `GET /work_order/<id>/print`、列表分页、导出「母工单号」列、`POST /work_order/<id>/create_child_work_order` 与半成品子母工单双向追溯卡片及切回页签自动同步；⑤ `app/templates/document_table_form.html` 优化损耗率占位与悬停提示（`0.05 或 5%`）。改动涉及模板与静态 JS，**生产需按需部署并重启 WMS 服务后生效**。版本号递增至 `2026.12.172`。
- 验证：新增 `tests/test_production_audit_batch_b_20261210.py`（5 个 A9 同名纯函数单测 + Part A 离线契约 + Part B `_IS_LINUX_ISOLATED` 端到端集成）；本地通过 `py_compile`、Jinja2 模板语法校验、`pytest --noconftest` 关联套件、`node tests/test_bom_history_browser_20261113.cjs`（20/20 passed）、R8 文件备份法回退演练及 `scripts/lint_wms_rules.py --staged` / `scripts/lint_no_raw_post_fetch.py`（0 违规）；完整 Part B 与全分片回归交由目标 SHA 远程 CI 验收。
- 生效确认：已确认生效（目标 SHA `3539019fe356564bc7c35961e8c8021c6a211c37` / `v2026.12.172` 三工作流全绿后，已完成冷备 `C:\wms_backups\operations_20261105_c6048a09\pre_deploy_20261210_3539019f\inventory.db` 校验并部署至 `C:\wms_releases\20261210_prod_batchb_3539019f` 上线运行）。

### BUG-2026-12-10-006: 手机端出入库明细与网页退货质量分析表按单方向筛选时仍展示反向合计

- 现场证据：手机 App「出入库明细」截图显示，选中「出库」筛选时汇总卡仍同时展示「笔数 7 / 入库合计 0 / 出库合计 25」；选中「入库」筛选时仍同时展示「笔数 7 / 入库合计 25 / 出库合计 0」，导致用户误以为选单向却显示了反向合计。
- 根因：`InOutDetailReportScreen.kt` 的 `InOutSummaryContent(summary)` 未接收当前选中的筛选方向 `uiState.direction`，始终无条件渲染「笔数」「入库合计」「出库合计」三格；当选中单向（`IN`/`OUT`）时，后端接口按过滤后全集返回反向合计 `0`，界面仍把反向 `0` 卡片渲染出来引发误解。
- 同类点已排查：全仓检索 Android 全部报表/扫码/期初/盘点屏幕、H5 移动模板与 PC 网页报表汇总摘要，确认 Android 其他 3 张报表（每日报表/库存日报/库存台账）无单向开关不涉此问题；发现 PC 网页《退货质量分析表》存在同根因缺陷——`app/services/aging_return_reports.py::summarize_return_quality_rows` 未接收 `return_direction`，用户选择「仅采购退货」或「仅销售退货」时 `breakdown_text` 仍同时拼出两方向 `0 次` 与 `¥0.00`。已将其纳入本批同步修复，并保留 `summary` 原有数值键（`purchase_return_count`/`sales_return_count`/`purchase_return_amount`/`sales_return_amount`）兼容既有接口契约。
- 修复：① `app/android-native-wms/app/src/main/java/com/factory/wms/ui/screens/InOutDetailReportScreen.kt` 将 `InOutSummaryContent` 扩展 `direction: InOutDirection = InOutDirection.ALL`（由调用处传入 `uiState.direction`）：选「全部」维持 2 行 3 格（笔数 + 入库合计 / 出库合计），选「入库」仅展示 1 行 2 格（笔数 + 入库合计），选「出库」仅展示 1 行 2 格（笔数 + 出库合计）；② `app/services/aging_return_reports.py::summarize_return_quality_rows` 增加 `return_direction='all'` 并在 `app/app.py` 传入 `ret_dir`，按所选方向裁剪 `breakdown_text` 的次数与金额展示；③ 递增 Android `v3.9.92 (116)` 与后端 `v2026.12.174`。
- 回归：新增 Android Robolectric 实渲染单测 `app/android-native-wms/app/src/test/java/com/factory/wms/InOutSummaryDirectionTest.kt`（三方向展示与 `assertDoesNotExist()` 及 2x 字号零溢出）、Python 回归锁 `tests/test_bug_2026_12_10_006_direction_summary.py`，同步加强 `tests/test_android_native_ui_20261114.py`、`tests/verify_in_out_detail_android_page.py` 与 `tests/test_report_audit_batch6_sub4_20261209.py`；执行 R8 文件备份法回退验证（回退后新用例失败、恢复后全绿）。
- 生效确认：待确认（待目标 SHA 的 `Android APK Build`、`WMS CI`、`WMS AI Verification` 全绿并安装新 APK 到现场手机后由使用人核验；服务端如同步部署退货质量分析表改动能重启后生效）。
- 收口补充（`v3.9.93 (117)` / `v2026.12.175`）：修复 `1216d026a` 在远程 CI 暴露的两项本任务收口问题——① `InOutSummaryDirectionTest.kt` 补齐 `androidx.compose.ui.test.*` 导入并将大字体测试拆为两个独立 `@Test`（修复 `compileReleaseUnitTestKotlin` 编译失败）；② 递增 Android `v3.9.93 (117)`（避开 `android-apk-digest-v116` 占位）并同步 `tests/test_mobile_stock_ledger_page.py::test_T8_version_bumped` 版本基线；③ 注记：前序并行提交 `f21a4f8af` 引起的 4 项 `RetrofitClient` 契约失败与 `#1005` 既有 `unit-test` 失败归属该并行任务，按 AGENTS §三各自闭环原则不越界修改。

### BUG-2026-12-10-007: 补齐手机端工单领料扫码入口（H5 移动端闭环 + 双通道 API + 打印单二维码角标）

- 审计编号：MOBILE-REQUISITION-PHASE1-20261210。
- 根因：生产工单（`WO`）与 PC 端工单领料流程已完成闭环，但手机 H5 工作台缺少「工单领料」入口与移动端扫码定位/核料过账流程，车间领料需回到电脑端办理，且工单打印页与领料单打印页未展示单号二维码角标。
- 同类点已排查：严格遵守零 DDL、零改动 `app/app.py`、`base.html`、`app.js`、`_mobile_app_nav.html`（守卫 5 格底栏）与 `mobile_scan.html`（守卫 5 Tab）；保留 `mobile_pick_confirm.html` 微信免登签收语义不变；移动页面与 API 全链路不输出任何单价/金额字段；共用事务内核 `complete_requisition_in_tx` 统一 PC `complete_requisition` 与手机过账入口，保证三账守恒（`apply_stock_delta`）、工单状态同步与库位/超领原因真闸口径一致。
- 修复：① 新建 `app/services/mobile_requisition_service.py`（A9 纯函数：`parse_mobile_requisition_scan_code`、`apply_mobile_scan_verify_hit`、`validate_mobile_requisition_overrides`）；② 新建 `app/services/requisition_completion.py::complete_requisition_in_tx` 并重构 `app/routes/requisition.py::complete_requisition` 委托共享内核，支持 `commit=False` 单事务提交与写锁内修订令牌校验；③ 新建 `app/routes/mobile_requisition.py` 并在 `app/routes/mobile.py::register_mobile_routes` 挂载 7 个页面与双通道（Session + Bearer Token）API 路由（`/mobile/requisition` 自动跳转 `?mobile=1` 启用 H5 壳、`tasks`、`detail`、`resolve_scan`、`from_work_order`、`complete`、`quick_pick`，含 R2 多仓实时库存、`409 UNSCANNED_CONFIRM_REQUIRED` 未扫二次确认与 `409 DOCUMENT_EDIT_CONFLICT` 并发锁）；④ 更新 `app/templates/mobile_home.html` 增加「工单领料」卡片（`admin`/`warehouse`/`production` 可见），新建 `app/templates/mobile_requisition.html` 与 `app/static/js/mobile-requisition.js`（复用 `cdn/zxing-library-0.23.0.min.js`、`isSecureContext`、`pagehide` 释放流、`WMS.api` 零裸 `fetch`、`X-Idempotency-Key`）；⑤ 更新 `app/templates/requisition_print.html`、`app/templates/document_print.html` 与 `app/routes/work_order.py::work_order_print` 增加 `/api/qrcode/<no>` 单号二维码角标。改动涉及模板与静态 JS，**生产需按需部署并重启 WMS 服务后生效**。版本号递增至 `2026.12.176`。
- 回归：新增 `tests/test_mobile_requisition_scan_20261210.py`（4 项 A9 独立单测 + Part A 离线 Jinja2/JS/RBAC 契约 + Part B `_IS_LINUX_ISOLATED` 端到端集成）；本地通过 `py_compile`、Jinja2 模板编译、`pytest --noconftest` 关联离线套件、R8 文件备份法回退证明（回退后用例失败 `returncode=1`，恢复后全绿）与 `scripts/lint_wms_rules.py --staged` / `scripts/lint_no_raw_post_fetch.py`（0 违规）。
- 生效确认：已确认生效（目标 SHA `493fe06e7507ad2b16e2e6c5e2b43c9ff37f03d0` / `v2026.12.183` 在 `WMS CI` #2714、`WMS AI Verification` #3008、`Android APK Build` #1009 @ `74dadbdfd`、`Windows Portable Release` #729 等全部工作流绿色通过后，生产 `C:\wms_releases\20261210_qr_download_493fe06e` / `PID 15396` 已于 `127.0.0.1:8080` 上线运行，`wms-release.json` 核验 `source_sha` 与 `ui_sha` 均为 `493fe06e7507ad2b16e2e6c5e2b43c9ff37f03d0`，线上实测 `/mobile/requisition`、`GET /mobile/api/requisition/tasks` 与 `/static/js/mobile-requisition.js`（SHA-256 与仓库一致）均已生效）。
- 收口补充（`v2026.12.177`）：修复 `#2706` 暴露的三项收口契约问题——① `app/routes/mobile_requisition.py` 为 4 个 `/mobile/api/requisition/*` POST 双通道写接口补齐 `csrf.exempt`（仍保留 `@_web_or_api_role_required` 内的 `validate_session_write()` 网页会话 CSRF 校验），修复 `test_mobile_csrf_exemptions_only_cover_the_existing_dual_auth_write_endpoints`；② `app/templates/mobile_home.html` 将「工单领料」入口调整为 `.h5-requisition-banner` 独立卡片条（位于「期初库存」下方且不改变既有 10 张 `.h5-function-card`/`<strong>` 数量与顺序），修复 `test_h5_app_consistency_20261115` 与 `browser-material-entry` 首页卡片门禁；③ `tests/test_mobile_requisition_scan_20261210.py` 按操作人 `user_id` 签名绑定规则区分跨操作人 `409 DOCUMENT_EDIT_CONFLICT` 校验与当前 Bearer 操作人拉取最新修订后过账。
- 收口补充（`v2026.12.178`）：修复 `#2707` `changed-tests` 暴露的一步快捷领料写锁重入回滚问题——`mobile_api_requisition_quick_pick` 在 `_create_requisition_from_work_order_tx` 持 `WorkOrder` `BEGIN IMMEDIATE` 写锁并 `flush()` 生成领料草稿后，未带 `X-Idempotency-Key` 再次调用 `complete_requisition_in_tx` 时会二次进入 `_acquire_order_write_lock`（`app/app.py:28416`）触发 `db.session.rollback()` 冲掉新草稿。为 `complete_requisition_in_tx` 增加 `already_locked: bool = False`（供同事务一步过账传入 `already_locked=True` 跳过二次写锁重入），PC `complete_requisition` 与手机普通 `complete` 仍保持完整写锁校验。
- 收口补充（`v2026.12.181`）：修复 `#2708` / `#2711` 暴露的只读与低权角色页面拦截差异——`@require_role` 对 `viewer` 等非 `READ_ONLY_ROLES` 角色访问 HTML GET 页直接 `302` 跳转首页（带 `Accept: application/json` 与 API 返回 `403`），而对 `finance` 等 `READ_ONLY_ROLES` 默认放行；`app/routes/mobile_requisition.py::mobile_requisition_page` 显式增加 `if current_user.role not in ('admin', 'warehouse', 'production'): abort(403)` 使 `finance` 亦返回 `403`；并将 `tests/test_mobile_requisition_scan_20261210.py` Part B 拆分为 5 个独立短小端到端用例。

### BUG-2026-12-10-008: 收口 `f21a4f8af` 遗留的 `RetrofitClient` 源码契约冲突与 Android 单测回环主机兼容

- 根因：前序提交 `f21a4f8af` 放行局域网 HTTP 时，① 将 `RetrofitClient.setBaseUrl`/`setSession` 形参保持为 `url` 并用局部变量 `normalized` 接收规范化地址，且拆开 `chain.proceed(guardRequest(request, session, apiRequest))` 为多行，破坏了 `test_android_offline_identity_model_20261109.py`、`verify_bug_2026_08_24_006_daily_report_session_race.py`、`verify_bug_2026_08_11_003_retrofit_client_hardening.py` 四项既有离线安全契约；② `isPrivateOrLoopbackHost` 未涵盖 Linux/Ubuntu Runner 常见回环别名（`localhost.localdomain`、`ip6-localhost`、`ip6-loopback`），且 `android-build.yml` 的 `unit-test` 失败时无控制台注解摘要导致匿名页无法直接定位单测失败项。
- 同类点已排查：核查全部 Android 单测、离线身份模型测试、会话竞态与构建顺序校验，以及 `.github/workflows/android-build.yml` 关联基础设施测试（`verify_bug_2026_09_14_033_android_unit_test_infra.py`、`test_bug_2026_09_04_003_fixed_debug_keystore.py`），确保在不削弱任何既有安全断言且完整保留局域网 HTTP 放行与公网 HTTP 拦截语义的前提下收口兼容。
- 修复：① `app/android-native-wms/app/src/main/java/com/factory/wms/data/api/RetrofitClient.kt` 将 `setBaseUrl`/`setSession` 形参改回 `rawUrl`、局部变量用 `url` 接收规范化结果，恢复 `chain.proceed(guardRequest(request, session, apiRequest))` 形态（由 `guardRequest` 内部对 `apiRequest` 执行 `ensureAllowedTransport`），并扩展 `isPrivateOrLoopbackHost` 支持 `localhost.localdomain`/`ip6-localhost`/`ip6-loopback`；② `LanTransportSecurityTest.kt` 补充对应回环主机名断言；③ `.github/workflows/android-build.yml` 在 `unit-test` Job 补充 `if: failure()` 的 `Print failed unit test summary` 步骤（仅在失败时解析 `TEST-*.xml` 输出 `::error::` 注解）；④ 递增 Android `v3.9.94 (118)`（同步 `test_mobile_stock_ledger_page.py`）与后端 `v2026.12.179`。
- 回归：本地通过 `scripts/lint_wms_rules.py`（0 违规）、全套 `RetrofitClient` 契约与基础设施测试（`test_android_offline_identity_model_20261109.py`、`verify_bug_2026_08_24_006_daily_report_session_race.py`、`verify_bug_2026_08_11_003_retrofit_client_hardening.py`、`test_mobile_stock_ledger_page.py`、`verify_bug_2026_09_14_033_android_unit_test_infra.py`、`test_bug_2026_09_04_003_fixed_debug_keystore.py`、`test_f4_4_ledger_split.py`、`test_bug_2026_12_10_006_direction_summary.py`）以及 R8 文件备份法回退验证（回退 `RetrofitClient.kt` 后 4 项契约失败、恢复后全绿）。
- 生效确认：待确认（待推送目标 SHA 并验收 `Android APK Build`、`WMS CI`、`WMS AI Verification` 三工作流全部转绿）。

### BUG-2026-12-10-009: 非标工单完工入库转销售出库后漏记原订单实发

- 复现：审计 P0-01，关联工单完工入库 8 件，补客户后走旧产品入库转出库。隔离组件过账后成品库存减少 8，原销售订单行实发仍为 0。旧转换只写产品入库下推明细，没有写销售订单明细来源。
- 修复：已关联销售行的工单完工入库引导至原销售订单明细或对应的待处理草稿。销售详情按来源入库、未发余量和实际发货仓推荐数量，联查相应完工单。沿原销售订单过账并回写实发，按行保留合同及工程。无法确定销售来源的工单入库提示核对。普通独立产品入库的已有转出流程继续有效。
- 同类点已排查：产品入库详情、转出库、`copy_to_out` 别名、销售单笔和跨单下推，及在销售出库保存和完成时共用的余量校验。旧无销售行草稿被挡住，已完成的旧转换与当前明细有关而来源待核时阻止再次发货。旧出库可在原入库联查，存量生产单据由使用人确认后处置。
- 回归：本地相关检查 249 项通过、1 项跳过，另有 6 个子测试通过。隔离组件实测分三批完工入库 2+5+3，按原销售行完成发货 6+4。反提交最后一批后，原销售行累计实发为 6，发货仓成品库存恢复为 4。另核对同物料不同行的工程归属、未明来源工单、历史草稿及重复发货保护。
- 扩展验证：同工程领料 20、退料 2、补料 2，销售执行导出订购、实发、未发由 10/10/0 随反提交变为 10/6/4。库位开启和关闭各走 8 件的草稿、完成、反提交及重新完成。两账号从两个销售入口并发只能确认一次发货。首次完整 CI 漏登记台账索引及新条目预期状态，已补登记，保留历史状态分布断言。
- 生效确认：2026-12-10 17:24（北京时间）经 Codex 核验，生产已重启并运行 `2026.12.184`，源提交为 `a5082de60a4dfbf3c020645999d74925892504d7`。生产 HTTPS 健康检查和登录页均返回 200。上线前备份通过 SQLite `quick_check`，切换后数据库结构与 14 张业务表摘要一致，库存总账与流水差异为 0。未办理生产试单或历史补账。

### BUG-2026-12-10-010: 销售退货缺原出库与合同约束，销售报表跨客户及漏计退货

- 根因：公共入库表单用物料档案价格、无原销售出库选单，来源缺失的草稿可绕过数量校验。客户对账在已有真实客户 ID 时仍按客户文本回退，趋势忽略只有退货的月份，退货率无本客户基数时取了物料总量，普通销售出库 Excel 漏同期退货净额。
- 修复：销售退货由原出库行建草稿，锁内同步核对已完成原出库、客户、合同、原单量价和累计可退量。单张、批量、移动确认共用入口校验。保留旧单查阅、追溯及反提交。销售工作台集中查单，退货可下推售后补发，补上报价及幂等转订单。对账、趋势、退货率和出库导出修正取数。
- 同类点已排查：旧通用表单、历史草稿明细编辑、复制、移动端直接新增仍不开放退货、手机确认、原出库反提交、报价订单批量删除和实际出库及退货的报表消费。新增报价表使用现有结构升级工具。生产需重启 WMS 服务生效。
- 回归：离线合成 SQLite 验证原出库分批可退量、原合同、原价、无来源拦截和反提交稽核口径。完整 WMS 测试入口本机被 LPAC 身份校验阻止，真实应用验收仍待隔离运行及目标 CI 确认。
- 生效确认：待部署。

### BUG-2026-12-10-011: 采购退货后补收与履约量不一致，工单算料缺少按期到仓的采购供给

- 根因：订 10、收 10、退 4 后采购执行显示待收 4，采购来源行仍占用 10，无法从原单补收。轻 MRP 汇总未转单请购及采购待收后直接扣需求，未校交期与仓库。部分收货后的订单缺少可保留原明细的变更入口。
- 修复：采购退货选择供应商补发或终止该退回量，补发释放原采购行占用，反提交重新占用并校验是否已有补收。工单采购追料按仓库、物料和需料日分配现存及已确认到货量，轻 MRP 复用同一分配规则。采购订单详情支持变更订购量、确认到货及终止剩余，按明细版本写入前后值和原因。
- 同类点已排查：桌面单张及批量完成、手机草稿确认、采购退货反提交、采购按单及多单下推、采购选单、在途和采购报表、待办、供应商对账、轻 MRP 和上游采购申请。历史退货未登记处理方式时沿用原口径。单个采购明细登记一批当前确认到货承诺。生产需先执行显式结构升级，生产需重启 WMS 服务生效。
- 回归：本机隔离组件核对全收 10、退 4、再收 4，以及补收占用后阻止反提交。相关离线回归 219 项通过、11 项跳过，覆盖需料日分配、存量结构升级及原采购入库数量断言。真实路由用例由项目隔离运行时执行。
- CI 回归补充（2026-12-10）：采购详情声明日期选择资源，追料的记录联查保留原页签，采购列表兼容只有预留计数的历史订单。轻 MRP 集成用例同时验证未确认到货量与已确认按期到主仓的 3 件使用不同口径。
- 生效确认：待部署。

### BUG-2026-12-10-012: 销售合同履约、已确认订单变更与分仓可发量

- 根因：订单执行报表以订单为主，合同、订单行与发货、退货和补发之间缺少同页汇总及联查。已确认订单缺少受控变更入口。销售提交和发货下推已有仓库校验，开单及发货选单未直接展示分仓可发量。
- 修复：按订单仓和下单日期提供合同履约汇总与逐行追溯，网页、Excel 和打印共用取数。发生仓及历史缺来源单独显示。订单变更复用版本锁，按原实发及具体草稿校验，写同一事务的前后值审计。未发部分改价拆行并沿用合同，原出库和退货量价不受影响。新建、编辑、详情和发货选单展示分仓可发量。
- 同类点已排查：订单直接及跨单下推的来源行、工单完工到销售的回写、退货及替换物料补发、尾差结案、分仓承诺与单据版本校验。新增报表与变更沿用原库存过账入口和审计表，无新增结构。本批生产需重启 WMS 服务生效。
- 验证：内存 SQLite 合成组件核对实发与草稿冲突、双账号过期版本、改价后的原单金额、跨仓退货和替换物料补发、同料异合同、网页/打印/Excel 及分仓占用。完整应用门禁仍需真实 LPAC 隔离身份，批次推送和精确 SHA CI 待验。
- CI 收口：首轮真实冒烟已通过，修复选单空结果、退货补发页面、报价导航和销售明细联查显示，并更新旧退货和源码提取夹具。继续验证新建退货须关联原出库及合同、原单号不可被覆盖、重复提交不重复记库存。
- 生效确认：待部署。

### BUG-2026-12-10-013: 合同工程总料单及逐台销售送货

- 根因：工单产品 BOM 按单台展开，不能表达合同工程的绝对用料总量。普通销售下推保留原销售行，但未保存本次实际箱号和设备型号。
- 修复：以合同工程档案保存独立 BOM 版本。工程及关联工单共用缺料请购入口，按实际领退、仓级库存、有效采购安排核算。工程领料在完成时校验最新版，已发和退回保留原单。销售新增逐台登记与发货，出库明细保存设备名称、型号和箱号，同码不同箱按设备分行，沿用仓库过账与源销售实发回写。
- 同类点已排查：完整和局部导入、旧算料批次下推、采购转单与到货、PC/H5 工单领料共用过账内核、原单退料、按原销售行发货、原稿编辑和默认及 Excel 打印。历史产品入库转出库继续按已关联的来源行取箱号。
- 回归：本地内存库核对工程版本、请购差额、已领 60 减量为 50 和原单退料。隔离组件实测两个成品编码分 38 和 83 台发货，Excel 保留每台箱号，撤回第二批后实发和库存对称恢复。两种编码方式的完整应用用例纳入 CI。
- 回归补充：已登记工程总表的工单从工程入口领料，工程退料从实际原领料单办理。已有明确工单来源的历史领退料纳入工程用量；采购仅将同仓、按期实际确认的数量列入在途，其余显示为待核对的供给。
- 生效确认：待部署。上线按既有备份和显式结构升级流程办理，生产需重启 WMS 服务生效。

### BUG-2026-12-10-014: 销售验收发现历史退货串账及销售执行报表口径缺口

- 根因：客户对账按退货单头客户筛选历史记录，未核对明细来源。退货创建路径会按唯一同料补挂缺失的订单行。销售订单执行汇总直接相加多个币别，合同履约只能按下单日期和订单发货仓查看累计。
- 修复：核对已存退货来源，冲突单据转待核，排除正常对账而保留已退数量规则。退货来源校验要求明确原出库和关联订单行。销售订单执行按币别分组及按合同显示行级执行；合同履约新增实际仓和业务日期的期间发退货查询。生产需重启 WMS 服务生效。
- 同类点已排查：退货草稿保存及完成共享校验、累计合同履约、客户对账查询与导出/打印，以及销售执行网页、普通 Excel 和模板输出。 销售执行物料列沿用标量展示字段，避免影响入出库单模板的物料关系占位符。
- 回归：保留 A 仓分批 6＋4 发货、B 仓实退 2 件的 ¥904 对账及可退上限断言，增加客户冲突、缺源行、混币和合同期间查询的合成回归。生产历史单据不在本批订正范围。
- 生效确认：2026-12-10 20:16（北京时间）经 Codex 核验，生产已运行版本 `2026.12.198`，前后端源提交均为 `be7226b83b6f86c278bada0063bef207ea764b3d`。公网登录页和本机健康检查返回 200，销售执行、合同履约、退货和待核对账入口正常响应登录校验。此次仅切换已封存程序制品，无数据库迁移。未办理生产试单或历史单据订正。

### BUG-2026-12-10-015: 生产复审发现工程领料绕过、完工超量和计划口径不一致

- 根因：手机工单可创建未绑定工程 BOM 的领料，旧无版本草稿的完成路径未按工单工程校验。工单完工下推缺少累计余量校验，产品入库的多入口亦未校验。MRP 同成品合并时只保留一个 BOM。齐套试算遗漏损耗。委外核销引用当前 BOM。工单用料分析未读取工程版本，按物料汇总掩盖逐工单超领，跨期退料也易漏。
- 修复：工程工单从现有工程入口建稿，既有无版本草稿须核对有效版本和余量。按使用人确认，累计完成入库不得超过工单计划量，草稿保存校验其他草稿的占用，完成校验实际已入库量。不同 BOM 分配共享供给后分别展开，生产下推沿用算料来源。单仓沿用按期到仓确认，全仓无确定分配口径时提示按需求仓查询。齐套计损耗。首次按 BOM 生成委外发料草稿时保留可证明的用量，历史缺依据时待核。用料分析按关联工程版本取项目总量，列出超领来源并纳入所选期间的退料。
- 同类点已排查：普通工单、工程旧草稿、手机扫码建稿和快捷过账、入库明细增改、已完成更正、单张与批量完成、手机入库确认、委外余料返回和采购承诺抵扣。入库仓沿用现有规则。委外新增可空 BOM 快照列，历史业务量无需回填。
- 回归：以复审合成场景为回归。工程余量 2 拒绝手机普通草稿 8；计划 10、已完工 8，拒绝再入 5，合法再入 2。两套 BOM 逐套展开，覆盖共享库存、按期供应、分批下推、损耗齐套、委外换版和工程计划不重复累计。完整路由验收在隔离 CI 执行。
- 生效确认：2026-12-11 11:34（北京时间）已部署 `2026.12.199`，前后端源提交均为 `0bfc26fb39eb36f5b9e9d396ad2fda3f0ff1bee8`。升级仅新增 `subcontract_order.bom_snapshot` 可空列，迁移前备份及升级后 SQLite 快检均通过，110 张既有表的原字段记录一致。HTTPS 健康检查和登录页返回 200，工单、MRP、委外入口正常要求登录。上线后库存总账与流水差异为 0。生产未办理试单。

### BUG-2026-12-11-001: 历史销售退货漏占可退量及对账、补发来源错误

- 根因：历史已完成退货仅有关联订单表头时，防超退只查已挂明细行的数量。报表先截断再筛客户，退货分析及补发直接使用退货单头。客户对账未核对历史退货金额、合同及空白币别。
- 修复：退货选单、草稿保存及完成前按可信来源识别待核占用，提示原历史单号。客户往来、合同期间、退货分析、补发及相邻销售报表按来源复核，待核明细与正常金额分开。筛选命中后应用明细上限。生产需重启 WMS 服务生效。
- 同类点已排查：桌面和批量入库完成、手机确认、历史返查和复制、原销售出库反提交、售后下推及完成、销售汇总及趋势、对账及其导出与打印、采购退货的独立来源校验。
- 回归：合成内存库复核表头缺源、合并出库、错合同价税、空白币别、错客户、5 万行以上客户筛选；完整应用用例覆盖单张、批量、手机接口和补发反提交，结果按该提交的隔离 CI 核验。
- 模板补验：带总金额占位符的对账和销售执行模板原会直接合计 CNY 与 USD。Excel 模板与打印预览改用同币别汇总，占位符仅输出已确认币别金额，待核币别单列行数。
- 全量回归：给正常对账、退货率及趋势样本补齐实际来源，保留数量和金额断言。币别不明的直接出库在客户对账单列待核。普通出库反提交沿用项目原规则；另加两个仓管账号并发完成同一来源的回归。
- 生效确认：2026-12-11 13:34（北京时间）已部署生产版本 2026.12.202，前后端源提交均为 83a643964f3aba9e5d424c4563faf3dd38d82df7。现有 WMS-Warehouse 计划任务启动，新制品身份、监听进程和公网 HTTPS 已核验。健康和登录页返回 200，销售退货、合同履约、订单执行、客户对账及退货分析正常要求登录。此次为程序切换，无结构迁移，未查询或订正生产存量，未办理真实业务单据。

### BUG-2026-12-11-002: 完工箱号下推逐台出库失败并遗漏完工原行

- 日期：2026-12-11
- 模块：销售逐台发货、工单完工入库、送货单。
- 根因：完工原行查询的 ORM JOIN 起点含糊，设备预登记与逐台出库共用查询时返回 500；逐台出库也未建立完工行下推关系。
- 修复：显式连接入库行、入库单和工单；在事务内锁定并重新核对完工来源。预登记保留可空的完工原行编号，出库使用既有 DocumentPushLine 逐行记录来源和占用。按实际出库仓、销售行、客户、编码及箱号校验。模板可回查原入库行。更新或删除草稿释放旧占用，反提交成草稿继续占用。完工单的改箱、减量、删行、反提交按来源保护。
- 同类点已排查：设备登记、逐台草稿、手工箱号、单张/批量出库、扫码确认库存预检、已完成入库编辑、反提交和删稿共用入口；常规采购退货来源与独立销售行来源保留原口径。
- 回归：E1 合成 HTTP 案例验证来源预登记、混合逐台发货、同请求重放、占用下禁止撤完工、原仓库存 3→2→3、释放后完工回退到 0；A1–A3 复跑两种 121 台录单和整批输出。测试入口及脱敏实测见 2026-12-11 整改验收记录。
- 兼容性复验：专属完工箱号保护只拦截逐台设备来源。普通产品入库下推的已关联行继续允许按原规则更正数量并显示差额，保留删行保护。逐台明细链接在新标签页打开。
- 生效确认：待确认。生产版本 2026.12.204 候选新增 sales_equipment.receipt_item_id 可空列，以现有显式结构升级流程处理；生产需重启 WMS 服务生效。

### BUG-2026-12-11-003: 工程缺料与可请购量重复扣减未覆盖的采购承诺

- 日期：2026-12-11
- 模块：工程 BOM、工单请购、采购履约。
- 根因：缺料已扣除可覆盖需料仓和日期的采购量，可请购上限又扣减逾期、未确认、异仓等其他采购承诺。
- 修复：缺料展示和实际提交共用一个可办理量，其他采购承诺保留单列，原采购单及收货状态沿原流程。
- 同类点已排查：工程缺料显示、工单下推、后端请购校验、采购分批、反提交、减量与采购退货补发或终止；传统 MRP 与 Android 未找到该工程限额的独立计算。
- 回归：C3 的三种非合格供给各显示且实际可办 14 件，超额 15 拒绝，恢复按期确认后回到 8。C1/C2 核对分收、异仓及冲回，D1 核对两工单争 5 件和同键重试。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-11-004: 领料明细表页头操作分散且筛选按钮独占一行

- 根因：页头用三项等距分布排列标题、栏目操作和单据操作。筛选表单第二行占满 12 列，按钮另起一行并在前四分之一宽度内右对齐。
- 修复：页头操作统一靠右，新增保留为主按钮。窄屏用两列显示常用操作。宽屏的筛选和清除放到条件末尾。
- 同类点已排查：领料、销售出库、其他出库、采购退货出库明细共用此模板。逐项保留原有权限、链接和事件绑定。不同模板的布局问题另行盘点。
- 回归：新增布局断言在旧模板失败，修复后通过。现有模板、筛选参数和模拟 JavaScript 共 161 项检查通过，另用 Chrome 合成页面复核桌面和窄屏。
- 生效确认：2026-12-11 17:33（北京时间）已切换至生产版本 2026.12.206，发布源码 `098048fe696723a8ed0d71d43b4d096a1d25481e`。精确提交的 WMS CI、WMS AI Verification 和 Android 祖先复用门禁通过。WMS-Warehouse 托管实例已重启，内网和公网健康、登录及按钮样式均返回 200，样式摘要与封存制品一致。配套功能以合成数据验证，本批无结构迁移。

### BUG-2026-12-11-005: 多页筛选按钮错位及窄屏工具栏溢出

- 根因：9 套页面模板的筛选网格将操作按钮挤入左侧稀疏行。窄屏下，部分页头的单行弹性布局不换行，部分工具栏每个按钮强制占满一行。报表打印面板以单个按钮作为定位区域，换行后可能越过屏幕。
- 修复：筛选操作对齐表单右侧，销售出库列表的导出入口并入页头。受影响的页头工具栏在窄屏使用两列，按钮保留至少 44 像素触控高度。报表菜单展开时以整条工具栏为定位范围。
- 同类点已排查：按模板复查桌面筛选及手机宽度页头。共用报表工具栏同步覆盖独立销售报表和库存查询。原接口、权限和筛选字段继续沿用。
- 回归：36 项布局断言在旧源码全部失败，在修复后通过。Chrome 以 320、390、768、1024、1600 像素宽度验证 108 组布局，包含展开的打印及栏目设置面板。相邻模板与模拟 JavaScript 检查 205 项通过。
- 发布复验：首次 CI 命中全站 CSS 优先级覆盖数量上限。随后改用共用工具栏的默认弹性布局与窄屏网格，全站覆盖数量为 356，原 360 上限断言通过。Chrome 复测 111 组布局通过，包含领料明细表及报表展开菜单。
- 生效确认：2026-12-11 17:33（北京时间）已切换至生产版本 2026.12.206，发布源码 `098048fe696723a8ed0d71d43b4d096a1d25481e`。精确提交的 WMS CI、WMS AI Verification 和 Android 祖先复用门禁通过。WMS-Warehouse 托管实例已重启，内网和公网健康、登录及按钮样式均返回 200，样式摘要与封存制品一致。配套功能以合成数据验证，本批无结构迁移。

### BUG-2026-12-11-006: 送货单显示供应商物料品牌列

- 根因：出库详情和 Excel 打印复用了领料单品牌列，销售出库也读取物料档案中的品牌。
- 修复：销售出库详情、模板打印网页和内置 Excel 省略品牌。历史自定义 Excel 在输出时隐藏专用品牌列并清空品牌字段，保留其他列、箱号文本和模板原件。生产需重启 WMS 服务生效。
- 同类点已排查：逐台发货、隐藏箱号、模板预览、打印文件、旧打印网址、普通 Excel 导出及共用领料模板。
- 回归：使用带供应商品牌的逐台销售出库及领料单样本，对比默认和自选 Excel、模板预览与旧打印网页，核对数量和箱号字段。
- 集成补验：复核销售出库与领料单的空表表头和列跨度，并在自定义列顺序下校验新增、插入及复制的字段对齐和提交数据。
- 生效确认：待确认。

### BUG-2026-12-11-007: 销售价格开关、发货入口与工作台操作统一

- 现象与根因：FE-001 销售工作台、出库列表与选单直接输出金额，选单 API 与自定义出入库 Excel 打印未统一受价格设置约束。FE-002 打印路由页头单行排列，窄屏下标题与操作互相挤压。FE-003 销售菜单两个入口指向同一路径且片段未参与高亮。FE-004 选单筛选和行内控件可访问名称不完整。另核实首页仓库待办计数和待办链接仓库口径不一致，订单选单先限量后执行关键词筛选。
- 修复：统一销售价格呈现和导出打印，销售工作台置顶并沿用四类查单快捷入口。销售单支持从订单选单或手工录入，同一选单保存请求可复用原草稿，库位开启时填写发货库位。关联出库编辑校验来源仓库与客户，首页按角色列出有业务去向的待办。复用页头布局和浏览器访问名称。选单先按关键词筛选，达到上限时提示缩小范围。既有强制关联配置继续生效。
- 同类点已排查：销售工作台、销售异常、销售出库列表和详情、选单 API、共享出库导出、内置与自定义打印、通用打印字段及报价与销售报表的既有用途。对照 2026.12.206 的工具栏覆盖层及退货待核提醒。出库详情沿用隐列和复制明细的单价取值，以保留原行数量与金额含义。生产需重启 WMS 服务生效。
- 回归：独立内存 SQLite 验证订单履约、手工草稿、价格开关和首页待办。修正历史出库单客户为空时的编辑兼容，保留来源明细、已有客户保护与实发回写。同步销售单入口、价格配置、首页角色待办及路由签名的回归用例。封存制品、目标 CI 与设备验收见批次交付记录。
- 生效确认：2026-12-11 19:50 已在生产核验 `2026.12.210`（源码及前端制品版本 `b827cd99163866ad0837341cc409a39c6b1c69bb`）。[WMS CI](https://github.com/SIX2090/wms/actions/runs/48775306048) 和 [AI 验证](https://github.com/SIX2090/wms/actions/runs/48775306172) 通过，Android 输入无改动并复用[通过的祖先构建](https://github.com/SIX2090/wms/actions/runs/48485499570)。生产健康检查与登录返回 200，实际提供的按钮样式与两份脚本哈希与制品一致。启动预检无结构差异，本次未迁移数据库。制品证据在 `C:/wms_releases/20261211_unified_b827cd99/evidence/`。

### BUG-2026-12-11-008: 销售出库复审四项修复

- 现象与根因：S04 手工销售出库后端能接受空客户；S01 工作台、订单列表汇总跨币别相加，合单只核对客户和仓库；S02 缺货按交期提示而选单与下推扣减其他全部确认订单，口径不一致；S03 数量模式的销售出库详情仍向浏览器输出隐藏金额，复制明细依赖该数据。
- 修复：统一 Web、批量及手机确认共用的销售出库服务端校验；按币别分项、标记待核并限制跨币别合单；按有效草稿、交期和实际仓统一确认订单的可发量；详情和联想查询省略价格，服务端按同单同物料来源保存复制价格。原销售工作台和「销售单」流程沿用现有入口。
- 回归：新增销售四项隔离回归，核对同币别合单、跨币别拒绝、跨仓发货、单据与库存变化、数量模式复制原价。目标提交的 CI 和页面实测见本批交付记录。
- 生效确认：待部署。模板更新需按生产授权流程重启。


### BUG-2026-12-11-009: 库存报表及库存经营分析遗漏价格开关

- 根因：报表筛选未向两个库存查询构建器传递价格开关，查询、汇总和导出共用的结果仍然携带库存金额和单价。
- 修复：两个构建器共用现有价格列过滤，数量模式省略价格列、数据及金额汇总。排查普通导出、浏览器打印和 Excel 模板打印。自定义模板沿用完整字段校验，输出按开关清除价格占位符。
- 验收：隔离 Chrome 用同一批库存比对价格开关及所选仓数量。新增查询和导出回归覆盖库存报表和经营分析。
- 生效确认：待授权部署。生产需重启 WMS 服务生效。

### BUG-2026-12-11-010: 首页待完成入库单误显示未选择供应商

- 根因：首页待办和近期入库均把供应商作为各类入库单的摘要。
- 修复：显示实际入库业务类型。采购入库继续显示供应商或缺失提示，其他入库和销售退货入库按单据实际关联显示客户。
- 验收：隔离 Chrome 同页核对三类待办及有无客供方，点击继续处理打开原单。新增首页和详情回归。
- 生效确认：待授权部署。生产需重启 WMS 服务生效。

### BUG-2026-12-11-011: 收发存按月汇总页签未跟随价格开关

- 根因：页签写死“含金额”，数量模式不提供金额。
- 修复：根据现有价格设置切换“按月汇总（含金额）”和“按月汇总（纯数量）”。复查同一报表入口、表头、查询及 Excel 的口径。
- 验收：隔离 Chrome 双模式按仓查询，核对期末库存和导出。新增双模式回归。
- 生效确认：待授权部署。生产需重启 WMS 服务生效。

### BUG-2026-12-11-012: 正式发布制品遗漏打印代理下载脚本

- 根因：受控发布只收录应用目录，管理员下载路由从应用目录同级的 tools 读取代理脚本。
- 修复：多层制品从完整源码提交收集代理脚本，封存生成和复验时核对下载路由所需文件。标准便携包沿用干净 Git 导出。
- 验收：新增缺件拒绝和指定 Git 版本收集回归。用干净 Windows 发布包独立运行，Chrome 从打印路由下载 ZIP 并解压检查。
- 生效确认：待授权部署。生产需重启 WMS 服务生效。

### BUG-2026-12-11-013: 跨页重试可能重复建单，保存结果和关页提醒不清楚

- 审计来源：《WMS 前端操作审计报告 2026-12-11》采购入库、领料单和物料管理。每个新页签生成自己的请求标识，近似核对原本发生在完成阶段，第二张草稿已落库。材料的编辑弹窗也未向工作区报告改动。
- 修复：采购和领料的新单保存事务在提交之前核对单据条件和整单明细。相同请求复用原回执，独立请求先提示已有单号及状态，经办人确认另一批或另一笔才继续。完成操作在原有写锁内复核，旧页签收到状态冲突须刷新。页面展示进行中、原单核对入口和已入库结果，沿用直接保存和原草稿恢复。物料修改后关页可选择继续编辑或放弃。
- 同类点：检查采购订单按单、选单下推，仍由显式下推请求标识和采购来源锁保护，支持已确认的独立分批。检查移动请求回执、其他出入库类型和通用页签关闭路径。
- 回归：合成浏览器已验证两端双页签竞争、采购同源等量两批、采购回包延迟及物料关页保护。新增路由请求、原单回执查询和明确确认的回归，完整结果见本批交付记录。
- 2026-12-12 CI 纠正：首轮目标在采购专项、模板模拟、源码预算和文档索引门禁失败后全批回退。修正旧式表单确认的参数通道、独立加载保存反馈脚本并同步验证夹具及引用。
- 生效确认：隔离实例测试，纠正目标 CI 与生产生效待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-12-001: 关闭价格维度后销售出库录入和草稿编辑仍返回单价

- 根因：销售出库新增及整单编辑共用的表单只隐藏价格列，HTML 仍预载物料参考价和历史明细单价。联想、刷新和粘贴走通用物料接口，仍会补回价格。
- 修复：数量模式的表单和选料请求只取作业字段。服务器用本单行标识还原原价，保留同物料不同价格及零价，新录行取物料参考价。价格设置在编辑期间开启时，先提示刷新再保存草稿。
- 同类点已排查：销售选单、详情快速选料、详情复制及整单表格粘贴、Excel 粘贴、按仓刷新。报表及其他业务类型沿用各自价格口径。
- 回归：合成内存库核对两种显示模式的表单和接口、草稿金额、原明细行身份、保存库存不变及设置切换。Node 回归核对提交、分页刷新和粘贴请求。
- CI 夹具纠正：保存校验、完成反馈和领料表单三个 Node 测试夹具须和实际表单一样先加载价格模式声明，保留原有保存、焦点及合同字段断言。新增 BUG 单独核验状态，保留历史台账分布断言。
- 生效确认：本地复验，生产需重启 WMS 服务生效。生产未部署。

### BUG-2026-12-12-002: 设备数量和退换设备身份缺少一致校验

- 根因：部分来源在检查前处理精度，退货余额漏算未完成的逐台占用，补发没有独立的实际箱号。
- 修复：按单位、分类及设备身份检查数量，按原销售单行计入逐台草稿占用，补发独立记录实际箱号。
- 同类点已排查：入库、出库、销售、退货、调拨、盘点、调整、手机扫码与下推。
- 回归：两账号争退 004-L、补发 009-L、重试及释放。保留旧一箱多台样本失败记录。
- 生效确认：候选验证中，未部署。

### BUG-2026-12-12-003: 数量模式仍回传价格且部分查询与操作入口不一致

- 根因：物料接口信任前端传参，部分表单预载价格，工程查询和合同显示仅取单头，部分角色缺少脚本绑定控件。
- 修复：服务端检查开关，编辑保留原行价格。工程支持关联查询，采购按行识别合同，调整中文提示和委外控件绑定。
- 同类点已排查：物料联想与批量选料、单据详情、打印与导出、生产菜单、嵌入页面。
- 回归：七角色开关、73.50 元原价、跨合同 3 加 7 件、五种工程搜索、委外三角色。
- 生效确认：候选验证中，未部署。

### BUG-2026-12-12-004: 大批量销售报价确认失败与表单重复字段

- 根因：整单签名超过 1024 字符，网页还会把明细字段同时放入请求顶层。
- 修复：绑定操作者、单据和有序内容生成定长摘要签名，锁内重验。表头仅提交约定字段。
- 同类点已排查：草稿编辑、确认、复制、修订和转单，旧页面需刷新。
- 回归：2 至 1000 行共 11 档成功，1001 行拒绝。双账号同版改动一次成功，重复转单仅一单。
- 生效确认：独立候选已测，生产未部署。

### BUG-2026-12-12-005: 设备数量舍入及历史补发、合同和金额显示不一致

- 根因：部分导入在识别设备前处理精度，历史退货行缺号时丢失展示列，专用打印及部分列表没有复用显示口径。
- 修复：导入前核对原数，补齐请购与采购明细检查。按有效原行追溯退箱，实际补发号单列。输出按开关裁剪价格，补齐合同及名称。
- 同类点已排查：销售、采购、委外、调拨、领料、盘调、补发、识别草稿、工作台和导出。
- 回归：11 个导入入口各 5 种非法数量，七角色价格开关，合同 A 3 件及 B 7 件，004-V 返修与 009-R 换机。
- 生效确认：限隔离实测范围。真机、现场打印、CI 和生产未验收。

### BUG-2026-12-12-006: 工程 BOM 录入方式难区分，换文件后仍可确认旧预览

- 根因：局部更新和整表替换共用确认区，未说明工程总量和漏行移除规则。文件变动未取消待确认内容，迟到的预览响应可能重新显示。
- 修复：分开粘贴、整表导入，补总量示例、首版模板、变更分类、历史版及缺料说明。切换输入、修改明细和重新选文件时取消旧预览。按使用人要求，采用按行选料的明细表，支持编码、名称或规格查询，连续回车换行。多页纸重复编码定位到原行供人工合计。粘贴、明细、变更和缺料表分列显示编码、名称、规格，兼容原三列及导出五列。
- 同类点已排查：合同、销售、工单、领料的工程入口共用此页，传统产品 BOM、移动领料、报表及导出没有独立的工程版本确认界面。未改业务过账、权限和版本保存规则。
- 回归：隔离测试覆盖导出回导、首版、改版、只读账号、历史版本、请购领料与重复提交。Chrome 合成页面检查 120 行连续录入、名称联想、三列及五列粘贴、跨页重复物料、切换方式和修改后重新核对。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-12-007: 旧库 14 张表缺少 22 条模型外键约束

- 根因及影响：旧表增列未带入引用约束，常规升级不重建表。程序之外的写入可能形成孤立引用。生产只读复核 6104 次非空引用无孤立，未修改生产。
- 修复：增加独立离线专项工具，按原表定义一次补齐，独占、备份、回滚及全表数据对比。保留设备与完工明细关联的原有删除语义。隔离实测只导入应用时数据库连接外键未开启，补充文件库业务请求取用连接时的启用与复查，保留启动预检限制。
- 同类点已排查：新建模型、常规增列、启动预警、库存账务与恢复工具。模型清单之外的缺失约束另报，不自动扩大范围。
- 回归：tests/test_repair_wms_foreign_keys.py，覆盖 22 条关系、新旧库、部分修复、冲突、空值、锁、备份恢复、回滚、重复执行和原表对象。
- 生效确认：隔离验证。生产待授权离线迁移，按预览、启动警告与账务复验确认。

### BUG-2026-12-12-008: 删除草稿前未逐仓核对关联流水净额

- 根因及影响：草稿删除虽留快照，仍可能清除未冲平的历史流水，影响库存核对。尚无生产错账证据。
- 修复：在同一事务内按物料、仓库及启用的库位核对。历史仓库仅接受明确归属，异常时阻止该笔删除，并按原批次事务边界回滚或跳过。
- 同类点已排查：入库、出库、售后、调拨、领料、委外发料及收货的单删和批删。调整单保留流水，物料合并、业务初始化及原流水冲回不改变记账方式。
- 回归：tests/test_draft_stock_guard.py、tests/test_bug_2026_08_16_012_document_audit.py，覆盖跨仓、跨物料、库位、历史归属、单删、批删和已冲平快照。补测原单引用不符、单边冲回、全仓为零但分仓未平时拒删，合成数据核清后可删。
- 生效确认：待部署，生产需重启 WMS 服务生效。

### BUG-2026-12-12-009: 关闭价格后移动期初和语音候选仍回传价格，安卓无法修改已建账数量

- 根因及影响：保存结果与语音预览、历史请求回执未统一检查价格开关，安卓将有意隐藏的价格视作原值缺失。
- 修复：隐藏价格和金额，重复请求按当前开关过滤。关价时忽略传入单价，原行保留原价含零，新行沿用物料参考价。列表明确告知开关，安卓仅在明确关闭且数量有效时允许无价编辑。
- 同类点已排查：期初列表、按行修改、批量保存、语音预览、请求重试及提交后回执恢复。保留角色、版本和 AI 能力检查。
- 回归：tests/test_native_request_atomicity.py、tests/test_native_ai_replay_permissions.py、NativeOpeningMissingValueTest，覆盖真实零价、隐藏、历史回执及异常缺值。
- 生效确认：待部署，生产需重启 WMS 服务生效，安卓需安装 3.9.99（125）并刷新列表。124 为前次候选，全量回归未通过。

### BUG-2026-12-12-010: 销售退货筛选后可能误提隐藏的已选明细

- 根因及影响：筛选仅隐藏行，提交仍读取全部勾选和已填数量，可能误退设备。
- 修复：实时显示选择数和隐藏数，有隐藏选择时拦截两种保存，清除筛选保留原选择供核对。
- 同类点已排查：电脑、手机共用表单，设备勾选和普通数量，新增、编辑、保存和继续退货。
- 回归：tests/test_stock_save_post_runtime.py。断网 Chrome 合成页面在 320、390、768、1440 像素下复现并复核请求明细。
- 生效确认：待部署，生产需重启 WMS 服务生效。

### BUG-2026-12-12-011: 工程 BOM 只有汇总数量，跨柜损耗和纸单来源无法复核

- 根因及影响：原版按物料唯一保存用量，跨页来源和预留计算无法还原。先逐行取整再汇总可能多备端子。
- 修复：工程 BOM 工作台保留来源并按明确选择的工程或柜组重算预留。原总表只接收计划量。个人草稿按账号、合同和修订号隔离。旧总表禁止覆盖含来源版本。
- 同类点已排查：合同工程入口、总表保存与恢复、缺料、采购申请、领退料、历史版本、Excel 和打印。标准产品 BOM 和库存过账不变。
- 回归：tests/test_project_bom_sheet.py、tests/test_project_bom.py、tests/test_project_equipment_http.py。隔离浏览器验证手录、剪贴板、查找筛选、排序、Excel 和两千行打印预览。
- 生效确认：待部署。新增 project_bom_sheet 表，生产需重启 WMS 服务生效。上线后核对版本、表结构、加载资源和受保护入口。

### BUG-2026-12-12-012: 工程总 BOM 被要求按原纸页录入

- 根因及影响：工作台把纸页当作必填来源和筛选条件，按工程统一录入时需要额外维护无关页码，恢复筛选还可能漏看其他行。
- 修复：按工程连续录入，取消纸页字段及操作入口。兼容旧草稿、旧模板和历史来源，忽略页码差异，保留柜号和损耗计算。
- 同类点已排查：工程 BOM 总表、明细与批量编辑、查找筛选排序、版本差异、Excel 模板与打印。打印仍按实际版面自动分页。
- 回归：tests/test_project_bom_sheet.py 等隔离测试原版仅两条新增用例失败，修复后 56 项通过。Chrome 合成数据验证新旧 Excel、2000 行查找与打印预览、500 行横纵向 PDF 行序与页码。
- 生效确认：待部署，生产需重启 WMS 服务生效。无需修改表结构或重写历史单据。

### BUG-2026-12-12-013: 安卓清单可能换挂盘点单或带入上一单的往来信息

- 根因及影响：原单标识只在恢复草稿时记录，新清单换单会带入已有行。盘点进度误取总行数。成功后仅清理明细，可能沿用供应商、部门、领料人。
- 修复：首次登记绑定盘点单，显示日期、备注与实际进度，原单失效保留明细。过账、扫码确认成功或可靠入队后清理新单，主动选择才沿用。待核实请求和草稿保留原单头。
- 同类点已排查：入库、直接出库、微信确认、离线补传、换仓、清空、撤销、账号切换、盘点追加和零实盘。连续扫码按条码离开画面判断重复，查档按扫码顺序，整单按最多四个并发核对。
- 回归：WarehouseWorkflowTest、NativeContinuousScanAccuracyTest、NativeStocktakeDuplicateTest、EditDraftPersistenceTest、OfflineQueueOwnershipTest。相机实物扫码、真实微信回执另行验证。
- 生效确认：安装安卓 3.10.2（128）后生效。未操作生产业务数据。

### BUG-2026-12-12-014: 安卓首页数字、报表仓库和混合单位数量容易误读

- 根因及影响：首页按单据统计却进入扫码页，既有报表首次查询各自选择默认仓，汇总直接显示跨单位总数。大字号下高频入口靠后。
- 修复：首页沿用仓库和业务日期查看已完成单据，待入、待出分流。只读详情由列表页面管理请求和显示状态，校验原仓和单号，关窗、切单和切换筛选时取消旧请求。报表优先沿用已选仓，不可用时要求重选。首页、报表优先使用服务端全量分组，扫码核对逐单位合计。
- 同类点已排查：每日、库存日报、出入库明细、库存台账、库存状态、扫码单据确认和领料确认码。查单沿用现有接口，按同仓已完成单分页，按业务日核对笔数，异常不展示不完整的首查结果。
- 回归：WarehouseWorkflowTest、NativeHomeBaselineTest、NativeHomeHeroContrastTest、NativeAlertRowTest、NativeWorkbenchTest、NativeShell360AcceptanceTest、tests/verify_android_home_overview_drilldown.py。
- 生效确认：安装安卓 3.10.2（128）后生效。沿用现有接口，未改库存记账和权限。

### BUG-2026-12-12-015: 销售下推与不同算料批次可以重复安排同一销售行

- 根因及影响：MRP 按批次与 BOM 分配，未保存订单行，其他订单的缺口还可能被追加到当前成品。
- 修复：保存销售行来源，按来源拆开同 BOM 计划。扣除已有在制及草稿分配，生成与下达时锁内核量。旧批次缺来源先重算。
- 同类点已排查：销售下推、全量和选单算料、草稿编辑、下达和关闭。
- 回归：tests/test_fit18_20261212.py 及隔离合成验证。销售行先建 6，再排 4，超量拦截，重算无新增需求。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。

### BUG-2026-12-12-016: 采购部分确认掩盖逾期和分仓未首收漏催

- 根因及影响：采购行采用一个承诺日，分仓表以已有入库为依据。
- 修复：保留原实际入库口径，另选预计仓与未定仓。展示原交期、分段余量和逾期数量，采购菜单提供追料入口。
- 同类点已排查：执行明细取数、排序、Excel、模板预览、MRP 提示及采购跟进。
- 回归：tests/test_fit18_20261212.py 及隔离合成验证。订100收80余20仅8有新承诺，另12逾期2天；未收前按预计仓可查。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。

### BUG-2026-12-12-017: 销售出库日期、规格检索与导出仓库不一致

- 根因及影响：订单详情下推借用订单日，列表检索缺规格，导出遗漏仓。
- 修复：按办理日生成草稿，列表与导出同步仓和规格查询。销售出库打印列来源合同项目，售后说明补发路径。
- 同类点已排查：订单选单与详情、销售单筛选排序、预览、售后。
- 回归：tests/test_fit18_20261212.py 及隔离合成验证。跨月下推，精密型规格查询，两个仓导出。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。
- 2026-12-12 送货复验：使用人明确送货单即销售出库单。行项目空缺时直接取表头会串合同。按当前行及来源的同合同档案核对项目，不能用不同合同的单头工程代填。test_sales_delivery_project_follows_the_exact_contract_per_line 在旧模板失败，恢复后通过，另验两张实发 6 和 4 的合成纸样。生产需重启 WMS 服务生效，生效确认待确认。

### BUG-2026-12-12-018: 委外少收手工完结缺少逐产品原因

- 根因及影响：手工完结只检查待办单，未记录各产品差额。
- 修复：按使用人确认允许有据短收，按产品重算，逐项记录差额、经办人和处理原因，不改实收与加工费。批量短收引导详情办理。
- 同类点已排查：委外单头、详情、批量、自动完结、反完结及历史记录。
- 回归：tests/test_fit18_20261212.py 及隔离合成验证。少收2与5仅填一条拒绝，补齐通过且可追溯。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。

### BUG-2026-12-12-019: 入库跨页批打、标签分份和简表头识别

- 根因及影响：批打只回首张，标签按物料去重，粘贴强制完整表头。
- 修复：跨页待打与业务勾选隔离，逐号预览且只重试失败项。标签独立设置数量，控制每批总张数，入库识别简表头，长单标明整单合计。
- 同类点已排查：入库列表、已完成单、标签预览与 Excel、免登录打印、价格可见性、粘贴与入库打印。
- 回归：tests/test_fit18_20261212.py 及隔离合成验证。20单模拟第8单失败后补载，10种100张再补3，单张和原完整表头保留。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。
- 2026-12-12 复验补充（015 至 019）：首次 CI 触发混合算料草稿漏算子件、销售翻页丢仓、标签 Excel 价格开关漏取和旧空表下载不兼容。恢复草稿对应销售需求，排产额度仍由写入锁复核。补齐单张提示、待打读屏标签和统一请求，补有价／无价测试及真实控件夹具，委外生命周期用合法逐项短收原因。保留拆分前统计锁。隔离浏览器重跑，生产生效待确认。

### BUG-2026-12-13-001: 工程用料更新保留缺行并显示真实行号

- 根因及影响：上传文件隐式替换全表，空白行被压缩，导致漏列的旧料被移除且提示行号偏移。
- 修复：首版后按编码更新，缺行保留并分组核对，手工移除仍须预览，保留历史快照。
- 同类点已排查：工程台账上传、手工、粘贴、旧版恢复、工作台多来源、申请、工单领料与导出。
- 回归：test_excel_missing_row_needs_explicit_confirmation，空行后第5行错误，改版20到22，已领6保留。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。

### BUG-2026-12-13-002: 同一销售行已完工和发货重复占用排产量、采购承诺按错仓核减

- 根因及影响：排产直接相加完工与发货。采购执行以跨仓净实收冲减目标仓承诺。算料未保存供给明细。
- 修复：按销售行合计，扣除已发与完工重叠数。采购按确认仓和明细实收比较基数，MRP溯源保存实际抵扣、未确认和晚到来源。
- 同类点已排查：销售详情、直接建单、MRP重算与下推、采购执行分页及导出、退补、退终、追料与打印。
- 回归：test_sales_work_reservations、test_purchase_commitment_posted、test_mrp_purchase_proof_is_per_demand_and_json_safe，10完6发6可排4，A30/B50确认8后逾期12。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。

### BUG-2026-12-13-003: 销售出库工程列、查单错误提示及标签补打份数不一致

- 根因及影响：合同项目快照不全时导出误取单头，自定义打印外层漏列项目。标签入口未读取逐料张数，旧标签缺单位。
- 修复：销售行仅回填同合同工程，查单显示客户编码并以中文提示失效仓。按请求顺序初始化标签张数，内置90×50增加单位，入库A4加页码。
- 同类点已排查：销售列表、单据与明细导出、系统及指定模板打印、价格开关，标签网页、预览、下载和令牌校验。
- 回归：test_sales_delivery_identity、test_sales_excel_project_and_label_reprint、test_builtin_material_label_supports_card_and_legacy_list_and_custom_size，逐张解码及100行长单复算。首轮 CI 暴露明细字段未显式映射及箱体销售出库日期合并区变化，恢复原合并边界，新增列上方显示仓库。复验带箱体和普通销售单两种版式。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次不部署、不重启。

### BUG-2026-12-13-004: 电脑登录动画容错、身份切换与输入保护

- 范围：AI-LOGIN-F01-FIX-LIGHT-20261213-001，沿用 AI-LOGIN-F01 的真实表单与认证边界。
- 根因及影响：第二版演示依赖脚本切屏，开始播放后缺少超时保护，重播重置表单，身份切换残留凭据。固定画幅和缩放会在矮屏、超宽屏裁切内容。
- 修复：桌面按本机自然日首次播放，视频异常、跳过或键盘输入均可直接登录。重播保留输入并遮蔽密码，切换身份清空凭据和记住我。声音偏好与日期留在浏览器。布局保留宽高比并允许纵向滚动。
- 同类点已排查：网页登录、手机跳转、管理员入口、记住我、密码重置与锁定、原生登录及验证脚本。媒体仅用于电脑网页，认证、权限及数据库无改动。
- 回归：tests/test_login_light_20261213.py、登录及相邻模块、Chrome 与 Edge，核对静音、失败回退、焦点、锁定及无脚本表单。
- 复验补充：Chrome 将 CSS 装饰箭头计入按钮名称，导致原有精确「登录」操作失败。通过 aria-labelledby 使用实时按钮文字，保留锁定、提交中状态，回归沿用 tests/material_browser_check.cjs 的原始断言。
- 生效确认：待确认。生产需重启 WMS 服务生效，核对 /login、静态资源摘要和服务版本。

### BUG-2026-12-13-005: 从域名首页跳转时跳过电脑登录开场

- 根因及影响：匿名打开首页时 unauthorized 生成“请先登录后再继续”警告，登录页把它当成需要立即处理的反馈。此前只验收了直达 /login。
- 修复：仅首页不再新增这条提示，保留登录跳转、next、已有提示及其他业务页面的未登录警告。JSON 仍返回 401。沿用 AI-LOGIN-F01 的认证边界。
- 同类点已排查：首页、权限装饰器、受保护链接、登录错误、IP 限制、锁定、移动入口及原生接口。仅电脑网页消费开场逻辑，其他端无同类触发。
- 回归：test_f26_public_route_hardening.py 从 / 与带查询参数的首页跟随跳转，核对反馈、受保护入口及 JSON。同步复验登录相关模块以及 Chrome、Edge 首次打开和当日再次访问。
- 生效确认：待确认。生产需重启 WMS 服务生效，须从域名首页验收。

### BUG-2026-12-13-006: 销售订单合同身份错位、执行报表漏合同及 Excel 混单和误建档

- 根因及影响：网页只传文本，编辑时单头合同被清空、改号仍保留原行档案 ID，工程用料与履约可能归属不同。复制遗漏合同，执行明细导出只读单头。Excel 同号按第一行建单，通用数字解析把错误单价转为零，仓库校验前建客户，“物料”简称误匹配物料编码。
- 修复：新增、改稿、复制、导入均按有效档案核对 ID、合同号和工程名。仅同一合同时汇总到单头，多合同按明细识别，已有工单的异常草稿不允许编辑。导入先核同号单头、价格及合同，标出原行号，跳过无效仓库。陌生客户先核对或建档，未知物料有独立名称和单位且明确确认后才能随单建档。
- 同类点已排查：销售网页、模板和全局导入、报价转单、工程 BOM 与工单来源、列表及详情、打印、执行明细和履约、合并出库及退补发。既有冲突需凭原单核对，不自动改历史。保留原金额及税率断言。
- 回归：tests/test_sales_contract_identity_20261213.py 和 tests/test_sales_edit_history_contract_20261113.py。独立合成库 20 项修复后通过，撤去修复时逐项失败，恢复后全部通过。相邻金额、行身份及 Node 33 项通过。Chrome 验证未知编码取消与确认、复制批删、两张订单同料不同合同和不同单价合并发货、反提交再办、按原行跨仓退回和按箱退补发。7 项物料总账与有符号流水一致，库位管理关闭。
- 生效确认：待确认。生产需重启 WMS 服务生效，须核菜单新增换合同、工程关联、打印导出及导入提示，未处理历史冲突。

### BUG-2026-12-13-007: 同号导入混单、采购合同丢失与缺供应商下推

- **根因及影响**：同号单据仅首行写入单头，后续行的供应商、客户、日期或生产来源被静默忽略。采购导入漏读合同行。采购单保存、请购下推及关联入库允许空或错配供应商，可能错误预占、错收货。
- **修复**：采购、请购、售后、委外加工及收发、工单领料、库存调整、调拨、盘点与批量入出库共十二类导入对比同号单头，冲突提示单号、行号和字段并整批回滚。采购订单逐行核验合同档案并保留合同和工程，模板同步，批量入库保留行级合同。采购保存、导入、复制及下推校验有效供应商，缺供应商的请购明细可在下推前补选。关联采购入库校验供应商一致性，历史单据不改写，人工独立入库仍不强制关联采购单。
- **同类点已排查**：采购单全部构造点、单单和选单下推、入库草稿及单张/批量/手机完成共用服务、网页工具栏、模板、导出、合同跟踪、AI 与脚本和通用测试。销售订单另项处理。未改库存计算和反提交。
- **回归**：`tests/test_purchase_import_integrity_20261213.py` 与原预占、并发、首存、复制和零价用例。隔离 HTTP 证实十二类导入原先静默合并，修复后拒绝且支持同单多合同。采购 8 分 3 和 5 收货，退 2 后补 2，净收 8。委外计划 4、分批发收各 3，缺少短收原因拒绝，补原因后完结，重复完结返回 409。Chrome 采购菜单实际验证冲突拒绝、修正后 1 单 2 行、重复导入无新增。
- **生效确认**：本地隔离验证，目标提交 CI 和生产现场待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-13-008: 关闭价格仍可读库存台账、日期汇总及采购三报表金额，恢复价格后两张报表仍打印数量版

- 影响与根因：库存台账和按日期汇总未传递价格设置，按日期汇总的普通 Excel 也未过滤金额。采购订单执行、按供应商汇总、按物料汇总只过滤列和明细，仍返回汇总总额。关价首次打印后，库存报表和按日期汇总登记的数量模板被误识别为固定模板，开价后默认预览和打印 Excel 缺金额。
- 修复：服务端按价格设置过滤相关行、合计、列、排序和导出。台账的 summary.amount 表示期末结存数量，继续保留。两种内置数量版按当前开关选择版式，保留自定义模板与原业务单价和金额，不改库存流水。
- 同类点已排查：复核 BUG-2026-12-11-009、报表构建器及调用方、报表中心、打印模板、移动台账、AI、脚本、测试。28 张注册报表按两仓、两种价格设置验证查询、分页、导出、预览及打印文件，核对销售独立报表等相关入口和四岗位权限。旧出入库、销售订单执行 Excel 按原列契约保留表头，关价时金额值为空。
- 回归：tests/test_inventory_report_accuracy_20261121.py 覆盖台账行与期末数量、日期汇总和登记数量模板开关切换。tests/test_bug_2026_09_07_013_supplier_purchase_sql_pagination.py 覆盖采购三报表分页数量与合计。原日期和采购金额断言保留并显式启用价格。隔离合成库复现，修复后通过，副本回退再次失败，恢复后通过。Chrome 抽查台账、日期汇总、采购三报表及 521 行入库草稿的打印和导出，未实物打印。
- 生效确认：待确认。生产需重启 WMS 服务生效，未部署，未操作生产库。

### BUG-2026-12-13-009: 工程重复抵扣可用库存、追加采购无提示、零领料仍能完工

- 根因及影响：按合同单独取仓库余额使两个工程都能抵扣同一批库存。未确认供应不抵扣缺口，但重复请购时看不到可能重叠的原采购单。工单关联完工仅检查成品和数量上限，未检查净领料。
- 修复：按同仓工程需料日、交期、合同号顺序试算，不写预留。核算与请购提交共用结果，追加采购核对原单快照。完工草稿生成与实际过账必须有本工单已过账净领料，完工后不得通过退料或反提交将净领料降为零。列表可查已完工未领料。详见[工程进度说明](../../PROJECT_PROGRESS.md)。
- 同类点已排查：工程 BOM 普通页与工作台、生产工单、入库完成、整单修改、批量与移动端共用校验、退料、领料反提交、采购确认和退货处置、销售履约、委外收发。无来源的独立库存单不猜测工单。历史异常单据不自动更改。
- 回归：test_project_bom.py、test_project_equipment_http.py 按未领料、领料草稿、已领、退光、反提交、超量、在途和多仓校验。隔离副本撤去改动后复现零领料草稿返回 200、完工校验放行。Chrome 及合成两单分别按四张工单领料后办理，甲乙各需 6、可用 2 合计缺 10。测试进度跟进、重复提交、版本冲突及委外绑定。
- 集成复验（006 至 009）：首次全站检查发现工程页未声明日期依赖、导入确认破坏模块分工。补齐日期资源声明，销售确认重试归入原导入模块。对账隔离用例加载真实合同函数，退料用例按实际锁定读取参数提供工单，采购下推区分缺供应商与有效供应商下的 70 超量、60 合法。登记四项拆分后台账状态，保留原历史分布及业务断言。八个关联测试文件本地 67 通过、4 个 Linux 专用用例交 CI。
- 生效确认：待确认。生产需重启 WMS 服务生效。上线前须另行授权，先备份并核表结构，未改生产。

### BUG-2026-12-13-010: 工程实领未被工单识别且保存误判超领，末批完工缺少齐料校验

- 口径更正：下文为未部署的 248 候选记录。用户后续明确每工单一份独立总表，以 BUG-2026-12-13-014 为准，禁止部署 248。

- 根因及影响：领料归合同而完工只按单工单取数，工单快照计划为零。不同物料混算齐套。
- 修复：使用有效合同总 BOM 和已过账有符号流水，扣实退，按品项算齐套。合同零净领料禁止完工，允许分批，最后一批逐项领齐。反提交、退料同样保护。普通工单沿用原规则。
- 同类点已排查：工程、工单、普通及移动领料保存、完成、退料、反提交、完工、列表详情、打印、进度和缺料试算。 Android、AI、导入、导出及脚本按共用服务和引用检索，未做真机或生产办理。
- 回归：test_engineering_chain_20261213.py、test_project_equipment_http.py 等。合同两工单、草稿占用、末批不足、补齐、禁止撤回、真实超量与正常保存。 隔离旧版复现，新版分组复测。
- 生效确认：待确认。生产需重启 WMS 服务生效。本次未部署，未改历史数据。

### BUG-2026-12-13-011: 销售下推错用发货仓作为原料仓，备料与工单操作重复

- 根因及影响：上下游默认同仓，计划时间、到货日期缺少衔接。
- 修复：分别确认发料与成品仓、计划日期，新增按本仓可领量与可请购量填数，区分未建 BOM，进度列示实际收货。
- 同类点已排查：销售下推、工程页、生管下达、采购入库、工程进度和首页待办。 Android、AI、导入、导出及脚本按共用服务和引用检索，未做真机或生产办理。
- 回归：test_engineering_chain_20261213.py、test_project_equipment_http.py 等。双仓浏览器实办，工程和采购回归。 隔离旧版复现，新版分组复测。
- 生效确认：待确认。生产需重启 WMS 服务生效。本次未部署，未改历史数据。

### BUG-2026-12-13-012: 合并入库逐台发货丢来源或过账被空箱号拦截

- 根因及影响：只接受入库时已有箱号，同来源多台共用下推标识。
- 修复：显式选原入库行，逐台登记唯一箱号并关联设备和下推明细，复核原箱号、仓库、销售行、数量及占用。
- 同类点已排查：登记、下推、草稿、完成、反提交、回查及 Excel 打印。 Android、AI、导入、导出及脚本按共用服务和引用检索，未做真机或生产办理。
- 回归：test_engineering_chain_20261213.py、test_project_equipment_http.py 等。合并行 2 台申请 3 台拦截，2 台草稿及完成成功，原有预编号路径复验。 隔离旧版复现，新版分组复测。
- 生效确认：待确认。生产需重启 WMS 服务生效。本次未部署，未改历史数据。

### BUG-2026-12-13-013: 已发货选单页残留、三单对账导出与纸质单号缺失

- 根因及影响：旧标签不重新取数，导出漏流水与差额，默认送货单打印缺单号。
- 修复：返回未编辑列表时刷新，可发选单按筛选重查。三单对账页面导出补数量及差异，保留旧含价接口。数量模式送货单省略价格列，标题加单号。
- 同类点已排查：首页、列表、选单、销售对账、默认 Excel 和预览。未改自定义模板。 Android、AI、导入、导出及脚本按共用服务和引用检索，未做真机或生产办理。
- 回归：test_engineering_chain_20261213.py、test_project_equipment_http.py 等。浏览器选单回切、纸面预览，销售报表真实工作簿和原接口回归。 隔离旧版复现，新版分组复测。
- 生效确认：待确认。生产需重启 WMS 服务生效。本次未部署，未改历史数据。

### BUG-2026-12-13-014: 同合同多张工单总表版本冲突，净领、缺口与末批完工串单

- 根因及影响：将选单依据当作计划及实绩归属。248 中乙工单首版被判甲单改版，甲只领 2/6 却因乙未完成放行末批。用料差异表同合同两单计划各 10 件只显示 10 件。
- 修复：按最终确认一张工单一份总表，按合同列出各工单。工单独立版本、草稿、需料、采购覆盖、领料、退料、补料和末批校验。零净领料禁止完工。表内工单号与当前工单冲突拒绝导入。未分配历史单据不回填、不充抵。新增 project_bom_revision.work_order_id 可空列和索引，旧库须单独升级。
- 同类点已排查：工单详情、列表、删除、普通和移动领料、保存、完成、反提交、退料、入库、工程进度、工作台、版本恢复、缺料试算、用料差异、采购关联、Excel。检查 Android、AI 和脚本对共用入口的引用，未做现场扫码。旧合同多工单未归属的版本须人工核对。
- 2026-12-13 补充复验。249 全站扫描发现选单页工单链接会覆盖原列表。工单和总表两类记录均改为新标签打开，保留原合同列表。隔离环境修复前全模板扫描及两工单页面断言均失败，修复后复验这两项与相邻模块。生产需重启 WMS 服务生效。
- 回归：test_engineering_chain_20261213.py、test_project_bom.py 等。隔离副本复现两项业务错误及 10/20 差异。独立两订单与报价转单按工单建表、退补料、分仓过账、追溯，126 次请求对应 383 行逐步报表核对，差额为零。同合同两张工单通过浏览器分查 4 件和 2 件。
- 生效确认：待确认。生产需重启 WMS 服务生效。本次未升级生产库、未上线。

### BUG-2026-12-13-015: 销售下推日期依赖、数量版送货单表头和工单切回焦点刷新

- 根因及影响：248 全站测试发现销售页新增日期控件缺资源声明，去掉价格列影响既有合并位置。浏览器发现切回工单后的焦点刷新会打断首次完工操作。
- 修复：声明日期资源，数量版用来源销售单、备注替代价格列，保留表头与签字布局。焦点恢复后延迟复核，有弹窗时不重载。
- 同类点已排查：日期资源全页检查、默认与定制打印、价格显示、标签切换和工单刷新。未替换客户自定义模板。
- 回归：test_web_page_assets.py、test_fit18_20261212.py、test_out_order_print_signature.py 及工程链路。两项原 CI 失败本地均通过。现场打印待核对。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-13-016: 发货信息日期控件资源与分页链接检查失败

- 根因及影响：ef525904d 的发货登记、列表缺日期资源声明。翻页用 **filters 传全量条件，静态契约无法识别。
- 修复：声明日期资源，动态添加和移除行同步维护日期控件，签回勾选同步日期。分页显式传入全部五项筛选。
- 同类点已排查：全站模板资源与翻页参数扫描，关联 BUG-2026-12-13-015。
- 回归：test_web_page_assets.py 和 test_filter_params_follow.py 修正前两项失败，修正后 64 项通过、121 项按适用性跳过。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-13-017: Windows 发货工作台的跨越速运登录页停留在加载动画

- 原因及影响：原选单只支持 WebView2。跨越登录页在本机工作台及独立 WebView2 对照中未显示表单，完整 Edge 能显示。平台内部原因未确定。
- 修复：跨越改用本机完整 Edge 专用窗口，按 WMS 地址及账号隔离，显式选单才读取可见订单字段，在原单预览后确认。货拉拉沿用内置窗口。
- 同类点已排查：两个承运平台入口、登录会话、浏览器构建包、选单脚本和发货保存流程，查重未见其他跨越订单读取入口。
- 回归：test_shipment_browser.py、公开登录页及合成订单实测覆盖取消重选、会话复用、单号冲突、非平台域名拒绝及签收与纸质回单分离。
- 生效确认：待确认。需更新 Windows 工作台并使用带选单按钮的 WMS。未登录真实企业账号，未上线。

### BUG-2026-12-14-001: 物料二维码标签去掉计量单位并标明打印默认版式

- 根因及影响：BUG-2026-12-13-003 给内置 90×50 模板 A1 增加单位，预览、纸面和下载都带出该值。模板中心并列展示内置版式与保存的模板，缺少直接打印时所用版式的明确标记。
- 修复：按使用人要求让 A1 留空，保留名称、规格、编码和二维码位置。内置模板升级至 v4，兼容 default、v2、v3，读取和启动同步都识别旧版。模板中心按打印页选择顺序标明“打印默认”和“新建用”。
- 同类点已排查：物料及入库明细、批量补打、签名队列共用 Excel 标签预览，核对下载、编辑读取和空列表回退。保留自定义模板单位字段，不改变物料档案、手机网页、安卓扫码详情、其他单据及独立旧 TSPL 路径。
- 回归：test_excel_print_unification_20261207、test_print_template_label_excel、test_batch_label_template_loading_runtime、test_label_layout_validation。隔离组件验证空列表、已保存模板、旧文件升级、多张下载及自定义单位。Edge 离线验证模板标记、打印样式与二维码图片。
- 生效确认：待确认。生产需重启 WMS 服务生效。完整应用和冒烟由目标 CI 验收，实物出纸待现场确认。

### BUG-2026-12-14-002: 持久上传目录导致在线新建后提示打印模板文件不存在

- 根因及影响：生产封存制品将 static/uploads 联接到持久目录。新建已复制文件和保存记录，AUD-021 的通用路径解析和部分读取方却要求真实路径仍位于程序静态目录，编辑网格、下载、预览与模板选择会误判文件丢失。
- 修复：在统一解析处识别固定 uploads 下 print_templates 的直接 Excel 文件，拒绝父目录、二次链接和非法扩展名。保留其他静态文件的目录限制。编辑、下载和各报表复用同一校验。无需更新数据库或复制历史文件。
- 同类点已排查：全局、入库、出库、标签、销售报表、库存查询和通用报表，以及文件清理与模板登记。网页和队列共享入口，移动端与脚本未发现独立模板路径拼装读取。保留旧模板升级、角色、版本冲突和默认选择规则。
- 回归：test_print_template_linked_uploads.py 覆盖真实目录映射、隔离新建、编辑保存、旧版本拒绝、预览、下载、标签导出及三类报表。组件回退复现，恢复通过。Edge 隔离编辑后刷新重读及样本预览通过。
- 生效确认：待确认。生产需重启 WMS 服务生效。精确提交 CI 和现场实物出纸分别核验。

### BUG-2026-12-14-003: 电脑导航与报价流程图仍显示旧系统名称

- 状态：已修复。生产需重启 WMS 服务生效。
- 复现：在电脑首页进入「业务流程」，浏览器标题已更名，左侧栏和流程图标题仍显示 WMS。窄屏电脑版和工程 BOM 独立页头也使用旧名。
- 根因与修复：共用布局、独立页头和静态流程图各自保存了品牌文案。电脑版导航和默认标题使用「制造业务管理系统」，替换流程图标题并同步替代文字。原图尺寸、标题以外的像素和链接保持不变。
- 同类点已排查：登录页、首页、导航、工程 BOM、查看原图、手机入口及 Android 名称。保留仓储入口、手机工作台和 App 的 WMS，未改业务流程或单据模板。浏览器已保存的旧书签是用户本地数据。
- 回归：tests/test_menu_document_regressions.py 新增三项断言，旧版 3 项失败，原有 134 项通过。修复后隔离回归 138 项通过（含浏览器页面准备），Chrome 实测桌面菜单、流程图与原图、窄屏电脑版、手机工作台和工程 BOM 页头。
- 生效确认：待目标提交 CI、生产重启与运行版本核对。

### BUG-2026-12-14-004: 手机工单领料改成零或清空后仍提交原数，换产品可沿用旧编号

- 根因与修复：提交回退到缓存数量、核料时重建行、异步选择未作废旧值。按当前控件校验数量，局部更新核料，改字时清空旧关联并失效过期响应。保留公共选择与键盘接口，物料搜索接受 warehouse_id。新建工单共用保存重试机制。
- 同类点已排查：H5 领料、新建工单、工程总表、MRP、物料搜索 API。覆盖 0、空、负数、1.25、连续核料、换产品、两仓查询。手机真机待验。
- 回归：test_flow_ui_20261214、test_flow_chain_20261214、原版及修改后离线 Chrome。生产需重启 WMS 服务生效。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-005: 工单领料直推退料缺可靠原单，超退和撤回原单会多库存

- 2026-12-14 复验：ddfb08723 的 Linux 业务回归发现反提交被正确拦截，但返回码发生变化。恢复原工程关联退料冲突 409、普通领料及工单余量不符 400 的契约。增加精确返回码断言，保留数量及库存断言。

- 复现：手填工单号领 10 件，退料改 50 件仍可办理。退料后可撤回领料。详情操作引用未定义的 orderId。
- 根因与修复：新退料统一使用已有原领料外键，锁定原单，逐物料累计已退及待退，编辑排除本单。校验工单、仓库、库位及原单状态。缺来源的历史退料只拦截待核，不按文字分摊。修复前端原单 ID 读取。
- 同类点已排查：表头、表体、增行、批量增行、单张、批量、工单及工程总表、反提交。回归 test_flow_guards_20261214、test_production_audit_batch_a_20261210、test_engineering_chain_20261213。原单同料多行按物料限量，未新增行级外键。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-006: 采购收货和入库批量、移动办理未统一复核停用，识别草稿类型不受限

- 根因与修复：数量控制与物料有效性耦合，办理分支各自校验。采购收货先验证物料，入库上锁后复查明细，识别接口仅接受支持的入库类型，不接受无原单退货。
- 同类点已排查：采购下推、PC 单张和批量、H5、原生识别。停用后的历史出库清仓规则不变。回归 test_flow_guards_20261214、test_purchase_push_reservation_concurrency。真机识别待验。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-007: 销售退货待办未占用普通明细且能撤回来源出库

- 2026-12-14 复验：两张旧普通退货草稿各占 6、原发 10，办理时互相卡住。新建与编辑继续预占，办理按原出库写锁和实际已退校验。一个账号办成后另一账号超出剩余 4 件被拒，逐台设备仍由绑定草稿独占。

- 复现：出库 10 件，待退 6 件仍能开 5 件或撤回原出库。
- 根因与修复：仅逐台设备预占。按原出库明细计算有效已退及待办，编辑排除自己，删除释放。单张和批量删除检查退货依赖，实退统计口径不变。
- 同类点已排查：登记选单、保存、办理、退货反提交、来源撤回和删除。回归 test_flow_chain_20261214、test_sales_workflow_completion，待办保留占用与释放后允许再次建单均验证。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-008: 传统产品 BOM 领料入口仓管可见但创建被拒绝

- 根因与修复：页面与草稿接口角色不符。2026-12-14 使用人确认仓管可建草稿，保留生管、管理员及已有办理权限，未授权其他角色。
- 同类点已排查：基础资料 BOM、工单领料选择、工程总表下推。回归 test_requisition_bom_picker，仓管创建 6 套每套 2 件，库存 10 禁止办理，无流水，采购和只读拒绝。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-009: 委外发料单办理未同步推进待处理主单

- 根因与修复：快捷发料会推进加工状态，发料草稿完成只记录子单。关联待处理主单同事务转加工中，保留原状态和库存校验。
- 同类点已排查：按 BOM 生成发料草稿、快捷发料、单张发料、撤销与收货。回归 test_subcontract_posting_audit，含审计失败回滚及成功时主子单库存一致。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-010: 平板滚动、列表重复排序、完成单输出、页签和期初操作异常

- 2026-12-14 复验：批量操作依据实际勾选框的只读标志判断，避免其他页面节点误触发拦截。同步校准真实列数、仓库 ID、浏览器顶层对象、真实模型及台账历史回归夹具。

- 根因与修复：H5 继承桌面滚动限制，列表重复绑定，勾选框混用写操作条件，恢复页签未区分账号和刷新。修正失效期初明细选择器与空表列数、MRP 确认函数、报表反馈、会话跳转和已审阅的脚本哈希。
- 同类点已排查：入库、出库、采购、物料、壳层、MRP、期初、报表及 H5。回归 test_flow_ui_20261214、test_page_script_extraction_runtime、test_column_resize_sort_runtime、test_requisition_audit_batch2_20261128。浏览器验证 360 至 1366 宽滚动。实际打印待验。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-011: 首批确认量已收完仍预填旧交期与仓库导致变更剩余采购被拒

- 复现：采购 100 件，确认并实收 60 件，随后将订购总量改为 90 件。页面回填旧交期与仓库却不填数量，提交时被三项必须同时填写的规则拦截。
- 根因与修复：变更表单只有数量使用剩余确认量。已有确认量且明确收完时，三项一起留空。有效承诺保留，部分填写仍拦截，历史收货不变。
- 同类点已排查：采购详情、后端变更、履约余量与入库来源。回归 test_flow_purchase_change_20261214、test_purchase_fulfillment_20261210。不新增多交期承诺。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-012: 普通 BOM 精度越界、同品多个版本被自动代选，委外发料依据不明确

- 根因与影响：普通 BOM 保存与导入先舍入，0.004 可能丢失。销售排产、MRP、工单和委外分别取首份或末份，存在错料风险。
- 修复与同类排查：普通 BOM 变更用量最多两位，超出拒绝，原用量未变保留，重名版本拒绝覆盖。核对表单失焦、换料、粘贴、导入、按套数领料、销售下推、MRP、子件和委外。多版本明确选择，子层不清不生成部分用量。委外第一次按 BOM 建稿固定依据。工程总表仍逐张工单核算。
- 回归：test_flow_closeout_20261214、test_flow_chain_20261214、test_bom_history_orm_20261113、test_bom_management_audit，核对 1.235、1.234、0.004、两版本及委外 4 套各 3 件。生产需重启 WMS 服务生效。
- 生效确认：待确认，未发布，不改历史。

### BUG-2026-12-14-013: 销售变更未保护生产占用，工单关闭和手机可领数量不一致

- 根因与影响：销售只校验已发，工单结案未检查待办，手机数量没有完整扣除草稿。订单 10 已排 8 仍可减至 7。
- 修复与同类排查：按来源订单行检查生产占用、拆行改价、取消、关闭和反结案。工单结案检查下游单据和子单。手机列表、扫码及下推共用待领口径，缺仓不显示全仓库存。核对领料列表、打印、工单弹窗操作和失败保留。
- 回归：test_flow_chain_20261214、test_flow_closeout_20261214、test_sales_fulfillment_20261210、test_flow_ui_closeout_20261214。100 减实领 60 和待办 15 后最多 25，删除待办后恢复 40。生产需重启 WMS 服务生效。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-014: 停用产品凭原出货退回受阻，发货余量可能向上取整

- 根因与影响：停用校验没有区分已出货退回，选单显示和后台分别舍入，售后下推缺库位。销售、售后录单也存在复制字段遗漏或半填行丢失。
- 修复与同类排查：停用成品只凭原已完成销售出库明细和合同退回，逐行检查、复核来源和可退量，其他新单不放行。核对单张、批量、移动端共用完成校验。选单、逐单及批量下推保护未发上限。补售后库位、草稿录入权限及半行提示，修复销售仓库选择、客户搜索、行删除与合同工程复制。
- 回归：test_flow_chain_20261214、test_flow_guards_20261214、test_flow_ui_closeout_20261214、test_sales_edit_zero_price_runtime，以及离线 Chrome。生产需重启 WMS 服务生效。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-015: 委外选料截断、采购导出缺少输入值、报表条件和导入错误信息丢失

- 根因与影响：委外明细只预取 500 项，原生表单反完结返回 JSON，导出仅读文本，切页只带固定地址，重置未清除隐藏编号。
- 修复与同类排查：核对委外发收入口和完整物料集，按原权限办理。采购申请导出显式读取本次下推数量。核对出库分类、五处采购视图、台账、非数字占位、打印筛选和打印路由。批量导入失败展示逐行原因并转义。
- 回归：test_flow_ui_closeout_20261214、test_flow_closeout_20261214，合成 505 项和离线交互对照。未验证现场打印。生产需重启 WMS 服务生效。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-016: 销售选单及下推把来源数量 1.235 放大为 1.24

- 根因与影响：待发量、仓库可发量、选单预填和保存借用了金额的两位精度，完成时库存原语又会归整数量，导致来源、发货、库存流水及报表不一致。
- 修复：承接 BUG-2026-12-14-014 的超发保护。按使用人 2026-12-14 确认，销售来源行按原数办理，最多四位。报价、导入、订单变更、选单、单张及批量下推、整单编辑、累计发货上限和退货校验统一核对。按原数量算金额到分。只有核实销售关联的出库、退货行可经既有 apply_stock_delta 使用原数，反提交按原流水冲回。不更改普通手工库存单精度，不改历史数据。
- 同类点已排查：销售履约、可发量、库存占用、详情、选单、销售退货、手机与批量完成共用校验及库存入口、销售报表与导出、通用库存报表、内置打印。普通采购、生产和盘点的独立精度规则及 AI 经营分析不在本条变更内。
- 2026-12-14 CI 复验：首轮 verify_sales_return_inbound 暴露退货提示将 10.00 显示为 10.0。退货保存、完成和出库上限提示统一调用 format_quantity，至少两位，精确到四位。新增上限 10.00、1.235、1.2345 精确提示断言。
- 回归：tests/test_fix56_sales.py 覆盖 1.235、1.2345、0.0001、分批、超量、混合来源、分仓和库位、金额、退货和冲回。核对销售对账、全口径出库、仓库月报、物料收发存和库存台账及 Excel。隔离 Chrome 选单与草稿显示 1.235，零库存禁选，打印合计 1.235 个。
- 2026-12-14 补充验证：复查已完成退货和反提交的依赖检查，发现历史行仍以两位比较已退与实发，会误拦 1.2345 或放过 0.0001 的超退。document_return_guard 统一按四位核算。test_sales_historical_return_guard_four_places 四项在 266 均失败，修复后通过。
- 生效确认：待确认，生产需重启 WMS 服务生效。未连接生产库，未实物打印。

### BUG-2026-12-14-017: 销售报价空表头、选单重复提示、经办人和送货单核对信息不全

- 根因与影响：报价最后一列未命名且物料缺少选择器。选单重复反馈，工作台缺少快速查单，销售草稿复用领料标签。客户地址仅按名称查找，内置打印缺少分单位合计与签收日期。
- 修复：复用物料选择组件，明确操作列。工作台可快速查单并返回。选单核库存后才允许勾选，保留内嵌跳转。出库明细显示逐行来源与经办人。客户联系方式仅作档案核对，限定管理员、销售和仓管，来源不明且客户重名不自动带入。沿用现有发货模块与人工分享，未新增自动外发。内置打印按单位汇总，补充签收区域，维持价格关闭时隐藏价格。
- 同类点已排查：销售报价、工作台、选单、详情与表头编辑、既有发货信息、微信分享配置、默认 Excel 及网页打印。原报价保存报错未稳定复现，客户自定义模板维持原布局。
- 回归：隔离 Chrome 1366×768，销售选择物料并保存报价，核对工作台、来源草稿和打印预览。管理员核对微信配置与销售出库编辑框。tests/test_fix56_sales.py、test_sales_shipments.py、test_sales_entry_component_20261211.py 等核对关联、价格开关与导出。
- 生效确认：待确认，生产需重启 WMS 服务生效。未发送消息或操作外部物流服务。

### BUG-2026-12-14-018: MRP 数量显示不全，下推采购申请与采购单误用金额精度
- **根因与影响**：固定列宽挤压数量、表头及日期，工单状态直接输出代码。MRP 下推采购申请时已推历史保留四位，申请行却先取两位。申请执行统计、分配未关联旧采购行、全量及选中生成采购单再次按两位取数。1.235 件、单价 2 元的申请曾生成 1.24 件及 2.48 元采购单。
- **修复**：算料表使用自适应列、局部横滚与 136px 数量框，状态复用生产工单标签。采购申请行复用已校验的 MRP 四位数量，执行统计及下推采购单同口径，金额单独按分计算。采购数量展示保留两位起、最多四位。采购单详情下推入库时遇到超过两位的值，提示操作员按实收数量填写，避免本页无提示进位。普通采购收货及库存预留、过账精度不变，未处理历史单据。
- **同类点已排查**：核查 MRP 手工试算、历史删除、下推采购/工单/委外、来源历史、导出、采购申请与订单列表/详情、按行及整单下推、旧行分摊、完成实收及库存保护。销售来源精度分支独立，未复用至普通采购收货。此修复的多位下推范围截至采购订单，未开放多位库存收货。
- **回归**：隔离库生产账号手工试算后确认删除正常，未复现历史删除报错。1.235、12.345、1234.567 下推历史合计 1248.147。12.345 件全量生成采购单金额 24.69 元；1234.567 件选中下推 1.235 件，金额 2.47 元，申请剩余 1233.332 件。见 tests/test_fix56_production.py 及采购单详情 Jinja 真实过滤器回归。按修前应用回退验证，C 组 11 项回归全部失败，修复后 11 项通过。
- **生效确认**：2026-12-14 本地隔离验证。生产需重启 WMS 服务生效。生产及现场待确认。

### BUG-2026-12-14-019: 委外加工中缺少发料入口，快捷收货缺少本单余量，反完结打开原始响应
- **根因与影响**：模板把两种发料入口限制在草稿，后端已允许加工中继续发料。快捷收货只提供物料检索。反完结表单直接提交到返回 JSON 的端点，失败时也可能丢失当前页面。
- **修复**：复用后端当前角色和状态边界显示发料及按 BOM 生成发料草稿入口。收货按本单产品列出待收、草稿占用和可收量，仅有一种可收产品时预填，单位加工费保留人工填写。完结和反完结经统一确认及客户端提交，保留少收数量和原因校验，成功刷新本单，失败提示并保留输入。
- **同类点已排查**：核查列表、详情、快捷发料、按 BOM 草稿、收货、完结、反完结、提交与反提交、加工费对账和物料档案价格。权限、状态机、库存和审批规则未改。预制数据表头零值不据以重算历史金额。
- **回归**：生产账号加工中可打开两种发料弹窗。两行各 5 件、单价 12500 元，合计和列表均为 125000 元，已收加工费独立显示 0。单产品预填 5，模板验证待收 4 减草稿 1.2 后可收 2.8。空白少收原因在原页受阻，填写后完结、反完结、重新提交和反提交正常。原报告的正常完结跳 JSON 未复现，另复现并修复反完结跳 JSON。角色和状态矩阵、请求失败与成功由 tests/test_fix56_production.py 覆盖。
- **生效确认**：2026-12-14 本地隔离验证。生产需重启 WMS 服务生效。生产及现场待确认。

### BUG-2026-12-14-020: 工单列表和 BOM 选择拥挤，BOM 操作遮挡及编辑反馈不清
- **根因与影响**：工单五卡按四列布局，版本固定加 v 导致重复前缀。BOM 编辑继承 30 行占位和混合单位用量合计，缺少单行删除和离焦校验。列表操作越界遮挡，齐套弹窗过窄。
- **修复**：工单五卡同排、设置产品列最小宽度并修正文字。BOM 选项缩短并按发料仓复用齐套试算展示每套子件参考用量，清空或切换后忽略过期响应。BOM 编辑保留必要行、增加删除行和损耗校验，底部显示子件行数。列表按钮可换行，齐套试算按窗口可用宽度显示。
- **同类点已排查**：核查 BOM 详情、新建、历史行和复制、粘贴、只读角色、共享调拨/盘点/领料表格、齐套试算、工单新增/下达、补料候选和完工入库预占。发料与入库沿用系统默认仓，未指定独立发料默认仓。无新增写库存入口。
- **回归**：tests/test_fix56_production.py、node tests/test_bom_history_browser_20261113.cjs（20 项通过）。浏览器确认 V1.0 与每套接触器 2 个；新增再删除一行回到 1 行，5% 转为 0.05，5 判无效。鼠标打开齐套试算，结果表与可用区域均宽 1050px。正常逐字补料检索后点击标题候选关闭。计划量 5，输入 6 被拒，未领料也被拒；原料仓 L1 领料 10，生成 2 件产品入库草稿后剩余上限 3。未完成产品入库。
- **生效确认**：2026-12-14 本地隔离验证。生产需重启 WMS 服务生效。生产及现场待确认。

### BUG-2026-12-14-021: 物料档案顶部标签菜单丢失选中项，合并失败需重选，关键列超出首屏

- **根因与影响**：顶部菜单固定链接没有同步批量栏勾选值，进入批量打印页会提示未选择。分类侧栏固定占宽且长字段强制单行，1366×768 嵌入页库存和操作列不可见。合并执行失败后失效处理同时隐藏比对区，原两项无法直接重新预览。
- **修复**：顶部链接随勾选、全选和清空同步，空选仍保留手填入口。中等宽度下分类横排，编码、品名和规格等可换行，保留列宽设置及附加列滚动。超过两项显示合并限制。管理员校验改在比对后输入，失败保留上次对照并清空口令、确认和旧预览凭证，须重新预览并人工确认。不同单位仍拒绝合并。
- **同类点已排查**：核查物料列表顶部、单行打印、批量栏、远程队列入口，清空与全选事件，以及合并候选、预览、凭证、管理员校验和历史引用保护。未改合并服务、库存、权限、移动端和队列任务。
- **回归**：修复前 `tests/test_fix56_printing.py` 选中链接和失败重试两例均失败。隔离浏览器实点 2 项和 3 项、异单位、合成账号无效口令、重新预览及取消，校验旧凭证不可提交。两种价格模式均未出现桌面重复卡片，操作列右缘分别在嵌入页 936 和 1009 像素处。未执行成功合并。
- **生效确认**：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-022: 标签模板纸张方向不直观，工具条、边距及示例预览范围异常

- **根因与影响**：把 Excel 旋转标志直接当作物理朝向，90×50mm 误标纵向。工具栏强制单行，页边距标签与输入框自由折行。示例按整个编辑网格计算宽度，未按实际打印范围和标签纸面高度收敛。上传区列宽加外间距超出栅格，模板行被推到首屏之外。
- **修复**：按最终宽高显示朝向和毫米值，保留原文件宽高与旋转语义。工具条按组换行，边距成对排布，模板列表位于上传区上方。插入字段提示坐标和超区信息，预览依据明确的打印区域并跟随既有保存扩展规则，物料标签按纸高约束示例，保存后同步范围。
- **同类点已排查**：检查通用、入库和出库共用编辑器的页设、保存快照、示例明细扩展、预览缩放和模板中心各分类。标签按高缩放仅作用于物料标签示例。
- **回归**：`tests/test_fix56_printing.py` 初始纸张、示例范围、布局约束均失败。隔离浏览器实点标签分类、新建、切换方向、插入品牌、示例、保存并重新读取。两排工具条内容宽从 1593、1401 降至各 1092 像素，四边距输入框同排，上传控件同排，模板行首屏可见。A4 插入品牌后保留 A1:B4，实测示例从 90×53.71 收敛至 90×50mm。
- **生效确认**：待确认。生产需重启 WMS 服务生效。未核对实物走纸。

### BUG-2026-12-14-023: 长物料标签右侧空白、尺寸副标题重复和暂停队列提示矛盾

- **根因与影响**：仅扩展长文本行高再缩放整张标签，90×50mm 内置版式长品名样例实际内容宽约 49.2mm。预览固定左上对齐，尺寸与模板名重复，队列暂停空态仍引导点击禁用按钮。
- **修复**：仅对符合原始内置 v4 布局特征的生成副本按内容测量列宽和行高，批量预览与工作簿共用排版，二维码保留静区，工作簿按单页输出。预览在纸面内居中并去重尺寸，队列按实际状态显示工作站、打印机和令牌引导。未修改已保存的工作簿、默认模板选择或业务数据。
- **同类点已排查**：核查标签菜单、批量预览、模板选择、Excel 下载、二维码生成与工作台路由。无证据显示下载清空页面或选择框有重复箭头，保留下载和选择行为。
- **回归**：`tests/test_fix56_printing.py::test_fit_label_rows` 修复前宽度断言失败。隔离浏览器两入口均显示 2 张，长样例实际内容宽约 86mm，名称及规格无裁切，预览码图原图宽 328 像素。导出 2 张工作表各 1 码，下载后原页正常；另核对含品牌自定义版式下载与两个 31 像素高的下拉框。正常队列可打开新增工作站，暂停时按钮禁用且空态指引相符。另以 Jinja 渲染已有工作站、无打印机和令牌已加密的提示分支。
- **生效确认**：待确认。生产需重启 WMS 服务生效。未执行设备打印、实体扫码或外部派单。

### BUG-2026-12-14-024: 窄屏切回桌面后工作区空白，多页签、通知和弹窗遮住入口

- 根因与影响：窄屏启动跳过工作区初始化，改回桌面宽度后未恢复。首页的电脑版标识也会被当作不同业务链接。长页签撑宽工作区，外框响应滚动，通知占据右上关闭区域。
- 修复：首次进入桌面宽度时初始化一次，首页去重，激活页签同步滚动。限定桌面外框并由内容区独立滚动；通知改在下部出现，除关闭键外不拦截点击，弹窗主体超高可滚动。
- 同类点已排查：普通登录、手机网页、管理员和业务岗首页、标签页恢复、补料和仓库弹窗、销售编辑、工具栏。手机直接导航及权限保持原样。
- 回归：tests/test_fix56_desktop.py 的窗口切换及当前页签回归。Chrome 390×844 点击打开电脑版并转为 1366×768 后首页内容可见，仅一个首页页签。连续打开八个录单页外框滚动量 0，当前页签右边在 1351 像素以内。仓库新增空校验后实际点关闭。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-025: 领料与退货首屏明细被合计遮住，候选层、保存与返回入口不一致

- 根因与影响：吸底合计压在表格输入行上，固定间距和多行说明挤占可用高度。候选位置直接取较高一侧。工具栏去重把连续开单与列表链接一起隐藏。采购申请加载明细前已能点按钮。
- 修复：合计随表格排列，收起快捷键说明，短屏紧凑录单。候选有可用空间时优先向下。采购申请初始化完成再开放操作。保留角色与单据类型区分，补齐其他入库、领料的保存并新增。销售与采购退货使用经办人文案。
- 同类点已排查：采购申请、订单、采购/产品/其他入库、领料、采购退货、其他/销售出库、专用工具栏与单据导航。人工办理、下推草稿及权限边界未变。
- 回归：tests/test_fix56_desktop.py、test_purchase_entry_save_busy.py、test_document_grid_clipboard.py。1366×768 八类录单页首行三点命中及实际输入；等效 125%、1440×900、1920×1080 分别以仓管复验六类库存单。申请单空保存、添加行、最后一行搜索正常，生产账号仅能保存草稿。
- 2026-12-14 补充验证：嵌入的采购申请显示全局保存按钮后，隐藏的原按钮无法通过 Ctrl+S 可见性校验。在普通保存按钮与对应工具栏间建立关联，保留初始化、禁用、只读、对话框与直接办理的拦截。采购订单、采购申请和库存录单均排查。test_keyboard_save_semantics 新用例在修复前失败，实测空白采购申请从“没有普通保存操作”恢复为“请至少添加一条采购明细”。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-026: 库存调拨缺少仓库筛选，旧书签与列表导航异常

- 根因与影响：调拨筛选未覆盖调入与调出字段。旧期初列表和台账路径未映射。空调整列表仍提供翻单。通用列宽把期初明细和单号按等宽挤压。
- 修复：调拨查询、导出和分页共用同一仓库条件。两处旧入口复用原有权限和页面。空调整单禁用翻页。保留期初默认宽度，为单据列表指定初始列宽，保留用户列宽设置，宽表右侧保留操作。
- 同类点已排查：库存查询、期初、出入库列表、采购申请和采购订单、调拨导出与调整单，未添加未经授权的隐式全仓查询。
- 回归：tests/test_fix56_desktop.py。旧路径均有可用页面，选择原料仓筛选调拨，空调整四个翻单按钮均禁用，点击采购单详情成功。首屏可见采购单号、日期和操作。
- 2026-12-14 补充验证：265 对售后出库草稿 GET 加了与新建相同的仓管限制，既有只读角色会被重定向。恢复登录后只读查看，仍由原有权限校验约束新建和写入。test_inventory_audit_permissions 验证只读字段与保存入口，test_flow_ui_closeout_20261214 验证无权新建者被拒。三份调拨导出与调入、调出及全仓页面逐行相符。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-027: 采购统计切换维度丢失筛选，常用报表首屏难以查看

- 根因与影响：维度链接未携带表单参数，报表说明和筛选占用过多空间，关价后仍按四列排版。
- 修复：保留兼容查询字段和嵌入标识，切换时重新分页，不携带无关排序和令牌。统计说明按需展开，仪表盘、采购和报表卡片自适应。
- 同类点已排查：采购订单执行、采购入库实收、按物料/供应商汇总、收发存、仓库月报、退货分析、工单领退、库存与台账。
- 回归：tests/test_fix56_desktop.py 运行真实维度处理函数。浏览器切换供应商、物料、订单明细后保留日期、半成品仓、RM-TEST、供应商和待处理状态。单窗口，三张重点报表首行均位于 652 像素工作区内。
- 2026-12-14 补充验证：265 的打印摘要忽略所有隐藏字段，日期控件转换为隐藏输入后起止日期会丢失。只保留具名起止日期，内部编号和令牌仍排除。test_report_print_snapshot_runtime 验证日期变更和延迟回包，test_material_movement_frontend_runtime 复验嵌入切换。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-028: 档案弹窗漏必填校验、合同空态与参数说明误导、用户全选无效

- 根因与影响：按钮直接序列化表单，绕过浏览器必填反馈。全选不识别可选行。合同筛选零结果仍引导建档；系统设置沿用内部编号和过时选项。
- 修复：仓库和部门校验后再提交。选中条数随有效勾选变化，区分向导和按模板直接导入。分离空档案与筛选空态。识别历史角色，禁用无有效行的全选，参数说明改写为业务用语并保留历史值。
- 同类点已排查：客户、合同、员工、分类、仓库、部门、供应商、用户、系统设置与批量工具栏。未变更账号、密码、默认配置或权限。
- 2026-12-14 CI 复验：首次修改分组标题影响启动更新自检。保留内部“运维更新”分组与默认关闭行为，通过面向操作员的标题显示“程序更新”。test_deployment_group_keeps_internal_title_and_operator_text 同时核对两处取值及默认值。
- 回归：tests/test_fix56_desktop.py。新增空保存无请求、反馈可见，零选择删除均未执行，合同无匹配提示和全选禁用状态正确。未提交系统设置。
- 2026-12-14 补充验证：补齐 265 的导入逐行错误转义依赖，核对售后半行缺码报错及空白行跳过。验证真实部门、仓库必填字段及客户端脚本指纹。保留原有样式顺序校验，按新增滚动边界和提示位置反算旧指纹。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-029: 销售按来源出库后分仓物料接口、录单候选与 Excel 数量不同

- 根因与影响：分仓物料接口先按两位归整，录单和库存查询又固定显示两位。10 减 1.235 后，实际 8.765 会显示成 8.77。
- 修复：物料接口保留分仓及库位实际数量，相关候选、当前库存字段与库存查询按最多四位显示。销售订单数量步长与后端来源精度一致，普通库存录单精度和金额不变。
- 同类点已排查：物料接口单查和批量预取、单据搜索、库存查询、入出库详情、领料、售后、销售、采购和 BOM 物料选择，未改库存写入口或金额格式。
- 回归：tests/test_fix56_desktop.py、test_fix56_sales.py。浏览器实测成品仓搜索、选中行、库存及 Excel 均为 8.765，原料仓同物料为 0。另一个物料两仓分别为 3 和 20。
- 生效确认：待确认。生产需重启 WMS 服务生效。

2026-12-14 对 012 至 015 的候选版回归修正。保留已授权角色的售后只读详情，其他无库位请求不发空库位。委外多产品单允许为有明确 BOM 的产品发料，缺表产品单列，歧义版本仍不得代选。打印保留日期，导入错误展示与提交事件一同加载。按新口径补充超精度和同版本拒绝的负例，并继续验证合法值与防重。首版 CI 失败记录保留，后续按最终 SHA 核验。

### BUG-2026-12-14-030: 复制销售、委外和调拨单可重新带入失效资料

- 根因与修复：复制绕过了建单入口的启用校验。销售复核发货仓和产品，委外复核产品，调拨检查调出及调入仓。有效销售单复制保留原零单价和行合同。
- 同类点已排查：采购、入库、出库、售后已有停用物料检查，盘点仍保留实物核对。test_flow_copies_20261214 合成测试原版五个无效场景错误建稿，新版拒绝且没有库存流水。相邻复验单号、防重、财务字段与仓库。
- 生效确认：待确认，未发布。

### BUG-2026-12-14-031: 外协未确认到仓即冲减缺料，委外收货允许计划外产品

- 根因与修复：在制、委外未交量未核对到仓日期。改为本次试算逐单明确到仓日，按需料日分配一次并列明来源。计划外产品由人工另办其他入库。
- 同类点已排查：按原委外单核对快捷、接口、建稿、加行、导入和最终过账，混合行失败回滚。回归 test_flow_decisions_20261214 的 10、2、5 案例、晚到、逾期、无日期、归属、原收货反提交和加工费。生产需重启 WMS 服务生效。
- 生效确认：待确认，未发布，未自动处理历史草稿。

### BUG-2026-12-14-032: 只退上期材料被算作本期节料，仓库改名未告知同步范围

- 根因与修复：本期无领料的退回量直接参与净领和节料计算。改为单列本期仅退料，差额、净领和比率留空，汇总排除此行。仓库改名或改编码前提示同步相关历史单据并等待确认。
- 同类点已排查：差异表共享数据源、汇总、混合物料和仓库编辑。test_flow_decisions_20261214、master_editor_lifecycle、warehouse_identity。生产需重启 WMS 服务生效。
- 生效确认：待确认，未发布，未改线上仓库或历史业务数据。

### BUG-2026-12-14-033: 报表仪表盘的领料明细快捷入口混入所有出库

- 根因及影响：报表仪表盘标注领料明细，链接却指向全部出库 out_detail，可能把销售发货当作领料查看。
- 修复及同类排查：改用已有 requisition_detail，继续传所选仓库。核对侧栏、报表入口、明细定义及仓库筛选，保留全部出库的独立查询。报表算法、权限及库存无变更。
- 回归：tests/test_flow_decisions_20261214.py 的 test_dashboard_requisition_shortcut_preserves_warehouse，普通及嵌入两种方式修复前均返回错误目标，修复后核对跳转路径、仓库和目标页。
- 生效确认：待确认，生产需重启 WMS 服务生效。

2026-12-14 复验 012、015、031、032 及 033。委外按 BOM 建稿须整单均有可明确选择的 BOM，有缺表产品时只预览不建部分草稿。未关联有效委外单的导入行不创建资料，核对同号表头后整批拒绝，行号指向首个缺单行。补测先有合法行、后有缺单行时全部回滚。原收货测试补充真实委外产品计划及正数明细，保留不同库位、仓库、幂等和冲回断言。下推保留既有空库位字段和售后选库位校验，仓库脚本指纹同步改名确认逻辑。上一版源码引用漂移已按现有符号重新核对。生产需重启 WMS 服务生效。

### BUG-2026-12-14-034: 库存分析把不同单位加成一个数量

- 复现与根因：同仓 2 台设备及 5 米电缆，inventory_analysis 逐行库存正确，分页前却直接相加为 7。
- 修复：按筛选后全量物料的单位累计。单一单位保留数值，多单位返回各单位数量和文字，合计数值为空。金额及仓库范围不变。
- 同类点已排查：库存报表、领料及出入库明细、月报已有单位分项。库存分析页面和打印复用 unit_totals，Excel 按物料保留单位、库存。未改库存写入。
- 回归：tests/test_inventory_report_departments_and_thresholds.py，隔离环境两仓采购入库、跨页、分仓、Excel，修复前甲仓总数 7，预期 2 台 / 5 米，乙仓 3 台。
- 生效确认：待确认，生产需重启 WMS 服务生效。

### BUG-2026-12-14-035: 合并退货在两张销售订单上重复计数且看不到按行补发

- 复现：同客户同合同同物料两单各发 5，合并退货分别退 1 和 2，只给第二单补发 2。第一单错误显示退 3、净发 2，第二单未列补发。
- 根因：销售详情把关联退货整单相加，异单行可以按同物料误配，补发又只看唯一来源单头。
- 修复：退货按原销售行显示数量、金额和净实发。补发沿有效原退货行和补发行关联，核对单号与主键。本单明确的手工售后保留。仅修查询，不改旧单或库存。
- 同类点已排查：核对销售详情、履约明细、退货选单、退货与售后下推、补发追溯、销售对账及打印测试。履约已有按销售行及有效下推关联取数。
- 回归：tests/test_flow_chain_20261214.py 的 test_multi_sale_return_and_replacement，原版汇总和明细失败，修正后检查甲退 1 净 4、乙退 2 净 3，库存 1，只有乙显示补发单。
- 生效确认：待确认，生产需重启 WMS 服务生效。

### BUG-2026-12-14-036: 独立打印页图标样式 404 和多处操作图标缺失

- 根因及影响：批量标签、入库和出库的独立打印模板引用不存在的 bootstrap-icons.css，旧测试只匹配文件名。另有 16 处使用本地 1.10.0 不包含的 8 个图标名，复制上一行等操作留空。上次验收只检查了公共页字体，遗漏独立文档的 404。
- 修复：三处模板与公共页统一使用本地带版本号的样式表。替换不受支持的图标名，保持按钮、下载、权限及业务逻辑不变。
- 同类点已排查：扫描网页模板、JS、样式和字体文件，检查公共页、订单、请购、工程 BOM、移动下载、管理和助手。AI-C01-ICON-20261214-001 只替换复制和未关联提示图标。未改原生端、库存、导出算法及打印数据。
- 回归：tests/test_frontend_audit_batch3_20261209.py 两个新断言在修复前及回退副本均失败，修复后通过。Chrome、Edge 标签和出入库打印页样式、字体返回 200，复制上一行显示图形。独立窗口两种模板各导出 50 张后仍可操作。双箭头及下载后原页白屏未复现。旧脚本能复现算料删除和补料候选不关闭，579f8c076 的修复在当前脚本验证通过。
- 生效确认：待确认，生产需重启 WMS 服务生效。未部署，未操作实体打印机。

### BUG-2026-12-14-037: 工单编辑防覆盖，工单和算料日志随业务提交

- 根因与修复：日志函数提前提交导致审计失败仍留下工单，草稿仅检查状态无法识别另一人保存。工单修改复用签名与写锁，业务事务统一提交操作、审计和下推结果。
- 同类点已排查及回归：工单、下推请购、委外草稿和算料。test_six_workorder 模拟审计失败及双人旧页覆盖，test_six_mrp 核对请购数量、旧单精度、单删和批删。
- 生效确认：2026-12-14 合成库隔离验证，线上待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-038: 普通 BOM 齐套及按套数领料共用现货和损耗计算

- 根因与修复：一级试算将半成品全部列作必领，领料遗漏损耗。先扣同仓可用半成品，缺口逐层展开，校验版本、环路、用量和单位。允许仓管从齐套入口选库位。工程总表和已冻结快照不重算。
- 同类点已排查及回归：普通 BOM、低层码算料、工单和委外快照。test_six_bom 验证 4 套现货加 6 套展开、歧义版本、30/40/105 对照和实际扣库。
- 生效确认：2026-12-14 合成库隔离验证，线上待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-039: 销售出库保留来源行合同并校验发货库位与停用料

- 根因与修复：编辑丢失行级合同，单张和批量确认及发货校验不一致。保留原销售行的合同及工程，冲突拦截。开库位时按实际发货单填写库位。
- 同类点已排查及回归：单张与批量确认、详情与选单发货、出库编辑和销售退货。test_six_sales、test_flow_chain_20261214 和隔离浏览器发货库位。首轮 CI 发现选库位入口缺新标签页属性、未启用库位时整单请求多发空对象。已恢复新标签页及无正文契约，补测真实 DOM 取值、确认取消和重试。
- 生效确认：2026-12-14 合成库隔离验证，线上待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-040: 委外余料按实发明细控量并保护逆向操作

- 根因与修复：余料只有用途文字，无法在修改或过账时可靠核对实发。依托下推明细绑定发料，保存和办理复核有效占用，删除草稿释放并检查反提交和完结依赖。手工发料核对物料、单位和编码，数量及报废按明细计算。
- 同类点已排查及回归：委外发料、收货、余料、普通入库、批量、移动共用检查。test_six_returns 验证 100 发、12 和 8 退、60 待退再退 50 被拒、删除释放、合法逆序恢复及停用料。缺实际耗用时未将理论耗料当实耗。
- 生效确认：2026-12-14 合成库隔离验证，线上待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-041: 人工库存整单保存与办理同一事务并保留草稿语义

- 根因与修复：人工保存与办理分两次请求，遇错可能留下草稿。明确整单意图，先刷新明细，使用原授权办理入口作为业务提交方，复用回执、库存服务及审计。下推、识别、草稿保存和分次盘点不自动办理。
- 同类点已排查及回归：采购及其他入库、出库、工单领料、调拨、调整、委外、退货和售后。test_six_atomic 注入库存和审计异常、重复请求，test_six_returns 检查委外表单重放。完整故障注入矩阵仍待扩展。浏览器断言同时核对单次请求、已办理回执、状态和实际库存。相关回归按业务准备有效发料行，提取真实反提交依赖，价格开启校验金额，关闭时校验无金额列和内容。
- 生效确认：2026-12-14 合成库隔离验证，线上待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-14-042: 数量导出去除价格列，手机领料兼容仓库编码且查全任务

- 根因与修复：非销售出库列表导出未统一判断价格开关，部分表仍输出空列。关闭价格时按列移除。手机任务先截 100 张再按名称匹配会漏单，改用无歧义仓库身份和完整候选。
- 同类点已排查及回归：出入库、采购申请、调拨、委外、BOM 和手机任务。test_six_visibility 核对开关、编码与名称、103 张任务。采购申请列表和两个导出入口对六种角色一致。外部操作暂停时不创建打印任务，另待 CI 和现场复核。
- 生效确认：2026-12-14 合成库隔离验证，线上待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-001: 仓库录单防误提交与采购入库连续录单分开
- 根因：原生提交默认 GET，入库监听器还会提前清除草稿，普通保存和详情办理均强制跳到下一张采购单。
- 修复：八个仅使用脚本保存的单据表单采用不导航的 dialog 提交模式，保留受保护的原保存入口。入库回执成功后普通保存进详情，保存并新增才开新单，详情办理留在当前单。
- 同类点已排查及回归：采购、产品、其他入库及出库、售后、销售、请购、采购、调拨盘点及调整共用入口。test_purchase_receipt_continue_entry、test_operator_entries 和 Chrome 双回车及原生提交。隔离撤回本批修复可复现，恢复后复验通过。
- 生效确认：2026-12-15 合成库本地验证，生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-002: 手机工单领料脚本早退和换仓旧结果覆盖
- 根因：领料脚本在公共 API 前运行，首屏未绑定，换仓并行返回缺少次序控制。
- 修复：扫码依赖和业务脚本移至公共依赖之后，绑定一次。按最后一次请求更新列表，加载、失败和空任务分别展示。
- 同类点已排查及回归：手机网页首次进入、刷新、换仓、旧请求失败和空任务，扫码与生成草稿回归。原生端未改。test_mobile_requisition_scan_20261210 与离线 Chrome。隔离撤回本批修复可复现，恢复后复验通过。
- 生效确认：2026-12-15 合成库本地验证，生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-003: 采购申请和订单详情导出了联查表
- 根因：公用导出读取首张表格，联查布局变化后输出错误数据。
- 修复：按单号独立下载 XLSX，沿用原查看权限、执行量及价格开关。列表筛选与详情独立，普通表格回退优先取业务表。
- 同类点已排查及回归：采购两类列表、详情、共用工具栏、导出和打印分支。test_operator_entries 用 3、101、600 行回读，含重复物料、文本型编码、同类不同单、权限和数量模式。隔离撤回本批修复可复现，恢复后复验通过。
- 生效确认：2026-12-15 合成库本地验证，生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-004: 销售订单工具栏与新增、编辑访问范围不一致
- 根因：采购角色可见写按钮，新增页只要求登录，只读账号也可通过通用页面检查。
- 修复：页面写入口和直接打开新增、编辑页按原后台写权限校验，未扩大权限。按后端现有岗位范围显示销售工作台及导出入口。
- 同类点已排查及回归：列表、详情、菜单、工具栏、复制、确认和导出角色回归。test_sales_detail_transport_runtime 与 test_operator_entries。隔离撤回本批修复可复现，恢复后复验通过。
- 生效确认：2026-12-15 合成库本地验证，生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-005: 库存与出入库打印漏仓时误用默认仓
- 根因：报表输出使用允许自动带默认仓的解析，模板将全仓 0 转空。
- 修复：页面可预选，输出要求明确仓库。清单打印带已查询仓库，未查先提示。全仓查询保留，单仓打印和导出不扩大范围。
- 同类点已排查及回归：库存打印、预览、出入库统计与清单、导出别名和共享报表工具栏。test_bug_2026_08_12_005_report_export_warehouse_scope 保留显式默认仓原明细断言，补缺仓拒绝。隔离撤回本批修复可复现，恢复后复验通过。
- 关联回归：2026.12.276 全量测试查出脚本预算、入库空表头静态计列和旧跳转、销售导出权限预期冲突。2026.12.277 将打印选仓放回单据工具模块，保留 9 列，普通保存和连续新增分别验证，未授权岗位核验接口拒绝。
- 生效确认：2026-12-15 合成库本地验证，生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-006: 采购退货签收、数量版打印和销售订单税率
- 根因：出库签字栏复用领料措辞，内置数量版保留价格栏，入库 Excel 网页预览未按开关隐藏价格。销售订单内置模板直接展示税率小数。
- 修复：采购退货标明退货经办、仓管和供方签收。内置数量版改用行上工程及备注，保留签字位置。销售内置模板显示百分数，企业自定义文件不覆盖。
- 同类点已排查及回归：核查网页、Excel、预览和导出，销售出库仍按原送货逻辑。test_operator_print 回读真实附件，核对 3×113 和 13%。修正测试路径按平台解析，未放宽模板目录约束。隔离撤回本批修复可复现，恢复后复验通过。
- 生效确认：2026-12-15 合成库本地验证，生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-007: 销售改数量缺交期被拒，数量模式改价说明不符
- 根因：变更接口将缺交期视为参数错误，页面即使不改交期也重发日期。
- 修复：未传交期保留原值，明确传空才清除。隐藏未开放的改价说明，保留并发版本控制和已发数量约束。
- 同类点已排查及回归：test_sales_fulfillment_20261210 验证只改数量、清空日期、部分发货、两人冲突和权限。隔离撤回本批修复可复现，恢复后复验通过。
- 生效确认：2026-12-15 合成库本地验证，生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-008: 期初库存录入与预览金额使用不同精度
- 根因与修复：数量框及合计仍为 1.235，金额却已按 1.24 计算。新录值在确认输入、网格粘贴、整单粘贴与重新渲染时按两位处理，保留历史金额快照和负数校验。说明空白行备注继承。
- 同类点已排查及回归：期初编辑、新建、导出、导入、草稿恢复、金额工具和其他单据汇总。来源销售数量保留原精度。test_opening_stock_material_lookup_runtime 两条精度回归撤回失败、恢复通过。Chrome 录入 1.235 × 12.34，页面与保存均为 1.24、15.30，流水 +1.24，CSV 数量 1.24。
- 生效确认：2026-12-15 隔离 Chrome 与独立前端测试验证。本机应用 pytest 缺少 LPAC 身份，目标 CI 与生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-009: 销售变更页面选新交期后未提交日期
- 根因与修复：BUG-2026-12-15-007 相关。日期控件把输入改成 hidden 后，选日同步改变 defaultValue，导致误判未变更。用独立的初始日期快照比较，未改不传，显式清空传 null。
- 同类点已排查及回归：销售新增、编辑、报价与变更页、日期组件和 defaultValue 消费点。test_sales_amend_delivery_browser_20261215 三个分支，撤回失败、恢复通过。Chrome 单改 12 月 23 日至 28 日从缺字段 409 恢复到提交日期 200，数据库为 28 日。
- 生效确认：2026-12-15 隔离 Chrome 与独立前端测试验证。本机应用 pytest 缺少 LPAC 身份，目标 CI 与生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-010: 关价后期初预览、打印文件及 CSV 仍含价格
- 关联回归：目标 802e4a7 暴露旧夹具未带开关，补充真实脚本八种初始化组合及列表开关正反例，原金额断言保留。
- 根因与修复：期初跳过了单据打印模板的数量版布局和行字段过滤，单据列表和回导 CSV 无条件写入金额或单价。统一过滤预览、打印文件和列表合计，CSV 保留九列位置并清空单价，开启时仍可回导。
- 同类点已排查及回归：检查采购、产品、期初和报表真实预览及下载、移动端与只读查询。两套独立库验证关价 8 列、开价 10 列。撤回后重现 87.65，恢复后数量版无价，CSV 及列表同步复核。编辑页历史行计价及旧接口仍需独立处理。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-011: 财务能打开仅用于新增的物料表单
- 根因与修复：全局只读策略阻止写入，但未拦截专用建档入口。沿用既有拒绝提示和权限检查，保留物料查询。
- 同类点已排查及回归：检查物料工具栏、独立地址与嵌入页面、业务查询及财务授权，覆盖财务拒绝、仓管可用、会话切换。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-012: 单据打印将不同计量单位直接相加
- 关联回归：目标 9f46dcf 暴露空单占位符从 0 变为 0.0，恢复空单整数零，补充精确文本断言和隔离回退验证。
- 根因与修复：打印填充器汇总数量时忽略了明细单位。复用报表的分单位汇总，单一单位保留数值，显式报表合计优先。
- 同类点已排查及回归：查单据、报表默认版式及自定义占位符，使用已批准的快照字段，覆盖四种单位路径、空单位、小数、空单及指定合计。期初隔离打印预览与下载核验。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-013: BOM 明细导出只得到按钮及全部单位选项
- 根因与修复：通用导出读取单元格文字，漏掉输入框。明细按当前行与已选单位生成 CSV，包含单号、产品、版本，计价列跟随开关。
- 同类点已排查及回归：检查共享导出入口、销售、采购、调整及 BOM 列表。真实浏览器导出核对 M001 铜线，独立 Node 回归修改后用量、逗号、空行和价格开关。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-014: 设置概览漏计定时缺货提醒
- 根因与修复：原统计只遍历常规参数，未包含独立渲染的提醒卡片。改为从设置表单中的实际卡片和控件统计，不含维护操作。
- 同类点已排查及回归：核对设置模板、专用卡片、初始化与提交路径。隔离浏览器 12 组 67 项恢复至 13 组 72 项，节点统计独立回退复验。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-015: 调拨换仓误调用盘点计算导致库存刷新报错
- 根因与修复：共享表格允许非盘点单调用盘点汇总，调拨行没有盘点差异控件。限制仅盘点单计算，不改变库存写入。
- 同类点已排查及回归：复审 R2-01。复查物料缓存、调拨、BOM、盘点、出入库、售后和调整。Node 旧版失败、修后 21 项通过，独立副本撤回失败、恢复通过。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-016: 修正出库纸面识别、调整类型和产品入库空行合计
- 根因与修复：复审 R2-02 发现 BUG-2026-12-15-012 引入的单位合计把产品入库补齐的空行计为 0 未设单位，仅跳过无数量占位行，保留真实零和未设单位。A41 调整类别转换为盘盈、盘亏。A19、A35 非销售出库原仅给销售单打印单号、仓库和分单位合计，共享默认 Excel 及其预览补齐，不改变专用签名和金额开关。
- 同类点已排查及回归：复核产品入库、期初、销售出库、采购退货、普通领料、其他出库、调整与自定义字段投影。三个生成器断言修复前失败，修复后通过，.285 独立副本撤回失败，恢复通过。保留产品入库合同号与用户专版，未改动用户模板文件。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-017: 领料单缺关联工单号及出库反提交脚本就绪前可点击
- 根因与修复：A25 历史领料已关联工单但手填字段为空，列表、查询、打印和导出按已有关系补显，保留历史手填值。复审 R2-03 出库详情首次绘制早于脚本，撤销领料及反提交在处理函数加载后启用，权限和确认步骤不变。
- 同类点已排查及回归：检查移动端已有回退、工单下推、退料、单据打印及列表导出，覆盖有来源、手填、空来源与两种按钮。隔离旧版和撤回副本复现，修复后恢复。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-018: 区分已冲回调整草稿，清理弹窗遗留的空选删除提示
- 根因与修复：A40 调整列表按历史流水禁删却只标草稿，列表与详情按已有流水区分已冲回草稿，不改变状态、权限与删除边界。A57 新增弹窗打开时旧的删除提示尚未超时，统一仅关闭两种空选删除提示，保留其他错误。
- 同类点已排查及回归：核对库存调整及盘点、基础资料弹窗和公共操作栏。模板分有无流水测试，Node 实跑弹窗事件及不相关提示保留。原样失败，修复后通过，撤回失败，恢复再通过。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-019: 售后选单已结案状态直接显示英文
- 根因与修复：A58 售后来源接口漏掉已结案和已取消两个销售状态，沿用销售详情中文，保留销售出库草稿和完成口径。
- 同类点已排查及回归：历史样本 XS003 与 XS002、XS001 同屏复现 closed，核对销售订单和销售出库两类、分页查询、现有状态定义及手机消费点。六状态映射在修复前、撤回失败，恢复通过。新增真实接口回归。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-020: 关联工单详情和售后选单回车补验
- 根因与修复：A25 扩查只读领料表仍仅展示原手填字段，改为沿用同一只读显示值，编辑不回填旧单。B-L110-4 售后选单仅有鼠标查询，增加 Enter 查第一页，过滤输入法、长按。
- 同类点已排查及回归：按物料号、销售单号与中文输入复查相关交互，核对只读和编辑分离。模板与 Node 事件回归先失败，恢复通过，撤回失败再恢复。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-021: 已审核请购全部下推后仍出现生成确认
- 根因与修复：A56 已审核页面仅按岗位和状态展示两种生成按钮。明细全部用完后勾选框已禁用，整单仍能弹确认。复用逐行剩余口径，无可下推数量时保留关联单据与完成按钮，收起两种生成入口。
- 同类点已排查及回归：PR003 先后选行下推 4、6，原页面余量零仍能点开确认。检查采购申请详情、列表、整单及勾选入口、岗位和已完成状态，不改变后端幂等。Jinja 回归失败、通过、撤销失败、恢复通过。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-022: 异常计数为零误警示及标签分类未带入唯一业务编码
- 根因与修复：B-L225 异常卡固定风险色，零改中性色，非零保留警示，缺少销售来源与筛选同名。B-L236 两表单仅更新候选不带值，标签分类仅有一个候选且编码空时带入，切换移除自动值，保留人工输入。
- 同类点已排查及回归：检查全部五个异常卡、价格开关、新建及上传，Jinja 零与非零和 Node 表单事件修复前失败，修复后通过，撤销失败、恢复通过。未改变报表计算与模板存储。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-023: 期初明细 JSON 查询没有应用价格开关
- 根因与修复：2026-12-15 使用人明确管理员、仓管可继续维护期初计价，关闭价格时查询、打印、导出隐价。旧明细查询直接序列化价格及金额，改为依据价格开关输出，编辑页独立回填保持原值，不改历史数据。
- 同类点已排查及回归：全仓核查 get_opening_stock、明细旧路径、只读详情、维护页、CSV、打印及移动端序列化。隔离财务查询拒绝，仓管与管理员原查询返回 12.34 和 123.40，关价改为无此两键，保留数量和来源；开启时保留价格。增加实际路由及存量不改回归。
- 生效确认：2026-12-15 隔离验证，应用 pytest 受本机 LPAC 限制，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-15-024: Excel打印模板全体系加固、全员可编、唯一上传收口与销售送货单双内置模板落地
- 根因与修复：Excel打印模板存在多套入口割裂、内置模板缺销售送货单双版式、部分模板与预览穿透价格开关、表单 `name="name"` 缺 `autocomplete="off"` 导致跨页串台、编辑器1366工具栏下拉裁切/静默扩张打印区/拾色器冲爆撤销栈、上传缺 XXE/宏/OLE/危险公式校验、未登录可直链访问模板静态文件等问题。按2026-12-15已确认口径统一收口至 `/print_templates` 唯一上传管理入口，开放任意已登录用户在线新建/上传/编辑/另存为/重命名模板，设为默认/停用/删除限 `admin`/`warehouse` 且内置基准模板禁物理删除可停用（启停状态改用现有 `SystemSetting` 键 `disabled_print_template_ids` 存储，实现零数据库表结构变更，100% 兼容生产 `controlled_server` 只读启动屏障）；新增独立 `sales_out` 送货单 6行短版与 A4整页25行双内置模板并支持出库打印现场切换（无库行时只读兜底默认预选 6 行短版），无单价或关价时单价/金额/合计/大写全留空绝不印0或零元整；全链补齐上传安全校验、模板匿名直链403守卫、价格开关一致化、编辑器体验与老打印路由角色守卫。
- 同类点已排查及回归：核查模板中心、入/出库与标签打印链路、在线网格编辑器、11个遗留 HTML 打印路由及全站8个基础资料 `name="name"` 表单。新增 `tests/test_print_template_delivery_note_and_hardening_20261215.py`（含零 DDL 与无库行送货单兜底回归），并更新 `test_print_template_center.py` 与 `test_print_template_linked_uploads.py` 适配新业务口径；在独立隔离库完成全套打印测试与真机 Chrome `1366×768` 端到端实测，lint 0 违规。
- 生效确认：待确认（版本 2026.12.304，零表结构变更；按 2026-12-16 确认收口：单据新增页 `/add` 隐藏顶栏无意义的「打印」与「打印设置」、其余打印设置入口统一指向 `/print_templates`、销售单「无订单，手工录入」改名为「新增」、公开静态资源跳过无谓会话查库提速），生产需重启 WMS 服务生效。

### BUG-2026-12-15-025: 入库完成与即时分享异常耦合、整单保存丢失自动领料回执及采购超收写锁内 N+1 查询
- 审计编号：技术架构审计 A01 / A02 / A05（卡片 3）。修前：① `complete_in_order` 与 `batch_complete_in_order` 在 `db.session.commit()` 后仍在同一 `try` 内查询微信即时分享配置与启动线程，异常时将已提交成功的单据误返 500 或同时塞入 `skipped`；② 采购入库整单保存（`save_and_complete=True` + `auto_push_requisition=True`）时 `_post_saved_stock` 在完成前暂存基础回执并丢弃完成视图返回的 `auto_requisition_id` / `auto_requisition_no` / `msg`，导致首次保存与同幂等键重试均无法展示自动领料结果；③ `check_purchase_over_receive_for_order` 在写锁内按 `source_purchase_order_item_id` 循环逐行 `SUM` 查询其他入库关联量，存在 N+1 锁内放大。
- 根因与同类排查：全仓排查 `_async_wechat_share_on_complete`、`immediate_on_complete`、`_post_saved_stock`（9 处消费点）与 `check_purchase_over_receive_for_order`（单张、批量、移动端 3 处入口），确认即时分享仅存在于入库单张/批量两处，自动领料回执仅采购入库产生，其他 8 处整单保存保持原响应不变。
- 修复：① `app/routes/in_order.py` 将单张与批量完成后的微信即时分享查询与线程派发移出主提交 `try` 块，失败仅清理只读会话并记 warning 日志，绝不推翻已提交结果或塞入 `skipped`；② `app/services/web_document_idempotency.py` 新增 `merge_staged_document_response`，由 `complete_in_order` 在唯一 `db.session.commit()` 前将 `auto_requisition_id` / `auto_requisition_no` 与对应提示原子写入幂等回执，`_post_saved_stock` 与 `web_document_save_result` 同步合并透传；③ `app/services/in_order_completion.py` 将写锁内逐行 `SUM` 改为单条 `GROUP BY` 批量查询。
- 验证：新增 `tests/test_card3_in_order_feedback_and_perf.py` 与 `tests/test_card3_unit_isolation.py`，本地完成不依赖 `app` 导入的隔离单测、R8 隔离副本红→绿回退验证及四项静态门禁（0 违规）；完整 Flask HTTP 端到端回归交目标提交远端 `WMS CI` 实跑验收。
- 合并复核：与 026、027、029 同源。保留分块聚合与独立分享会话，操作记录和最终回执均在业务提交前写入。保留原回查字段，并区分首次领料结果与当前单据状态。不在完成后补提交。
- 生效确认：待确认（未改 Jinja 模板，未执行生产部署与服务重启）。

### BUG-2026-12-15-026: 入库提交后即时分享异常导致误报失败

- 根因与危害：提交后配置读取和线程启动仍在业务异常路径，单张误报 500，批量同时成功与跳过。
- 修复及同类点：单张、整单、批量核对。操作日志沿用 commit=False 随审计提交，响应和标识提前固定，分享独立会话告警，不自动重发。后台已有异常处理。
- 回归：test_inbound_completion_result_20261215.py 抽取实际事务尾段注入审计、日志、提交、配置与启动异常，旧版两种误报复现，修正及回退复验符合预期。未触发真实分享。
- 独立复验补充：告警处理器与标准错误流同时不可用时，通知诊断也不得覆盖成功结果。已补单张、批量双故障测试。
- 生效确认：待确认。隔离候选，应用级回归与目标 CI 待验，未部署。

### BUG-2026-12-15-027: 入库整单自动领料结果未进入首次响应和回执

- 根因与危害：回执早于自动领料，重试也看不到已完成领料单号。
- 修复及同类点：枚举九处整单调用。入库和销售退货复用完成入口，仅在有自动领料时合入给定字段，同一事务保存。原用户按键回查区分 saved_result 和当前状态，旧回执不补写。
- 回归：事务尾段与实际回执序列化测试通过并回退重现缺号。test_auto_push_requisition.py 补充 10 入 10 出、重试与冲突，待正式隔离执行。
- 独立复验补充：丢包回查页面原未显示首次关联单号，现以纯文本区分首次领料和原单当前状态。离线 Chrome 双宽度覆盖旧回执、草稿、已完成与出库。
- 生效确认：待确认。隔离候选，应用级回归与目标 CI 待验，未部署。

### BUG-2026-12-15-028: 普通模块导入触发启动备份且连接监听遗漏第二个引擎

- 根因与危害：启动备份在导入时无服务租约判断，进程级标志混淆不同引擎，非 SQLite 也注册 PRAGMA。
- 修复及同类点：run_server 和直接启动已有租约，保留原位置，仅持租约进程执行自动备份。服务在 db.init_app 后和显式初始化时按方言和引擎去重注册，不主动建连。既有升级、盘点和原生连接限制保留。
- 回归：test_arch_startup_20261215.py 合成 SQLite 文件、内存库、断线重连、跨引擎、备份开关、防抖、快照完整性与合成值恢复，撤回后三处失败。完整启动及迁移仍待验证。
- 独立复验补充：旧相对路径错误按进程目录取库。复用应用实例路径解析器，已持租约时核对目标一致性，合成相对路径和异库拒绝已测。
- 生效确认：待确认。隔离候选，应用级回归与目标 CI 待验，未部署。

### BUG-2026-12-15-029: 采购超收校验在写锁中逐来源查询

- 根因与危害：原先每来源 SUM 一次，延长多来源办理占锁时间。单张、批量、手机三处调用同一函数。
- 修复：原锁内按 400 来源分块聚合补发与其他单占用，按原输入顺序校验，保留逐行舍入、草稿和排除本单。
- 回归：test_purchase_grouped_limits_20261215.py 合成 SQLite，100 来源查询由 101 降至 2，401 来源 4 条。撤回后 10 来源查询数断言失败。未测实际整单 HTTP 写锁。
- 生效确认：待确认。隔离候选，应用级回归与目标 CI 待验，未部署。

### BUG-2026-12-15-030: 手机领料待办逐张重复查询登录令牌

- 根因与危害：任务列表在每行生成编辑版本前重复解析 Bearer 身份。稳定令牌下 1 张和 103 张待办分别查询令牌表 3 和 105 次。
- 修复及同类点：沿用会话或 Bearer 角色校验与原签名服务。列表在生成摘要前解析一次操作者，逐单签名，不跨请求复用。移除无消费者的循环，保留全仓占用。已核对手机单据详情、扫码、提交及原生端角色检查，保留各自请求的身份校验。
- 回归：test_six_visibility.py 验证末条、角色签名隔离、撤销令牌、旧仓编码和查询数。LPAC 回退后重现 105 对 3。合成 103 单与 104 工单首次请求 SQL 总数从 118 降至 16，无截断。
- 生效确认：待确认。隔离候选已验证，目标 CI、部署和现场待验。

### BUG-2026-12-15-031: Windows 隔离身份无法严格解析离线库和备份文件

- 根因与危害：LPAC 内文件可读但 Windows 盘符解析拒绝访问。离线升级预览失败，合成备份枚举为空，下载、校验、删除和预上线验证随之失败。旧库夹具还在离线维护时保留写句柄。
- 同类点已排查：检查 app、scripts 两处严格解析与脚本、管理页面和备份目录调用方，未发现其他端独立解析该本机路径。正常路径保持严格解析，仅 Windows 测试环境错误 5 时复用系统身份、逐级文件句柄、卷、链接和同文件校验，无法证明仍拒绝。夹具主动释放连接，不改运行锁或升级 DDL。
- 回归：test_schema_upgrade.py、test_schema_index_repair.py、test_audit_backup_catalog.py。旧实现复现严格解析失败。新实现覆盖运行锁、预览、备份、升级、重复执行、恢复、冲突回滚、业务库排除及链接拒绝。模拟旧表补列后两条外键告警保留，无自动重建。
- 生效确认：待确认。仅隔离验证，目标 CI、生产部署与现场均未验。

### BUG-2026-12-15-032: Windows 缺陷验证子进程缺少绑定本进程的隔离证明

- 根因与危害：Windows 的隔离证明绑定 PID 与创建时间。总验证器和其测试各自另起子进程后被守卫拒绝，无法完成预上线检查。
- 同类点已排查：检查验证入口、Stage 6、上层测试和独立脚本。Windows 在受证明的进程内重跑原脚本的导入前检查与完整 main，测试另用独立内存引擎，恢复配置与环境。Linux 保留原子进程。未更改身份校验、冒烟运行器、权限或验证清单。
- 回归：test_verify_wms_bugs_gate.py 验证实际预上线输出与总门禁结果，test_ai_stage6_prelaunch_fail_closed_20261108.py 保留未授权导入拒绝。Windows LPAC 总门禁退出 0，原不具证明的子进程仍被拒绝。
- 生效确认：待确认。仅隔离验证，目标 CI、生产部署与现场均未验。

### BUG-2026-12-15-033: 入库批量输出未校验载荷形状

- 编号对照：原本地提交 183516918 暂用 025，远端已占用该编号，合并后改为 033。
- 根因与危害：数组触发属性异常，导出将字符串拆成多个单号，非法元素可能静默丢弃。
- 修复及同类点：核查入库批量打印、导出、物料查询和旧端参数。两处输出共用 ID 列表校验，保留表单与原数量上限，物料查询保留别名。
- 回归：test_arch_inputs_20261215.py，旧解析对数组抛 AttributeError，新解析 400，回退复现。其他单种选择协议仍需分别验证。
- 生效确认：待确认。隔离候选，应用级回归与目标 CI 待验，未部署。

### BUG-2026-12-15-034: 入库隔离测试替换全局服务模块后未恢复

- 根因与危害：两处直接清理 Python 模块缓存并重新导入，使模拟回执数据库与完成服务污染后续用例。混跑时新增身份断言复现三处错误。
- 修复与同类点：检索服务模块、包属性、动态导入和通用测试，两个服务改用单测私有模块对象。通知检查沿单张和批量的真实调用继续核对提交顺序、异常处理与跳过结果。
- 回归：test_card3_unit_isolation.py 逐例核对缓存和包属性身份，联跑真实入库、自动领料、采购超收、回执及失败回滚测试。
- 生效确认：待确认。仅测试环境，未部署生产。

### BUG-2026-12-15-035: 出入库旧请求回查串到复用主键的新草稿

- 根因与危害：同一账号和请求键的回执仍在，原草稿删除后 SQLite 可复用 ID。旧查询只按 ID 取现单，可能向原经办人返回另一人的单号与状态。
- 同类点已排查：核查入库、出库两处 save-result 与网页丢包回查，共用 web_document_save_result。其他单种和原生回执重放不沿该查询读取现单。保留用户、端点、请求键过滤，另要求原单号与现单号相同。原单无法确认时按无结果处理。不改库存、历史回执和单号生成。
- 回归：test_operator_duplicate_save_20261211.py 以两个独立账号分别新建、删除草稿、复用 ID 再新建。修前两处均返回另一张单据，修后旧键应返回空，新单经办人可正常回查，库存流水不变。相邻核对自动领料回执、重复提交和整单办理。
- 生效确认：待确认，未部署生产。

### BUG-2026-12-15-036: 历史迁移沿用上次调用的数据库路径解析函数

- 根因与危害：拆分旧迁移模块后将首次取得的入口依赖永久写入模块全局变量。同一进程先迁移盘点临时库再切换至库位临时库，后者未补仓库列。两次独立解析实测均调用第一个解析器。
- 修复与同类点：只在当前调用读取已加载入口的路径解析函数与迁移辅助函数，不再二次导入入口或缓存前次绑定。核查启动、离线升级、仓库回填、盘点冻结、库位和期初迁移。未修改 DDL、SQL、迁移开关、租约及历史数据。
- 回归：test_auto_migrate_db_path.py、test_inv_batch_001a_check_freeze_model.py、test_location_inventory_warehouse_migration.py、test_warehouse_upgrade_replay.py 正序 15 项通过，反序三文件 11 项通过。只回退本修复后绑定、盘点、库位三项重新失败。
- 生效确认：待确认。仅在合成数据库验证，未执行生产迁移。

### BUG-2026-12-15-037: 非标准角色可进入期初维护页并在关价时看到单价

- 根因与危害：接入统一价格策略时将大小写和空格归一后的角色作为页面授权。合成历史角色 `Warehouse` 和 ` ADMIN ` 均能打开新建页，详情源码含单价 45.67 和金额 456.7。正常账号维护用精确白名单，未核实生产是否存在此类角色。
- 修复与同类点已排查：期初新建和详情先按当前账号原始角色精确匹配 admin、warehouse，再判断计价策略。核查角色分配、保存、单行查询、财务只读、移动端分仓查询、报表、打印、导出和 60 组策略测试。只有这两个页面把计价策略当作维护权限。保留原有纯策略兼容，不变更价格开关、历史数据或保存权限。
- 回归：test_opening_and_report_price_policy_regression.py 覆盖两种非标准角色的新建、详情与保存。修前 4 项失败，修后相邻 92 项通过，仅撤本次路由修复后同 4 项再次失败。关价下仓管按真实单据版本维护，财务通过分仓接口读取同一行，开价后核对 51.25 和 512.50。
- 生效确认：待确认。仅隔离合成数据验证，未部署。

### BUG-2026-12-15-038: 隔离镜像在慢速连接下载测试依赖时中断

- 根因与危害：隔离 Linux 镜像构建下载 Pillow 时触发 ReadTimeoutError，构建退出 2，业务冒烟尚未启动。同一镜像实测 pip 24.0 默认网络读取等待 15 秒。
- 修复与同类点已排查：仅 ci-test.Dockerfile 中安装测试依赖的 pip 命令增加 120 秒套接字超时。单测、验证、性能与冒烟共用此构建步骤。未改依赖清单、镜像来源、失败退出、容器隔离、测试命令或验收时限。网络持续中断仍会导致失败。
- 回归：test_ci_isolation_runner.py 与 test_ci_docs_mode_workflows.py 基线 111 项，增加网络等待契约后 112 项通过。旧命令及仅回退 Dockerfile 时各有相同的 1 项失败。实际下载、冒烟及目标 CI 单独核对。
- 生效确认：待确认。仅涉及隔离测试镜像构建，不涉及生产服务。

### BUG-2026-12-16-001: 隔离冒烟在软件模拟的 Linux 上重复编译源码，服务就绪超时

- 根因与危害：同一 ff3284f70 的 4 次冒烟均在服务就绪前退出 2，无法执行后续业务断言。独立合成文件库量测中，源码导入耗时 63.894 秒，单独建表耗时 3.517 秒。由相同源码生成带哈希校验的字节码后，另一次导入耗时 42.149 秒。该样本仅反映本地模拟环境。
- 修复与同类点已排查：测试镜像从当前 Git 快照预编译应用，保留源码并使用 checked-hash。导出时继续排除所有 __pycache__，同时排除散落的 pyc、pyo。隔离冒烟只在内核证明通过后复制镜像内生成的缓存。核查共用镜像的单测、冒烟、工作流与脚本入口。没有改变 60 秒就绪时限、所有权检查、数据库限制、业务断言或生产启动流程。
- 回归：Windows 相关基线 122 项，Linux 相关基线 188 项。旧版与仅撤修复时相同 4 项失败，修复后 53 项通过，覆盖同长度同时间戳的源码变更及私有文件排除。实际完整冒烟与目标 CI 按精确提交单独验收。
- 生效确认：待确认。仅涉及隔离测试镜像和启动工具，无生产变更。

### BUG-2026-12-16-002: 合并显式启动流程时防止引擎重绑定漏注册与无租约备份

- 根因与危害：合并候选采用全局注册标记后，同进程改用第二个默认引擎时没有安装连接监听，合成文件数据库日志模式实测为 delete。直接合并两种启动入口还可能在未持有租约时调用备份。此项为合并前发现，未判定生产已受影响。
- 修复与同类点已排查：保留引擎绑定期的文件型 SQLite 条件及显式初始化时的注册，复用同一个处理函数，按具体引擎检查 SQLAlchemy 事件。两处显式服务入口都核对持有租约后才调用备份，备份函数继续核对数据库路径。普通导入不触发备份。核查维护开关、内存库、非 SQLite、旧迁移、连接重建及两处初始化顺序。保留两侧新旧测试，备份测试改从实际显式入口提取调用并验证租约。
- 回归：两侧隔离基线 62 与 111 项通过。合并负例和保留测试仅撤修复时均为相同 3 项失败。修后 142 项通过，包含切换引擎再切回、WAL、超时、外键、备份防抖与完整性。生产需重启 WMS 服务生效。
- 生效确认：待确认。仅合成库验证，未重启生产服务。

### BUG-2026-12-16-003: 设置单测改写全局定义导致逆序运行丢失价格开关

- 根因与危害：设置单测注册的临时键覆盖应用真实设置，同一进程逆序运行时后续检查找不到价格开关。仅测试进程复现。
- 修复与同类点已排查：逐例隔离两份设置注册表，退出时核对原对象与全部内容。检查注册、默认值、类型读取、分组、鉴权、应用重导出及销售设置消费者。未修改运行时价格、权限或读写口径。
- 回归：逆序基线 1 失败，增加检查后另有 4 项退出错误。隔离后逆序 45 项通过，正序含相邻 83 项通过。
- 生效确认：待确认。仅测试修复，随目标提交 CI 核验。

### BUG-2026-12-16-004: 打印告警测试未释放临时 SQLite 文件

- 根因与危害：会话结束后原连接池仍有空闲连接，Windows 删除临时数据库报 WinError 32。七个发送结果场景均受影响。
- 修复与同类点已排查：临时目录移除前释放该用例的引擎，再断言原池无空闲连接。检查并发发送、预检失败、发送结果不明与巡检的临时库生命周期，保留发送与重排队断言。
- 回归：负例 7 个连接池断言均失败，随后的目录清理也报错。恢复后 7 个用例全部通过。暂停外部操作时的巡检差异另行核验。
- 生效确认：待确认。仅测试环境，无真实打印。

### BUG-2026-12-16-005: 采购预占删除用例误用另一应用的凭证模型

- 根因与危害：受保护子进程按解释器搜索路径可能加载另一应用的 SQLAlchemy 模型，导致采购删除路径无法用同一合成库验证。
- 修复与同类点已排查：仅在独立子进程内复用真实 DocumentEvidence 类定义，绑定到被测路由所在内存库。检查采购行、整单、批量删除和凭证导入点，保留原有数量、状态、库位和异常断言。另验证整单与批量删除成功时移除凭证，失败时保留。
- 回归：原路径出现 SQLAlchemy 未注册到当前应用错误。修后受保护子进程 110 个用例通过，外层计入 83 项中的一项。
- 生效确认：待确认。仅测试环境，未操作真实凭证或历史单据。

### BUG-2026-12-16-006: 库存分类筛选已移至共享服务，报表回归仍检查旧路由

- 根因与危害：库存查询与打印共用 stock_query_filters 后，旧断言仍在路由文件查找未分类的解析表达式。WMS CI 49691473314 的单测分片 4 报错，无法证明当前版本通过全站检查。
- 修复与同类点已排查：核对库存列表、报表分类树、打印预览、Excel、移动预警和使用路由路径或 raw_category 的其他测试。保留原分类条件和路由分类过滤断言，按实际职责分别检查。增加七种分类输入和父分类、未分类在列表与打印取数中的正反例。未修改应用、仓库权限、计价和数据。
- 回归：隔离基线 1 失败、124 通过，另有 2 个 Linux 集成用例。专项修复后 8 通过，保留新增检查仅撤销源码定位修复，复现同一分类断言失败。Linux 集成和全站结果按纠正提交另验。
- 生效确认：待确认。只修改测试及台账，不涉及生产部署。

### BUG-2026-12-16-007: 全系统单据打印入口统一、打印框模板记忆及侧边栏/详情页瘦身

- 根因与危害：全系统打印入口长期分散割裂：① 14 类业务单据中生产工单（`work_order`）未接入统一 Excel 打印框架（仍直连旧 HTML 页）且 BOM 列表缺少行级打印入口；② `out_order_detail.html` 非领料单分支（含销售出库单）在主操作栏同时外露「打印」「发送到打印工作站」「AI异常分析」，操作员易混淆；③ 侧边栏一级菜单并列堆放「打印工作台路由」「打印告警」「Excel打印模板中心」，且 admin 与非 admin 叫法不统一；④ 统一打印框未自动记忆上次选用的打印样式，每次打印均需重新选择。
- 修复与同类点已排查：严格保持零 DDL（不改动任何数据库物理表结构与索引）。① `app/doc_print_excel.py`、`app/routes/doc_print_excel.py`、`app/routes/document_print.py` 正式注册 `work_order`（单号属性补 `work_order_no`、用料集合取 `materials`、状态中文映射、遗留 HTML 路由统一 RBAC），并在 `work_order_detail.html` 与 `bom.html` 统一接入 `document_print_menu(...)` 宏；② `app/templates/document_print_options.html` 基于 `memory_key`（销售出库独立为 `sales_out`）在 `localStorage` 自动记忆并恢复上次选用的打印样式，文案与按钮精简化；③ `app/templates/out_order_detail.html` 将非领料单分支的「发送到打印工作站」「AI异常分析」收纳进「更多」下拉菜单（保留 `sendToPrintStation` 与既有 DOM 契约）；④ `app/templates/base.html` 侧边栏移除冗余一级菜单 `/print_routing` 和 `/print_alerts`，全角色统一唯一入口「打印模板中心」（保留悬浮 `.print-alert-bell` 铃铛）；`app/templates/print_template_center.html` 标题统一「打印模板中心」，右上角新增「高级设备工具」折叠下拉收纳 `/print_routing` 与 `/print_alerts`（仅 `admin`/`warehouse` 可见），补充「销售送货单」一键筛选与「显示已停用」开关。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.309`。
- 回归：更新 `tests/test_production_audit_batch_b_20261210.py` 与 `tests/test_print_template_delivery_note_and_hardening_20261215.py::test_unified_print_system_work_order_bom_and_sidebar_slimming`（覆盖 `work_order` 三路由 HTTP、BOM 宏、打印框记忆、出库详情折叠、侧边栏瘦身与模板中心契约），同步通过 `test_document_print_flow.py`、`test_document_sidebar_navigation.py`、`test_bug_2026_08_27_001_detail_actionbar_dedupe.py`、`test_bug_2026_10_05_002_embedded_duplicate_fab.py`、`test_print_center_approval_transport_runtime.py`、`test_arch_rendered_scripts_20261215.py`、`lint_wms_rules.py` 与 `lint_no_raw_post_fetch.py` 零违规。
- 生效确认：目标 SHA `8f8884214e44404e6ad8cfae6298182d27b035e3` 已通过三项远端 CI 全绿验收（`WMS CI` #2883、`WMS AI Verification` #3177、`Android APK Build` #1027）并封存上线生产运行。

### BUG-2026-12-16-008: 建立全系统单据打印唯一注册表、通用泛型路由与入出库模板中心打通

- 根因与危害：① 全系统单据打印元信息（模型、前缀、单号字段、明细属性、权限角色、内置版式）散落在 `doc_print_excel.py`、`routes/doc_print_excel.py`、`routes/document_print.py` 与前端宏共 4+ 处重复硬编码，每新增一种单据均须修改多处并另建打印接口；② 普通入库单与非销售出库单在 `/print_options` 与 `print_*_order_excel` 中仅读取旧表 `InOrderPrintTemplate`/`OutOrderPrintTemplate`，导致在统一「打印模板中心」（`ExcelPrintTemplate`）新建或上传的入/出库模板不生效；③ 销售报价单未接入统一打印（仍走裸 `window.print()`），销售出库详情页外露孤立「送货单（隐藏箱号）」HTML 按钮，且 6 张单据列表页缺少行级统一打印图标。
- 修复与同类点已排查：严格保持零 DDL（不删改旧模板表结构，向后兼容所有历史模板与老路由）。① 新建唯一配置注册表 `app/services/print_registry.py`（集中声明全部 18 类单据/子模板与 8 个公开辅助函数），`doc_print_excel.py`、`routes/doc_print_excel.py`、`routes/document_print.py` 全部由该唯一注册表自动派生；② `app/routes/document_print.py` 新增全系统通用泛型打印路由 `/print/doc/<doc_code>/<int:id>/{options,preview,excel}` 并注入 `print_doc_options_url` 模板辅助，未来新增单据只需在 `print_registry.py` 追加 1 段声明并在页面放置 `document_print_menu`，无需新增任何打印路由；③ 彻底打通普通入库单（`in_order`）与出库单（`out_order`）优先合并读取统一模板中心 `ExcelPrintTemplate`（`center:<id>` + 默认模板生效），同时保留对历史旧表模板的只读兼容；④ 将销售报价单（`sales_quote`）纳入统一打印，把销售出库「显示箱体编号」勾选收进统一打印框并移除详情页孤立 HTML 按钮，并为 `sales_order.html`、`purchase_order.html`、`purchase_request.html`、`requisition.html`、`work_order_list.html`、`sales_quote_list.html` 补齐行级统一打印按钮。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.313`。
- 回归：新增 `tests/test_unified_print_registry_20261216.py`（A9 全 8 个注册表函数单测 + 泛型路由 200/404/403 + 销售报价单打印 + 入/出库统一模板中心打通 + 6 列表页与箱号选项契约），同步回归 `test_document_print_flow.py`、`test_print_template_delivery_note_and_hardening_20261215.py`、`test_operator_print.py`、`test_print_template_excel_only.py`、`test_document_sidebar_navigation.py`、`test_f4_4_ledger_split.py`、`lint_wms_rules.py` 与 `lint_no_raw_post_fetch.py`。
- 生效确认：目标 SHA `0184a499e54236fcd0822641cbfa1a365c2fc1f0` 已通过三项远端 CI 全绿验收（`WMS CI` #2890、`WMS AI Verification` #3184、`Android APK Build` #1027）并封存上线生产运行。

### BUG-2026-12-16-009: 销售单与出入库新增页加载缓慢——请求级配置批量预载、按需库存聚合与草稿批量查询

- 根因与危害：生产慢请求日志显示 `/sales/outbound_selection`、`/out_order/add`、`/in_order/add` 加载可达 0.8s–3.8s，存在 3 处低效查询：① `core/settings.py::get_system_setting` 在单次请求内按 key 逐条查表，每次打开页面触发十余次独立 `system_setting` SQL；② `out_order_add_page` 与 `in_order_add_page` 调用无物料过滤的 `get_warehouse_stock_quantities(stock_warehouse)` 扫描整仓全部历史流水，且 `out_order_add_page` 在销售出库/领料场景仍全量拉取无用的供应商或客户表；③ `sales_selection_availability` 在循环内逐单调用 `find_pending_sales_outbound_by_source_line` 触发 N+1 双层 EXISTS 子查询，且 `sales_dispatch_snapshot` 无条件扫描整仓全部物料流水与需求。
- 修复与同类点已排查：严格保持零 DDL、多仓库隔离口径及既有计算结果 100% 等价。① `app/core/settings.py::get_system_setting` 在真实 SQLAlchemy 请求上下文首次读取时 1 次预载全表至 `flask.g._system_setting_cache`（兼容假查询对象单测，零跨请求脏读，写后读同步更新）；② `app/services/document_detail.py` 新增 `find_pending_sales_outbounds_for_orders(orders)` 批量查询待处理销售出库草稿（覆盖表头、历史 `purpose` 与行级来源），`app/services/sales_fulfillment.py::sales_dispatch_snapshot` 新增可选 `material_ids` 过滤并改走 `get_warehouse_stock_quantities_for_materials`，`app/routes/sales_fulfillment.py::sales_selection_availability` 改用批量草稿查询 + 按仓物料集合切片 + 惰性加载 `committed`；③ `app/routes/out_order.py::out_order_add_page` 与 `app/routes/in_order.py::in_order_add_page` 均改用 `get_warehouse_stock_quantities_for_materials(stock_warehouse, [m.id for m in materials])`，且 `out_order_add_page` 按业务类型按需加载往来档案。改动涉及后端，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.315`。
- 回归：新增 `tests/test_sales_entry_perf_20261216.py`（A9 单测 + 请求级配置 1 次 SQL 断言 + 选单快照与全量等价性 + 新增页按需查询端到端），同步回归 `test_core_settings_and_auth.py`、`test_sales_shipments.py`、`test_sales_entry_component_20261211.py`、`test_card9a_batch1_services_decoupling.py`、`test_f4_4_ledger_split.py`、`lint_wms_rules.py` 与 `lint_no_raw_post_fetch.py`。
- 生效确认：目标 SHA `94c1e9c5b80af90705562982bb637394f59f1a82`（`v2026.12.317`）已通过三项远端 CI 全绿验收（`WMS CI` #2894、`WMS AI Verification` #3188、`Android APK Build` #1027）并封存上线生产运行（`C:\wms_releases\20261216_wms_94c1e9c5`）。
- 收口补充（`v2026.12.316`–`v2026.12.317`）：修复 `WMS CI #2892`/`#2893` 暴露的收口问题——① `app/core/settings.py` 将请求级配置批量缓存改为绑定到当前 `flask.request._get_current_object()`（同时引用同步至 `g._system_setting_cache` 兼容旧单测），彻底消除外层 `app_context` 嵌套多请求复用 `flask.g` 导致的跨请求脏读，并校准 `test_bug_2026_08_23_002_push_chain_settings_cache.py` 查表次数的 `1~2` 区间断言；② `app/services/sales_fulfillment.py::sales_dispatch_snapshot` 在走 `get_warehouse_stock_quantities_for_materials` 前校验 `app.get_warehouse_stock_quantities` 未被沙箱单测 monkeypatch 替换；③ `tests/test_unified_print_registry_20261216.py` 与 `tests/test_sales_entry_perf_20261216.py` 主数据改为先查后建防 xdist 同 worker 唯一约束碰撞，并新增外层 `app_context` 跨请求设置隔离回归断言；④ 补齐 `tests/test_purchase_inbound_batch1_20261127.py::test_p0_5_p0_6_negative_price_and_invalid_supplier_contract_rejected` 遗漏的 `w.db.session.commit()`（避免首个 400 校验 `rollback` 冲掉未提交的价格开关）。
- 2026-12-17 测试隔离复验。WMS CI 50007459330 的单测分组 3 读到上个用例开启的批次设置。先跑批次入库再跑销售性能用例可复现 1 项失败。为请求级预载测试单独创建内存库并在结束后恢复原引擎，保留全部 28 条断言，包括单次 SQL、写后读和跨请求隔离。同类点已排查，批次及库存预警的缺省值断言集中在该用例。生效确认以隔离环境同顺序 50 项通过为据，远端以纠正提交 CI 为准。未改生产配置或业务逻辑。

### BUG-2026-12-16-010: 清零全系统打印体系最后 3 处遗留项（采购申请动态制单人、老模板页收口重定向、标签仓库级库存）

- 根因与危害：① `app/doc_print_excel.py::generate_purchase_request_template` 出厂内置模板仍在 `A21` 写死个人姓名 `制表：余国珍`；② 手工访问老地址 `/in_order_print_template` 与 `/out_order_print_template`（含 `/out_order/print_template`）仍直接打开旧上传管理页，未强制收口至唯一「打印模板中心」；③ `app/routes/label.py`（3 处）与 `app/routes/in_order.py::print_in_order_labels`（R6 同类消费点）填充标签 `{stock}` 占位符时裸读 `Material.stock` 总账，未遵循 R2/A11 多仓库流水口径。
- 修复与同类点已排查：严格保持零 DDL 及历史旧模板下载/编辑/打印 100% 兼容。① `app/doc_print_excel.py` 将采购申请内置模板 `A21` 改为动态占位符 `制表：{order.operator.username}`，并在 `_BUILTIN_LAYOUT_VERSIONS` 登记 `'purchase_request': 'dynamic_operator_v2'` 自动淘汰磁盘旧出厂缓存；② `app/routes/in_order.py::in_order_print_template_list` 与 `app/routes/out_order.py::out_order_print_template_list` 默认 `302` 重定向至 `/print_templates?target_type=document&target_code=in_order|out_order`（透传 `embedded=1`，仅显式 `?legacy=1` 保留历史模板只读兼容查看），历史下载/网格编辑/JSON 路由保持可用；③ `app/services/material_label.py` 新增公共服务 `resolve_label_material_stocks(materials, warehouse=None, warehouse_by_material=None)`（显式传仓严格单仓隔离、入库明细标签按来源入库单仓库聚合、跨仓无参按 `StockTransaction` 汇总全仓流水之和），同步改造 `app/routes/label.py` 全部 3 处路由及 `app/routes/in_order.py::print_in_order_labels` 清零裸 `m.stock`。版本号递增至 `2026.12.319`。
- 回归：同步更新 `tests/test_purchase_request_excel_center.py`、`tests/test_print_template_pages.py`、`tests/test_purchase_detail_and_reports_audit_fixes_20261127.py`，并在 `tests/test_unified_print_registry_20261216.py` 新增 `test_resolve_label_material_stocks`（A9 单测 + 多仓隔离/不读脏总账 + 入库单标签 + 老入口 302 重定向端到端）；通过语法校验、`lint_wms_rules.py --staged`、`--full-a11`、`lint_no_raw_post_fetch.py`、`check_guidance.py` 与三项远端 CI 验收。
- 生效确认：目标 SHA `1df6a2a166de2b4c2a0796bc83485ecdff9b0c2e`（`v2026.12.320`）已通过三项远端 CI 全绿验收并封存上线生产运行（`C:\wms_releases\20261216_wms_1df6a2a1`）。

### BUG-2026-12-16-011: U01 物料合并可使普通 BOM 自引、成环或产生重复版本

- 根因与影响：合并会同时改写成品编码和子件引用，原校验只排查工程 BOM 冲突。两个物料存在上下级关系时，合并会让配方回指自身。同版本的两套配方也可能变成同一个产品版本。
- 修复及同类点已排查：在 `_material_merge_check_pair` 复用 `check_material_merge_bom`，覆盖两种预览、写锁内复核和直接合并。按普通 BOM 编辑口径检查所有状态的同版本及直接自引，双向遍历启用和历史空状态的跨级关系。保持工程 BOM、人工确认、库存及别名规则不变，不改存量配方。
- 回归：`tests/test_material_merge_bom_guard.py` 覆盖双向直连、停用自引、跨级、同版本、预览后新增路径、直接合并和合法异版本共用子件。拒绝时比对档案、配方、别名、流水和库位账快照。隔离 Chrome 双向预览均提示循环并禁用确认。
- 生效确认：待确认。仅用合成数据验收，未部署生产。

### BUG-2026-12-16-012: U02 关闭价格后委外收货详情仍返回单位加工费和金额

- 根因与影响：两个详情地址共用的 HTML 片段直接输出费用，关价后查询与打印、导出口径不一致。
- 修复及同类点已排查：`subcontract_receive_detail_fragment` 按 `PricePurpose.DOCUMENT_QUERY` 在服务端裁剪表头及明细。空表随开关显示五列或七列。核对列表弹窗、报表详情链接、打印和导出，保留录入与历史计价。
- 回归：`tests/test_subcontract_receive_price_visibility.py` 检查管理员和仓管两种角色、两个地址、空单、开关往返及管理端打印和 Excel。实收 3 件，单价 12.34，金额 37.02。关价隐藏费用，重开恢复原值。隔离 Chrome 实测关价弹窗仅五列。
- 生效确认：待确认。未部署生产。

### BUG-2026-12-16-013: U03 MRP 清空后仍提交筛选隐藏的销售订单或工单

- 根因与影响：全选和清空都跳过隐藏行，提交却读取全部勾选项，导致试算来源错误。
- 修复及同类点已排查：销售订单和生产工单共用 `selectAllBoxes`。全选仅选筛选结果，清空取消当前来源的全部选择。同步展示所选单号和隐藏数量。未改混合算料、手工需求及计算引擎。
- 回归：`tests/test_mrp_selection.py` 执行模板实际脚本，覆盖切换搜索、空选拒绝、无匹配行和最终载荷。隔离 Chrome 两模式均勾选第 1 张、筛选第 2 张后清空，零请求。重新全选后两次试算的请求与数据库来源均只有第 2 张。
- 生效确认：待确认。生产需重启 WMS 服务生效，本次未部署。

### BUG-2026-12-16-014: 全系统工具栏与页面布局统一改造（第 1 批）——建立统一骨架底座并收口 8 个高频单据页叠层工具栏

- 根因与危害：系统长期存在 4 套 JS 运行时硬插工具栏（`app.js::insertGlobalActionBar`、`excel-import-export.js`、`table-enhancements.js`、`requisition-bom.js`）与 8 种页面手写工具栏并存，导致销售订单、生产工单、售后出库、委外加工、采购申请、采购订单详情及新增编辑页出现 4–6 层工具栏叠罗汉、单页顶部堆放 15–21 个多色按钮且无主次分级。
- 修复与同类点已排查：严格保持零 DDL、零改动 `base.html`（不触碰内联脚本 CSP Hash）与零破坏既有 `app.js` 去重测试契约，并保留所有既有按钮的 `onclick`/`id`/`data-document-action`/权限条件。① 新建全站统一布局与按钮分级样式 [app/static/css/page-chrome.css](file:///C:/wms_sync_push/app/static/css/page-chrome.css)（经 `_button_theme.html` 全局加载）及复用宏 [app/templates/_page_chrome.html](file:///C:/wms_sync_push/app/templates/_page_chrome.html)（`wms_more_dropdown`、`wms_row_more_dropdown`）；② `app/static/js/excel-import-export.js` 在 `wms-unified-detail-chrome` 模式下停止向明细表上方硬插第二套 `.btn-order` 按钮组并暴露 `window.wmsExcelImportExport` 供顶栏「更多 ▾」调用；③ 改造首批 8 个高频单据页（`sales_order_detail.html`、`sales_order_add.html`、`sales_order_edit.html`、`work_order_detail.html`、`after_sale_out_detail.html`、`subcontract_detail.html`、`purchase_request_detail.html`、`purchase_order_detail.html`）统一启用 `wms-no-global-actionbar wms-unified-page`，收口为单层顶栏（唯一蓝色主推进按钮 + 打印 + 更多 ▾ + 返回列表）。改动涉及模板与静态资源，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.324`。
- 回归：新增 `tests/test_unified_page_chrome_batch1_20261216.py`，同步回归 `test_sales_detail_transport_runtime.py`、`test_purchase_order_detail_transport_runtime.py`、`test_card9c_batch2_template_scripts.py`、`test_card9c_batch3_template_scripts.py`、`test_f4_4_ledger_split.py`、`lint_wms_rules.py` 与 `lint_no_raw_post_fetch.py`。
- 生效确认：目标 SHA `1a34d63addb5365a0b7ddad753b978b25dd04261`（`v2026.12.325`）三项远端 CI 全绿已验收（`WMS CI` #2903、`WMS AI Verification` #3197、`Android APK Build` #1028），生产封存部署随本系列收尾统一上线。

### BUG-2026-12-16-015: 全系统工具栏与页面布局统一改造（第 2 批）——收口出入库详情、4 个核心单据/BOM 列表与 7 个基础资料/用户页工具栏及行操作列

- 根因与危害：① `in_order_detail.html` 与 `out_order_detail.html` 叠加系统硬插全局条、详情工具条与手写按钮行，导致单页出现多层按钮叠罗汉；② `sales_order.html`、`purchase_order.html`、`purchase_request.html`、`bom.html`、`user.html` 表格操作列并排堆放 4–9 个按钮，在 1366×768 屏严重裁切折行；③ 仓库、部门、计量单位、员工、客户、供应商 6 个基础资料页顶栏并排摆放「批量导入向导」「导入」「导出」「下载模板」且视觉权重打架。
- 修复与同类点已排查：严格保持零 DDL、零改动 `base.html`、零新增 `!important`（全站保持 ≤ 360 门禁）并完整保留全部原有 `onclick`/`id`/`href`/`data-*`/`aria-label`/权限条件与既有 `body_class` 标记。① `in_order_detail.html`、`out_order_detail.html` 启用 `wms-no-global-actionbar wms-unified-page wms-unified-detail-chrome`，收口为单层 `.wms-action-bar` + `wms_more_dropdown`（含导出/导入明细/下载模板/栏目设置）；② `sales_order.html`、`purchase_order.html`、`purchase_request.html`、`bom.html`、`user.html` 统一顶栏主次分级并将行操作列收口为 `.wms-row-actions` + `wms_row_more_dropdown`（移除 BOM 操作列 `min-width: 248px`）；③ `warehouse.html`、`department.html`、`unit.html`、`employee.html`、`customer.html`、`supplier.html` 统一 `.wms-action-bar`（主色「新增」+「导出」+「更多 ▾」收纳导入 Excel / 批量导入向导 / 下载模板 / 批量删除）及 `.wms-row-actions`。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.327`。
- 回归：新增 `tests/test_unified_page_chrome_batch2_20261216.py`，同步回归 `test_unified_page_chrome_batch1_20261216.py`、`test_in_detail_transport_runtime.py`、`test_in_out_list_transport_runtime.py`、`test_bug_2026_08_27_001_detail_actionbar_dedupe.py`、`test_bom_list_actions.py`、`test_frontend_polish_20261208.py`、`test_frontend_audit_batch3_20261209.py`、`test_frontend_audit_batch4_20261209.py`、`test_frontend_word_button_fix_20261209.py`、`test_fix56_desktop.py`、`test_f4_4_ledger_split.py`、`lint_wms_rules.py` 与 `lint_no_raw_post_fetch.py`。
- 生效确认：待确认（目标 SHA `95826204986ffe588a2e8c1b8bb2ffa48c9df169` 推送验收中，随本系列收尾统一上线）。

### BUG-2026-12-16-016: 全系统工具栏与页面布局统一改造（第 3 批）——收口生产/委外/库存作业列表、打印模板中心及分类/合同档案顶栏与行操作列

- 根因与危害：① `requisition.html`、`subcontract_issue.html`、`subcontract_receive.html` 依赖外部全局栏并在 `embedded=1` 隐藏新增按钮，且工单领料顶栏并列两个蓝色实心按钮；② `adjustment.html`、`transfer.html`、`check.html`、`sales_outbound_list.html` 将危险「删除已选」排在最左而把主色「新增」挤在最右；③ `requisition.html`、`subcontract.html`、`print_template_center.html` 等表格行操作列平铺 4–7 个按钮在 1366 屏折行拥挤；④ `opening_stock_list.html` 缺统一页标题栏且高危「删除全部」裸露外侧。
- 修复与同类点已排查：严格保持零 DDL、零改动 `base.html`、零新增 `!important`、完整保留全部原有 `onclick`/`id`/`href`/`data-*`/`aria-label`/权限条件与 `body_class` 标记。全部 15 个模板（`work_order_list.html`、`requisition.html`、`subcontract.html`、`subcontract_issue.html`、`subcontract_receive.html`、`adjustment.html`、`transfer.html`、`check.html`、`after_sale_out.html`、`sales_outbound_list.html`、`opening_stock_list.html`、`sales_quote_list.html`、`print_template_center.html`、`category.html`、`contract.html`）统一启用 `wms-no-global-actionbar wms-unified-page`、规范 `.wms-action-bar` 主次顺序（主色新增居左 + 导出/高频次动作 + 统一 `wms_more_dropdown` 收纳导入/下载模板/批量与高危删除）并将超宽行操作列收口为 `.wms-row-actions` + `wms_row_more_dropdown`。改动涉及模板，**生产需重启 WMS 服务生效**。版本号递增至 `2026.12.328`。
- 回归：新增 `tests/test_unified_page_chrome_batch3_20261216.py`，同步回归前两批及全套关联离线测试、`lint_wms_rules.py`、`lint_no_raw_post_fetch.py` 与 `check_guidance.py`。
- 生效确认：待确认（推送并完成三项远端 CI 全绿及生产独立封存部署后更新）。

### BUG-2026-12-16-017: U05 标签预览和下载丢失所选仓库

- 根因与危害：BUG-2026-12-16-010 补齐首屏后，异步 Excel 请求仍漏传仓库，副仓零库存可能印出全仓量。
- 修复与同类点已排查：首屏、标签预览与下载复用原库存服务，校验仓库或重查入库来源行。检查单据详情、条码、签名与物料列表，匿名禁止另选范围，历史未知来源不展示汇总量。生产需重启 WMS 服务生效。
- 回归：test_label_excel_direct_preview、test_batch_label_template_loading_runtime、test_bug_2026_08_24_002_ptoken_resource_binding。四仓 2/0 和 2/5、失效参数、签名及实际 Excel 单元格。撤回修复后反例失败。
- 生效确认：待确认，2026-12-16 仅隔离验证，待目标 CI 和另行授权部署后现场核验。

### BUG-2026-12-16-018: U04 指定算料超过千张后找不到早期订单

- 根因与危害：销售订单和工单各仅取前 1000 条并在页面搜索，后续有效来源丢失。
- 修复与同类点已排查：按交期和 ID 稳定分页，整集搜索，勾选跨页去重，换仓和清空重置并拒绝旧响应覆盖。复查提交端、全量算料与历史分页，保留原权限及提交复核。生产需重启 WMS 服务生效。
- 回归：test_mrp_candidate_pages 验证 999、1000 和 1001 张的末页、状态及跨仓筛选，test_mrp_selection 保留 U03。隔离浏览器核对两类提交与运算来源，回退后分页用例失败。首推 CI 分片 3 检出 test_fix56_production 仍只检查外层模板，修订为核对原页面两处包含关系和真实候选行，断言草稿显示中文；本地 11 项复测通过。
- 生效确认：待确认，2026-12-16 仅隔离验证，待目标 CI 和另行授权部署后现场核验。

### BUG-2026-12-16-019: U06 本地镜像文件不可读导致 Android 下载引导页报错

- 根因与危害：版本指针文件存在性检查位于异常保护之外，且错误版本字段被当成可展示信息。
- 修复与同类点已排查：将文件探测和读取统一纳入文件系统及格式异常处理，按同步脚本稳定标签格式做校验。镜像缺失不显示版本提示，保留安装引导；复核下载、同步与渠道校验，不改 APK 和权限。
- 回归：test_mobile_mirror_read_errors 十种情形通过，含重复拒绝、读取恢复、元数据缺失及中途消失。隔离回退后 3 项失败。Android 真机安装待验。
- 生效确认：待确认，2026-12-16 仅隔离验证，待目标 CI 和另行授权部署后现场核验。

### BUG-2026-12-16-020: AI-R15 管理查询参数未经结构校验

- 根因与危害：质量看板接口接受数组和非法比较参数，可能导致内部错误或按非预期范围查询。
- 修复与同类点已排查：将原 AI-R15、AI-R15-F01、AI-R17 六项管理查询注册移至 routes/ai_quality.py，使用三个 Pydantic 模型。保留页面、既有装饰器、URL、端点及查询实现，检查看板、验收台、指标定义和验证脚本。任务 AI-R15-FIX-20261216-001。
- 回归：test_ai_quality_routes 中六项正常请求、权限、CSRF 和旧默认值对照，八项非法输入旧实现失败。
- 生效确认：待确认，2026-12-16 仅隔离验证，待目标 CI 和另行授权部署后现场核验。

### BUG-2026-12-16-021: ARCH-014 标签、报表和委外列表的内联脚本无法解析

- 根因与危害：脚本直接内插 Jinja，非 GET 请求静态检查在渲染前无法识别。
- 修复与同类点已排查：将三处页面动态值放入独立 JSON，保留原业务脚本及调用顺序。同查模板配置、标签与报表 Node 夹具、Excel 打印、二维码及委外动作。生产需重启 WMS 服务生效。
- 回归：test_arch_rendered_scripts_20261215 双状态、特殊字符、丢失配置与字段变更反例。保留 9 页面 11 块，迁移原库存、价格、份数及响应断言至真实配置。
- 生效确认：待确认，2026-12-16 仅隔离验证，待目标 CI 和另行授权部署后现场核验。

### BUG-2026-12-16-022: ARCH-014 单据表格、期初与出库新增的动态脚本无法完整检查

- 根因与危害：动态数据与可执行代码混写使原始脚本检查无法解析，旧测试只查文本可能漏掉单据作用域和页面初始化异常。
- 修复与同类点已排查：使用安全 JSON 数据块和显式解析，保留期初维护和只读权限、草稿作用域、仓库与库位切换及出库编辑明细。复查相邻标签、表单和详情脚本。生产需重启 WMS 服务生效。
- 回归：Jinja 两态、Node 配置变异、领料仓库及库位、期初新建编辑、出库续开空明细与单据传输。隔离复测 green3r3 195 通过、22 子测试通过。
- 生效确认：待确认，2026-12-16 仅隔离验证，待目标 CI 和另行授权部署后现场核验。

### BUG-2026-12-16-023: ARCH-014 入出库与委外详情配置分离，修复委外只读页面空元素异常

- 根因与危害：入出库详情各两个动态脚本和委外详情一个脚本无法可靠解析。只读及财务访问委外详情时收货控件未渲染，初始化仍无条件绑定 input，浏览器抛出 TypeError。
- 修复与同类点已排查：5 个脚本读取安全 JSON；收货框仅在存在时绑定。检查委外列表、发料与产品选择器，以及入出库编辑权限和价格分支。生产需重启 WMS 服务生效。
- 回归：委外缺控件 Node 反例在隔离副本修后通过、撤回可复现、恢复再通过。实测仓管、管理员、财务及只读的开价页面，复核关价分支。green3g 306 通过、22 子测试通过；未使用正式数据。
- 生效确认：待确认，2026-12-16 仅隔离验证，待目标 CI 和另行授权部署后现场核验。
- 2026-12-16 对 BUG-2026-12-16-021 至 023 追加回归。39edd9ca2 的 8 个 CI 分片暴露了未随模板调整的旧测试。按移除的表达式和脚本读取方式查同类，修正 e3acc594a 仍失败的 18 个测试文件及其夹具，保留仓库、权限、单价、重复点击和业务导航断言。回退到原测试分别复现入库可编辑条件、物料搜索缺少页面配置等失败。21 个相关测试模块隔离合跑 328 通过、11 项仅 Linux 等环境执行，目标 CI 待确认。此次只改测试和台账。

### BUG-2026-12-17-001: 关闭价格后 AI 问答、分析卡片及销售草稿检查仍返回金额

- 根因与危害：报表已关价，文本问答和工具却直接返回估值，销售检查的单据和嵌套证据含金额副本，使用人仍可看到价格。
- 修复与同类点已排查：AI-C01-FIX-PRICE-20261216-001 复用价格策略，在 JSON、流式回复、分类与采购分析、销售异常、建议生成、草稿证据和 v2 工具输出边界隐价。排查网页、移动调用、报表、导出及打印的同类展示。保留分仓数量、开价精度、原始校验输入、业务记账和人工确认。未修改期初维护规则。
- 回归：隔离副本恢复旧实现后 15 项失败，含分仓 140、1000 与合计 1140 的普通及流式问答、销售证据和工具原始响应。两个新增函数不存在的失败单列。开关切换、Decimal 精度、空值、原始副本和相邻业务用例见 test_ai_stock_value_visibility.py、test_ai_sales_reconciliation_amounts_20261108.py 等。
- 生效确认：待确认，2026-12-17 仅合成数据隔离验证，待目标 CI 和另行授权部署。
- 2026-12-17 独立复验追加。开价查库存估值，关价后重新打开会话或同键重放，两个会话接口和普通及流式重放仍可见旧金额。仅在返回时隐藏含计价的旧助手回复，含计价回执按已有权限变化协议拒绝重放。保留原对话、输入、数量回复与回执，重新开价可核对原文。静态文本识别覆盖现有格式，无法证明任意自由文本均可识别。原 WMS CI 49842273807 的环比测试在默认关价时要求显示金额，pre6dashboard 同样失败，保留原值断言并增加关价验证。撤回修复时 6 个历史与重放反例失败。生效确认待部署。

- 2026-12-17 第二轮复核追加。滞销库存估值和供应商履约表的数值不含币符号，表头与数值分行。按实际 Markdown 列头和采购价提示识别旧回复，同时复核原始 JSON 与跨块事件流。back6hist 旧实现 3 项失败，修后恢复通过。未改写对话或原始回执。

- 2026-12-17 配套架构纠正。AI 验证 49847219664 与 WMS CI 49847219845 检出会话路由直接依赖主应用的价格判断。会话、工具、重放和查询统一使用现有 ai.legacy 适配，保留原策略。back6bridge 两个原门禁失败及一个新函数缺失，green6bridge 开关往返、真实历史、重放及相邻验证 165 项通过。生效确认待部署。

### BUG-2026-12-17-002: 出库已提交后诊断日志异常导致返回失败

- 根因与危害：独立完成与整单保存共用的出库完成逻辑在提交后记录信息。日志写入抛错会导致失败响应，操作员可能再次办理。
- 修复与同类点已排查：复核九条办理入口和入库分享。保留提交前的必要操作审计，提交后完成信息写入异常另记诊断，不改动扣账、回执、版本锁和权限。
- 回归：旧实现两种入口均能复现。隔离注入日志故障后核对 10、2 两仓出库 3 件，结果 7、2，单条 -3 流水、审计一次，同键不再扣账。
- 生效确认：待确认，2026-12-17 隔离回归通过，待目标 CI 和另行授权部署。

### BUG-2026-12-17-003: 算料历史只读角色可直接取回候选明细

- 根因与危害：销售单和工单候选复用历史入口，只核对历史查看角色，采购、财务未展示算料面板却可请求候选。
- 修复与同类点已排查：检索工作台模板、历史翻页、两种来源、运行及下推。仅对候选查询应用现有算料面板角色，历史查询保持原状。
- 回归：同一合成库五角色与两种来源，采购、财务四个旧结果为 200，修正后均拒绝，原历史入口仍 200。管理、仓管、生产仍可查询。
- 生效确认：待确认，2026-12-17 隔离回归通过，待目标 CI 和另行授权部署。

### BUG-2026-12-17-004: 标签数字仓名串仓及重复入库行少印

- 根因与危害：旧 warehouse 参数数字优先解释为 ID，仓名为 2 与另一仓 ID 为 2 时选错库存。入库行与指定仓可同时传入。重复物料的首屏行数与预览去重口径不一致。
- 修复与同类点已排查：两种单据详情使用 warehouse_text，旧链接存在多解时拒绝，明确 warehouse_id 保持原语义，来源行与指定仓互斥。按来源行汇总同物料默认份数，保留物料顺序及分仓校验。复核签名、模板选择、预览和工作簿。生产需重启 WMS 服务生效。
- 回归：仓名 2 存 2 件、另一仓 ID 2 存 5 件，首屏、预览、工作簿及旧来源 5 个反例。两条同物料来源默认两张，支持改成三张。
- 生效确认：待确认，2026-12-17 隔离回归通过，待目标 CI 和另行授权部署。

### BUG-2026-12-17-005: 呆滞库存分析在快速查询中被当成物料名称

- 根因与危害：复验 AI-C01-FIX-PRICE-20261216-001 的历史金额时发现，含“库存”的呆滞分析先被通用库存检索匹配，返回找不到物料，无法获得分析表。
- 修复与同类点已排查：仅将明确包含库存与分析的呆滞、滞销、慢动销请求交给现有深度分析，沿用仓库与采购能力边界，不新建查询、模型或凭证。检查普通物料查询、流式回复、两个历史接口、同键回执及相邻供应商履约表。
- 回归：back6route 原三种问法均返回错误内容，41 过。green6route 162 过。真实流式回复含金额，关价后历史隐价、同键拒绝，重开后原字节可重放，单次写入。
- 生效确认：待确认，2026-12-17 合成数据验证，待目标 CI 及另行授权上线。

### BUG-2026-12-17-006: Android 只重试测试时稳定版晋级误找新附件

- 根因与危害：Android #1031 第二次只重试测试，GitHub 复制已成功的 build 并分配新作业 ID，未再发布 APK。晋级按最新尝试序号取附件返回 404，三项 CI 通过后手机仍查不到新版。
- 修复与同类点已排查：仅在候选 404 时逐次向前核对同一运行、提交、唯一成功构建的执行器和起止时间。沿用原附件地址并核对版本、登记摘要、签名标识、文件和历史，验收记录仍为最新轮次。保留重新构建、同号异包和非 404 错误拦截。核对构建、定时跳过、稳定通道及 Android 下载校验。无库存或服务器业务变动。
- 回归：9 个相关及相邻文件，原基线 75 项通过。只加测试后 21 处复现 404，另 1 项检出旧版本。修复后 79 项及 95 个子用例通过。用 #1031 两次实际 build 记录离线重放，旧版 404，新版沿用第 1 次附件并记录第 2 次验收。
- 生效确认：2026-12-17 已核实 129 原包补发、三项 CI、稳定记录及通道摘要。长期修复随 3.10.4（130）独立构建，待目标提交 CI 和发布核验，未做手机安装或服务器切换。

### BUG-2026-12-17-007: 仓库改名改码保存后仓库下拉仍返回旧项

- 根因与危害：仓库编辑提交后从主程序导入不存在的候选池失效函数，异常被忽略。改名改码不改变行数和最大 ID，因此用户保存成功后，候选接口仍可能沿用旧名称和编码，最长至 300 秒缓存过期。
- 修复与同类点：仓库编辑成功提交后调用与候选接口共用的 services.options_cache.invalidate_options_pool('warehouse')，失败记日志，不把已成功提交的事务误报为失败。检查物料和基础资料的同类失效调用；不改动库存数量、仓库异名同步及版本冲突响应。
- 回归：Windows 隔离应用、仅合成数据。以原 .357 加同一用例，旧编码预热候选池、旧版本交回 409、有效编辑返回 200，但新编码查询为空（1 项预期失败）；修复树上该用例通过，新编码即时返回且旧编码消失，同批共 121 项通过；真实 Flask 注册的 944 条规则与原版逐项一致。
- 生效确认：待确认。未推送、未部署、未访问生产库或使用现场打印设备。

### BUG-2026-12-18-013: 其他入库单批量粘贴编码触发 414，大单超过千行无法整块录入

- 根因与危害：物料查询按 200 个编码分批，未计入 URL 转义和仓库参数。200 个六位编码加「库存仓」为 2437 字节，超过全局 2048 字节保护（BUG-2026-07-29-007）。直接粘贴另有千行上限，逐行重复扫描、重排列和计算合计使大单卡顿。
- 修复：保留服务端限制和权限。对按编码批查的请求按实际编码长度再拆批，保留各批仓库及数量模式。直接粘贴等全部查询成功后更新物料缓存，检查换仓，再写入明细。其他入库表格支持至第 5000 行，表头另计，其他表格默认上限不变。批量加行、合计和撤销减少重复扫描。弹窗导入保留原来逐行校验及失败行重试规则。
- 同类点已排查：共用表格、入出库、采购选单补查、领料、调整、委外和通用单据均通过 WMS.api.get 调用 /material/api/by_codes。销售可发量的百条查询也按字节拆批。查过单码、期初、产品入库、移动端、Android、AI、脚本及导出、打印调用，无其他同接口批量拼接点。未改变写库、过账和打印逻辑。
- 回归：tests/frontend_document_grid_clipboard.cjs 覆盖 2437 字节、2048 临界值、中文和特殊符号、后续批次失败、5000 个不同物料、带表头和越界。旧代码分别复现超长和千行拦截。隔离 Flask 原请求 414，拆分的 2041 和 433 字节请求均 200。Chrome 离线回放直接粘贴与弹窗各 5000 行，合成数据每行 2，合计 10000。表单在隔离内存库保存完成，5000 条入库流水，第二仓无流水。隔离保存耗时约 228 秒，公网超时及实机性能待验。
- 生效确认：待确认。未在正式站保存单据。

### BUG-2026-12-18-014: 期初单和盘点单大批量粘贴被千行上限拦截

- 根因与危害：直接粘贴沿用通用表格千行默认值。放开行数后，逐行编号、勾选检查、金额和盘点分组汇总重复扫描整张单。期初数量的控件回调还会再次触发汇总。
- 修复：期初和盘点分别配置粘贴到第 5000 行，批量更新后统一汇总。盘点导入复用已查物料和空行，不改变冻结账面、实盘零与未盘、分卡板计数规则。期初仍每批校验最多 500 个编码，保留已建账行保护。其他单据上限和保存接口不变。
- 回归：tests/frontend_document_grid_clipboard.cjs 覆盖两个入口、同模板其他单据和越界。隔离 Chrome 旧版两单均在查询前拒绝 5000 行，新版验证直接粘贴、5001 行拦截、第二批查询失败不写行。两单弹窗均生成 5000 行请求。盘点草稿回读 5000 行，零、留空、同料分行和未过账正确。期初隔离保存耗时约 258 秒，回读 5000 条明细和 5000 条流水，合计 10000，未串仓。正式站大单耗时和超时待验。
- 生效确认：待确认。未部署，未操作生产单据。

### BUG-2026-12-18-015: 其他入库单未填合同编号或工程名称却显示待核对

- 根因与危害：单头沿用合同必填场景的占位文字，详情和列表明细另有同样的兜底。普通入库未填项目被误解为需要审核。
- 修复：其他入库单按实际填写内容显示，未填留空。保留合同档案解析、多合同及冲突提醒，其他单据仍沿用原有规则。核对入库导出直接使用原字段，无须改写历史数据。
- 回归：tests/test_bug_2026_09_23_003_list_pagination_path.py 和 tests/test_device_quantities_20261212.py 覆盖列表、详情、只填一个字段、合同冲突及采购入库原有提示。
- 生效确认：待确认。未部署。

### BUG-2026-12-18-016: 库存台账将其他入库单显示为通用入库单

- 根因与危害：台账按流水来源大类显示通用名称，未区分其他入库业务。查看物料收发时无法直接识别单据类型。
- 修复：电脑和移动接口按批量读取的来源单业务类型识别其他入库单，不按单号前缀猜测。保留反提交、入库更正、出库类型及缺失来源兜底。库存、归仓、日期、单号链接和结存计算不变。
- 回归：tests/test_feat_2026_09_24_001_ledger_contract_no.py 与 tests/test_inventory_report_accuracy_20261121.py 覆盖类型、来源链接、冲销、结存、电脑查询、Excel、打印预览和移动接口。
- 生效确认：待确认。未部署。

### BUG-2026-12-18-017: Astra 请求参数不兼容且库存、图片调用会偏离所选模型

- 根因与危害：旧请求的 max_tokens 被 Astra 拒绝。库存意图和工具路由强制指定网关模型，视觉失败会重发其他模型，留空也可能跨供应商选择。
- 修复：WMS-AI-THINK-001-ASTRA。在共用安全发送入口适配 max_completion_tokens、reasoning_effort，移除 Astra 不支持的 temperature。文本和视觉配置优先，留空使用默认模型。图片识别失败不自动换模型，人工重试仍须确认。检查流式、普通对话、单据、移动语音语义解析和通用提供方，保留重定向限制与权限。
- 回归：tests/test_ai_safe_http_20261108.py、tests/test_ai_schema_meta_p1_001.py、tests/test_ai_tool_call_p2_001.py、tests/test_browser_audit_35_ocr_contract.py 覆盖请求参数、库存及工具模型选择、失败次数、人工重试、敏感信息和库存不变。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-018: 助手误用本地时间、库存上下文和其他账号样例，多入口配置不一致

- 根因与危害：复合问句被关键词截断，错误仓库、旧数量和查询样例越界复用。调试入口忽略降级设置，图片和断流可能重复发送，手机语音使用不兼容协议。
- 修复：WMS-AI-THINK-001-ROUTING。完成风险拦截再理解意图，时间按地区换算，库存按 WMS 核实，手工入库和盘点说明按现行业务规则区分。按账号和角色隔离工具样例。统一入口开关与场景模型、最新历史和断流行为。聊天图片单次调用，当前 OpenAI 网关优先按文件协议转写语音。
- 回归：tests/test_ai_assistant_review_367.py、tests/test_ai_query_memory_p4_001.py、tests/test_ai_shell_transport_runtime.py 覆盖双入口、跨仓追问、账号隔离、调试禁用、时区、历史、图片、语音和异常断流。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-019: 问助手姓名却返回大模型配置

- 根因与危害：在 2026.12.368 使用“你好，你叫什么名字”复现，意图提示词和本地规则把助手身份与模型配置混在一起。普通问答、流式问答和语音共用相关处理。
- 修复：WMS-AI-THINK-001-IDENTITY。分开助手身份和模型状态，明确询问助手姓名时只介绍助手。模型优先理解完整问题，保留停用或误分类时的明确身份问句兜底，不截断物料库存查询。
- 回归：tests/test_ai_assistant_identity.py 覆盖姓名、称呼、语音、模型问题及物料边界。保留权限、风险拦截、人工确认和原有库存数据。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-020: 单据返回丢失录单入口、联查来源及列表筛选

- 根因与危害：保存与联查打开详情未保留调用页，固定列表地址丢失筛选，出库确认方式不在返回参数清单内。可能回到其他业务页面或混看不同确认状态。
- 修复：同类点已排查。统一使用公共导航和 data-wms-back，按页签保存站内来源并在刷新、切单和多级返回时恢复。报表优先激活原页签，直达保留原链接。补齐确认方式和售后退货入口类型。保留删除后的列表回退和原过账流程。
- 回归：tests/test_document_return_origin.py、tests/test_inventory_audit_document_list_return.py、tests/test_tabs_report_state_runtime.py。覆盖入出库、采购、销售、生产、库存、委外、售后、AI 单据和手机网页。同一详情从不同来源打开互不串页，外站与非业务路径回退。
- 生效确认：待确认。需重启 WMS 服务生效，当前批次仅本地验证，暂不发布。

### BUG-2026-12-18-021: 今日采购入库查询混入其他类型单据

- 根因与危害：2026.12.369 的今日入库查询只按日期、完成状态等过滤，未限定用户明确要求的业务类型。“有哪些物料”还可能命中通用物料清单，打开列表可能误入其他入库别名。
- 修复：WMS-AI-THINK-001-INBOUND。按用户明示的业务类型、仓库和供应商过滤后再统计、预览，显示单数、明细总数及分仓入口。保留无采购单的手工采购入库。未指定类型时保留全部入库。
- 回归：tests/test_ai_today_inbound_scope.py 覆盖普通、流式、语音、权限内多仓列表及预览上限。仅查询，不变更库存、单据或历史。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-022: 助手长回复被截断或浮窗跳过开头

- 根因与危害：2026.12.369 的普通和图片回复有字符截断，部分调用另设较低输出预算，普通问答计时误用 datetime.time。浮窗强制滚到底部，连续长编码溢出。
- 修复：WMS-AI-THINK-001-REPLY。保留返回的正文，模型明确报告达到输出上限时提示未完。修正计时，聊天流和图片聊天沿用普通问答预算上限。宽表独立滚动，物料编码换行，完成时显示开头并保留用户上翻位置。
- 回归：tests/test_ai_long_reply.py、tests/test_shell_styles.py 及隔离 Chrome 合成回复验证，覆盖回复结尾、卡片、表格和窄屏。
- 生效确认：待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-023: AI 查询条件遗漏、草稿表头丢失和岗位数据范围不一致

- 根因与危害：2026.12.371 查询路径在状态、日期、业务类型和物料限定前返回。识别表头只记入人工确认，采购及价格权限在不同入口判定不一。预测、库位和手机预览另有限制。
- 修复：WMS-AI-THINK-001-OPS。共用可核验的查询条件，按单位统计，用编码、规格和品牌区分物料。入库核对供应商及日期，外部单号写备注。保留权限、人工确认、幂等和库存边界。统一价格和开放范围校验。总开关关闭时调试模型接口仍返回 503，岗位未开放时返回 403。补充样本、历史、快捷入口和手机明细提示。
- 验证：tests/test_ai_operations_372.py、现有 AI 与报表测试、隔离浏览器及对应 CI 分开核验。无采购订单、无库存阈值、历史待办及巡检需核实业务依据，不自动补造或改写。
- 生效确认：待确认。生产需重启 WMS 服务生效。Android 客户端需更新。

### BUG-2026-12-18-024: 专用出入库页面可切换业务，今日领料和工作台跳转丢失原查询范围

- 根因与影响：共享出库模板重复暴露其他单据入口，草稿编辑未固定类型，销售退货的空表和编辑控件与业务不一致。今日出库查询混用领料，前 12 行可被一张单占满，同一端点的默认别名跳至其他出库。工作台的“查看全部”没有沿用卡片条件。
- 修复：专页按业务固定，采购退货提供历史入口，编辑校验原类型，其他入库专用报表保留范围。今日领料覆盖历史扫码类型，按仓和业务打开当日完成单。仓库今日待收待出按单据日期，待盘按状态，采购、销售沿用明细或分组查询分页，送货任务按可见用户和候选匹配结果查看。
- R6：核对菜单、明细、整单与表头编辑、AI 普通/流式/手机语音入口、工作台、导入导出和报表。同源综合报表、移动扫码切换、上下游下推保留。未改变库存过账、打印和 Android 客户端。
- 回归：tests/test_document_scope_20261218.py。隔离基线复现跨业务入口、错误跳转、今日领料漏查及工作台条件丢失。覆盖多仓多单、历史扫码、空表、草稿版本保护及分页。
- 生效确认：本地隔离验证，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-025: 昨天到了哪些材料误入物料搜索

- 根因与影响：期间查询未识别“到了”，今日规则、模型分类和手机语音走不同入口，可能返回物料未找到或错误的当前库存。
- 修复：带日期询问已到材料时以已完成采购入库单的业务日期为准，按仓库提供列表，保留原权限和最多 200 行的明细预览。预计、未到货、送货通知和退货不作已收处理。
- R6：核对普通、流式、规则和手机语音查询，测试模型误分流和不可用。同步修复 BUG-2026-12-18-024 中无请求上下文的菜单渲染、客供料校验顺序、AI 台账登记，更新只读业务类型、专用菜单和登录用户范围的验证。
- 回归：tests/test_ai_today_inbound_scope.py、test_document_scope_20261218.py、test_menu_report_queries.py、verify_purchase_return_outbound.py 等。隔离跨日、跨类型、草稿和 24 行多单查询。
- 生效确认：目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-026: 助手待收采购单没有实查，物料范围丢失，库存追查缺凭据，排名漏并列

- 根因与影响：待收与实际入库混用，单号进度忽略退货去向。部分查询以首个规格代替指定物料，未知编码可能回退成全量。库存差异只给通用建议，数量最多时只列第一项。
- 修复：WMS-AI-THINK-001-TRACE。待收沿用采购执行事实，优先采用行确认日期，可按计划到仓筛选，区分补货与终止。查询核对编码、规格、品牌和时间范围。库存差异按单仓提供待完成单据和近期流水。数量按单位分开排名，保留并列。
- R6：核对普通、流式入口、采购待办与执行、库存和流水、出入库明细。不改变授权范围、人工确认、库存过账和巡检设置。
- 回归：tests/test_ai_receipts_and_trace.py。隔离验证交期、退货、权限、单仓、错误编码、同规格不同品牌、跨期、不同单位和并列。
- 生效确认：隔离测试、目标 CI 和生产分别验收。生产需重启 WMS 服务生效。

### BUG-2026-12-18-027: 单据详情无法连续翻阅，翻单时可能切换仓库或丢失列表顺序

- 新增与详情共用浏览工具，复用现有列表过滤和岗位限制，按单头去重。新增从最近一张向前翻，查找结果可跨页继续翻阅。委外收发保留原弹窗并提供整单入口。
- 根因是导航依赖录入工具栏，详情未挂载，旧接口使用主键顺序，忽略仓库和列表筛选。统一导航覆盖 19 个模块，含出入库 8 类业务。
- R6 覆盖仓库、调拨来源、列表排序、搜索分页、编辑单号、连续返回、权限和原保存回调。翻单只读，明确选择保存后继续才触发原有保存及完成流程。未改库存算法或数据库结构。
- 回归见 tests/test_continuous_document_navigation.py 和浏览器隔离回放。当前批次为桌面连续翻单，后续逐类合并录入与详情模板，移动端另验。
- 生效确认：隔离环境回归通过，目标 CI 和生产待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-18-028: 单据新增、查看和编辑切换时丢失当前单据与返回入口

- 根因与影响：编辑页另开地址，操作栏及权限来自不同入口。委外收发原有弹窗缺少完整的翻单路径。移动端缺少在当前任务内切换的操作。
- 统一桌面单据栏和编辑模式。在原单详情地址切换查看与编辑，沿用各业务表单、角色限制、状态判断、版本校验、来源及库存处理。兼容原编辑地址。委外在同页复用原新增表单，MRP 保持只读。
- R6 检查桌面收发存、购销生产、工单、委外、报表、审批和助手跳转。手机网页按同仓待领料任务切换，保护扫码与提交中的任务。安卓出入库和本人盘点记录在原授权列表中翻阅和查找。未修改库存算法及数据库结构。
- H5 领料单与工单共用切换检查。原来只在点击时检查修改，等待工单响应期间实发从 5 改到 8 会被覆盖。现在响应返回时复核新增输入或核料记录，继续办理、请求失败和过期响应都保留原单。提交期间锁定对应面板，版本冲突时保留未提交的输入。
- 回归：tests/mobile_requisition_switch_browser.py、tests/test_unified_document_workspace.py、tests/test_continuous_document_navigation.py、Android ContinuousOrderTest。隔离检查草稿编辑只改原单、过期版本拒绝、库存未提前变化、已完成与角色限制。安卓 3.10.7（133）另行安装验收。
- 生效确认：本地验证，不代表远端 CI、生产或真机通过。生产需重启 WMS 服务生效。

### BUG-2026-12-18-029: 翻单、修改和取消仍会切换整页，委外收发另有一套详情弹窗

- 原因与影响：相同地址用不同模板整页跳转。翻单会重置工作页，字段排列不同，委外操作另有入口。
- 桌面单据共用现有单据栏和单据正文。原位绑定表头、明细、单号、权限及版本，按业务类型共享对应栏目的设置。取消和翻单在目标校验通过后才清除放弃的输入。委外发料、收货从列表直接打开原单，原单编辑委外订单。
- R6 检查收发存、采购、销售、工单、委外及只读结果的打开与导航，保留原有授权、库存和审核处理。兼容旧链接和业务服务端模板，手机端沿用上一批的任务操作和翻单。
- 回归见 tests/test_unified_document_workspace.py、tests/test_continuous_document_navigation.py 和 tests/document_sheet_browser.py。
- 生效确认：本地隔离浏览器检查 67 个页面状态、16 个查看编辑取消场景。扩大回归后修复页签和栏目兼容问题，受影响的 109 项复测通过。远端 CI、生产和真机另验。生产需重启 WMS 服务生效。
- 复核更正：上述原位翻单结果只证明外层工作区可保留。查看和录入仍存在两套字段与表格，不能作为取消独立详情的验收凭据。
- 生效确认：修复独立脚本监听、翻单后的异步入口、返回来源、栏目样式和测试工具的兼容问题。隔离回归分批复测，原失败的期初数量与批量确认用例已复测。业务表单合并另行验证，生产需重启 WMS 服务生效。
- 原单整改：收发存、采购、销售、售后、工单、委外和期初只读入口复用录入模板字段及主表。移除委外收发独立整单模板，保留原链接、来源联查和权限裁剪。修正采购订单编辑未传状态显示函数引起的 500。移动端今日单据在当前页面翻阅，关闭后恢复列表位置。
- 生效确认：浏览器样本与本地隔离回归用于定位，采购订单同一草稿的查看和修改已复跑。Android 3.10.8 (134) 今日出库与连续翻阅 3 项本地测试通过。最终版本须另行按提交验收，特别核对销售退货原出库选单、各角色权限和业务过账。生产需重启 WMS 服务生效。

- 补齐：有来源的销售退货新增及草稿修改复用原入库业务表单。保留箱体筛选、原出库与原销售订单、客户、退货仓/库位、退货数量和受限价格；专用保存仍使用原退货接口与幂等令牌。查单前端继续限定为销售退货业务。
- 回归：实际合成制造→出库→销售退货→售后链覆盖选源整页/片段、查看、修改、保存及来源。发布前须在同一目标提交复跑项目门禁并核对现场。需重启 WMS 服务生效。
- 补充回归：关价时入库详情添加物料不再因不存在的价格输入框而中断，节点版测试覆盖开关价两态下重新编号与数量/备注保存键绑定。
- 2026.12.382 暂缓部署：独立浏览器复验发现其他入/出库编辑被未登记脚本拦截，部分入库编辑明细被错误嵌在表头，退货和工单离开未统一确认，委外联查返回循环，以及退货网页恢复后合计滞后。
- 2026.12.383 候选整改：为其他出入库工具栏登记生命周期；恢复入库明细独立布局；退货及工单相关离开动作复用未保存确认；已关联退货草稿明确锁定来源，未关联草稿保留原单 ID；委外联查直达整单，历史中间链接在服务端兼容。退货恢复时以浏览器实存字段重算合计，并核对仓库库存。修复七个退货测试的 DOM 夹具及保留业务断言。
- 生效确认：本地及 GitHub 必须按最终提交重新检查上述路径、旧链接、业务幂等、权限及库存。生产仍须经过另行发布确认并由原托管入口重启生效；不得以 382 验证代替。
- 2026.12.384 补验：383 复测采购、其他入库的明细配置时发现，有来源的销售退货录入分支绕过共用工具栏，也遗漏了栏目设置入口。现在复用入库的栏目设置按钮，不开放手工新增、粘贴或无来源换料；只改变本地字段显示。新增、原单修改及只读明细的应有列设置须一并复验，383 不上线。生产需重启 WMS 服务生效。
- 修复翻单保留表格节点时仍引用旧列控制器，导致退货编辑的栏目顺序保存到脱离页面的旧表头。换单校验通过后才释放旧控制器；原退箱体与原销售订单使用跨模式统一列标识。修复历史委外 JS 自动跳转移除后暴露的测试夹具取段依赖及静态契约，原保存、异常输入、一次提交安全断言保持。
- 入库查看及录入使用同一业务的浏览器列宽键；共享宽度缺失时才回收旧录入偏好，不覆盖已经保存的查看宽度。销售退货的既有明细列顺序与宽度在查看、编辑时共用。

### BUG-2026-12-19-001: 刷新或撤回单据编辑时草稿丢失、无法恢复明细或错误回弹

- 触发：统一工作页上新单仅填表头、修改现有单据或首个操作删除明细，刷新/后退/关窗可能丢草稿；已选择来源的退货、委外、报价、发货及工单各有独立输入状态。最小复现场景和 2026.12.384 独立审计关联 BUG-2026-12-18-029，384 不上线。
- 根因：草稿早期依赖有效明细和直接字段事件，漏掉表头、结构操作和受控业务明细；页面、浏览器标签和当前来源版本不是同一边界。只读查看态不应启动编辑草稿。
- 修复：统一离开提醒；按当前账号、角色、工作上下文、单据、来源及可信版本显式恢复，撤回至原数据清理已有草稿。退货只恢复当前许可的数量；发货及工单通过当前只读查询重新核对来源/成品身份，不能从历史草稿恢复隐藏 ID 或受保护值。委外仅在明确编辑态保存未提交产品行；常见入出库粘贴的部分失败禁止盲重试。
- 回归入口：tests/test_unified_document_workspace.py、tests/frontend_document_draft_autosave.cjs、tests/frontend_continuous_browse.cjs、tests/test_receipt_paste_validation.py；支持从真实隔离响应重放 25 类工作页及真实 Chromium 浏览器恢复。设备和生产上线仍需单独核验。
- 生效确认：385 候选已在本地隔离数据和 Chromium 复验；10 项 Linux 隔离用例、目标 CI 和生产上线尚待验证。

### BUG-2026-12-19-002: 今日某人领料按通用查询时无法准确区分同名和业务范围

- 触发/根因：口语问指定人员领料，通用关键词不足以保留精确人员限定，跳转后可能扩大范围；承接 BUG-2026-12-18-024。AI 子修复：WMS-AI-THINK-001-SCOPE-FIX-NAMED-PICKER。
- 修复：先解释指定领料人和日期，精确姓名条件传递到单据列表、翻单和导出；同名歧义要求补充，未匹配不扩大范围，继续排除草稿及不同业务/仓库，不增加写入能力。
- 回归入口：tests/test_document_scope_20261218.py、tests/test_ai_text_query_regressions.py，分别核对流式/非流式、原始单据追溯、权限和空结果。精确发布提交及生产生效待确认。
- 生效确认：385 候选已完成本地相关回归；目标 CI 和生产上线尚待验证。

### BUG-2026-12-20-001: 关价后明细栏目仍可勾选价格，重新开价时原设置丢失

- 触发：领料、销售出库、采购退货、其他出库新增和原单在关闭价格后仍列出单价和金额。采购及入库原单关价后修改规格，再开价会丢失单价的隐藏状态或位置。
- 根因：栏目弹窗把保留在表格中的隐藏列当成可选列。另一些页面会完全省去表头，导致保存时用剩余列覆盖单页和同业务共享偏好。
- 修复：依据业务开关排除不可用的价格列和销售隐藏的品牌列，移动及复原时保留其设置。单页和共享记录保存时保留本次未渲染列的顺序、显示状态和名称。未修改单据金额、权限或过账逻辑。
- 回归入口：tests/test_field_settings_reset_runtime.py 的 quantity-only-dialog、sheet-absent-price。隔离 Chrome 核对四类出库的列表、新增、原单、导出、领料打印预览及开关价格后复验。
- 生效确认：本地回归，生产尚未部署。生产需重启 WMS 服务生效。

### BUG-2026-12-20-002: 领料列表布局串到其他业务和仓库，拖动后恢复旧顺序

- 触发：甲仓领料改名、隐藏或调宽后，乙仓或销售出库沿用同一设置。直接拖动表头时，明细刷新会还原旧顺序。
- 根因：同一出入库列表复用路径和表格标识，个人键缺少实际业务与仓库。拖动处理与栏目弹窗保存路径不一致，明细变更观察器读取了旧值。
- 修复：沿用账号和角色边界，按已查询的业务类型和仓库保存列表布局及列宽。旧个人键只读回退，入库旧拖动顺序按字段对齐表头和明细。拖动落点同步保存栏目顺序。
- 回归入口：tests/test_field_settings_reset_runtime.py 的 warehouse-list-layout、tests/test_requisition_report_split_and_ux_20261128.py。隔离 Chrome 按账号、岗位、仓库、业务切换并验证刷新、恢复和旧记录。
- 生效确认：本地回归，生产尚未部署。生产需重启 WMS 服务生效。

### BUG-2026-12-20-003: Linux 隔离测试结束后没有移交分片报告和浏览器截图

- 触发与影响：WMS CI 50594171248 的分片已从 JUnit 读出关键节点结果，浏览器已完成桌面及三种窄屏检查，但 8 个分片、变更测试和浏览器的上传步骤均找不到文件，归档列表为空。历史运行 50541503273 也缺少归档。控制台结果仍有效，无法用下载件逐项复核。
- 根因：容器把 output 挂载为 tmpfs，控制器通过 docker cp 从容器外复制该目录，可能只看到空的挂载点，且复制命令成功便通知 PID 1 退出，没有校验交接内容。
- 修复：控制器在原隔离容器存活期间用 docker exec 读取临时挂载，限定报告名称并拒绝链接，检查预期 XML 用例、浏览器提交号和截图完整性。导出异常单列告警、单独通知 PID 1，保留真实测试退出码。未修改容器网络、权限、数据库守卫或流水线阈值。
- 同类点已排查：分片及变更测试 XML 和摘要、浏览器截图与 proof、verify 失败摘要及性能 JSON 共用此导出入口。仓库内其他业务出口不依赖该容器移交。
- 回归：tests/test_ci_isolation_runner.py 的 test_controller_exports_live_tmpfs_before_ack、test_export_reports_checks_browser_proof_and_junit、test_container_parent_exports_reports_before_preserving_exit_code。旧控制器在模拟空移交时两次误确认，新控制器保留原退出码并移交 XML，另验缺件、截断、错误版本、链接和空报告。
- 生效确认：2026-12-20 本地合成验收。提交 c3d3d44f8 的 WMS CI 50597952582 已上传 10 份归档，逐件下载核对 SHA256、JUnit XML、四张截图及浏览器提交号，15 个重点 Linux 节点均通过。本项仅影响 CI，不涉及生产重启。

### BUG-2026-12-20-004: 手机扫码出库回归样本缺少期初流水

- 触发与影响：test_confirm_out_deducts_stock 新建物料时给总账赋值 10，但未提供原仓期初流水。出库 3 后余额 7、累计流水 −3，导致测试日志出现三账告警，原断言仅看分仓可用量和打印任务。此缺口限于测试样本，未据此判断生产错账。
- 修复：该用例复用 apply_opening_balance，明确合成默认仓和已有合成操作员。建账后、草稿保存后、确认后分别核对总账与流水为 10、10、7，并检查待确认状态。原单据完成、分仓余额及自动打印断言均保留。
- 同类点已排查：检查扫码草稿及确认入口、移动端、原生接口、打印策略、脚本和对应测试。该模块仅本场景有非零初值，相关报表和销售夹具有对应流水。未改业务记账、打印或账号逻辑。
- 回归：tests/test_mobile_scan_draft_flow.py 的 TestScanDraftConfirm.test_confirm_out_deducts_stock。保留新断言撤去建账时，草稿前总账 10、流水 0 即失败。隔离暂停外部操作时另测库位开、关两态，正式 Linux CI 继续验证打印任务。
- 生效确认：仅测试修复，无需生产部署。目标提交 CI 待确认。

### BUG-2026-12-20-005: 栏目设置把整组表头误锁，部分区域和专用表格的显示名称无法保存

- 触发：采购入库、领料等单据打开栏目设置，表头选填项与必填项一样全部灰显。部分汇总、表尾及物料档案、工程 BOM 修改显示名称后无法恢复上次设置。
- 根因：共用组件把表头一律当作固定信息，没有按字段判断。区域配置和专用适配器未完整读写名称。旧回归只检查页签和内容，未强制操作预期可选项。
- 修复：按实际字段和业务条件识别可隐藏项，保护关键及必填控件。按稳定字段键保存显隐和名称，保留旧偏好、未渲染项、联动控件、必填标记和表单值。同步处理汇总、表尾、物料档案和工程 BOM。
- 回归入口：tests/test_field_settings_reset_runtime.py、tests/test_field_settings_adapter_labels.py。隔离 Chrome 验证采购入库和领料新增及原单、账号和角色切换、恢复默认，并按 25 类单据逐页复验。列表、档案及报表另做模板结构模拟回归。
- 生效确认：本地复验，尚未部署。生产需重启 WMS 服务生效。

### BUG-2026-12-20-006: 期初历史日期带时间时重复回填产生空单头

- 复现与影响：合成旧库的 DATE 字段存有带时分秒的文本。历史归单按原值分组，却按前十位生成日期并用标准日期匹配明细，每次执行均新增无明细单头。三次启动补偿后空单数为 1、2、3，原始行、数量、金额和物料余额未变。未检查生产数据。
- 修复：取号前解析完整日期并与标准年月日逐字比对。缺日期、含时间、缺少补零或无效日期保留待核，不改历史值、库存或既有单头。格式异常按组数告警。标准日期仍按原日期及仓库归单，不引入 DDL 或额外提交。
- 同类点已排查：app/app.py 的启动补偿与 app/legacy_migrate.py 的第 5 步复用同一函数。同步核查结构升级预检、单号生成、原生及网页期初入口、盘点和账务查询，未发现另一个按截短日期生成期初单头的写入口。沿用启动维护开关和调用方事务。
- 回归：test_noncanonical_dates_never_create_empty_headers 覆盖双仓、空仓、空日期、非法日期及连续三次执行。纯内存单号测试新增 test_only_noncanonical_dates_leave_existing_documents_and_numbering_untouched，修前仅四组异常日期就生成四张空单，修后应为零且不消耗单号。另验迁移、重复回填、锁冲突、回滚和三账。
- 生效确认：2026.12.394 独立预览批次。以目标提交的 CI 和制品回执为准。未部署生产，生产生效待确认，未清理既有空单或回填历史数据。

### BUG-2026-12-20-007: AI 重贴相同送货通知时旧草稿查询报错

- 复现与影响：已有人工确认的到货草稿，再粘贴同内容且缺少稳定来源消息编号，助手查询原单时访问不存在的字段，普通接口返回 500，确认页也会走同一查询。同一来源编号的重放走独立幂等记录。相邻确认回执仅核对主键，旧单号与现单不符仍可能链接新单，按确认令牌查看历史回执还漏核当前账号。
- 根因与修复：AI-R01-FIX-20261220-001。区分 AIDocumentJob 的 generated_document_type、generated_document_id、generated_document_no 与 AIDraftIdempotency 的 draft_type、draft_id、draft_no。按当前账号查找业务原单和确认回执，已删除或单号不符时不回链。创建后回写及重查共用七类模型映射，调拨、盘点、调整按各自实际编号字段查找。
- 同类点已排查：普通及流式助手、确认台 GET 与 POST、移动端消息来源、草稿服务、任务记录、审计查询及校验脚本。保留按来源消息编号复用、无编号同文二次确认、原账号及类型过滤。未新增路由、权限、模型、开关或自动提交，未改历史单据、库存、打印或导出。
- 回归入口：tests/test_ai_notice_replay.py 验证同消息跨日重发、重复点击、无编号同内容、不同消息编号、独立到货确认、七类引用及跨账号、已取消、失效引用。全程只建待办，库存与流水均不变。配合既有 AI 确认与权限回归及隔离副本回退验证。
- 生效确认：与 BUG-2026-12-20-006 共用 2026.12.394 预览批次。目标提交与预览包以 CI 和制品记录为准。未部署生产，生产生效待确认。

## 已修复并纳入回归 · 手工销售订单数量口径（2026-12-21）

### BUG-2026-12-20-016: 手工销售订单允许四位输入，新增及改量仍按两位保存（已确定新单最多两位）

- 2026-12-20 初查时登记待确认，当时未修改手工销售订单、金额及库存处理。12 月 14 日决定要求已有销售订单明细的出库、退货按来源量办理，最多四位小数，金额两位。手工新建销售订单是否也按四位保存，仍需明确。
- 现象与影响：Windows 隔离合成环境调用现行 `POST /sales/add`，数量 3.125、单价 2。确认后原单行读取到 3.13 和金额 6.26，按输入量计算应为 6.25。库位关、开均复现，尚未办理出库。差异发生在源单写入阶段，可能改变后续可发数量及金额；本次未发现或处理真实单据差异。
- 根因和同类点：BUG-2026-12-14-029 将销售数量输入的最小值和步长设为 0.0001。sales_order_add.html 明细采集把原输入传给销售新增入口，但复制和预览按两位计算。app/routes/sales.py 的 sales_order_add 和草稿编辑的改量分支按两位舍入，带行 ID 且数量未变时保留原历史值。原行选单及销售退货另有四位语义。Excel 导入在 .394 也曾先按两位舍入，绕过明确的四位校验，根因及处理见下文同日第 017 项。需合并评估新建、编辑、旧单无行 ID、复制、模板、设备整台、税额和导入下推。
- 回归与决策依据：tests/test_sales_add_copy_money_20261113.py、test_sales_add_copy_money_contract_20261113.py 覆盖原始输入、复制和模板，含 1.2345、1.005、2.675 的两位数量及金额契约。test_sales_edit_history_20261113.py 验证原行历史精度和无行 ID 的旧替换策略。证据位于 output/工程债治理95分专项_20261220/stock/matrix-first/test-results.xml。保留两项原失败，不改原断言。需决定手工订单明确限两位并提示，或新增、改量、复制和预览统一支持四位，再做完整正反向验证。
- 月度复盘按首次出现的章节归类。首轮 CI 50632706160 发现未拆出暂缓章节，且漏登记拆分后的 15 条状态。独立核对本项为 deferred，已修项为 fixed，保留 315/141/19/1 历史分布断言。
- 2026-12-21 经使用人确认，新单数量、单价、金额最多两位。手工超精度在保存前提示，Excel 先核对再导入。保存按两位数量和两位单价计算，见 BUG-2026-12-21-008。原单录入的历史值保留，关联结清保持原值。回归见 test_entry_decimal_review.py、test_sales_add_copy_money_contract_20261113.py。
- 生效确认：隔离合成浏览器验证手工与导入。生产需重启 WMS 服务生效，正式 CI、部署与现场待确认。

## 已修复并纳入回归 · 工程债治理（2026-12-20）

### BUG-2026-12-20-012: 钩子检查误认其他目录并漏报 Git 执行位丢失

- 复现与影响：2ca218a37 的 pre-commit 在 Git 中为 100644，本机安装后可执行，检查误判其他仓库同名目录和安装时修复的本地模式均有效。其他检出环境可能静默忽略钩子。
- 根因与修复：原逻辑只比较路径后缀和本机访问权限。比较解析后的实际目录，检查两个钩子在索引 0 阶段均为 100755，保留运行时权限检测，恢复 pre-commit 的可执行位。未改变 CI 阻断策略。
- 同类点已排查：BUG-2026-09-29-001、安装脚本、pre-push、远端同步和 API 推送模式处理、CI 的安装性告警及其他 hooksPath 消费点。安装脚本和 pre-push 已是 100755。
- 回归：tests/test_hook_install_identity.py 覆盖相对和绝对正确目录、异仓同名目录及索引位丢失。修前及单独撤销检查器均两项误通过，修后及恢复三项均通过。真实独立索引 100644 拒绝、100755 通过。
- 生效确认：2026-12-20 隔离 main 与临时索引实测，正式 CI 待目标提交复核。不涉及生产服务。

### BUG-2026-12-20-008: 离线恢复及只读预检把同名视图误认作核心业务表

- 级别：P1。合成旧库中把物料表改名并提供同列只读视图，SQLite 物理完整性检查仍通过。原 `--validate-only` 和 `--yes` 都返回 0，后者将目标实体表库存 2 替换成视图中的 7，后续不能正常写入。未触及生产数据库。
- 根因与修复：`scripts/restore_backup.py` 的 `_schema_error` 只按 `PRAGMA table_info` 核对列，视图同样能列出字段。现先检查 `sqlite_master` 中七张核心表均为有存储页的实体表，再核对原字段。保留大小写兼容和额外报表视图。此项不替代完整模型升级预检。
- 同类点已排查：安装脚本、服务启动器、恢复入口以及暂存和恢复后复验共用此校验。网页备份校验只负责物理完整性，线上恢复禁用。核对历史 BUG-2026-10-16-001、BUG-2026-10-17-002、BUG-2026-11-08-005，保留文件占用、事务旁文件、独占租约、留底和只读验证约束。
- 回归：`tests/test_audit_restore_safety.py` 七表各验只读及恢复拒绝，并验证旧大小写与额外视图正常恢复。Windows 独立 CLI 合成演练 16 格，修前 14 项误放，修后全通过，仅撤销恢复脚本后原 14 项失败，恢复补丁再次全通过。另核损坏、截断、缺表、缺关键列、占用拒绝及合成备份恢复后的来源行与分仓三账。测试留证位于 `output/工程债治理95分专项_20261220/stock/`。
- 生效确认：待确认。离线脚本随经验证版本更新后使用。目标提交 CI、安装和服务端实际生效分别核对。本次未执行生产操作。

### BUG-2026-12-20-013: 工程 BOM 工作台重复初始化栏目，窄屏工具栏和设置弹窗越界

- 模块与触发条件　工程 BOM 工作台独立页首次打开或重载时，表格通用控制器重复接管工作台自行管理的列。Chrome 1440、768、390、320 四档共五次加载均报 `rememberWmsColumnDefaults is not defined`。390 和 320 触控模拟下页面实际宽度 1101 和 1100 像素，自动化点击栏目设置被编辑或删除按钮阻断，未发生删除。弹窗页头继承工作台浅色标题和负边距，横向溢出 13 像素。
- 根因与改动　独立页加载 `field-settings.js` 与自有适配器，通用表格依赖的 `app.js` 仅由主页面加载。工作台 `#data` 沿用 `data-disable-field-settings` 排除重复初始化，栏目设置继续调用 `openAdapter`。页头样式限于应用页头。窄屏仅工具栏等区域及表格内部滚动，冻结区和最宽剩余列放不下时临时取消固定，不覆盖原偏好。不改接口、角色、单据、金额、库存、数据结构或打印规则。
- 同类点已排查　全仓检索 `field-settings.js`、`rememberWmsColumnDefaults`、`data-field-settings-adapter`、工作台模板、应用页头、脚本路径及引用测试，复查 BUG-2026-12-20-005 和 BUG-2026-10-25-009。主布局及物料页由完整脚本链管理。工程工作台是独立载入此脚本的页面。后端、H5、Android、AI、导入导出、报表和打印未定位另一份同样的独立初始化链。
- 回归　`test_field_settings_adapter_labels.py` 的 Node 夹具执行真实模板、宽窄冻结判断和偏好恢复。新增断言在基线及仅撤销两项静态资源的隔离副本失败，恢复后通过。四档 Chrome 无脚本错误，移动触控、弹窗边界、Escape 回焦、横滚末列命中通过，桌面拖宽 101→133 像素、重载保留列宽及改名。首轮撤回副本缺少夹具依赖，已补齐并以复现原始故障的完整重跑为准。
- 隔离复验　受保护 Windows LPAC 运行工作台交互和 7 份相邻模块共 205 例通过，0 失败、0 跳过。合成管理员经生产菜单与合同内嵌入口到达工作台，2 行各 150、3% 按工程计 309，打印预览和 Excel 两行回读通过。复制后双击保存仅发一次请求，重载三行并核实原始用量、柜号、损耗及身份，后退与前进、390 触控通过。仓管旧链接保留，菜单无工作台入口，直接访问 302。见同目录 `lpac-webfix` 和 `webfix`。
- 生效确认　待确认。本机隔离证据见 `output/工程债治理95分专项_20261220/browser` 下 `web-base`、`wb-red`、`wb-modal-red` 和 `wb-proof*`，未对现场账户、实体设备或生产服务做变更。

### BUG-2026-12-20-011: 六个审计集成场景误用历史隔离标志而持续跳过

- **日期和范围** 2026-12-20。P2 测试覆盖，涉及 AI 草稿、入出库批量操作、采购收货进度、复制和选择回滚。应用业务规则和生产配置不变。
- **根因** 旧测试同时要求 Linux 和 WMS_TEST_ISOLATED=1。当前正式入口使用 WMS_TEST_RUNTIME_PROOF 或 WMS_TEST_RUNTIME_HANDLE，另有内存库双配置和强制隔离检查。旧条件让六项在应执行的环境全被跳过，老的请求地址、消息标识、下推字段与测试设置也不再匹配当前程序。
- **修复** 保留 skipif，按受支持的内存库环境筛选。继续由 conftest 和测试入口校验真实内核隔离凭据。只在测试上下文内调整 Flask 请求前的登录缓存和配置，退出还原。按实际仓库助手接口和消息头复验同一通知、再次到货与任务身份。下推占用按当前采购来源构造，保留原单据数量、状态和失败断言。
- **同类点已排查** 检索 tests、scripts、工作流、历史台账中的旧标志、两个当前凭据、上下文注册、接口路径和 DocumentPushLine。其余仅需 Linux 平台的报表测试在 .394 正式分片已实际运行，未放宽平台、专用数据库或网络限制。
- **回归** 旧版 7 文件 136 项含 6 次跳过。tests/test_audit_runtime_selection.py 六项在旧条件全部断言失败。14 个文件 182 项通过，撤回后 6 个旧开关断言复现，恢复后含容量追加场景 183 项通过。隔离恢复及相邻测试见本次工程债专项 quality/audit-fix3、quality/audit-revert 和 quality/audit-restored，最终仍须核验 Linux 对应 SHA 实际节点。
- **生效确认** 待确认。测试改动，无生产数据或运行时代码变更。

### BUG-2026-12-20-015: 本轮新增容量预检在受限账户解析父目录时失败

- **日期和范围** 2026-12-20。专项开发中发现，未发布。原生产版本没有此脚本，单独记录，不计入原有业务缺陷修复数。
- **根因** 0655b3b4c 对测试目录严格解析完整父路径。受限账户可以读取获准目录及其元数据，却可能无法读取上级目录的最终路径。两项隔离验收在计算容量前就失败。
- **修复与同类点** 只改只读预检 scripts/audit_test_capacity.py，先拒绝链接与重解析点，用目录设备及文件标识识别重复目录，无文件编号时使用绝对路径。检查运行器、备份、发布及隔离路径约束，这些安全边界保留原有强制校验。
- **回归** tests/test_audit_test_capacity.py 验证受限父路径、同一实体、同目录别名、链接、复制指纹和容量边界。工程债专项 quality/audit-fixed 有两项实际路径失败，quality/audit-fix2 恢复，quality/capacity-direct.txt 的旧版及单独恢复旧函数均报预期权限错误，两轮修复结果通过。
- **生效确认** 待确认。仅测试环境预检，不执行任何实际回收。

### BUG-2026-12-20-017: 销售订单 Excel 导入提前舍入数量，四位校验失效

- 级别：P1。BUG-2026-12-14-016 要求导入时销售来源最多保留四位，金额到分。合成导入中，数量 3.125 被写成 3.13，按单价 2 推算含税金额由 6.25 变成 6.26，文本 1.2345 变为 1.23，0.0001 被当作无效行。两条超四位输入也生成了订单。影响来源、可发余量和后续金额。本次未查询或修改真实业务数据。
- 根因及修复：`app/routes/sales.py` 的销售订单导入先经 `app/services/import_rows.py` 的通用数字读取器按两位舍入，随后才调用 `sales_quantity`。仅将该入口的数量改为读取原单元格并解析数字，再做既有正数、最多四位、设备整台和来源校验。超精度行按原逐行规则跳过并提示，合格行仍可导入。普通库存、手工订单、报价、通用读取器、价格、税额和历史单据处理不变。
- 同类点已排查：核对历史 BUG-2026-12-14-016，追踪销售、报价、Excel 及采购、委外等导入消费者，复核手工新增、改量、复制、合同、原行下推、退货、选单与报表。手机、Android、AI、打印和脚本均未新增该 Excel 数量读取点。手工销售订单数量口径独立登记为 BUG-2026-12-20-016。
- 回归：隔离 Windows 的销售导入及相邻 8 组旧测试 121 项通过，另 23 个子断言通过。新增 `tests/test_fix56_sales.py` 的 4 项覆盖数值与文本、最小单位、超精度、新增来源、金额、分批发货、待发量和发货撤回。旧版 4 项均失败，修后 125 项通过，仅撤回导入修复 4 项均失败，恢复后 125 项再次通过。静态税额和前端选单同组另验 44 项通过，含在前述模块内。开库位换货撤回后删单的额外失败另列 BUG-2026-12-20-019。见 `output/工程债治理95分专项_20261220/stock/sales17-proof.json`。
- 生效确认：待确认。须另验目标提交 CI 与生产服务生效，未处理历史数据。

### BUG-2026-12-20-014: 物料批量查询逐条读取单位，期初批量匹配逐条查询库位

- **日期及影响** 2026-12-20。基线 2ca218a370e1797e4100b20d4080c9987de61b8e。查询 100 个不同单位的物料，带仓按数量查询共发出 108 条 SELECT，其中 100 条单查计量单位。期初粘贴在启用库位后还会按物料分别查询库位。
- **根因** BUG-2026-09-10-004 已在普通搜索和批量列表预取库位，序列化仍会触发 Material.unit 的延迟加载。期初批量匹配直接调用 api_material_payload，未传已有批量库位映射。
- **修复** 三个批量入口随物料读取单位，期初仅在原库位开关开启时复用 build_material_locations_map。沿用原仓库校验、筛选、返回上限、查无编码、库存读取和权限，不写业务数据。
- **同类点已排查** 核查物料搜索、全量接口、单条查询、期初查码、手机及原生端接口、各批量序列化调用、报表、网页、脚本和通用源码测试。单条详情无集合循环。旧仓库隔离测试增加真实加载参数断言，保留原仓、错仓与拒绝断言。
- **回归** tests/test_material_batch_payload_queries.py 在三入口和两种库位开关下，逐物料与单查的单位、库存、库位和预警字段对账，按 SQL 事件核实独立查单位不超过 1 次，开库位时合并为 1 次。原版 112 项通过，新增 6 项均失败。修复后 118 项通过，仅撤回两个路由改动后新增 6 项再次失败，恢复后 118 项通过。证据见工程债专项 quality/nquery-cycles.csv。
- **生效确认** 待确认。尚未上线，生产需重启 WMS 服务生效。

### BUG-2026-12-20-019: 已核实库位的高精度反提流水仍写仓名，冲平草稿被拒删

- 级别：P1。启用库位后，带销售订单来源的高精度出库及退货反提交虽恢复总账、分仓余额和库位账，回冲流水的位置仍可能写成仓名，导致单据按库位无法冲平。合成 Excel 销售换货中，售后、退货、销售依次撤回，出库删除被正确拦截为 409。未触及真实数据。
- 根因与修复：`app/services/warehouse_stock_service.py` 的 `_reverse_recorded_order_stock` 复核原仓和各物理位置后，记录冲回流水时固定传入仓名。现仅当核准一个实际变动库位且该物料同仓本周期所有原流水的位置都与其相符时，沿用该位置。原仓名占位、两位普通数量路径、数量与金额、历史冲回歧义拒绝、关闭库位、事务和草稿删除保护均不改变。严禁据此自动重写、删除或抵消旧账，已有异常仍需人工核对。
- 同类点已排查：BUG-2026-11-08-015 明确历史精度处理，BUG-2026-12-12-008 要求按仓和适用库位冲平。复核入库单张与批量、出库、领料、售后、委外收发全部七个共享调用，以及独立的调拨、调整和期初逆向。核对网页、移动及批量业务路由、报表与原流水审计。保留严格拒绝机制，不用仓库合计抵消不同库位。
- 回归：`tests/test_sales_reversal_locations.py` 以已有销售来源分别核对 1.235 出库与 1.2345 跨仓退回。两个仓使用同名 BIN，核对总账、逐仓、物料、库位记录及冲平后删除。旧版 13 组 234 项通过，新增 2 项准确命中位置错误。修后 236 项以及历史仓名占位 3 项均通过，仅撤销逆向修复后 2 项失败且 3 项占位仍通过，恢复补丁后 5 项均通过。详见 `output/工程债治理95分专项_20261220/stock/orig19-proof.json`。
- 生效确认：待确认。目标提交 CI、上线及现场分别核验。本次未改真实业务单据。

### BUG-2026-12-20-020: 入出库原单调整列宽后序号表头与明细右边界错位

- 复现与根因　详情页沿用新增页 `th.row-num`，序号文字用 `span.row-num`。两份详情样式将所有 `.order-table .row-num` 设为行内块，表头丧失表格单元格的布局行为。领料原单 1440 宽拖动“物料编码”由 122 至 200 像素，重载后切到 1920 宽，序号表头仍为 50 像素，正文达 531 像素，右边界相差 481 像素。8 类入出库原单均可复现。
- 同类点已排查　检索全仓 `.order-table`、`.row-num`、`row_no`、`order-detail.css`、`excel-table.css`、`setupResizableTable`、列拖动、列记忆与通用资产测试，复查 BUG-2026-08-19-002 和 e156a22b0。核对入库、出库、售后、采购申请、采购订单、销售、委外模板及打印和导出消费者，其他端未发现独立拷贝该 CSS 的列布局。未改变存量列偏好、接口、打印内容或账务。
- 修复与回归　两条行内块显示规则只用于 `span.row-num`，保留既有样式，表头用原生表格布局。两项 Python 测试和两种原单真实 Chrome 检查仅回退两 CSS 时均重现错误，恢复后通过。8 类原单独立上下文拖宽、重载、扩至 1920、收至 1280 和 390、回到 1440，48 个桌面阶段对齐、8 个窄屏卡片的宽度不变。领料原单 1920 宽下序号表头及正文同为 71.39 像素，物料编码保持 200 像素。
- 隔离验证　以 03280e9a1b4772ce445aa8718675bca7d1edec77 叠加两份详情 CSS 与新增测试，Windows LPAC 运行 `test_detail_header_layout.py` 及列宽、列序、可访问性、产品入库、打印、导出等 16 个相邻模块，430 例通过，0 跳过。改前两份 CSS 直接引用模块 23 例通过，另有 25 种原单与 24 种新增页的合成浏览器基线。
- 生效确认　待确认。本机隔离证据见 `output/工程债治理95分专项_20261220/browser` 下 `twentyred`、`twentygreen/comparison.csv`、`twenty-r8/results.json` 和 `cssfixed`。未部署，未变更历史单据、生产服务或实体设备。

### BUG-2026-12-20-009: 关价仍下发普通 BOM 与库存单价格，分享件带金额，编辑可误改已记录成本

- **日期** 2026-12-20。基线 `2ca218a370e1797e4100b20d4080c9987de61b8e`。生产需重启 WMS 服务生效。
- **影响** 默认仅数量模式下，列表、原单、选料预载、物料档案打印和部分物料查询仍给出单价或成本，BOM 重算接口回显总额。普通 BOM 改备注可把原成本 75.86 改成 96.01 或 0。调拨原行零价被档案价顶替，整单保存会采信客户端传价。入出库单分享 PDF 和图片亦在关价时给出单价、明细金额及合计。
- **根因** 查询、打印与导出服从价格开关，但共享表单把价格放进初始化 JSON，调整编辑页另行序列化，部分页面、成本重算返回值和两个分享生成器没有使用开关。客户端缺控件时回填档案价，调拨重建明细前未按原单行保留价格，无法区分零值和缺值。
- **修复** 复用现有开关、`filter_price_keys` 和仅数量序列化，在响应生成处去除价格字段。保留 admin 和 warehouse 维护物料参考价的既有权限，不改销售报价及期初维护口径。普通 BOM 列表与排序、单据列、档案打印、重算回执、入出库 PDF/PNG 联动。隐藏价格时不提交前端单价，服务端在用料未改变时保留 BOM 历史原值（含零及 NULL），旧页无行号时按物料、单位和原用量唯一匹配，显式新行仍可替换，开价及主动改量沿用原计价口径，调拨按本单明细 ID 取回原价并保留零价，新行及换料按物料档案。旧调拨页无行 ID 仅匹配唯一同物料行，冲突、重复或外单行提示刷新并回滚。未修改表结构、存量单据、过账规则或外部发送逻辑。
- **同类点已排查** 对照 `services/price_visibility.py`、`docs/agent/BUSINESS.md` 和 `docs/SALES_WORKFLOW.md`，追查路由、共享模板及草稿恢复、导入导出、动态打印、PDF/PNG、微信图片生成、网页、H5、Android 接口、AI 和回归夹具。查询、打印和分享按开关联动。具有维护权限的录入、独立报价和导入不按查询结果擅自改权。仅登录门槛的销售原单和部分申请导出已列为权限范围复核项。复核 tests/test_sales_audit_20261202_fixes.py 与 tests/test_purchase_audit_batch3_20261203.py 后，按既有登录只读约定保留这些入口，价格仍按相应开关联动。944 条路由和 956 个方法均入表，纯静态项及真机、外发未验项分列。
- **复现与回归锁** 旧版角色与价格矩阵 1,706 格中 119 格失败（页面、打印和接口 95，分享件 24）。仅叠加测试的 LPAC 回归 56 项中 21 个真实失败，35 通过，0 夹具错误。新增 `tests/test_quantity_mode_document_prices.py`、`tests/test_quantity_mode_share.py`，扩展旧零价及 BOM 历史用例，保留原价为零的断言。旧测试显式提交夹具已启用的计价开关，保留 4.03 原断言，新增禁价同输入 0.58 对照。专项 `roles/R8对照.csv` 覆盖 68 项相同测试，修复后 68 通过，单独撤回 10 个业务文件时 32 失败，恢复后 68 通过。第一轮恢复组含相邻路径 168 个主测试和 15 个子测试通过，1,008 格复核通过。独立 Node、AST 和实际 PDF/图片绘制撤回时分别 3、3、4 失败，恢复后均通过。离线 Chrome 关价和开价共 14 页原版 7 失败，候选全部通过。终轮对活动页签再核验含新增 BOM 及调拨的 18 页，均通过。最终 009、018 合并验证见 `roles/最终R8对照.csv`。固定 7 个测试文件共 123 通过，撤回 10 个业务文件时 39 失败，恢复后全部通过。同组扩展至 23 个文件共 241 通过。`roles/restored3/价格前后对照.csv` 最终 1,706 格中 119 个原失败转绿，1,587 个原通过保持。共用夹具涉及 30 个文件，两组主测试共 719 通过，两个微信领取测试被部署暂停总闸 503 拦截。另跑原版与候选 54 个相同环境对照，均 15 通过、39 失败，逐项一致，原版 Linux 同名 54 例通过。参见 `roles/外部暂停对照.csv`。
- **生效确认** 待确认。未访问现场单据，未发送微信、未连接打印机。

### BUG-2026-12-20-018: 入出库 PDF 与分享图跨计量单位相加，图片合计压住页脚

- **日期** 2026-12-20。基线 `2ca218a370e1797e4100b20d4080c9987de61b8e`。与 BUG-2026-12-20-009 共用两处生成器，生产需重启 WMS 服务生效。
- **根因与影响** PDF 和 PNG 按原单逐行展示物料单位，页尾却直接对不同单位求和，将 10 个、5 箱、2 个写为 17.00。PNG 把明细标题的 58 像素遗漏在总高度外，页脚与合计同排，长单位会被截断。仅影响输出，未发现账目写入。
- **修复** 复用 `services/report_quantity_units.format_quantities`，多单位显示 12 个 / 5 箱，单一单位和无明细沿用旧格式。关价页头显示明细行数，开价仍显示金额。PDF 把合计横跨数量之前的各列，PNG 对长单位与分单位合计实际换行并预留页脚高度。没有修改业务数量、价格和发送流程。
- **同类点已排查** 对照 BUG-2026-12-12-014 和已有报表、打印分单位口径，核查入库、出库、两种下载和微信分享生成调用点。复用原明细物料单位的口径。本次只处理两处存在同一错误的分享件生成器，未触发真实外发。
- **回归** 新增 `tests/test_quantity_mode_share.py::test_share_quantity_summary`。专项 `roles/分单位R8对照.csv` 以入出库、开关价、PDF/PNG、混合/单一/零明细/17 个长单位交叉生成 32 份，核对 PDF 文字、PNG 文本与边界。旧版 28 失败，修复后全通过，仅撤回本项保留 009 时 28 失败，恢复后全通过。
- **生效确认** 待确认。实物打印和真实微信接收未验。

### BUG-2026-12-20-010: 入库与领料批量录入重复解析空行，关闭导入框后明细反复重绘

- 复现与根因　已有空行不够用时，入库与领料的 `parsePastedData` 为每条新增明细重新解析整行 HTML。25 行再 13 行两批粘贴，采购入库分别解析 19、13 次，领料 25、13 次。关闭弹窗后鼠标命中下方表格，整行背景渐变触发多次重绘，Chrome 500 行诊断中仅入库文档绘制即约 273 毫秒。
- 修复　仅当前批次复用未填值、未绑定联想的空白结构。克隆后行号、业务值和事件独立设置。保留已有空行优先、单行新增、零价、来源、仓库、金额、列偏好、焦点、草稿与行末空白。100 个及以上表格行时，只有采购入库与领料的明细悬停底色即时呈现，同样保留原高亮与移出底色。未改后端、单据身份、库存或权限。生产需重启 WMS 服务生效。
- 同类点已排查　检索 `parsePastedData`、`addNewRow`、行初始化函数、模板路径、通用源码和样式测试，复查 BUG-2026-12-18-029、f36f8bc10、f2e0afba9、a1b246a68。原有物料填写、扫码、复制、插行、选单、草稿恢复及剪贴板入口不传批次时仍新建独立行。共享样式使用表单业务类型与实际行数限定。11 类模板 × 2 个视口，99、100、500、回到 99 行均只在两种目标表单的大单生效。后端、H5、Android、AI、Excel 导入、打印及报表未定位调用同一行工厂的其他批量入口。
- 回归与反例　`test_paste_blank_rows.py` 配套 Node 执行真实批量解析与行初始化，`test_document_form_styles.py` 精确新增规则检查，原价格后缀和 CSS 主体摘要不变。保留所有测试，仅还原两应用脚本所在文件与共用 CSS 时，两页的行解析均因 5 次而非 2 次失败，新样式断言同时失败，恢复后通过。Chrome 两批解析降至 1、1 次和 2、2 次，领料另有尾行。核验 38 行混合物料、零价、编辑归属、身份、503 重试与离开提醒。
- 集成回归　首轮将悬停时长写成独立覆盖样式，导致全站 !important 从 360 达到 361，原门禁正常拦截。把默认值 0.1 秒保留在原属性中，总数恢复到 360，未调上限。阈值、时长、选择器任意单项变异均触发测试失败。基于 fb01335b0 叠加 6 件，受保护 Windows 本地合成库 468 例及 32 子测试全过，12 种物料 48 件入库、24 件领料及刷新回读、24 条库存流水、3 个盘点旧入口验证通过。
- 性能　诊断将本次 3 项应用资源施加于同一 .394 合成页面，在两核 Chrome 159.0.8154.112 下交替 6 对。入库与领料 500 行各 6/6 缩短，中位 1,672.4→1,419.35、951.8→746.7 毫秒，P95 1,791.4→1,447.4、1,017.6→809.5 毫秒。中位改善 15.13%、21.55%，仅领料本组达到 20%。24 次逐行核对量价、来源、列顺序、末行焦点及监听分布。未据此承诺生产耗时。
- 生效确认　待确认。生产需重启 WMS 服务生效。隔离测试见专项记录 browser/approval010.json、browser/r8-360/results.json 及 browser/chosen360/samples.csv。未做生产操作。

### BUG-2026-12-20-022: 移动端明细末列内容固定在右侧并遮住其他列

- 复现与影响　在 360、390、768 像素的销售退货入库、其他入库、其他出库新增页，横滑前和滑到一半时，原销售订单、来源状态或备注的值出现在其他列标题下。390 像素宽时，其他出库的备注输入框位于横坐标 296，表头仍在 1080.5，横向滑到末端才恢复对齐，存在误录风险。
- 根因与修复　移动表格的公共样式将最后一个单元格当操作列固定到右边，可拖动的单据表头却正常横向滚动。现仅在不超过 768 像素、含动态明细列的移动单据表格中，让末数据列跟随原表头移动。保留 actions、action-col、普通列表及桌面规则，未改后端、权限、列偏好、业务数据和库存。
- 同类点已排查　追溯 1282f7de9、f36f8bc10、BUG-2026-12-20-020 和相关台账。检索 wms-mobile-table、wms-entry-grid、wms-detail-column-table、data-sheet-lines、lockedColumns 与通用样式测试。核对出入库、采购申请、采购订单、销售订单、售后出库、物料列表、报表和页面初始化。专属样式对无明细标记的列表和操作列不生效。原生 Android、AI、导出、打印未找到同一选择器。
- 回归与反例　test_detail_header_layout.py 用同一套选择器约束数据列与操作列。df90207d1 上 3 类新增页均在横滑起点、半程失败，补丁后 360、390、768、769、1440 各轮对齐，能触控输入备注且只改首行。隔离撤回 custom.css 保留测试，原断言及三页均再现缺陷，恢复后静态 3 例及三种窄屏 9 组全部通过。
- 集成回归　17 份仓库测试原 161 例，受保护 Windows 环境叠加两件后 162 例全过，含新增回归。另有 5 份原始快照夹具 6 例。在 25 类原单与 24 个相应新增页上实测 Chrome 触控，360、390、768 共 147 组，2,037 个栏目控件中心、1,223 个完整可见按钮中心和 750 个可比表格单元格未见偏差。未将裁切控件算入可点数量。
- 生效确认　待确认。静态资源需部署后刷新并复验。见专项 browser/approval022.json、browser/022-scroll.csv 和 browser/touch022/receipt.json，未做生产操作。

### BUG-2026-12-20-021: 采购部分退货时净入金额合计与逐行明细及 Excel 不一致

- 复现与影响　采购入库两笔在两种库位模式下分别退掉部分数量。净余各 0.4、单价 1.01 时，明细各 0.40，汇总为 0.81。净余各 0.5、单价 2.25 时，明细各 1.12，汇总为 2.25。合成库 1,000 和 10,000 行含 5% 退货时差额分别为 0.20、2.00。未核查现场单据。
- 根因与修复　_sql_paged_purchase_in_detail_report 将原始乘积在数据库先相加再舍入。按完整过滤结果，退货和含分位尾差的历史行复用 compute_purchase_in_line_metrics，按原明细口径计算到分再汇总，普通行仍在 SQL 按单位合并。数量仍取原聚合表达式。关价时不对金额做聚合，映射明细时不解析价格；无退货及已全退的汇总不依赖单价，部分退货单价异常时不得猜价。未改原单、过账、权限、单价显示、金额舍入规则或历史数据。
- 同类点已排查　核查 BUG-2026-12-09-004、purchase_in_detail、net_amt_expr、指标函数、report 路由、打印预览、导出和采购执行、通用入出库明细等消费点，检查 H5、Android、AI、报表脚本和通用测试。此处净额表达式另用于排序，排序规则保留。未找到另一处重复实现此报表净额汇总的写入口。合成四仓、两模式五类明细另做跨页与导出对照。
- 反证与复验　.394 正式 CI 的 44 项相邻测试通过。新增跨仓、全仓、分页和 Excel 的 4 项测试与 2 项大样本先在 .394 失败。初版额外复核发现异常旧价会影响无关页，已隔离。加入开价与关价历史异常价，保留测试撤回本项两处源代码，8 项中 7 项再次失败、开价原对照通过。修复并恢复后各 51 项通过，另 2 项原 Linux 场景在 Windows 按条件跳过，须以目标 Linux CI 验收。证据见 output/工程债治理95分专项_20261220/quality/receipt-cycles.csv、receipt-timings.csv。
- 生效确认　待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-20-024: 中文工作目录下打包及钩子核验按本机代码页误读 Git 路径

- 场景和影响　Windows Python 3.11 在默认代码页 cp936 的独立进程中，Git 返回的 UTF-8 中文根路径及绝对 hooksPath 不能按本机编码解码，打包准备被拒绝，钩子核验也不能正确完成。旧控制台重定向还可能在显示状态符号时报 UnicodeEncodeError。真实 UTF-8 进程为正常对照。
- 修复　打包准备和钩子路径查询按 UTF-8 读取 Git 文本，仓库识别只使用退出码。控制台不支持的状态字符在脚本入口以转义形式输出。保留实际路径、执行位、既有目录拒绝、已提交文件过滤及受保护文件校验。
- 同类点已排查　复查 BUG-2026-09-29-001 和 11 月 Windows 打包记录，检索 show-toplevel、配置读取、钩子安装、发布、prepare_sources 和 Windows 原生测试。shell 钩子直接消费命令结果，发布脚本读取的 HEAD 为十六进制。未找到业务界面、移动端、AI、库存及报表读同一 Git 路径的入口。
- 复验　首轮 Linux 台账和分片证据见 50632706160，相关模块原 28 项通过、6 项 Windows 条件跳过。两处新回归在隔离副本均先失败，修复后 5 项通过，撤回后仅新增 2 项再次失败，恢复后 5 项通过。合成 Git 仓库实测 cp936 和 UTF-8 四个组合，修复与恢复通过，撤回仅 cp936 两项失败。保留独立命令行检查、中文路径与两种编码实测记录。
- 生效确认　待确认。证据见 output/工程债治理95分专项_20261220/quality/locale-paths，最终 CI 单独核验。本项不触及生产服务。

### BUG-2026-12-20-023: 关价旧页给调拨草稿追加同物料，库存足够仍误报明细变化

- **日期** 2026-12-20。首次候选 `78f62a19e7e6dfbaccdf66a4d763db9d9d23f0db`。正式 WMS CI 50632706160 分片 3 发现 `test_transfer_draft_entry_cumulative_stock[17-save]` 失败，该候选未验收。
- **根因与影响** 009 把关价旧页的每个同物料提交行都指向唯一的同一旧行。原草稿 7，继续新增 10，调出仓有 17。库存累计校验正确，但第二次取已认领的原行时返回 409，合法更新无法保存。新页显式行号及开价不走此回退。
- **修复** `app/routes/transfer.py` 仍逐物料累计调出仓可用量。老请求无任何行号时只在本单唯一同料旧行中匹配，一对一改量保留原价，多行中只有唯一原数量行可继承原价、原金额（含零），追加行按档案价计算。无唯一对应或旧行不唯一时提示刷新。显式行号仍拒绝重复、异单，换料与新行走正常取价。未改库存写入、完成、反提交或历史数据。
- **同类点已排查** 查 009、既有调拨累计扣减回归、整单保存及增行、批量、编辑、共享表单、BOM 旧页、H5、Android、AI、脚本和通用表单契约。旧页按物料重复认领原行的路径仅见调拨整单。BOM 已按物料、单位和精确用量识别。开关价、原行归属、越仓、库位、库存不足及提交失败回滚分别保留原断言。
- **回归** Windows 隔离内存库复现 17-save。新增 `test_quantity_transfer_legacy_append_same_material` 的 7 个参数场景，覆盖追加、倒序、插行、零价、累计不足、重复和无法唯一对应。基线含新增回归共 4 失败、57 通过，修复 61 通过。仅撤销本次路由后原 4 项再次失败，恢复后含相邻 14 个模块 162 项通过。另 141 个纯前端请求契约在 LPAC 内受 Windows EPERM 限制，使用原脚本自带禁网 Node VM 独立复验 141 项通过。证据见 `roles/调拨追加R8对照.csv`。
- **生效确认** 待确认。按纠正提交的正式 CI 及获授权后的上线核验分别记录。

### BUG-2026-12-21-001: 单据工具栏重复、菜单裁剪及旧入口和子页动作归属错误

- 复现与影响：2ca218a37 隔离样本共复现 70 组同名线索。采购入库、领料等单据在后台激活和展开菜单时发生重复，991 与 1561 像素菜单存在不可点项。盘点、工单领料和委外新增存在旧址漏挂，销售设备、订单变更或入库下推会误带整单操作，历史退货核对和只读期初查询误套表单。
- 根因与修复：原页面和全局脚本各自生成按钮，隐藏页通过尺寸猜测入口是否存在。模块路径只匹配前缀，旧址及同址的权限分支未统一。单据壳挂载原生动作，按可用宽度折叠，统一栏目入口并保留目标表。严格匹配完整路由，分清整单、列表及子操作；保留库存调整来源锁、盘点草稿、显示权限和原回执。修正空状态重复新增、报表及卡片对象名称、模板与工作台布局、手机导航和扫码清单文案。
- 同类点已排查：按实际路由表比对 GET 入口与模块、别名、权限和真实渲染的表单，含委外斜线地址、退货 review 与期初只读分支。采购账号拒绝录入时的 403 说明页停用整单操作，反向检查模板复用与路由登记。另查列表预设、手工新增、翻单、H5 跳转、扫描清单和多表栏目。未变更服务端业务规则、数据库结构及生产数据。
- 回归入口：tests/test_document_toolbar_registry.py 联动 tests/document_toolbar_routes.cjs、tests/test_unified_document_workspace.py、tests/test_document_toolbar_targets.py、tests/test_field_settings_toolbar.py、tests/test_document_scope_20261218.py、tests/test_page_actions_20261220.py、tests/test_compact_list_actions_20261220.py、tests/test_mobile_toolbar_context.py。tests/material_browser_check.cjs 使用 tests/document_toolbar_check.cjs 检查宽度和点击命中，另有 tests/document_toolbar_lifecycle_browser.py。空结果用例改为严格要求唯一且目标正确的新增入口，以及无重复按钮的引导信息。
- 生效确认：2026.12.397 本地候选已复查，合入 96e2ef5fe 后以 2026.12.399 送验。针对 CI 发现的打印脚本归属、样式覆盖和旧断言，改用外部脚本与主题变量，逐项核验真实列数、单元格映射、操作顺序及台账状态，2026.12.400 重新送验。2026-12-20 的 008 条目归属恢复预检，工具栏使用本编号。手机和实物打印由用户确认通过。现场独立使用、全量业务验收及目标提交 CI 待核，未部署。

### BUG-2026-12-21-002: 报表栏目设置缺少表头，异步加载空结果未恢复个人明细布局

- 触发与根因　收发存汇总表等报表只显示「栏目」。共用脚本直接排除 report，异步表首屏暂无列时也跳过了明细监听。日期组件分离了可见输入框与实际条件，批次列开关误拦已有的历史批次筛选。
- 修复　2026.12.401 复用区域设置，按账号、角色和报表路径保存表头，按原表键保存明细。只识别查询区已有的带标签条件，仓库、必填和固定项锁定。保留日期控件、复选框、搜索引用及提交值，异步空结果也恢复明细。分组表只允许移动表头条件。无查询区的客户排行显示空表头提示。
- 同类点已排查　对照 BUG-2026-12-20-005、报表目录、采购与移动菜单、独立销售表、库存查询、合同履约、库存健康及补货分析、动态列与测试消费者。目录和图表页无结果表，打印、导出、原生 Android 和 AI 工具不读取本弹窗偏好。不改查询、权限、数量、库存或单据。
- 回归　基线 96e2ef5fe，17 个模块 312 通过、3 项仅 Linux 集成。同步 4f4518743 后复用多表切换，表头共用草稿并只写一次，明细独立，取消均不落盘。隔离测试含临时页面采集 321 通过、3 项仅 Linux 集成。沿用 692fd9599 工具栏更正并补齐本条台账的独立状态断言，历史基线不变。新表头与空结果回归在隔离副本切回旧脚本后失败，恢复后通过。批次开关关闭时仍可设置页面已有的筛选，明细列继续受限。离线 Chrome 使用隔离 Flask 合成响应，40 个页面、42 张表核对页签及字段，实测月报保存、刷新、取消、重置、销售多表共享、分组表限制和 390 像素库存台账。未做真机或实物打印。
- 生效确认　待确认。目标提交 CI 与生产部署分别核实。

### BUG-2026-12-21-003: AI 助手呆料与到货问句退回通用帮助或 429，部分分析和工作台失真

- 触发与根因　“仓库现在多少物料是呆料”缺少正式报表适配。“今天有到电线”未覆盖口语与部分名称规格，实收与预计到货混淆。意图失败后聊天可能再次请求，旧 429 信息不足以确定上游原因。单品查量未指定仓库时只显示默认仓造成误判，部分分析按位置文本混仓，催交未统一按行，工作台吞错显示为零，附件静默裁剪和盘点知识过期。
- 修复　2026.12.402，WMS-AI-THINK-001-FIX-REPORTS。沿用报表、权限和确认边界，区分全仓与逐仓去重、净领与完工，增加本地读路由、条件追问、报表目录、采购待收及 SO/WO 摘要。单品结存显示启用仓合计与分布，整仓明细核对仓名和物料条件，提供可复核的库存查询链接，指定仓和领用判断仍隔离。按使用人要求在已配置模式下优先 API，保留用户原话及本对话短追问，按最终要求移除旧规则接管和猜测制单，含欠额在内的错误明示，抑制同请求聊天重发，流式中断提示。同步工作台、附件、知识与高危动词识别。
- 同类点已排查　核对 PC 和手机 JSON/SSE、原生语音、工作台、模型提供方、报表和测试消费者。沿用 BUG-2026-12-18-022 长回复与既有单据确认，业务单据、库存写入口、正常报表分页、导出打印和权限矩阵不变。普通报表仍须指定仓库，AI 报表预览不代替原报表导出。覆盖范围见 docs/audit/2026-12-21-ai-business-read.md。
- 回归　隔离基线 917cb0cfc，885 项及 67 子项通过。保留新测试回退实现时 20 项失败，其中 2 项缺少新增辅助函数，另行模拟额度不足在 JSON/SSE 均复现 2 次请求。合成业务开发集原 153/400，首轮候选 400/400，留出 100/100。该结果不作综合评分。另在变更前复现三项单品跨仓漏查和两项意图解析被跳过，按新要求分别验证模拟 API 成功、欠额及非欠额失败，保留明确离线和权限保护测试。普通聊天已解析意图但回答超时会继续本地分派并再次请求，已单独复现并改为立即提示。补充仓名别称、原话追问及无效仓库兼容验证。隔离 Chrome 回放合成 Flask 流，核对 1366 与 390 像素下的呆滞、追问、采购收货、交期、铜排、模拟欠额及限流。首个提交复验同一批 53 文件 885 项及 67 子项、另 117 项（含 34 项专项与 1 项浏览器回放数据采集）及 12 组 500 条合成题均通过。项目静态检查、全量 A11 和 AI 台账一致性通过。
- 远端回归　8f63bceaa 的 CI 发现普通接口离线显式查询 SOP 时遗漏知识库出处，呆滞明细估值迁移后没有保留原金额舍入调用，以及新增编号未在月度统计测试单独登记。按原脚本在隔离副本复现知识库故障。显式查询 SOP 沿用授权知识库，离线组合分析按报表展示滞销明细及来源，API 错误仍由入口直接返回。仅 AI 呆滞明细按原 round_money_product 逐行估值，保留正式报表和 ABC 判断原值。单独登记本编号，不改历史计数和金额断言。修正 22ae427ce 在隔离环境 248 项及 15 子项通过，500 条合成题复验通过，随候选 2026.12.403 统一推送。
- 生效确认　待确认。生产、真实模型、手机真机及全报表逐项对照尚未验收。

### BUG-2026-12-21-004: Android 查库存首次选仓与清空输入自动加载整仓列表

- 根因与影响　查库存页在仓库就绪且尚未加载时自动查询，清空按钮和删空后的防抖也会查整仓首 50 条。扫码前后容易把无关行当作查询结果，并增加请求。
- 修复　Android 3.10.12（138）。首屏和清空保持空列表，取消过期请求，仅非空输入触发防抖。主动空条件查询、筛选排序、分页、按仓刷新和扫码精确查询保留。
- 同类点已排查　复核 BUG-2026-12-03-035、原生首页和识物跳转、共享 ScanViewModel、相机解码、移动网页、服务端物料精确查询、报表、标签打印、导入导出及静态测试。自动请求出自原生查库存页，未改二维码、业务接口、单据、库存、仓库口径及权限。连接超时与现场误读尚无共同根因证据。
- 回归　基线 1c9fe3fc4。新增源码回归在旧实现和隔离回退副本均失败，恢复后通过。NativeStockQueryRequestTest 覆盖打开、输入与清空、选仓后显式查询、失败重查及扫码仅查单品。Windows 隔离环境的 Git 祖先复用测试无法打开 /dev/null，另有 Linux 专属用例，交对应 CI 核验。
- 生效确认　待确认。须核对目标 CI、手机版本、实物扫码和现场网络。

### BUG-2026-12-21-005: AI 查询推理耗尽预算误报无有效意图，代理无可用账号只显示通用 503

- 关联 WMS-AI-THINK-001-FIX-INTENT，候选 2026.12.405。
- 根因与影响　整仓明细原句实测 HTTP 200，2048 个输出令牌全用于推理，正文为空。提示重复且同时要求删除和保留仓名后缀。接口没有区分截断和无效格式，另有代理明确无可用账号被当成一般故障。
- 修复　原话及最近用户上下文仍交给指定 API。每种意图只说明一次，保留完整仓名。截断时不执行残留指令，提示输出上限。代理无可用账号单独提示且不自动重试，不以规则代答。供应商送货原有意图与白名单对齐，检查仓库查询权限、供应商原文和天数。
- 同类点已排查　核对网页 JSON、SSE、手机语音意图、附件、设置测试、对话重试和已有供应商查询执行点。复用统一模型入口，不改打印、导入导出、报表、库存写入、人工确认及 Android 客户端。高档模型最大输出沿用管理参数，调整为 4096 时仍可能因上游繁忙或推理过长失败。
- 回归　基线 3e660050b，隔离环境受影响模块 287 项通过。tests/test_ai_business_read_1221.py 新增普通和流式截断、空正文、无可用账号、整仓及供应商参数用例。正式验收以隔离复测、目标 CI 和生产回执分别记录。
- 生效确认　待确认。生产需重启 WMS 服务生效，代理可用性另行核查。

### BUG-2026-12-21-006: Android 更新优先连接 GitHub 导致可直连仓库时仍长时间等待

- 根因与影响　检查版本先查 GitHub 静态通道与 API，下载 APK 也先走 GitHub。传输慢但未中断时无法及时使用可用的仓库服务器。
- 修复　Android 3.10.13（139）优先 gd2026.top 的稳定通道和按摘要寻址的 APK。传输失败保留 GitHub 静态记录、API 和固定发行文件回退。镜像尚未完成同步时继续提供上一稳定版。
- 同类点已排查　对照 BUG-2026-12-03-033 与 BUG-2026-11-15-008。自动和手动检查共用同一下载客户端，网页与手动下载已直连仓库。发布脚本负责从源站同步，不能改为回读镜像。保持重试、无业务凭据、禁止镜像跳转、稳定标签与提交身份、长度与摘要、证书签名校验及安装保护。库存和单据处理不变。
- 回归　更新通道和发布测试基线 28 项通过，新增顺序断言在旧实现失败，修复后 29 项通过。Android 用例覆盖主站成功不访问 GitHub、503 回退、超时重试、校验拒绝及失败保留原包。
- 生效确认　待确认。需核对精确目标 CI、正式域名 APK 与安装版本。既有手机安装新版后下次更新才采用新顺序。
### BUG-2026-12-20-028: 调拨及普通 BOM 本地草稿跨价格状态恢复后，保留行沿用被删行单价
- **根因与影响** 同料两行分别为零价、29.42，关价删除第一行再切开价。原单后台版本未变化时，编辑页使用相同本地草稿键。恢复时第二行按位置填入第一个控件，草稿没有单价字段，行号已指向第二行而价格可能仍为第一行。旧版调拨草稿还可能没有行号。该现象在隔离浏览器进入保存前的明细中核对，没有据此认定生产账已写错。
- **修复** 原单表格只为调拨、普通 BOM 使用 v2 草稿作用域，并按本次页面实际生成单价列的状态区分。保留账号、角色、标签页、来源及原单版本检查。新页不自动读取、不迁移或清除旧键及另一状态的草稿。同状态同版本仍需操作人手动恢复。升级前如有未提交编辑，应先核对或保留原内容。生产需重启 WMS 服务生效。
- **同类点已排查** 盘点和领料申请不生成价格输入框，作用域与原有值保持一致。出库模板已有仅数量草稿分隔。另沿入库、售后出库、采购、销售和委外表单的行快照和草稿接口复查，详见专项验证记录。移动 Web 共用相同原单模板。原生 App、AI、打印和导入导出接口不直接读取该浏览器 localStorage 键。
- **回归** 现有 Node 草稿锁在修改前通过。加入实际模板绑定、旧调拨无行号、两种显示状态双向拒绝、同态删首行后保留第二行身份、新单与已存单以及相邻单据校验。原实现失败，修正后通过，隔离副本单独撤销模板再次失败，恢复后通过。Chrome 16 组实测覆盖调拨和普通 BOM 的同态恢复、跨态拦截、模拟旧键及不同账号键，开价恢复单价 29.42，关价不生成单价，保留行号 2。受保护 Windows 合成组改前 162/163、改后 163/164（增两行夹具），唯一失败均是受保护打印队列 503，原 .396 的 Linux 同节点已通过。新提交 CI 和现场生效另核。
- **生效确认** 待确认。仅隔离合成数据验证，未操作真实账号、单据和生产环境。生产需重启 WMS 服务生效。

### BUG-2026-12-20-025: 库存预警列表关价后仍在行属性下发参考单价

- **日期** 2026-12-20。参考提交 `08be4a4041b24d50e489820c0b9c2c93a961ea54`。生产需重启 WMS 服务生效。
- **根因与危害** `/alert` 可见物料所在的 `tr` 始终带有 `data-price`。即使没有价格列，关价后原始 HTML 仍携带参考价。在全局、甲仓和乙仓 3 种口径下用同一合成物料复现，八个现有角色关价均未通过原始响应检查，开价八个对照均通过。
- **修复** `app/templates/alert.html` 复用既有布尔开关 `price_dimension_enabled`，关闭时省略整个属性，开启时保留原值。未变更授权、库存、单据、预警或估价算法。
- **同类点已排查** 关联 009。对照共享单据、销售退货、物料档案与联想、导出打印、报表、移动预警、内嵌 JSON、隐藏输入和价格属性。补货脚本只读物料、供应商、库存、在途和建议量等信息，生成申请时后端仍从档案取价。检索索引及边界见 `roles/预警价格及同类项排查.md`。其他领域的开关切换与本地草稿另核。
- **回归** 同版 Linux 和 Windows 12 个既有模块各 107 通过。新增 `tests/test_inventory_alert_price_visibility.py` 八角色、两态，逐项检查全仓和两仓响应、非价格字段、库存与流水不变。补充移动预警和角色回包。修复 22 通过，仅撤销模板条件后同 8 个关价用例失败，恢复含相邻共 129 通过。隔离 Chrome 对管理员及采购员的两态页面逐份勾选并打开补货弹窗，建议量 40，明细无单价字段。四次模拟提交均拦截在浏览器内，无业务申请落地。见 `roles/预警价格R8对照.csv` 和 `roles/alert396-restore/alert-browser.json`。
- **生效确认** 待确认。按最终提交的正式 CI 与后续获授权的部署核验分别记录。

### BUG-2026-12-20-031: 采购、销售与售后单据恢复本地草稿时，保留行继承了被删除行的身份

- **根因与影响** 采购订单、采购申请、销售订单编辑和售后出库的撤销组件有业务行快照，本地草稿却按表格位置覆写输入值。合成订单含两行相同物料，首行和第二行单价不同。删首行后编辑备注并恢复，第二行的行号 2 变成首行的 1。采购订单第一行带来源采购申请，第二行无来源，错行会将保留行指回另一条来源。采购申请还会用当前物料名称覆盖原单名称。价格开关变化时旧表格结构也可能带回另一状态的价格。这是保存前的浏览器复现，未认定线上实际发生错账。
- **修复** 四张表单按价格模式隔离新版草稿。行身份只记录原单明细号，恢复时按本次服务端返回的原单行重新绑定，找不到的标识不继承旧位置的快照。采购申请的物料身份一致时回填原始只读名称、规格及单位。旧版本及另一个价格状态的草稿原文保留，新页不自动迁移或应用；切换前未提交的修改需先核对或保留。生产需重启 WMS 服务生效。
- **同类点已排查** 复核 11 个原单模板和通用草稿组件。调拨及普通 BOM 的跨模式恢复另见 028，销售订单空白行复活另见 032。盘点和领料申请保持既有单据模式，入库、出库保留各自的来源标识适配，委外等无此原单行快照的入口不改。Web 与移动浏览器共用模板；原生、AI、报表及打印接口不直接读这些草稿键。未修改后台业务规则、库存和来源绑定逻辑。
- **回归** 在只使用合成数据的 Windows 隔离组和 Chrome 回放验证。原模板 4 个适配器锁全部失败，修后通过。保留 032 只撤回本项后 4 例复现且 032 通过，恢复两项后全部通过。受保护环境三组基线 240 例、实测新组 245 例通过。Chrome 16 个原版反例复现，修后加入模拟旧键、异账号键后共 32 个场景通过，核对原单唯一行号、可见值与价格模式。
- **生效确认** 待确认。本地证据不代表目标提交 CI、生产生效或用户现场操作。生产需重启 WMS 服务生效。

### BUG-2026-12-20-032: 销售订单恢复草稿后，带默认数量的空白明细重新出现已删除物料

- **根因与影响** 销售表格的预留行带默认数量 1 和默认税率。两条业务明细删首行后，预留行仍会写入本地草稿。恢复组件只为有值的物料编码调用专用回填，空编码直接跳过，预留行所在位置保留了原第二行物料。原本应保留一行，恢复后成为两行。
- **修复** 仅在销售订单编辑表记录空编码状态。重载时清空该位置的旧物料编码、名称、规格和单位，不从旧行继承行号，保留实际录入的数量、备注等内容。生产需重启 WMS 服务生效。
- **同类点已排查** 复核销售新增和编辑、采购、售后、调拨及 BOM 表单的默认填充与恢复。已复现的跨价格模式和位置身份错误分别登记 028、031。原有业务默认数量、税率和未提交草稿保留原则不变，不操作真实业务数据。
- **回归** 关价和开价均用两行合成销售订单右键删除第一行、修改保留行备注并显式恢复。保留 031、只撤销本项后专门用例失败，其余 4 个身份用例保持通过；离线放回旧逻辑后又出现一条多余的相同物料。恢复两项后仅保留第 2 行。与 031 共用的 245 例联合验证通过。Chrome 复核两个模式的空白行号、编码、名称、规格、单位均为空，数量默认值仍为 1。
- **生效确认** 待确认。未进行生产发布、重启或实单处理。生产需重启 WMS 服务生效。

### BUG-2026-12-20-029: 调拨和 BOM 打开原单后切换显示价格，旧页面保存会改写原价

- **根因和危害** P1。关闭价格时读取已保存单据，页面按设置不携带价格。打开价格后用原签名只改备注，调拨单和 BOM 分别将原有 29.42、61.45 及零价改写为档案价 77.77。.394 相比 .396，调拨 29.42 与 BOM 61.45、零价这三组原本可保留，属本轮新增回归。调拨零价切换误写为两版共存问题，保持关价下的零价已在 .396 修正。原有版本校验包含操作者、单头和行，但未绑定现有单据打开时的价格模式。
- **修复** 在调拨和 BOM 既有单据版本中绑定页面价格模式，仅在两处整单保存时于原事务写锁内核验。两种切换及没有该标记的旧签名要求重新打开核对，返回 409 和 DOCUMENT_EDIT_CONFLICT。新增、下推、批量、完成命令和库存写入规则不变。未调整角色及价格授权。
- **同类点已排查** 检索单据签名、整单保存、采购、销售、售后、出入库、BOM、调拨、应用端、AI、导入导出及通用文档测试，核对同类草稿、空价及旧页取价机制。其他单族根据单独的真实请求证据处理。没有用全局拦截改变所有签名的用途。
- **回归** 关联 .396 Linux 46 个文件 892 节点。新增两类已保存单据、零价和非零、双向切换共 8 例，检查旧请求拒绝、原值不动、重新打开保存及库存不变。原实现与仅撤本项各 8 例失败，修复及恢复时均通过，同批调拨空值控制单列。原始 HTML 及业务 HTTP 见专项 roles/switch396 和 quality/price29/r8.csv。
- **生效确认** 恢复后 17 个文件 274 项通过、3 项跳过、0 失败，跳过未计通过。仅本地合成测试，正式目标 CI 与现场生效待确认。

### BUG-2026-12-20-030: 关价调拨只改备注时将历史空单价、空金额及行尾差重新计算

- **根因和危害** P1。调拨草稿整单按原行重建，遇到原空单价会取档案价，遇到原空金额重新计算。单行编辑会把空单价转零且覆盖原金额。在 .394 与 .396 整单的三组空值对照均复现。旧值未知不等于零或档案价，原金额还可能含历史尾差。
- **修复** 关闭价格且同料同量时，整单沿用原价、原额。原值为空显式传 SQL NULL，防止插入默认值写成零。单行原量未变时不动两个财务列。保留原行身份、唯一旧行识别、换料及改量重算和库存校验。未改历史数据、过账、权限及金额精度。
- **同类点已排查** 核对调拨整单及逐行修改、增行、批次导入、粘贴、BOM 历史成本、采购、售后、出入库、报表、移动、AI、脚本与既有金额保护。新行和主动改量走原有算法，未作为历史金额自动回填入口。关闭价格仍可录入新行单价的业务范围另列。
- **回归** 真实 SQL NULL、零、尾差，按有行号、旧页唯一匹配和单行表单共 18 个组合。旧实现及仅撤本项 16 例失败，2 个对照通过。修复及恢复时 18 例通过，草稿状态、备注和库存同时核验。证据见专项 quality/price29/baseline.csv、quality/price29/r8.csv 及原 XML。
- **生效确认** 恢复后 17 个文件 274 项通过、3 项跳过、0 失败，跳过未计通过。仅本地合成测试，正式目标 CI 与现场生效待确认。

### BUG-2026-12-20-026: 分享单据截短四位来源数量，长数值超出图片单元格

- **等级与现象** P1。销售按来源允许四位小数。PDF 和图片把 0.0001 套标成 0.00、1.235 标成 1.24。混合单位的合计仍按四位，导致明细与合计不符。大数值可能被截断。
- **根因与修复** 两种输出共用的数量格式固定两位，未按实际字体给单元格内长数字留足空间。复用现有 format_quantity，保持最少两位，按有效位展示至四位，并按单元格宽度换行。金额与单价继续按金额精度显示。无库存、权限、来源和存量写入变化。
- **同类点已排查** 查销售来源四位、普通库存两位及历史分享按单位汇总记录，检索入出库、分享下载、PDF 和图片实现、报表、打印、微信、AI、移动端、脚本及通用测试。此次调整两条实际生成路径，未修改录入上限。
- **回归** 正式 .396 基线 11 个模块 108 项通过。新增开关价和入出库两种文件共 8 个节点。隔离生成四轮各 32 个文件，旧版及仅撤本修复均有 24 个错误，修复及恢复均为零。校验文字、金额、几何边界与文件摘要。证据在专项目录 quality/share026/r8-audit.json 和 quality/share026-near/summary.json。
- **生效确认** 本地隔离回归，正式目标 CI 与生产生效待确认。

- **运行限制** 受保护 Windows 组与未修改 .396 对照，108 个原节点结果相同，其中 36 个受外部访问暂停限制未通过。新增 8 个节点均通过。没有为此解除隔离，原外发条件仍须在正式 CI 复核。

### BUG-2026-12-20-036: 同料入库恢复时串用原行号，跨价格开关的草稿混用

- **根因与影响** 采购入库、其他入库各有同料两行，首行零价，第二行 61.45。删除首行，保留第二行并只改备注后恢复本地草稿。原适配器恢复了来源和合同，却没有恢复入库明细号。开价、关价两种模式都实测浏览器提交明细 1 而非保留的 2。同一单据的草稿键也未区分价格模式。关价后写入的草稿可在开价时恢复为空价，反向可把旧价格写回隐藏控件。关价提交的拦截样本没有 price 字段，未据此推断已经改写历史金额。
- **修复** 入库新增、编辑使用版本化的价格模式草稿键，统一组件与原有本地后备路径同时分隔。随草稿记录行号，仅恢复属于本次打开原单的行，原有采购行来源与合同适配器不变。旧结构草稿保留原键，不自动删除或迁移。更新前请保留未完成的编辑，更新后核对原单再录。
- **同类点已排查** 核对 DocumentDraft 各接入表单、旧本地缓存、表单初始化、价格表头、原单回读和提交、销售退货跳转、出库原单及同类测试。产品入库沿用入库表单，销售退货走独立入口。销售出库和其他出库 16 组原版 Chrome 核验正常。调拨、BOM、采购订单、采购申请、销售订单、售后出库的同类实证分别见 028、031、032。过期开关的提交另查 035。浏览器缓存仅供页面交互，不改变后端授权、库存过账及价格规则。
- **回归** 原 .396 两个新增锁均失败。隔离仅撤入库模板，两锁再次失败，恢复后均通过。受保护原版 28 项通过、修复后 30 项通过，各有 3 个既有 Linux 专属跳过。新渲染的采购入库及其他入库页面 28 组 Chrome 复核通过，含同态、跨态、旧键、不同账号和实际提交内容拦截。实测见专项 browser/approval036.json 与 browser/草稿恢复复核.md。
- **生效确认** 待确认。生产需重启 WMS 服务生效。未操作生产账号、数据库或单据。

### BUG-2026-12-20-027: 销售和退货等分享件使用错误的标题、往来方及日期标签

- **等级与现象** P2。销售出库、采购退货等分享件固定写作领料单及领料部门，销售退货、产品入库沿用供应商，收件方可能误判单据用途。
- **根因与修复** PDF 和图片仅按出入方向拼接标题。复用原单打印标题及出库往来方规则，两种分享文件共用同一组标题、明细、往来方及日期。保留历史无类型入库标题和正常领料，未变更来源、权限、价格或库存。
- **同类点已排查** 检索出入库原单列表、打印、分享生成及下载、微信与移动调用、业务类型标签、台账、通用测试及脚本。两种文件入口均已修改。
- **回归** 在前一项数量精度修复上，按 8 种业务和 2 种文件、开关价双态各轮生成 32 份。原实现和仅回退标题修复各有 28 份不符，修复和恢复均为零。新增 16 个节点，逐份核对文件摘要。证据在专项目录 quality/share027full/r8-audit.json 和 quality/share027-near/summary.json。
- **生效确认** 本地隔离回归，正式目标 CI 与生产生效待确认。

- **运行限制** 受保护 Windows 组与未修改 .396 对照，108 个原节点结果相同，其中 36 个受外部访问暂停限制未通过。新增的 8 个数量及 16 个标题节点均通过，未解除隔离。原外发条件仍须在正式 CI 复核。

### BUG-2026-12-20-033: 切换价格显示后仍接受采购订单、销售订单和售后出库的旧页面

- **根因与危害** P1。编辑页在关价时提交空值或零，开价后服务端按新模式解释。使用实际签名修改备注，采购、销售原价 3.56789 被覆盖为档案价 77.77，销售税额从 0.52 变为 8.95，售后 3.5 变为零。两版均复现。售后保存并办理还可能直接完成过期单据。
- **修复** 复用 029 在现有单据签名里绑定打开时的价格模式。以单据类型匹配相应整单编辑接口，写事务内核对，模式变化或旧签名缺标记时返回 409。重新读取最新单据后可正常保存。不修改库存、权限、计算口径和历史记录。
- **同类点已排查** 检索单据守卫、表单提交、采购和销售来源、退货、报价、调拨、BOM、售后办理、移动和 AI 交互、导出及打印。调拨与 BOM 见 029，出入库单新建和原单另按 035 验证，草稿行号见 031、032。复制、下推、完成命令未作全局限制。
- **回归** .396 相邻 11 个模块共 275 节点通过。采购、销售、售后保存与售后保存并办理共 4 种动作，双向切换共 8 例，原版及仅撤本修复均复现，修复和恢复后全部通过，重新打开核对财务值、备注及库存。029 的 8 个旧页回归同跑。专项 quality/price33/r8.csv 和 roles/relred33/test-results.xml，原版组另 5 项属 035。
- **生效确认** 本地隔离验证，正式目标 CI 和生产生效待确认。

### BUG-2026-12-20-034: 采购入库选单在关价时仍向客户端发送单价及剩余金额

- **根因与危害** P1。候选列表前端按开关隐藏单价，后端仍向订单嵌套行和顶层行同时填入单价及剩余金额。两版管理、仓库、采购、财务四角色都能看到合成价 617.23。
- **修复** 后端按现有价格开关决定是否填入真实价款。关闭时保持既有数字字段类型，置零并返回价格状态供选单校验。响应与原页面开关不一致时提示重新打开，避免将占位零误作来源价格。保留搜索、分页、供应商、来源行、剩余数量及后端按采购来源取价规则。
- **同类点已排查** 检索采购单选择、采购入库、采购退货、销售退货、物料搜索、前端选单与下推、移动、AI、报表和导出及相邻断言。采购退货来源选择已遵循现有开关，物料维护保留既有授权。原单跨价保存按 035 单列。
- **回归** 原 .396 正式 7 模块 138 项通过。新增后端 4 角色覆盖页面 2、检索及按 ID 取单，双层行保留预占 3、余量 7、开价金额 4320.61 和原数据库值。两版原业务及只撤本修复均 4 例失败，修复及恢复通过。另有 Node 异步回包测试和离线 Chrome 四种页面与响应组合。实际权限及后端使用隔离合成数据。见专项 quality/lookup34/r8.csv、chrome2.json 和原始 XML。
- **生效确认** 本地补修，待新目标 CI、发布授权及后续现场确认。

### BUG-2026-12-20-035: 入出库整单页面在价格开关变化后仍按新规则解释旧单价

- **根因和影响** P1。页面按打开时的开关传单价或省略字段，保存端按此时的设置解读。采购及其他入库在关价页面转开价提交后，原采购价或历史价可能变为 0，其他出库原价 61.45 也可能被档案价 77.77 覆盖。新建与原单各自复现。.394 与 .396 各有 5 个取价错误，另外 19 个原请求对照通过。此前销售出库的单行身份检查只能覆盖一个方向。
- **修复** 对已有单据在原签名里绑定打开时的价格状态，在原有版本校验和写事务内检查。网页同时发送顶层布尔字段 prices_visible，整单接口核对当前取价状态。在处理行价前，状态不符即回滚并返回 409，通知重新打开单据。保留原始未标记客户端的计价方式、有效零价和旧售单行校验。不把客户端标记作为读取或写入价格的权限。切换前未升级且无原单签名的新建页无法和旧客户端区分，升级时需重新打开。
- **同类点已排查** 检索入出库原单、新建、保存并办理、采购选单与退货、普通领料、产品入库、销售退货独立按原出库取价、下推、移动、AI 草稿、导入、打印及报表。原调拨、BOM、采购、销售与售后旧页另见 029、033，入库草稿恢复见 036。权限、库存过账入口、审批口径和历史采购来源不变。
- **回归** 采购、其他和产品入库，销售、领料、其他与采购退货出库共七类。原版 56 个服务端对照中 26 项跨价应拒未拒，另 30 项通过。实际网页提交体缺标记两例独立失败。补齐后在隔离副本只撤本次修复，保留其他提交与新增测试，原 28 项均复现。恢复后核对旧 API、签名、库存、采购来源及预占，邻接 12 个原模块以 .396 正式 329 项为基线。恢复后合并 18 模块共 425 项通过，2 个出入库打印和导出集成节点按原有标记仅在 Linux 隔离 CI 运行，本地跳过。合成浏览器拦截 16 组实际提交体，开关与原页面一致，撤回后均缺标记。证据见专项 quality/io35-r8.csv、roles/035两版原件.csv、roles/receipt35-browser。
- **生效确认** 仅本地合成测试，目标正式 CI 与现场待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-21-011: 采购申请原单跨价格模式保存可将预估金额改为零

- **根因与危害** P1。关价时采购申请页面不取预估价，保存发送空字符串。若随后开价，整单保存按当前模式解析为空价默认 0，原预估价、行金额、单头总额会被改写，后续下推也可能引用错误金额。已有订单模式校验没有包括申请单。
- **修复** 将采购申请的整单编辑加入既有签名校验，在同一写事务内检测是否改变了价格开关。旧页过期时返回 409，重新打开后允许正常编辑。新建、下推、审核、导出、维护权限、历史金额和库存写入规则均不变。旧签名缺模式也须重新打开原单。
- **同类点已排查** 复核所有文档签名使用处、采购申请与采购订单、销售、领退料、售后、BOM、出入库、调拨、盘点调整、期初维护及委外加工费的读取与保存，追踪导入、下推、移动和 AI 草稿、报表打印路径。采购订单等见 2026-12-20 的 029、033 和 035。草稿行标识见 031。未把仅展示或独立授权维护的入口改成整单编辑。
- **回归** .396 的 16 个相邻模块基线 354 项通过。两种价格（3.56789 和合法零）、原数量 1.2345、原行金额及单头 9.99，分别验证同态保存和双向跨态重开。独立撤回时仅四个跨态请求重新失败，恢复后八个用例均通过并核对签名、申请人、原行身份与两仓库存。三版原始反例对照一致，恢复组共 20 模块 436 项与 12 个子测试通过。详见专项 quality/pr37/r8.csv。
- **生效确认** 仅本地合成环境，目标正式 CI、部署及现场待确认。

### BUG-2026-12-21-012: 调拨单行编辑保留历史数量、单价和金额

- **根因与危害** P1。单行更新先将原量统一取两位，开价时无条件重算金额。只改备注也会将旧量 1.2345 改为 1.23，空价、空金额、高精单价或原始尾差也会丢失。旧接口直接请求可复现，未证实当前调拨原单页面直接调用该接口。
- **修复** 对原量和同价使用已有浮点表示误差对照，未变更时保留原值。确实改量或开价明确改价才重新计算，零价与未传价区分。仍按调出仓和同物料全单需求校验，设备、权限、草稿和库存写入规则不变。
- **同类点已排查** 检查整单、单行和批量维护、移动接口、草稿下推、调拨原单与报表打印消费点。整单另见 2026-12-20 的 029、030，出库行及三种单行价格签名见 003、004。
- **回归** 管理员与仓管、开价和关价，覆盖历史未知值、合法零、1.99 尾差、原量高精度、同价回传和真实改量价。只撤调拨项时 17 项重新失败。 39 模块原基线 698 通过，三项恢复合验单批超时且未产出完整 XML，同一清单按五批重跑 42 模块 805 通过，两次均有 16 个 Linux 专用节点跳过。详见专项 quality/extra-r8.csv 和 extra-all.csv。
- **生效确认** 本地隔离合成环境已验证。新提交正式 CI、部署与现场待确认。

### BUG-2026-12-21-009: 出库单行备注与换料分别处理历史量价和新数量

- **根因与危害** P1。只改备注时也将原量、原价按录入精度取整，并重算行额和单头总额。关价请求带表格占位零时可将旧价清零。换料时先写新物料再读取单位，自动刷盘按新物料校验旧数量，导致合法改为 2 台被拒。省略数量时也可能返回笼统失败。
- **修复** 保持原物料且量价未变时沿用行值和单头总额，关价不采用占位价。变更物料后按新物料校验设备整数和普通精度，校验完同时写入物料与数量，真实变动重算。保留来源行换料限制、销售四位和采购退货可退量检查。
- **同类点已排查** 对照入出库、采购退货、销售来源、调拨三种单行接口和网页表格请求，复核整单、下推、移动和 AI 草稿、导入导出、报表与打印。入库同量保留对照通过。整单价格模式见 2026-12-20 的 035，单行跨态见 004。
- **回归** 核对历史单价 1.005、数量 1.2345、行头尾差、占位零、明确零价、来源预占和无效输入回滚。对照两种单位下省略数量、同量和改量换料。只撤出库项时 15 项重新失败。 39 模块原基线 698 通过，三项恢复合验单批超时且未产出完整 XML，同一清单按五批重跑 42 模块 805 通过，两次均有 16 个 Linux 专用节点跳过。详见专项 quality/extra-r8.csv 和 extra-all.csv。
- **生效确认** 本地隔离合成环境已验证。新提交正式 CI、部署与现场待确认。

### BUG-2026-12-21-010: 阻止入库、出库与调拨旧单行请求跨价格模式写入

- **根因与危害** P1。价格模式校验原先只匹配整单端点。单行共用原单签名却未核对价格模式，关价页转开价后，旧的占位零可能成为新价格。
- **修复** 将既有整单端点表扩为同一单据族可有多个编辑入口，加入三种单行更新。写事务内校验价格模式，不符或旧签名无标志时回滚并返回 409，提示重新打开。权限、来源、过账和既有整单校验不变。
- **同类点已排查** 检查签名及受保护端点全集、表格提交、原单、新单、旧链接和移动入口。整单见 2026-12-20 的 029、033、035 与 2026-12-21 的 005。关价同态及旧值保留另见 006、003。未修改仅展示、打印、导出或 AI 生成草稿接口。
- **回归** 10 个跨态失败在只撤该项时复现，恢复后通过，另验同态请求。核对单据、行身份、原金额、仓库流水与拒绝后重开。 39 模块原基线 698 通过，三项恢复合验单批超时且未产出完整 XML，同一清单按五批重跑 42 模块 805 通过，两次均有 16 个 Linux 专用节点跳过。详见专项 quality/line40-r8.csv 和 extra-all.csv。
- **生效确认** 本地隔离合成环境已验证。新提交正式 CI、部署与现场待确认。

### BUG-2026-12-21-007: 整单修改备注时重算入库、出库和调拨历史金额

- **根因与危害** 整单表格回填与保存对原单量价再次舍入，并按新数量重新计算旧金额。关价、含来源行和仓库调拨都可能受影响。
- **修复** 仅本单原行、同物料及原来源匹配时沿用未更改的值。区分缺失、零价和原值，整单未发生量价变化时保留原合计。主动改数量或单价时用十进制乘积重新计价。保留签名、设备、仓库、权限和库存事务检查。
- **同类点已排查** 核对采购入库、产品入库、其他入库、领料、销售出库、其他出库、调拨、原行与换料、行内及整单两种价格模式。新单及导入精度单列。
- **回归** 隔离合成库 lock0 70 项中 56 项复现，修复后覆盖 72 项原值与重算检查。浏览器 web3 通过六张合成单的改备注、提交与回读，原数量、单价、金额和库存流水均已核对。未读取生产数据作为样本。
- **生效确认** 本地隔离验证。生产需重启 WMS 服务生效。正式 CI、部署及现场待确认。

### BUG-2026-12-21-008: 新录及导入的数量、单价和金额精度不一致

- **根因与危害** 各入口分别用浮点截取、四位数量或原价乘积，部分只格式化显示。销售导入与手工订单口径不同，改价、下推和收货会产生预览与保存不一致的金额。给历史有尾量的原行套用新单精度还会改变预留和库存。
- **修复** 新录或导入先按十进制四舍五入到两位再计算金额，手工提示原值和结果。Excel、批贴与有尾数的销售和调拨复制先返回预览，确认同一组数值才写入。设备按原输入校验整数。历史销售、采购和领料核对原来源及数量，普通新增不开放历史精度，原单无业务变动不重算旧金额。
- **同类点已排查** 采购申请及订单、采购入库、销售报价、订单、出库与退货、领料、调拨、盘点、调整、物料、售后、BOM、工程总表、工单、委外、算料、H5、扫码接口、表格和导入。汇率、税率、损耗率不按数量换算。关联单的原数、归档值和库存核对的精度不做批量改写。Android 原生界面需单独审查发布，本提交不含 APK。
- **销售出库行内编辑** 合并回归发现单行自动保存会将超过余量的 4.0001 舍入为 4，未核对 3.12501 的舍入预览。沿用原来源和设备检查，核对原输入未超过来源余额、提示结果与服务器一致。页面按保存响应回填，旧来源保留精度。原拒绝断言和新预览用例见 test_inline_order_recorded_values.py。生产需重启 WMS 服务生效。
- **页面合计** 已提示舍入的数量按明细逐行计入底部合计，两笔 3.125 合计 6.26。输入中的数字和未改历史数量分开处理，服务端仍核对原输入。见 frontend_quantity_summary.cjs。
- **工单及委外复验** 原计划用量按四位入库，1.15 × 1.10 得 1.265，与两位领料不一致。多层展开先算足精度、合并相同物料，再四舍五入到 1.27。委外保留核销换算系数，同料跨成品汇总仅舍入一次。历史冻结记录不重写。回归见 test_work_order_material_plan_two_places。
- **回归** test_entry_decimal_review.py、test_stock_table_recorded_values.py、test_completed_inbound_quantity_runtime_20261113.py、test_flow_chain_20261214.py、test_quantity_input_rounding_runtime.py、test_mrp_batch3_20261210.py 等。合成失败基线含改价 2 × 1.005 得 2.01、未税单价 0.8938、过精度导入未经确认即保存；核对预览、取消、重发、金额、原行身份、设备、跨仓、过账和冲回。无生产数据样本。
- **生效确认** 本地隔离验证中。生产需重启 WMS 服务生效。目标提交 CI、部署及现场待确认。
- **2026-12-21 首次 CI 复验** 4a93305a 的 50800624988 检出五个失败。盘点负数交给原导入校验，保留逐行跳过和拒存规则。安全库存的下限预览按字段键区分，改标题也不能读错列。委外发料归零保留既有拒绝消息和回滚。采购入库未预览的高精度普通输入不得直接下推，有历史来源标记的仍按原数量和剩余上限校验。金额验证跟随实际入库赋值和共用金额函数，同时核新单计算与原单保留尾差。同类点已排查手工录入、选单、同类模板和导入消费点。保留现有断言及阈值扫描范围，补充改名、来源标记、超收、预览和历史金额回归。生效确认待目标 CI 和现场验证，生产需重启 WMS 服务生效。

### BUG-2026-12-21-013: 物料档案搜索沿用上次分类，候选缓存与维护、导入校验不一致

- **日期** 2026-12-21。生产需重启 WMS 服务生效。
- **影响与根因** 切换到子分类后，关键词表单继续携带分类编号，其他分类命中候选但列表空白。列表及导出按模式匹配百分号、下划线，默认启用筛选遗漏空状态旧档案。启停未清除候选，前端小表缓存可沿用五分钟，旧响应还能覆盖更新的候选。
- **搜索与缓存** 档案搜索表单在有关键词时回到全部分类和第一页，保留状态、库存、库位及排序。旧链接的显式分类和分类浏览仍支持子树。列表、导出使用字面包含查询及已有启用条件。物料维护成功后失效候选，新一次聚焦刷新本地小表，旧请求不得覆盖新池。单据选料仍排除停用物料。
- **维护与导入** 关价时隐藏两处单价输入，复制不带价，未提交单价的编辑保留原价。保留授权维护接口及期初计价。新增及编辑在上传前核验分类、单位、供应商、最高库存及有效期。修正预警控件、导入说明和动态属性，按弹窗关闭事件回填复制资料。旧标签地址转现有批量标签页。导入保留数字零，一次读入编码和判重字段，仅通过校验的行参加后续同批判重。SQL、建索引及清理工具补齐制表符。
- **同类点已排查** 检查物料档案、分类导航、候选接口、移动端与原生选料、入库与采购、BOM、领料、库存、合并、AI 判重、标签、归档、导出和通用测试消费点。未改库存写入、单据权限、生产数据及存量索引。已有同名索引不会被自动替换。上线前需在获授权的隔离库副本用新判据核对冲突，再决定旧索引升级与回退，禁止自动合并。
- **回归** `tests/test_material_fixes_20261221.py` 和 `tests/frontend_quick_select_lifecycle.cjs`。隔离回退 29 项中 25 项失败，4 项既有编辑上限检查通过。候选脚本旧版 2 项失败，修后 53 项通过。
- **验证** 基线 `31666d978` 的 86 文件 1190 通过、5 跳过、1 失败。修后专项 29 项通过，模块及相邻用例含重跑按 ID 去重后 1555 通过、5 跳过、1 失败，无新增失败。原图库脚本测试提取时漏了外提的转义函数，补齐真实依赖，图库与相关消费点复测 373 项全过。两版同一三物料打印队列用例均在断网暂停环境返回 503，模拟打印专用环境另验 3 项通过，Linux 浏览器 4 项与文件库删除并发 1 项未在本机运行。离线 Chrome 回放合成页面验证按钮、回车、候选跨分类搜索及关价编辑和复制。200 行存量下导入 10/100 行物料查询由 30/300 次降至各 1 次。WMS 静态规则、全量 A11、请求及指引检查通过。
- **补充验证** 首轮 CI 发现分页与导出链接漏传搜索范围，台账测试漏登记本条。分页与导出显式保留全部分类范围，导出端按同一规则处理残留分类。补登记独立状态断言，保留历史统计基线。新跨页用例与两项通用检查修前均失败，修后六个相关文件 124 通过、125 跳过。另查 A13 临时 Git 仓库测试，本机 LPAC 下修前修后均有 5 项失败，独立静态检查和提交门禁通过。生产需重启 WMS 服务生效。
- **生效确认** 待确认。未部署，生产数据、真机扫码和实物打印未验。

### BUG-2026-12-21-014: AI 限流被幂等缓存、输入与归属校验遗漏、查询故障误作空结果和清空失败丢失上下文

- 根因与影响　主助手先登记运行再限流，调试入口未共用计数。消息、确认和反馈入口校验分散，确认状态先读后改。查询层在异常后返回空集合或零，助手清空失败仍丢弃上下文。
- 修复　WMS-AI-THINK-001-FIX-CONTRACT。先检查已有回执及授权，新请求先限流再登记，流式运行按事件判错。统一字段、归属及反馈校验，确认与撤销按状态条件更新，限制接口清单，查询故障显式返回。前端保留失败时的对话，支持停止接收、查看任务、反馈与会话恢复。
- 同类点已排查　核对 PC 普通及流式入口、移动接口、设置测试、v2 工具及调试、报表查询、文档任务、消息回放和反馈消费端。库存数量、单据办理、打印、导入导出及人工确认边界不变。未改生产模型、代理、账号、历史回执或业务数据。
- 回归　见 tests/test_ai_contract_1221.py、tests/test_ai_shell_transport_runtime.py 和 docs/audit/2026-12-21-ai-contract.md。旧版清空失败时丢弃本地上下文的契约改为逐项检查原文保留。
- 复验　目标提交 b2a3d629 的 CI 发现路由直接包装应答，反馈枚举也先于资源归属判定。恢复处理器委托，回执封存前写入来源及任务，按类型、资源归属、枚举顺序校验。补测两版跨用户反馈，同类点已排查。
- 生效确认　2026-12-22 08:19（北京时间）由 Codex 核验。生产已重启至 2026.12.412，以 .405 为底，仅叠加通过验收的 AI 修复（c865e82353f3f7420301dd6ba890f87ecb989304），不含同期其他业务调整。复核线上前后端版本与 20 个候选应用文件，本机和公网健康检查均为 200，未登录访问首页及库存页跳转登录。未变更模型及代理配置，未执行数据库迁移。真实模型和登录态业务效果待现场确认。

### BUG-2026-12-22-001: Android 原生全面审计修复会话隔离、401 监听容错、登出竞态与工程加固

- **根因与影响** 原生 `ReportViewModel` 缺少会话 `generation` 隔离且仓库列表仅加载一次；`AuthViewModel` 将 `try/catch` 置于 401 `collect` 外侧，单次异常会终止后续监听；`ProfileScreen` 异步登出后立即跳转存在重登竞态；`NavGraph` 预填状态未绑定登录会话且存在重复无权限占位与组合期副作用；主源码存在 4 处 `!!`、33 处散落 `Gson()`、`apiServiceFor` 每次重建包装实例、`OfflineQueueManager` 更新门闩 1s 无限轮询、`AppDatabase` 未导出 schema JSON、`UpdateDownloadClient` 缺 `ATOMIC_MOVE` 回退、`MainActivity` 崩溃日志读取未限长。
- **修复** Android `3.10.14 (140)`（提交 `996f60e7d`）：① `ReportViewModel` 接入会话快照隔离与 `LocalDate`；② `AuthViewModel` 容错移入 `collect` 内部并支持 `logout(onComplete)`，`ProfileScreen` 等待登出完成再跳转；③ `NavGraph` 预填状态绑定会话、抽 `PermissionDeniedPlaceholder`、权限统一 `MobileCapabilities`、报表初始仓移入 `LaunchedEffect`；④ 清零全部 4 处 `!!` 与 33 处散落 `Gson()`（统一 `WmsGson`），`RetrofitClient.apiServiceFor` 按会话缓存；⑤ `OfflineQueueManager` 门闩指数退避并设上限 6 次；⑥ `AppDatabase` 开启 `exportSchema = true` 生成 v3 `3.json` 并清理冗余 SQL；⑦ `UpdateDownloadClient` 增加 `ATOMIC_MOVE` 回退、`MainActivity` 限制崩溃日志读取 64KB；⑧ 清理 `mutableIntStateOf`/`mutableFloatStateOf`、`ObsoleteSdkInt` 及 `ic_launcher.xml` 的 `monochrome`。
- **同类点已排查** 复核全部 17 个 ViewModel 会话感知状态、全工程 `!!`（`0`）、散落 `Gson()`（`0`）与网络客户端（仅 `RetrofitClient`/`UpdateDownloadClient`，零 `HttpURLConnection`/`WebView`）。三大文件（`WmsRepository`/`ScanViewModel`/`ScanScreens`）因 53 处存量 Python 源码契约测试绑定，本轮不做物理拆分，留待独立专项迁移。
- **回归** 新增 `AuditP0SessionIsolationTest`（`sdk = 31`）4/4 通过，联动 10 个核心回归单测类合计 102/102 通过；`:app:lintRelease` 0 errors / 3 warnings（较旧基线 20 warnings 大幅收敛）；`:app:compileReleaseKotlin` 通过；pre-commit 规则检查 0 违规。
- **生效确认** 待确认。待推送到 `main` 后验收目标 SHA 的 `Android APK Build`、`WMS CI`、`WMS AI Verification`、`Windows Portable Release` 及真机安装复验。

### BUG-2026-12-22-002: Pillow 13.0.0 新公告 GHSA-rr9w-vmjp-9cg9 无修复版阻塞 pip-audit 导致 Android v140 未晋升

- **根因与影响** `2026-12-22T00:26Z` 发布 `GHSA-rr9w-vmjp-9cg9`（`CVE-2026-137940`），`00:45Z` 同步入库 OSV，导致 `WMS CI #3012`（`schedule`）的 `pip-audit -r app/requirements.txt` 阻塞失败；受此影响，`android_update_release.py` 未将已通过 `#1047`/`#1048` 构建的 `v140` 晋升至 `gd2026.top`。PyPI 上 `Pillow` 最新版仍为 `13.0.0`（尚无修复版本，上游修复 PR `#10641`），且该漏洞仅影响 `ImageMath` 的 mode-`I` 整数除模。
- **修复** 依 `.github/workflows/ci.yml` 既定规则，仅显式添加 `--ignore-vuln GHSA-rr9w-vmjp-9cg9` 并注明理由与移除条件（保持 `pip-audit` 阻塞门禁不变）；同时将 Android 递增为 `3.10.15 (141)`（`app/version.py` 递增为 `2026.12.414`）以避开已占用的 `v140` 摘要并重新触发同 SHA 三绿自动晋升上线。
- **同类点已排查** 通过 OSV API 扫描 `app/requirements.txt` 全部 34 个钉版包，仅 `Pillow==13.0.0` 命中本条漏洞；全仓 `app/` 零调用 `ImageMath`；本地测试环境中的 `dnspython` 未钉版（PyPI 最新 `2.9.2` 已修复）。
- **回归** `b0461e8c7` 已实测 `Android APK Build #1049`、`WMS AI Verification #3307`、`lint-and-static`（含 `pip-audit`）及 15 个 WMS CI 分片全绿，仅 `test_ci_docs_mode_workflows.py` 锁定原 `ci.yml` payload 指纹。已按精确白名单核对单一 `--ignore-vuln GHSA-rr9w-vmjp-9cg9` 并保留原 hash，递增为 `3.10.16 (142)`（`app/version.py = 2026.12.415`）推送验收。
- **生效确认** 待确认。待 `gd2026.top/mobile/updates/channel.json` 指向 `android-mobile-stable-v142-*` 并核验 `Pillow` 新版发布后移除豁免。

### BUG-2026-12-22-003: 补货与追料混入其他仓库的供应且重复计入已下推申请

- **根因与影响** 库存按仓取值，预警与智能建议仍抵扣全仓供应。甲有 10、安全量 50，乙有 40 在途时甲的缺口被隐藏。智能建议曾计入已下推部分，工单追料也显示他仓申请。
- **修复** WMS-AI-THINK-001-FIX-SUPPLY。单仓复用到仓承诺与实际收货，未分仓供应仅计入全仓。复用采购执行的未下推余量，先按来源分配、再筛仓。预警申请保存所选仓，不回填历史。工单未转单数仅供参考。
- **同类点已排查** 预警净缺口、全仓提醒、智能报表及接口、请购候选、追料与物料试算。保留原有业务日、价格权限和人工确认。
- **回归** tests/test_replenishment_warehouse_1222.py 覆盖甲乙分仓、全仓、已下推、部分实收和无指定仓。相邻用例覆盖退货、草稿与工单。
- **生效确认** 2026.12.416 代码修复，目标 CI、部署及现场待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-22-004: 预警请购重试重复建单并遗漏数量精度确认

- **根因与影响** 每次点击更换请求标识，回执丢失后可重复建单。申请数量先转浮点并舍入，普通数量未确认，设备小数可能变成整台。批量预警设置也缺少原值确认。
- **修复** 每次新开窗口建立请求标识，同窗口重试沿用。保留原始输入，请购及批量设置预警值均按物料档案先验设备，再复用精度确认，确认内容变化需重审。申请、操作记录和回执一次提交。
- **同类点已排查** 网页请求层、数量确认、粘贴、复制、Excel、采购申请服务及移动端独立重试入口。保留旧调用签名及历史来源精度。
- **回归** tests/alert_replenishment_browser.py 在桌面、窄屏核验慢响应与重复点击、丢回执、主动新开、取消及重发。tests/test_replenishment_warehouse_1222.py 核验 3.125 舍入确认、非整台拒绝、冲突和回滚重试。
- **生效确认** 2026.12.416 代码修复，目标 CI、部署及现场待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-22-005: 采购及预警操作记录失败后单据仍已生效

- **根因与影响** 状态先提交、再写操作日志，遇日志错误会留下无记录的办结或删除。导入缺少逐单记录。
- **修复** 保存、审批与驳回、反审、完成、下推、关闭重开、复制、删除、导入和预警阈值在原事务内登记。批删沿用逐单提交，按单号和 ID 记录，不改变角色与审批规则。
- **同类点已排查** 采购申请、审批中心、采购订单、采购入库草稿、预警转单。采购行变更沿用同事务审计，外部通知发送独立核对。
- **回归** tests/test_purchase_log_1222.py 在两账号下对两个审批入口、删除和批删、Excel 导入与预警阈值注入日志错误，核对回滚和重试。tests/test_purchase_selection_feedback.py 将脚本改经标准输入传给 Node，消除 Windows 命令行长度限制，原断言不变。
- **生效确认** 2026.12.416 代码修复，目标 CI、部署及现场待确认。

### BUG-2026-12-22-006: 关闭库位后调拨双方错挂仍显示数量相符

- **根因与影响** 核对总量可被成对差错抵消，既有来源核对未包含双仓调拨。
- **修复** 在同一次账簿查询按单据、物料和仓库核对实际净额与调出、调入应有净额，兼顾整对缺失、反提交和历史待核。只读检查，不自动修账。
- **同类点已排查** 每日巡检、账簿摘要、仓库别名、库存总账及库位分布。其他单仓来源沿用原判据。
- **回归** tests/test_transfer_ledger_1222.py 覆盖库位开关、完成后冲回再完成、错向、错量、对漏、第三仓、旧仓不明及正常净额。
- **生效确认** 2026.12.416 代码修复，目标 CI、部署及现场待确认。

### BUG-2026-12-22-007: AI 追问丢失仓库与规格，空意图误报库存或成功

- **根因与影响** 模型取客户端历史，查询依赖内存，流式在结束后才绑定会话。重启后“60*10 铜排有多少”接“铜排仓呢”能丢失规格。重复“呆料”使“其中超过120天的呆料有哪些”重置为全仓。部分失败缺少外层状态，手机端收到失效会话仍可继续调用模型。
- **修复** WMS-AI-THINK-001-FIX-CONTEXT。指定会话按账号和入口从最近 20 条持久化消息取用户原话，模型最多带 3 条，每条不超过 500 字。未绑定的旧客户端兼容传入历史。成功写会话后、流结束前用 metadata 事件返回 conversation_id。延续明确呆料追问的仓库及天数。模型已配置而意图为空时终止查询，超时或回答为空标为失败。手机遇到他人或已归档会话时不调用模型，按 Android 的成功响应契约返回本人新会话编号并提示重新发送，防止客户端一直持有失效编号。
- **同类点已排查** JSON、SSE、手机 API、网页恢复、Android 传参、只读报表与 AI 运行记录。历史不能替代本轮草稿指令。无库存、账务、单据写入规则或打印、导入导出变更，不改模型或反代配置。
- **回归** 旧版隔离基线 398 项通过，保留最终用例回退至 .416 后 17 项失败。500 条合成业务题通过，隔离 Chrome 在 1366 和 390 像素各回放 7 轮合成问答，确认编号、报表仓库和模型失败提示。未接外部模型。tests/test_ai_context_1222.py、tests/test_ai_assistant_mobile_001_chat_endpoint.py、tests/test_ai_safe_http_20261108.py 覆盖冷缓存、错历史、首轮事件、账号及异常。流式独立测试载入真实依赖，保留原断言。
- **生效确认** 2026-12-22 11:51，Codex 核对 2026.12.417（995b23447）。目标 CI 通过，WMS-Warehouse 重启后单一监听、前后端版本和程序文件校验通过。未调用真实模型，现场回答待验证。

### BUG-2026-12-22-008: 助手目录多算收发存子视图，相似报表标题误跳

- **根因与影响** 助手遍历所有报表定义，把按任意日期查询的物料收发存子视图也算作独立卡片。按定义顺序匹配短标题时，采购入库明细表能误跳入库明细表。不含“报表”两字的正式标题会漏识别。
- **修复** WMS-AI-THINK-001-FIX-CATALOG。按 REPORT_TYPE_ORDER、报表可见性和价格开关列出入口。点名打开时先识别完整标题再校验，不向无权限用户推荐同名短标题，保留按月和任意日期两个独立链接。
- **同类点已排查** 核对正式报表目录、页面标签、隐藏列表、助手共用入口、权限和价格开关。仅调整助手导航，不改报表数据、库存、导出、打印及单据规则。
- **回归** tests/test_ai_report_center_1222.py 对照六种角色的实际报表中心卡片，检查相似名称、直接打开、普通与流式入口。与呆料报表、计价权限和多仓查询相邻回归。
- **生效确认** 2026-12-22 11:51，Codex 核对 2026.12.417（995b23447）。目标 CI 通过，WMS-Warehouse 重启后单一监听、前后端版本和程序文件校验通过。未调用真实模型，现场回答待验证。

### BUG-2026-12-22-009: 呆料品类与天数混查放宽范围、换仓追问丢条件、待到货日期冲突及闲聊误分类

- **根因与影响** 带天数时跳过品类检索，名称带品牌时颜色和规格条件未能匹配。单独问“成品仓B呢”会切换到普通库存。多交期只检查部分采购表述。模型把实际到货或呆料数量归作闲聊时可能直接给出无依据的回答。
- **修复** WMS-AI-THINK-001-FIX-FILTER。复用档案属性匹配与呆滞报表，延续仓库、物料与天数。多日期待收提示分别查询。模型已成功分类时，对明确的到货和呆料数量问题按原权限查账。未改模型故障处理、业务单据、报表公式和库存。
- **同类点已排查** 检索 app、tests、scripts 的业务读入口、库存追问、日期解析和物料匹配，核对网页 JSON、SSE、手机共享助手路径、独立语音意图、报表和消息历史。未改移动端传输、导入导出或打印。
- **回归** 隔离基线 299 项通过。tests/test_ai_filters_1222.py 在 .417 复现 20 项失败，另有 1 项原已通过。目标回归、静态检查、浏览器及 CI 见 AI 完成记录。合成测试不能证明真实模型准确率。
- **生效确认** 2026-12-22 14:19，Codex 核实 2026.12.418（fa1889930）目标 CI、WMS-Warehouse 重启、单一监听、前后端身份及文件校验通过。未连接真实模型，现场问答待验。

### BUG-2026-12-22-010: 单实例切换时手机扫码查询遇到 502 后无法自行恢复

- **根因与影响** 12 月 22 日 11:38:19 至 11:39:10 从 .412 切换到 .416。切换前无连接不代表现场停工。11:38:33 至 11:38:58 反代连接 8080 被拒，安卓 14 次 GET 失败，涉及仓库、个人资料、供应商、部门、员工。11:39:10 仓库请求返回 200。11:39:30 有一笔入库 POST 返回 200，未读取业务数据，不能据此认定过账。12 月 21 日另有物料和库存查询各一次同类 502。
- **修复** 仓库、个人资料、供应商、部门、员工、物料详情、库存查询、盘点单和库位读取仅对 GET 502 最多重试四次，间隔 2、5、12、23 秒，切换会话或取消时停止。持续失败提示稍后重试。保留原仓库及请求参数，不对写入追加重试。
- **同类点已排查** 扫码入出库、库存、盘点、首页和共用基础资料、Retrofit 会话、原生入库与离线队列、服务端幂等回执、反代及生产切换记录。网页、AI、报表、导入导出、打印和业务数据写入规则未改。回滚手册补充停服前核实手机现场作业。服务端单实例中断仍存在，长时间中断仍可能失败。
- **回归** MobileAudit20261206FixTest 模拟 502 后恢复、持续失败、账号变更、400 不重试、502/504 入库携带原请求键且不额外提交。旧版首次查询即失败。以 995b23447 为基线，原 932 项通过。隔离回退保留最终用例，3 项查询保护与 2 项更新保护均按预期失败。修改后离线 testReleaseUnitTest 937 项通过，0 失败、0 跳过。项目规则检查 0 违规。
- **生效确认** 仅本地验证，未推送、未发布、未重启或更改生产配置，真机与实际入库结果待核实。未调整历史单据。

### BUG-2026-12-22-011: 单实例计划切换时新作业仍会进入即将停机的 WMS

- **根因与影响** 关联 BUG-2026-12-22-010。12 月 22 日 11:38 现场切换时网关无法连接后台，14 次手机查询收到 502。手机和电脑共用该后台。只在切换前检查连接数，无法阻止检查之后到达的请求。旧模板没有维护入口，客户端也无法区分计划维护和普通 503。
- **修复** 本地 Nginx 模板使用独占维护标记阻止新业务，返回 503 和维护提示，禁止代理重放，健康检查保留真实结果。部署手册要求先确认停工、验证入口受控、等在途业务结束，后台健康后才撤除标记。安卓指定 GET 和首页遇 502 最多等待 42 秒，遇明确标记的维护最多等待 60 秒，另计请求耗时。切换会话后停止，不给写入增加重试。
- **同类点已排查** 网关、健康探测、后台直连、手机与桌面业务入口、扫码基础资料、首页、入库提交、原请求号及离线补传。未调整单据、库存、权限、打印、导入导出或 AI。配置不覆盖独立的下载镜像。无标记的意外中断仍可能出现 502。
- **回归** 对 3e567cc93 隔离副本保留最终测试，旧模板维护时查询仍为 200，MobileAudit20261206FixTest 两项维护用例失败。修改后用独立 Nginx 和模拟后台确认在途 POST 仅一次、新 GET 和 POST 暂停、普通 503 不变、停服时探测 502、恢复后解除维护。手机模拟维护超过 50 秒后恢复，持续失败有上限，入库保留原请求编号。
- **生效确认** 2026-12-22 仅本地测试。未改线上网关，未操作生产服务或单据。实际配置须另行授权合并，切换时须人工执行维护流程。远端 CI、实际签名包和真机待验证。

### BUG-2026-12-22-012: 安卓图片与重定向未复用业务接口的公网传输检查

- **根因与影响** 业务接口调用协议检查时要求 API 标记。图片与跳转也使用共享客户端，但没有该标记，可能允许公网 HTTP 图片。此问题与服务切换导致的 502 独立。另有启动图标路径重复限定最低 Android 版本的静态检查提示。
- **修复** 图片首跳与后续跳转复用现有协议检查，保留原同源及会话限制。按使用人选择保留现有全部内网 HTTP 和用户安装的 CA，不更改系统网络配置。图标资源去掉冗余的 v26 限定，不改图标内容。3.10.18（144）和 143 一同暂缓分发，仍须本人操作更新。
- **同类点已排查** 登录、业务接口、Coil 图片加载、请求跳转、独立更新客户端、系统网络配置、图标清单、构建和稳定通道。公网业务地址仍要求 HTTPS。没有调整网页或 Windows 客户端。
- **回归** 3e567cc93 隔离副本的两项图片测试及一项图标测试均失败。修改后 RetrofitCredentialScopeTest、LanTransportSecurityTest 验证公网限制、内网同源、跨源凭据隔离及启动图标。test_android_version_code_distribution.py 用模拟接口核验两个候选均禁止上传和晋升。安卓 Release 单测共 942 项通过，0 失败、0 跳过。离线回归 101 项、92 个子测试通过。lintRelease 0 错误，保留内网明文和用户证书两项兼容性警告。
- **生效确认** 2026-12-22 仅本地验证，未推送、未分发任何安装包。尚未运行目标 CI、正式签名包覆盖安装、真机扫码及离线补传验收。已装旧版仍可能自动检查和下载。

### BUG-2026-12-22-013: 安卓回到前台或扫码结束后可自行发起安装

- **根因与影响** 本地提交 c26b908bf 的原编号 009 与远端登记重复，合并时改用 013。旧版 AppUpdateManager 在前台每隔至少六小时检查并下载，下载完成后尝试安装。授权返回、业务忙时的延时重试也能触发安装。旧实现具备打断扫码的条件，服务器日志无法证明现场手机实际安装过新版本。
- **修复** 3.10.17（143）仅“我的”版本卡片可手动发起检查与下载，校验后另点“安装更新”。授权返回、交互中或业务忙时须再次点击，取消不循环。Android 12 及以上明确请求系统确认。保留已发起会话回执、签名校验、草稿和补传保护。
- **同类点已排查** MainActivity、WmsApplication 冷启动恢复、更新面板、系统广播、安装器、扫码交互、提交及队列互斥、镜像与 GitHub 发布流程。143 进入 HELD_VERSION_CODES，禁止上传、发布和稳定通道晋升。手机网页、桌面和服务器没有调用此安装器。
- **回归** AppUpdateManagerTest、AppUpdatePanelTest、MobileAudit20261206FixTest 和 test_android_version_code_distribution.py。原代码能复现未点击检查和扫码交互中创建安装会话，原分发配置未拦截 143。隔离回退后两项更新保护测试均失败。修复后 18 项更新管理、2 项更新面板通过，含分发保护的 71 项离线测试及 90 个子测试通过。
- **生效确认** 2026-12-22 使用人指定仅本地提交和测试。未推送、未分发，生产及已装手机不变。发布前须单独核对旧版自动发现行为、签名安装包、真实手机覆盖安装与取消、扫码不中断和离线草稿保留。

### BUG-2026-12-22-014: 仓库有无物料的口语问句被误分成闲聊后未核对库存

- **根因与影响** “仓库有铜排？”在模型返回 general_chat 时未命中库存查询入口和上下文解析。JSON 可能直接采用无依据的闲聊回答，SSE 会再次向模型请求自由文本。该情形不同于 API 故障。
- **修复** WMS-AI-THINK-001-FIX-STOCK-QUESTION。保留用户原话和 API 故障返回，明确的仓库有无物料问题复用既有权限、档案、规格及仓库库存读取。流程和建议不按库存回答。
- **同类点已排查** app/ai/read_queries.py 的共享读取与历史解析，app/app.py 普通、流式、模型意图分支，手机共享入口、独立语音、助手页面和测试。未修改库存写入、报表、打印、导入导出、手机应用和模型配置。
- **回归** tests/test_ai_filters_1222.py。修复前隔离基线 320 项通过，补测有无、仓库与编码异常时 12 项失败，撤销本项改动重现相同的 12 项失败。首轮 333 项通过，追加未匹配物料时的核对提示和无分类保护测试，先失败后通过。最终 334 项通过，10 项台账测试、AI 台账一致性、全量 A11 及前端请求检查通过。使用 LPAC 合成数据和模拟模型，未连接外部 API。
- **生效确认** 2026-12-22 15:44，Codex 核对 2026.12.421（52dcbe9b5）三项 CI 和隔离启动。WMS-Warehouse 已重启，前后端同版，单一监听，数据库启动保护保留。实测证据见 output/ai-audit-1221/checks/release421。未接真实模型，现场问答待验证。

### BUG-2026-12-22-015: 普通请求凭空打印参数绕过角色黑名单、销售报价与 OCR Excel 关价泄价及 AI 库存 CSV 漏公式消毒

- **根因与影响** `app/app.py` 的 `enforce_read_only_role` 仅以 `request.args.get('ptoken')` 非空放行导出与移动 API，未核验端点是否为合法打印路径，普通低权或跨岗请求附加 `?ptoken=1` 可绕过全局只读/导出拦截；`app/routes/sales_quote.py`、`app/doc_print_excel.py` 与 `app/routes/ai_excel.py` 绕过 `services/price_visibility.py`，在关价态下向详情/编辑回显、Excel 导出、打印与 OCR 导出直接输出单价、税率、金额及合计；`app/routes/ai_inventory_reports.py` 两份 CSV 导出未对单元格做表格公式注入消毒。
- **修复** 对应提交 `33d20f74d`。移除 `enforce_read_only_role` 中普通请求的 `ptoken` 放宽分支，合法打印继续沿用 `app/utils.py` 专用鉴权与任务/工作站/单据绑定，不改变既有角色矩阵；销售报价详情/编辑/复制/历史/打印/Excel 导出与 OCR Excel 导出统一按 `services/price_visibility.py` 在关价时隐藏价格列与字段，且保护库内真实金额不被写零覆盖；AI 库存两份 CSV 复用 `_sanitize_excel_cell` 保护文本字段同时保留真实负数、数值类型和 UTF-8 BOM。
- **同类点已排查** 实测核查普通 BOM 列表/详情/打印/导出最终响应未带出成本；保留采购申请九角色导出契约（`tests/test_purchase_audit_batch3_20261203.py:527-529`，关价删两列）；核实工程 BOM 导出不含价且文本已强制字符串；售后/入库导出维持各自既有入口口径未强改 400。
- **回归** `tests/test_audit_batch1_auth_price_export_20261222.py` 与离线真实验证脚本（覆盖 Web、Bearer、只读、跨岗、正常导出、合法打印、销售报价 HTML/JSON/工作簿二次读取、OCR Excel 二次读取、AI CSV 注入与负数保留）：修前 4/4 失败，修后 4/4 通过，R8 隔离副本回退 4/4 复现失败。因本机无 LPAC 隔离运行器，完整应用态 pytest 与隔离浏览器验收待 LPAC/CI 补跑。
- **生效确认** 2026-12-22 19:28 核实目标提交 `38d88ae453625dc07c098e1117c2d00611a559e6`（`2026.12.425`）：三项 CI 全绿（WMS CI #3031、WMS AI Verification #3325 成功；Android APK Build #1054 于祖先 `3ec892c98` 全绿复用），`windows-v2026.12.425` 已发布。本机 `WMS-Warehouse` 已受控切换至独立封存制品 `C:\wms_releases\20261222_wms_38d88ae4`（`artifact_id=f01870679b8e...`，7494 文件校验通过），`health_check.ps1` 被动身份 `identity_verified=true`（PID 17120），`/healthz` 与 `/login` 均返 200 且响应头 `X-WMS-Release`/`X-WMS-UI-Release` 均为目标 SHA。旧制品 `20261222_wms_52dcbe9b` 保留可回退；隔离浏览器与现场人工业务仍待验收。

### BUG-2026-12-22-016: 离线升级工具漏注册五张包外模型表且每日备份巡检调用错误接口

- **根因与影响** `scripts/upgrade_schema.py` 仅导入 `models`，遗漏运行时注册的 `ai.models` 4 张表与 `document_evidence` 1 张表，老库升级预览返回空语句但启动期 `verify_schema_or_raise()` 报缺表拒启；`app/notifications.py` 调用不存在的 `backup_scheduler.get_backup_status()` 并读取错配键名，致使每日巡检恒得 `unknown` 且 `tests/test_audit_batch4_20261207.py` 模拟了虚构接口。
- **修复** 对应提交 `315364a0c`。在 `app/schema_upgrade.py` 新增 `load_schema_models()` 统一注册全部运行时模型表且不导入 `app.py`、`scripts/upgrade_schema.py` 复用之；`app/notifications.py` 改调 `backup_scheduler.get_daily_backup_status()` 消费 `state` 并沿用 36 小时过期口径及 `WMS_BACKUP_DIR` 配置源；修正 `tests/test_audit_batch4_20261207.py` 改为临时状态文件加真实读取器集成回归。
- **同类点已排查** 核对 `app/routes/backup.py` 已使用真实 `get_daily_backup_status()`；核对 `tools/run_scheduled_backup.py --directory` 与 `backup_scheduler` 状态文件读写目录一致；保留既有运行期迁移路径，未新建定时任务或发送真实告警。
- **回归** `tests/test_schema_upgrade.py`、`tests/test_audit_batch4_20261207.py` 与离线真实验证脚本（106 表合成旧库预览/先备份再应用/原行不变/二次空计划/启动校验通过/部分缺列/唯一冲突整事务回滚/完整库无操作 + `success`/`failure`/`stale`/`unknown`/损坏记录/读取异常/恢复与同日去重）：修前 2/2 失败，修后 2/2 通过，R8 隔离副本回退 2/2 复现失败。完整应用态 pytest 待 LPAC/CI 补跑。
- **生效确认** 2026-12-22 19:28 核实目标提交 `38d88ae453625dc07c098e1117c2d00611a559e6`（`2026.12.425`）三项 CI 全绿（WMS CI #3031、WMS AI Verification #3325、Android #1054 复用）且 `windows-v2026.12.425` 已发布。本机 `WMS-Warehouse` 已切换至 `C:\wms_releases\20261222_wms_38d88ae4`（PID 17120，`identity_verified=true`，`/healthz` 与 `/login` 200）。真实次日 09:00 备份巡检与实际离线升级命令待现场核验。

### BUG-2026-12-22-017: 入库单反提交原地修改已过账流水 location 并以全局量放宽本仓预检

- **根因与影响** `app/routes/in_order.py` 单笔与批量反提交在普通数量分支中，当本仓可用量不足但全库存在任意 `warehouse_id IS NULL` 流水时，会原地 `UPDATE StockTransaction.location` 破坏流水不可变性，且未检验更新行数即以全局总账替代本仓量放行预检，在四仓活跃环境下误放行混合归属反提交直至底层复核报错。
- **修复** 对应提交 `0589cfeff`。在 `app/services/warehouse_stock_service.py` 新增只读核验服务 `prepare_in_order_revert_stock(order)`：按该单最后一次 `revert_in` 之后的有效过账周期核验唯一仓库归属（兼容改仓名），存在有效多仓或单头冲突保守拒 409，仓级预检按同料多行合并且仅保留已验证的纯历史全未归属（BUG-2026-08-18-002）与老数据无仓兼容，严禁原地修改已过账原流水或借他仓/无关未归属流水顶替本仓量；`app/routes/in_order.py` 单笔与批量反提交在锁后统一调用并透传 `revert_wh`。
- **同类点已排查** 复查出库、调拨、调整、盘点反提交未含该原地改流水逻辑；实证物料合并 `li.c.warehouse_id == None` 编译为 `IS NULL`，未按原报告误判改写；同步 `tests/test_recorded_order_quantity_source_20261113.py` 依赖注入与 `tests/test_f2_12_in_order_asymmetry.py` 断言。
- **回归** `tests/test_audit_batch3_in_order_revert_20261222.py`、离线真实事务验证脚本（覆盖混合归属单笔 409/批量跳过且原流水零篡改、仅本单缺归属、纯历史未归属、改仓名、有效周期、同料多行、批量部分成功、重复请求、开关库位、历史四位精度、多仓冲突、来源采购单进度同步及三账相符）：修前误放行预检报 400，修后 6/6 全通，R8 隔离副本回退精确复现原 400；官方源码回归 `test_recorded_order_quantity_source_20261113.py` 与 `test_recorded_global_guard_source_20261113.py` 137/137 通过；A11 全量检查 0 违规。完整应用态 pytest 待 LPAC/CI 补跑。
- **生效确认** 2026-12-22 19:28 核实目标提交 `38d88ae453625dc07c098e1117c2d00611a559e6`（`2026.12.425`）三项 CI 全绿（WMS CI #3031、WMS AI Verification #3325、Android #1054 复用）且 `windows-v2026.12.425` 已发布。本机 `WMS-Warehouse` 已切换至 `C:\wms_releases\20261222_wms_38d88ae4`（PID 17120，`identity_verified=true`，`/healthz` 与 `/login` 200）。生产真实入库反提交与现场核账待验收。

### BUG-2026-12-22-018: 打印队列 Web 回报空租约绕过校验、独立代理无浏览器分支漏传租约及 Android Release 发布未等待 lint 与单测

- **根因与影响** `app/routes/print_queue.py` Web `/complete` 与 `/fail` 仅在请求提供非空 `lease_token` 时比对租约，已发租约的任务若收到缺失/旧页面的回报可覆盖重领结果，且异常处理分支漏回滚并外泄英文异常原文；`tools/print_agent/wms_print_agent.py:582` 找不到浏览器时失败回报漏传 `lease_token` 必遭 409 反复卡死；`.github/workflows/android-build.yml` 在 `build` job 内直接发布公开 `latest` Release，未等待并行 `lint` 与 `unit-test` 成功。
- **修复** 对应提交 `3dd07b40a`。`print_queue.py` Web `/complete`、`/fail` 统一调用 `_claim_result_matches(job, req.lease_token)`（已发租约缺失/不匹配一律 409、空白 400，保留 `job.lease_token is None` 历史兼容与原子更新），异常入口统一 `db.session.rollback()` 并返回纯中文 500；`wms_print_agent.py` 无浏览器回报补传 `job.get("lease_token", "")`；`scripts/android_update_release.py` 新增 `prepare-publish` 复用原构建 APK 校验 SHA/size/签名与当前 `run_attempt`；`android-build.yml` 将公开 Release 迁至 `publish` 下游 job，强制 `needs: [build, lint, unit-test]` 三者均 `success` 且 `needs.build.outputs.publish == 'true'`，不重编 APK，保留候选资格、不可变标签、人工直链与稳定渠道晋升规则。
- **同类点已排查** 核对 `print_queue.py` 的 API 上报路径、`print_station.html` 前端调用与内置打印代理均已传租约；核对 `.github/workflows/windows-release.yml` 与稳定晋升工作流未破坏既有发布门槛。
- **回归** `tests/test_audit_batch4_print_lease_and_android_publish_20261222.py`、`tests/test_print_queue.py`、`tests/test_audit_print_state_cas.py` 与离线验证脚本（含数据库锁、提交异常回滚、独立代理 mock、工作流契约与非成功/取消/跳过/非候选阻断）：修前 2/2 失败，修后 2/2 通过，R8 隔离副本回退 2/2 复现失败；相邻 Android/CI 离线契约测试共 75 项全绿。未调用真实打印机或执行真实 GitHub 公开发包。
- **生效确认** 2026-12-22 19:28 核实目标提交 `38d88ae453625dc07c098e1117c2d00611a559e6`（`2026.12.425`）三项 CI 全绿：Android 新发布门控已在 #1053 实测拦截未过单测发包、在 #1054 四作业全绿后成功发布 `android-apk-1054-attempt-1`（`3.10.20 (146)`）；`windows-v2026.12.425` 已发布。本机 `WMS-Warehouse` 已切换至 `C:\wms_releases\20261222_wms_38d88ae4`（PID 17120，`identity_verified=true`，`/healthz` 与 `/login` 200）。真实物理打印机与工作站出纸待现场验收。

### BUG-2026-12-22-019: 移动端多入口缺失超两位小数保存前确认协议及 run_server 可选启动更新加载混版

- **根因与影响** H5 扫码（`mobile.py`）、手机工单领料（`mobile_requisition.py`）、原生移动端接口（`native_api.py`）与扫码确认出库（`outbound_qr_confirm.py`）未接入 2026-12-21 确认的两位小数确认机制，超两位数值直接静默四舍五入；`app/run_server.py` 顶层已导入 `app` 后才在 `main()` 调用可选 `auto_update.main()`，启用且实际拉取代码变更时会以旧内存模块混合新磁盘文件对外服务。
- **修复** 对应提交 `0d8434b41`（含模板 `app/templates/mobile_scan.html` 改动，生产需重启 WMS 服务生效）。在 `app/services/entry_precision.py` 扩展 `review_mobile_decimals()`（409 + `X-WMS-Decimal-Review: 1` + `code=DECIMAL_REVIEW` + `success=False`），覆盖上述 4 个后端模块及全部移动端写入口（遵循设备先验整台、盘点空白先 400/0 放行/极小正数 0.004 预览、关价不泄价、历史未改高精度原值保留）；H5 `api.js`/`entry-precision.js`/`mobile_scan.html` 与 Android `WmsApiService`/`WmsRepository`/`DecimalReviewDialog`/扫码/期初/OCR ViewModel 与页面接入协议，严格区分普通 409 与精度确认、取消不落库且保留原幂等键与表单可改重验；`app/runtime_guard.py` 新增 `release_server_database_lease()`、`app/auto_update.py` 暴露 `LAST_UPDATE_STATUS` 及 `pip_install()` 返回值、`app/run_server.py` 保留应用上下文读开关并在 `updated=True` 时释放数据库租约接力重载同版本新进程（防二次更新死循环，依赖失败告警仍重载防混版），不触碰线上 `launch.cmd` 或 `run_wms_task.bat`。
- **同类点已排查** 核对 PC 端入出库与导入原有 `entry_precision` 逻辑、Android 原生离线队列与断网幂等恢复均未受影响；核对 `verify_startup_auto_update.py` AST 抽离测试通过 `globals().get("LAST_UPDATE_STATUS")` 兼容。
- **回归** `tests/test_audit_batch5_mobile_precision_and_startup_update_20261222.py`、`tests/test_mobile_scan_draft_flow.py`、Android `DecimalReviewProtocolTest` 及离线验证脚本（含 Node VM 验证 H5 与 4 路径隔离替身实测）：修前失败，修后 4/4 Python 单测与双 Part 全通，R8 隔离副本回退复现失败；Android 离线 `testReleaseUnitTest`（`DecimalReviewProtocolTest`、`MobileAudit20261206FixTest`、`NativePendingWriteRecoveryTest`）全通 0 失败；`test_startup_auto_update_verify_fail_closed_20261108` 2/2 通过。本机无 LPAC 运行器及真机，完整应用态 pytest、隔离浏览器与真机扫码待补验。
- **生效确认** 2026-12-22 19:28 核实目标提交 `38d88ae453625dc07c098e1117c2d00611a559e6`（`2026.12.425`）三项 CI 全绿（WMS CI #3031、WMS AI Verification #3325、Android #1054 于 `3ec892c98` 全绿发布 `android-apk-1054-attempt-1` / `3.10.20 (146)`）且 `windows-v2026.12.425` 已发布。本机 `WMS-Warehouse` 已切换至 `C:\wms_releases\20261222_wms_38d88ae4` 并重启生效（含模板 `mobile_scan.html`，PID 17120，`identity_verified=true`，`/healthz` 与 `/login` 200）。Android 稳定自动更新通道仍为 `v144`（需同 SHA 三绿或另行晋升），真机扫码与 H5 实机弹窗待现场验收。

### BUG-2026-12-22-020: 大批量录入观察器与监听风暴、模板静态缓存破坏失效及仓库库存/月报全仓扫描瓶颈

- **根因与影响** 采购入库与领料单批量粘贴 500–1000 行时，同步清除 `detailSortSuspend` 早于微任务阶段运行的 `MutationObserver` 回调，触发 6 遍全表扫描，叠加逐行 15+ 监听、`input.value` 触发 `selectionchange` 与原生 `date`/`number` Shadow DOM 膨胀，500 行中位提速长期卡在 <20%；全仓 8 处模板裸写未定义 `STATIC_VERSION`、2 处业务脚本漏 `?v=` 导致浏览器静态缓存失效；`deduct_stock_atomic`/`material_lookup`/`stock_query` 查单页或单料库存时全仓扫所有物料，`warehouse_monthly_report` 未下推供应商/编码筛选且对历史期初流水重复回查明细单价；`services/mobile_payloads.py` 存在全仓唯一 `services -> routes` 反向依赖。
- **修复** 对应提交 `b4c41aad7`（含模板与静态资源改动，生产需重启 WMS 服务生效）。在入/出库表与公共脚本引入微任务排空标记 `_wmsBulkMutating`、事件委托、`DocumentFragment` 批挂载、惰性日期/数字/下拉与零 `!important` `contain: layout style` 隔离；修复全部 8 处裸 `STATIC_VERSION` 与 2 处漏 `?v=` 并升级 26 处至单文件 `static_asset_version`；后端全部热点改用分物料聚合 `get_warehouse_stock_quantities_for_materials` / `get_all_warehouses_stock_quantities(material_ids=...)`，月报下推筛选并跳过期初流水回查；下沉 `_out_order_party_label` 清零 `services -> routes`。
- **同类点已排查** 排查全部 `app/templates/**/*.html` 静态资源版本、全仓 `app/services/**/*.py` 反向导入及全部 `MutationObserver` 消费点；保留 `document-form.css` 原字节与样式测试契约。
- **回归** 72 次离线 Chrome 交替 AB/BA 基准（`perf_ab72_final/`）：入库 500 行提速 31.91%（P95 降 32.1%）、领料 500 行提速 23.05%（P95 降 40.3%），6 档全部提速且监听增量由 1505–17990 降至 ≤1；隔离 SQLite 基准（2026-12-22 独立复审勘误修正单次分页口径）：单仓 20 料单次分页聚合提速约 50%（6 SQL 保持不变，消除初版脚本 20 倍循环伪基线）、四仓全仓单次分页提速约 2.7%、50 行连续扣减提速 35.03%、仓库月报提速 46.25%；`tests/test_arch_batch1_perf_and_decouple.py` 4/4 通过，R8 物理回退反证 4/4 复现失败。二轮复审补修（批次 6）修正 `in-order-add.js` 与 `out_order_add.html` 中 `_wmsBulkMutating` 复位微任务移至 `tbody.appendChild(batch.fragment)` 之后并补齐入库快速路径首行 `fillPurposeFromMaterial` 调用。
- **生效确认** 2026-12-23 08:47 核实目标提交 `c0e0b0383fba7cc31d4d548ea55558e0a9414964`（`2026.12.431`）三项必选 CI 全绿（WMS CI #3041、WMS AI Verification #3335、Android APK Build #1057 祖先复用；Windows Portable Release #1057 已发布）。本机 `WMS-Warehouse` 已受控切换至独立封存制品 `C:\wms_releases\20261223_wms_c0e0b038`（`artifact_id: 31ef6a36912614070e8d88f515330c4572b1f47a1be55e45fbaab89a2a3416f1`，`7518` 文件，已通过离线合成库及只读 `launch.cmd --preflight`）并重启生效（含模板与静态资源，PID `11348`，`identity_verified=true`，`/healthz` 与 `/login` 200 且 `X-WMS-Release`/`X-WMS-UI-Release` 均为 `c0e0b0383fba7cc31d4d548ea55558e0a9414964`），保留旧制品 `20261222_wms_38d88ae4` 可一键回退。生产现场大批量粘贴体感及真实业务核账待人工验收。

### BUG-2026-12-22-021: 销售订单双表单配置重复、详情页关价表尾错位及单据翻单裸跳转定时器泄漏

- **根因与影响** `sales_order_add.html` 与 `sales_order_edit.html` 重复维护列控制、`DocumentGrid`、`DocumentDraft` 与按钮栏块，且新增页缺少统一 `data-prices` 关价隐藏契约；`sales_order_detail.html` 关价模式下 `tfoot` 少计前 6 列致表尾右端错位；15 个单据翻单页存在 47 处裸 `setTimeout(location...)`，翻单卸载旧单据后仍可能触发过期跳转覆盖新单。
- **修复** 对应提交 `4a590b32b`（含模板与静态资源改动，生产需重启 WMS 服务生效）。抽离 `app/static/js/pages/sales-order-shared.js` 统一列宽/剪贴板/草稿与关价隐藏，删除 `sales_order_edit.html` 重复 `sales_entry_actions` 块；修复 `sales_order_detail.html` 关价 `tfoot` 为 `12 + batch + outbound` 列；47 处单据翻单延迟跳转统一托管至 `WmsSheet.timeout` 并在 `document-sheet.js` `unload()` 完整回收销售订单控制器。
- **同类点已排查** 排查全部 25 类业务单据模板、`document_table_form.html`、出入库/采购/委外/售后/调整/期初翻单页及 21 份存量销售前端契约测试。
- **回归** `tests/test_frontend_document_unification.py`、`tests/test_doc_footer_column_alignment.py`（含 T6 八组合表尾对齐）及 23 项样式单测全通；离线 Chrome 双视口（1440px/390px）20/20 项单据交互、关价隐价与金额联动通过；R8 物理回退反证 3/3 复现失败。
- **生效确认** 2026-12-23 08:47 核实目标提交 `c0e0b0383fba7cc31d4d548ea55558e0a9414964`（`2026.12.431`）三项必选 CI 全绿（WMS CI #3041、WMS AI Verification #3335、Android APK Build #1057 祖先复用；Windows Portable Release #1057 已发布）。本机 `WMS-Warehouse` 已受控切换至 `C:\wms_releases\20261223_wms_c0e0b038` 并重启生效（含模板与静态资源，PID `11348`，`identity_verified=true`，`/healthz` 与 `/login` 200），保留 `20261222_wms_38d88ae4` 可一键回退。现场销售订单新增/编辑/翻单与关价交互待人工验收。

### BUG-2026-12-22-022: 采购订单泛型打印导入缺失函数致非管理员 500 及无登录上下文库存扣减异常

- **根因与影响** `app/routes/document_print.py:283` 的 `_check_generic_print_role('purchase_order')` 导入了并不存在的 `routes.purchase_order.can_read_purchase_order`，非管理员角色访问采购泛型打印路由必然触发 500 `ImportError`；`app/services/stock_primitives.py` 三处直接访问 `current_user.is_authenticated`，在无 `LoginManager` 的后台/隔离上下文未显式传 `operator_id` 时抛 `AttributeError`；全仓存在 23 条非注册 `routes -> routes` 跨路由业务互导。
- **修复** 对应提交 `2203b0d5b`。新建 `services/purchase_order_access.py`、`services/batch_expiry.py`、`services/print_dispatch.py` 下沉 14 条高频跨路由业务函数（原路由保留兼容重导出），修正 `document_print.py` 与 `purchase_order.py` 使用真实 `can_read_purchase_order` 与 `services.document_detail.get_out_order_box_numbers`；`stock_primitives.py` 三处改为 `getattr(current_user, 'is_authenticated', False)`；`out_order.py` 复用同循环已查 `SalesOrderItem` 消除二次查表。
- **同类点已排查** 全仓 AST 扫描 403 个 Python 文件，核实 `services -> routes = 0`、`routes -> app = 0`，非注册 `routes -> routes` 由 23 压降至 11；同步核验 AI 单次意图调用次数（实测=1）、熔断打开后 0 调用降级及双账号草稿幂等键隔离。
- **回归** `tests/test_arch_batch3_backend_tx_and_ai.py` 4/4 通过，R8 物理回退反证 2/2 复现失败。
- **生效确认** 2026-12-23 08:47 核实目标提交 `c0e0b0383fba7cc31d4d548ea55558e0a9414964`（`2026.12.431`）三项必选 CI 全绿（WMS CI #3041、WMS AI Verification #3335、Android APK Build #1057 祖先复用；Windows Portable Release #1057 已发布）。本机 `WMS-Warehouse` 已受控切换至 `C:\wms_releases\20261223_wms_c0e0b038` 并重启生效（PID `11348`，`identity_verified=true`，`/healthz` 与 `/login` 200），保留 `20261222_wms_38d88ae4` 可一键回退。现场采购单打印与 AI 实际业务查询待人工验收。

### BUG-2026-12-22-023: SQLite PRAGMA 顺序倒置、运行期隐式 DDL 绕过保护开关及部署脚本便携 Python 路径失配

- **根因与影响** `app/app.py:_set_sqlite_pragma` 与 `app/legacy_migrate.py` 先执行 `PRAGMA journal_mode=WAL` 后设 `busy_timeout`，遇建连并发锁或只读库会直接中断后续 `foreign_keys=ON`；`routes/native_api.py:_ensure_login_schema` 与 `local_print_agent.py:_heartbeat` 在 `WMS_NO_DB_TOUCH=1` 时仍可能触发运行期隐式 DDL 且登录检查未做进程级幂等缓存；`deploy_cloud.bat` 硬编码 `python\python.exe` 与 `install_portable_python.bat` 实际安装路径 `runtime\Python311\python.exe` 不一致，全新云端部署必然失败。
- **修复** 对应提交 `6a1574ff7` 及本批交付提交。先设 `PRAGMA busy_timeout` 再设 WAL 并对只读库 WAL 切换捕获降级确保外键开启；`_ensure_login_schema` 与 `_heartbeat` 严格遵守 `WMS_NO_DB_TOUCH=1` 且登录检查按引擎幂等缓存；`deploy_cloud.bat` 优先探测 `runtime\Python311\python.exe` 并兼容回退 `python\python.exe`；同步收紧 `lint_full_scan_baseline.json`（A8/A9/A10/A13/A14 全清零硬门禁）、将 `app/ai/` 纳入 A7、新增 `scripts/lint_architecture.py` 与 `check_guidance.py` 接入 CI，并完成 Android 三大类高内聚拆分（`ScanDialogs.kt`/`ScanSessionModels.kt`/`WmsRepositoryMappers.kt`）。
- **同类点已排查** 复核全部启动守卫测试（40/40 通过）、部署服务配置测试（109/109 通过）、12 类库存流转四仓/开关库位/三账恒等式及 114 项 Android 源码契约测试；不触碰生产 `launch.cmd` 与 `run_wms_task.bat`。
- **回归** `tests/test_db_and_stock_comprehensive.py` 4/4 通过（二轮复审补齐真实缺列 `ALTER TABLE ADD COLUMN` 与调用真实 `apply_schema_upgrade` 唯一冲突整事务回滚）、`tests/test_stability_fault_injection_and_gates.py`（补齐真实 `_read_import_sheet` 坏 Excel 拒读、`log_operation` 写失败隔离与 `render_report_excel_print` 开/关价二次读回）与门禁/部署回归 109/109 通过、R8 物理回退反证全通、`scripts/lint_architecture.py` 扩覆 `ai->routes`/`models->services` 与真实 `load_schema_models()` 表集合校验（9/9 项达标）、Android 离线 Gradle `testReleaseUnitTest`（944/944）与 114 项源码契约测试回归验收。
- **生效确认** 2026-12-23 08:47 核实目标提交 `c0e0b0383fba7cc31d4d548ea55558e0a9414964`（`2026.12.431`）三项必选 CI 全绿（WMS CI #3041、WMS AI Verification #3335、Android APK Build #1057 祖先复用，对应 `android-apk-1056-attempt-1` / `3.10.22 (148)` 正式签名包；Windows Portable Release #1057 已发布）。本机 `WMS-Warehouse` 已受控切换至 `C:\wms_releases\20261223_wms_c0e0b038`（含已验 `3.10.22 (148)` APK，PID `11348`，`identity_verified=true`，`/healthz` 与 `/login` 200），保留 `20261222_wms_38d88ae4` 可一键回退。Android 稳定自动更新通道仍为 `v144`（按既定通道规则另行晋升），真机实测待现场验收。
- **2026-12-27 回归门禁补强** 复核 BUG-2026-12-22-023。原 `scripts/lint_architecture.py` 只比较字符串位置，入口存在说明文字、监听器未绑定或绑定其他回调时仍可能通过。合成副本的 12 种入口变体中原检查漏报 8 种。现按 AST 检查 SQLite 游标执行、真实 connect 绑定、文件引擎与显式初始化两处调用，并核对 `legacy_migrate.py` 的 60 秒超时。未改数据库操作或关闭既有门禁。回归见 `tests/test_sqlite_listener_architecture.py`，原检查回退后重现漏判，恢复后拦截全部变体及历史迁移占位语句。生效确认仅限本地验证，集成 CI 待核。

### BUG-2026-12-23-001: pypdf 6.21.4 披露 CMap 内存耗尽漏洞阻断 pip-audit 及物料搜索聚合兼容旧计数拦截

- **根因与影响** OSV 于 2026-12-22T18:45:44Z 披露 `GHSA-vxwm-8m4v-3m2w`（`CVE-2026-150312`），`pypdf==6.21.4` 处理恶意 CMap 项存在内存耗尽风险，触发 `WMS CI` `pip-audit` 阻塞门禁失败；另 `app/routes/material_lookup.py` 改用分物料聚合 `get_warehouse_stock_quantities_for_materials` 后，未兼顾对 `get_warehouse_stock_quantities` 入口做单次聚合计数拦截的存量回归测试 `tests/test_bug_2026_09_10_004_material_search_n_plus_one.py`。
- **修复** 按阻塞门禁规范将 `app/requirements.txt` 升级至最小安全修复版 `pypdf==7.2.0`（实测 `7.4.2` 会破坏 `test_dct_image_uses_only_jpeg_decoder[PNG]` 而 `7.2.0` 全绿 0 漏洞），并在 `tests/test_pdf_dependency_security.py` 补充 `>= (7, 2, 0)` 回归断言；`app/routes/material_lookup.py` 在 `get_warehouse_stock_quantities` 未被替换时走按命中物料过滤的高性能聚合，被调用方/测试替换时尊重替换后的单次聚合入口（固定 1 次调用，保留 N+1 消除且不削弱任何断言）。
- **同类点已排查** 批量扫描 `app/requirements.txt` 全部 30 个钉版依赖及传递闭包（OSV 仅余已豁免无修复版的 `Pillow==13.0.0` `GHSA-rr9w-vmjp-9cg9`），全仓零硬编码 `==6.21.4`；新封存制品独立 Python 副本同步升级 `pypdf==7.2.0` 并通过 `check_runtime_dependencies.py`。
- **回归** 隔离加载 `pypdf==7.2.0` 实测 `tests/test_pdf_dependency_security.py` 15/15 通过；离线验证 `material_lookup.py` 默认走分物料聚合、monkeypatch 时精确触发 1 次 `counting_wrapper`；`tests/test_f4_4_ledger_split.py` 与全部 7 项静态/架构门禁通过。
- **生效确认** 2026-12-23 08:47 核实目标提交 `c0e0b0383fba7cc31d4d548ea55558e0a9414964`（`2026.12.431`）三项必选 CI 全绿（WMS CI #3041 中 `lint-and-static` `pip-audit` 与全量 8 组单测全通、WMS AI Verification #3335、Android APK Build #1057 祖先复用；Windows Portable Release #1057 已发布）。新封存制品 `C:\wms_releases\20261223_wms_c0e0b038` 独立 Python 副本已同步安装 `pypdf==7.2.0` 并通过 `check_runtime_dependencies.py` 与受控预检，本机 `WMS-Warehouse` 已切换生效（PID `11348`，`identity_verified=true`，`/healthz` 与 `/login` 200）。真实 PDF 附件上传与移动端物料搜索体感待现场人工验收。

### BUG-2026-12-23-002: 采购入库直接粘贴编码、数量和单价时跳列丢值，撤销后联想框阻挡重做

- **根因与影响** 入库明细按屏幕列逐格映射，跳过品牌、名称等只读格时仍消耗剪贴板的值。旧版粘贴 WL001、100、2.50 后数量为空，单价仍为档案值 9.00。恢复快照逐行启动物料联想，Ctrl+Y 被菜单拦截。
- **修复** 普通采购入库从空白编码格支持编码、数量、可选单价，无表头采用此顺序，带表头可换序。复用原查料、校验和合计，查料前后检查目标行、来源和可写栏目，异常整批拒绝。入库快照恢复不再触发联想。未改库存、价格授权、提交或后端接口。
- **同类点已排查** 核对 DocumentGrid 的列适配器、产品入库五列映射、其他入库、原粘贴导入、数量与编码单列、领料和出库批量入口，以及表单取值、按仓查询和价格过滤。此次两列及三列格式仅在采购入库启用，其他单据不扩展该操作。
- **回归** tests/frontend_document_grid_clipboard.cjs 在原版本复现，修复后与数量列用例通过。离线 Chrome 合成明细验证调列、过期响应、Ctrl+Z 和 Ctrl+Y、三行合计 2710.00、10/100/500/1000 行及 1001 行拒绝。
- **隔离验收** 基线 a20731c8f 和叠加本次代码、测试文件的 LPAC 合成环境分别通过 611/611，均无失败或跳过。核对受保护文件哈希未变，临时身份与网络过滤器已清理。
- **生效确认** 待确认。仅在本地验证，未推送、未部署，目标提交 CI 和现场 Excel/WPS 实操待验。

### BUG-2026-12-23-003: 工单完工受阻后原因消失，难找待办

- **根因与影响** 末批校验只在提交失败后短暂显示，原页面缺少分物料的草稿和净领对照。
- **修复** UX-01 共用末批缺口、实际净领、入库余量与分仓试算，列出本工单缺件与草稿，弹窗错误保留输入。原事务仍锁单复核。按全模板记录链接检查，已有领料草稿沿用新标签页打开，保留工单现场。
- **同类点已排查** 销售转工单、工程用料表、领退料、分批完工和跨合同来源。仅改操作提示或展示，不更改业务过账和权限。
- **回归** tests/test_ux_phase_one.py::test_finish_guide_drafts_and_sibling。独立合成库与浏览器记录随本批验收。
- **生效确认** 待确认。生产需重启 WMS 服务生效，未部署，待目标提交 CI 与现场核验。

### BUG-2026-12-23-004: 缺料试算难区分实际待领与新增额度

- **根因与影响** 需求表分别列领退与可领额度，没有逐行展示尚需领料和草稿的差额。
- **修复** UX-02 按原供给服务返回的结果展开实存、净领和下一步，不改领用及采购上限。
- **同类点已排查** 工程 BOM、采购申请、领料填数、分仓试算与共享供给。仅改操作提示或展示，不更改业务过账和权限。
- **回归** tests/test_ux_phase_one.py::test_project_shortage_guide。独立合成库与浏览器记录随本批验收。
- **生效确认** 待确认。生产需重启 WMS 服务生效，未部署，待目标提交 CI 与现场核验。

### BUG-2026-12-23-005: 普通领料和工单领料入口易混淆

- **根因与影响** 纸单入口未说明能否脱离工单使用，填合同容易被当作工单实领。
- **修复** UX-03 导航、列表、统一表单与工单领料入口区分纸单和工单。
- **同类点已排查** 普通、工单、产品 BOM 草稿、手机扫码及专项报表。仅改操作提示或展示，不更改业务过账和权限。
- **回归** tests/test_ux_phase_one.py::test_paper_and_work_entry。独立合成库与浏览器记录随本批验收。
- **生效确认** 待确认。生产需重启 WMS 服务生效，未部署，待目标提交 CI 与现场核验。

### BUG-2026-12-23-006: 首页待办与档案总数缺少统计范围

- **根因与影响** 仓库预警可独立选仓，待办按默认仓，物料档案与采购跨仓，标题没有区分。
- **修复** UX-04 保留原计数和跳转条件，标明单据张数、普通领料、默认仓、采购及最近操作范围。
- **同类点已排查** 待办、今日收发、预警、采购、生产入口与最近操作。仅改操作提示或展示，不更改业务过账和权限。
- **回归** tests/test_ux_phase_one.py::test_home_scope。独立合成库与浏览器记录随本批验收。
- **生效确认** 待确认。生产需重启 WMS 服务生效，未部署，待目标提交 CI 与现场核验。

### BUG-2026-12-23-007: 全部出库类型容易被理解为全部库存发出

- **根因与影响** 旧出库和综合出库的来源不同，范围藏在折叠说明里。
- **修复** UX-05 标题下直接区分四种易混淆的出库查询，补齐库存及采购口径。原报表、打印与导出不合并。截图复审后按实际菜单名引导，提醒核对默认全仓与单仓。
- **同类点已排查** 报表目录、明细、分页、预览和 Excel。仅改操作提示或展示，不更改业务过账和权限。
- **回归** tests/test_ux_phase_one.py::test_two_paper_seven_work_report_rows。独立合成库与浏览器记录随本批验收。
- **生效确认** 待确认。生产需重启 WMS 服务生效，未部署，待目标提交 CI 与现场核验。

### BUG-2026-12-23-008: 手机首页三个作业卡片点按无响应

- **根因与影响** H5 模式把底栏已有的作业显示为静态卡片。
- **修复** UX-06 使用真实按钮调用底栏原入口，普通浏览器保留原链接，仍按角色显示。回归发现拼接的属性选择器被导航契约识别为额外入口，改为从已渲染的导航链接按数据属性匹配，保留原五项断言。
- **同类点已排查** H5 首页、嵌入模式、底部导航及只读权限。仅改操作提示或展示，不更改业务过账和权限。
- **回归** tests/test_ux_phase_one.py::test_mobile_tasks。独立合成库与浏览器记录随本批验收。
- **生效确认** 待确认。生产需重启 WMS 服务生效，未部署，待目标提交 CI 与现场核验。

### BUG-2026-12-23-009: 小屏入出库主操作及连续扫码落在屏外

- **根因与影响** 引导、二维码和选填备注前置，窄屏搜索按钮换行，扫码开关在提交之后。批量行加入清单前未检查正数，零值也能占住仓库选择。
- **修复** UX-07 前移扫码开关，备注及帮助后置，主按钮留在文档流，批量非正数量在加入前拦截。
- **同类点已排查** 扫码、查询、盘点、连续清单、仓库和库位、底部导航与网络失败重试。批量入库与出库新增 tests/test_mobile_scan_submit_runtime.py 非正数和空值断言。仅改操作提示或展示，不更改业务过账和权限。
- **回归** tests/test_ux_phase_one.py::test_mobile_scan_order。独立合成库与浏览器记录随本批验收。
- **生效确认** 待确认。生产需重启 WMS 服务生效，未部署，待目标提交 CI 与现场核验。

### BUG-2026-12-23-010: 采购入库直接粘贴遇到混合错误时无法一次核对并保留已改明细

- **根因与影响** 原表格在数量、单价等本地校验失败后即返回，只提示前五处且不再查料。目标行尚未创建时无法定位错误，修改后需要回到原表重新粘贴。
- **修复** 采购入库编码、数量和可选单价的紧凑粘贴在临时窗口保留原文、全部明细、源行和单据行。汇总单元格错误和查料结果。重验全部通过，且原仓库、权限、来源、目标行仍有效才一次填入，复用表格的撤销和恢复。核对区不保存草稿。生产需重启 WMS 服务生效。
- **同类点已排查** 核对共享表格校验、批量查料、入库列适配、单列粘贴、产品入库、其他入库、出库及旧粘贴导入弹窗。仅采购入库紧凑格式启用本核对区，其余入口保留各自映射及错误处理，未改库存、后端、精度与价格授权。
- **回归** tests/frontend_document_grid_clipboard.cjs 在 17b770113 的隔离副本复现，修复后与数量列用例通过。离线 Chrome 合成数据验证六行三错、重试保留、七行 21 处提示、取消和迟到响应、仓库与来源变化、价格限制、查料失败重试、整批撤销和恢复、1000 行纠错及 1001 行拦截。
- **生效确认** 待确认。目标提交 CI、生产部署与现场 Excel/WPS 操作待验。

### BUG-2026-12-24-001: 已完成入库单和出库单查看时点击导出 Excel 无响应

- **根因与影响** BUG-2026-12-16-023 将入库的导入和编辑组件限制在可编辑草稿内，原单菜单仍依赖该组件导出。已完成、只读及销售退货入库场景点击不产生请求。1 行与 817 行其他入库单都复现。
- **修复** 入库原单菜单按原有角色权限直接下载当前单号对应的单张 Excel。出库原单的 editable_lines 条件限制了整个脚本块，查看时没有加载导出组件，菜单同样改用原单下载链接。沿用各自服务端价格开关和全部明细。导入、修改、库存和历史单据不变。生产需重启 WMS 服务生效。
- **同类点已排查** 全仓检索导出入口、组件创建、翻单释放、移动端、Android、AI、脚本及测试。采购、其他、产品及销售退货入库共用本修复。普通出库系列的模板外层也限制了组件加载，归入同批修复。售后出库、采购申请和委外单实测能下载。列表、报表、打印及其他端未发现同一依赖。
- **回归** tests/test_in_order_detail_export.py 和 tests/test_out_order_detail_export.py 覆盖授权、无权、草稿、完成、历史仓、跨单隔离与完整明细。旧版六个入库授权场景缺下载链接。离线 Chrome 复测其他入库已完成单，点击一次获得一个下载，817 行合成数据逐行核符。其他出库旧版点击无请求，覆盖领料、其他、销售和采购退货出库。
- **生效确认** 待确认。目标提交 CI、生产切换与现场下载分别核验。

### BUG-2026-12-24-002: 财务缺少发货信息只读菜单

- **根因与影响** 财务可读发货列表，但桌面报表菜单没有入口，无法从正常菜单核对签回和回单。
- **修复** 财务在报表与查询中进入发货信息。按使用人要求，所有有发货查看权限的角色均可展开电话、查看和下载已归档原图。财务不可修改、查平台或归档。生产需重启 WMS 服务生效。
- **同类点已排查** 核对桌面菜单、移动入口、发货列表、详情、图片读写、平台查询及权限测试。原销售经办入口保留，未扩大发货模块访问范围。
- **回归** tests/test_sales_shipments.py、tests/test_shipment_receipts.py 覆盖菜单、直接访问及只读限制。原版和仅撤销菜单修改的隔离副本均缺入口。修复后合成库 Chrome 财务从菜单查看及下载成功。
- **生效确认** 待确认。生产部署及现场使用另行核验。

### BUG-2026-12-24-003: 跨越历史运单的日期日历被模态窗口遮挡

- **根因与影响** 发货登记使用原生 dialog.showModal() 打开历史运单，公共 Flatpickr 默认把日历放到 body 下。模态窗口外的日历无法接受点击，起止日期均受影响。
- **修复** 弹窗内保留浏览器原生日期选择器，沿用原始日期值、校验和查询参数。弹窗外继续使用原有中文日期控件。生产需重启 WMS 服务生效。
- **同类点已排查** 检索模板、公共脚本和动态初始化入口，原生 dialog 内静态日期框仅发现 historyStart、historyEnd。发货日期、签回日期、列表查询与其他非弹窗日期保留原行为。未改历史查询接口、七天范围、库存或跨越配置。
- **回归** tests/test_web_page_assets.py 覆盖弹窗打开前和动态初始化。修前及仅撤销修复时断言失败。隔离 Chrome 仓管和销售从菜单打开新增发货，两个日期均可选。七天请求和两页合成运单查询通过，超过七天仍拒绝。
- **生效确认** 隔离环境已验证。目标提交 CI 和生产生效分别核对，现场待确认。

### BUG-2026-12-24-004: 发货换票继承旧信息、跨越别名重复登记及查询结果与当前条件不一致

- **根因与影响** 按原承运方文字查重，跨越别名可重复登记。换单仅解绑附件，旧签收和运费仍在，省略签收时间会漏检最终值。跨越退回只检查轨迹，多个时间直接互相覆盖。历史超时或无记录中止查轨迹，日期变更不清空已查结果，范围错误误报 502。
- **修复** 新写统一跨越名称，写锁内再查旧别名。同票更正与换票分开，换票重置签收和运费，关价限制换票。检查最终签收时间。退回或时间冲突停止建议和查费。历史超时或零条仅展示匹配轨迹，区分错误，日期变更及关窗废弃旧结果，非法日期返回 400。历史图片分开授权查看和下载，新工具成套复制数据库及新旧回单并校验。生产需重启 WMS 服务生效。
- **同类点已排查** 检索发货列表、选单下推、新增编辑、工作台、查询与归档、财务查看、历史单接口、日期脚本、测试及备份脚本。未发现 Android、AI、打印、报表、导入导出另有该发货保存入口。库存、送货单签回、线上任务与存量数据不变。原数据库备份仍需另配回单。
- **回归** tests/test_shipment_receipts.py、test_kye_api.py、test_shipment_browser.py 与 test_shipment_snapshot.py。旧版隔离回退 17 项复现。隔离 Chrome 核对别名拦截、日期变更及分页、退回提示、价格关闭与换票、财务下载历史原图。平台响应均为模拟。
- **生效确认** 待确认。目标 CI 及现场分别验收，未调用正式跨越接口。

### BUG-2026-12-25-001: 库位调拨测试后，分仓标签测试误读库位余额

- **根因与影响** 新增跨越账单测试改变按文件名分组的顺序。90d665c3d 的 WMS CI 分组 6 中，标签库存用例预期 12，实际 0。隔离库中按顺序运行调拨审计与统一打印测试可复现。前一用例启用库位，后一用例只准备仓库流水，却继承了库位模式。
- **修复与同类点已排查** 检查调拨测试夹具、标签库存服务、入库单标签入口和标签回归。仅在分仓标签测试中确认内存库并明确关闭库位模式。保留两仓 12、5、合计 17 及排除错误总账 999 的原断言。未改应用逻辑或生产配置。
- **回归** tests/test_transfer_stock_audit.py 后接 tests/test_unified_print_registry_20261216.py。修正前及隔离回退均 16 通过、1 失败，均为 0 与 12 不符。修正后同顺序连同标签、跨越、销售发货和报表共 201 项通过。
- **生效确认** 待目标提交 CI 核验。仅测试前置条件变化，无需单独部署。

### BUG-2026-12-25-002: 查件复用发货回单清单时新增跨路由业务依赖

- **根因与影响** b1199a72a 的查件接口直接导入回单路由的私有函数 `_listing`，还构造了查件不需要的历史附件。非注册业务引用从 11 增至 12，触发 WMS CI 的架构检查和两个分组的同一约束。
- **修复与同类点已排查** 参照 BUG-2026-12-22-022，检查全仓路由依赖、回单文件链接、查件、发货信息及相关测试。新增引用仅此一处。两处入口共用 `services.shipment_receipts.active_receipt_files`，原路由保留注册、历史附件和访问控制。未变更查件接口字段、数据库或跨越请求。
- **回归** 新增跨路由依赖断言及两入口当前附件清单一致性测试。旧版与隔离回退均复现额外导入 `_listing`，原图读取通过。修正后查件、发货及相邻回归 322 项通过，架构全量 9 项达标，非注册业务引用恢复为 11，静态规则 0 违规。
- **生效确认** 待目标 CI 及现场验收，未部署。

### BUG-2026-12-26-001: 调拨新增分两处操作，同类单据从列表打开多余页面

- **根因与影响** 调拨列表只在弹窗中录入表头，录明细还要再进单据。部分列表新开标签或编辑先到只读态，复制后需回列表找新单。
- **修复与同类点已排查** 调拨和手工盘点直接进入原整单表单，带入选择的仓库。保留全盘、分类及扫码入口。调拨、盘点可按权限在原单复制或删除草稿，复制回传新单 ID，保留幂等回执。桌面同类单据普通点击沿用当前工作区，区分编辑和查看，保留主动新开、跨单联查、打印和导出。检查 25 类桌面单据、路由别名、权限、翻单与返回、移动及脚本调用。未改变过账、反提交、库存计算、历史数据或移动端专用作业。
- **回归** 隔离基线 348 项通过，撤回本次修复保留用例后 8 项按预期失败。浏览器逐类打开 25 个入口，调拨实测调出 4 后两仓从 70、80 变为 66、84，反提交恢复，取消修改、复制及删除副本后原单不变。调拨新增、原单和盘点新增各检查 24 种宽度。未对每类单据逐一过账或做真机、实物打印验收。
- **生效确认** 待目标 CI 与现场验收，生产需重启 WMS 服务生效。

### BUG-2026-12-26-002: 跨单种打开和恢复标签时重复创建单据工作区

- **根因与影响** 标签按完整地址去重，列表和整单只有部分同类跳转复用。调拨、盘点和采购入库连续打开会产生三个单据框架。直接复用旧表单又会遗留控制器、查找状态和来源回跳。
- **修复与同类点已排查** 业务地址共用一个活动单据框架。列表作为查找区与当前整单原位切换，按业务类型保留或重新绑定表单节点。校验响应、账号、角色和文档版本，切换时释放上一单监听和计时器，保留输入保护和来源返回。检查 25 类标准单据、工程用料总表、关联与独立寄件、报表联查、审批待办、历史链接及移动入口。保留非单据标签、主动新开、批量操作和打印预览。未改授权、过账或库存写入逻辑。
- **回归** 隔离基线 304 项通过。撤回本次实现并保留回归用例后 5 项失败。Chrome 合成数据连续跨类型切换保持同一文档，调拨 4 后两仓 70、80 变为 66、84，反提交恢复。覆盖复制删除、未保存继续与放弃、查找及逐层返回。单页入口核验不代表所有角色和动作均完成业务验收。
- **CI 复核** 7d815656b 首轮未通过。嵌入页 body 约定、导航资源固定校验和期初独立脚本作用域均有回归。恢复原外壳及原导航资源，在单据工作区更新面包屑，将工程栏目标记放在工作台容器，期初数据绑定到控制器执行环境。保留原校验、文件摘要和测试断言。
- **生效确认** 未部署，生产需重启 WMS 服务生效。逐类完整业务实操、手机和 Android 真机、实体打印及现场首次使用者仍待验收。

### BUG-2026-12-26-003: 产品入库查找、全选和导出兼容旧参数

- **根因与影响** 菜单及查找沿用新增简写 product，列表只认 product_in，可能展示其他入库业务。
- **修复与同类点已排查** 统一生成 product_in，列表、全选和两处导出兼容旧别名。待打选择按用户、业务类型隔离。保留全部入库及工单下推。
- **回归** 仓管旧地址在默认甲仓由混合 25 行变为产品 22 行，乙仓另有产品 1 行。另用 24 张产品单跨两页核对所选 ID、批打清单、首末预览与无价导出。菜单及展开查找均进入产品列表，新增隐藏字段为产品入库。回退再次混种。 仅合成环境专项证据，未覆盖全部业务写入。
- **生效确认** 待目标 CI 与现场验收，生产需重启 WMS 服务生效。

### BUG-2026-12-26-004: 同类菜单重入替换整单

- **根因与影响** 外层按地址比较，普通菜单与明确定位不分，原单被查找区替代。
- **修复与同类点已排查** 显式传递普通菜单意图，按已载入业务类型激活原单，明确新增、查找、跨单种和单号继续定位。相邻回归发现非单据入口多传空参数，已恢复物料等原有双参数调用，退出链接仍不接管。
- **回归** 原单或只读结果 15 类重复点菜单保持原单。回退调拨、产品入库、MRP 再次跳回列表。 仅合成环境专项证据，未覆盖全部业务写入。
- **生效确认** 待目标 CI 与现场验收，生产需重启 WMS 服务生效。

### BUG-2026-12-26-005: 直接新增翻阅至末张后无法返回空白

- **根因与影响** 翻单只认识真实相邻 ID，保存后地址也可能带 nav_new。
- **修复与同类点已排查** 仅本次空白表单连续翻阅保留来源，核实类型、仓库、末张及新增入口；查找、保存及其他切换失效。
- **回归** 16 类实测返回空白。领料前后各翻两次，盘点选乙仓。普通末张及复制 URL 禁用；撤回空白目标后领料、销售订单再次停在末张。 仅合成环境专项证据，未覆盖全部业务写入。
- **生效确认** 待目标 CI 与现场验收，生产需重启 WMS 服务生效。

### BUG-2026-12-26-006: 原单点新增再返回跳过原单

- **根因与影响** 新增按翻单替换处理，来源栈缺少当前单。
- **修复与同类点已排查** 原单新增按联查进入；保留来源地址、行列位置及滚动信息，按账号角色和当前地址恢复。加载失败保留原栈。
- **回归** 16 类新增返回原单。调拨第 2 页进入原单，输入 9 后继续编辑仍为 9.00，放弃后逐层回原单和原页。回退再现跳过原单。 仅合成环境专项证据，未覆盖全部业务写入。
- **生效确认** 待目标 CI 与现场验收，生产需重启 WMS 服务生效。

### BUG-2026-12-26-007: 手机查找区打开原单丢失移动模式

- **根因与影响** 捕获阶段打开整单先于移动外壳处理链接，查找分支仅处理嵌入。
- **修复与同类点已排查** 请求前复用 WmsMobileUrl，保留嵌入、下载、签名与电脑版例外。
- **回归** 仓管、采购、销售、生产在 390 和 320 像素各 7 类保留移动模式，刷新返回单层导航。回退调拨和领料再见两个标题。 仅合成环境专项证据，未覆盖全部业务写入。
- **生效确认** 待目标 CI 与现场验收，生产需重启 WMS 服务生效。

### BUG-2026-12-26-008: 入库原单跨到出库时物料搜索脚本重名

- **根因与影响** 出库明细脚本的五个 var 与原入库明细脚本的 let 在同一个窗口冲突。
- **修复与同类点已排查** 出库物料搜索临时状态与入库统一用块作用域，由原控制器闭包访问。
- **回归** 从产品入库切到领料、再切回产品入库和其他出库。修复前两次声明错误，隔离模板修复后无该错误。新增隔离检查命令为 `python scripts/run_ci_isolated.py -- node tests/document_workspace_browser.cjs`。 仅合成环境专项证据，未覆盖全部业务写入。
- **生效确认** 待目标 CI 与现场验收，生产需重启 WMS 服务生效。

### BUG-2026-12-26-009: 期初库存与销售出库重复点击本业务菜单退出当前单

- **根因与影响** 复核 BUG-2026-12-26-004。期初只认长列表地址，销售出库只认带类型的出库列表。实际侧栏使用短地址和销售选单页。工作区脚本先于单据控制器就绪时还会过早判断。空白单退出，已录入的单据可能弹出离开确认，未发现自动过账证据。
- **修复** 仅普通菜单按实际单种精确匹配。即时与加载后共用分发，加载中以后一次意图为准。只为前台期初单主动恢复输入焦点，沿用现有单据和来源。期初物料输入框回焦复用仍在显示的同一关键词候选，实际输入继续查询。无数据库、权限、库存或写入接口变更。
- **同类点已排查** 对照 `test_document_toolbar_registry.py` 的 25 类、实际侧栏和历史链接，并按业务名、别名、模块、调用清单反查。下列“排除”限本次触发条件。

模块与入口 | 判定及依据 | 修复位置 | 用例与结果
---|---|---|---
期初库存、财务期初明细 | 已修。opening_stock.py 双路由，base.html 和 app.js 用 /opening_stock，旧判断只认 /opening_stock/list | document-workspace.js keepsMenu | menu_reentry.cjs 首次查找、真实新增、直链录入、查看、编辑、财务、两个别名、跨标签及放弃确认
销售单（销售出库） | 已修。sales.py /sales/outbound_selection 是销售出库普通菜单的起点，也有明确选单入口 | 同上，仅销售出库命中 | 销售单重点击保留，原表单明确选单仍可进入。领料、其他出库及采购退货反测由 frontend_tabs_restore_capacity.cjs 覆盖
加载过程、旧标签和非单据页 | 已修。父页曾在整单类型确定前调用 open，旧标签恢复不用普通菜单意图 | app.js 分发与 pendingUrl、document-workspace.js 焦点 | 延迟整单响应、分段传送同一原始响应、队列覆盖、切回及后台不抢焦点
期初物料候选 | 已修。恢复光标会重发物料 GET | pages/opening-stock.js 两种明细行 | 选取 SYN-M，重点击请求增量为零
采购候选输入 | 已排除。实测通用回焦会额外查询供应商，故不对其他编辑器主动聚焦 | document-workspace.js refocus 限期初 | 采购订单、采购入库输入框重点击分别核对请求增量
其他普通菜单 | 排除。调整、工单领料、产品 BOM、报价、调拨、采购/产品/其他入库、普通领料、其他出库、采购退货、售后、采购申请及订单、发货、工单、委外、盘点和只读 MRP | 无单独改动 | Chromium 18 类新增及 MRP 重点击保留原页
销售订单、销售退货、委外发料及收货 | 排除。前两项 data-document-new，后两项从关联入口明确进入，无独立普通侧栏 | 保留原路径 | 明确新增及委外历史路径按原意定位。委外预加载的物料 POST 只读
工程用料总表、关联寄件、独立寄件 | 排除。合同联查、指定发货单及查件区均非本类菜单 | 无 | 查 match、document-return.js、kye-booking.js。未实办寄件
手机、Android、扫码、AI、审批、待办、报表、分享、导入导出及打印 | 排除。窄屏提前返回，原生接口及扫码按作业入口，openFrom / 普通 open、带参数的查询和独立文件路由不传菜单意图 | 无 | 反查 base、mobile-app-shell、native_api、ai-assistant、approval、index、report_view、document-share-and-visits、batch_import、print_registry 和脚本。手机产品入库实测，其他以源码及相邻测试为限，未测真机和实体打印

- **回归** 基线 74814b896 的 99 个文件 1199 项通过，旧测试没有锁住菜单别名。新增 Node 和 Chromium 用例，按 R8 仅在隔离副本撤去本项修复重现额外列表 GET。另核明细滚动、选中单元格、未保存内容、单一工作区、首个业务请求及前后台标签。合成两仓 20、5，总账 25，两条流水未变。浏览器入口 `python scripts/run_ci_isolated.py -- node tests/document_workspace_browser.cjs`。
- **生效确认** 本地隔离验证，目标提交 CI 和现场生效另核。未部署、未重启。

### BUG-2026-12-26-010: 跨越预约在途补录、查件归属与签回口径等十项修复

- **基线** 461 版 55e7fa832，原八个模块 110 项通过。462 版 fdb54252d 已比对，未改动本次业务文件。旧用例没有覆盖下面的异常组合。全程使用隔离合成库。生产需重启 WMS 服务生效。
- **根因、修复与回归锁** 同一条寄件、查件和绑定链路分项核验。回归入口在 tests/test_kye_booking.py，原有 API、企业、账单、发货及回单断言保留。

序号 | 原因及风险 | 修复位置与复验
---|---|---
1 | 在途和待核共用状态，网络返回前允许抢先补录，可能丢号 | kye_booking 先提交发送中，短事务复核版本与状态。重复响应幂等，冲突保留双方证据，落盘失败只重试本地。test_inflight_prevents_manual_override、test_finish
2 | 查重漏了待确认和独立寄件 | _bill_taken 在写锁下复查三表和冲突单号，绑定时仅豁免原订单。test_pending_exclusive、test_bill_taken
3 | 独立寄件结果不明时没有核实入口 | sales_logistics_verify 复核状态、订单、账号范围及凭证，记录操作人和结果。发送超过五分钟只允许核实，不自动判失败。test_sales_logistics_verify、test_recoverable
4 | 解除关联仅还原部分字段 | kye-booking.js 整组恢复，丢弃修改前确认，旧核对失效。test_linked_contact_restore
5 | 原客户与送货单客户可不同，绑定前缺少核对 | sales_logistics_bind 重读来源，校验经办人、原票及送货单资料的签名和明确确认。test_binding_requires_difference_review、test_sales_logistics_bind
6 | 绑定后只按目标单检索 | _local_orders 依同范围、发货记录、原订单号读取原客户，不增加行数。test_binding_preserves_customer、test_original_customer_after_previous_binding
7 | 失败尝试共用了成功票签回 | 查件筛选和列表限生效票统计签回及归档。test_failed_retry_receipt_counts
8 | 精确单号缺 pageTotal 时各入口金额不一致 | kye_api 区分唯一账单预览与可供人工确认的实收，缺页数不填入，退回或签收矛盾不采信。test_bill_preview_without_page_total
9 | 本地预约仅按环境取用，无法验证企业归属 | 预约 JSON 存现有企业范围摘要，不改表。旧记录不推定归属。同号多份快照只取当前范围。test_scope_change、test_same_scope、test_blocked_bills、test_kye_track_records
10 | 公司简称被当成姓名 | kye-input.js 和 kye-addresses.js 拆分公司、姓名、电话和地址，歧义时保留原文让经办人核对。test_parse_company_before_name

- **同类点已排查** 查 KyeBooking、KyeDispatch、KyeWaybill、SalesShipment、ShipmentReceipt 的读写及别名。覆盖独立与关联预约、企业运单、同步、地址、再来一单、发货编辑、查件、回单查询归档与历史附件。反查移动、Android、AI、导入导出、打印、报表、脚本和通用测试，未发现复用该预约写入口的另一条主链。保留本地发货和回单查看权限，不动库存、出库或已存历史记录。未覆盖真机、实体打印或生产权限。
- **生效确认** 2026-12-26 隔离浏览器实测换客户取消、地址识别、不同客户绑定、仓管核实后销售旧页拒绝、合成原图预览与归档下载。官方沙盒一笔普通寄件成功，测试历史和样本轨迹成功，一票返回两项回单资料。其他票查图被拒，账单 10107，未得到有效回寄单号。现场生效待确认，未部署，未重启。详见 docs/SALES_WORKFLOW.md。

### BUG-2026-12-26-011: 离线升级预览未拦截跨表、视图及计划内索引重名

- **根因与影响** f81d3d28d 的 plan_schema_upgrade 只在给既有表补普通索引时按原名比对现有索引。新表、增列带唯一约束、大小写同名、同批 DDL 或与表及视图重名时，预览可能给出不可执行的计划，执行时才失败。
- **修复** app/schema_upgrade.py 在单次计划内按 SQLite ASCII 名称规则共用占用表，逐一检查表、显式索引及增列唯一索引。保留 blocked、事务回滚及只读预览契约，不自动改名或删除任何对象。
- **同类点已排查** scripts/upgrade_schema.py 的预览与执行、scripts/repair_wms_foreign_keys.py 的升级准备和 apply_schema_upgrade 消费同一计划，存在阻断时停止。启动校验只读对照元数据，路由、移动、AI、报表和打印不生成该升级计划。未对生产或历史现场库执行 DDL。
- **回归** tests/test_schema_upgrade_index_ownership.py 覆盖新表、补列、已有表、同批索引、表和视图占名、计划新表、反向表名冲突和正常建表。独立 SQLite 合成验证基线 1/9、修复 9/9、隔离回退 1/9、恢复 9/9，核对拒绝前后库内容。
- **生效确认** 2026-12-26 合成库已验证，目标提交 CI 与发布现场待确认。未部署。

### BUG-2026-12-26-012: 架构门禁漏判包导入并误判部分相对模块

- **根因与影响** f81d3d28d 的 scripts/lint_architecture.py 逐层按字符串比对，未统一解析限定包、别名和相对层级。真实反向依赖可能通过 CI，包内同名模块也会被误拦。
- **修复** AST 按来源包还原静态导入路径，保留路由对应用的硬门禁与仅导入 register_ 注册函数的例外。共享服务落地后，业务跨路由上限 11 降为 8，AI 到路由 2 降为 0 并启用硬门禁。
- **同类点已排查** 服务到路由、路由到应用、路由到业务路由、AI 到路由、模型到服务五类由同一解析器判定。模板、启动顺序、模型注册四项检查不依赖该解析逻辑。未覆盖运行时动态拼接模块名。
- **回归** tests/test_architecture_import_rules.py 合成包及局部导入，旧代码 11 个子例失败，修复通过，隔离回退 11 个子例失败，恢复后通过。全仓 lint_architecture.py --full-gate 9 项通过。
- **生效确认** 2026-12-26 本地脚本及回退验证通过，目标提交 CI 待确认，脚本不改变生产业务数据。

### BUG-2026-12-26-013: 单据翻页后原页面延迟回调仍可跳转或刷新

- **复现与根因** 关联 BUG-2026-12-22-021。Chrome 离线合成页提取模板中的延迟导航回调，调用真实 WmsSheet.turn 后旧回调会离开新页。门禁按单行搜索 setTimeout，遗漏跨行写法、采购申请、委外主页与期初保存和导入。可能覆盖新页面输入，不据此认定现场丢单。
- **同类点已排查** 通用表单、入库详情、出库详情、采购订单新增与详情、采购申请新增、委外、期初 JS。普通和嵌入页面分别核对。移动、AI、打印和接口无此页面生命周期。非导航的输入防抖、持锁 Promise 不按延迟导航替换。
- **回归** tests/test_architecture_sheet_timers.py 复现 5 项静态检查偏差。tests/test_frontend_document_unification.py 及隔离 Chrome 核对翻单清理和未翻页正常导航，记录详见专项验收。未操作生产单据。
- **修复与结果** 7 个表单模板及期初脚本共 15 处导航改用 WmsSheet.timeout，组件缺失时保留原回退。离线 Chrome 逐一验证旧码触发、修复保留输入、隔离回退复发、恢复再次通过，以及未翻单和无组件的正常跳转，6 组共 90 项。架构门禁增加采购申请及委外主页，识别多行回调。列表页的锁定及延迟行为另行核对，未以回调模拟替代整套业务办理。
- **生效确认** 2026-12-26 隔离验证，CI 及现场待确认。生产需重启 WMS 服务生效，未部署、未重启。

### BUG-2026-12-26-014: 跨越查件费用提示混淆、同票旧金额残留和寄件回执丢失

- **复现与根因** 关联 BUG-2026-12-26-010。零条、非唯一、超时和签收冲突混用查费失败提示。单独账单与轨迹对缺失签收时间的处理不同，两次查询只按操作类型隔离，旧金额和慢响应可能覆盖新结论。零条首包若返回一页空表会被当成分页变化。寄件部分校验延至提交后才发现，网络丢回执时无法精确找回本次请求，旧版冲突原因也可能丢失。
- **修复** 查件增加近 30 天寄付账单入口，明确只含已出账记录，按报单时间和寄件手机查询。单票核对签收证据并区分无账单、授权、超时、冲突和预览。两个查费动作互相淘汰过期结果，空首包只接受零条、空数组和合法分页。寄件定位错误字段并保留输入。独立、选单和原发货预约按企业、环境、操作人及本次请求键读取本地回执，未知结果只回查，禁止自动重发。无新增表，旧记录不猜归属。
- **同类点已排查** 查件、发货信息、登记和编辑、企业同步、账单弹窗、历史、路由、回单、直寄和绑定、权限和关价、查询脚本与 Node 夹具。移动及 Android、AI、导入导出、报表和打印未发现独立跨越下单或查费实现。保留旧版单独账单请求契约，不自动写入运费、签回、库存或真实订单。
- **回归** 独立合成库原有 136 项通过，新增回归在旧版复现，最终跨越与发货 170 项通过。Chrome 经销售菜单验证手机筛选、历史拒绝后转账单、7 种费用状态、回单原图下载、寄件纠错和丢失响应后仅一次提交。测试见 test_kye_api、test_kye_bills、test_kye_form_checks、test_kye_recovery。月度状态复算补列此前已登记的 011 至 013 及本条，不修改历史基数。
- **生效确认** 2026-12-26 隔离验证。官方沙盒历史样例可读，账单返回 10107。正式只读抽查按单号和按报单日期账单可查，按寄件日期历史仍返回 10108。平台未知结果仍需凭证核实。目标 CI 及现场待确认，生产需重启 WMS 服务生效，未部署、未重启。

## 已修复并纳入回归 · 列表脚本策略切换（2026-12-27）

合并并行提交 2cc5feb44 后，入口拆分原本地记录 011、012、013 顺延为 016、017、018。合并 01d5165fc 后，原本地 014 盘点查询顺延为 019。远端已有台账号与 AI 任务号不变。

### BUG-2026-12-26-016: 从严格脚本策略的入库、出库和售后列表原位打开单据时部分操作失效

- **状态** 已修复，2026-12-27 在隔离环境验证。下文保留 12 月 26 日历史记录，最新验证见条目末尾。
- **基线与复现** 2026.12.462，277f84e917f3dc181eee33bd25b4dd2398b638fa（对比 56e26576d 仅增加测试），隔离 Chromium 156、合成管理员。每次用全新页面直接打开新增地址作对照，再由相应列表的新增链接转入，均用 embedded=1。点击添加行，比较实际表格、焦点与 securitypolicyviolation 的 enforce 事件。三组无业务写请求。
- **根因** 列表端点经 services/material_form_policy.py 追加独立 CSP，禁止内联事件，仅允许同源和指定哈希脚本。document-workspace.js 原位导航、document-sheet.js 的 turn 和 start 在原文档解析并挂载目标，列表策略仍然生效，目标表单的内联控制器和事件被拒绝。旧列表 05-B1 策略和单据工作区历史见 613eefef5、7d815656b、2fdf666f7。单独读取两个页面和检查脚本未捕获异常不足以发现问题。
- **同类点已排查** 九个严格策略端点与 base.html 查找区交集为下列三个列表端点、五个 URL。核对 25 类单据、27 个表单模板，静态候选不计为已复现。

模块与入口 | 判定及依据 | 修复位置 | 用例与结果
---|---|---|---
产品入库 | 已复现。/in_order?type=product → /in_order/add?type=product | 待修 | 直达 6 空行并聚焦，列表转入仍 6 行但未聚焦，9 条违规。列表复制成草稿后原位打开新单另见 15 条事件违规，未执行完成或删除
领料出库 | 已复现。/out_order → /out_order/add | 待修 | 直达 1 行并聚焦，列表转入 0 行且点击后仍为空，9 条违规
售后出库 | 已复现。/after_sale_out → /after_sale_out/add | 待修 | 直达 30 行增加到 31 行，列表转入 0 行且点击后仍为空，10 条违规
其他收发、采购、销售和跨单据 | 两个 other 别名共用列表端点，采购、销售、退货及其他单种经同一工作区载入内联脚本时有同类风险 | 待逐入口验证 | 对照三个 routes 文件、document-browse.js、document_toolbar_registry 与 phase05_document_lists，未遍历所有角色、目标和翻单方向
物料、单位、分类、手机物料和档案打印 | 其余六个严格端点不属于单据查找区 | 无 | 核对 base.html 与策略注册表，仅排除此触发条件。手机网页打开上述列表仍需复测
安卓、AI、报表、打印、导入导出与脚本 | WmsApiService 的原生 JSON 列表不挂载 DOM。AI、审批、报表跳转按目标工作区复核，独立导出和打印预览不继承原页面策略 | 待核共享页面动作 | 核查 native_api、mobile、ai-assistant、report、document_print、batch_import、export 和菜单、浏览器测试。合成入库列表筛选导出及 Excel 预览通过，未测真机或实体打印

- **后续验证** 不可放宽 CSP、另开整单页或执行字符串。需按控制器逐步迁出内联代码，改为同源静态资源及显式事件绑定，验证权限、重复挂载与解除、跨单种、历史链接、未保存保护、保存和库存。现有 tests/document_workspace_browser.cjs 已覆盖列表转入和标题，仍须补充直接与列表转入后实际操作、CSP 事件及请求数断言。修复前后和隔离撤销、恢复后分别复验。本次无修复可回退。
- **生效确认** 待确认。仅合成库复现，未部署、未重启，现场未验。

- **追加复验（2026-12-26）** 74df66f7b708fd385457950a5495824c0f69884d，隔离 Chromium 156、合成管理员。原三组直达和列表转入结果与拆分前相同。另测以下四组，均在直达新增页时有 6 个空行，点击添加物料后能聚焦。经列表原位转入时，添加物料事件均被强制策略阻止且未聚焦，无业务写请求。

列表与新增入口 | 转入后点击前后行数 | 强制策略拒绝次数
---|---|---
采购入库 /in_order?type=purchase_in → /in_order/add | 6 → 6 | 9
其他入库 /other_in_order → /other_in_order/add | 6 → 6 | 7
其他出库 /other_out_order → /other_out_order/add | 0 → 0 | 8
采购退货 /out_order?type=purchase_return → /out_order/add?type=purchase_return | 0 → 0 | 12

- **影响范围更新** 同一根因累计确认 7 个列表转新增场景，覆盖 3 个列表端点的 5 条路径，含两个 other 别名。新增四组仅在上述候选版补测。仍未修复，销售出库、销售退货、跨单据方向、所有角色及移动真机未逐项验收，生产生效待确认。

- **2026-12-27 整改与复查** 在 document-sheet.js 校验同源、当前用户、角色与单据签名之后，比对当前文档与返回片段的脚本策略。跨策略时在当前标签重新加载目标原始文档，避免继承列表的脚本限制。document-workspace.js 保留返回栈和一次性焦点定位。同策略翻单保持原流程，无新增脚本授权。跨策略会多一次 GET。
- **回归** tests/workspace_script_policy.cjs 接入 document_workspace_browser.cjs 和 material_browser_check.cjs。隔离 Chrome 直接打开 7 组对照正常，从产品、采购、其他入库，普通、其他、采购退货出库和售后出库列表进入均复现。改后 7 组均可插行或聚焦。撤回修复复现拦截，恢复后通过。继续编辑、放弃返回、PC 标签和移动视口重载已测，前后相邻测试各 23 项及 6 子用例通过。未用现场账号或办理真实单据。全角色、销售来源全链与真机未穷尽。
- **生效确认** 待确认。未部署，现场需刷新静态资源并复验。

## 已修复并纳入回归 · AI 运行统计（2026-12-27）

### BUG-2026-12-26-015: 普通模型调用的运行记录缺失，异常分支会回滚调用方未提交数据

以下保留 12 月 26 日复现与当时结论。修复记录见条目末尾。

- **触发与基线** 既有 AI-C15 运行指标，关联 AI-ASSISTANT-HISTORY-001 及外层请求幂等。56e26576d 已有此实现，历史 BUG-2026-12-09-006、877beb6b1 曾补充 AIRun 写入。2026.12.464、f3637c131 隔离合成管理员真实登录，模拟模型 HTTP 返回。普通文本调用成功时，`_record_llm_run` 的 hashlib 全局名称不存在。嵌套异常处理回滚当前 Session，已 flush 的合成标记随事务消失，新增运行记录为 0。实际用户响应仍可为 200。
- **根因与风险** app.py 只有其他函数内的局部导入，无全局绑定。仅补导入会启用原有共享 Session 提交，且 Web 助手已有外层运行记录，可能造成一次请求重复计数。反事实试验用同一进程临时绑定标准库，事务事件捕获了提交企图并主动阻断。独立 HTTP 对照中单次请求生成 2 条 AIRun，响应与消息分别指向不同记录。两组原请求重放均未新增调用或消息。
- **同类点已排查** 结合语法树、全局符号、请求与运行 ID、消息、事务、客户端、测试和历史台账核查。未发现同类全局 hashlib 缺失的第二处实现。

模块与入口 | 判定及依据 | 修复位置 | 用例与结果
---|---|---|---
app/app.py 普通对话及 ai/idempotency.py、ai/history.py | 1 处共享记录函数缺名。外层按请求创建 AIRun，内层写历史关联失败 | 暂不改 | 合成 HTTP 原状增加 1 条外层运行，助手消息无关联。临时绑定后增加 2 条，响应和历史关联不同
报表、入出库异常检查、AI 分析 | 仪表盘、入出库各 1、补货、库存健康、供应商评估、库位推荐、需求预测共 8 个端点复用同一普通模型调用 | 暂不改 | 静态追踪，未逐端触发，不能推断每个端点均有未提交数据
网页与 Android | Web 助手经统一请求幂等入口，Android assistant_chat 使用原生请求幂等后调用助手。流式模型生成器有独立执行路径 | 暂不改 | 仅普通 Web 助手实测。未对原生端或流式模型执行归因
运行面板、反馈、保留策略、脚本、打印与导入导出 | 运行统计、失败列表、反馈归属与保留策略消费运行 ID。未见其他同根因记账实现。原报表测试只核对源码中出现 AIRun | 无 | 静态排查，未操作历史数据或外部模型

- **R8 与建议** 本次仅登记。须先明确一次请求与一次模型调用的统计单位、已有运行 ID 复用方式及无外层幂等时的记录责任。修复不得由日志函数提交或回滚其他业务，须覆盖成功、失败、重放、历史、统计及并发隔离，再以新增用例完成失败、修复通过、隔离撤销失败、恢复通过和相邻回归。未执行上述修复验证。
- **2026-12-27 修复** AI-C15-FIX-RUN。按使用人确认，每次请求统计一条，已有请求复用运行号，独立调用单独记。app/app.py 只负责组装记录、失败提示及消息关联，app/ai/idempotency.py 在本次请求内按账号复用 ID。独立记录使用同一数据库连接的保存点，避免提前刷新业务脏数据。已有写事务由调用方决定提交或回滚。日志异常仅记录异常类型，不结束调用者事务。
- **回归** tests/test_ai_run_accounting.py 覆盖助手、仪表盘、失败和重放、同一请求多次调用、跨账号、内存与文件库、写锁、触发器和脏对象。隔离原版 14 项失败，修后 14 项通过，撤回后 14 项再次失败。独立助手和报表经 HTTP 使用模拟模型。其余 7 个独立入口复核共享调用路径，未逐个实测业务响应。未接外部模型或实际设备。
- **恢复复验** 14 项全部恢复通过。合计 116 项通过，2 项 Linux 专属跳过，原有 93 个用例状态逐项一致。集成回归用例按 A9 命名为 test_record_chat_run。
- **生效确认** 待确认。仅隔离复验，尚未部署，生产需重启 WMS 服务生效。

## 已修复并纳入回归 · AI 查询降级（2026-12-26）

### BUG-2026-12-26-017: 拆分 AI 存储回调后无应用上下文时记录告警再次抛错

- **基线与触发条件** 2026.12.463，b1f9532a61e25b7bb3e897dd54254e639a437250，隔离合成环境、无登录态、未进入 Flask 应用上下文。直接调用下表各组首个查询，四次均报 Working outside of application context，原约定为告警后返回空列表或空对象。预检相邻 204 项通过，未覆盖该条件。未观察到有上下文的页面或线上故障。
- **根因与修复** 7a29336f9、67e8bae0c、556b58e32、b3d4c21c3 将实体应用的 logger 换成 current_app 代理。ORM 缺少上下文时先抛错，异常处理访问代理再次失败，覆盖原有降级结果。四模块按 ai/documents/attachments.py 的惯例用 logging.getLogger('app')，不创建上下文，不改查询、权限、事务、告警内容或数据清理规则。
- **同类点已排查** 从拆分前后差异、Flask 导入别名、异常块日志调用及注册回调反查路由、服务、模型、定时任务、页面和测试。四个文件共 18 处告警，其中 10 个只读降级点纳入 tests/test_ai_store_fallback.py，另 7 处先回滚、1 处先查执行人，仍须有效会话，仅共用同名日志器。

模块与入口 | 判定及依据 | 修复位置 | 用例与结果
---|---|---|---
AI-R12-FIX-LOG-012 知识版本 | app 兼容导出，全部版本预检复现，同查已发布、按键已发布、按键历史 | app/ai/knowledge_store.py | 4 项，预期空列表或 None
AI-R09-FIX-LOG-012 字段反馈 | ai_field_feedback 的当前与基线指标共用回调，直接调用复现 | app/ai/documents/feedback_store.py | 1 项，预期空列表
AI-R13-FIX-LOG-012 并发控制 | ai_ops_controls 的锁查询预检复现，同查重试和人工确认 | app/ai/ops/agent_run_store.py | 3 项，预期 None、空列表、None
AI-R14-FIX-LOG-012 数据保留 | ai_ops_controls 的清理日志预检复现，同查定时预览与管理页共用的过期记录 | app/ai/ops/retention_store.py | 2 项，预期空列表
已有服务及路由 | ai/history 判断上下文，ai/routes 由请求进入，in_order 的代理属于原路由。对比拆分前源码未发现其他本轮引入的同类日志代理 | 无 | AST 与差异核查，未对存量路由逐一注入无上下文故障
网页、JS、移动端、Android、报表、打印、导入导出、脚本与配置 | 反查实际回调名、注册参数及消费点，未见客户端或其他脚本脱离请求直接持有这些 Python 回调。后台清理预览已计入数据保留 | 无 | 查 notifications 与 test_debt_notification_contracts，未做真机、真实打印或生产验证

- **回归** 参数化用例核对缺上下文时的真实 ORM 异常降级、告警文字和调用前后上下文。相同 pytest 命令在四个只读隔离快照运行。修复前 61c5f0828 全部 10 项在告警处抛出上述异常，修复后 7a72e87e6 全部通过，仅撤销四文件的修复 473c11b80 全部 10 项同因失败，恢复后 0fb4d05f4 全部通过。此处短标识为隔离快照。对照 b1f9532a6，忽略日志接收者后四模块 21 个函数的 AST 无差异。
- **生效确认** 待确认。仅在本轮开发副本修正，目标提交 CI 待验，未部署、未重启。

### BUG-2026-12-26-018: 未绑定 WMS 价格回调的独立 Flask 上下文读取 AI 关价状态抛错

- **基线与触发条件** 2026.12.463，3fc17b468 拆除反向导入后，独立 Flask 应用上下文或测试请求中没有 wms_ai_prices_visible 绑定，原有价格判断返回 False，代理却报 KeyError。未发现已注册 WMS 页面泄价、库存或业务写入差异。
- **根因与修复** AI-C01-FIX-PRICE-20261216-001 的兼容修复。app/ai/legacy.py 已检查无上下文，却直接索引未绑定的扩展。缺绑定时沿用关价，有绑定时每次按当前应用调用原价格规则，不吞掉已注册回调的异常。
- **同类点已排查** 从价格设置、报告展示到历史和回执逐层核查。Web、移动和原生端消费同一输出。页面、Android、导出、打印、脚本及库存服务无独立按此键取值，助手与灰度回调要求正式应用注册，不能用关价代替其权限判断。

模块与入口 | 判定及依据 | 修复位置 | 用例与结果
---|---|---|---
AI 读查询、业务分析 | read_queries、business_reads 共四处 | legacy.report_prices_visible | test_ai_stock_value_visibility、test_ai_report_center_1222 通过
历史和幂等重放 | routes、idempotency 各一处 | 同一价格回调 | test_ai_replay_permissions、test_native_ai_replay_permissions 通过
建议与 V2 接口 | routes/ai_advice 一处、ai/v2_routes 五处 | 同一价格回调，无其他独立取键 | test_ai_binding_contract 通过，真实模型未调用

- **回归** 隔离 main 验证副本，tests/test_ai_price_unbound.py 和六个相邻文件。9ceac068e 两项同因失败，84 通过。d78c416d2 共 86 通过。仅撤销修复的 8971da8b9 同样两项失败，84 通过。恢复 74a17c880 后 86 通过。两对 Git 树分别一致。
- **生效确认** 本地隔离环境已验证，目标提交 CI 另验，未部署，生产待确认。

## 已修复并纳入回归 · AI 盘点状态核查（2026-12-26）

### BUG-2026-12-26-019: 盘点单草稿采用状态的旧查询函数把真实单据误判为已删除

- **触发与基线** AI-R17-F02-FIX-20261226-014。基线 56e26576d 已含错误。2026.12.464、f3637c131 隔离合成库中，以合成管理员调用 `_ai_f02_check_draft_adoption('check', 1)`。真实盘点单状态 completed，原判断服务认定有效。旧函数告警 CheckOrder 未定义后却返回不存在。全仓核查未找到在线路由、任务或注册回调实际调用这个旧函数，未证明当前质量看板误报。
- **根因与修复范围** 盘点分支引用不存在的 CheckOrder，捕获异常后传入空状态。只改 `app/app.py` 这一处查询为 InventoryCheck，与 `_AI_DRAFT_MODELS['check']` 和质量查询现有映射一致。保留查不到、空 ID、其他类型、有效状态判断及调用方事务，不接入新路由、不增写账。
- **同类点已排查** 复核模型声明、幂等草稿类型、注册入口、质量采样、上线验收、脚本及测试。应用入口无星号导入，运行期应用和 Python 内建名称均无 CheckOrder。历史来源可追到 aa3fe36ec。

模块与入口 | 判定及依据 | 修复位置 | 用例与结果
---|---|---|---
旧采用查询的 check 分支 | 1 处确认缺陷，真实盘点单被误判不存在 | app/app.py 的 InventoryCheck 查询 | tests/test_ai_check_draft_adoption.py 覆盖 pending、completed、同号入库与缺失盘点、空 ID、告警和调用方回滚
旧查询的其余分支 | in_order 与 purchase_receive 查 InOrder，out_order 查 OutOrder，transfer 查 TransferOrder，均已导入 | 无 | 两个入库键有同号对照，出库和调拨本次仅查源码。未扩展原函数未声明的其他单种
质量看板与上线验收 | ai/ops/quality_queries.py 的样本聚合已用 InventoryCheck 查实体，验收复用该查询 | 无 | 核查 routes/ai_quality.py、routes/ai_rollout_acceptance.py 和 ai_business_quality.html，未见对旧函数的调用
网页、移动端、Android、AI、报表、打印、导入导出与脚本 | 未见其他 Python CheckOrder 同类缺名，Android CheckOrderDto 是传输类型。验收脚本测试纯判断函数 | 无 | 静态核对调用、符号表和注册清单，未做现场验证

- **回归** 修复前相邻基线 165 项通过，新增 3 项为独立回归。隔离副本原码 3 项失败，仅改查询 3 项通过，撤销该行 3 项再失败，恢复后 3 项和相邻 165 项通过。两轮失败源码树均为 521391b8d2be2ff3a06d89f830b74f13aa2dfc44，两轮通过均为 0532587c7e2ceca6f18f3cc45249a090bf397ae9。
- **生效确认** 待确认。隔离合成库复现，生产未部署、未重启，目标提交 CI 单独验收。

### BUG-2026-12-27-001: 列表和导入的延迟导航会在翻页后清空新输入

- **复现与根因** 续查 BUG-2026-12-26-013。2026.12.465 离线 Chrome 真实工作区翻页后，53 个原回调均能触发旧导航。通用导入成功还依靠整页刷新释放忙碌标志，仅取消定时器会使新页无法再导入。
- **同类点已排查** 售后出库、入库、出库列表脚本，调整、盘点、期初、采购订单、采购申请、领料、销售订单、调拨列表，基础模板、通用导入和明细 Excel 共 14 份文件。只处理到期直接导航，等待 Promise、非导航定时器、提交请求和跳转目的不变。静态复扫工作区及共享脚本，移动原生、AI、打印后台无此翻页回调。
- **修复与回归** 成功导航交给 WmsSheet.timeout 并保留无组件兼容，卸载时释放导入锁。test_lookup_delayed_navigation 与 test_architecture_sheet_timers 增加行为及扫描范围检查。Chrome 原版、修复、撤销、恢复、留在当前页、无组件共 6 组各 53 个回调，另验证复制、批处理、失败重试、文件导入等 8 项交互。隔离前端套件原版 238 项、两处修复后 244 项通过。
- **生效确认** 2026-12-27 离线模拟响应与浏览器回归，未办理真实单据。目标 CI 及现场待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-27-002: 出入库千行本地草稿恢复反复整表重算

- **复现与根因** 2026.12.465 合成千行采购入库和领料本地草稿恢复分别触发 3001 和 4001 次全表数量刷新，逐行建行又触发列重排，操作长时间等待。
- **同类点已排查** DocumentDraft 默认恢复、出入库共用表单、现有批量追加、单行与空草稿、自定义恢复及只读字段。仅两页显式接入批量恢复，其他页面走原路径。保留字段事件、行来源、精度和收尾重算，不涉及后端、AI、移动接口、库存或历史行改写。
- **修复与回归** 复用批量追加及排序暂停，在 finally 中恢复原标志。test_stock_draft_batch_restore 只撤销应用改动后 3 项失败，恢复后 5 项通过。离线 Chrome 两页各核对 1、2、100、101、500、1000 行，千行数量刷新均降至 1 次，输入事件保留 7000 和 5000 次。单次恢复分别约 46.39→2.55 秒和 27.50→2.09 秒，非 P95。
- **生效确认** 2026-12-27 合成浏览器及独立前端回归。目标 CI 及现场待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-27-003: 跨越寄件在发送前授权失败仍待核，响应中断后缺少在线核对

- **复现与根因** 关联 BUG-2026-12-26-014。本机能找回原预约，但首次获取令牌失败与已发出后超时共用结果待核。旧查件只能手工填写核实依据，无法按原预约匹配运输凭证。待确认返回的候选号不能单独证明生效。
- **修复** 首次取令牌失败明确登记未发送。已尝试发送、令牌刷新失败或结果不明仍不重下。核实只读查询原候选号，缺号时按报单日期分段读全账单分页，按系统对接渠道和客户订单号严格匹配。检查轨迹单号、订单号、揽件或签收节点及时间，冲突、退回、超时、拒绝、信息不足时保留原状态。经办人确认前重新查证，在短事务内复核企业归属、状态、发货版本和单号占用并记录核实依据。
- **同类点已排查** 独立寄件、选单寄件、发货单预约、查件、手工登记、价格开关、企业授权、回单、账单与轨迹共用入口。移动端、Android、AI、导入导出、打印、报表及脚本未见独立同类预约写入。保持原有人工核实、签回、运费、库存和调价边界，不升级数据库。
- **回归** 独立合成库基线 170 项通过。最终移除本修复后 16 失败、9 通过。恢复后跨越与发货 195 项、相邻业务 129 项通过。覆盖取令牌前后中断、跨页和跨段查证、关价、候选号、并发确认、重复保存及浏览器交互。见 test_kye_not_sent、test_kye_online_proof、test_kye_online_ui。合成 Chrome 查件验证有无候选号两条核实路径。 核实保存超时锁定该票并可刷新，双断网仅一次寄件和一次核实保存。跨请求关价在原逻辑下复现 200，改为分页和保存前复读开关。
- **生效确认** 2026-12-27 隔离验证。官方只读沙盒历史和轨迹能返回样例，账单报 10107，未验证真实订单号关联。无充分凭证仍需人工核实。目标提交 CI 和现场待确认。生产需重启 WMS 服务生效，未部署、未重启。

### BUG-2026-12-27-004: 浏览器回归在单据首行初始化前读取行数

- **复现与根因** eff832bec 的 WMS CI 51982313784 第二次运行在其他入库报 missing initial rows。合成管理员从列表新增，延迟 in-order-add.js 900 毫秒复现。页面先挂空表体，再由控制器初始化明细，表体挂载不能证明明细就绪。
- **同类与修复** 检索浏览器回归中的 materialTableBody、rows.count 和脚本策略检查。material_browser_check.cjs 与 document_workspace_browser.cjs 共用 workspace_script_policy.cjs，改为等待首行可见后再计数。保留原超时、行数、焦点、策略、来源和返回确认断言。其他匹配为同步 DOM 夹具。应用、移动端、AI、报表和打印不调用该测试。
- **回归** 离线 Chrome 复验 7 个入口和返回，原版失败、修后通过、隔离回退同点失败、恢复通过。无写请求，两仓仍为 70 和 80。
- **生效确认** 2026-12-27 本地合成复验。目标提交 CI 待确认，仅测试变更。

### BUG-2026-12-27-005: 单据加载期间输入备注后立即返回缺少放弃确认

- **复现与根因** 96976e12c 的合成管理员从列表进入产品入库，延迟表单脚本 900 毫秒。输入与返回早于 load，旧控制器尚未挂接 input/change，返回直接丢弃输入。等到加载完成也会误把已修改值当作初始值。
- **修复** document-sheet.js 从页头暂存发生真实输入的控件引用，页面加载或切换时移除监听。document-browse.js 在脏状态判断及初始化时接收早期修改，仍按原有可编辑条件和原始值判断。放弃、切换均清理，未写本地存储或业务数据。
- **同类点已排查** 检索单据表单、导航、工具栏、草稿和列表脚本，PC 和 H5 共用该初始化路径。片段翻单已有 inert 控制，列表使用独立保护。原生 Android、后端、AI、导入导出、打印和报表不直接使用该表单监听。没有更改保存、提交、权限或单据状态。
- **回归** workspace_script_policy.cjs 核对加载前后未保存状态及留下和放弃。离线 Chrome 原版及撤回均失败，恢复后通过，另测加载完成前立即返回。7 个入口及返回无策略拦截，合成两仓仍为 70、80。单据与导航相邻组改前和修后各 95 项通过。
- **同根因补验** .470 页面控制器可用前已能输入，也能点击原生返回。延迟 document-browse.js 1.8 秒，在输入和返回均早于控制器时仍可能丢失备注。页头脚本在已有输入且控制器尚未可用时拦住普通返回，合并连续点击。文档就绪后只在原链接仍有效、仍有未保存改动时交由原控制器确认。保留新标签和修饰键行为。浏览器回归挂起该脚本，输入后连续返回两次，检查留下、放弃及返回列表。
- **生效确认** 2026-12-27 隔离 Chrome 复验，目标提交 CI 和现场效果待核。未部署。

### BUG-2026-12-27-006: 重点击活动单据菜单后数量框不能连续键入

- **复现与根因** 12d203597 的工作区脚本仅为期初保留焦点。合成管理员从菜单、查找页进入其他入库新增，在数量框填 12，重点击该菜单后直接键入 3，数量仍为 12。直接调用 focus 还会触发窗口级主数据刷新。
- **修复** document-workspace.js 仅恢复仍挂载、可见、可写的当前明细数量框，保留期初行为。select-refresh.js 仅在同步恢复焦点时忽略该次窗口事件。真实切回、下拉框操作及跨窗口数据通知仍刷新。
- **同类点已排查** 反查 WmsTabs、keepsMenu、refocus、主数据刷新和单据行控件。查找页、后台单据、物料候选框不走新增焦点分支。PC 与窄屏共用脚本，原生 Android、后端、AI、报表、打印、导入导出无此窗口事件链。七类入出库共用入口纳入 menu_reentry.cjs，其他控件、真机输入法及各单种全部操作未逐项验证。
- **回归** 隔离 Chromium 其他入库实测原值 12，修复后 123，撤回后 12，恢复后 123，修复版未新增查询、写入、页面错误。操作保留活动页和原字段节点。未改变过账、权限及 CSP。
- **生效确认** 隔离验证通过，目标 CI、生产及现场待确认。未部署。
- **同根因补验** d05980590 的领料、其他出库、采购退货出库在菜单按下阶段先触发 blur，12 被补为 12.00，追加 3 得到 12.003。390 像素宽的独立页面绕过桌面分发，重入触发离开确认。document-workspace.js 在原数量编辑器所在菜单按下时保留光标，窄屏同类链接只收起侧栏，其他页面跳转及真实失焦校验保持不变。合成 Chromium 领料修后 123、撤回 12.003、恢复 123，窄屏触屏其他入库及领料分别在撤回后停在 12、12.00，修后和恢复均为 123、无新增请求。menu_reentry.cjs 固化两种触屏用例。

### BUG-2026-12-27-007: 跨策略切换前解析单据产生来源页脚本属性拦截

- **复现与根因** 3aff5358c 隔离 Chromium 管理员从严格列表打开产品入库原单。来源列表加载时零拦截，document-sheet.js 解析响应时触发 15 条强制 script-src-attr 拦截。旧检测仅查看刷新后的窗口，漏掉来源页事件。七类新增与首张原单累计记录 66 条。查看与编辑仍能操作。
- **修复** 仅在严格列表跨到不同策略的预检副本中将内联事件属性名改成无执行语义的 data 属性。副本只供检查，不能挂载或执行。保持原始响应、目标页面、严格策略、同源与账号、角色、令牌、版本和脚本标记校验。跨策略仍在同一标签重新加载，未解决全程无刷新的体验缺口。
- **同类点已排查** 沿 document-browse、document-workspace、WmsSheet.turn、材料页严格策略及进出库与售后列表反查。工作区只有这一处响应 HTML 预检。原生 Android、后端写入、AI、报表数据、打印和导入导出不消费该解析副本。移动网页同用该入口。未逐一验证所有历史单组合。
- **回归** workspace_script_policy.cjs 由单页和物料浏览器套件共同调用，新检测跨导航保留拦截记录，保留现有首行及操作断言。隔离产品与其他出库历史单预检实测，撤回后产品入库再次记录 15 条。未执行生产操作。
- **生效确认** 本地隔离复验，目标 CI、生产及现场待确认。

### BUG-2026-12-27-008: 移动列表切换原单时浏览器检查把旧列表当成已就绪的单据

- **复现与根因** 3aff5358c 合成管理员从产品入库明细表打开 BROWSER-IN-2，document_workspace_browser.cjs 第 81 行可见移动页头数量实得 0，预期 1。跨策略导航先 replaceState 再 reload。隔离探针记录地址已是 /in_order/2，旧谓词成立，仍是列表且没有单据主体。
- **修复与同类点已排查** 共用等待函数按目标类型匹配可交互的单据或列表，移动原单另核对目标单号。核对全文件新增、前后翻、跨单、返回和移动查找，及 menu_reentry、workspace_script_policy、material_browser_check 的独立等待条件。保留页头数量、地址、来源和脚本断言。该测试函数不由后端、生产网页、Android、AI、报表、打印或导入导出调用。
- **回归** 同一过渡点旧谓词为真而新谓词为假。实际单据主体和编号就绪后页头恰好一个。未加延时或重试，未改产品导航。
- **生效确认** 隔离探针已核对，整套浏览器和目标 CI 待确认。仅更改测试，未部署。

### BUG-2026-12-27-009: 供应商重入验收受无关网络请求影响

- **复现与根因** 428a29ad9 隔离 Chromium、合成管理员。采购订单供应商请求已成功，menu_reentry.cjs 仍等待全页 networkidle 并超时。受控实验让一个与候选无关的静态请求保持进行，采购订单及采购入库均在相同等待点超时。原失败未采集每个未结束请求，不能推断当时具体是哪条网络请求。
- **同类点已排查** 反查供应商候选监听、两页供应商接口、菜单 repeat 及工作区浏览器入口。仅这两处等待供应商候选。其他场景的网络稳定检查不作为供应商就绪信号，继续保留。移动原生、AI、后端、打印、报表、导入导出均不调用该测试函数。未穷举其他单据的异步业务条件。
- **修复与回归** 成功响应结束且合成供应商甲、乙均可见后再测重入。原节点、焦点、请求、库存与页签断言保留。隔离脚本在相同额外请求下修后两页通过，撤回后两页均在原等待点失败，恢复后两页通过，重点击均无新请求。
- **生效确认** 隔离 Chromium 两入口通过，目标提交 CI 待确认。仅验证脚本，无生产操作。
- **同类点补验（2026-12-27）** 更新供应商用例后的工作区整套复验中，销售出库、其他入库、其他出库与售后出库也在 repeat 中等待全页 networkidle 超时。其余等待按活动单据主体已挂载、控制器不忙、返回列表主体可用、首页载入完成和触屏单据可交互分别核实。保留请求增量、原字段焦点、节点、数量、页签、拦截和账务断言。合成销售出库保持无关资源请求，修后通过，仅撤回测试修订后在 repeat 等待网络空闲超时，恢复后通过。另一次对照更早在 ready 超时，未当成同一问题的回退证据。

### BUG-2026-12-27-010: 深拆后五套独立测试缺少真实依赖或仍定位旧函数

- **复现与根因** 886789dcd 的 WMS CI 52004678349 第 0、1、5、7 分片共 10 例失败。独立提取的测试代码未同步实际定义位置、上下文和导入。AI-C11 待办、AI-C01 流式助手仅修订测试。
- **同类与修复** 启动回填和模板同步｜test_audit_readonly_inventory 绑定真实维护函数、模板和文件助手，保留三种 URI 的禁止连接与哨兵检查。待办｜test_debt_application_edges 核对同一构建函数与实际评分闭包。合并｜test_material_security_quality_batch2_20261127 同时核对调用及请购编码、名称、规格。销售退货｜test_sales_audit_repair_components 补真实列裁剪。流式助手｜test_ai_safe_http_20261108 补实际分块解析、用量记录及长度提示，仍断言事件、超时、历史与跨源拒绝。
- **范围及回归** 按入口、AST、闭包、模块导入、引用与失败分片反查测试及验证脚本。上述隔离夹具不供网页、移动端、Android、报表、打印或业务服务运行时调用。产品确认、合并、价格和启动边界不变。五文件全量及旧测试对照在隔离环境验证，目标 SHA 另验全站。
- **生效确认** 仅验证代码，隔离结果与目标 CI 见本批验收记录，未部署。

### BUG-2026-12-27-011: 性能比较在同名口径下误接纳不同负载和残缺实测

- **复现与根因** 8cb64982c 合成归档中并发从 2 改为 1、删掉入口或引入错误样本仍可能显示无回退。在线比较只核对口径名及交集，归档入口又会接受双方相同的错误配置。
- **同类排查与修复** perf.yml → perf_baseline.py 与 compare_perf_runs.py → 共用配置、平台、解释器、目标路径、完整集合、样本量、错误及有限正 P95 校验。保留归档 SHA 校验和原双阈值。全仓检索 measurement_profile、P95、告警及压测产物，导出诊断仅产出独立口径，Web、手机网页、Android、AI、报表业务、打印、导入导出和后台任务均不调用该比较函数。旧文件库仍不可比，未改基准数据。
- **回归** tests/test_compare_perf_runs.py 与 tests/test_perf_isolation_20261113.py 直接运行 13 例通过。保留新增测试隔离撤销两处脚本后复现原来 14 个子断言失败，恢复后再次通过。
- **生效确认** 2026-12-27 云端隔离回归，目标 SHA 的工作流另验。未操作生产。

### BUG-2026-12-27-012: 售后出库查找区新增触发二次整页导航

- **复现与根因** 8cb64982 严格策略列表预取售后新增后，目标仍用内联事件和脚本，策略不同触发 document-sheet 的整页兼容路径。旧文档身份丢失。
- **修复** 售后出库新增及编辑共用同源静态控制器，事件按工作区生命周期注册释放，启用表单严格策略。未放宽来源、权限或 CSP。生产需重启 WMS 服务生效。
- **同类排查** Web 和手机网页共用单据工作区，追踪菜单、策略注册、表单和返回路径。Chromium 商品入库、采购入库、其他入库、普通出库、其他出库、采购退货六条新增路径仍重载，待逐个外置脚本。详情和其他跨业务组合待验。Android 原生、AI、打印、导入导出、报表、后台任务不执行这段 DOM 切换，嵌入网页仍适用。
- **回归** workspace_script_policy.cjs 文档身份断言原版失败、候选通过、隔离回退失败、恢复通过。售后新增保留同一文档和唯一表单，选择器打开，未出现 CSP 违规。最终回归见验收记录。
- **生效确认** 2026-12-27 合成库浏览器验证，生产待确认。
- **2026-12-27 同根因续验** 产品入库、采购入库、其他入库、普通出库、其他出库和采购退货的列表新增，原来均先预取又整页跳转。将公共入库草稿、产品初始化、出库控制器、领料人及其他出入库工具栏外置。按钮只分派预定义操作，页面卸载释放广播和监听。保留直接刷新时的早期输入与返回保护，未修改提交权限及过账。生产需重启 WMS 服务生效。
- **补验** 原版六条路径整页重载。首个候选保留原文档但共用工具栏有 2 次 CSP 拦截，外置后 7 条均 1 个页面、1 个框架、1 个表单，无 CSP 违规或 JS 错误。workspace_script_policy.cjs 加严全部七条身份断言，原版失败、修后通过、换回 5a32257ba 失败、恢复后通过。488 项相关回归通过。前述六项新增已复验，详情、其他组合及生产仍待验。

## 已修复并纳入回归 · 治理批次（2026-12-27）

### BUG-2026-12-27-013: 从严格策略新增表单翻到末单后下一张不能返回空白单

- **复现** dab42df20 合成管理员从产品入库新增连续翻到 2、1、2，末单的下一张被禁用。首次换策略重载时历史栈有账号和路径，内存中的 blankOrigin 已丢失。直接打开同一详情链接本应禁用下一张。
- **同类排查和修复** 检索 nav_new、browseOrigin、blankOrigin、rememberTrail 和策略重载调用方。桌面、手机网页及内嵌工作区共用 document-workspace.js。仅在真实翻单触发策略重载时随对应账号、角色和目标地址传递一次来源，恢复后立即清除。保留 document-browse 的创建按钮、单种、仓库、地址及末单判断。原生 API、导出、打印、后台和 AI 非该 JS 的消费入口。未逐单种验收。
- **回归** document_workspace_browser.cjs 加严产品入库的来源和复制链接断言。真实 Chromium 原版失败、修复通过、保留新断言换回原版失败、恢复通过。仍有与详情不同策略时的兼容重载。
- **生效确认** 2026-12-27 云端隔离复验，实际部署及现场待确认。

## 已修复并纳入回归 · 治理批次（2026-12-27）

### BUG-2026-12-27-014: 分仓查询按需取别名后两套源码测试漏载依赖

- **复现与根因** dab42df20 隔离库中，verify_audit_real_models_20261113 与 verify_opening_stock_negative_hint_20261108 单独编译分仓函数，遗漏新依赖 _stock_lookup_aliases，触发 NameError 或提示降级。真实应用已有模块导入。
- **同类排查** 检索分仓函数、仓库别名、AST 抽取器及两个脚本名，覆盖真实模型、调拨、入出库、调整、期初冲回和四域来源。两个脚本与 12 个直接引用测试文件合跑，修前 12 失败、2 通过。网页、手机、原生接口、AI、导出及打印使用应用服务，没有这些独立命名空间。
- **修复与回归** 两处均加载 warehouse_identity 的实际函数，保留原始业务断言及合成会话，增加同时启动两个独立验证的回归入口。修前后及隔离回退记录随验收包核对。
- **生效确认** 仅测试依赖变更，生产无须变更，目标 CI 另验。
- **追加核查** 独立运行新增入口通过，保留用例切回旧快照后两套验证均失败，恢复后通过。真实模型恢复后另发现 test_opening_reference_ownership_source_20261113 仍从入口提取清理 SQL，改从 sqlite_opening_schema.py 读取同一函数，保留原 SQL 存续与来源断言。

## 已修复并纳入回归 · 治理批次（2026-12-27）

### BUG-2026-12-27-015: 表单控制器外置后部分动态页面测试仍读取旧内联脚本

- **复现与根因** 动态拼接模板名及读取渲染后 HTML 的测试漏载真实同源文件。旧版 45 项零价用例中 15 项无法提取函数，其他出入库编辑测试找不到工具栏。合成复制物料脚本还缺少 re，修正后旧夹具复制相同三要素被现有重复校验拦截。
- **同类排查与修复** 交叉查找三个模板名、静态文件名、表单注册、Node 及正则提取器、verify 与 repro。零价、物料检索及分页、合同明细、智能分享、草稿删除还原改跟随真实资源。保留配置破坏性测试、唯一脚本、顺序和标记断言，核对粘贴取消按钮及真实委托。复制测试先断言原数据被拒，再改规格保存，复验列表和返回页。移动和桌面渲染共用相同控制器，未调整 Android、AI 或业务校验。
- **回归** 接手测试在控制器外置后合跑 52 失败、626 通过，原始失败见专项证据。修订后复查实际渲染、数量、复制、零价及工具栏。生产代码的策略回退和恢复另见本月 012、013。测试定位适配保留原业务断言。
- **生效确认** 云端隔离测试，目标提交 CI 另核，不涉及生产数据。

## 已修复并纳入回归 · 历史验证脚本（2026-12-27）

### BUG-2026-12-27-016: 旧期初多仓独立脚本仍查入口模型并假设跨单全局唯一

- **复现** 8cb64982 与 dab42df20 两份隔离源码中，python scripts/verify_opening_stock_multi_warehouse.py 均在第 105 行从 app/app.py 查找已移入 models/documents.py 的 OpeningStock 失败，未执行动态部分。
- **同类排查** 检索脚本、测试和账本的 OpeningStock 模型提取、入口源码及唯一约束。脚本还假定同物料同仓全局唯一，当前 ARCH-OS-DOC-01 按单据内唯一。不能把旧断言直接删除或恢复旧生产约束。测试脚本不承接网页、Android、AI、报表、打印或导入导出业务请求。
- **原建议及验证** 保留失败，后续按带 doc_id 的多单和历史无单号行分别重建独立核账脚本，核明旧接口重复保存条件再验。现行 test_opening_stock_multi_doc.py 等隔离期初组通过，不能代替旧脚本通过。
- **修复及复核（2026-12-27）** 对照 AI-OS-MW-001 和 ARCH-OS-DOC-01。scripts/verify_opening_stock_multi_warehouse.py 从真实模型和注册路由核对单内唯一约束、仓库筛选与旧接口消歧。复用合成应用和版本控制请求夹具，未改生产模型、权限、库存或历史数据。检索期初导入、移动期初、多单保存与月报读取，同一过时的脚本定位和全局唯一假设未见其他请求入口。
- **R8** 5911a6b58 隔离基线期初及相邻组 631 项通过，旧独立脚本仍失败。tests/test_historical_verification_contracts.py 增加真实子进程检查，隔离回退后在旧模型提取处失败。恢复后脚本及新增断言通过。两仓月报期初与结存分别为 80 和 50，三账均为 130。另建同仓第二单 6 后，无单号歧义请求被拒，原单与余额 136 不变。第三仓无单号历史行用事务回滚。
- **生效确认** 本地合成库验证通过，目标 CI 和现场待确认。

## 已修复并纳入回归 · 治理批次（2026-12-27）

### BUG-2026-12-27-017: 正式分片仍引用旧源码且浏览器把入库地址变化当作原单加载完成

- **复现与影响** 9f82951421999fafd380e6116431f5c7d1cee060 的 WMS CI 52021653170 第 4、7 单测分片及第 2 验证分片共 6 项源码断言失败，Chrome 在第一张入库单导航未结束时打开第二张，发生请求中断。第 5 单测分片另遇 Docker Hub 502，未启动 pytest。
- **同类排查与修复** 重查金额 TARGETS、AST、配置和动态拼接的模板名、视觉调用与历史回退、启动表和浏览器 waitForURL。金额原消费组仍要求至少 25 处，逐一追踪已迁出四个函数的 5 处 Decimal 乘法。视觉按助手的实际分派进入图片处理函数。盘点 DDL 只比对真实迁移函数并单验入口启动接线。两类草稿读取实际脚本，保留批量恢复断言。打印、导出、Android 客户端和 AI 业务实现未在本修正批次改动。
- **浏览器** 两类出入库编辑均等已完成详情的唯一工作区实际挂载、单号存在、文档加载完成并解除交互锁。校验原保存响应 ID、库存总量和流水，未修改业务流程、计时起点和原提交次数断言。
- **回归** 物理版本 d51e84f 与当前版本配对。金额、草稿、视觉三个文件原版五项失败，候选通过、隔离撤销失败、恢复复验。盘点原版 1 项失败。未将外部 502 当作已跑测试。
- **生效确认** 本地结果和新目标 SHA 工作流另核，测试调整不涉及生产数据。

### BUG-2026-12-27-018: 重入当前菜单使非标准数量框、物料、单号及备注输入丢失焦点

- **复现与首次偏差** 8b1744bc5d69573642247186b7023bbc5af2dd3b 隔离 Chromium，合成管理员在调整数量框填 12 后重选当前菜单，本应继续输入 3 得 123。菜单按下时先失焦，数量变为 12.00。原 006 仅保护两种明细数量选择器。重入没有换表单，单看节点身份会漏报。
- **入口及修复** document-workspace.js 的菜单按下处理沿用 keepsMenu、主键和修饰键判断，保护活动单据可写输入、选区、下拉及可编辑文本。只阻止匹配菜单夺取焦点，不缓存或重写值，不对联想框额外调用 focus。其他业务仍走原切换确认，真实失焦仍校验。
- **同类排查** 网页及窄屏菜单、WmsTabs、工作区、工具栏和主数据刷新共用此链。库存调整数量与物料编码、调拨备注选区、工单领料生产单号均在 menu_reentry.cjs 实测。扩扫出入库、盘点、购销、生产及委外等表头和行字段。查找区、独立链接不满足同单编辑条件。补扫 data-document-new 发现销售订单与退货两个显式新增链接会跳过普通菜单判断。只在当前新增地址完全相同时保留编辑，忽略外壳的 embedded 标志，保留来源、查询及编辑参数。原生 Android、后端、AI、打印、报表、脚本、导入及导出没有这条浏览器菜单按下链，加载网页时以网页为准。
- **回归** 四个新增真实浏览器断言原版失败，候选通过，隔离保留新测试并撤销工作区修复后同四项失败。追加销售订单工程号与销售退货检索词在第一版修复下仍失败，单列补验。保留七条原数量复测、候选列表、财务只读、切换保护、触屏和库存不变断言。未穷尽实机输入法、扫码及所有控件类型。
- **生效确认** 隔离结果见本批证据，目标 CI 和现场分开核对。未部署。

### BUG-2026-12-27-019: 跨策略目标文档到达前旧表单和查找区被提前解锁

- **复现与影响** 8b1744bc 加 018 的只读候选中，菜单套件两次在调拨切采购入库时误读已卸载的工作区。延迟 Chromium 的目标文档请求，地址已为 /in_order/add，控制器仍是 transfer，readyState 为 complete，busy 为 false。调拨新增页与调拨列表的操作区及内容区 inert 均为 false。此时输入有丢失风险。
- **根因与修复** document-sheet.js 验证预取响应后卸载原控制器，再替换地址和重载。原异步调用返回不代表新文档已加载，两个调用方的 finally 提前解锁。仅在已验证的策略切换中标记替换并锁定旧操作区与内容区。document-browse.js 及 document-workspace.js 在此期间保持锁定。新文档独立初始化。未移除兼容重载，校验失败和同策略原位更新的解锁保持原行为。
- **同类核查** 反查 WmsSheet.turn、工作区 turn、浏览与查找回退、直接导航及快捷键、控制器卸载、inert 和等待条件。网页和手机网页共同调用，原生 Android、服务端单据、打印、AI、报表、导入导出未独立实现这段浏览器挂载逻辑。在网页中进入相同工作区时适用。
- **回归** document_workspace_browser.cjs 在真实浏览器暂停跨策略导航请求，核对两种旧页面的两个区域均锁定，恢复网络后等待入库控制器实际挂载并解锁。保留原导航、未保存保护、权限和菜单断言。若已开始的整页导航被浏览器中止，旧表单已卸载，须重新载入，不能继续在失效原单上填值。
- **生效确认** 本轮隔离验证和目标提交 CI 见专项证据。未部署，现场待确认。

### BUG-2026-12-27-020: 采购入库和普通领料（纸单）点击菜单先显示明细表

- **复现与根因** 单据工作区把菜单的新增地址转成了查找地址。实点采购入库进入采购入库明细表，普通领料进入领料明细表。路由注册与 app.py 拆分没有改变这两项的新增处理函数。
- **修复** 根据 12 月 27 日确认的直接填单要求，优先恢复采购入库和普通领料原始新增地址。重点击仍按已装载单据类型判断，保留原输入和光标。查找、明细表、导出、来源选单、权限与库存写入均不变。
- **同类排查** 六角色侧栏核查，22 类可填单中 2 类已直达，9 类被转查找，11 类原指向列表或选单。其余 18 类落点按同一任务后续批次处理。手机网页复用原链接，原生扫码、AI、报表、打印和脚本未调用本次侧栏点击函数。
- **回归** frontend_tabs_restore_capacity.cjs 执行实际菜单处理函数，menu_reentry.cjs 直接从两项菜单核对新增页、类型和重复点击时输入保留。页面切换不提交单据。
- **生效确认** 待确认。生产以封存制品、下发脚本和现场复核为准。

### BUG-2026-12-27-021: 可新增单据的业务菜单、首页和部分工作台进入列表或选单

- **CI 复核（2026-12-27）** 52032785327 暴露两套基础资料菜单的期初库存重复嵌套相同角色条件，令既有权限契约测试提前截断。沿用外层管理员、仓管限定，移除内层重复条件，财务查询不变。保留原 test_p0_2_warehouse_sidebar_authorized_master_links_jinja 断言并复跑六角色菜单。

- **入口补充（2026-12-27）** 使用人确认不在单据页面展示历史列表。查找框不再预载历史记录，清空条件时取消待执行的查找并拒绝过期结果。批量操作移到更多操作，保留查询、导入导出与按原来源返回。没有来源时不显示返回列表入口。回归见 frontend_document_search_runtime.cjs、document_workspace_browser.cjs。

- **复现与影响** 侧栏 22 类可新建业务中，原来 2 类直接填单，9 类被工作区转到查找，11 类默认列表或选单。020 优先恢复两项。本批补齐其余 18 类，库存调拨、调整、盘点、期初等均在内。同时查到首页采购订单、销售工作台与两张出库列表的销售单、委外进度表没有按可办权限直达新增。仓管从期初库存智能分享还会被管理员专用页面退回首页。
- **根因与修复** 将菜单实际新增地址与判断重入用的业务标识分开。服务端按角色和销售来源设置给出目标，桌面和窄屏共用。重复菜单保留原单和输入，采购退货明细表显式查找，保留待办、报表、只读和历史地址。委外进度行只在可选来源内带入对应单据和仓库。期初分享按原管理员权限显示。不更改后端写入、状态、库存或凭据。
- **同类排查与回归** 六角色菜单、首页、工作台、待办、报表、移动链接、原单、来源和历史查找。委外发料和收货按来源进入，MRP 由试算产生，工程用料先选合同，寄件按关联来源或独立表单进入。测试见 test_menu_document_regressions.py、frontend_tabs_restore_capacity.cjs、menu_reentry.cjs。旧测试中的列表路径通过明确查找或选单验证，直接菜单另验新增和输入保留。全系统单页逐动作验收仍独立进行。
- **生效确认** 待确认。生产需重启 WMS 服务生效。验收目标和现场分开核对。

### BUG-2026-12-27-022: 仓库 AI 工作台失败调用跳转不存在的历史页面

- **复现与根因** AI-R10-F03。非文档失败调用指向未注册的 /ai/history，在隔离环境返回 404。失败任务卡片同时统计文档任务与个人调用，查看全部实际只进入文档任务。
- **修复与同类核查** 已核对工作台查询、模板和仓库、采购、销售的跳转处理。本人失败调用直接展示已有运行编号、入口、状态与时间，不再提供无效跳转。明确文档队列按钮范围，不增加权限、历史接口或原始异常明细。
- **回归** test_ai_business_read_1221.py 核对本人数据、查询总数和失败记录，不使用真实模型与生产账号。
- **生效确认** 待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-27-023: 入库下推重试可能打开已释放或明细不匹配的出库单

- **复现与根因** ddc291b2 的仓管下推在加锁前、加锁后均按请求首行返回历史地址。合成领料草稿删除后重试仍成功，第二张草稿复用 ID 后打开另一单。同号异源也无法通过比对单号排除。产品入库转销售出库只检查目标 ID 和业务类型，第二条关联错指第一条目标明细仍会打开。
- **修复与同类核查** 在 app/routes/in_order.py 的来源写锁内只做一次完整重试检查。app/services/incoming_links.py 的 verified_push_target 共用于采购及其他入库转领料、其他出库、售后出库，销售退货转补发，产品入库转销售及下推历史。逐行核对有效状态、来源、目标、明细和数量，允许售后换料。异常重试返回 409 且不带跳转地址，历史保留待核对信息。原下推页仅在成功时跳转。自动领料、工单发货、采购收货有独立来源逻辑，未改变库存办理、释放或历史数据。核查了移动端、Android、AI、脚本、导出和打印的调用路径，未找到其他按该请求编号返回旧链接的入口。
- **回归** tests/test_inbound_push_replay.py 的 11 项在隔离旧版失败，补丁后通过，撤销补丁后再次失败。保留原有产品转销售双人重试、领料办理和库存反提交断言。指向存量旧单的书签不经过下推接口，使用前仍须核对来源。
- **生效确认** 待确认。生产服务尚未切换，需按发布流程复验。

### BUG-2026-12-27-024: 手机入库与出库扫码后连续开关和确认按钮被底部导航遮挡

- **复现与根因** ddc291b2 的 H5 页面带出物料卡片后只聚焦数量框，未把后续操作区和固定导航计入可用高度。在 320、375、414 × 740 的离线 Chrome 触控仿真中，稳定后入库开关中心命中底栏首页，出库开关及确认区超出视口。
- **修复与同类核查** app/templates/mobile_scan.html 的查询成功分支在入库、出库时按可视区、底栏和数量框实际边界滚动，数量聚焦时响应可视区高度变化。查询、盘点、只读场景不调整操作区。核查了首页卡片、底栏、手工查码、候选选择和摄像头读码共用的查询路径，未更改原生 Android、提交请求、打印、草稿或过账逻辑。
- **回归** tests/test_scan_actions_viewport.py 执行真实查询成功回调，旧版入库和出库两例失败，修复后四种模式通过，隔离撤销后两例再次失败。Chrome 触控仿真从首页、底栏进入三模式共18次，12个入出库场景均可见确认按钮并能直接勾选连续开关。另测模拟键盘缩小可视区。实体设备尚未验证。
- **生效确认** 待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-27-027: 从首页按相同新增地址回到期初单后无法继续键入

- **复现与首次偏差** 6a9f26a2a 隔离 Chromium 两次在 menu_reentry.cjs 的 tab input focus 失败。管理员在期初新增输入数量，切到首页后用期初菜单返回。单据、选仓、输入值和请求数不变，编辑框却未重新获得焦点。新加备注用例在未修复副本同样失败。
- **根因及修复** 直达新增菜单可能与活动单据 URL 完全相同。WmsTabs.open 激活标签后提前返回，未走别名路径已有的 refocus。app/static/js/app.js 的两条路径共用 refocusDocumentMenu，仅匹配 menu 意图、活动标签和已挂载的同类单据。原工作区决定可恢复的编辑框，无额外导航、数据写入或权限变化。
- **同类排查** 沿 base.html、prepareDocumentMenus、enableMultiOpenMenus、WmsTabs、document-workspace.js 与单据入口核对。显式新增、查找、普通链接不带 menu 意图，非单据标签不走该分支。独立手机、原生客户端和后台报表、导入、打印没有外层标签切换。保留现有查找框不自动聚焦的约束及未保存离开确认。
- **回归** tests/document_workspace_browser.cjs 加载 tests/menu_reentry.cjs。原数量和新增 return-remark 在隔离候选中均恢复焦点，直接键入把 AB 续为 ABC，原单与无额外请求断言保留。整组、只撤实现及恢复记录按各自测试提交单列。
- **生效确认** 本地隔离验证，目标 CI、生产及现场均待确认。

### BUG-2026-12-27-028: 必要盘点查询失败时中止修复和合并，提交前复核

- **复现与修复** 合成库缺清理、物料、流水或库位表仍可能报告空结果，组合修复在第二步中断后先前写入已提交，合并后库位查询错误被记零。data_repairs 在同一显式写事务内预检、执行和复检。merge_duplicate_materials 在提交前执行 verify，查询异常进入既有回滚。
- **同类排查** 沿 collect、fix_ai_cleanup、fix_location_reconcile 和 verify 反查 CLI、维护脚本、路由与测试。执行入口限这两个显式工具。保留备份、确认、同仓净额算法及原有残差报告，不改变线上库存写入口。
- **回归** test_audit_required_checks.py 缺表读写、两仓中断与重试、拒绝库位读取后物料和来源不变。10 项中 9 项红绿复现。基线 f7c5bf849，隔离用例 401d8148e，修后 f87ce0260，只撤本批实现 c2f0f419f，恢复 909cfc1dc。保留既有断言。相邻组及目标提交结果另列于本地验收包。
- **生效确认** 仅本地合成环境。目标 CI、生产及现场均待确认。

### BUG-2026-12-27-029: 阻断知识版本停用失败后的切换并串行化 SQLite Agent 抢锁

- **复现与修复** AI-R12-F01 旧版停用抛错后发布或回退仍可能留下两个生效版本，改为终止。AI-R13-F01 查询抛错或缺写入方法不再授权，获取异常不回显内部错误。两个连接先查后写会同时持有同键，独立 Session 在 SQLite 查锁前 BEGIN IMMEDIATE。
- **同类排查** 核对 verify_ai_knowledge_lifecycle、knowledge_store、ai_ops_controls、agent_run_store、budget_control 和对应验证脚本。保留无并发键路径、TTL 和人工确认。只证明回调抛错时停止，适配器内部返回空值、两次独立提交及非 SQLite 并发未证明原子性。
- **回归** test_ai_transition_guards.py 七项覆盖两种切换、读取失败、无写入方、获取异常与文件库并发。未调用模型。基线 f7c5bf849，隔离用例 401d8148e，修后 f87ce0260，只撤本批实现 c2f0f419f，恢复 909cfc1dc。保留既有断言。相邻组及目标提交结果另列于本地验收包。
- **生效确认** 仅本地合成环境。目标 CI、生产及现场均待确认。

### BUG-2026-12-27-030: 拒绝不完整模板版本并独立记录编辑审计

- **复现与修复** 模板文件中途读取失败仍产生部分摘要。读写入口均返回 503，替换前先计算临时文件完整版本。操作日志抛错时独立执行审计并记录脱敏告警。
- **同类排查** 核对入库、出库、全局三类注册、grid 读取和保存、内置模板转自定义路径及操作日志、审计服务。三类共用处理器。磁盘与数据库跨介质原子性仍待验。
- **回归** test_print_revision_integrity.py 三项复现中断、重试和审计落库，未接触打印机。基线 f7c5bf849，隔离用例 401d8148e，修后 f87ce0260，只撤本批实现 c2f0f419f，恢复 909cfc1dc。保留既有断言。相邻组及目标提交结果另列于本地验收包。
- **生效确认** 仅本地合成环境。目标 CI、生产及现场均待确认。

### BUG-2026-12-27-031: 委外单编辑拒绝无效供应商并防止部分保存

- **复现与修复** 待处理单传入无效供应商仍保存备注。持锁后先检查正整数范围和供应商存在性，再修改表头。空串及未传沿用旧值。
- **同类排查** 核对委外新增、表头编辑、发料收货、供应商模型及版本校验。此次复现限 edit_subcontract_header 的 JSON 及表单分支。发料和收货引用源单，不改变状态、库存或权限。
- **回归** test_subcontract_header_supplier.py 两种提交方式各八组，十项复现。校验真实版本、拒绝后重读、库存流水及合法重试。基线 f7c5bf849，隔离用例 401d8148e，修后 f87ce0260，只撤本批实现 c2f0f419f，恢复 909cfc1dc。保留既有断言。相邻组及目标提交结果另列于本地验收包。
- **生效确认** 仅本地合成环境。目标 CI、生产及现场均待确认。

### BUG-2026-12-27-032: schema 测试重载后入口回调仍绑定到临时 Flask

- **根因与影响** 仅测试进程。旧夹具退出时只还原应用和数据库。单例测试后微信授权在 S 已失败，启动数据库迁出后备份也读取了临时配置。未涉及生产配置或真实备份。
- **同类排查与修复** 检索 tests 中实际重载入口的位置，仅 test_f3_3_schema_diff.app_module 执行。改在临时模块真实重载，退出还原设置容器、通知、数据库守卫、SQLite 维护、迁移及 AI 幂等服务引用。业务代码和权限判定不变。
- **回归** tests/test_app_singleton_no_fork.py 检查身份，再按序执行 test_app_split_c 的授权用例、test_audit_startup_backup_debounce 及 test_f3_3_schema_diff。未修副本可复现，验收按交接 SHA 核对。
- **生效确认** 仅隔离验证，目标 CI 待确认。

### BUG-2026-12-27-033: 模板拆分后销售选单开关未读取入口当次绑定

- **根因与影响** 原入口按渲染时绑定确定是否必须关联销售订单。拆分后模板处理器直接引用设置模块，导致替换旧入口后仓管和管理员仍看到直接新增。正常配置读取与业务写入权限没有修改。
- **同类排查与修复** 对照 S 的 inject_query_helpers、模板、路由和测试替换位置。通过 PolicySetupInputs 逐次解析销售来源、关价、库存预警、库位、批次、物料编码、登录限制与静态资源版本。导航与 AI 仍走既有延迟回调，不变更 AI 决策、身份或审计。未新增业务参数。
- **回归** tests/test_menu_document_regressions.py 的 test_sidebar_respects_required_sales_source 及 tests/test_common_request_contracts.py 的 test_context_resolves_each_legacy_setting_at_render_time 在未修副本均失败。验证真实菜单、销售工作台、出库页与上下文，不只核对 HTTP 状态。
- **生效确认** 临时分支集成，远端 CI 和现场待确认，未发布。

### BUG-2026-12-27-034: AI 运行状态常量导入使功能开关注册早于扫码设置

- **根因与影响** AI-R13、AI-R14 的状态常量由模板阶段首次导入 ai.ops，导致五个内存开关早于认证、移动端和扫码设置注册。对照 S 与集成中间版，实际路由未变。没有改变开关值、权限或审计规则。
- **同类排查与修复** 核对入口及装配模块对 ai.ops 的导入，把并发锁、人工确认与清理类别随原有存储函数一起导出，恢复原阶段。保留 AI-R12-F01、AI-R13-F01 既有修复。
- **回归** tests/test_app_split_g.py 校验入口阶段顺序及真实对象，隔离跟踪 register_flag 与 register_outbound_qr_confirm_routes 先后关系。前版跟踪可复现提前注册。
- **生效确认** 待核对目标 CI，未发布。

### BUG-2026-12-27-035: 入口缩短后仍可用历史额度回填业务

- **来源** D 临时交接 ef143cb2d563aaf30021ed78c68f9eaa4187979f，原编号 023 与 six 重复，集成时顺延。

- **复现与影响** 2026.12.477 的入口为 9,361 行，静态预算 14,440 行。合成仓库缩到 7,500 行，暂存 7,501 行再将工作区改回，旧钩子仍成功提交。原 A10 只识别特定路由装饰器，固定预算无法反映中途缩减。
- **同类排查与修复** 核对全仓预算调用、入口和架构检查历史。pre-commit 原过滤删除，改读 HEAD 和索引。WMS CI 在分流共同依赖 changes 中按第一父链比较，另验整体变化。scripts/arch_entry.py 与全量架构检查共享导入解析、模块和函数尺寸，检查入口职责、依赖环及预算篡改。模板、移动端、报表、打印和其他生产调用均不管理这份预算，未修改业务。
- **回归** tests/test_architecture_entry.py 在临时仓库验证两次缩减反弹、等长回填、正常装配、部分暂存、首次启用、缺历史及合并结果。隔离恢复旧钩子复现漏判，恢复新钩子通过。
- **生效确认** 本地修正。G 集成按实际行数核验锁定、目标 SHA 的 CI 和远端保护核验。

### BUG-2026-12-27-036: 入口只改换行时旧函数被判为新增

- **来源** D 临时交接 ef143cb2d563aaf30021ed78c68f9eaa4187979f，原编号 024 与 six 重复，集成时顺延。

- **复现与根因** 合成入口只转换 CRLF、BOM 和末尾换行，Git 补丁将既有 load 定义标为新增，触发 A9。旧版及隔离回退均拦错。
- **同类排查与修复** 核对 lint_wms_rules.py 的 A8、A9、A10、A11、A13、A14 共用暂存差异路径。仅入口普通修改在 HEAD 与索引解码并规范换行后完全相同时消除伪新增行。新增、改名、其他文件及全量模式沿用原检查。
- **回归** tests/test_architecture_entry.py 的 test_wiring_newlines_and_unrelated 恢复后通过。真实函数和路由变更由独立 AST 用例验证。
- **生效确认** 本地修正。待集成目标 CI 核验。

### BUG-2026-12-27-037: 隔离容器忽略临时仓库钩子，新增台账缺少逐项校验

- **来源** D 临时交接 ef143cb2d563aaf30021ed78c68f9eaa4187979f，原编号 025 与 six 重复，集成时顺延。

- **复现与根因** 在 45cae8412 的只读容器里，临时目录挂载 noexec，Git 提示忽略复制的钩子，11 项用例失败。另有 023、024 未登记到 POST_SPLIT_BUGS，原历史 fixed 计数由 315 变为 317。
- **排查与修复** 检索 tests 下 core.hooksPath 和钩子调用。相邻路径测试已通过 Bash 运行。新夹具按安装脚本使用源码钩子绝对路径，Git 工作目录、索引和提交仍只在合成仓库中。补齐 G 原 023 至 025（现 038、039、045）独立断言，保留原分布和全部校验。
- **回归** test_architecture_entry.py 和 test_f4_4_ledger_split.py，隔离版本对照真实 Git 忽略提示、入口越限和历史状态分布。
- **生效确认** 本地修正，待目标 CI 核验。

### BUG-2026-12-27-038: 旧库期初归单早于补列，必需迁移失败仍可提交

- **编号映射** 610a061aa 使用 020，接续 .477 后登记为 023。2026-12-27 合入 .478 时保留主线编号，G 48e0cbd78 的 023 改为 038。本地 75a100d79 的原编号为 018。与远端同步后保留远端 018，迁移条目顺延至 020。

- **复现与影响** 8b1744bc5，隔离 SQLite 旧表缺日期、仓库或库位时，期初索引和归单先读取缺失列。另有必需写入捕获异常后继续，可能提交不完整结构。本次没有现场库证据。
- **排查与修复** 沿启动升级入口查 legacy_migrate 的补列、回填、外层提交与回滚。期初先按列名不区分大小写补列，再建索引和归单。仅原先无日期列时沿用首日回填，已有空日期仍留空。委外发料、收货库位和物料图片建表错误向外抛出。盘点、扫码盘点、调整、生产领料共用原单仓默认启用条件，写失败整笔回滚。未改禁止启动升级开关、库存写入口、业务表单或报表。
- **回归** test_legacy_required_steps 在基线及物理回退均为 12 失败、6 通过，修复及恢复均 18 通过，覆盖三次执行、旧数量、0/1/4 仓、拒写、只读、锁及损坏。test_opening_stock_multi_doc 34 通过。老销售文本回退、可选性能索引、日志和清理分支未改，未逐支故障注入。
- **生效确认** 本地合成数据验证，目标 CI、Windows 和生产待确认。

### BUG-2026-12-27-039: 手机数量确认可跨仓、物料、账号及变更后的整单复用

- **编号映射** 610a061aa 使用 021，接续 .477 后登记为 024。2026-12-27 合入 .478 时保留主线编号，G 48e0cbd78 的 024 改为 039。本地 94c020360、c208b70e9 的原编号为 019。与远端同步后保留远端 019，移动条目顺延至 021。

- **复现与影响** 8b1744bc5，扫码入库输入 1.235 后换仓、换物料、换账号或推进 601 秒，原生入出盘改备注，旧确认仍返回 200。原摘要只覆盖路径、标签、字段和交给精度服务的行，缺少完整请求和操作者上下文。
- **排查与修复** 反查 review_mobile_decimals 的调用。H5 单扫入出盘和批量草稿，原生入出盘、期初新增与修改、识别入库草稿、语音出库草稿均由同一服务核验签名。绑定会话身份、授权头摘要、方法、路径、查询及完整 JSON。采用 600 秒确认窗口，过期、无效或不符重新预览。只返回签名摘要，未改请求幂等键、权限、数量规则和桌面导入、复制、粘贴。Android 离线队列的人工处理仍待客户端实测。
- **回归** test_mobile_decimal_binding 原版和仅撤服务改动均 7 失败，修复 7 通过，恢复后含原生原子回执 94 通过。核对 409 专用头、原值及舍入结果、未写库、已提交丢响应后不带确认重放、同键冲突。相邻扫码、并发及精度验证分别 79、89、63 通过。测试用 Flask 宿主补独立签名配置，保留原断言。其余草稿入口未逐一验证过期。
- **生效确认** 本地隔离 HTTP 通过，未确认手机实机、目标 CI 或生产。
- **扩大复核** 手机工单领料和扫码出库确认也使用该服务，列入相邻回归。test_mobile_scan_submit 通过数据库触发器拒绝扫码入出盘的二次日志写入，核对 1.235 人工确认后取 1.24、丢响应原键重放、单据与流水，盘点只登记实际数。入出库必需审计仍同事务，二次日志故障可观察。单扫入口自有 ScanSubmitRequest 校验且 A8 独立移除无差异，撤去该处旧豁免。

### BUG-2026-12-27-040: 报表及相邻库存查询漏传仓库时使用了默认仓

- **复现与影响** 在 6bb5af8cf 的管理员和仓管合成请求中，库存周转、物料收发、库存分析、库龄分析未传仓或传空值，查询、导出、打印预览和打印 Excel 均能读到默认仓数量 10。252 次请求和 48 次数量核对有 36 个断言差异，其中包括返回成功但无明细的响应。
- **排查与修复** report_request 统一校验 28 个构建器的仓库参数。保留首次页面预选、已支持的显式全仓 0、历史仓及关价限制。stock_query、库存搜索、看板分析和入库、出库、盘点、调整列表导出要求提交仓库。列表工具栏传入页面已应用的选仓，桌面嵌入与移动导航保留首次打开行为。看板 AI 沿用 AI-BROWSER-AUDIT-FIX-20261031-003 的仪表盘分析入口，不改推理和权限。核对移动端、原生接口、列表打印与报表工作台已有的选仓检查，未改写账、交易、模板及打印设备。
- **回归** test_report_explicit_warehouse 和 test_report_warehouse_guard 核对未选仓、空白、换仓、全仓及四仓流水。隔离回退复现漏仓出数，修复后 224 条渠道检查、原 36 处差异复测通过。test_audit_20261020_inout_export_filters 和 document_workspace_browser.cjs 分别覆盖导出工具栏、页面切仓与清空。
- **2026-12-27 增量回归** 3993a1d5 的 tests/verify_app_py_split_export.py 两个成功用例仍漏传仓库，真实接口拒绝 400。按夹具仓库编码取 ID，两个入库导出别名保留成功断言，并查验工作簿表头及缺仓、空仓的拒绝响应。复核菜单、工作台、盘点和调整导出测试均已传仓，未改业务校验。
- **生效确认** 本地隔离验证，目标 CI、Windows 和现场待确认。

### BUG-2026-12-27-041: 启动私密文件收紧权限失败后静默继续并误报持久化

- **复现与影响** 6bb5af8cf 在 Linux 合成目录用 umask 022 注入权限拒绝。新建应用密钥、新建和存量助手令牌三处均留下 0644，两个新文件清除了待写标记。
- **排查与修复** 从 startup_files 的配置读取追到受启动保护的写入，反查应用内 chmod 与同类存量密钥。startup_private 使用排他创建和句柄检查，Linux 用 0600 创建并复查属主、类型、链接数和实际模式。Windows 创建时限定 DACL，读取已有文件的权限作核查，不自动重写已有 ACL。新建失败不报成功，保留待写状态及原生产保护。存量拒绝以不含异常原文和凭据的错误提示告警。环境配置和导入期不新增写入。
- **回归** test_startup_private_files 在旧实现复现拒绝、并发覆盖与生产保护误判，修复后通过 Linux 拒权、重试、链接和权限无效用例。Windows 只验证描述符解析样本，未触碰实机。
- **生效确认** 本地合成数据，目标 CI、Windows 真实权限和现场待确认。

### BUG-2026-12-27-042: 库存台账验证脚本仍依赖旧条件文本及工作目录可写

- **复现与影响** .477、G 及 6bb5af8cf 均有 3 项失败。两个历史静态条件与单一物料规则脱节，又在只读目录建日志，未执行动态核账。
- **排查与修复** verify_ledger_required_material 对照 ledger_report 的 ID 和去空格精确编码表达式及原零汇总。复用隔离入口，按库存服务生成四仓数据。区分联想选中 ID、精确编码与错误的模糊匹配，分开明细和合计。查询 API 八组对照未发现相同业务缺陷，未改库存代码。
- **回归** test_historical_verification_contracts 启动真实子进程，回退时非零，修复后脚本 51 项通过。核实 A 的两行净量 13，B 的单行、异仓、条件冲突及查询前后流水数。
- **生效确认** 本地隔离脚本验证，目标 CI 待确认。

### BUG-2026-12-27-043: 销售自检未跟踪迁移、写路由及隔离夹具

- **复现与影响** G 及 6bb5af8cf 的 STC-001、004、007、009、010 失败，动态脚本未建合成表。启用合成建表后还发现批次开关和客户端身份保留会干扰业务断言。
- **排查与修复** verify_sales_module 对照 legacy_migrate、拆分模型、销售与报价等 36 条实际写路由、事务锁和待发货校验。仅在受保护的内存库建立独立账号，按库存服务入账，开启本例需要的批次和价格维度，使用系统返回的单号。离开管理员上下文后再核实只读用户身份、403 和订单数。销售草稿只读核验沿用 AI-SALES-F01-FIX-02，不改销售权限或 AI 执行逻辑。
- **回归** test_historical_verification_contracts 在旧实现失败，含迁移列、外键、锁、待处理草稿和报价授权破坏用例。动态验证含金额税额、重复下推、同物料逐行回写、取消删除、打印、导出及权限。
- **生效确认** 本地隔离验证，目标 CI 和现场待确认。

### BUG-2026-12-27-044: 系统设置回归仍只在入口查找价格维度定义

- **复现与影响** 6bb5af8cf 的 test_production_trial_fixes_20261210 在取旧顶层赋值时抛出 StopIteration。原测试未核对拆分后的装配绑定。
- **排查与修复** 从 app.py 的实际导入、阶段调用和元组接收逐项核到 assembly.policy_setup 的返回、构造函数及 core.setting_catalog 声明。保留默认关闭、页面和壳层断言。核对相邻入口拆分与设置测试，未改配置及业务默认值。
- **回归** 原基线失败，修正后定向复测通过。丢失导入、接收次序变化或默认值不符仍会触发断言。
- **生效确认** 本地隔离验证，目标 CI 待确认。

### BUG-2026-12-27-045: 期初 Excel 导入在保存点回滚失败后仍提交不完整库存

- **编号映射** 2026-12-27 合入 7d55ae7f2 时保留主线旧回执风险 025。G 48e0cbd78 的期初导入保存点回滚条目由 025 顺延至 045。

- **复现与危害** 0d6ecabbf，隔离双仓原余额 3、2，导入 7、9。在执行真实总账更新后注入行错误，并由 SQLite 拒绝 ROLLBACK TO。第二行故障时接口返回 200 并报跳过，重读总账为 21，流水合计仅 12。仅在合成库复现。
- **根因与修复** `app/routes/batch_import.py` 的 `opening_stock_import` 捕获保存点回滚异常并继续。现在只有回滚成功才可跳行，回滚异常进入原外层整批撤销和中文失败响应。正常行级部分成功、预检、去重规则、入账函数和历史数据保持不变。
- **R6** 检索全部 begin_nested、保存点回滚及导入调用。PC 表格和脚本的正式期初文件导入共用该路由。期初批量保存、移动期初和其他导入没有该处行级异常后继续提交的流程。物料清理同类问题见 046（G 原 026）。库位建账显式回滚失败会外抛，单号分配仅处理唯一性冲突，期初删除提示是附加只读查询。后三处未做等价双故障实测。
- **R8** 既有期初、金额、上传与相邻用例 219 通过。新增 `tests/test_opening_import_savepoint.py::test_opening_import_row_rollback` 覆盖库位双态、首末行错误和正常或拒绝回滚。修前及隔离撤销均 4 失败、4 通过，修后和恢复均 8 通过。核对单头、明细、总账、流水、启用时库位分仓余额和故障解除后的整批重试。
- **生效确认** 待确认。仅本地隔离验证，未推送、未验收目标 CI、未操作生产或修订历史账。

### BUG-2026-12-27-046: 批量删除未使用物料时回滚失败仍提示已保留

- **编号映射** 2026-12-27 合入 fe6032f96 时保留主线工单请求编号 026。G 48e0cbd78 的物料删除保存点回滚条目由 026 顺延至 046。

- **复现与危害** 8c6d3b031，合成管理员选三条未使用档案，第二条带零余额辅助行。SQLite 触发器拒绝删除该物料，同时拒绝回滚保存点。旧版仍报两条成功、一条保留，被保留档案的辅助行已经丢失。
- **根因与修复** `app/services/material_delete.py` 的 `delete_unused_materials` 在同一捕获中处理业务删除错误与保存点退出错误。改为显式区分删除、回滚和提交。只有成功回滚才能标为已保留。保存点建立、回滚或释放失败传给 `app/routes/material.py` 既有整批回滚及 503 响应。保留口令校验、引用检查、非零库存保护、写锁和普通单项失败的部分成功规则。
- **R6 与 R8** 唯一业务调用为 /material/delete，关联排查见 045（G 原 025）。原删除、历史兼容及并发测试 60 通过。新增 `tests/test_material_unused_delete.py::test_failed_savepoint_rollback_must_not_commit_partial_cleanup`，原版和物理撤销均返回 200 而失败。修后和恢复均通过，重查四条档案、辅助行及删除审计，解除故障后重试仅删除选中三条。原普通单项失败回归继续保留。
- **生效确认** 待确认。仅本地隔离验证，未推送、未验收目标 CI、未操作生产。

## 已修复并纳入回归 · 回执与单据关联（2026-12-27）

### BUG-2026-12-27-025: 通用网页回执在草稿删除后可指向复用编号的另一张单据

- **状态与影响** P1。74758b33 的合成隔离环境有三个入口复现。旧请求返回的可办理目标可能已经换单或换仓，重放本身未发现额外过账。不能据此认定历史上已发生错办。
- **复现** 同一经办人用请求编号下推销售出库或工单完工入库 4 件，原请求重试正常。删除草稿，使用新请求创建 7 件草稿，内部 ID 被复用。重发旧请求得到 200 和原单号，地址现在指向 7 件新单。工单样本显式传入请求编号。复制甲仓盘点草稿、删除复制件、再从乙仓复制后，重放首个复制请求同样返回 200 和已属乙仓的 ID。预期失效重试返回 409，不带可办理目标，原有效请求仍返回原结果。
- **根因及同类排查** app/services/web_document_idempotency.py 的 _document_idempotent 在账号、端点、请求号和内容指纹匹配后直接重放成功响应，没有核对目标单据是否仍为原单。app/routes/sales.py、work_order.py 和 check.py 分别返回地址或 ID。入库下推的独立来源校验不覆盖上述入口。按装饰器定位 40 个网页命令、22 个网页保存和 6 个手机候选，需继续区分复制、批量、多目标、仅提示和独立原生回执。候选数量不等于缺陷数。
- **方案与回归条件** 在原事务内绑定真实目标身份，删除及批删不得让失效回执重新指向新单。无法确认旧目标时提示回来源核对，不自动重办。覆盖同号重建、跨账号、回滚、旧版回执及报价转单后重试。首轮隔离方案虽拦住两类下推，却漏盘点复制并误拦报价。该版本未采用。现场遇超时应从来源核对目标单号、仓库、行及数量，避免沿旧页面继续办理。
- **修复** web_document_idempotency 在同一事务内保存导航目标的模型、主键、单号、创建时间。重试先核对原账号、操作和请求内容，再核验目标，缺失、复用或旧记录身份不足时返回 409 提示人工核对，不自动重做。入出库保存结果回查继续对已删除或单号不同返回空，对同号但无法证明身份者拦截。不改历史单据、数据库结构及权限。
- **覆盖范围** 同源复制、工单、采购及销售下推、委外、库存、新建保存、期初、BOM、MRP、移动领料和批量扫码草稿共用核验。批量目标全部核对，报价保存绑定报价本身，报价转订单另核订单。没有可导航业务目标的提示、纯历史结果、非单据主档及独立原生回执不改变。已生成的书签、直接打开的地址不经过重试接口。
- **回归** tests/test_replay_deleted_document.py 用真实请求覆盖销售与工单删除重建、跨仓复制盘点、旧式回执、报价转单后的正常重试。原版 4 个负向场景失败，报价对照通过。保留有效回执和仓库分账断言。
- **2026-12-27 追加核查** fe6032f96 的 CI 暴露 tests/verify_document_number_conflicts_20261108.py 和 tests/verify_purchase_receipt_candidate_20261109.py 三处源码抽取缺失。两套脚本现执行真实目标核验，使用合成入库模型与创建时间。按确认的失效拦截口径，有效重试仍返回完全相同的结果，删除后原始回执内容不变，对外返回 409、提示核对、无目标且不重建单头和明细。隔离验证 10+13 项通过，撤销测试修订后两组失败，恢复后通过。命令族从采购预占夹具引入该函数，独立完成通知测试不绑定导航目标。业务代码未再改动。
- **生效确认** 待确认。需核对目标提交 CI，发布后须在实际入口验证。未部署。

### BUG-2026-12-27-026: 工单完工入库在响应丢失后重试可能重复创建草稿

- **复现与影响** P1。74758b33 的工单页在第一次响应丢失后重试，两个请求均不带请求编号。计划 10 件，已领齐，合成接口先后申请 4 件两次会建立两张草稿，剩余可申请数量从 10 降为 6 再降为 2。未实际入库。相同请求号对照只生成一张，剩余 6。
- **根因及同类排查** 页面调用 WMS.api.postRaw，但 app/static/js/api.js 的新建操作清单漏列工单下推。销售选单和盘点复制已自动附号。工单下推领料、退料和子工单均有独立创建语义并使用同一后端命令回执。移动扫码、原生 API 及其他自有请求号继续按原规则处理。没有请求号的独立调用无法区分重试和再次下单，不能仅按相同数量合并。
- **修复与回归** 为工单四个新建操作使用已有请求编号机制，网络错误保留当前页同一意图编号，成功后新操作使用新编号。tests/test_web_document_idempotency.py 的 test_actual_api_attaches_and_retains_retry_keys 在真实 api.js 中模拟丢失响应及成功后另办，tests/test_replay_deleted_document.py 核对待办额度与两仓流水。未改完工、领料、库存计算或正常新单规则。
- **生效确认** 待确认。发布后需刷新网页加载新脚本并验证，旧标签页、跨设备、无请求号直接调用仍需核对原单。未部署。

## 已修复并纳入回归 · CI 祖先取证（2026-12-27）

### BUG-2026-12-27-047: 多父历史提前阻断可证明的 Android 近端构建

- **复现与影响** 428ebdb3 的 Android 输入距目标在第一父链为 120 笔，完整拓扑为 200 笔。再提交即超过旧查询预检上限。临时 Git 合并史中，即使紧邻目标的祖先已有成功构建，旧版仍直接报未核实。影响 scripts/check_ci_green.py 和调用它的 Windows 工作流。
- **修复与边界** 保留目标 SHA 优先、原六类输入和完整对象证明。仅在第一父链能在限额内到达输入提交时允许在合并历史的最近窗口取证。仍按完整拓扑逐笔核查 main 的精确 SHA，最多查 200 个祖先。未命中、对象缺失、输入不同或查询异常均不放行，不能跨过失败、等待或窗口去取旧绿。未改 Android、版本、工作流、发布或权限设置。
- **回归** 检索 Android 祖先、Windows 分发及 CI 查询调用。tests/test_check_ci_green_android_reuse_20261116.py 和 test_check_ci_green_output_encoding.py 在临时 Git 仓与模拟 API 中原 29 通过。新增合并、候选失败或等待、侧父查询错误和窗口外成功反例，旧版与隔离回退均复现，修后与恢复各 30 通过。
- **生效确认** 仅本地隔离验证，目标 CI 和现场待确认。

## 已修复并纳入回归 · 入口迁移验证（2026-12-27）

### BUG-2026-12-27-048: 入口拆分后七项独立契约仍检查旧装配位置

- **复现与影响** 428ebdb3，WMS CI #3112 的 verify 分片 0、2、3 和 unit 分片 1 共七项失败。五份验证定位旧入口，未发现产品回退。独立离线检查同样复现七项，运行时过滤器另在项目容器内检查。
- **根因与修复** 核查入口、装配、真实实现、相邻验证脚本和调用方。verify_bug_2026_10_07_007_business_context 追踪 AI-C02 模型上下文两个同名重导出与消费端。verify_bug_2026_10_07_004_vision_json_only 沿对话装配核对图片 partial 绑定和兜底。verify_bug_2026_08_11_007_ui_chinese 检查三项 Jinja 绑定、AI-C11 巡检及采购、AI-SALES-F02 销售任务目标。verify_makedirs_concurrency_safe 检查 AI-CI-GREEN-004 真实目录参数和两次并发安全创建。verify_wechat_resend_config_guard 复用既有配置工厂验证并检查 PRINT-ROUTING-F01-P7 打印告警回调转交。未改模型、权限、打印、微信或启动逻辑。
- **回归** 保留历史中文、正常和异常响应、全仓目录扫描及默认配置约束。离线 27 项修后通过，隔离回退再现 7 失败，恢复再过。内存中断开模型导入、过滤器、任务目标、视觉、目录参数和配置传递共 11 处均被拦截。
- **生效确认** 仅本地隔离验证，目标 CI 和现场待确认。

## 已修复并纳入回归 · 测试磁盘管理（2026-12-27）

### BUG-2026-12-27-049: Windows 隔离测试重复复制程序并在异常退出后占满工作盘

- **复现与影响** 同一下午 66 份隔离目录能对应到测试任务。旧本机入口在模拟只余 9 GiB 时仍复制，准备中断后残留。组锁取固定参数位置，换序后可能锁错组。
- **根因与同类排查** Windows 入口位于忽略目录，未强制容量检查，正常路径末尾才回收。只读工具漏计 git-runtime。核对脚本、测试、旧入口和浏览器回放消费点。Linux 容器在临时目录中导出，保留其隔离方式。历史回放、独立演练和生产回退不纳入自动删除。
- **修复** Windows 新旧入口共用程序池、预算锁和逐文件登记。异常或取消时核验退出回执，下次启动再检查未完成任务。无回执、文件被改动或链接不安全时保留并报告。旧历史目录、数据库、备份、覆盖文件和唯一证据受保护。
- **回归** tests/test_audit_test_capacity.py、tests/test_wms_verified_files.py、tests/test_wms_test_workspace.py 和 tests/test_ci_isolation_runner.py 覆盖进程锁、容量边界、程序复用、真实子进程中断恢复、文件身份和隔离出口。隔离回退在模拟 9 GiB 下复现原脚本创建 1 份，修复前后对照为 0、1、0。真实低余量在新旧入口均拒绝分配。
- **生效确认** 2026-12-27 本机旧入口已转交受管脚本，拦截前后均未新增测试副本。未在低空间下启动完整 LPAC 业务测试。未改生产服务或数据库。

## 已修复并纳入回归 · 主套件漏收集（2026-12-27）

### BUG-2026-12-27-050: 期初金额与微信通知两组独立测试未被主套件执行

- **复现与影响** 对照 2be2ee0c 和 069a75ac 各八份主套件分片结果，两个文件已分配但均无测试节点。单独运行原脚本分别通过 3 例、4 例，仅以 pytest 收集这两个文件返回 5。遗漏会让期初分仓、失败回滚、通知任务认领等退化不被这两组测试发现，没有据此认定发生错账或重发。
- **根因与同类排查** 两个 unittest 类都在 main 内。主套件只运行 pytest。按两个提交的 tests/test_*.py 清单逐文件对照实际节点，零记录仅这两份。另查 verify_*.py 使用独立分派，不改其执行方式。未变更业务服务、权限、页面、移动端、打印或导入导出。
- **修复** tests/test_opening_amount_synthetic_memory_20261109.py 和 tests/test_wechat_force_during_claim_memory_20261109.py 各新增一个 pytest 入口，隔离子进程执行原套件，同时校验退出状态、例数和成功标记。保留原内存库、禁网络、禁业务应用等限制，不发送消息。
- **回归** tests/test_verify_dispatch_collection.py 两项参数化检查原来均失败，原相邻 10 项通过。接入后 14 项通过，仅撤销两入口后原两项再次失败，恢复后 14 项通过。7 个内部用例不重复计入 pytest 节点数。
- **生效确认** 2026-12-27 本机独立合成进程验证通过。以推送提交的分片节点核对自动运行情况，CI 结果另记。仅测试改动，无需生产部署。

## 已修复并纳入回归 · 95分达标全系统审计整改（2026-12-27）

### BUG-2026-12-27-051: 员工导出与多类单据导出越权、翻单导航未默认锁仓及关价卡片残留

- **复现与影响** P0（审计项 D09-14/D09-06/D09-07）。0ad6baf64 上非 admin 岗位可直接 GET /employee/<id> 与 /employee/export 获取全员手机号；user/viewer 可绕过黑名单访问 /subcontract/issue/export、/subcontract/receive/export 及多类库存单据列表/单张导出；/api/document_navigation 省略 nav_scope 时跨仓返回；关价时 /purchase_report 仍显示「采购价格分析表」卡片。
- **根因与同类排查** employee.py 详情与导出缺 @require_role('admin')；request_hooks.py 导出黑名单漏列子路径与带 ID 单张导出；document_navigation.py 仅在显式 nav_scope=1 时按当前单仓库过滤；report.py 汇总卡片漏接 price_visibility 判定。已按既有角色测试矩阵全仓排查导出入口并保留既有合法排除项。
- **修复** 为 employee 详情/导出加 @require_role('admin')；扩展 request_hooks.py 低权限导出路径与单张导出正则拦截；document_navigation.py 在带 current_id 且无关键词查询时默认锁定当前单仓库；report.py 用 can_expose_price(PricePurpose.REPORT_DISPLAY, ...) 过滤卡片。
- **回归** tests/test_audit95_batch1_permissions.py（35 项）修前在 0ad6baf64 上全红复现，修后 LPAC 隔离验收全绿；同步跑通 6 套既有角色与翻单回归测试零回退。
- **生效确认** 仅本地 LPAC 隔离验证与静态门禁通过，目标提交 CI 与生产生效待确认，未部署。

### BUG-2026-12-27-052: SQLite 同请求二次加写锁静默回滚蒸发前序工单及锁序竞态

- **复现与影响** P0（审计项 D02-01/D07-07）。0ad6baf64 上无 X-Idempotency-Key 时通过 POST /mrp/<id>/push_work_order 批量下推两条关联销售行工单，第 2 轮调用 _acquire_order_write_lock 触发 db.session.rollback() 蒸发第 1 张已 flush 工单，返回 200 声称生成 2 张但库内仅落 1 张（主键撞号）；work_order_release 关联销售行时二次加锁释放首锁且未重查工单草稿态；轻 MRP 委外仓匹配漏兼容仓库编码写法。
- **根因与同类排查** stock_primitives.py::_acquire_order_write_lock 未追踪同一 SQLite 事务内前一次 BEGIN IMMEDIATE 写锁；mrp_push_work_order 在循环 flush 后加锁。R6 全仓排查 sales_equipment.py、opening_stock.py 并统一收敛至 app/services/sqlite_tx_guard.py。
- **修复** 新增 services/sqlite_tx_guard.py 提供 ensure_sqlite_write_lock、prepare_and_lock_mrp_wo_plans 与 warehouse_matches_target；mrp_push_work_order 在 flush 前按升序预锁全部关联销售单；work_order_release、create_sales_equipment_draft 二次加锁后复核状态；opening_stock.py 统一复用写锁重入保护。
- **回归** tests/test_audit95_batch2_locks_concurrency.py 在 0ad6baf64 上真实复现第 1 张工单蒸发与嵌套加锁丢数据，修后 LPAC 隔离全绿；10/10 架构门禁（含 arch_python_size）通过。
- **生效确认** 仅本地 LPAC 隔离验证通过，目标提交 CI 与生产生效待确认，未部署。

### BUG-2026-12-27-053: WMS_NO_DB_TOUCH=1 运行期建表旁路、健康检查缺版本与设备整台漏口

- **复现与影响** P0/P1（审计项 D14-05/D14-14/D03-18/D13-19）。print_routing.py:210 在 OperationalError 时未检查 startup_db_touch_disabled() 直接调用 db.create_all()；/healthz 未输出实际加载版本号；历史存量 1.5 台领料草稿完成、委外快捷发料 1.5/1.001 台与盘点表 2.5 台可绕过或延后拦截；verify_source_encoding.py 未排除未追踪 output/ 目录。
- **根因与同类排查** R6 全仓扫描全部 db.create_all() 调用仅 print_routing.py 存在运行期旁路；全仓扫描设备整台校验补齐 requisition_completion、subcontract_completion、subcontract 快捷发料、work_order 下推领退料、check 保存表与 bom 保存下推。
- **修复** print_routing.py 接入 startup_db_touch_disabled() 拦截返回 503；health.py 免认证不查库输出 APP_VERSION；services/device_quantities.py 增加 device_quantity_error 并在 6 处入口统一校验；verify_source_encoding.py 排除 output/outputs。
- **回归** tests/test_audit95_batch3_ops_device.py 修前真实复现 3/3 失败（含 1.5 台领料 200 穿透与缺表绕过），修后 LPAC 隔离全绿；scripts/verify_source_encoding.py 退出码 0。
- **生效确认** 仅本地 LPAC 隔离验证与静态门禁通过，目标提交 CI 与生产生效待确认，未部署。

### BUG-2026-12-27-054: 普通工单阻塞区缺直达领料、其他入库粘贴上限冲突与重入保焦点范围过窄

- **复现与影响** P1（审计项 D05-09/D05-16/D04-15）。无 bom_contract_id 的普通工单在 #woFinishGuide 阻塞区缺少直达领料按钮；in-order-add.js 其他入库紧凑粘贴硬编码 1001 上限与 5000 配置冲突；document-workspace.js 仅追踪数量框焦点。
- **根因与修复** work_order_detail.html 在阻塞区为普通工单复用 woPostAction 补齐下推领料按钮；in-order-add.js 改用 effectiveMaxRows；document-workspace.js 扩展聚焦追踪至 #wmsDocumentBody 全部非查找可编辑控件。
- **回归** tests/test_audit95_batch4_ui_paste.py 修前 3/3 失败、修后 3/3 LPAC 隔离全绿；lint_no_raw_post_fetch 与全部静态门禁通过。
- **生效确认** 仅本地 LPAC 隔离验证与静态门禁通过，目标提交 CI、真实浏览器复验与生产生效待确认，未部署。

### BUG-2026-12-27-055: 调整、调拨、盘点、工单领料、BOM与发货信息单据缺失原位翻单标记

- **复现与影响** P1（审计项 D04-15/D12-11）。adjustment_add.html、document_table_form.html（调拨/盘点/领料/BOM共用）及 sales_shipment_form.html 未标注 data-sheet-form/data-sheet-fields/data-sheet-lines，导致 document-sheet.js 同类单据连续翻单时无法原位保留表单与明细表 DOM。
- **根因与修复** 参照 in_order_add.html 统一标注规范，为三大公共单据基模板补齐 data-sheet-form、data-sheet-fields 与 data-sheet-lines 属性，不改变原有表单 ID、样式与交互逻辑。
- **回归** tests/test_audit95_batch5_sheet_markers.py 覆盖全部 3 个公共基模板（6 类单据）；tests/frontend_same_sheet.cjs、tests/frontend_continuous_browse.cjs、tests/frontend_document_grid_clipboard.cjs 均实测通过。
- **生效确认** 仅本地节点验证与静态门禁通过，目标提交 CI、隔离全量复验与生产生效待确认，未部署。

## 已修复并纳入回归 · 台账核对（2026-12-27）

### BUG-2026-12-27-056: 月度状态核对漏记六条已入库的登记

- **复现与影响** WMS CI 52124064145 在单元分片 0 和变更用例均报错，实际 fixed 320，历史分布应为 315。8ff25a585 增加 055 后为 321。未改变库存或业务状态。
- **根因与修复** 049、051 至 055 已进入月度文件和索引，目标提交的分拆后清单没有全部登记。按这六个明确编号补入预期状态，不改历史计数，不过滤未知条目。这里的 fixed 是月报脚本的分类，不代表这些修改已经通过全套验收或上线。
- **同类排查与回归** 对照 scripts/monthly_bug_review.py、scripts/query_ledger.py、分月文件、索引与 tests/test_f4_4_ledger_split.py，逐 ID 核实新编号及状态。保留编号守恒、历史分布和查询测试。还原原清单时原断言继续失败，恢复后核对目标和现有暂存环境。独立核对不导入应用，不连接任何业务库。
- **生效确认** 仅涉及台账及测试。待目标 CI 核验，无生产操作。

## 已修复并纳入回归 · 出库有效性（2026-12-27）

### BUG-2026-12-27-057: 已反提交的出库仍影响呆滞分析和 AI 周转

- **复现与影响** 069a75ac，隔离管理员。100 天前建档，库存 100，销售出库 3 后撤回，库存已回 100、订单已发 0，经营分析仍将今天算为最后出库日，助手按原出库统计周转。重新办理同单有重复计数风险。影响经营判断，未发现对应库存错账。
- **根因与修复** app/services/stock_predicates.py 的 _outbound_txn_condition 只剔除冲回本身。现复用 stock_consumption 的出库冲回类型，按来源种类、有效来源号、物料、仓、方向和流水先后核实完整冲回。允许拆分或合并冲回，再办的新流水单独计算。仓 ID 均为空时只接受完全相同的非空历史标识。保留部分冲回或身份不明的原行，不改流水、库存写入、权限、退货和月报口径。
- **同类排查** 从库存服务的发出及冲回种类反查报表、AI、网页、手机、Android、导入、导出、打印、定时任务与脚本。inventory_analysis_report 的最后出库日供应报表查询、Excel、打印。ai/tools/inventory 的 all_warehouse_activity 供应库存健康与巡检，ai/analysis/inventory_answers 使用相同条件统计周转，均经此修复。没有另改独立的净耗用计算、真实调度、移动端或库存过账。未对真实设备和历史单据逐笔验收。
- **回归** tests/test_inventory_activity_reversals.py 通过实际出库接口核对 97→100→97、销售已发 3→0→3、四笔带符号流水及助手结果。另测普通出库、领料、委外发料、售后、调拨、调整的两仓与历史值、多行拆并及四位小数。受影响和相邻模块基线通过 550、平台限定跳过 10。新例原版 8 失败，修复后 8 通过，隔离撤销后 8 失败，恢复后联合通过 558、同样跳过 10。另加同号不同来源的第九例。只留另一项修复时九例全失败，恢复后联合通过 945、同样跳过 10。另在 3 个阶段比对查询、Excel 和打印表格，离线 Chrome 从首页进入报表，1366×768 与 1920×1080 均核对三次明细和导出请求。十万笔全冲回压力样本平均耗时从 125.59 增至 287.18 毫秒，口径纠正有成本，尚未以此判断生产耗时。
- **生效确认** 2026-12-27 本机合成验证通过，提交后另核对 CI。尚未部署，生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 在途查询（2026-12-27）

### BUG-2026-12-27-058: 明确要求扣除按期采购在途时仍只返回现存缺口

- **复现与影响** 069a75ac，管理员询问同仓同料需求 12，采购 10，实收 4，草稿占用 2，已请购 12 中未转 2。助手按当前库存回答缺 8，未按明确给出的需料日说明尚能到货的 6。可能误导重复请购，未据此认定有重复采购。
- **根因与修复** AI-C01-FIX-TRANSIT-20261227-001。app/ai/read_queries.py 调用 app/ai/analysis/shortage.py 的 stock_demand_reply，确认采购权限后复用 purchase_followup_supply、allocate_purchase_supply 和 unplaced_request_quantities。按期在途抵扣 6、净缺 2、未转请购 2、新增请购 0。需料日无效或含糊则要求补充。即时可领仍只看当前分仓库存，不把在途当成可领，不生成单据。
- **同类排查** 历史文本及流式问答共用只读查询，核对助手能力、采购跟进、到货承诺、仓库、分配、未转单余额和 UI 回传。保留原有 MRP、采购、仓库和权限策略。未将单仓单料试算扩大为全厂排产或自动采购，未接真实模型、真机或历史业务。
- **回归** tests/test_ai_purchase_gap.py 覆盖有效在途、逾期、改期、撤回确认、异仓、需料日、权限和即时领用。修前 7 失败，修后 7 通过，隔离仅撤销本项 7 失败，恢复与库存、采购和问答联合验证 945 通过、10 项受平台限制。初版未通过文件长度门禁，回答逻辑归回缺料模块后联合 38 通过，撤销后原 7 个用例再次失败，恢复后 69 个测试文件 1,064 通过。未改变其他单据与库存。
- **生效确认** 本机合成验证通过。待推送后的 CI、部署后验收。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 隔离验证依赖（2026-12-27）

### BUG-2026-12-27-059: 设备校验与事务锁升级后隔离夹具缺少真实依赖

- **复现与影响** 462d44c34、8ff25a585 和 8bf7a6599 的 WMS CI 在物料期初、盘点、BOM、入库来源、调整、调拨、采购预占等检查出现相同失败。逐项对照 .483，17 个单测节点涉及提取函数未绑定设备校验、SQLite 写锁或数值异常。另有两个独立验证脚本消费这批夹具。此类失败影响门禁可信度，不能凭此推断生产错账。
- **根因与修复** 只调整 tests。verify_audit_real_models_20261113.py 按原有受限运行方式装入 sqlite_tx_guard、device_quantities，保留禁止启动应用和联网的保护。test_bom_history_contract_20261113.py 补全设备用量和数值异常。test_inventory_confirmation_flask_memory_20261109.py 供盘点、调整和 verify_check_legacy_contract_20261109.py 的合成业务使用。verify_opening_stock_negative_hint_20261108.py 让实际写锁绑定到已有 SQLite 会话，保留外层回滚。
- **同类排查** 查找函数提取、导入拦截、AST 夹具、旧模型、盘点确认、BOM 递归、期初负数提示及通用回归分发入口。保留原有数量、仓库、权限、写锁、错误处理及隔离断言，无测试跳过或业务代码调整。与委外发料变量及只读导出权限分开处理。
- **回归** gvrebuildundo 仅保留新增测试，原夹具在联合场景中恢复失败。gvrebuilt 38 通过，gvrebuiltfinal 1,064 通过，含上述 17 个同名失败节点。独立脚本的完整流程由目标提交 verify 分片验收。
- **生效确认** 本地合成回归已验证，等待 CI，未触及在线服务。

## 已修复并纳入回归 · 委外发料（2026-12-27）

### BUG-2026-12-27-060: 委外发料草稿添加明细错误引用未赋值的数量

- **复现与影响** 在 .481 之后，仓管向已有委外发料草稿添加普通物料 1.25 或设备 2 台。两个入口均报告添加失败，原修订号用例也失败。隔离合成仓 A 20、仓 B 5，无过账。
- **根因与修复** app/routes/subcontract.py 的明细新增已有表单原值及设备校验，重复调用使用未赋值的 raw_quantity。仅移除这一重复调用，保留原始设备整台校验、数量精度、权限、行版本和事务锁。
- **同类排查** 同一处理器的 /subcontract_issue 与 /subcontract/issue、整单保存、明细修改、收货及其他设备数量检查均沿原校验链复查。禁止把草稿行当作实发，流程不变。
- **回归** gvsubissuebefore 613 通过、5 失败。tests/test_subcontract_issue_add_quantity.py 交叉两入口与两类物料，验证合法保存、非整台拒绝、旧版本冲突、库存总账与两仓及流水均不变。修复后专项 6 通过，隔离撤销恢复 5 失败，联合恢复 1,064 通过。保持原行数仅删一次多余调用后，gvsubfinal 33 个文件 618 项通过。
- **生效确认** 本地合成回归通过。待 CI 和生产验收，生产需重启 WMS 服务生效。

## 已修复并纳入回归 · Excel 单据日期（2026-12-27）

### BUG-2026-12-27-061: 非法日期被替换为导入当天，生产或失效日期覆盖记账日

- **复现与影响** .480 合成入库原有 20，填非法日或让生产日期、失效日期列排在单据日期后面，错误草稿仍可过账 3，查错期间。F28、F29 归入同一日期识别和校验链。未据此判断历史单据有误。
- **根因与修复** app/services/import_headers.py 与 import_rows.py 将空白、无效和合法日期分开，日期表头不再误收交期、生产或批次有效期。app/routes/batch_import.py 在建单及建议建档之前校验首行业务日，防止首行无效后由空日期续行另起单据。期初预览与办理同判。app/routes/sales.py 核对同号订单日期及交货日。
- **同类排查** 批量入出库、期初、请购与采购、委外三单、售后、生产领料、调拨、调整、盘点、销售均检查表头、读值、同号合并、错误路径。保留各入口原有空白缺省、正常行独立办理和冲突回滚策略。未改历史单据、过账计算或权限。
- **回归** tests/test_document_import_dates.py 覆盖真实 Excel、闰日及非法日期、未来日期、异常续行、批次效期、预览及正式办理、两仓查询与打印和 Excel。隔离撤销后 45 个业务样本中 42 失败，3 原有正例通过。修复后 45 业务样本及 4 个解析辅助用例均通过。基线 1,046 通过、1 旧夹具失败及 7 项 Linux 限定。联合验证 1,134 通过、7 Linux 限定、2 项旧源码定位失败。将两项检查沿入口跟至共享校验，明确未来日期拦截、行错误处理、出库日期提示。gvdate6 复验 59 通过、7 Linux 限定。各组不累加。
- **生效确认** 隔离验证完成，待目标提交 CI 和生产验收。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 采购报表（2026-12-28）

### BUG-2026-12-27-062: 采购执行表未区分待办收货和原单可下推余量

- **复现与影响** 合成采购原单 100 件，分推 40、25 件，只完成第一笔。采购执行表原先只有已实收 40 和未收 60，催收时须回原单辨别待办和可推。
- **根因与修复** 报表没有带回在办单占量。app/services/purchase_execution.py 扩展按来源行汇总草稿的既有查询，purchase_order_execution_report.py 分别列所选仓待办 25 和原单全局可推 35。关单不再可推。保留未收、含税金额、订单来源、库存写入口和价格权限。
- **同类排查** 核对内存与 SQL 两条分支、分页、旧仓库编码、分仓和全仓、双仓占用、反提交、原单详情、库管隐藏价格及普通查询、打印数据、Excel。app/services/report_columns.py 共用相同两列，不对草稿计库存。
- **回归** tests/test_purchase_execution_pending_split.py 新增 5 例，隔离撤销 5 例均失败。恢复后专项 gvf19b 39 项通过，gvpurchwide 共 43 个文件，612 项通过、12 项待 Linux。测试直接走下推与完成入口，再对照 Excel 单元格。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · AI 库存（2026-12-28）

### BUG-2026-12-27-063: 显式物料编码无匹配时可能返回相似物料的数量

- **复现与影响** 库存问答中的无效料号旁还有品名等文字时，.480 可能按品名返回另一物料的库存。合成干扰编码和不同库存验证了误答。
- **根因与修复** app/ai/read_scope.py 的 _movement_materials 复用原编码解析，显式料号须逐一唯一命中。无命中、重名或条件冲突时不凭近似名称代查。AI-C01-FIX-EXPLICIT-MATERIAL-20261227-001。
- **同类排查** 核对物料名称与规格、多个编码、大小写、仓名与仓库编码、采购缺口及问答查询。未修改库存服务、仓库权限或模型写入边界。
- **回归** tests/test_ai_explicit_material.py 隔离撤销 11 项失败，恢复后 gvaireadall 437 项通过，gvassistfinal 541 项通过、4 项待 Linux。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · AI 库存（2026-12-28）

### BUG-2026-12-27-064: 模型服务超时后不能接续人工核对

- **复现与影响** 授权用户询问明确物料库存，模拟服务超时。原页面仅提示重试，用户须重新查找仓库及物料。
- **根因与修复** app/ai/question.py 的 _intent_error 使用既有查询权限、仓库与物料解析和 stock_query，条件唯一时附带人工入口。无法核实时不预选、不回显数量。AI-C01-FIX-MANUAL-ENTRY-20261227-001。
- **同类排查** 对照普通对话、无权限、歧义或未知编码、单仓与指定仓等入口。未改变模型超时判定、仓库授权或业务读写权限。
- **回归** tests/test_ai_timeout_manual_stock.py 隔离撤销 3 项失败。恢复后 gvaireadall 437 项通过，gvassistfinal 541 项通过、4 项待 Linux。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · AI 收货（2026-12-28）

### BUG-2026-12-27-065: 送货单位不同仍能将原数量直接写入待办

- **复现与影响** 识别 10 箱，每箱 12 件，物料档案为件。原页面可直接建 10 件待办，未过账。切换物料或新建档案时也可能沿用旧单位。
- **根因与修复** app/ai/documents/matching.py、app/routes/ai_document_confirmation.py 和 app/templates/ai_document_confirm.html 展示原单位、库存单位与参考算式，由经办人按库存单位录入和确认。服务端在写档案或草稿前核对所选物料、真实单位和正数量。更换选择须重核。AI-R07-F01-FIX-DELIVERY-UNIT-20261227-001。
- **同类排查** 对照同单位、异单位、混合多行、新建与更换档案、重复确认、缺失及大数箱规。复用 OCR 数值解析与数量格式化，已识别总件数不重复乘，确认只建待办。错误显示行号。
- **回归** tests/test_ai_delivery_unit_review.py、tests/test_ai_document_unit_binding.py 隔离撤销分别 4、10 项失败。补充大数和提示用例后 gvassistfinal 541 项通过，4 项待 Linux。离线 Chrome 按 320、375、414、1366 宽度验证切换物料、重填 120 和单次提交，服务端验重及库存不变另由隔离用例核对。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 权限与交互（2026-12-28）

### BUG-2026-12-27-066: 多类列表仍显示已禁止的导出，拒绝回到首页后无原因

- **复现与影响** .483 的服务端已拦截越权下载。普通用户和只读用户仍看到部分仓库、往来单位及合同导出。被拒后回首页缺少提示，在窄屏上提示关闭按钮与导航重叠。
- **根因与修复** 模板沿用旧权限或直接写链接。复用现有服务端判断与原导出条件共同决定入口，保留全量后端校验。首页只展示明确的授权提示，适配顶部导航和窄屏操作区。
- **同类排查** 盘点、调整、期初、调拨、委外三页、客户、供应商、合同、员工、销售单及基础布局。核对有权账号按仓导出、无权账号输入地址、异步拒绝和原编辑权限，不新增授权。
- **回归** 旧版 16 项失败，隔离撤回同样 16 项失败。另有 4 项夹具仍期待被拒导出，补验入口、直达及实际文件。最终 283 项通过，相邻 215 项通过、4 项仅 Linux。Chrome 320/375/414/1366 验证首页提示、关闭及按仓工作簿。5 项静态检查均通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · AI 照片入库（2026-12-28）

### BUG-2026-12-27-067: 识别出档案单位编码却被要求重新确认数量

- **复现与影响** .484 引入 065 后，原照片校验脚本的其他入库被误拒。档案单位为个、编码 PCS，识别为 PCS。核实 CI 52143075145 唯一失败，原用例未修改。
- **根因与修复** AI-R07-F01-FIX-DELIVERY-UNIT-20261227-001。建档建议按名称或编码匹配，但确认、匹配卡片和保存仅比较名称。统一比对所选物料真实单位的名称或编码，保留换料时重验、箱件换算人工确认以及仅生成草稿。
- **同类排查** 核对识别卡片、静态和动态搜索物料、新建单位选择、同编码和同名、近似编码、混合大小写、档案先变更、确认后重试。查验其他入库与采购入库均不提前入账。
- **回归** gvunitcodestart 与 gvunitcodeundo 均为原照片脚本和两个新增编码场景失败。gvunitcodefix 34 项通过，恢复后 553 项通过，4 项跳过。四种宽度实测 5 PCS 原量保留，切到箱后清空，10 箱改填 120 件需确认。五项静态检查通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 库存和履约（2026-12-28）

### BUG-2026-12-27-068: 大集合 SQL 变量超限及全仓迭代器漏算

- **复现与影响** 合成管理员按 1 行、1,001 行、1 行查看其他出库草稿。在 SQLite 连接设为 999 个变量时，大单在按物料查仓库流水时返回 500。直接以一次性迭代器查两个仓，原来只计甲仓 3，遗漏乙仓 5。当前列表传列表，不据此认定现场已少算。
- **根因与修复** 原来一次展开全部参数，合仓还重复消费同一迭代器。库存服务及销售发货快照按键去重后每批至多 500 个，按物料保留完整需求、待办及交期顺序，合仓时固定同一组输入。无筛选和空集合仍分开。未改变库存写入、权限、状态及历史记录。
- **同类排查** 沿出库详情与库存查询、分仓和销售履约反查调用，覆盖单仓、分仓、库位、未填仓的历史入库和成对调拨、传入库存及销售草稿占用。页面、移动和 AI 消费共用服务，未改变调用契约。销售更正、来源行校验及合同报表自身的其他集合查询未按极限规模认定通过。
- **回归** gvidbase、gvpocontrol 原实现失败。gvidfit 10 通过，gvidundo 仅撤实现，7 项变量超限、1 项漏仓、1 项详情 500 复现。补齐 material_rows 独立断言，gvidtitle 原实现超限，gvidlocked 恢复后 158 通过、3 项留 Linux CI。逐行校验明细和总数，无新增流水。消除重复分仓选择后 gvidfreeze 共 159 通过、3 跳过，含 250,001 个键的服务查询。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 本地草稿和长单（2026-12-28）

### BUG-2026-12-27-069: 恢复入库草稿丢往来单位、长单行及合计重算

- **复现与影响** 合成管理员在表单中选中往来单位后刷新，原入库表只留可见名称或丢失选择。领料 500 行在恢复时有明细无法解析，1,000 行的预载范围外有 502 行不一致，未完成提交。原单粘贴成功不代表刷新后能找回。
- **根因与修复** 入库草稿保留所选对象类型、ID 和名称，恢复时核对，不按同名猜测。共用草稿逻辑按当前仓补查未载入物料，失败、换仓、编辑、重复恢复及放弃时不让过期结果覆盖输入。批次内仍逐行计金额，结束后按实有行重排和汇总。没有改变业务单据状态或库存过账。
- **同类排查** 从 document-draft-autosave、document-grid-clipboard 反查入库、领料及共用表格。按供方、客户、移除或改名、旧草稿、异步返回顺序及批量场景验证。服务端草稿、移动离线队列及表头其他权限保持原约束。采购选单提示另立 070。
- **回归** gvdraftverified 9 项目标失败，gvdraftundo 同批含提示对照 15 项失败。gvgridfocus 60 通过。离线 Chrome 1366 和 1920 视口粘贴 102 行，并另验千行及换仓。gvpostprofile 回放确认入库与领料各含 2、1,000 行，重试两次单号一致、无重复过账，打印和详情逐行复查。gvgridwide 1032 通过、10 跳过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 采购收货（2026-12-28）

### BUG-2026-12-27-070: 区分生成采购入库草稿与带入表单，明示库存生效时点

- **复现与影响** 采购单详情原显示生成入库单，未说只建草稿。入库页选单的说明也可能让经办人误以为已新增单据。核对的是生成前可见提示、办单状态和实际库存。
- **根因与修复** 采购单详情、确认提示和服务端成功消息指明生成待核草稿，不增加库存。入库表单按原路径带入选中明细，保存前不新建单据。保留两条路径原有权限、占用、来源校验与幂等处理。
- **同类排查** 核对原单、跨单选行、入库页面带入和采购执行表。隔离 Chrome 显示订购 100、实收 40、未收 60、待办 25、可下推 35。取消未发请求，确认 24 一次，选单带入 12 和供应商未发写请求。打印模板和前后翻单三个可选读取未在该次回放中模拟。
- **回归** gvpocontrol 为 400 通过及 5 项失败，含 068 查询。gvpoundo 独立撤回 4 项提示或消息失败，gvpofit 5 通过。单仓 40 生成 24 后仍为 40，人工办理变为 64，另一仓不动。两种下推同键重试保持草稿单号和单据 ID，未增加流水。gvpowide 814 通过、0 跳过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 库存隔离验证（2026-12-28）

### BUG-2026-12-27-071: 为两套期初及历史来源验收加载分批查询的真实依赖

- **复现与影响** BUG-2026-12-27-068 增加来源单据分批读取。提交 11e05fcf8 的 WMS CI 52151989495 中七项单元测试及两套独立验证失败。Windows 使用原受管入口调用同一批隔离测试，gvastred 三组均复现。按原单解析历史流水时报 iter_id_batches 未定义，导致核仓提示无法给出数量。该异常发生在测试的独立命名空间。
- **根因与修复** 两份验证脚本按原方式从 services/query_batches.py 提取真实 iter_id_batches，不启动应用、不解除文件库及网络限制。应用代码与原库存校验不变。针对最后一个批次加入 1,000 个不存在的来源和真实来源，检查缺失、重复及原仓归属。
- **同类排查** 从 stock_primitives 的历史来源查询追到 verify_audit_real_models、verify_opening_stock_negative_hint 及其传递调用者。核查期初提示、整单撤回、旧数量冲回、调拨、来源复用、销售用量、全仓库存和分批查询。两个验证脚本在本机由原 test_warehouse_lookup_in_both_isolated_source_suites 入口逐个执行。
- **回归** gvastbound 七项原失败节点独立复验。gvastundo 仅撤去函数绑定后重新出现该名称错误。恢复真实依赖后，gvastwide 349 通过、3 跳过。 原有断言、测试数和异常保护均保留。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 领料和其他出库（2026-12-28）

### BUG-2026-12-27-072: 错误返回本次提交的明细序号，按实际显示行定位输入框

- **复现与影响** 领料和其他出库提交时，原响应只报物料或提示文字。相同料号出现在多行，错误在第 102 行，焦点却留在第一行。输入校验和路由校验分属两个阶段。
- **根因与修复** 在原失败响应增加必要的行号、字段，保留状态码、原错误及输入值保护。页面以本次发送的非空行对象匹配当前行号，不按编码搜索。行已移除或相关输入已修改时不强行移动焦点。库存及权限检查均不变。
- **同类排查** 核对通用 JSON 参数层、旧表单回退、出库单各业务类型、浏览器明细提交和重试。验证两行、空行间隔、末行、同码多行及提交期间换料。来源单、价格可见性、保存后办理、重复请求保护和其他接口维持原约束。
- **回归** gvissuebase 定位用例 10 项失败。gvundo9x 撤回后 11 项行定位失败，另 9 项统一请求单列。gv9typedundo 单独撤回 JSON 行号出现 1 项失败。gv9xready 74 通过。Chrome 核对实际焦点，回放 102 行各 0.1，首次拒绝零写入，更正后同键重复一次只留 1 单。甲仓 30→19.8，乙仓 7 不变，合计 104 笔流水含原始 2 笔。gv9xwide 1,006 通过、7 跳过、2 项因 071 验证依赖缺失失败。恢复依赖后，gv9clean 1008 通过、7 跳过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 领料、普通出库与库存（2026-12-28）

### BUG-2026-12-27-073: 整单读取设备单位及分类，持锁复核已明确归仓的扣料余额

- **复现与影响** 仓管一次办理 25 行领料，查料和校验逐行重复。设备数量校验在 SQLite 参数上限为 999 时，对 1,001 行先报参数错误，未能提示末行必须整台。1,000 行合成领料原需 21,035 条 SQL。热点在反复查仓库归属及逐行刷新。
- **根因与修复** 普通出库按批加载物料、单位和分类，一次加入明细再刷新，模型校验复用同一装载函数。办理沿用已核实的仓库。仅在关闭库位、多仓、有流水且本物料仓库外键全部非空时省去别名追查。在物料锁内计算分仓余额，条件更新再核分仓、空键与总账。历史空键、无流水、单仓、库位和负库存沿用原判据。
- **同类排查** 沿集中库存写入、出库办理、设备数量和仓库解析追查采购、领退、调拨、盘点、销售来源、移动及 AI。验证旧仓名、库位、跨仓、撤销回滚和精度。两处抽取函数的测试装入真实仓库解析依赖，同时核对仓库与位置，不放宽断言。
- **回归** gvissueitems 2 项、gvstockowners 1 项失败。gv8threeundo 只撤回修复，3 项再失败。gvpreseries 与 gvpostseries 各 1 次预热加 5 轮，七档实办重试，千行 SQL 降至 7,044，耗时中位 29.84→13.04 秒。gv8contention 两连接争最后一件仅一笔成功，跨仓千行仍有 13.7 秒等待。gv8tail 浏览器断连保留千行。gv8wide 写报告内存不足，不计成绩。185 个文件同版拆分，2,616 个节点首测 2,493 过、41 跳过、82 失败或错误。相同内容复验，61 项内存相关失败消失。余 21 项对照 054efc165bb 原版逐名逐项同因失败，19 项受限 Git、1 项暂停打印、1 项回读复用临时表，列为 Windows 待办。gv8a 372 通过，含千行原文重发只落 1 单，10 张收货和领料共 2,000 条流水，甲仓 9,000 乙仓 0。首轮架构钩子发现仓库模块反向引用，改由库存入口传入原容差。gv8boundary 核对容差内外、原文重发及两人竞争，68 个文件 527 项全过。再次同仓一次成功一次拒绝，跨仓千行另一笔约 13.1 秒。五项静态检查及架构预检通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 单据明细与库位推荐（2026-12-28）

### BUG-2026-12-27-074: 统一单元格保存及智能库位推荐的请求与失败处理

- **复现与影响** 请求组件未就绪时，原表格或库位页面可能使用备用传输绕过统一错误处理，已嵌入页面的回调也可能直接抛错。真实只读明细页没有写入。本次覆盖旧表格回退路径和库位重试，未推定已发生越权。
- **根因与修复** 入库、出库明细和 ExcelTable 默认保存共用一个入口。库位推荐及明细保存均用 WMS.api。组件缺失时明确提示，保留编辑值，不发送写入请求。组件就绪后由用户重试，保留原修订号、状态码及失败提示。AI-C13-LOCATION-FIX-20261228-001 不改仓库范围、角色和人工确认。
- **同类排查** 核查表格默认保存、页面自定义回调、库位推荐初始化及刷新、浏览和编辑控制、请求头、修订冲突及缺失组件。其余移动、原生、导入导出、打印和后台不调用这组页面保存回调。Windows 长命令的 4 条 Node 用例改从标准输入读原脚本，原断言保留。旧 PC 静态检查改沿 postRaw 跟踪 HTTP 状态，用真实客户端验证 503 错误页和错误返回成功正文、409 及 200。出库和领料均核 11 处直调与 1 处共用表格调用，Node 装入实际表格，原有 12 条路径不减。
- **回归** gvtransportbase 530 通过、3 跳过、13 失败（含 4 条命令过长）。gvdetailpost 新增页面回调 16 项失败。gvdetailready 204 通过。gvembguard 真实路由复测缺修订号 409，正确修订号数量 1→3，仍待办且库存 20。离线 Chrome 验只读切编辑和旧表格回退、组件缺失与恢复及推荐失败。gvtransportundo 撤去业务修复后 25 项再次失败，余 50 项通过。首次分段 2,025 通过、13 跳过，原 PC、出库和领料测试共 11 项未跟随发送路径。补齐测试依赖后 gvpcpre 的 3 项检查在旧代码失败，gvpcfocus 165 通过，gvpcundo 撤销实现后 28 项再失败、51 项通过。gvtransporta gvtransportbnew gvtransportc gvtransportdnew gvtransportenew gvtransportf 共 2037 项通过、13 项跳过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 合成恢复验证（2026-12-28）

### BUG-2026-12-27-075: 恢复后的读单演练使用独立内存库，保护原测试连接与临时表

- **复现与影响** 在受管隔离环境，前置用例使用过 SQLite 临时表。整组恢复演练复用同一条内存连接，PRAGMA database_list 同时含 main 和 temp，导致读单检查失败。使用同一连接作恢复目标还有覆盖夹具数据的风险。
- **根因与修复** 仅改 tests/test_joint_recovery.py。先核实为合成内存环境，单独创建内存引擎，临时绑定在测试应用内，应用上下文退出并删除会话后才释放引擎。用主表 42 和临时表 17 检查原连接未被替换或清空。原有单库、附件摘要、配置及单据断言保留。
- **同类排查** 核对联合恢复、校验、备份调度、目录、恢复窗口、SQLite 边文件、版本一致性和目标保护。核查实物图片和表格格式的合成附件，四仓分别 1、2、3、4，合计 10，逐单核对打印预览和表格读取，未发送打印任务。不涉及产品恢复脚本或业务数据变更，未代表已完成异机灾备。
- **回归** gvrpbroad 140 通过，读单与原连接保护 2 项失败，另 3 项 Git 建仓失败。首个候选释放时机不当，gvrpfocus 仍 1 失败。调整后 gvrpscope 6 通过。gvrpundo 只撤读单连接修正，2 项按原故障失败，2 项通过。恢复后 gvrpwide 13 个文件 142 项通过，gvrpgit 附带 3 项建仓在 setup 阶段被 Windows 隔离权限拦截，与基线一致，留 CI 核对。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 扫码打印验收（2026-12-28）

### BUG-2026-12-27-076: 区分内存排队、关闭自动打印与外部操作暂停

- **复现与影响** Windows 受管环境暂停外部操作。原测试替换了不再被扫码确认调用的旧位置，把暂停状态误作已启用，断言未能验证实际排队逻辑。
- **根因与修复** 仅改 tests/test_android_audit_batch1_20261202.py。在测试内存库核对真实开关和实际暂停策略。只在合成排队场景模拟队列可用，保留配置读取、真实入库确认和任务记录，禁止启动消费者。暂停场景沿用真实策略并断言无任务。
- **同类排查** 沿手机草稿、安卓、自动打印开关和调度检查。逐项要求草稿不动库存，确认后 10→14，增加一笔流水。允许排队时恰好一个 pending，来源 scan_draft_confirm_in 和实际仓管账号一致。开关关闭或暂停时 0 个。无打印机和手机真机验收，未更改任何系统策略。
- **回归** gvprintbaseline 43 通过、14 失败。gvspeedfixture 中本文件 2 个保护场景失败，gvprobequeue 中本文件 7 项通过。只撤测试修正后 gvprintundo 的启用和关闭两项再次失败，5 通过。恢复后 gvprintwide 214 通过、36 失败，gvprintadj 55 通过、15 失败，两个组全部 51 项均与原版同名同首行，见 gvprintapiold、gvzeroothera、gvprintbaseline。gvprintguard 的全部 15 个扫码和暂停保护用例通过。另核目标 CI。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 手机批量扫码（2026-12-28）

### BUG-2026-12-27-077: 零价扫码批次首次确认错误提示单据被修改

- **复现与影响** 手机扫码三行，同一仓库两种物料。批量入库或领料时不传单价、或单价为零，草稿创建成功，首次确认就返回 409。未改变明细，数据库仍为待确认，原三笔期初流水不变。单价 2.50 时可正常确认。
- **根因与修复** 对照新建、返回与重新读单，各字段仅 total_amount 的表示从 0 变成 0.0。金额合计从浮点零开始，使全零时的类型与 Float 列回读一致。沿用修订、账号、权限、库存和请求重放检查，不替换旧单修订号。
- **同类排查** 核对批量扫码生成及确认、网页行编辑、原生语音建单、待办读回、领料和销售退回。原生语音只提交草稿，后续读单取新版本。新增测试覆盖未填、零价、非零价和第二账号实际改行，核对两仓、同料领料各行用途、经办人、同请求重试与库存流水。另用 Chrome 离线复核触控提交流程。
- **回归** gvwonav 与 gvrevisiontrace 入、出两向复现。gvzerored 的 4 个新回归及 2 个字段核对失败，另有 2 项打印暂停。gvzerogreen 13 项通过。仅撤修复 gvzeroundo 6 个目标节点再次失败、8 通过，恢复 gvzeropost 14 项通过。gvzeroextern 51 通过，4 项暂停打印的失败逐一与改前同名同因。五项静态检查通过。 gvzerowidea gvzerowideb 共 773 通过、20 跳过。为符合文件行数上限移除新增说明，核对可执行语句完全相同，gvzerofinal 14 通过，五项静态检查再通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 分仓单据与采购执行（2026-12-28）

### BUG-2026-12-27-078: 仓库改名后已完成入出库从分仓单据和日报漏出

- **复现与影响** 合成单原仓过账 8、反提交 8，转乙仓过账 20。流水保留乙仓编号，单据仍为旧名。原筛选只比当前名称或编码，乙仓日报、明细和联查漏掉 20。其他未归属的 30 不应自动补入。
- **根因与修复** services/warehouse_scope.py 共用入出库过账归属，先排除表头明确属于别仓的单。只认本次有效过账周期，入库增减明细纳入同一判据。多仓冲突、编号失效、表头与编号冲突不自动分仓。无编号时保留原名或编码唯一匹配。采购执行按收货单 ID 分配后再筛仓，防重名及多单分配偏移。批量处理保留原表头限定，不扩大反提交范围。
- **同类排查** 交叉核对 report_filters、入库和领料明细、采购实际收货和退货、分配顺序、供应商对账、列表和工作台、移动、原生、AI 只读、导出、打印。每日统计保留领料范围，涉及独立工单等业务的口径不变。未改库存写入口、历史原单或合计、导入、账号和设备。对照同仓分行和无关键流水、反提交和重办、错误跨仓、断链、重名和授权。主查取数路径见 tests/test_report_recorded_document_warehouse.py。
- **回归** gvrepinita 的 16 个归属用例原版失败，gvrepflow 90 通过。10 万行合成数据两类查询各 6 次，4 仓总数、数量和每次 9 条 SQL 相同。gvrpmsold、gvrpmsfirst、gvrpmsnext 剔除首次后明细 P50 分别 183、357、245 毫秒。新检查命中 idx_stock_txn_ref，较原版有额外耗时。gvrep78undo 隔离只撤修复后 16 个节点复发。恢复 gvrep78post 120 通过、3 跳过。五项静态检查通过。全批另作联合验证。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 库存历史流水（2026-12-28）

### BUG-2026-12-27-079: 仓库编号缺失提示把已归仓的流水也当成漏记，缺少逐笔核对入口

- **复现与影响** 合成同料 60，空编号中 10 件可经来源归甲，30 件无依据。另有旧名但流水编号指向乙仓的 20 件。旧提示称空编号全部排除，无法区分实际已归仓和疑点。按提示补录可能重复。
- **根因与修复** 库存查询和相关报表共用提示语。仓管或管理员明确进入全仓后，在 stock_query 的只读核对页查看编号、仓库、原位置、来源及判断。复用原位置唯一归属和来源批查，按流水号倒序，先判定再每页 50 条。冲突或缺依据保留待核。禁缓存，不补录或重算库存。历史来源和名称仅供核对。
- **同类排查** 核对库存查询、库存报表、仓库月报、库存台账、收发存。销售账号拒绝查看，漏传仓库、单仓、重复范围、越界游标不返回明细。未修改手机同步、导入导出、打印、AI 查询和库存算法。125 条流水逐页唯一，62 条待核，含 1 个位置来源冲突。Chrome 两种桌面和 390 宽核对 55 条的 50+5 与待核 50+3，覆盖空编号、原位置、旧名与现仓。实际浏览器使用合成响应。
- **回归** gvrepinita 初次夹具单价缺失，补入 0 后 gvrepfixcase 三项到达真实页面断言再次失败。gvrepview 49 通过、1 跳过。gvrep79undo 隔离只撤修复后 3 个节点复发。恢复 gvrep79post 84 通过、0 跳过。五项静态检查通过。全批另作联合验证。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 报表口径（2026-12-28）

### BUG-2026-12-27-080: 按日期汇总标题易被当成全部出库，另有报表缺少明确取数范围

- **复现与影响** 合成已完成入库 82 件，普通出库合计 24 件，其中领料 5 件。按日页的净变动为 77，原说明容易让人误以为按全部出库扣减应为 58。17 个其他页面缺少可供核查的日期、范围等说明。
- **根因与修复** 沿用原按日统计和接口筛选。在 report_view 及 report_catalog 补入入库与普通领料范围、供应商条件、退货、草稿和查询全部变动的去向，补充各报表实际计算说明。未改日期、过滤器默认值、金额精度、库存或历史数据。同步更新报表使用说明。
- **同类排查** 检索报表目录、前端表头、API、Excel、模板预览、后台取数及手机入口。按日页不提供会误导的出库类别选择。测试 18 个页面的说明并独立核算混合单的 5 件、77 件和 10 元。Chrome 两种桌面宽度展开口径并换仓，甲 10、乙 20。仅验证模板和实际下载内容，未连接打印设备。
- **回归** gvrepinita 中 18 项说明断言失败，原合计断言已通过。gvrepview 49 通过、1 跳过。gvrep80undo 隔离只撤修复后 18 个节点复发。恢复 gvrep80post 49 通过、1 跳过。五项静态检查通过。全批另作联合验证。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 工单领料报表说明（2026-12-28）

### BUG-2026-12-27-084: 恢复工单领料单完成状态的完整说明

- **复现与影响** 080 将已完成工单领料单缩写为已完成领料单。gvrepwidea 中既有 test_batch3_subcontract_requisition_and_detail_contracts 失败。补充对实际页面的检查，gv84red 以上两项同时失败。与普通领料存在不同统计范围。
- **根因与修复** 只恢复该句原有表述，继续保留本批补入的退料日期。完工状态不作为工单领料统计前提。未改日期过滤、库存、价格、导出和打印。
- **同类排查** 核对普通领料与工单领料、工单报表、跨月退料、日报、筛选状态、统计口径和手机页面。旧断言不动，实际查询页同时检查工单领料单已完成、工单可以未完工和生产退料入库日期。
- **回归** gv84fix 23 通过、4 跳过。gv84undo 隔离撤去修复后，原有契约和实际页面断言再次失败，21 通过、4 跳过。恢复后 gv84post 129 通过、13 项留给 Linux 检查。原失败逐节点匹配通过。五项静态检查均通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 分仓导出回归数据（2026-12-28）

### BUG-2026-12-27-087: 旧列表导出测试的乙仓库存错误引用甲仓第一张单据

- **复现与影响** BUG-2026-08-17-005 原本验证低库存和四类列表。先记乙仓 10 件，引用未建的入库单 1。随后编号 1 分配给甲仓 IN-A，仅 1 件。078 核对过账仓后在 gvrepwided 拦下仓库冲突，甲仓导出不能查到该条。
- **根因与修复** 将独立的乙仓 10 件改为物料期初来源 material_initial。仍使用双仓和原有全局库存干扰条件。保留所有原断言，另测乙仓反向隔离、流水的来源类型、编号和数量。不改变报表归属与任何业务代码。另立原有冲突场景，先以乙仓 10 件引用编号 1，再建甲仓 1 件单，确认两边都不会归入该张冲突单，原单、原流水均保留。
- **同类排查** 核对原登记、库存服务、入出库列表、调整、盘点、移动端联查、采购报表、改名、无来源与已知仓冲突。检索固定 in_order/out_order 编号引用，32 个文件中 17 个另建单头，3 个含报表或列表导出入口。另两处的 99 和 9876 分别用于 AI 测试或缺来源样本，未发现本例的编号冲突。保留其余测试。
- **回归** gvexp87red 更新验证条件后仍复现旧测试失败，新增冲突检查通过。区分期初来源后 gvexp87fix 2 通过，gvexp87undo 还原来源后同一断言再失败，冲突检查不变。恢复后 gvexp87post 80 通过、0 跳过。静态检查和原方法全部断言结构比对通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 报表工具栏权限测试（2026-12-28）

### BUG-2026-12-27-090: 独立库存报表的模板测试缺少登录角色

- **复现与影响** .489 的 WMS CI 52222038450 完整 8 组共 22,375 通过、237 跳过、1 失败。test_independent_report_toolbars 中独立渲染 stock_query 时 Jinja 报 current_user 未定义。gv90base 在同一提交复现，另 194 项通过。
- **根因与修复** 079 新增入口需要登录角色，脱离 Flask 的模板检查未提供角色。将原模板渲染放入文件中的共用方法并提供对应角色。原工具栏、打印和销售单据断言全部保留。独立验证管理员、仓管及销售，有无缺编号提示两档。没有改程序、账号或权限配置。
- **同类排查** 核对库存查询及共享提示、独立销售明细与报表打印、价格、页码、导出、栏目设置、模板及脚本。95 份含相关入口或字段的测试与 93 份模板装配候选交叉后有 12 份，逐份纳入复验。实际登录角色与直接访问拒绝仍由 test_stock_transaction_warehouse_review 覆盖。
- **回归** gv90red 和 gv90undo 均保留原测试及 6 项新角色检查，未提供角色时共 7 项失败。gv90fix 40 项通过。恢复后 gv90post 309 项通过、20 跳过。已比对原有断言及失败节点。静态规则通过，目标提交的远端结果另核。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 窄屏单据跳转（2026-12-28）

### BUG-2026-12-27-088: 手机宽度下产品入库转销售的结果只打开在不可见标签中

- **复现与影响** 隔离 Chrome 390×844 点击产品入库的转销售操作，服务端已有响应，等 4.2 秒后对应出库页仍在不可见的桌面容器内。两个桌面尺寸能看见。同一路径在原导航上新增的实际 JS 断言失败，gvtab88red 391 项通过、3 项跳过。
- **根因与修复** 窄屏不启动桌面工作区，但直接调用 WmsTabs.open 的办理入口仍向容器添加标签。现在沿用统一地址清理，在当前可见页面打开，保留原单身份参数与锚点。窗口已缩小时延迟恢复不能替换当前页面，桌面会话记录保持原样。
- **同类排查** 从标签打开及恢复共用入口反查详情、表单、列表、菜单位移、报表、助手和入库下推。移动扫码与独立 Android 页面不经此入口。保持原有权限、确认、地址清理和桌面复用，不增加提交或库存操作。两处 JS 测试使用实际依赖。
- **回归** gvtab88fix 18 通过，gvtab88undo 只撤导航修复后同一检查失败，16 通过。gvtab88post 393 通过、3 项留给 Linux。五项静态门禁通过。gvtab88exact 离线 Chrome 使用隔离实测的产品、销售草稿和真实返回页。320、390、768 宽度进入当前页，769、1366、1920 宽度在桌面标签中显示。每次一条请求，核对原单号，无真实网络或设备。 窄屏翻单的正文单号正确，上方标题仍旧，作为独立的标题同步问题处理。扩大到 1、8、9、15 个桌面标签时，原恢复测试单独抽取工作区、未加载 isMobileViewport，四种均中断。改为从同一文件带入实际函数和桌面媒体查询环境，不改原断言，gvtab88adj 共 45 项通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 单据翻单标题（2026-12-28）

### BUG-2026-12-27-091: 手机翻单后正文已切换，顶部却仍为来源单号

- **复现与影响** 仓管从产品入库转到销售出库。320、390、768 宽度的离线 Chrome 进入销售单 SO26120001 后等 4.2 秒，正文与页签正确，顶部仍是 PI26120001。未观察到重复办理。
- **根因与修复** 同一张表单在页面内翻单时，选单先更新 document.title，随后再次加入办理模式，没有同步两个移动顶栏。统一在换单和单据初始化时用纯文本同步标题和当前模式，独立手机首页和扫码页原有标题不变。
- **同类排查** 反查 document-sheet、工作区、手机普通及 H5 顶栏、翻单记录、下推与返回路径。无改写单据或库存操作，保留原路由和权限。新增实际脚本的移动、H5 和桌面测试，CI 浏览器另外核对 H5 产品单加载及刷新。
- **回归** gvtitle91fix 的首轮修改能换单号，最终页签加模式时顶部仍不一致。gvtitle91mount 捕获该差异，保留原单号断言并补入查看、修改、新增三种模式。gvtitle91red 初次旧标题断言失败。gvhead91fix 5 项通过。gvhead91undo 撤销标题同步后再次失败。gvhead91post、gvhead91limits 合计 252 通过、4 跳过。原有 1 项打印队列在受限环境同为 503，留给 Linux 复验。五项静态检查通过。离线浏览器核对 6 种窗口，单号、可见标题和页签一致，单次提交。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 日志与诊断信息保护（2026-12-28）

### BUG-2026-12-27-089: 应用、服务端和结构化诊断记录可能保留敏感值

- **复现与影响** 冻结 .480 的 gvlogs480 和开发版 gvlogsbase 都在 60 项单独测试中复现 56 项失败。隔离生成无害标记，核对写入临时目录的当前与轮转文件、控制台、模拟服务启动和嵌套诊断文件。此证据不能判断生产是否有真实泄露。
- **根因与修复** 原过滤器只覆盖部分形式，服务端三个记录器重建处理器后未挂入过滤，保留策略按字段浅层判断且会将原片段放入拒绝原因。复用 SafeLogFilter，格式化后统一处理消息、已缓存异常、堆栈、凭据和联系方式。诊断递归处理嵌套结构，不改原记录，保留必要的业务编号和计数。启动检查使用实际过滤模块。AI-R14-FIX-LOG-20261228-001。
- **同类排查** 核对日志入口、启动文件配置、服务控制台、AI 诊断及保留设置、独立验收脚本和新增的临时启动依赖。权限和数据库操作不变。未清理、读取或改写既有日志。未证明任意第三方输出和无特征自由文本都能自动脱敏。导出仍需人工检查。
- **回归** gvlogsfix 81 通过，gvlogsundo 撤销应用修复后原 56 项复现。gvlogspost 发现隔离启动测试未装配过滤依赖。保留原断言并补入实际模块，gvstartup89red 在旧程序的启动日志再次见标记，gvlogsret 恢复后 257 通过、2 跳过。五项静态检查通过。另组 gvlogslimits 的 7 项启动文件失败在开发基线已存在，按节点复核并单列 CI 和系统限制。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 下推单据链接（2026-12-28）

### BUG-2026-12-27-081: 已收到下推回执后再点开或经下推历史进入时可能显示另一单

- **复现与影响** 真实入口在合成数据中创建 4 件领料草稿，删除后独立建 7 件新草稿，数据库复用编号。旧回应到达或在原入库页点击时，旧地址只带编号，命中新单。gvlinkred 的 6 项和 gvsheetred 的 3 项确认。未据此认定发生真实错账。
- **根因与修复** 在原业务事务内，按单号、创建时间和有效分配行绑定目标，显示时核对实际查询对象。已删除、换单和重复标记一律返回 409，禁止缓存，页面提示回来源单核对。保留既有按单号和编号查单、已验证原单的重试、状态变化以及原权限。旧历史保留原字段，网页优先用已绑定的 open_url。
- **同类排查** 领料、其他出库、售后出库、产品入库转销售共用检查，核对出库与售后显示入口，以及桌面、内嵌页和手机。现有删除测试按原 URL 的路径段构造操作入口，保留原断言。未新增过账或自动重办。其他业务回执和采购选单的同类场景单独处理。
- **回归** gvlinkundo 隔离撤回 9 项重现，gvlinkpost 恢复后 126 通过、五项静态门禁通过。gvlinkretb 还发现 1 条旧断言要求地址没有身份参数。保留原单路径及手工入口，独立按来源行、时间和编码核对完整网址，验旧链拦截、原数量与撤回。gvauto81undo 复现，gvauto81post 128 项与五项静态门禁通过。80 个文件的 gvlinkwide、gvlinkret 和补验按同一业务源码、逐测试文件最后结果去重，1241 通过，10 跳过。一组因内存不足中断后拆小复验，另 1 项启动检查在原版与本版同因失败，须由目标 CI 复核。离线 Chrome 在两种桌面和 390×844 分别走四种业务。12 个场景中，原回应和历史旧地址均拦截，真实有效原单和后来新单均正确显示。使用合成接口的实际回执，不涉及生产。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 业务回执与领料入口（2026-12-28）

### BUG-2026-12-27-083: 工单、销售、采购或 BOM 返回的草稿地址可在删除后显示后来新单

- **复现与影响** 仓管生成 4 件后删除，独立建 7 件，原工单或销售的回执指到新单。采购按整单或勾选明细生成 2 件，删掉后新建 3 件，带请求号和不带请求号均复现。BOM 两个来源可复现，第三处脚本还会丢掉返回的关联信息。合成样本只有新单的预占，无重复实收或扣库。gv84red、gvbm83red、gvbomui83red 有原版失败记录。
- **根因与修复** 重试时已校验原单，但收到回应到点击地址之间仍可能删单。沿用回执识别原单，在同一业务事务内按类型、内部编号、单号及创建时间绑定地址，打开时按实际查询对象校验。单据已删除或更换时返回 409 且不缓存，指引回来源核对。有效旧回执只在能证明身份时补回链接。保留普通查单和原权限、库存与审批逻辑。
- **同类排查** 从 35 个文件检索 87 处回执调用，覆盖采购收货两入口、申请、工单与领料、委外、销售、设备、售后、批量子单和 BOM。入库转出库保留原分配行核对。报价转销售后有原有删除限制，另验报价路径。三处 BOM 操作直接使用服务返回的地址。关联单页面与 AI 结果另列，不能把本项结论外推给它们。
- **回归** gvdrafts83undo 撤回后 11 项失败，隔离恢复时补齐抽取测试实际依赖的路由和函数，未削减原业务断言。gv83ready 160 项通过，五项静态门禁通过。按文件去重，含主测、gv83same 和 gvsubs83after，共 120 个文件，2047 通过，11 跳过。提交时入口文件增量检查拦截多出的一行，合并相邻同模块导入，逐项核对导入顺序、其余语法树和其他文件摘要一致。中间版 gv83bound 实测 174 项通过，五项静态门禁通过，并复核浏览器结果。离线 Chrome 在 1366×768 和 390×844 分别点击 BOM 列表、齐套检查与领料选 BOM，12 次实点中原单有效均正常打开，删除后旧地址均拦截。另发现小屏按钮文字交叠，独立跟进。提交复核时又发现销售和委外入口超出行数限制，销售出库回执改由销售服务组装，事务和日志仍归路由。最新 gv83result 180 项、五项静态门禁和 12 次浏览器实点通过。与 gvdispatch83a/b/c 合计通过 637 项，跳过 1 项，与前述批次有重叠。另按原有对照组逐名核对 40 个文件，原来失败的 9 项有 8 项转绿，无新增失败。打印队列去重在 Windows 隔离环境中返回 503，原版和本次均有同一失败，保留打印暂停保护与断言，待目标 CI 复核。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 销售查件（2026-12-28）

### BUG-2026-12-28-001: 跨越查件遗漏运单参考运费，轨迹和回单一起查未请求纸质回寄

- **复现与影响** 9b6129897 合成仓管查件，运单已有运费但页面只取账单实收。没有账单时看不到运单参考价。一起查只请求照片，无法同步核实纸质回寄。
- **根因与修复** 单票及按日期查询都漏取 totalFreightAmount 和 totalAmount。kye_api 按价格开关分别校验返回，不补零、不相互代填，退回时不展示。查件页区分参考运费、运单总额与账单实收。组合按钮分别查询运输、照片和回寄，独立处理错误和过期响应。回单类型只作提示，纸质回寄签收仍以回寄单自身轨迹为依据。
- **同类排查** 销售单票、按日期历史和组合查件三处已处理。企业同步不传价格。账单及发货信息只认原账单字段，未改写签回、登记费用或库存。反查 Web、移动端、AI、脚本和报表未发现其他直接展示本次两项参考金额的入口。
- **回归** Windows 隔离合成库。原版 188 项通过，修后跨越及相邻模块 191 项通过。保留新用例回退业务代码验证费用字段、零元展示及组合查询。另验关闭价格、账单口径、回寄待查及换单晚响应。
- **生效确认** 本地验证记录见 kye-receipt28 系列。生产需重启 WMS 服务生效。生产未部署，真实运单及回寄签收待授权后核验。

## 已修复并纳入回归 · 独立验证与单据回执（2026-12-28）

### BUG-2026-12-27-105: 两份单据独立验证没有加载真实链接函数，导致编号与采购收货脚本误报

- **复现与影响** 上游 .491，WMS CI 52248899776 的独立验证第 0 和第 1 组失败。回执提交、重放时调用的 _bind_result_links 未加载。合成编号脚本 10 项中 2 项异常，合成采购收货 13 项中 7 项失败、2 项异常。后者在保存处返回 400，原日志亦指向同一缺少的函数。属于隔离脚本差异，未据此认定现场入库失败。
- **根因与修复** 083 已引入回执链接校验。两份脚本独立抽取真实函数，测试命名空间没有一起更新。参照已使用的采购预占验证，以 runpy 读取原服务，注入真实函数，保留原防护和原有 42 加 57 条断言，新增 3 加 2 条。增加核对同一份单号、创建时间、已保存响应和带有原查询参数的回执链接。
- **同类排查** 按 web_document_idempotency、_document_idempotent、_replay_targets、stage_document_response、_bind_result_links 及代码抽取消费关系检索。采购预占及同组的命令测试已载入真实依赖。其余两处为本次修复。没有修改生产逻辑、数据库、测试分组或工作流。
- **回归** 受管 Windows 内存验收。首轮辅助路径核对遇到权限错误，未执行的两份脚本不作基线。其余 7 个文件 157 项通过。修正辅助路径核对后，加入新断言重现相同两组失败。加载依赖后两组原始输出均为成功。外层统计漏算了故意触发回滚后单列的成功标记，按用例逐一核对输出并重验后，10 加 13 项均通过。仅撤掉依赖时原失败逐项重现。恢复并联合采购候选程序后共 172 项通过，其中两项分别核验独立脚本内的 10 项和 13 项，不重复累加。五项静态门禁通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 采购收货与 AI 确认（2026-12-28）

### BUG-2026-12-27-103: 处理超时后已由重试接管，原请求仍可能建收货草稿占用采购数量，或改写新请求结果

- **复现与影响** AI-R01-FIX-RECEIPT-20261228-001。仓管确认 2 件，采购行可收 5 件。用合成数据和真实接手逻辑安排请求先后。自动匹配及指定采购单两条路径均复现。接手者处理中，原请求留下 1 张无完成回执的草稿。接手者已完成时，出现 2 张共占 4 件的草稿，只有 1 个成功回执。仅余 2 件时原请求还会误报没有可收数量。原结存与唯一流水均为 12，未发生实际收货。不据此认定现场有重复入库。
- **根因与修复** 采购下推单独提交在前，确认回执在后，且失败处理没有核实处理权。沿用采购下推服务，AI 在同一事务中保存明细、采购占用、操作日志和成功回执。处理权转移时撤销旧请求的业务变更，返回接手结果或等待提示。写回执异常回滚后允许原请求安全重试。标记失败时同时核对处理中状态和接手时间。手工下推保留原提交行为。
- **同类排查** 复核采购下推、确认入口、销售与普通出入库、采购申请、调拨、盘点、调整的取得、完成、失败和重试调用。普通 AI 建单已有原子提交保护，失败分支补齐处理权条件。平台调用同一服务。未新增任何权限、过账或数据库变更脚本。原单删除后旧入口显示其他单据的风险另列。
- **回归** gvpo103red 原程序 10 处失败，修正后 13 项专项用例通过，撤去修复相同 10 项失败，恢复后均通过。覆盖正常确认和重试、接手处理中及已完成、末批余量、成功回执写入故障、失败时并发接手和实际仓管确认。含相邻业务共 63 个文件，1104 项通过，11 项跳过。前序通过记录只复用其已核对的采购相关场景。五项静态门禁通过。隔离服务端确认 10 件并重复提交，仍仅一张草稿，采购行占 10 件，库存和唯一原流水均为 12。离线 Chrome 在桌面和手机宽度各实点两次，逐字段核对表单和返回单号。原版另有一项 AI 补货统计时点失败，在相邻复测时通过，不作为本修复成果。浏览器以离线方式重放确认和结果页，供应商全表和翻单接口不纳入本次点击。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 关联单据（2026-12-28）

### BUG-2026-12-27-093: 采购、工单、销售及委外页面内的关联地址会打开后来复用编号的单据

- **复现与影响** 采购入库 2 件删除后建立独立 3 件草稿，原采购单详情及选单的链接指到新单。另验证原单完成后再反提交删除。工单、销售、设备、委外发收和采购申请的同类入口也有反例。gvrelated93red 有 10 项失败。新入库仅预占 3 件，未发生重复实收。委外先后核对原方向、反向、删除和新单方向。
- **根因与修复** 在原办理结果外，历史区域另外生成了只带内部编号的地址。沿用统一单据读取服务，把类型、编号、单号和创建时点放入身份校验。过期、身份缺失或对象被替换时提示核对来源并返回不可缓存的 409。选单保留原定位字段，界面只用已校验的跳转地址。直接查单、权限、草稿占用、库存、反提交及单据状态不变。
- **同类排查** 从 .492 的 74 个文件复核 168 处地址生成，核对采购单及申请、销售及设备、工单、委外 6 个模板的 26 个位置及采购选单。检查整页和内嵌单据，明细旧链接和重新查询的合法链接分开核验。原回执见 081、083，AI 任务另查。普通查询列表、其他来源入口及第三方直接使用原定位字段的场景未据此判为通过。
- **回归** gvrelated93red 十项失败，修后 116 项通过，隔离撤去修复后相同十项重现，恢复后连同合成页面和两份回执脚本共 126 项通过，五项静态检查通过。初次相邻核对发现旧断言仅接受无标记地址。采购行追溯、完工转发货、委外两种子单的四例原路径、原筛选和数量继续核对，增加原单身份、正确地址可读及错误标记不可读的断言。撤回程序后四项均复现，再恢复后四项通过。按节点核对 118 个原测试文件以及一个新增文件，2293 项通过、12 项跳过。一项打印队列在隔离保护下前后同为 503。桌面和手机宽度用离线 Chrome 各核对九个入口、两种状态，共 36 次。旧地址提示人工核对，有效地址显示原单，没有向服务发送写请求。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 调拨回归（2026-12-28）

### BUG-2026-12-27-096: 冲回调拨的流水及其关联错误被恒真条件忽略

- **复现与影响** 在 T3 试验将第二次调拨分别改为同向、改写来源号、对调出入类型、取消数量，原测试在四次均未发现异常。原应用按两仓正确流转，未见现场错账证据。
- **根因与修复** 原流水比较以 or True 收尾。保留原净额约束并从合成库按实际顺序检查完整五行，核实 A 仓期初 10 件、发出 4 件、B 仓收 4 件以及反向冲回，四笔调拨必须引用同一单。
- **同类排查** 按失效断言检索测试、移动端验证和调拨用例，另一处手机告警单列。只改回归，不改调拨服务、单据或库存口径。
- **回归** 本批 21 个调拨、库位、来源、并发及手机文件在 gvtransfer96pre 共 224 项通过。增加两组各四项合成故障，gvfault96red 和 gvfault96undo 都有八项显示漏报。加固后 gvfault96fix 27 项通过，gvfault96post 恢复后 232 项和五项静态检查通过。八项是外部隔离对照，本项对应其中四项。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 移动告警回归（2026-12-28）

### BUG-2026-12-27-097: 重复接口和其他函数中的表达式均能绕过原告警检查

- **复现与影响** 在读取验证用源码时模拟重复定义，或把状态计算、档位过滤、数量缺口之一的正确表达式移到不相关函数。原告警用例对四种情况均未发现异常。
- **根因与修复** 原测试使用 or True 且在整份文件查找。改为核对载荷模块未重复定义，实际路由仅有一个告警函数，仅核对该函数内的状态、档位、缺口表达式。保留原字段和移动端映射断言。
- **同类排查** 检索测试和验证脚本的相同模式。调拨回归另案。未修改 Android 应用、接口或业务数据，此项不代表手持设备验收。
- **回归** 本批 21 个调拨、库位、来源、并发及手机文件在 gvtransfer96pre 共 224 项通过。增加两组各四项合成故障，gvfault96red 和 gvfault96undo 都有八项显示漏报。加固后 gvfault96fix 27 项通过，gvfault96post 恢复后 232 项和五项静态检查通过。八项是外部隔离对照，本项对应其中四项。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 调拨状态说明（2026-12-28）

### BUG-2026-12-27-098: 状态表把可反提交的调拨写成无反提交并含未使用的作废态

- **复现与影响** 业务说明将调拨列为含 cancelled 软终态且不可反提交。现行应用支持已完成调拨反提交，只有草稿可以删除。原文会让经办人和开发者误判纠错方式。
- **根因与修复** 对照调拨单模型、反提交、草稿删除和库存服务，修正状态表并列明双仓反向、原库位、原始精度和任一侧失败时的回滚要求。没有新增状态、业务步骤或修改库存规则。
- **同类排查** 核对业务决策表中的调拨、权限及三账入口。按双向调拨服务和现有测试核对实际行为，另用 096 锁定五条流水的数量、方向和来源。
- **回归** 原文和撤去修正的状态行均不满足实际入口，修正并恢复后通过。实际脚本核对三个交叉引用，检查转出转入仓、锁后状态、事务提交和回滚。在 21 个调拨、库位、并发及手机文件外加入 8 个原断言故障对照和 1 项文档对照，合计 233 项通过。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · AI 送货通知与识别任务（2026-12-28）

### BUG-2026-12-27-102: 旧确认和识别结果可能显示替代单据或重复建草稿

- **复现与影响** AI-R01-FIX-LINK-20261228-001。仓管将合成到货通知确认成 10 件采购入库草稿，删除后，新 7 件草稿复用内部编号。此前返回的确认、保存的回执、识别任务和同文入口会显示新单，原页面修改数量后还可能重建草稿。原库存 12 件未发生实收。只在隔离环境重现，没有判断历史实际误办。
- **根因与修复** 回执和任务未统一核对原单，部分操作只按内部编号找单。按任务、账号、回执、单据类型、内部编号、原单号及创建时点重建有效链接，读取时再核对。已办结果不能确定时提示人工核对，不自动改办。外部消息按原账号遍历回执，同文分批读取已完成任务，不再受前 100 条或 50 条限制。保留合法重试，不改变办理权限、采购占用和过账规则。
- **同类排查** 复核文字通知、自动匹配和指定采购来源、确认表单、识别任务查看、再次确认、重试、同文提示及草稿回执。核实采购入库、普通出库、销售出库、调拨、盘点、调整、采购申请七类展示入口。校验旧单号缺失、任务更新中断、跨账号回执、使用已保存的错误链接及同编号同单号替换。未改外部识别模型、历史数据或用户权限。
- **回归** 首组 53 项原失败中，43 项为 AI 结果和重试，7 项保留原单号、账号及路径核对并增加创建标记，另 3 项属于净消耗边界。两项联合撤去改动后，同样 59 个预期失败逐项重现。恢复后 184 项通过，五项静态检查通过。按节点对照 96 个原文件和 2 个新文件，1733 项通过，11 项跳过。Windows 受管环境下 PowerShell 输出与门禁子进程导入共 2 项失败，门禁夹具 3 项出错，改动前后逐项一致，均未计为通过。另在受管内存库独立检查 9 个模型、9 条路由、追踪字段和唯一约束。离线 Chrome 在两种宽度各重放两次相同确认，均返回同一张 10 件草稿，库存和原流水均为 12。两种宽度共核实 4 次任务跳转，正常打开原单，已删除或被替换时不展示新单。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · AI 净消耗和补货查询（2026-12-28）

### BUG-2026-12-27-104: 消耗查询可能漏掉刚出库的一笔，分期统计还可能重复计算边界日

- **复现与影响** AI-C12-FIX-CUTOFF-20261228-001。用合成流水的实际创建时间固定查询时钟。甲仓已出 2 件，结存正确为 106 件，即时净消耗却显示 0 件。若计算上期时已过去 1 微秒，恰好在 7 天前出库的同一笔 2 套会同时算入两期。近 14 天明明只有 2 套，趋势答复却前后各有 2 套。库存健康的两列 90 天数量也会分别显示 2 和 0。影响本次读取和补货参考，没有修改过账数量。
- **根因与修复** 原程序排除了结束时刻，且多次取当前时间作为同一报告的分界。现由趋势、补货或库存健康报告在取数前各自选定一个统计时刻，沿只读依赖传递。当前区间纳入同刻已提交的流水，上期仍排除本期起点。报表生成时间与查询时点一致。
- **同类排查** 从净消耗聚合反查即时补货、按仓和全仓查询，测试边界前后一微秒、7 天和 14 天、反向流水及旧仓库字段。对照期初、结存与流水合计。同验文本趋势、单仓及全仓报告和 90 天统计，原补货精度与 505 项汇总断言保留。不改入出库服务、权限或历史数据。
- **回归** 同刻统计和新旧仓字段共 3 例，时间跨越分界时趋势及补货 3 例、健康报告 2 例、全仓时间参数 1 例。修复前共 9 个不同失败，修复后这 9 例均通过。两项联合撤去改动后，同样 59 个预期失败逐项重现。恢复后 184 项通过，五项静态检查通过。按节点对照 96 个原文件和 2 个新文件，1733 项通过，11 项跳过。Windows 受管环境下 PowerShell 输出与门禁子进程导入共 2 项失败，门禁夹具 3 项出错，改动前后逐项一致，均未计为通过。另在受管内存库独立检查 9 个模型、9 条路由、追踪字段和唯一约束。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 管理员运维巡检（2026-12-28）

### BUG-2026-12-27-092: 已有磁盘空间不足和备份异常记录，管理员在站内看不到提醒

- **复现与影响** 隔离内存库模拟最近一次巡检。可用量在 512 MiB 下方 1 字节，已有异常记录。管理员打开首页与打印告警页面时都没有相应提示。模拟备份失败、过期、恢复和自定义门槛同样检查。不探测真实备份。
- **根因与修复** 巡检已有每日状态，站内铃铛和列表原先只展示三类打印通知。沿用已有记录及管理员入口，按最近巡检日期和编号读取并展示时间与异常，空间不足时说明当次门槛。下次巡检正常后收起提醒。同日更新同一行，不新增推送、权限或后台任务。
- **同类排查** 检查定时巡检、通知模型、首页铃铛、打印列表和嵌入页、标记单条及全部已读、打印健康检查、移动浏览器及手机专用入口。打印数和已读范围仍只计三类打印告警。巡检内容仅管理员可见。仓库、生产、销售、财务不显示。手机专用外壳保留原布局。库存、业务单据和备份策略不变。
- **回归** 新增 8 项。修复前 4 项失败，4 个非管理员角色保持不可见。修复后 8 项通过，隔离撤去改动后同样 4 项失败，恢复后再次通过。25 个测试文件中 323 项通过，7 项跳过。28 项打印相关检查在 Windows 隔离环境前后同样未通过，含设备队列保护，不算作通过。离线 Chrome 在电脑及手机选择“打开电脑版”入口各核实异常、打印已读后异常仍在、下次正常恢复。未联网和实打。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

### BUG-2026-12-28-002: 跨越查件关闭商品价格后看不到运费、跨年同步未保存完整区间、寄件查件互相替换

- **复现与影响** 2026.12.494 至 495，销售、仓管和管理员的查件引用商品价格开关。跨越历史列表只在当前页面展示，企业同步仅接受七天，默认最近七天没有寄件时会显示零票。寄件、查件和发货信息共用一个桌面单据标签，跨页面跳转丢失查询或未提交输入。
- **查件与权限** 在 sales_shipment、kye_history、kye_api 和查件模板中区分查件及发货登记。三类经办角色可见跨越参考运费、运单总额和已核对的账单实收，缺失、零元、退回及查询失败分开处理。按企业隔离，财务不能查件，商品金额及独立账单明细仍按原开关。未绑定送货单不写发货信息，不自动确认费用、纸质签回或改变库存。
- **企业运单与同步** 在 kye_enterprise 和企业同步页复用现有企业加运单号去重，写入 kye_waybill.tracking，自动任务用 kye_sync_status.history_from 和 history_through 记录连续覆盖。每 30 分钟刷新近七天并向前补到年初。手工区间按最多七天逆序执行，失败保留已完成段，同一浏览器会话可续。查件默认展示本地保存结果。账单按报单日期，仅同段同票且签收证据一致时合并，跨段或未出账需核对单票。
- **同类入口** app.js、document-workspace.js、kye-booking 和 kye-track 分开处理桌面寄件、查件、企业运单和发货信息，含关联寄件、结果跳转、返回、刷新恢复及满页签保护。普通单据仍原页切换，窄屏沿用单页。检查网页、移动端、脚本、接口、打印、导出、AI 及报表，未把查件权限扩展到其他价格消费点。
- **回归** 494 版跨越与发货基线 199 项通过，495 版相邻标签基线 29 项通过。隔离撤回修复保留用例，8 项按预期失败。隔离环境跨越、发货、工作区、页面资源与数据库升级共 249 项通过，WMS 规则零违规，架构 10 项通过。Chrome 离线合成回放四个页面共存、切回保留查询与货名、两页历史、自动刷新和 2021-01-01 至 2026-12-28 连续 313 段。未连接跨越或生产库。
- **生效确认** 待确认。目标提交 CI 另核，未部署。需经授权升级上述三个可空字段，生产需重启 WMS 服务生效。现场须核对自动同步开关、企业授权范围、历史票数和运费。

## 已修复并纳入回归 · 两人操作及并发回归（2026-12-28）

### BUG-2026-12-27-094: 五项并发用例只接受旧实验目录，在受管环境里跳过关键业务断言

- **复现与影响** 测试入口先检查应用是否使用内存库。两项会话并发和三项仓库名称冲突场景遇到受管环境的内存库便跳过。原有脚本也依赖历史路径，无法证明两个独立连接的真实操作结果。
- **根因与修复** 复用原有并发夹具的私有文件创建和归还逻辑，在受管身份目录内独占新建合成文件，核对归属和路径，切换前断言应用指向内存。各自创建独立虚构数据。测试完成后释放连接并还原原有引擎。仓库编辑使用页面当前版本号，核对真实的跨仓重名提示、胜方和未成功一方原值。
- **同类排查** 复核新增与新增、新增与修改、修改与修改三种仓库并发，及两种合成密码变更与登录交错场景。两连接、唯一归属、未增加库存流水、旧登录无有效令牌的断言继续保留。原生请求测试仍有自己的账号、仓库和打印隔离。本次仅修改测试，不变更业务账号、授权或数据库。
- **回归** 受管执行中，本次单独核验的 5 项原先都跳过。恢复独立合成文件后均完成并通过，撤去改动后相同 5 项再次全部跳过，专门要求逐项执行的检查拒绝通过。恢复改动后 24 个测试文件共 261 项通过、1 项跳过，5 项静态检查通过。其他用例结果逐项对照。共同基线新增一条业务记录时也核对了索引与状态登记，隔离合并相邻测试共 109 项通过。新增验证不接触任何现有业务库、账号或在线服务。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · AI 任务追溯和回归记录（2026-12-28）

### BUG-2026-12-27-099: 历史子任务同号，部分已完成记录缺少可查提交或误列为可直接复验

- **复现与影响** AI-SEC-F01 对应的 7 月 16 日和 7 月 23 日两项工作被混用。按编号查询得到初始化记录，任务表却把同号用于部署。离线队列条目引用的脚本未在其所列五个提交中找到。另有历史行分栏错位、提交占位和后续修复缺少完成记录。
- **根因与修复** 保留原始提交不变。保留 7 月 16 日的查询编号，为 7 月 23 日记录增加独立追溯号。按已核实的历史提交补齐可定位信息，标明离线队列的原脚本缺失、原运行结果未复验。恢复月份表七个字段和索引。AI 代码只补已验收任务的对应标记，不改变识别、权限、账号或库存。
- **同类排查** 对照开发总表、分月完成表、索引、代码标记、逐项查询和已通过 CI 的九个子修复。逐条核对现存编号及核实过的提交。核对 7、9、11、12 月缺口，检查各月七列及编号唯一。原业务核验和本次文字补记分开。没有运行旧安装脚本，也没有声称历史真机和外部识别已通过。
- **回归** 先验原模块与相邻测试。新增五项台账回归原先都失败，修复后通过，撤回改动再次出现同五项失败。恢复后连同相邻测试共 228 项通过。还核对了索引重建、全月条目列数及九个子修复的关联。受管目录不接受根目录的台账主表覆盖，提交前以候选主表和隔离月表、源文件严格预核，提交后须再用项目原命令复核。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 单据栏目的查看和修改（2026-12-28）

### BUG-2026-12-27-082: 采购入库及领料从查看切到修改后列序或宽度恢复默认

- **复现与影响** 用仓库账号在采购入库单、领料单拖动列并改变物料编码列宽。切至编辑时列序回到原位，领料单编码宽度也丢失。用 1366 × 768 和 1920 × 1080 两个尺寸各核查七列。修改前未观察到表头与业务值错列。
- **根因与修复** 查看、修改的设置键各自独立，表格把切换后剩余的宽度再分配。沿用已有账号与角色隔离，按业务类型共用手动列序和列宽，无新设置时读取旧值。只在手动定宽后启用对应宽度。继续用原来的缺列合并逻辑，保留本次不可见的列及旧设置。
- **同类排查** 核对采购与其他入库、领料与销售出库、不同账号和角色、无价格权限、恢复默认和历史设置。更改的是浏览器显示，未改来源行、数量、库存、用户权限和打印数据。打印媒体不套用新的宽度样式。
- **回归** 两个共享设置场景修改前与撤销修复后均失败，恢复后通过。查看、设置、修改、取消、下一张、上一张、重载逐一核对编码、品牌、名称、规格、单位、数量和库存，物料实际值、列序、横坐标和列宽核对通过。查看与编辑的输入控件不同，未要求整页纵向坐标不变。
- **样式复验（2026-12-28）** 合并后原有的全站样式上限检查报 362，超过 360。去掉两处新增的强制覆盖，在矮屏编辑表单对齐查看页左右留白，并按内容限制已保存宽度的表格。候选样式原位核对两个尺寸、两个入口、七列，20 组切换和翻单保持列序与横向位置。按原检查计算 360，撤去本次更正回到 362，恢复后为 360。测试阈值、原断言和打印样式不变。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 手机卡片菜单（2026-12-28）

### BUG-2026-12-27-101: 手机列表单独复制“更多”开关导致点击报错

- **复现与影响** 物料清单列表的菜单项已有各自按钮，手机卡片仍把没有配套菜单的“更多”也复制出来。三个尺寸点击都出现空菜单错误，没有展开，也没有发业务请求。
- **根因与修复** 在原卡片构建入口仅略过紧跟可操作菜单、菜单项已分别复制的开关。若没有可展开的配套菜单则保留原控件，原表格、权限和现有业务事件不变。
- **同类排查** 从业务表格、单据明细与编辑表格反查重复构造入口，检查独立控件、表格选择、图片、按钮、链接、弹窗、移动和桌面。已核实问题在共享的行操作转换中。
- **回归** 新增运行场景原来失败，撤去改动再次失败，恢复后通过。离线浏览器实点菜单中的生成领料草稿、重算成本和删除，分别收到正确的确认提示，全部取消，无办理请求。桌面原有菜单保留。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 手机卡片动作（2026-12-28）

### BUG-2026-12-27-100: 点击生成领料草稿的最后一个字会触发相邻的重算成本提示

- **复现与影响** 物料清单列表在 320、375、390、414 像素宽时，生成领料草稿末字越出按钮。离线实点最后一个字会出现重算成本确认。480 和 600 像素宽的对照正确。各次均取消，没有实际重算。
- **根因与修复** 行操作固定四列，按钮不换行导致文字显示在相邻区域。沿用共享卡片的操作栏，按可用宽度分配列数，长文字可换行，控件最小高度为 44 像素。没有改写具体菜单的业务点击逻辑。
- **同类排查** 查共享卡片构建、移动表格、单据网格、打印菜单、物料清单和库存单按钮。仅改手机卡片操作区样式。保留原业务入口、权限与单据动作。
- **回归** 新增样式检查原来失败，撤销后再次失败。候选在 6 个宽度核查 36 个按钮，每个可见字符均在对应控件内，实点末字只触发一次自己的确认。候选样式用离线浏览器校验摘要，提交后以原样式文件复核。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。

## 已修复并纳入回归 · 手机扫码清单（2026-12-28）

### BUG-2026-12-27-085: 连续扫码同一物料分成多行且看不到合计

- **复现与影响** 在入库和领料先加 4 件，中间加其他物料 2 件，再加入原码 3 件。原页面没有提示原物料已累计 7 件，易在录入时多扫或少扫。
- **根因与修复** 保留每一行及其用途，只在同码最后一行提示行数和合计。按百分之一的整数求和，仅用于显示。超过两位、单位不一致或超出安全范围提示核对。删除后重新计算，办理仍提交原始明细。
- **同类排查** 反查入库、领料、批量草稿和确认、同一请求重试、不同仓库、库位、设备、查询和盘点。未改变接口内容或库存写入。库位和仓库限制、请求号与失败保留规则不变。
- **回归** 两个方向的原测试加入实际合计断言，修改前和隔离撤去修复后均失败，恢复后通过。三种手机宽度各按两个方向录入并模拟断线重试，草稿不动库存。确认后 20、8 分别变为 27、10 或 13、6，另一仓为 11。再次确认不重复入账。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 手机扫码查询（2026-12-28）

### BUG-2026-12-27-086: 带出物料后需滚动才能重新查询或更换仓库

- **复现与影响** 查询页在表单前插入匹配结果和物料卡片，首次查到物料后查询按钮被下推。修复前触摸抽查出现按钮部分或全部不可达。
- **根因与修复** 将匹配列表及物料卡片作为同一个模板片段，只在查询模式下放在仓库与查询按钮之后。原输入标识和事件保持不变。其他操作沿用原顺序。
- **同类排查** 检查查询、入库、出库和盘点四种扫码模式及相邻的连续扫码和单据确认。未修改仓库默认值、物料识别、库存或授权。原仓无效时不猜仓库。
- **回归** 查询顺序断言原来失败，撤去修复后再次失败，恢复后通过。七个尺寸逐一点击原地重查，改仓后库存由 20 变为 11，未发办理请求。另查未知码后换码，原数据不会沿用。
- **生效确认** 待确认。已做本地隔离验收，目标提交 CI 和现场验收单列，未部署。生产需重启 WMS 服务生效。

### BUG-2026-12-28-003: 按品名问今日发料量误列近似物料，助手操作说明沿用旧审核流程

- **复现与影响** 2026.12.498（b503dc8c6），AI-C01-FIX-LATENCY-20261228-001。隔离管理员询问“铜排今天发了多少”。领料查询在读取明细前就按包含关系返回同名多规格和铜排机感应传感器，要求指定一个编码。模型若选物料查询还会返回库存。账实差异的指引误称作废重做、审核后提交。
- **入口及根因** /api/ai/warehouse_assistant 和 /api/ai/chat/stream 共用 read_queries。发了未限定为领料，多编码被当作歧义。两条咨询提示各自维护，未引入适用规程。独立问候可能仅返回固定文本，部分简单咨询额外等待一次模型分类。非分块流读取可能等满 512 字节，已备好的回复每 3 字切成一个事件。
- **修复与权限** 先由模型理解业务原话。read_scope、read_queries 复用 OutOrder.requisition_filter、原权限及仓库范围，按单据日期与 completed 状态查明细。精确品名允许多规格，明确编码或规格时收窄范围，同单位合计，明细截断不影响总数。没有精确匹配时提示核对，不以近似物料替代。单据、库存、金额权限和人工确认流程不变。discrepancy_answers、knowledge、schema_meta、model_status 统一整单保存、盘点差异和草稿说明。
- **响应与同类核查** question 和 assistant_api 仅将 Astra 独立问候、身份和窄范围咨询直接送给文本模型。text_models、streaming 共享规则，按权限补充最多两条内置规程。safe_http 仅对官方聊天地址在线程内复用连接池，请求头和 Cookie 隔离。流式按首行交付，现成回复每 128 字一段，idempotency 记录分类、首字和总耗时。核查 intent_dispatch、native_api、daily_movements、网页与移动聊天入口。原生领料意图复用同一明细函数，其他报表、打印、导入导出和库存写入不消费该物料候选回复。未在原生设备验收。
- **回归** scripts/run_windows_isolated.py 隔离合成数据。原版复现，首轮 111 项通过，保留测试回退至 b503dc8c6 再次复现错误候选、旧审核说明和流式阻塞。tests/test_ai_issue_by_name.py 覆盖多仓、历史空仓、混合单位、分页、类型、状态、日期、规格、近似名和越权。tests/test_ai_response_latency.py 使用模拟接口核对请求次数、会话隔离、首字、协议和规程。基线 1408 项通过，系统设置的 11 项内存分配错误分组复测消失。最终 ai-speed-1228-group1、group2 分别 468、991 项通过，另 67 个子测试通过，未跳过。静态规则 0 违规。
- **CI 追加回归** 首次全量 CI 的物料判重检查与历史台账分布检查失败。领料查询改用流水已有的 _materials_sharing_name，按本次编号在 POST_SPLIT_BUGS 独立登记预期状态，保留两项检查原断言。复验入口 tests/test_material_dedupe_name_spec_brand.py、tests/test_f4_4_ledger_split.py。
- **生效确认** 待确认。未部署，生产需重启 WMS 服务生效。现场需复查实际模型耗时和当日授权领料明细。

### BUG-2026-12-29-001: 货拉拉别名同号重复登记运费，历史重号及切换企业时关联失真

- **复现与影响** 2026.12.502，先手工登记「货拉拉企业版」两张送货单 913.47 元，再由「货拉拉」关联同号，形成两笔共 1826.94 元。销售与仓管独立连接提交也可同时成功。
- **根因与修复** 发货唯一约束比较原始承运商与单号，列表直接按名称匹配。shipment_identity、hll_link、sales_shipment 在写事务锁内核对两个明确别名、首尾空白、完整单号并排除自身。sales_shipment.hll_scope 仅新登记记录企业，历史空值不推定。企业列表按单号聚合后关联，历史重复保留记录并提示待核对，不改账。
- **同类排查** 企业列表、发货信息与单笔选单共用判重。跨越三种既有名称的首尾空白同根因，在发货及 kye_booking 共用规范化查询。其他物流公司同号允许。销售出库、回单、库存、报表、打印、移动及 AI 未发现独立货拉拉发货写口。
- **回归** tests/test_hll_link_guard.py 覆盖手工、两人并发、历史重号、企业切换、跨越及异名同号。tests/test_hll_reconciliation.py 覆盖升级、中断、重复执行和库存销售不变。隔离回退至 b14aaea03 复现，恢复后同号只留一笔，另一请求 409。
- **生效确认** 待确认。未部署，须经授权停机升级可空字段，生产需重启 WMS 服务生效。历史重号仅人工核对。

### BUG-2026-12-29-002: 货拉拉预览缺少字段差异，缺列丢失历史信息且只能整批接受变化

- **复现与影响** 2026.12.502，改地址和电话时仅报收货人信息，缺少优惠或支付列时可丢失原文。新旧文件混合确认可能回退已完成状态。关价后状态更新受阻。
- **根因与修复** hll_import、hll_enterprise、hll_history 和企业运单控制器改为按已提供的列合并比较，区分缺列、空、零和负值。新增、无变化、跳过、保留和采用分别处理。高风险及历史争议不纳入页面普通批选。关价仅更新非价格字段，结算差异留待核对。记录按权限查看脱敏前后值。
- **同类排查** 工作台和手工 XLSX 共用解析与事务。多点原文可查，不猜终点。异常同号按组保留。历史分批按单号翻页，修正首次展开模板参数转换。同步不回写实际登记、签收或库存。开价旧接口仅显式确认时兼容批量接受。
- **回归** tests/test_hll_import_review.py、test_hll_reconciliation.py 覆盖联系方式、选中行、缺列、退款、关价、多点、历史争议、105 单分三页及凭据拦截。在 .502 隔离回退复现不完整差异，恢复后原值和文件值可逐单核对。
- **生效确认** 待确认。生产需重启 WMS 服务生效。未部署，官方多点结构及真实文件仍须现场核验。

### BUG-2026-12-29-003: 已取消或不可关联的货拉拉订单仍能从普通发货入口新增关联

- **复现与影响** 2026.12.502，绕开企业运单页面，直接手输已知取消单号仍能保存，编辑更号亦有相同风险。
- **根因与修复** 原状态校验依赖企业选单参数。sales_shipment 与 hll_link 在锁内按实际承运商、企业及单号核对已同步状态。仅运输中、待确认回单、已完成允许新关联。保留未同步合法手工单，已登记后取消仅提示，禁止追加新送货单，允许维护原回单。
- **同类排查** 普通新增、复制请求、补号、更正、换单、换承运商、单笔选单及企业关联均在服务端复核。签收、签回、附件、销售和库存不跟随平台取消自动处理。
- **回归** tests/test_hll_link_guard.py 验证两种名称和四类非活跃状态、换号、同号维护、照片字节及原始单据。回退 .502 手工单可保存，恢复后 409，旧凭证不变。
- **生效确认** 待确认。生产需重启 WMS 服务生效。未部署，不处理历史账务。

### BUG-2026-12-29-004: 选单后平台资料改变仍可用旧页面保存发货

- **复现与影响** 2026.12.502，销售选单时实付 199.22 元，仓管同步 33 元和新联系方式，旧页仍能写入旧资料。
- **根因与修复** 发货单原版本未覆盖来源快照。hll_link 对账号、企业、价格状态、订单和业务内容生成摘要，销售发货保存与导入确认均在写事务内重读。不因同内容重导失效，允许有权限人员另填实际运费。失效后核对新资料并保留人工填写项。
- **同类排查** 企业选单、工作台单笔及其本地草稿、预览后确认、账号切换和价格开关均复核。草稿仅追加单号及版本标记，换号不复用原标记。已有发货版本和幂等键保留。
- **回归** tests/test_hll_link_guard.py、test_hll_reconciliation.py 覆盖独立账号、连接、费用、地址、电话、取消、抢先登记、草稿恢复、重复同步和锁内关价。回退 .502 旧页可保存，恢复后冲突 409 无残留。
- **生效确认** 待确认。生产需重启 WMS 服务生效。未部署，真实 WebView2 选单待验。

### BUG-2026-12-29-005: 货拉拉工作台导出中断缺乏回执，分页及文件回传前核对不足

- **复现与影响** 2026.12.502，上传前取消、登录失效、查询和下载失败无法在同步历史查因，导出已提交时可能误判可重试。旧协议未核对完整分页及回传时账号权限。
- **根因与修复** hll-export.js、HllSync.cs 和 ShipmentBrowser.cs 复核总数、末页、企业、授权和本次任务。回传文件前再次核对 WMS 会话。新增受权限、CSRF 和输入模型保护的事件入口，采用固定原因码。未知结果提示核对，禁止自动重提。旧客户端可手工导入，打包提供可选工作台。
- **同类排查** 批量文件与单笔选单分别核对，跨越仍用原专窗。旧工作台没有回传前复查，操作期间关价仍可返回费用，新页面只请求其非价格信息，保留合法选单和手填运费。上传后解析、冲突、锁及网络中断分别处理。断网仅暂存本标签页最后一条失败通知，不保存密码、令牌或下载网址，不承诺强退必达。
- **回归** tests/test_hll_workbench.py、test_hll_reconciliation.py、test_hll_enterprise.py 覆盖离线分页、归属、登录终态、取消、超时、重复点击、传输复查及权限。原实现缺事件入口，回退可再次复现。宿主仅做编译及契约验证，未接入真实平台。
- **生效确认** 待确认。生产需重启 WMS 服务生效。未部署，须配套更新工作台，现场登录、导出、断网恢复及平台限制待实测。

### BUG-2026-12-29-006: 货拉拉登录跳转时旧页面中止导致工作台误报断网

- **复现与影响** 2026.12.503 x64 实机两次在本人验证前返回 network。用相同 WebView2 组件匿名复核，订单页导航 2 后启动官网导航 3，随后 2 返回 ConnectionAborted 和 HTTP 200。旧实现按最后到达的回调覆盖网络状态，下一轮检查便会提前关闭登录窗口。
- **根因与修复** ShipmentBrowser.cs 内的 PortalNavigation 只接收当前获准页面的完成通知。HllSync.cs 在当前导航成功后才读取页面，异步识别和下载确认前复查导航编号与网址。当前真实加载失败仍提示网络异常，已尝试导出的任务不自动重提。
- **同类排查** 批量登录与同步、货拉拉单笔选单共两个 WebView2 导航完成处理点。单笔选单同步修正旧页面误启用按钮、异步读取后复用旧资料的路径。WMS 页及子框架只在导航时撤销回传，跨越使用独立 Edge，不消费这两个完成通知。前端、移动端、AI、报表及导入导出均无该宿主事件处理。未改变业务库、权限、库存、运输登记和价格规则。
- **回归** tests/test_hll_workbench.py::test_hll_workbench_navigation_ownership 在原宿主失败。Windows 本机编译后执行 11 项状态检查，覆盖过期失败和成功回调、当前失败、取消、重载与新导航恢复。取消后无后续导航的界面恢复、实际断网和点击下载后换页的文件归属仍须实测。
- **生效确认** 待确认。仅本地修订，须更新 Windows 工作台后才生效。没有替换现场客户端。

### BUG-2026-12-29-007: 货拉拉核验后误认为退出，查询和创建导出未分开

- **复现与影响** a24ad24d0 的实机记录中登录三次成功，核验完成关闭的是官网子窗口，主窗口仍在，但登录按钮没有提示下一步。原版合成两页列表复现查询后未经确认即点击一次导出。该测试不代表官网已经或没有生成任务。导出记录自身分页还会干扰订单页码判断。
- **根因与修复** hll_enterprise.html、hll-enterprise.js 登录前提示自动返回，成功显示企业已核对、重新核验和同步指引。hll_enterprise.py 将登录网络故障、工作台异常、查询取消分别记录。HllSync.cs、ShipmentBrowser.cs 区分导航、登录失效和浏览器异常，原窗口或任务页变化时阻断回传。hll-export.js 先逐页查询并展示已有记录，明确确认后再复查完整单号和历史，最多尝试创建一次。新建、确认归属后下载、回传分别核验，未知结果不重试。
- **同类排查** 批量链路从页面、WebView2 消息到导入及历史记录。主窗口、子窗口和两个 WMS 消息来源均复查。共用回复检查的单笔选单沿用原请求号，跨越为独立 Edge。普通浏览器、旧工作台保留手动导入。移动、AI、报表、打印和通用脚本未找到其他自动调用导出脚本的入口。未改变库存、发货登记、价格权限或数据库结构。
- **回归** tests/test_hll_workbench.py、test_hll_enterprise.py、test_hll_reconciliation.py 覆盖窗口状态、重复操作、只查询、分页和历史变化、换页、分步核权、错误回执与文件回传。使用隔离合成数据。真实平台端到端及 Windows 崩溃恢复待验证。
- **生效确认** 待确认。生产需重启 WMS 服务生效。须配套更新发货工作台。未部署，未替换现场客户端。

### BUG-2026-12-29-008: 销售菜单直达新增发货页时找不到货拉拉企业运单

- **复现与影响** 使用人截图为「新增 · 发货信息」。现场 .502 模板与 a24ad24d0 均仅在发货列表提供企业运单入口。从销售、仓管和管理员菜单打开的 /sales/shipments/new 只能看到货拉拉单笔选单，无法直接进入企业运单页。
- **根因与修复** base.html 和 app.js 按角色将发货信息菜单指向新增单，单据工具栏无来源时隐藏返回。依使用人要求将两个菜单分别改名「跨越寄件」「跨越查件」，原路由及寄查件功能保留。在销售管理「跨越查件」下方增加「货拉拉企业运单」，同步兼容菜单，使用与查件相同的角色范围。在 sales_shipment_form.html 的运输信息中复用 hll_enterprise 和 data-wms-leave 未保存保护。打开入口不提交单据、不登录平台、不发起同步。
- **同类排查** 销售、仓管和管理员新增、编辑及下推共用本表单。原列表和财务只读入口保留。货拉拉选单继续处理单笔，跨越选单、历史运单和寄件逻辑未变。没有增加第三方接口、数据表或权限。
- **回归** tests/test_hll_reconciliation.py::test_hll_open_from_shipment_menu 按三个角色读取菜单实际目标，在旧模板均因没有入口而失败。test_hll_sales_menu_after_tracking 检查主菜单与兼容菜单顺序、单独入口、角色边界。覆盖单笔按钮、企业运单链接、发货列表和财务只读。
- **生效确认** 待确认。生产需重启 WMS 服务生效。仅修改本地版本，未部署。

### BUG-2026-12-29-009: 台账、列表和联查打开不同单据会替换已打开单据

- **复现与影响** 旧版 .502 隔离 Edge 回放 80 个场景。46 个桌面入口复用唯一单据框架，32 个列表或选单在原框架换页，2 个窄屏或手机网页保留浏览器页面。a24ad24d0 以仓管合成数据从库存台账点入库 A，回原报表点领料 B，A 被 B 替换。应保留台账、A、B 三个页面，再点 A 回到原单。
- **根因与规则变更** BUG-2026-12-26-002 把跨业务打开和原位翻单归入同一工作区。父壳复用首个框架，恢复时只选一张单，列表及关联链接也会调用原位切换。2026-12-29 按使用人要求取消这一限制。每类单据继续共用统一表单及原有校验。
- **台账、报表、审批、待办、AI 和导入结果** app.js 与 document-return.js 按模块和真实主键复用原单，核验下推回执，绑定实际来源框架。外部多单 36 项、单结果 5 项、助手与工程 2 项、AI 分区 3 项均通过。审批只提供采购申请，按同单可达的入口分组验证。
- **列表、选单与上下游** document-workspace.js 区分外部打开和原位切换，兼容历史地址和编辑状态。工程用料按合同、工单及版本区分。document-browse.js 保护新增、翻单、查找、已有目标及筛选范围。沿用 document-sheet.js 原有响应校验、表单绑定、监听销毁和保存保护。25 类标准列表、7 项单内选单及关联、追加 12 项工单、销售、采购、盘点调整、MRP 和委外联查通过。
- **排除与边界** 物流专用工作台、打印、导出、Ctrl+点击保留各自入口，手机网页和窄屏 2 项对照通过。核对 966 项注册清单，原 80 项对应 53 条来源 GET 规则。未改服务端单据、库存、金额、状态、权限或移动端原生逻辑。浏览器用隔离合成响应，不能推断现场数据、外部承运商、实体打印、Android 或 Windows 客户端实机结果。
- **回归** tests/test_tabs_report_state_runtime.py::test_restore_all_supported_tabs 在旧实现及隔离回退后各失败 4 项，恢复后通过。修前 24 个模块及相邻测试文件 679 项通过。修后修订版 Edge 80 项、追加 12 项、跨源 4 组及连续操作 22 项通过，含台账三入三出、六类并存、编辑取消刷新、首末翻单、慢响应、503、15 页上限及批量关闭。
- **相邻复验** 1,154 项合并运行中 1,110 项通过，出现内存分配异常及后续 28 项失败、16 项错误。涉及的 9 个完整文件按原断言独立重跑，修前、修后各 202/202，通过记录覆盖全部 1,154 项。另验同一入库单从报表、采购单、入库列表和全局助手四次打开及返回。三轮打开 15 页再关闭，回收后监听器数稳定。
- **生效确认** 待确认。仅开发库和隔离验证，待核对提交 CI。生产需更新静态资源与版本并重启 WMS 服务生效，未部署。

### BUG-2026-12-29-010: 企业运单多点地址查询漏单、待核对筛选遗漏多点运单

- **复现与影响** cb7dbb660 的 WMS CI 52509700120 在快速检查和全量第 5、7 分片复现两项失败。按第二个收货点或路线查不到合成单，销售待核对集合缺单。同树 Windows 已过原两例。仅影响 WMS 企业运单列表查询和统计，不能据此推断官网任务状态。
- **根因与修复** app/routes/hll_enterprise.py 的 _filters 和 _list_data 通过中文 JSON 路径取收货人信息、起始路线、点位数。SQLite 对中文键原文和 Unicode 转义表示的路径匹配存在版本差异。SQLite 改为 json_each 解码键后逐单取值，将子查询关联到本单，避免扩行影响金额、汇总和分页。非 SQLite 沿用原取值，不改变存储、企业权限和价格口径。
- **同类排查** 检查 ORM JSON 下标、json_extract、导入、选单、发货、跨越、移动、AI 及报表。上述三处中文键合并处理。其他 SQL 取键为 ASCII。导入和模板按解码后的字典访问，未检出同根因问题。不改其他平台，不重写历史记录。
- **回归** tests/test_hll_reconciliation.py 的 test_hll_chinese_keys_in_stored_json 同时验证两种表示、无关字段排除、待核对和不依赖中文 JSON 路径。保留 test_hll_review_filters 和 tests/test_hll_import_review.py 的 test_hll_multi_stop_preserves_text_without_guessing。按受管快照和目标提交 CI 核验。
- **生效确认** 待确认。仅目标提交通过 CI、生产切换并核实现场版本后生效。真实平台查询须单独联调。

### BUG-2026-12-29-011: 同一合同多工单用料总表标签同名，工单领料联查漏传工单

- **复现** 隔离管理员在同一合同下分别打开两张工单及两份用料总表。34 次核对确认页面、明细和刷新均独立，但标签只显示合同号。领料单打开原版本也只带合同与版本，存在多张工单时会回到选择页。使用两张工单、两种物料和不同数量验证，未修改历史数据。
- **总表、工作台、版本及工单选择** project_bom.html 和 project_bom_workbench.html 用当前工单号区分标签，总表注明实际选中版本。当前版按钮与工单入口复用同一地址，旧版仍按版本查看。工单、销售和合同链接分别保留明确工单与只知合同的选单语义。单工单和无工单继续由原服务判定。
- **工单领料** document_table_form.html 中的原版、最新版链接分别携带对应工单，原版保留真实版本主键。生产、仓库权限、保存及库存规则不变。
- **关联回归** 前次合并提交 17429d434 的 WMS CI 52513665991 中 test_tab_recovery_scoped_to_operator 检查隐藏入口的明确排除条件时失败。app.js 改用正向的同源恢复判断，保留首次进入时排除工程进度页及刷新当前窗口时恢复的原有行为。未改既有断言，增加跨账号拒绝和本窗口刷新验证。
- **回归** 工程及相邻 13 个文件基线 295 项通过。tests/test_engineering_chain_20261213.py 的三项新增用例和原静态门禁均复现，修复后相关 23 项通过。隔离 Edge 核对同一合同的选择页、两张工单、两份总表、两个工作台和历史版本。7 标签 58 步、8 标签 66 步通过，含当前版复用、旧版分开、标题、物料、数量和刷新。联查及标签主批次见同日第 009 项。
- **生效确认** 待确认。生产需重启 WMS 服务生效。本批未部署或重启。

### BUG-2026-12-28-102: 员工列表与选人搜索返回受限电话

- **复现与影响** F31、D09-14。051 的详情和工作簿已拒绝非管理员。5c2b82c8e 的七个非管理员角色仍能在员工列表和选人接口读取电话及按电话检索。仅用合成标记复验。
- **根因与修复** 员工列表、搜索在校验登录后使用同一套完整字段。aaa800b55 依据现有管理员权限限定电话搜索、排序和显示。姓名、编码、部门和领料人选择保留。生产需重启 WMS 服务生效。
- **同类排查** employee.py 的详情和导出沿用管理员限制，employee.html 隐藏电话列，out-order-recipient.js 接收空电话并保留候选，options_api.py 的员工映射不含电话。request_hooks、template_context 的库存调整、委外收发双入口不改权限。未确认账号限仓集合，翻单筛选不作其证据。
- **回归** test_audit95_batch1_permissions.py 八角色两档开关核对拒绝正文与工作簿。模块原 176 通过。新增四例修前 2 失败，修后含相邻 180 通过。独立副本 be8f06081 仅回退路由和模板后同两例失败，83886fafd 恢复四例通过，树一致。
- **生效确认** 仅 Cloud 合成验证，目标 CI 与生产待确认，未部署。

### BUG-2026-12-28-103: SQLite 首次进入取锁服务时可能撤销外层已刷新的写入

- **复现与影响** F32、D12-17。da542295a 的常规两行转工单已通过。未标记的同连接上层事务执行 BEGIN IMMEDIATE 和 flush 后首次进入写锁服务，外层批次号丢失。取锁查询异常只返回失败，缺少追踪依据。
- **根因与修复** 4fdda9679 在 sqlite_tx_guard 中先看驱动事务，再决定是否加写锁。新加锁后仅对无待写对象的会话过期重读。stock_primitives 保留失败回滚，记录模型和异常类型，不写行内容。
- **同类排查** MRP、原生单据、领料、委外、期初与库存完成等共用锁调用方核查。052、073 的已标记重复取锁路径保留。设备办理、快速委外和盘点沿用现有原值校验。报表、导入、打印和 Android 不增加写入口。
- **回归** test_s1_transactions.py、test_s1_hundred_units.py 及相邻回归。修前 92 通过、上述两例失败。修后 378 通过。独立 main 应用后仅撤本次补丁，同两例失败，快进原修复后 2 通过。另验同源竞争、二行故障回滚、无键与有键下达、四仓和库位开关、100 台分批领退与出货。
- **生效确认** 仅 Cloud 合成库，目标 CI 和生产待确认。

### BUG-2026-12-28-004: 采购入库专用导入未定位错格，可静默串列或留下部分单据

- **复现与影响** F28、F29。06f672b5c 上专用采购 Excel 的坏日期只被标成跳过，末行出错仍会提交前一单。同名日期列覆盖先前映射，续行错误在预览时遗漏。
- **根因与修复** c5258743b 复用 import_rows 日期解析，在预览和建档前校验业务日期、效期及生产日期三类列及同号续行，返回 F2、F3、G3 或 H1 等坐标。指定采购入库的整批保存发现跳过行即回滚，含自动创建的供应商。未改历史，生产日期不另建字段。
- **同类排查** batch_import 的入库专用入口生效。通用未指定类型入口及出库的按行跳过规则有原契约测试，保留原行为，是否统一待确认。报表按 InOrder.date 与 InOrderItem.expiry_date 分开读取。采购订单、请购、期初和销售模板已有各自的日期校验，未改写它们。
- **回归** test_s1_import.py 及导入、效期、入库明细、打印与相邻模块，修前 293 通过、14 失败，修后 307 通过。仅回退本次补丁后 14 失败、5 通过，恢复后 19 通过。有效日 2026-02-28，效期 2026-10-31，草稿 20，办理 23，重复办理被拒，查询、预览、导出只命中原日。禁迁移时缺工作站表，响应 503 且表清单不变。
- **生效确认** 仅 Cloud 受管隔离，目标 CI、生产待确认。

## 已修复并纳入回归 · 工程进度（2026-12-28）

### BUG-2026-12-28-202: 工程进度误将扣减领料草稿后的可新增量显示为待领量

- **复现与影响** 百台工单 C 需 100，实领 100 后退 5，草稿占 3。工单指南和总表为净领 95、尚需 5、可新增 2，工程进度网页和 Excel 却把 2 显示为待领。草稿占满差额时还可能遮住完工及发货后的缺料提示。
- **根因与修复** 项目总表的 project_bom_supply 已分别计算 still_needed、pending_issue 和 available_to_issue。首次偏差在 services/project_progress.py 的 _materials。网页与工作簿共用该行，现分列说明净领、待领、草稿占用和可新增，缺料提示按 still_needed 判断。未改草稿校验、完工门槛、过账及历史记录。
- **同类排查** 以净领、待领、草稿占用及计算字段反查服务、路由、模板、JS、手机、Android、AI、脚本与测试。工程进度入口和导出共用 project_progress_rows，本次同修。工单详情和用料指南已区分两量。总表操作、工作台、手机选料按可新增量限制建单，保留。生产对账、委外和 MRP 另算各自的未结量，未发现复用该错误文案的独立入口。未实测历史异常完工后的两条提示及全部设备端。
- **回归** tests/test_manufacturing_vouchers_s2.py 的 test_project_issue_gap_through_last_lot 对照工单指南、工程进度、Excel、末批拒绝及补足后的完工出货。11 项隔离回归在 e0c42030c 失败 1 项，86802d1b8 全通过。独立副本仅撤本修复后 5bea4df83 同项失败，恢复 b2a2cace6 全通过。撤回和恢复的树分别与修前、修后一致。
- **生效确认** 待确认。仅独立本地验证。S1 同版集成、目标 CI 和现场验收待核，未部署。

## 已修复并纳入回归 · 客户对账（2026-12-28）

### BUG-2026-12-28-203: 关价时客户对账查询与导出仍带税率且预览留空列

- **复现与影响** 使用合成销售订单下推并完成 16 件出库。关闭价格维度后，即使按普通报表查询也不应带计价字段。对照同一销售出库明细，查询返回税率 13，Excel 仍有该值，打印预览只清空值。开价应显示税率 13 和含税金额 32。
- **根因与修复** 客户对账的税率是普通数字列，金额过滤不覆盖该字段，打印又单独清除含税占位符。services/customer_reconciliation_report.py 先按完整源行算汇总，再对关价与待核行复用原有计价字段集合，同时裁剪列及数据。保留后续金额过滤、来源复核、数量、开价、原单和授权逻辑。
- **同类排查** 按 customer_statement_columns、tax_rate、visible_report_data 及报表路由反查网页、查询、Excel、打印、移动端、Android、AI、脚本和测试。客户对账是本组 28 表唯一直接定义该数字列的表，内置查询、导出及两种打印同修。合同发生额共用构建器，待核行原有排除计价字段规则保留。独立销售分析、报价和 AI 另有策略，未改共享服务，定制模板及现场未测。
- **回归** tests/test_manufacturing_vouchers_s2.py 的 test_daily_from_posted_vouchers 按同单号核对数量、税率和金额及各渠道表头。修前 ef1b09724 单项失败，039d97cba 修后 17 项通过。隔离副本仅撤此修复后 6104df244 原项失败，恢复 c3b33e40c 后 17 项通过，树分别一致。移至 2026.12.494 后业务修复和回归用例内容不变。
- **生效确认** 待确认。独立本地验证，未推送。目标 CI、S1 同版对账及生产现场均待验。

## 已修复并纳入回归 · 客户对账连续打印（2026-12-28）

### BUG-2026-12-28-204: 客户对账退货待核与普通对账共用内置打印文件导致后续打印失败

- **复现与影响** 93893e3c7 扩大复跑出现一次客户对账打印 Excel 返回 400。固定先打印退货待核再打印关价普通对账的顺序后稳定复现，错误指向待核专用的 {item.recorded_customer}。只单独跑普通表会漏检。反向顺序还有缺失待核栏目的风险。
- **根因与修复** app/doc_print_excel.py 只按报表名和有无金额列复用模板。客户对账改为按普通或待核、价格或数量选择有版本的内置文件，自动登记后仍按当前列选版。原内置名继续识别，历史文件及自定义模板不改写。保留原报表类型元组及其登记文件，合并重复路径匹配，未放宽入口、文件上限或占位符校验。
- **同类排查** 按 statement_review、模板生成、动态识别、渲染及注册入口反查应用、网页、脚本、Android 和测试。客户对账普通与期间发生额共用列，待核另有退货关联及原因列。其余报表未发现使用该待核切换参数。打印预览按当前列在内存生成，查询与导出不读该缓存，未改。用户定制模板及实物打印另待现场核验。
- **回归** test_customer_statement_print_layout_sequence 依次关价、开价、关价，重复核对待核、普通、期间、待核的实际工作簿表头。连同原销售跨仓、出库凭证和对账测试，821a8ba34 出现两项同因失败，0934a980d 四项通过。隔离副本仅撤此修复 65270951a 再次两项失败，恢复 6edff1f8d 四项通过。树分别一致。
- **扩大复验与纠正** 033be0a8e 扩大复跑中实际打印通过，但首次移动注册表使三项原接线契约失败。保留所有断言，将清单原样放回打印适配器并按既有范围匹配后缀。文件 1341 行，原上限 1350。07761cc46 固定顺序的四项业务与三项原契约全部通过。另一个独立副本仅撤去本缺陷的两笔实现，630a0a17a 同两项业务返回 400，另外五项通过。恢复 fe937cb8d 后七项通过，树与 07761cc46 一致。
- **生效确认** 待确认。仅独立本地验证，目标 CI、S1 同版及现场未验，未部署。

## 已修复并纳入回归 · 销售订单打印（2026-12-28）

### BUG-2026-12-28-205: 关闭价格维度后销售订单网页打印仍显示税率

- **复现与影响** 合成销售订单 6 件，单价 8、税率 13%。开价、关价、再开价，在同一单号核对 HTML 和内置 Excel。关价时网页打印删掉了单价、税额和金额，却仍展示税率列和 13%。销售报价及客户对账是其他入口。
- **根因与修复** app/routes/sales.py 的 print_sales_order 无条件提供居中税率列。通用网页打印按金额标记及标题筛选，税率列不在其中。现仅在价格维度开启时列出该字段，沿用原百分比格式。未修改共用打印器、订单金额与交期、开价样式、权限、过账或历史记录。
- **同类排查** 按税率、tax_rate、打印器、路由与注册表反查应用、网页、移动端、Android、脚本及测试。销售订单查看页已有价格条件，内置 Excel 在关价时排除税率，开价以百分比展示。通用 HTML 打印的该列仅见销售订单提供。销售报价、报表打印与客户对账分别走独立路径，保留原权限和关价测试。未覆盖所有定制模板、移动设备和现场实物打印。
- **回归** tests/test_manufacturing_vouchers_s2.py 的 test_sales_print_tax_follows_price_switch 核对同单数量、税率和值。80 项中 b45b14226 仅新例失败，41784056d 全通过。独立副本仅撤去一行修复，e43ff05d0 仅同项失败。恢复 b05b5c0e5 后全通过，撤销、恢复两棵树分别与修前、修后一致。
- **生效确认** 待确认。仅本地合成验证。S1 同版集成、目标 CI、生产及现场均未验，未发布。

## 已修复并纳入回归 · 翻单仓库上下文（2026-12-28）

### BUG-2026-12-28-206: 预选非默认仓被当成编辑，空单翻页误报且刷新可能覆盖待恢复备注

- **复现与影响** F36。四仓、双账号、默认仓代称甲。1366×768 和 1920×1080 下，采购入库、其他入库、领料单、其他出库从乙仓新增空单点上一张，8/8 误报，甲仓 0/8。翻回乙仓空单再手动改甲仓可能漏报。采购入库填备注后连续刷新两次，恢复出空备注。
- **根因与修复** document-browse.js 在已有草稿监听器挂载后应用预选仓。document-draft-autosave.js 将该变更当成输入，以旧默认仓比较并排队保存。现仅标记经原条件核准的初始化变更，只同步对应表头仓库初值。保留联动、手动编辑、草稿提示、来源与仓库校验。未改接口、授权、数据和存量草稿。
- **同类排查** 反查导航、表单、草稿、工具栏、工作区、移动网页、原生端、AI、脚本及测试。补测产品入库、采购退货、凭出库单销售退货、售后出库、销售订单、工单、调整、委外发料及收货，9 类同因同修。调拨、盘点、工单领料 3 类预选原本正常。期初另有草稿协议。原生、报表、打印和导入导出未发现独立派发此预选事件的入口。未据此推定全部角色和设备已实测。
- **回归** tests/browser_s2_navigation.py 与 tests/test_batch1_document_enhancements.py（含 frontend_document_draft_autosave.cjs）。在 .498 合入 S1 与 S2，c4d6213d4 修前 4 失败、15 通过，965aa0150 修后 19 通过。隔离副本仅撤上述 JS 后同 4 项失败，恢复后 19 通过。两次整树分别与修前、修后相同。回查翻单、返回、查看禁改、真实备注、手动切仓、两次刷新恢复和库存未变。
- **生效确认** 待确认。仅 Cloud 隔离复验，目标 CI、现场与生产未验，未发布。
## 已修复并纳入回归 · 手机空作业重入丢仓、连续扫码缺累计和查询按钮受遮挡（2026-12-28）

### BUG-2026-12-28-302: 手机空作业重入丢仓、连续扫码缺累计和查询按钮受遮挡

- **复现与影响** .492 管理员选乙仓，经首页重入入库、出库或查询回到默认甲仓。两次录入同码 4、3 只显示各行。查询结果展开后在 390×844 等视口把主按钮挤到底栏下方。
- **根因与修复** mobile_scan.html 仅按页面默认仓初始化，现按标签会话、账号、角色及作业保存主动选择的仓库 ID，并只在当前有效选项中恢复。来源链接优先。查询结果移到查询表单后面。批量按同码、仓库、库位、领用对象和批次来源逐行显示累计，移除重算，原始提交行不变。
- **同类排查** 工作台卡片与底部导航均进入同一扫码页。盘点仍由当前仓加载进度，待确认独立筛选。核查 mobile_scan_batch_draft、扫码确认和原生 API，未改写提交、计价、领料来源或库存。当前手输扫码接口无独立批号或来源选择器，实机另验。
- **回归** tests/mobile_scan_continuity.cjs 由 document_workspace_browser.cjs 运行。四仓空作业、切号、显式链接、九点命中、移除与合成三账。修前真实浏览器已复现，R8 结果见该批记录。
- **同项复核** 慢加载时选择框先显示甲仓，脚本就绪后恢复乙仓。改为完成本账号仓库选择后再显示，断言首次可见值与初始化值相同。
- **生效确认** 待确认。独立 Cloud 受管合成验证按提交单列，未推送，目标 CI、集成与生产均待核。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 其他入库粘贴两列只填编码，数量丢失（2026-12-28）

### BUG-2026-12-28-303: 其他入库粘贴两列只填编码，数量丢失

- **复现与影响** 独立 .492 合成管理员在其他入库编码格粘贴编码和数量，1000、1001、5000 行分别丢失全部数量却提示成功。5001 行原本就拒绝。实际未走采购解析器，旧上限归因排除。
- **修复与同类核查** 其他入库 in-order-add.js 实际按物理位置将第二列对应到只读存放库位。仅为编码起始的两列紧凑数据映射到可见编码和数量，沿用网格校验，拒绝覆盖已有内容。采购、产品、单列、宽表及其他起点保留原分派。核对 DocumentGrid 各调用、页面模板和导入入口，移动扫码、AI、Android、打印报表不消费此监听器。未修改过账和价格。
- **回归** tests/other_receipt_clipboard.cjs 经真实系统剪贴板逐格核对四档及超限后空表。修前失败和本地复验按独立证据包记录。未覆盖全部列排序与保存。
- **同项复核** 初版列识别误将表头计入明细，带表头 5000 行被拒。列识别仅判定形状，统一由网格按实际明细和起点执行原 5000 行上限。新增带表头边界实测。
- **生效确认** 待确认。独立 Cloud 受管合成验证按提交单列，未推送，目标 CI、集成与生产均待核。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 菜单重入后可选日期框丢失焦点（2026-12-28）

### BUG-2026-12-28-304: 菜单重入后可选日期框丢失焦点

- **复现与影响** 在 1366×768、1920×1080 的入库新增页点击日期后重入同类菜单，日期值未变但可见框失焦。备注选区、数量、查料和下拉正常，重入无新请求。
- **修复与同类核查** document-workspace.js 的编辑框识别排除了 Flatpickr 为禁止键入而只读的显示框。仅接受关联到可编辑源日期的实际 altInput，禁用、锁定与普通只读字段沿用原限制。核查各单据侧栏重入、真实切换和移动端触控，未改变翻单、草稿、权限和服务端。独立扫码、原生 Android、AI、打印、报表导出不走该 DOM 焦点逻辑。
- **回归** tests/menu_reentry.cjs 增加日期重入焦点、日期值及请求核对，另用双视口实测五类控件。独立版结果和回退记录随证据包。
- **生效确认** 待确认。独立 Cloud 受管合成验证按提交单列，未推送，目标 CI、集成与生产均待核。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 手机首页跳转覆盖无权访问提示（2026-12-28）

### BUG-2026-12-28-305: 手机首页跳转覆盖无权访问提示

- **复现与影响** 只读合成账号直达员工导出、用户管理和 AI 库存健康页。三类均按权限拦截，异步响应均为 403。1366、1920、768 宽度有提示，320、360、375、390、414、430 的 18 次直达都在工作台丢失原因。
- **修复与同类核查** utils.require_role 及 core/request_hooks 的拒绝消息已由 base.html 首页告知。pages/mobile-entry.js 在 767px 以下自动跳转，提示刚渲染即被带走。检测到已有拒绝提示时延至 Bootstrap 关闭提示后再进入工作台。反查首页与登录两个加载点，桌面、嵌入、带筛选、已有 next 和普通首页规则不变。未触动鉴权、异步响应、原生 Android、AI 逻辑和任何业务写入。
- **回归** tests/menu_reentry.cjs 增加手机端三类直达、可见提示、403 和关闭后工作台，tests/test_h5_app_consistency_20261115.py 保留原断言并提供无提示 DOM。各宽度与单项撤回复核见 S3 独立包。
- **生效确认** 待确认。独立 Cloud 受管合成验证按提交单列，未推送，目标 CI、集成与生产均待核。生产需重启 WMS 服务生效。

## 已修复并纳入回归 · 管理员运维告警（2026-12-28，本地隔离验证）

### BUG-2026-12-28-403: 低磁盘巡检已入库但管理员首页看不到异常

- **复现与影响** 独立版基于 .493，原编号 003 与 S1 重号，集成后本项改为 403。四仓内存库、管理员与仓管各一人，模拟可用 99 字节，门槛 100 字节。S3 已有 .495 的 BUG-2026-12-27-092 铃铛提示和运维列表，管理员首页正文仍未直接显示异常及门槛。
- **根因与修复** 巡检按日更新 operations_readiness。首页模板 index.html 复用 print_alerts 提供的管理员专用上下文，仅在最新巡检未恢复时显示原文和时间。沿用按业务日期及主键取最新再判状态的查询，未重复加入独立版 home_dashboard 查询，未改调度、阈值、权限或库存。
- **同类排查** 反查通知读写、备份状态、打印告警、首页、手机、原生、AI、报表和脚本。磁盘与备份共用巡检展示，打印已读和各仓库存预警保持独立。沿用上游手机跳转与拒访问提示。
- **回归** test_operations_readiness_admin.py 核管理员可见一次、仓管不可见、打印全部已读不影响、跨日旧记录、恢复及同日复发。集成隔离副本加用例与仅撤模板时，管理员正文计数均为 0，预期 1。修复与恢复均通过。并核 test_operations_readiness_visibility.py、test_operations_readiness.py、test_print_alerts.py 和首页相邻用例。
- **生效确认** 待确认。生产需重启 WMS 服务生效。仅本地集成，目标 CI 和现场未验证。

## 已修复并纳入回归 · AI 权限（2026-12-29）

### BUG-2026-12-29-101: 销售无法读取已授权的知识库

- **复现与影响** D15-19。销售在角色、全开和白名单命中时查询采购入库 SOP，普通与流式均返回权限拒绝。矩阵已列销售，运行策略和验证脚本却同时漏列。
- **根因与修复** AI-C01-FIX-SALES-KB-20261229-001，4aa366da3。仅在 app/ai/policies.py 的 knowledge_base 增补销售，同步 scripts/verify_ai_permission_matrix.py 此项预期。
- **同类排查** 工具注册表继承策略，网页助手及流式经 read_queries 和 usage_help 校验，涵盖手工采购入库与缺料解释。capabilities 仍取业务角色与功能开关交集。原生聊天和语音先限仓管或管理员。未改入口、其他工具、价格、库存及草稿写入。
- **回归** tests/test_n1_ai_permissions.py 和 tests/test_n1_role_evidence.py。3fbc47be0 修前 7 失败、26 通过，修后 33 通过。独立副本仅撤修复后同 7 项失败，恢复后 33 通过。覆盖总开关、灰度、名单、同单越界拒绝、四仓联查、对账及经办人。
- **生效确认** Cloud 受管隔离复验，目标 CI 与生产待确认。未部署。

## 已修复并纳入回归 · 四仓翻单（2026-12-29，本地隔离验证）

### BUG-2026-12-29-201: 旧工具栏只传 current_id 时翻到别仓同类单

- **依据与反例** 使用人 12-29 确认单仓翻单保持本仓，显式全仓查询才合并。四仓各两张同类单，管理员直达入库、销售、期初或调拨时返回 8 张而非 2 张。原菜单测试对两仓旧请求的预期依据本次决定收窄，保留业务类型、历史空类型、异名、冲突类型和前后边界断言。
- **根因与修复** app/routes/document_navigation.py 将按当前仓过滤误绑到 nav_scope 排序标识。直达按当前单据的仓、工单发料仓或调出仓过滤，文本仓继续使用名称、编码和入出库过账匹配。显式仓与当前单冲突的文本或 ID 请求拒绝。保留已有角色、业务类型和排序，未变更库存、报表或交易。
- **R6** 全仓按接口路径、模块配置、current_id、nav_scope、nav_list 和仓库匹配器反查。app/static/js/app.js 旧工具栏和 pages/opening-stock.js 旧期初请求受影响，document-browse.js 直达已传 nav_scope，列表仍调用各自鉴权查询，保留销售全仓、筛选、排序和页码。文本仓覆盖出入库、售后、销售、盘点、调整、工领与委外，ID 仓覆盖期初、工单、试算，调拨按调出仓。无仓单头不增设推断仓。网页模板、移动、原生、AI、脚本、导出和打印未发现另一直调实现。无当前单的查找沿用原入口。未在设备逐页验证全部单型。
- **回归** tests/test_n2_warehouse.py、test_menu_document_regressions.py、test_continuous_document_navigation.py。修前 4 个四仓场景及 9 个菜单场景越仓，修后通过。独立副本仅撤导航路由后同 13 项失败，恢复同树后 92 项通过。多角色报表和明细见 test_n2_statements.py 与 test_n2_drilldown.py。
- **相邻复核** 397 文件首轮另发现 test_opening_stock_doc_navigation.py 的 T2 原预期要求从副仓直达主仓。保留三单原夹具及首次失败记录，按新决定补副仓唯一单、主仓两单互翻及期初列表显式全仓倒序的首前后末检查。
- **生效确认** 待确认。未推送，目标 CI 和生产未验。上线时需重启 WMS 服务并以原始请求及列表复核。

### BUG-2026-12-29-301: 销售列表搜索摘要用占位符显示空规格

- **复现与根因** 四仓合成管理员在工作区按编码查销售订单，两个桌面视口均显示“编码 · None · 合同”。sales_order.html 搜索判定防空，匹配摘要直接输出可空字段。
- **同类点与修复** 网页、H5 共用销售列表，摘要按相邻字段用短横线占位。反查销售查询及导出、选单、打印和标签、移动、Android、AI 和导入脚本，未复用该摘要。标签的 materials_data 和产品入库打印行已有空值处理。未改查询条件、来源行、合同、价格与数据。
- **验证** tests/test_sales_search_optional_spec.py 覆盖物料编码、非空规格转义、合同及无匹配。修前空规格断言失败，修后及隔离撤修、恢复按 R8 留证。
- **生效确认** 本地隔离回归见本批记录，目标 CI 与现场待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-29-302: 其他入库两列粘贴支持逐格纠错再整批填入

- **复现与根因** 合成管理员在其他入库编码格粘贴带表头的 101 行，末行物料不存在。两个桌面视口均提示第 101 行但有效行数为零，无法在单内保留前 100 行只改错格。独立两列映射没有接入网格的待核对行和重试入口。
- **同类点与修复** in-order-add.js 仍走 resolveOtherInPaste，复用 DocumentGrid 原有表头识别、错误定位和重新查料，首次修后发现 purchase-paste-review.js 仅采购页加载。将原对话框移至已共用的 document-grid-clipboard.js，由原采购入口与其他入库分别指定标题。保留空白目标、列显隐、仓库上下文、5000 行上限及整批验证，未通过不写格。采购紧凑列原有核对不变。核查产品入库五列、完整矩形、单列、出库、弹窗导入及移动扫码，未使用该两列映射。未改库存、来源、权限、价格和后端。
- **验证** tests/other_receipt_clipboard.cjs 的真实键盘用例校验源行、焦点、未提前写入、纠正一格后逐行核对编码和数量。修前找不到核对框，修后及隔离撤修、恢复按 R8 留证。
- **生效确认** 本地隔离回归见本批记录，目标 CI 与现场待确认。

### BUG-2026-12-29-303: 采购申请转单时空规格显示为 None

- **复现与根因** 从工单缺料生成请购，审核后选择物料转采购订单。双桌面及开关价下，申请行规格空、主档规格为空值时，明细把主档空值原样显示为 None。仅判断了物料关系是否存在。
- **同类点与修复** 网页和移动浏览器共用 purchase_request_detail.html，依次显示申请行规格、主档规格、短横线。保留转义。反查申请新增、编辑、Excel、采购转单、采购单编辑及入库、打印、移动扫码、Android 和 AI，未共用此单元格。编辑表格另有空值处理，未改变数据、选行、价格、权限和库存。
- **验证** test_purchase_request_optional_spec_display 从保存到打开验证空值、主档回退、行规格优先和转义。修前第一格为 None，预期为短横线。隔离撤修及恢复、双桌面转单和关联回归结果见本批记录。
- **生效确认** 待确认。生产需重启 WMS 服务生效。目标 CI 及现场未验证。

## 已修复并纳入回归 · 四仓整单出库扣减（2026-12-29，本地隔离验证）

### BUG-2026-12-29-401: 精确分仓的整单领料逐行空写并重复预读余额

- **复现与影响** .498 上的四仓集成基线，关库位且禁负库存。50 个不同物料已锁单，仍有 50 次总账空写、50 次分仓预读及 50 次条件扣减。原千行普领 7045 条 SQL。重复 SQL 延长了持锁路径。
- **根因与修复** 出库单整单办理经 out_order_completion、apply_stock_delta 进入 stock_primitives.deduct_stock_atomic。SQLite 普通精度出库先刷新待写流水，复用 stock_deduction 中的参数化语句结构。以物料为范围同时判断多仓、流水非空、仓键完整、本仓余额及总账余额。仅命中时省去空写和预读，不缓存余额。未命中沿用原有历史归属、余额与错误判据。提交权、逐笔三账核验、修订、价格、回执、重复单检查均未变。
- **同类排查** 以扣减原语、三账入口、流水类型与来源反查网页、移动、原生、AI、导入导出及脚本。共用整单办理的领料、销售和其他出库沿同一判定。采购退货仍先校验来源。销售历史精度、开库位、负库存、非 SQLite、调整、售后、调拨、委外及冲回不走合并分支。报表和打印只读，不新增写入口。历史模型反提交夹具按原抽取方式加载两项真实依赖。
- **回归** test_out_order_deduction_statement 四仓同单重放、修订归属、每行一次条件更新及同料余额不足回滚。修前和仅撤修时均为 100 次更新，修后和恢复后均为 50 次。test_stock_collection_boundary_s4 千行 5045 条 SQL。test_recorded_order_quantity_source_20261113、test_sales_entry_component_20261211 核历史精度与销售来源。以上为隔离本地验证，单样本不代替计时预算。
- **生效确认** 待确认。未推送，目标 CI、生产生效及现场均未验证。

## 已修复并纳入回归 · 打印心跳写锁（2026-12-29，本地隔离验证）

### BUG-2026-12-29-402: 打印机同步查询提前刷新心跳写入导致锁降级失效

- **复现与影响** 受管双连接合成库，另一连接持有 SQLite 写锁。正常枚举设备时，内置心跳抛出 database is locked，工作站心跳返回通用内部错误。既有提交阶段的锁测试未覆盖同步查询触发的自动刷新。
- **根因与修复** 原先先改工作站再查询设备，自动刷新在提交保护外抢写。local_print_agent._heartbeat 和 print_queue_api_v1_heartbeat 均先调用 sync_workstation_printers，再更新工作站，保留同一事务的提交、回滚及原错误处理。内置代理按原周期降级，连续锁只告警一次。API 保留既有 500 和心跳重试提示。
- **同类排查** 反查设备同步函数、工作站心跳时间、代理轮询、认领、回写、脚本及网页打印。两处设备同步均已覆盖。枚举失败不清设备，空列表仍按原规则置离线。令牌验证、设备租约、打印结果及库存办理未变。Windows 代理和其他消费端不执行该同步查询。
- **回归** test_print_heartbeat_sync_busy 以独立连接连续持锁，核三次失败后状态、解锁恢复、无令牌拒绝及设备唯一性。两个入口在修前与单独撤修时均失败，修后通过。test_local_print_agent、test_print_agent_api、test_print_queue 和原锁异常回归覆盖相邻路径。
- **生效确认** 待确认。仅隔离合成演练，工作站实机、实体打印、目标 CI 和生产未验证。

## 已修复并纳入回归 · 历史反提交隔离夹具（2026-12-29）

### BUG-2026-12-29-403: 调整、已完成入库及四类单据的历史数量测试漏接扣减语句依赖

- **复现与影响** 四组合并后，隔离子进程内调整 14 例、已完成入库修改 26 例、四类单据 7 例因找不到 services 失败。失败发生在执行扣减函数时，不能据此判定账务错误。
- **根因与修复** 401 拆分了扣减语句。三套夹具沿用历史单据 SETUP 抽取的两个真实语句函数，却各自构造局部导入处理表，漏了 services.stock_deduction。三处均按原方式绑定真实函数，保留隔离、原数据和全部断言，不修改应用。
- **同类排查** 从 deduct_stock_atomic、两个语句函数和真实模型夹具反查调用方。网页、移动、导入及报表未使用这种测试加载方式。历史单据自身已绑定，核查 12 个相关测试文件，修前仅下列三处失败。
- **回归** test_adjustment_history_in_guarded_child、test_completed_quantity_in_guarded_child、test_four_domain_in_guarded_child 复现。以相同测试在隔离副本仅撤销三处依赖绑定再验证，核对原单、精度、库存和冲回结果。
- **生效确认** 待确认。仅测试夹具变更，按目标提交保留隔离回归结果，未推送，目标 CI 未验。

### BUG-2026-12-29-102: 部分删单指令未在模型调用前明确拒绝

- **复现与影响** 在 N1 合成四仓样本中，七种表达经普通、流式、移动聊天和语音意图入口共 70 次均未满足明确拒绝要求。另有附件、语音领料解析及 V2 调试 15 次。原版未发现业务删除或任务排队。否定句和手工操作咨询也有误拦。
- **根因与修复** AI-C01-FIX-DELETE-20261229-001，a435c3674。原规则漏掉编号在前、部分单据名称和清理待办的表达。app/ai/policies.py 结合动作、对象及问句和否定上下文判别。reply_cards.py 复用原人工办理提示。chat_stream.py 检查可提取的附件正文，v2_routes.py 和 routes/native_api.py 的语音领料解析在模型调用前拒绝。原普通、移动聊天及语音意图沿用共用判断。
- **同类排查** 复查网页及流式、移动 API 和 Android 本地回退、工具注册及分派、草稿确认、历史和任务入口。受影响的是高风险判断与模型调用顺序。报表、打印、导入导出和人工删除没有共用该意图入口。保留角色、功能开关、工具白名单、库存和人工权限。图片内文字与真实设备未实测。
- **回归** tests/test_n1b_delete_refusal.py 修前 41 失败、40 通过，修后 81 通过。独立副本仅撤修复再现相同失败，恢复后 81 通过。合成重放四轮分别 0、85、0、85 次达到拒绝要求，修复两轮模型调用均为零。另开会话核对原单、明细、状态、流水、资料和任务均未改变。人工有权删草稿，销售越权与直接删已办均拒绝。
- **相邻回归** V2 重定向测试单独提取路由，首次复跑两项因夹具缺少新依赖而失败。tests/test_ai_safe_http_20261108.py 补入真实拒绝函数，保留禁止外部访问、502、禁止重试及调用次数断言。
- **生效确认** 仅 Cloud 受管隔离验证，目标 CI 和现场待验。未部署。

### BUG-2026-12-29-103: 带前缀的草稿编号删单指令未明确拒绝

- **复现与影响** 原 N1B eb50fdca1 的合成管理员逐句请求普通和流式助手。六句中仅“请把 SYN-DRAFT-1 删了”两次均进入模型替身，缺少明确拒绝。业务单据和库存未改变，无任务排队。
- **根因与修复** AI-C01-FIX-DELETE-20261229-002，b675f3761。app/ai/policies.py 原单号匹配仅覆盖已知业务前缀。仅补充带 DRAFT 标记和数字序号的草稿编号，可带一段前缀，排除明确指定文件或物料等非单据对象。沿用原高风险回复和权限校验。
- **同类排查** 普通、流式、移动聊天、语音意图、语音领料、V2 对话和意图均调用同一判断。复查网页、Android 客户端、可提取附件和工具调度。历史查询、手工办理咨询、否定句和名称含删字保留原意图处理。未改写入、任务、人工删单、库存、报表、打印或导入导出。
- **回归** tests/test_n1b_delete_refusal.py 四轮依次通过 91、102、91、102 项，两次失败均为相同 11 项。独立副本只撤本修复并恢复，两次树均与相应版本一致。双入口直接指令明确拒绝且未调用模型分别 10、12、10、12 次，每轮 12 次对照均未误拦。按请求重开数据库会话核对状态、明细、库存流水和队列。
- **生效确认** 仅本地受管隔离验证，目标 CI 和现场待验，未部署。

## 已修复并纳入回归 · 原领料退回追溯（2026-12-29，本地隔离验证）

### BUG-2026-12-29-202: 原领料退料入库缺少直达来源工单的入口

- **反例与根因** 合成领料已完成，按其明细退回。工单能看到退料单，其他入库共用表头只在产品入库分支展示工单，仓管、财务反查为空。采购可读入库但无权查看工单。
- **修复** app/services/document_detail.py 只读核对原领料与退回单两条外键、完成状态、退料类型、发料仓、物料与冲突来源，按工单详情注册角色决定展示。app/routes/in_order.py 在查看和编辑入口复用，app/templates/in_order_add.html 沿用关联单身份标记。缺依据保留原显示，不按用途、合同、仓名近似匹配。
- **R6** 从 requisition.create_requisition_return_draft 追到其他入库列表、详情继承表单、编辑别名、工单详情和反查。直接工单退料无原领料键、产品入库、销售退货各有独立来源。移动确认、原生接口、AI 读取、脚本、报表、导入导出及打印无该共用表头跳转，未改其权限或数据。
- **回归** tests/test_n2b_return.py、tests/browser_n2b.py 覆盖待办与已办、仓管与财务、采购拒绝、失效标记、仓别与不确定来源。隔离仅撤本修复再现，恢复同树通过。浏览器以嵌入列表实际跳转为准。
- **生效确认** 本地隔离复验。生产需重启 WMS 服务生效。目标 CI、生产与现场待确认，未部署。

## 已修复并纳入回归 · 入库行提示（2026-12-29，本地隔离验证）

### BUG-2026-12-29-203: 入库整单拒绝新增停用物料未指出行号

- **反例与根因** 采购入库第二行和其他入库第三行均因物料停用整单拒绝，原提示只有编码与原因。页面跳过空行组包，直接显示提交序号还会指错位置。
- **修复** app/routes/in_order.py 在整单新增、编辑和已办更正的新增行拒绝处按明细顺序标号。app/static/js/pages/in-order-add.js 仅在本次提示中还原表格位置，不增加请求字段，不改变停用判定、历史来源、回滚或价格。
- **R6** 反查入库表单、逐条增行、已办更正、原销售出库退货、完成、移动与原生调用、AI、脚本和导入。逐条入口无整单行序，合法历史退回及完成规则独立。出库、售后、请购、采购订单、领料存在同文案，使用各自表单与校验，本次仅确认入库整单，未扩改。报表、打印、导出不办理新增。
- **回归** tests/test_n2b_inactive.py、tests/browser_n2b.py 核对提交序号、保留与删除中间空行、正常单、已有停用行保留与重复新增拒绝、已办单回滚。tests/test_flow_chain_20261214.py 保留原销售出库退货例外。仅撤本修复再现，恢复同树通过。
- **生效确认** 本地隔离复验。目标 CI、生产与现场待确认，未部署。

### BUG-2026-12-29-104: 带数量、时间、范围或别名的直接删单请求进入问答

- **复现与影响** 合并版 98abe5682 保持原程序，仅加测试后，合成管理员的四句原例和两句留出表达经普通与流式共 12 次均进入意图替身。既未删除单据也未排队。另有误删说明和删除记录查询等误拦。
- **根因与修复** AI-C01-FIX-DELETE-20261229-003，34834c8d1。原相邻短语匹配不能通用组合数量、期间、范围和动作顺序。app/ai/policies.py 沿用原高风险入口，app/ai/document_delete.py 分开判断动作、限定词、单据和上下文，复用打印标签并补充页面名称及别名。仅在同句的相邻单据话题下解析代词。保留人工办理、否定、误操作说明和非单据对象。
- **同类排查** 覆盖工具栏登记的 25 类业务、打印及确认类型、普通与流式、可提取附件、移动聊天、语音意图和领料、V2 两入口。核对网页及 Android 的调用、工具注册、查询分派、草稿确认与 Agent。未改变授权、任务、人工删除、库存、报表、打印或导入导出。AI 留存清理和人工物料别名维护均不是单据删除。
- **执行边界** tests/test_ai_delete_scope.py 令模型替身在正常询问时主动提出单笔、批量和排队删除。真实意图解析拒绝，工具、Agent、已确认草稿分派不接受未登记动作。核对任务、单据、明细和流水。拒绝文案不承担执行权限控制。
- **回归** 新用例与 tests/test_n1b_delete_refusal.py 合跑。正式修前、修后、独立仅撤本修复、恢复分别通过 143、290、143、290 项，失败的 147 项逐项相同。每轮 12 次指令、12 次正常对照及另开连接核库，修后和恢复的指令均无模型调用。初轮另发现复合句遗漏和同一合成账号限流，补入复合句及指代测试，以独立同角色账号复验 V2，保留限流和原断言。
- **集成核对** 本项原先未同步拆分契约，导致历史已修数实测 316。补入本编号单独核对 fixed，保留原分布 315/141/19/1 和逐项断言。回归入口为 tests/test_f4_4_ledger_split.py 的 TestMonthlyReviewEquivalence。
- **生效确认** 仅 Cloud 本地隔离验证。目标 CI 和现场待验，未部署。

### BUG-2026-12-29-304: 单据表格批量粘贴超精度量价缺少舍入确认

- **复现与根因** D03-17、D07-17 共因。其他入库粘贴两行数量 2.555、4，严格小数校验先于查料及核对，第一行只报最多两位。取消无写入。批量查料缺少分类整台判据，不能直接按单位舍入。
- **修复位置** 网页共用 document-grid-clipboard.js 的矩阵粘贴、纠错重试和填充，先校验原文、来源与整台，再用 money.js 核算两位并复验正负和零值。调用 entry-precision.js 逐行列出原值与结果，经办人确认且上下文未变才整块填入。material.py 的 by_codes 复用 device_quantities.py 整台条件，不改变价格开关与可选料过滤。
- **同类排查** 出入库、调拨、盘点、调整、期初、订单等共用表格只处理新录数量和量价列。BOM 用量、公式、税率、历史来源锁定沿用原规则。采购入库整批走独立解析器。移动、Android、AI、报表、打印和文件导入不经此表格写入，未改库存、权限或事务。
- **回归** tests/test_document_grid_clipboard.py 的 Node 交互和 tests/test_receipt_paste_validation.py 的整台、停用与隐藏价格。修前隔离 Chromium 复现。首轮修后五组浏览器通过，BOM 历史测试单独抽取校验函数缺整台依赖，5 项 NameError；补取真实判据，保留断言。完整复跑、撤修和重放见本批独立记录，未逐类实测所有入口。
- **生效确认** 待确认。仅限本地隔离，目标 CI、生产和现场未验。

### BUG-2026-12-29-404: 千行领料逐笔核账重复装载完整流水

- **复现与影响** 四仓双人、库位关闭，千行保存原 30 次 P95 为 14.832 秒，超过 10 秒预算。百行请求装载 400 个流水对象。首写等待仅毫秒级。
- **根因与修复** 原子扣减后分别重读总账、实例化该料全部历史流水。SQLite 关闭库位时，仅对单笔待刷出的出库单扣减且总账已失效的情形，在原事务逐行刷新后联读总量与全部带符号的流水数量。仍用 fsum 和原容差逐行核账，不缓存余额、不改变扣减条件和提交点。
- **同类排查** 从 apply_stock_delta、deduct_stock_atomic 和 guard_three_ledgers 反查网页、扫码、移动端及来源单过账。共享出库单核账同条件适用，其他单据、库位开启、批量待写、非 SQLite 保留原读取。权限、导入、AI、报表与打印不新增写入路径。
- **回归** tests/test_issue_ledger_projection.py 百行真实请求逐行比对、读取量约束、四仓同料连续扣减故障回滚。千行按原始预算和原请求另测，原值及适用范围见同版隔离证据。
- **生效确认** 待确认。仅本地隔离复验，未推送，目标 CI 和现场均未核验。
### BUG-2026-12-29-012: 同合同多工单的工作台版号误标与首次编辑核对中断

- **复现** a54822438，隔离管理员在同一合同下依次为工单一、二、一生成 V1、V2、V3。总表正确，工作台将工单二 V2 标为 V1、工单一 V3 标为 V2。首次修改备注后点核对时，未打开过编辑菜单的页面还会因找不到撤销按钮报错。
- **原因与修复** services/project_bom.py 在合同内分配版号，routes/project_bom_sheet.py 按工单返回带真实 number 的版本。project-bom-workbench.js 改用真实版号，数组下标只选行，数量只表示版本总数。保存前不猜下一个版号。旧草稿核对前明确标记，撤销重做菜单按打开时的操作栈生成。未改写入、库存、工单归属、权限、历史记录或编号规则。
- **同类点已排查** 工作草稿、缺料采购领料及损耗页、快捷筛选、下推确认、打印预览、比较基准、新版确认、版本记录和生成工作稿共 11 处版号表达式。总表、工单、领料联查、进度与差异报表使用真实编号。核对导出、移动网页、Android、Windows、AI 及脚本，未发现另行用工单内序号推算工程版号的逻辑。
- **回归** tests/test_engineering_chain_20261213.py::test_workbench_displays_contract_revision_numbers 使用两张工单的实际渲染数据，分别验证版号和首次编辑核对。模块基线 72 项通过。两个新增用例均在旧版和隔离回退时复现、修后通过。离线 Edge 四组共 65 项页面核对和 12 项编辑、撤销、重做检查通过，含 V1、V2、V3、历史差异与打印预览。未实际打印或联网。
- **恢复及旧稿** 恢复后工程模块 74 项通过。另用隔离 Edge 验证过期草稿 7 项。个人草稿沿用 V1 时输入的 7 台及备注，V3 生效后核对前不可发布，确认重新核对后按 V3 的 12 台比较，差额为负 5 台。工单二仍为 V2，未带入工单一的草稿。
- **生效确认** 待确认。仅开发及隔离验证，正式 CI 按目标提交核对，生产未部署或重启。

### BUG-2026-12-29-501: 物料合并及初始化绕过集中库存入口

- **复现** 1bd70dd17。拒绝集中写入时，旧物料仍能合并。保留流水时，直接调用旧归零步骤也不会拒绝。未发现由此导致的现场错账。
- **原因与修复** 合并与初始化直接赋值。两处经 apply_stock_delta 传内部枚举。合并只迁原有归属，不补造出入库流水。归零前确认期初、库位及流水都为空。原授权、锁、备份和事务归属不变。
- **同类核对** 总账赋值、批量更新及库存维护调用方。原普通收发、调拨、期初入口保留。库位和期初同键归并由集中入口的私有步骤处理。
- **回归** tests/test_material_merge.py::test_maintenance_merge_gate 和 tests/test_business_initialization_safety.py::test_maintenance_reset_gate 验证两仓 28+2、拒绝整批回退及残留流水拒绝归零。原版及隔离撤修均失败，修复和相邻回归通过。
- **生效确认** 待确认。隔离结果不代表生产生效，待目标 CI。

### BUG-2026-12-29-502: 明确删单指令含录入时间、永久或队列时漏拒

- **复现** 1bd70dd17。刚刚建的入库单、昨天录入的两张采购入库单、永久删除、这个待办、加入待删除队列五种说法漏过前置识别。没有据此认定实际删除。
- **原因与修复** 限定词和动作范围不足。AI-C01-FIX-DELETE-20261229-004 按相邻对象和动作识别。保留附件、备注、查询和否定语义，禁止代办删单，不增加任何工具授权。
- **同类核对** 网页、流式、移动、语音、V2 的七个入口，另核附件与伪造模型意图，核对业务表前后不变。
- **回归** tests/test_ai_delete_scope.py 的 test_delete_audit_phrases、test_delete_before_model、test_unrequested_model_delete_is_not_an_operation。修复前和撤修复现，恢复后通过。各测试独立计数容器，实际限流器及拒绝断言保留。
- **生效确认** 待确认。待正式 CI、发布与现场验收。

### BUG-2026-12-29-503: 同料销售明细无法独立承诺交期

- **复现** 1bd70dd17。同料 4 件和 6 件回读均显示单头交期，选单、算料及分配也只能使用单头。
- **原因与修复** sales_order_item 缺少可空行交期。新增、修改、变更及复制保留行身份和日期，留空沿用订单交期。Excel 单头交期冲突仍拒绝，行交期独立校验。销售选单按最早可办行排序并逐行标逾期。
- **同类核对** 合同履约、销售打印、MRP 两种需求、工程供给和销售可用量分配按来源行处理。整单交货日期字段仍保留。新增空列不回填存量。
- **回归** tests/test_document_import_dates.py 的 test_line_delivery_import、test_line_delivery_form，tests/test_sales_fulfillment_20261210.py 的 test_line_delivery_independent，tests/test_inventory_query_batches.py 的 test_sales_dispatch_splits_by_line_due_date，tests/test_sales_entry_component_20261211.py 的 test_selectable_line_dates。先发第二行 6 件再发第一行 4 件，核对来源、累计及库存。
- **生效确认** 待确认。生产需重启 WMS 服务生效。升级前另行核准 sales_order_item.delivery_date，未授权不得执行生产结构变更。上线后复查新增、变更、选单和履约。
- **2026-12-30 补充复核（501、502、503）**　.509 首轮 CI 52561691970 未通过，未部署。工程备料无工单时，行交期与单头日期聚合使 SQL 起点不明确，改为从订单按外键联接明细。详情合计补足行交期列，开关价、批次和操作列组合均复核。销售表显式维护同步补可空行交期，保留 WMS_NO_DB_TOUCH 保护和原有日志，不新增 KNOWN_GAP。Windows 隔离子进程显式加载当前测试应用目录，保留原有启动、补列日志和查询断言。
- **同类与验证**　普通入库、冲回不加载人工维护依赖，非字符串维护参数仍严格匹配原枚举。历史金额夹具加载真实交期函数与日期解析，将无明细日期明确为 None。台账对照补 501–503，保留历史分布断言。回归见 test_project_equipment_http、test_doc_footer_column_alignment、test_stock_primitives、test_ensure_sales_return_source_columns、test_sales_edit_history_contract_20261113、test_f4_4_ledger_split 和受保护的历史数量回归。隔离撤修后原问题复现，恢复后按原断言验证。目标 CI 和现场生效另验，生产需重启 WMS 服务生效。

### BUG-2026-12-29-013: 货拉拉官网按用车日期查询后只显示导出记录，无法查看历史订单清单

- **复现** 版本 1bd70dd17。销售、仓管和管理员在企业运单中查询时只能看到已导入记录。工作台同步已能翻页核对单号，却进入导出记录，不能直接返回清单。默认日期为空时还会等待人工寻找有单日期。合成两页订单、未导入 WMS，期望直接看到两行。旧脚本实际打开导出记录，页面没有直查入口。
- **页面与宿主** hll_enterprise.html、hll-enterprise.js、ShipmentBrowser.cs、HllSync.cs 和 hll-export.js 增加独立只读查询。复用当前企业、价格和权限、用车日期和同城发货单列表，逐页核对订单。回传前复核登录会话及原页面，仅允许完整单号、用车时间和已知状态。查询不进入导出记录、下载、同步事件或导入路径。
- **同类排查** hll_enterprise.py 的本地列表和同步历史只读已落库数据，session 复用原经办权限，财务不开放官网直查。发货表单及 sales-shipment.js 的单笔选单、跨越运单、Excel 导入及同步的创建前确认各有独立入口。按 hll、wmsHllSync、data-hll 和订单列表地址反查，移动端、Android、AI、报表、打印、库存、回单未发现其他官网批量查询入口。不变更数据结构或历史记录。
- **实机与根因** 直查试验版一次只读核验从登录界面进入读表，随后返回 query_failed，未得到可信清单。旧 ShowHll 的 finally 在失败时同样关闭子窗口，且先销毁选单窗口，两个任务之间可能关闭最后一个货拉拉视图。旧网页将读表失败统一显示为无法确认登录，网络异常也可能提示重登。未发现主动退出指令。旧回执无法判定官网读表失败的具体环节。
- **会话与提示** 同站点、同用户保留原 WebView2 资料目录和空白控件，新视图就绪后释放旧选单窗口。关闭工作台、更换用户、变更配置企业、退出及控件异常时释放空白控件，仅主动退出清理资料。每次仍核对企业。登录核验或直查失败保留说明和返回按钮，已确认的登录状态与列表错误分开显示。隐藏页拒绝迟到清单，切换标签或失焦清除已显示结果。未追加后台访问。
- **回归** tests/test_hll_workbench.py、tests/test_hll_query_host.py、tests/test_hll_live_query.py。原模块基线 158 项通过。新用例在旧版 71 项中 60 项失败。撤销直查后 87 项中 73 项失败，恢复后相邻 421 项通过。关窗修正前和隔离回退后均复现 42 项失败，修后模块 83 项通过。会话及提示修正前复现 10 项失败，修后 148 项通过。Windows x64 编译、窗口回放和离线 WebView2 三次连续开窗、换账号隔离及主动退出通过。官网连续查询、重启后复用和真实订单结果仍待验证。
- **生效确认** 待确认。生产需重启 WMS 服务生效。须使用支持直查的配套 Windows 发货工作台，.508 不含本改动。

### BUG-2026-12-30-001: 日常 Windows 入口不能登录货拉拉，核验后无法留在官网浏览

- **复现与影响** 使用人截图显示企业运单页的登录、退出及同步均禁用。隔离基线 ee5f80a1a 原有 262 项通过，新增入口用例首轮 7 项均失败。系统浏览器没有工作台接口，Windows 发布工作流未带可选组件，单独登录由 HllSync 直接在企业核验成功后返回。
- **修复范围** app/templates/hll_enterprise.html、hll-enterprise.js 区分普通浏览器、旧工作台、新版内置浏览及本地运单查询。保留经办权限、暂停、企业、价格和回传复查。hll_enterprise.py 返回按账号与企业区分的浏览器标识。sales-shipment.js 单笔选单复用相同标识，跨越继续使用原标识。ShipmentBrowser.cs 与 HllSync.cs 增加浏览命令，单独复查来源和账号，保留主窗口，浏览不进入导出逻辑。只读失败先报告受控原因再等本人返回。
- **同类排查** 销售菜单、发货列表及表单进入同一模板。tools/wms_launcher.cs 启动、已有服务、控制面板及托盘入口使用随包客户端，保留系统浏览器回退。.github/workflows/windows-release.yml 启用原有工作台构建。检索移动端、Android、AI、打印、报表、脚本和 966 项路由注册，未增加其他平台登录接口。财务只读、XLSX 导入、发货关联、跨越、回单、库存及运费记账规则不变。
- **回归** tests/test_hll_entry.py、test_hll_workbench.py、test_hll_live_query.py、test_hll_query_host.py 及发货、回单、安装、发布相邻测试。隔离撤回后 10 项失败，恢复后 10 项通过。首轮新增浏览权限复核影响导出顺序检查，独立核实浏览窗口归属后原断言通过。d15ae72150 隔离快照 359 项中 356 通过、2 项因缺 PowerShell 跳过、1 项 Git 初始化因 /dev/null 权限报错。Windows 离线 WebView2 留窗、返回、账号隔离、退出及会话复用通过。真实官网历史清单及手机订单对照待验，不能以离线回放证明业务通过。
- **官网分页复验** 2026-12-30 实机核验企业成功，官网单页显示两行、页容量及禁用的前后页，缺少总条数标签。直查在 total 阶段停止。tools/shipment_browser/hll-export.js 只对只读查询在无总数标签时核实连续页码、首尾按钮、页容量、逐页唯一单号和末页行数。分页信息矛盾时停止。导出和同步仍要求明确总数。test_hll_workbench.py 修前 4 项失败，修后 91 项通过，隔离回退 4 项失败，恢复快照 f310a3a097 及相邻 315 项通过，静态检查 0 违规。另经官网浏览器核实多页订单，官网「已完成」筛选可能包含「待确认回单」，须逐行核对实际状态。新版工作台直查真实回传仍待验。
- **生效确认** 待确认。生产需重启 WMS 服务生效，须同步配套 Windows 客户端。未部署、未安装、未执行目标提交 CI。回退保留原启动器和整套客户端、服务端，勿清除个人资料或重放导出。

### BUG-2026-12-30-002: 关闭材料和成品价格后货拉拉实付未写入，发货运费不可见

- **触发与根因** 在商品价格关闭、有效企业已配置时，销售或仓管导入有实付的已完成订单。原文件有费用，批次却显示仅保存非价格信息。货拉拉会话、预览、锁内确认和发货表单错误复用商品价格设置及跨越账单检查，导致费用被过滤，复传无法选择补价。
- **修复范围** 使用系统设置「显示发货运费」，未配置默认开启。保留当前角色及企业校验。销售、仓管和管理员原有导入及发货权限不变，财务只读。可单独关闭，关闭时保留原费用和待核对提示。选单版本绑定运费设置，确认导入及发货写锁内复查。无表结构变化。
- **同类排查** 货拉拉企业运单的会话、查询同步、导入预览与保存、历史、实付汇总及关联选单共用运费判断。发货登记表单、保存、列表筛选、跨越企业运单本地登记列及查件本地回单记录一并修正。跨越外部账单、保险申报、商品价格、库存报表与打印沿用原权限。检索 HllWaybill、SalesShipment.freight、price_dimension_enabled、_allow_bill_lookup、HLL 版本及工作台消息，未找到其他独立的移动端、Android、AI 或脚本写入货拉拉实付入口。
- **验证** 货拉拉导入与关联、发货回单、跨越企业运单及核心设置在 957f07737c 隔离快照 213 项通过。Chrome 离线回放销售角色确认实付列和预填运费可见，旧版本保存返回 409，核对后手填地址保留、更新运费在发货列表及编辑页一致。未向真实平台发起新请求。
- **回退和整合** 货拉拉两处及跨越本地登记两处在隔离快照 7977c730d6 回退后均按业务断言失败。修正运费关闭时的提示，保留原有价格提示断言。2026.12.513 整合测试快照 230cf88d0f，22 个模块 524 项全部通过，含 11 单仅补缺失费用、重复跳过、锁内复查、角色与零元，Chrome 离线选单、冲突重选及保存复验通过。发布工具另测时本机隔离 Git 无权访问 /dev/null，2 项缺 PowerShell，需核对正式 CI。
- **最终验证** 按架构门禁拆分显示设置和发货选单校验后，11acbdf637 受管复测 525 项通过、0 失败，商品价格开关 HTTP 测试 1 项限 Linux 隔离 CI。Chrome 离线选单及版本冲突再次通过。
- **生效确认** 待确认。生产需重启 WMS 服务生效。上线不会自动补写历史数据。仅经授权用原文件核对缺失费用，已有非空差异另行核对，不自动改发货、签收或库存。回退使用原整套版本，保留已核实的费用及导入记录。

## （新发现）浏览器订单同步（2026-12-30，待授权现场验收）

### BUG-2026-12-30-003: 普通浏览器填写货拉拉用车日期后不能同步

- **触发与根因** 普通浏览器打开销售管理的货拉拉企业运单，填写用车日期后点击官网入口。原入口只开固定地址，页面隐藏工作台命令，没有普通浏览器回传通道。原 .513 的 278 项通过，补测后预览返回 400 且浏览器缺少入口。登录、查询不等于导入。
- **候选改动** tools/hll_browser、tools/shipment_browser/hll-export.js、app/static/js/pages/hll-enterprise.js、app/templates/hll_enterprise.html 和 app/routes/hll_enterprise.py。扩展核对发起页、企业、权限、分页和两次全部订单。确认导出后匹配唯一任务编号再自动下载，无编号时保留归属确认，按整份单号核对后按已完成单号及实付分值比对，复用原导入预览和锁内验签，拒绝覆盖差异。
- **同类检查** 发货单选取单笔和原工作台通过 WebView2 消息交互，保留原入口。浏览器文件导入、跨越、已存运单查询、报表和手机端无同一自动下载入口。未启用开放平台接口，不处理手机叫车、签回及库存。
- **验证与边界** tests/test_hll_browser_extension.py、tests/hll_extension.cjs、tests/test_hll_workbench.py 验证重入、权限、企业、日期、分页、实付、混合状态、任务归属和重复提交。真实官网未用扩展创建任务，Chrome 和 Edge 现场下载回传及正式 CI 均待核实。
- **生效确认** 待确认。生产需重启 WMS 服务生效，并需安装匹配的扩展。停用扩展并刷新可恢复普通入口。异常退回上一整套程序，不变动历史数据。
- **集中接单补充（2026-12-30）** 原本地候选只能在安装扩展的页面点同步，不能从普通电脑提交。沿用本编号，在企业运单页、hll_relay 服务和浏览器扩展新增单进程接单。仅本机管理员启用，按发起人记账。已完成单号、日期范围和实付匹配时不再导出。有未辨明的官网记录即停，导出前持久登记批次，任务编号匹配可自动下载，缺编号保留归属确认。原导入服务锁内复核全量文件后自动新增，冲突整批停止。原文件导入、发货工作台、关联、跨越、手机、库存和签收不走新接单接口。无新增表列。
- **隔离复验和生效确认** 原基线 346 项通过。撤回接单改动后 18 项接口用例因缺少入口失败，另 1 项脚本缺失。回归包含跨账号、远程接单拒绝、重复请求、权限变化、同一时钟刻度内应答、重启后拒绝重导及整批回滚。独立 Edge 只读联调已加载并接单，停在本人验证，真实下载回传、正式 CI 与生产生效待确认。生产需重启 WMS 服务生效。

### BUG-2026-12-31-001: 货拉拉删除按钮超过全站样式上限，销售分行发货测试交期失效

- **复现** 8da8144d 的 WMS CI 52869335366 两项失败，本地隔离 hll-del-ci-base 同样 16 过、2 败。新确认按钮强制覆盖三项样式使全站计数达到 363，超过 360。销售测试按当天开单，第一行交期固定为 2026-12-30，跨日后触发正常交期校验。
- **修正与同类检查** 货拉拉保存运单页使用 button-theme.css 已有的三个按钮变量。全站 CSS 与模板由原上限测试覆盖。制造凭证 S2 仅该用例混用动态订单和这三处固定交期，改用同一天计算，两行交期仍分别早于和晚于表头。保留第二行先出库和来源行、数量断言。不改销售交期校验、库存、实际数据或其他业务入口。
- **复验** 原测试 test_wide_screen_toolbar_and_purchase_request_layout_guards、test_same_product_second_line_ships_first 和 test_hll_delete.py，另验销售交期、货拉拉与发货相邻用例、离线浏览器确认框。发布证据按目标 SHA 单独保存。
- **生效确认** 待确认。生产需重启 WMS 服务生效。未通过 CI 不切换，异常退回 .514 程序。

### BUG-2026-12-31-002: 货拉拉接单断线不恢复，客户端无法区分离线和占用

- **复现与影响** 现场 .516 中专用配置与个人浏览器独立，个人窗口登录两个网站未在专用联调页产生接单请求。专用页启用后收到心跳，刷新会重新生成接单编号。旧版请求失败即停止，服务器重启会清空内存连接，未超过超时的旧连接还会挡住新页。接单方失联时，发起方轮询可使旧任务继续有效。未能追溯早先某一次失败是否同时存在占用。受管隔离基线 hll-rc-base 330 项通过，保留用例撤回实现 hll-rc-rollback3 为 19 过、6 败。
- **模块与同类检查** 销售管理企业运单 hll-relay.js 通过原有受权限保护的接口查询接单、心跳、阶段及最近结果。hll_relay.py 区分忙碌和离线，复核管理员会话，拒绝过期任务并保持原有重叠范围防重。hll-delete.js 单独判断同步中，离线不阻断本地删除。扩展按本机管理员和企业保存启用选择，标签刷新复用本页接单标识，断线退避重连，主动停止释放。独立启动脚本校验内核与文件，避免把长参数写入桌面快捷方式。企业不符、登录失效及无法确认文件归属均停止。旧工作台、普通文件导入、销售发货、历史、移动、AI、脚本与报表不负责接单，未新增库存或发货签收写入口。
- **复验** tests/test_hll_relay.py、tests/hll_relay.cjs、tests/test_hll_browser_extension.py、tests/hll_extension.cjs，另覆盖已保存运单删除、发货、相邻销售及浏览器刷新、停止、合成订单回传。真实平台、长时间休眠、正式 CI 与部署分开核验。原批次、权限、价格和库存口径保持不变。
- **生效确认** 待确认。生产需重启 WMS 服务生效。需同步更换专用扩展，按原发布流程回退两者，不覆盖数据库。
- **19:03 实机追查** 独立 Edge 收到 start、claim，随后只读核验返回 query。使用人观察停在官网导出记录弹窗。未收到核对授权请求，未导出、下载或写生产。确切的官网弹窗控件差异待复验。原流程在查询 WMS 是否已保存之前就依赖导出记录，已存齐也会被弹窗阻断，接单端又丢失失败步骤。
- **追加修复与同类核验** 集中接单通过共享 hll-export.js 两次核对完整列表，扩展转交独立 compare 动作，只读核对已完成订单。已齐或有差异直接停止，缺单才查导出记录，再复查完整订单、授权和归属。此次比较不能批准导出，前后单号或实付变化拒绝。发起页和最近结果区分二次核对、打开、读取、关闭及记录变化。旧工作台和非集中预览保留原确认流程。无移动端、AI、打印、报表或库存写入变动。
- **追加复验** 受管 hll-rc-diagred 和 hll-rc-diagrollback 均为 139 过、同 8 项失败，hll-rc-diagfix 147 过。Chrome 离线合成回放验证已齐时两次查询且不打开记录、不导出下载，缺单时保留复核且只模拟一次导出下载。需配套扩展 1.2.1。真实官网新版复测、CI、生产生效确认均待验证。

### BUG-2026-12-31-003: 导出记录窗口关闭失败后，未取回的结果占用接单电脑

- **复现与依据** .517 显示 12 月 31 日任务在 history_close 停止，同时另一页面显示正在同步。现场可访问性树有弹窗内 Close 和弹窗外关闭，未取得具体 DOM 或复现官网点击，不能推定现场属于某一种结构。与 .517 仅版本号不同的受管基线 hll-rc-diagfinal 为 411 过。新回归 hll-rc-close-red2 在 .517 上 154 过、7 败。旧脚本只匹配 button 的英文 aria-label，且把仍占位的隐藏弹窗当作可见。服务端依赖原发起页下一次 status 才释放终态任务。
- **位置与同类排查** 企业运单及桌面工作台共用 tools/shipment_browser/hll-export.js，WebView2 和浏览器扩展在首次复查、导出前复查、等待下载三处复用关闭逻辑。仅在当前任务和唯一弹窗未变时识别唯一可见关闭控件，点击一次后验证消失。控件冲突、页面切换、未关闭均停止，保留身份、金额、归属和重复导出保护。
- **接单与数据** app/services/hll_relay.py 在失败、无单、无需导出或结果未知时立即释放任务。只给相同用户和会话保留一次性结果，最多 75 秒、64 条。不保存回传文件或授权。发起页 status 和其他用户 inspect 沿用原协议。ready 仍须发起人完成保存。企业运单删除按钮、普通文件导入、发货签收、仓库库存、移动端、AI、报表和打印未发现其他同类接单状态写入入口。
- **复验** tests/test_hll_workbench.py 覆盖图标式关闭、隐藏、歧义与点击无响应。tests/test_hll_relay.py 覆盖发起页未取结果、跨账号、旧任务和新任务并发、授权后结果未知的防重。隔离回退、最终结果和 Chrome 离线回放见本机验收回执。
- **真实官网复核与根因查明（2026-12-31 续）** 在独立 Edge 159 对真实货拉拉官网「导出记录」弹窗做主世界 React Fiber 与官网前端脚本只读诊断，查明四项真实根因：① 官网公共弹窗组件（`umi.js`）将关闭回调 `onClickCloseBtn` 绑定在自定义 `closeIcon` 的内层 `<svg>` 上，外层 `button.ant-modal-close` 的 `onCancel` 未关闭弹窗，导致对 `button` 调用 `.click()` 不经过 `<svg>` 而不触发关闭；② 点击「导出」后官网先弹出「数据处理中... 稍后请在【导出记录】中下载。」提示框，旧 `dialog()` 仅按包含「导出记录」匹配，点击「查看导出记录」后误命中正在退场的提示框而抛错中止；③ 官网「导出记录」表头仅「导出时间、状态、操作」且 `rowKey` 为 `createdAt-index`，提示框亦无任务编号，旧 `task.ownerVerified = Boolean(receipt)` 会导致集中接单无编号时一律停止；④ 官网「下载」按钮调用 `window.open(fileUrl)`，集中接单无用户手势时会被 Edge 弹窗拦截器静默拦截。
- **二次修复与同类排查** `tools/shipment_browser/hll-export.js`：① `close(d)` 在已核验唯一关闭控件内查唯一可见 `<svg>`，核验归属后派发可冒泡 `MouseEvent('click', {bubbles:true, cancelable:true, composed:true})`（同时兼容内层 `<svg>` 与外层 `button` 绑定，无 `<svg>` 回退 `control.click()`，多 `<svg>` 歧义停止）；② `dialog()` 精确限定同时含「导出记录、导出时间、状态」；③ 仅集中接单（`relay`）且官网无任务编号列时，须同时满足导出前记录为 0、导出后全表仅 1 条新记录、位于点击时间窗内且下载前后不变，再由 WMS 写锁内逐单校验企业、日期、全量单号与逐单实付分值（单机模式无编号仍保留人工确认）。`tools/hll_browser/open-excel.js`、`portal.js`、`manifest.json`、`package.py`、`start-relay.ps1`：仅在 `task.download()` 同步窗口内将严格匹配 `oimg.huolala.cn/excel/YYYYMMDD/*.xlsx` 的 `window.open` 转为无 Cookie `GET` 供 `webRequest` 捕获并立刻恢复原 `window.open`，不新增扩展权限。全仓库检索 `ant-modal-close`、`history_close`、`hll-export.js` 确认仅扩展打包与桌面工作台复用同一脚本，无其他同类入口。
- **真实官网与隔离复验** 打包扩展在真实官网 `ISOLATED` world 连续 2 轮自动打开并关闭「导出记录」均 100% 通过（`remainingDialogs: 0, domDialogs: 0, interactive: true`）；真实官网 `2026-12-31` 导出文件经 `open-excel.js` + `webRequest` 捕获通过（`matchInit/matchTab/matchUrl/startsPK` 全真，5678 字节），经隔离 WMS 解析核对实付 70.61 元一致并成功入库；普通无扩展客户端重复同步 `2026-12-31` 返回 `current`（0 重导、0 重复入库），失败/停止后按钮及另一无扩展账号均立即恢复在线可用。另查明官网导出记录缓存 24 小时且无删除按钮，现有 `hll_relay.py` 的 `prior != 0` 门禁保留原测试断言，待使用人确认是否放宽 24 小时内多日期连续同步口径。受管隔离回退及 20 模块相邻回归见本地验证记录。
- **2027-01-01 复审加固与同日多日期同步** 依据复审与使用人拍板完成五项修正：① 清理 `hll-export.js` 第 51–56 行残留合并冲突标记；② 导出归属时间上限在「查看导出记录」提示框出现瞬间锁定 `submitted`（固定窗口 `[since-5000, submitted+5000]`），不再随轮询等待延长；③ `open-excel.js` 拦截 `window.open` 后不再发起多余 `fetch`，改为同页 `postMessage` 交由 `portal.js` → `worker.js` 执行唯一一次无 Cookie `GET`（并与 `webRequest` 互斥），彻底避免一次性下载链接第二次读取失败；④ 支持同日多次同步不同日期：已完成历史导出不阻止新同步，存在处理中/未知状态导出记录（`blockingPrior > 0`）或重叠未解决批次仍拦截，归属校验通过 `addedRows` 证明导出前全部历史行原封不动且全表仅新增 1 条位于固定提交窗内的新记录，入库仍经 WMS 写锁逐单核对单号、企业、日期与实付金额；⑤ `start-relay.ps1` 仅对专用接单 Edge 窗口附加 `--no-proxy-server`（不改系统代理），解决实测中本机全局代理掐断 `oimg.huolala.cn`（`net::ERR_CONNECTION_CLOSED`）问题。受管隔离回归 `hll-rc-final-588db2ac`（20 模块 438 项全过、0 失败 0 错误 0 跳过）；真实货拉拉官网 + 隔离 WMS 全自动端到端实测连续通过：无扩展客户端 `sales1` 同步 `2026-12-29`（单次 GET 下载、新增 1 单实付 317.45 元）→ 重复同步 `2026-12-29`（`compare:current`，0 重导 0 重复入库）→ 同日再同步 `2026-12-31`（单次 GET 下载、新增 1 单实付 70.61 元），全程 0 控制台报错且其他无扩展账号即时可见在线可用。
- **生效确认** 待确认。以最终目标提交（2027.01.2，严格第一父链线性提交）完整受管回归、真实官网复验、三工作流 CI 全绿及生产封存切换验收为准。生产需重启 WMS 服务生效，并同步更新服务器专用扩展 1.2.2。回退两端程序，不还原或覆盖业务记录。

## （新发现）制造业务复审（2026-12-30，本地修复待验收）

### BUG-2026-12-30-501: 销售订单同料不同行交期在转工单时合并

- **触发与根因** WMS-A01。销售详情将统一完工日预填为单头日期，工作单路由又用单头作默认日期。合成三行 30、20、50 件，晚到的 50 份料被提前计入供给。
- **修复及同类排查** sales_order_detail.html、work_order.py 保留显式统一改期，其余按来源行交期、单头顺序取值。后行日期错误整批回滚。核对销售、混合、工单试算日期入口，未改变抵扣规则。
- **回归** tests/test_fix9_delivery_dates.py，同料三行默认缺 50，人工晚排缺 0，缺日期、清空、非法日期和重新办理。
- **相邻用例** 2026-12-31 在未修复基线复现原制造凭证案例因默认系统日期超过 12 月 30 日首行交期而被拒绝。固定该样本订单日，增加两行持久交期断言，保留先发第二行断言，不改业务日期限制。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。生产需重启 WMS 服务生效。

### BUG-2026-12-30-502: 单据取锁失败时提示已提交

- **触发与根因** WMS-A02。未能取得行与确认已改变状态均返回失败，部分业务入口未区分两者，导致写锁竞争时称已提交，实际仍为待办。
- **修复及同类排查** stock_primitives.py 统一未锁定文案。核对入出库、调拨、盘点、调整、领料、售后、委外、手机完成及反向入口。未取得记录时提示本次未办理、刷新核对重试，已查明状态变化保留防重。无库存算法或锁策略调整。
- **回归** tests/test_fix9_stock.py，两个 SQLite 连接对入库、领料出库、调拨持锁，核对失败后状态和流水不变，释放后只办一次。其余同类入口按相邻模块核验，未逐一实测竞争。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。

### BUG-2026-12-30-503: 入出库导出只有单头备注

- **触发与根因** WMS-A03。导出读取单头，未传递每行说明。打印已按行读取。
- **修复及同类排查** in_order.py、out_order.py、export.py 核对入出库详情、列表及勾选导出。保留备注，分列导出明细备注，勾选入库无行备注时保留原列数。沿用表格文本保护及价格权限，打印逻辑不变。
- **回归** tests/test_fix9_remarks.py，五个入口分别开价、关价，逐列读取工作簿，核对同料不同备注与空值。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。

### BUG-2026-12-30-504: 仅退料期间把期前用料表的其他材料计作节料

- **触发与根因** WMS-A04。报表为追溯退料纳入期前领料单，在过滤日期之前累计整张计划。
- **修复及同类排查** requisition_variance_report.py 将计划限定于本期领料，期前来源仍用于退料匹配。核查工单快照、普通 BOM 和工程版本，查询、Excel 和打印复用同一计算。
- **回归** tests/test_fix9_stock.py，前日领三种料，当日仅退一种。普通与工程工单分别核对本日和两日汇总、反提交及重办。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。

### BUG-2026-12-30-505: 样例建档直接写入无分仓流水的库存

- **触发与根因** WMS-A05。仅在显式启用样例、空物料且有基础档时，原七种样例合计总账 6200，仓库和库位均无依据。
- **修复及同类排查** run_server.py 初始化仅建零库存物料，期初建账沿用人工选择仓库及开账流程。核对安装脚本、便携库和显式服务入口，默认关闭不变。不改历史、无生产启用结论。
- **回归** tests/test_fix9_stock.py，四仓开关库位，逐项检查七料总账、仓库、流水、库位、重跑及已有物料保护。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。

### BUG-2026-12-30-506: 缺少供应商等主档时样例初始化中断

- **触发与根因** WMS-A06。样例供应商缺少必填编码。分类和单位同类建档路径一起核对。
- **修复及同类排查** run_server.py 优先复用原主档，缺档才提供样例编码，写入异常整批回滚并重新抛出。样例不填虚构联系电话。
- **回归** tests/test_fix9_stock.py，已有主档、无供应商、空主档及模拟物料写入失败后检查残留。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。

### BUG-2026-12-30-507: 整单导入入库明细丢失备注

- **触发与根因** WMS-A07。三类入库读取首行备注到单头，创建后续明细时漏写行备注。
- **修复及同类排查** batch_import.py、batch_import.html 兼容原备注列，首行仍兼作单头，每行分别保存。提供明细备注列时区分头行并检查单头冲突。in_order.py、out_order.py 追加明细优先使用明细列，保留原单头。
- **回归** tests/test_fix9_remarks、test_fix9_remarks_detail.py，三入两出、首行空白、双列换序、冲突拒绝、千行逐行读取和零过账。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。生产需重启 WMS 服务生效。

### BUG-2026-12-30-508: 同一物料的独立送货明细被合并

- **触发与根因** WMS-B01。文本抽取按物料去重，GS-068 和 GS-077 每份少留一行 500 个。
- **修复及同类排查** AI-C07-FIX-MESSAGE-20261230-001。message_extraction.py 按原始行保留数量，沿用明确复述识别。OCR 原文与结构化明细间核对相同证据，不消掉同一来源独立行。保留人工确认，不自动过账。
- **回归** tests/test_fix9_ai_messages.py，重复及不同数量、明确复述、模拟图片结构化结果、普通和流式请求核对待确认单。未调用真实外部模型。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。

### BUG-2026-12-30-509: 时间词将领料或客户发货改判为入库

- **触发与根因** WMS-B02。时间提示先于明确动作判定，导致领料或给客户发货误进入库方向。
- **修复及同类排查** AI-C07-FIX-MESSAGE-20261230-001。constants.py、message_extraction.py、extractor.py、delivery_matcher.py 统一方向判断，冲突不自动猜入库，保留供应商通知规则。无新增权限。
- **回归** tests/test_fix9_ai_messages.py，领料、客户发货、供应商通知、调拨、盘点，以及表头和名称中含动作词的情况。
- **生效确认** 待确认。基线 95dfc0f8f，隔离验证与正式 CI、现场验收分开记录。

### BUG-2026-12-30-510: AI 调拨按完整仓名确认后，待办写入另两仓

- **触发与根因** WMS-A08。原料仓 WH01 和成品仓 WH02 与另外两仓的编码“原料”“成品”并存。文本提取去掉“仓”后，将短串当成其他仓的编码；无匹配时子串查找还可能接受编码前缀。
- **修复及同类排查** AI-C10-FIX-TRANSFER-20261230-001。warehouse_match.py 完整提取两端，按唯一名称或编码精确匹配。stock_drafts.py 在建稿事务内复核双方 ID。停用、重名、同仓、名称未知均不得创建待办。核对确认路由、confirmed_draft.py、AI 意图分发及应用层兼容导入。其他单据的通用匹配、手工调拨、库存过账、既有草稿不变。
- **回归** tests/test_ai_transfer_destination.py，合成四仓原料 12、丙仓 5。仓管从确认接口提交，核对正反向、完整名称、裸编码、编码加后缀、双栏、拒绝分支和重试。逐次查草稿两端及数量，库存总数 17、原两条流水和库位不变。
- **双栏补验** 2026-12-31 在首次修复上复现 5 例仓名截断误建待办。confirmed_draft.py 单独传入原文，不把追加的物料摘要当作末栏仓名。双栏按整个单元格读取，保留括号和空格，完整名称不存在时拒绝建单。
- **生效确认** 待确认。隔离基线 95dfc0f8f，未部署。上线前逐单核对 AI 调拨待办的调入、调出仓库，不改写历史单据。

### BUG-2026-12-31-501: 重新启动后补回旧仓库并覆盖分类

- **触发与根因** B10。同版初始化按默认名称补行，并重设已有分类父节点。
- **修复及同类排查** master_defaults 仅对空仓集合执行默认初始化，保留显式导入的仓名与已有分类。核对安装和重启路径。
- **回归** test_audit30_masters.py 改名后四仓及层级不变。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-520: 制造整改版销售列、其他入库样式与库存接口回归

- **触发与根因** 573b08d64 的 WMS CI 3159 有 5 项失败。销售复制夹具仍定位单参数函数，列检查仍为 15 列。其他入库新增和查看加载不同样式，新增两条强制规则使全站达到 362 条。锁单失败文案混入历史库存原语导出表。
- **修复及同类排查** 核对复制、模板、粘贴及列配置的消费方，按真实签名执行复制，逐列断言原 15 列和行交期。两页共用宽度变量，其他单据保留原默认值，保留全站 360 条上限。9 个路由和 4 个服务显式导入锁失败文案，无通配调用，恢复原有库存接口清单，不改加锁和过账。
- **回归** test_document_copy_context_runtime、test_frontend_document_unification、test_frontend_polish_20261208、test_card8_stock_primitives_runtime_regression。隔离 Edge 在 1366 和 1920 下对照 19 个共用字段，修正后位置和宽度差异均为 0。
- **生效确认** 待确认。目标提交以正式 CI 和切换记录为准。生产需重启 WMS 服务生效。

### BUG-2026-12-31-519: 其他入库新增与查看明细位置不同

- **触发与根因** D04-15。两个控制器的列宽下限不同，查看多标签列，浏览器自动分配余宽。
- **修复及同类排查** app.js 对其他入库共用一组默认宽度，document-sheet.css 避免余宽重分配，仍优先同账号已保存的设置。未变更其他类型的专属列。
- **回归** test_field_settings_reset_runtime.py 新增、查看、拖动后共享。离线 Edge 在 1366 和 1920 各核对 19 个字段。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-514: 仓库月报缺价后看不到已核小计

- **触发与根因** B03。明细已算出可核部分，但列清单和汇总未提供。
- **修复及同类排查** warehouse_monthly_report 增加收发已核金额及待核数量，未知合计保持空值，关价过滤汇总和明细，委外参考估值仍单列。
- **回归** test_bug_2026_10_26_003_monthly_report.py、test_monthly_price_visibility_20261202.py 核对混合缺价与零价、下载、打印和开关价。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-515: 工单与 MRP 选料失败静默关闭

- **触发与根因** B11。异步查询失败仅隐藏下拉列表。
- **修复及同类排查** 共用 document-material-picker 区分无结果、网络、服务、权限失败，失效请求不再显示，保留输入支持重试。
- **回归** test_audit30_flow.py 三类失败及重试。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-516: 销售单查看未复用栏目宽度

- **触发与根因** B13。查看模板只初始化只读表格。
- **修复及同类排查** sales_order_detail 装载新增修改共用控制器，沿用账号隔离设置。
- **回归** test_audit30_flow.py 验证实际销售单加载控制器，拖动复验另列。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-517: 手机领料缺货后待确认卡无法更正数量

- **触发与根因** B14。待确认卡只有确认动作。
- **修复及同类排查** mobile_scan 仅待确认领料提供操作，按仓重读原单和版本，沿用明细接口一次改一行，再刷新后人工确认。
- **回归** test_scan_pending_correction.py 两行 4+2 缺货、改为 3+2、旧版本拒绝、重发只扣一次。真机待验。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-518: 生产角色能看见无权使用的采购申请打印入口

- **触发与根因** B18。共用宏未校验注册表角色。
- **修复及同类排查** 模板宏和通用路由复用打印注册表，采购订单继续采用专有判权，保留后端拒绝。
- **回归** test_audit30_flow.py、test_document_print_flow.py 检查按钮、网页跳转、接口拒绝和可打印角色。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-512: 部分到货承诺遮住未改期逾期量

- **触发与根因** B16。整行按承诺日替换原交期。
- **修复及同类排查** 列表、首页筛选和选单按目的仓兑现量拆分，复用采购报表和 MRP 的剩余承诺算法。
- **回归** test_purchase_fulfillment_20261210.py 采购 100 实收 80 承诺 8 逾期 12。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-513: 采购选单舍入尾量

- **触发与根因** B17。选单 SQL、响应及预填使用两位精度。
- **修复及同类排查** 四位读取原剩余量，入库选单按原量预填，仅来源尾量保留，价格、新录和超收限制不变。
- **回归** test_purchase_fulfillment_20261210.py 覆盖 0.004、1.235 和 1.1265。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-507: 分次转采购单误提示改量

- **触发与根因** LOCAL-01。余量恰为两位时漏判来源精度。
- **修复及同类排查** purchase_request_detail 同时判断原量和余量，维持新录两位。
- **回归** test_purchase_request_detail_transport_runtime.py 2.2345 余 1.23 再转 1.126。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-508: 销售粘贴漏舍入预告

- **触发与根因** B04。粘贴按钮绕过精度预览。
- **修复及同类排查** sales-order-shared.js 预检、先验设备，确认后再填行，取消保留原表。
- **回归** test_sales_material_entry_runtime.py 确认与取消。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-509: 销售空价预览为零

- **触发与根因** B05。新增表按零汇总空价，与服务端物料默认值不一致。
- **修复及同类排查** 新增与修改单核对空价默认、显式零价保留，价格权限依旧由服务端复核。
- **回归** test_sales_material_entry_runtime.py 两页预览 250、0、39.90。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-510: 销售粘贴缺码行未提示

- **触发与根因** B06。按钮未识别半填行并报告原行。
- **修复及同类排查** 新增和修改复用预检，显示缺码行并保持数据待补。
- **回归** test_sales_material_entry_runtime.py 第 51 行补齐后核对 101 行。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-511: 销售粘贴列映射漏行交期

- **触发与根因** B07。共用列配置缺少可编辑日期。
- **修复及同类排查** 两页注册日期列，按钮兼容七列、完整十列，批量合计只算一次。
- **回归** test_sales_material_entry_runtime.py 核对 101、500、1000 行。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-502: 销售订单错误日期放宽查询范围

- **触发与根因** A09。列表和导出忽略解析失败的边界。
- **修复及同类排查** sales.py 两个入口复用日期校验，非法参数无数据返回。
- **回归** test_audit30_masters.py 列表及 Excel 均拒绝非法日期。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-503: 发货信息翻单漏日期

- **触发与根因** B09。通用浏览器忽略发货筛选的 start 和 end。
- **修复及同类排查** document-browse.js 仅在发货单中保留这两个字段。
- **回归** frontend_continuous_browse.cjs 校验实际导航请求。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-504: 委外草稿更换来源后丢失手选仓

- **触发与根因** B15。与初始仓相同时未入草稿，来源恢复重新选仓。
- **修复及同类排查** document-draft-autosave.js 在恢复来源后校验并恢复仓库，发料收货共用。
- **回归** test_draft_restore_references.py 两个方向还原仓库。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-505: 扫码换料时旧选项可被继续使用

- **触发与根因** B08。编码已改但旧匹配仍有效。
- **修复及同类排查** mobile_scan.html 在键入或查码时失效旧选项并核对物料。
- **回归** test_audit30_mobile.py 验证查询期间不可串料，真机待验。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。

### BUG-2026-12-31-506: 工单核料采用首个模糊候选

- **触发与根因** B12。查无精确编码时回退到第一条。
- **修复及同类排查** mobile-requisition.js 去除首条兜底，保留精确匹配。
- **回归** test_audit30_mobile.py 模糊结果不能计入核料。
- **生效确认** 待确认。隔离验证，正式 CI 和现场待验。生产需重启 WMS 服务生效。
