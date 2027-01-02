# 制造业务管理系统

Manufacturing Operations System

**销售 · 采购 · 生产 · 仓储**

[下载制造业务管理系统](https://gd2026.top/download)（Windows 64 位安装包和 Android 扫码应用）。首次使用请先安装电脑版，再用手机连接电脑上已启动的 WMS 服务。

**Android 扫码建档**　选好仓库后点「相机扫码」，也可选相册或点「使用扫码枪」后扫描并回车。已建档的物料可直接查看库存或继续扫码。若提示待核对，请先对照包装和档案，再决定是否绑定。新增时核对名称、型号、分类、单位及预计编码，确认后保存。序列号和生产日期可在「识别详情」查看，扫描记录在右上角。

**施耐德外盒扫码**　手机网页和新版 Android 在“查库存”选仓后扫商品条码。内部物料编码优先。外盒码由服务端目录查出订货号，在施耐德档案的“规格型号”栏中查找完整订货号（可单填，也可用空白或括号与其他内容分隔）。名称和技术规格不参与匹配。仅唯一命中启用档案时带出库存。未匹配、停用或重复时只提示核对，不建档、不换算箱数、不记账。目录未收录的条码不能自动识别。

**全品牌智能扫码建档与品牌条码管理**　登录后从手机首页「扫码建档」、物料管理「扫码新增」或电脑端基础资料「品牌条码管理」（`/brand_barcodes`）进入。所有品牌共用同一扫码入口，不要求扫码前选品牌。Android 与手机网页共用 `/mobile/api/enroll/` 接口，按「已绑定条码 → 本地多品牌产品目录（含施耐德内置目录） → 厂家官方结构化码 → 已授权云端接口 → AI 标签识别 → 人工核对」顺序识别，自动过滤批次、序列号与防伪码。同一品牌唯一产品标识全系统禁止重复建档，不同品牌同型号独立共存；低压电器（正泰/德力西等）关键参数不完整时禁止建档。新建物料按现有分类规则自动编码、初始库存为零且不生成入库单。电脑端提供品牌别名与识别规则配置、多格式产品目录导入（Excel/CSV/JSON/XML/PDF，与正式物料严格分离）、原厂条码库、历史物料只读查重与 Excel 报告导出、待确认/冲突队列及操作日志。

升级前备份。通过 `scripts/upgrade_schema.py` 纯增量增建 `brand_master`、`brand_product_catalog`、`material_brand_identity`、`material_barcode_binding`、`brand_barcode_conflict`、`brand_catalog_import_log`，完整保留原有 `manufacturer_reference`、`manufacturer_barcode`、`material_enrollment_receipt` 与历史施耐德绑定，不改写旧物料。

管理员用[施耐德波兰目录](https://www.se.com/pl/pl/download/document/Cennik_SE/)和[荷兰目录](https://www.se.com/nl/en/download/document/NL-Pricelist-20260701/)离线生成索引，运行 `python scripts/build_schneider_catalog.py pl.xlsm nl.xlsx schneider_gtin.json.gz`。可追加 `--logistics LDF.xlsx` 合并厂商物流表（Sheet1，A 列 Material、D 列 EAN/UPC）。核对后将生成文件放到服务端 Flask 实例目录（通常为 `app/instance/`），更新时整体替换。原表和索引不提交到仓库。扫描时无需外网，不上传物料资料。

本系统用于管理从销售接单、采购收货、生产领料到成品入库和销售发货的业务。仓储模块、手机仓库工作台和 Android 应用沿用 WMS 名称。

电脑首页的快捷入口按角色显示。当前待办集中展示未完成单据、采购收货和库存预警，可直接打开对应清单。今日入库和今日领料可按默认仓下钻，最近单据跳过已列在待办明细中的记录。

手机网页版入口为 `/mobile`，App 显示名、H5 页头及网页标题统一为“WMS”。手机直接登录且未指定返回页面时进入该工作台；`/?desktop=1` 显式保留电脑版。采用与原生 App 一致的「首页、入库、出库、查库存、我的」导航和紧凑功能卡。支持浏览器摄像头扫码、拍照识物及手工录入；摄像头取流需安全连接并取得用户许可。现有草稿确认、盘点单、权限、幂等及库存口径不变，未新增离线补传。详细范围与精确目标 CI 见[H5 界面统一记录](docs/audit/2026-11-15-h5-native-interface.md)。本批模板需生产重启 WMS 服务后生效，尚未执行生产操作。

Android 新版“WMS”和旧版“WMS扫码”可并存，草稿与离线队列不会跨应用迁移。3.10.17（143）和 3.10.18（144）本地候选采用手动更新，在“我的 → 版本”点“检查更新”下载可用新版，再点“安装更新”。两版暂不分发，已装旧版仍沿用原更新方式。详见[手机端更新说明](docs/audit/2026-11-14-android-app-update.md)。

网页新建单据在响应丢失后重试会返回首次保存结果，避免同一次请求重复建单；按 ID 编辑及疑似重复提醒保留，详见[网页新建单据重试保护](docs/WEB_DOCUMENT_IDEMPOTENCY.md)（2026-11-03）。

两人编辑同一张入库、出库等核心单据网页时，旧页面保存会提示“单据已被其他操作更新”，并保留输入；请先保留修改内容，刷新核对后再保存。保护范围为本批列明的单据编辑链路，未携带版本信息的旧接口客户端仍沿用原协议；部署及验收状态见[核心业务与双账号可靠性改善记录](docs/audit/2026-11-04-imp02-core-reliability.md)（2026-11-04）。

单据统一使用“打印 → 选择 Excel 模板 → 预览并打印 → 打印”流程，无需先下载文件。覆盖采购、入出库、售后、调拨、盘点、调整、领料申请、委外、BOM和期初库存；预览与下载采用同一份填好数据的文件。产品入库保留专用每页20行版式。复杂公式、图表或不能可靠呈现的布局会阻止浏览器打印，并提示改用Excel文件或调整模板。见[统一单据打印说明](docs/audit/2026-11-07-document-print-unification.md)（2026-11-07）。

物料标签默认采用90×50毫米“左侧名称、规格＋右侧编号和二维码”版式，不显示品牌，编号位于二维码上方，三项文字统一14pt加粗，支持换行（2026-11-09）。微信打开实时物料详情，更新后的安卓App和WMS网页使用同一码办理出入库、查库存和盘点。打印前确认二维码网址可由手机访问，详见[物料二维码标签说明](docs/MATERIAL_QR_LABEL.md)（2026-10-29）。

入库、出库的疑似重复提醒仅在同日同往来方且数量、单价、仓库及其他关键字段和全部明细一致时触发；异常弹窗“确认提交”后直接继续完成，详见[重复单据提醒](docs/DOCUMENT_DUPLICATE_WARNING.md)（2026-11-02）。

库存与数量显示统一去除浮点尾差，例如`0.3999999999999999`显示为`0.4`；保留原有四位数量输入，不改写库存或流水。详见[库存与数量显示说明](docs/QUANTITY_DISPLAY.md)（2026-10-30）。

Android App 的“查库存”保留选仓，打开和清空搜索时不显示库存记录。扫码查看单个物料，输入名称、编码或规格可搜索。留空点放大镜可查看所选仓库的列表。

Android 3.10.24 起，“查库存”扫码后默认用手机中文语音播报所选仓库的数量和单位。点右上角“播报开 / 播报关”切换，手机会记住选择。手动查询不播报。离线缓存只提示核对，不朗读旧数量。手机没有可用的中文语音引擎时仍可看屏幕结果。

手机网页“查询库存”须先选择仓库，默认带入已配置的默认仓库；切仓会清除旧结果并重新查询。库存查询使用 `/mobile/api/stock_lookup`，缺失、无效或停用仓库返回400；`/mobile/api/material_lookup`保留既有物料档案/选料用途，不能作为未选仓库的库存查询。拍照识物匹配后仍须查询当前仓库存，不据识别候选的全局库存做判断。

> 最近校订：2026-10-23。补充生产领料库位、继续新增及系统设置初始化的使用说明；具体版本、测试与生产生效记录以当前代码和对应证据为准。
> 当前重点：使用 Flask 构建的制造业务管理系统，支持登记物料出入库，优先改善界面和录单效率；2026-11-04确认两人各用独立账号，须核对权限与并发边界；支持拍照识别、草稿生成及移动扫码。

## 系统定位

销售、采购、生产和仓储人员使用独立账号，按权限办理业务。仓储模块 WMS 支持物料登记、出入库、盘点、打印和报表，可配合 AI 单据识别（照片或截图生成草稿）与 Android 扫码应用使用。AI 默认只创建和检查草稿，完成、审核、作废、删除等高风险操作须由人工执行或获得用户对具体操作的明确授权（详见 [`AI_PERMISSION_MATRIX.md`](./AI_PERMISSION_MATRIX.md)）。

库存健康度和两类补货分析每页显示 200 条，可翻页查看全部明细；健康度汇总覆盖全部物料，补货汇总覆盖当前筛选范围。健康度及周转分析的 CSV 导出包含筛选后的全部记录，不受当前页限制。打印工作站超过 5 分钟没有心跳时显示离线；更新独立打印代理请从打印工作台重新下载部署包，以修复中文打印机名称编码。

Git 部署的一键代码更新使用根目录 `update_from_github.bat`；预检失败不停止服务，启动失败返回非零并报告旧代码/服务恢复结果。依赖升级需要独立维护，详见[一键更新操作说明](docs/UPDATE_FROM_GITHUB.md)。

覆盖安装失败会保留已有业务目录和快捷方式，已有数据库只读校验后跳过初始化；处理方式见[安装失败数据保留说明](docs/INSTALLATION_FAILURE_RECOVERY.md)。

入库明细可按档案规格找料。两段尺寸如 `10*50`、`10x50`、`10×50` 可互搜；三段尺寸如 `100*50*3` 与 `3*50*100` 可正反向互搜。候选显示档案原规格，有多个料号时可按名称、品牌和编码选择。

采购入库录单时，在 Excel 或 WPS 复制「物料编码、数量」两列，有单价权限且单价列可见时可再带上「单价」。点空白明细行的物料编码格，按 Ctrl+V。复制时带上这些表头可以调换列序。已有内容或关联采购订单的行不会被这次批量录入覆盖。

物料、数量或单价有误时，「核对采购入库明细」会保留全部明细和原文。按源行和单据行核对，直接修改红框里的值，按 Enter 跳到下一处错误。点「重新校验并填入」，全部通过才会整批填入。按 Esc 取消会丢弃临时修改，单据保持原样。填入后、保存前可按 Ctrl+Z 撤销，按 Ctrl+Y 恢复。

桌面采购入库、普通领料、工单领料和盘点的可编辑录单页支持数量整列粘贴。先核对明细顺序，在第一条目标物料的数量格按 Ctrl+V。每个单元格对应一行，盘点空白表示未盘、零表示确认盘空；入库和领料数量须为正数。如遇多列、无物料行或无效数量，整次粘贴可修正后重试。

普通领料、其他出库草稿详情支持整批粘贴物料，全部校验通过后一次保存；格式、权限和来源限制见[出库草稿批量粘贴说明](docs/OUTBOUND_BATCH_PASTE.md)。

普通领料新增/草稿编辑页的「保存」按钮在本单保存并完成成功后，直接进入新单号、当天日期和空白明细的领料单。完成失败或需要确认时进入已保存单据详情核对，由人工决定后续操作。

生产领料启用库位管理后，新增、编辑须填写库位；切换仓库时清空原库位，避免串用。表单和列表的“完成并新增”均携带仓库、库位等表头信息，新单仍须人工核对。关闭库位管理时不显示该输入框，编辑保留历史库位；系统不自动生成默认库位，也不因此开启库位管理。

入库列表的「批量导出」下载所选单据的 Excel；「打印已选（单张）」当前限选一张，多张合并打印暂未支持，见[入库列表导出与打印说明](docs/INBOUND_LIST_EXPORT_PRINT.md)。

网页业务初始化默认关闭，仅在明确设置 `WMS_ALLOW_BUSINESS_INIT=1` 的维护窗口开放。执行必须携带绑定数据内容与清理选项的有效预览凭证；数据变化会拒绝执行，删除前必须完成完整数据库备份校验，清理与参数恢复统一提交，历史审计保留。账号与密码保留，系统参数重置为默认值；失败后重新预览，执行结果不确定时先核对审计和备份。上线误操作的停机、隔离恢复及核对步骤见[业务初始化与恢复](docs/INITIALIZATION_RECOVERY.md)。

## 开发与发布规则

以 [AGENTS.md](AGENTS.md) 和 [DEVELOPMENT_RULES.md](DEVELOPMENT_RULES.md) 为准，以下仅作入口说明：

CI 对经过验证基线上的白名单文档改动执行轻量检查；代码、规则及未知范围仍跑全量。推送核验远端基线，发布核验目标 SHA，具体边界和命令见[CI 分级验证操作说明](docs/CI_VALIDATION_POLICY.md)。

1. 所有修改直接在 main 工作，按 atomic action 独立提交和推送；禁止新建工作分支。
2. 开工前确认 main 上 `Android APK Build`、`WMS AI Verification`、`WMS CI` 的最近一次运行全部成功。运行中、失败或尚未核实均不放行；异常时按 AGENTS 的查询失败处理规则取得实际证据。
3. 代码修改先查既有能力、BUG台账和相关测试；遵守A1–A14及R1–R8，按受影响范围执行模块、相邻及全量回归。模板/路由变更须用隔离库做HTTP冒烟。
4. 每个atomic action推送后核对实际远端SHA并验收CI。代码已推送、测试通过、生产已部署是三种不同状态，不得混报。
5. 纯文档修订核对事实、命令、链接及对应契约测试；修改AGENTS本身单独commit/push，并注明规则修订日期。

每次克隆后启用钩子：

```bash
bash .githooks/install-hooks.sh
python scripts/check_hooks_installed.py
```

Windows未配置bash命令时可调用Git for Windows的bash，或使用等效配置 `git config core.hooksPath .githooks` 后验证。安装脚本还会检查钩子可执行权限。

| 层级 | 实际作用 |
|---|---|
| pre-commit | 涉及app/scripts代码时检查A1–A14及非GET原生fetch；按规则区分新增行、白名单和豁免 |
| pre-push | 检查main分支策略及Windows发行版本；各任务可独立推送，不因其他任务CI未完成而阻塞；API写入仍须遵守相同规则 |
| GitHub Actions | 普通lint、A11全量、A8/A9/A10/A13/A14存量棘轮、安全扫描、隔离测试、业务冒烟及AI/Android验证 |

CI入口：

```powershell
python scripts/check_ci_green.py --target-sha <本任务实际推送的完整40位SHA> --json
```

2026-11-13 起允许多个任务同时开发、提交、推送并各自验收固定目标 SHA；一个任务的 CI 等待或失败不阻塞其他任务，文件归属及共享 Git 操作须协调。无参数检查查看实时远端 main，不代替各任务的目标验收。匿名 API 可能限流；HTTP403只表示未核实，可用连接器/Actions页面补证，不能当作已通过。三个必需工作流有每日定时触发，Android还受push路径过滤；并非每次文档提交都新建Android构建。具体规则见 [CI验证说明](docs/CI_VALIDATION_POLICY.md)。GitHub分支保护与规则集以现场核验为准。

## 主要功能

- 基础资料：物料、分类、单位、供应商、客户、仓库、库位、员工、部门、合同/工程档案。
- 库存管理：库存查询（仓库必填、仓库级口径）、库位库存、库存流水、两级库存预警（最低库存/安全库存）、期初库存（多明细行汇总，ARCH-OS-DOC-01）、库存台账。管理员和仓管可从「库存管理 → 报表 → 呆滞料分析报表」查询各物料的呆滞天数和标记。同一菜单中的「库存周转率报表」按仓库及完整自然月统计，支持按物料或分类（含下级）筛选。周转率为本期发出数量除以期初、期末的平均库存数量。查询时可选填统一标准天数，差异为实际周转天数减标准天数。
- 报表栏目设置（2026-12-21）：在「表头」调整筛选字段，在「明细」调整结果列。可改显示名称、显隐和顺序，必选条件不可隐藏。隐藏条件仍参与查询，取消筛选请先清空对应值。同页多张表共用筛选布局，明细各自保存。偏好按账号和角色保存在当前浏览器，「恢复默认」只重置当前页签，点「确定」后生效。分组表保留明细固定顺序。
- 库存报表：多仓环境仅列出所选仓库有库存记录的物料；本仓已归零的物料默认保留，勾选“库存等于0不显示”可隐藏。查询、汇总、导出和打印使用同一仓库范围。
- 全部入库明细报表：明细包含合同编号、工程名称，可分别或组合输入关键字筛选；以明细行信息为准，旧行未记录时兼容单据表头，显式清空的行保持空白。查询、合计、Excel 导出及标准清单打印使用相同条件。
- 出入库汇总默认[按物料查看收发存](http://127.0.0.1:8080/report/view/summary)：期初、本期入库、本期出库和期末结存，按单位分别合计，可点击物料联查台账。页面可切换原按日期汇总。[统计口径与接口](docs/REPORT_MATERIAL_MOVEMENT.md)。
- [仓库月报](http://127.0.0.1:8080/report/view/warehouse_monthly)：按自然月和单据业务日期统计本仓物料收发存，跨月结存连续；总览显示首月期初、期间收发及末月结存，按单位分别合计。[月报口径](docs/REPORT_WAREHOUSE_MONTHLY.md)。
- 入库管理：采购入库、产品入库、其他入库、销售退货入库和入库单打印。采购入库可手工录入，采购订单是可选来源。
- 其他入库单明细和单张导出在物料编码后显示「存放库位」。该列只读，取物料档案当前值，未设置时留空。历史单据也显示当前值，不代表入库时的实际库位。
- 出库管理：领料单、其他出库、销售出库、售后出库、采购退货出库和出库单打印。
- 盘点管理：库存盘点、扫码盘点、盘点差异处理。管理员和仓管可在「库存管理 → 库存调整」查看盘点生成的调整草稿，按仓库筛选后可用盘点单号搜索。开启和关闭库位管理时均可使用该入口。
- 库内业务：调拨单、调整单、库存扣减和库存增加流水。
- 批次号默认停用。管理员可在「系统设置 → 库存参数」打开「启用批次管理」，在入库单和销售订单按需登记批次号。停用后历史批次号保留，再次启用即可查看。库存按物料和仓库统计，有效期可独立填写。
- 采购业务：采购申请、采购订单、采购到货执行跟踪。
- 销售业务：销售报价、销售订单、分批出库、按原出库及合同办理销售退货、关联售后补发和客户对账。入口及核对方式见[销售单据流程](docs/SALES_WORKFLOW.md)。
- 采购选单的“已下推/未下推”表示草稿占用及剩余可下推数量；采购单详情、导出和打印的“已入库”只统计已完成入库。新增单据遇到相同预览号会明确拒绝覆盖，编辑请从原单据进入。见[2026-11-01 浏览器问题修复验收](docs/audit/WMS_BROWSER_REPORT_REPAIR_20261101.md)。
- 菜单：采购管理可打开采购入库单列表，库存管理可打开全部入库、产品入库、其他入库、领料和其他出库单列表，管理员和仓管还可从销售管理打开售后出库单列表。各菜单同时提供对应的开单和报表入口。
- 生产与外协：BOM、生产领料、外协发料、外协收货、外协进度。
- 单据效率：明细字段设置、复制行、合同/工程/仓库向下填充，合同编号和工程名称按明细行保存；采购入库、领料支持人工点击“保存并完成”。
- 采购入库明细可输入完整合同编号或数字尾号。按回车或移出编号栏时，唯一匹配会带出完整编号和工程名称。多个合同共用尾号时需选定一份。首次使用的合同填写编号和工程名称后，保存入库单会同步加入基础资料的“合同/工程档案”。无合同的明细可将两栏留空。
- 栏目设置：顶部“栏目设置”打开当前业务表格的字段面板；通往单据打印模板的入口显示“打印设置”。新增及已有业务字段默认允许上移、下移和取消显示，合同编号、工程名称同样适用；序号和操作列保留结构保护。点击“确定”后按当前浏览器和页面保存，刷新后保留；“恢复默认”可恢复列序和显示。新增字段须同步验证排序、隐藏、刷新保留和恢复默认，不能仅验明细展示。
- 单据下推：采购入库和其他入库可按明细及数量下推领料单、其他出库单或售后出库草稿。同一页面内，相同内容失败后手动重试复用请求编号；刷新或关闭页面后不保留。若结果不确定，先核对目标草稿再决定是否重试。
- 数据导入导出：Excel 批量导入、导出（openpyxl）和前端表格处理。
- 供应商、单位、分类、客户、仓库导入按列名校验；分类支持父子行任意顺序，仓库中文状态统一保存，档案导出保留筛选与排序。必要列、跳过规则及历史状态处理见[档案 Excel 导入与导出](docs/ARCHIVE_EXCEL_IMPORT.md)。
- 委外加工、发料、收货的 Excel 模板及导出均包含仓库列；导入先使用文件中的仓库名称或编码，缺省时使用关联委外单或默认仓，无可用仓库则拒绝。无发收料记录的委外草稿可在详情“编辑”中补选仓库。详情“导入Excel”仅向草稿追加已有启用产品，数量为最多两位小数的正数，单位须与库存单位一致；不会提交单据或改变库存。
- 部门导入按表头识别，必填部门编码、部门名称，状态支持启用/停用或active/inactive；员工文件中的非空部门编码必须存在，错误会回滚该份文件。详见[2026-10-29 浏览器问题修复验收](docs/audit/2026-10-29-confirmed-browser-repairs.md)。
- 期初库存导入统一进入[批量导入页](http://127.0.0.1:8080/batch_import?type=opening_stock)：先预检，再人工确认整份文件；换文件或取消后须重新预检。预览最多展示前 500 行，确认数量以整份文件的可导入总数为准。导入中禁止重复点击；若网络中断导致结果不确定，先核对期初单据再决定是否重试，重复导入会累加数量。
- 标签条码：物料标签模板、批量标签打印（`app/routes/label.py`、`label_barcode.py`）。
- 批量标签须等当前模板预览就绪再打印；切换模板时以最后选择为准，加载失败可重试或明确选择默认90×50模板。入库明细标签的Excel下载按预览中的实际物料生成；不沿用入库明细ID作为物料ID。免登录代理打印沿用90×50文字标签，自定义模板及Excel下载须先登录。
- 物料页标签设计器须等所选模板加载完成再保存；保存、设默认和删除进行中会暂停其它设计操作。保存更新当前模板的版式及尺寸，修改名称请用「另存为」；更新后继续编辑原模板，新建后选中刚创建的模板。
- 微信报表分享：手动执行前确认发送；“重新生成并再次发送”会再次投递已分享的报表。结果以分享日志的实际发送状态为准，执行完成不代表全部发送成功。
- 微信分享历史清理（2026-11-01）：在“分享记录”点击“清理历史记录”，选择30天前、90天前（默认）或全部历史记录，先预览数量再确认；可选同时清理关联图片，默认保留图片。待发送、发送中、结果待确认及执行中的记录保留，防重复发送保护保留；不影响单据、库存，不撤回微信消息。详见[微信分享历史清理说明](docs/audit/WMS_WECHAT_HISTORY_CLEANUP_20261101.md)。
- 微信助手的任务及图片地址必须与配置的 WMS 地址同源；直推助手和企业微信发送不跟随重定向，请配置最终地址。助手完成微信动作后如无法回报结果，会停止本次自动轮询并提示人工核对；进程重启前也应先核对未确认任务，避免重复发送。
- 2026-11-09 本地整改候选使用新版领取协议：服务端与 `app/wechat_helper.py` 须配套更新，旧助手领取返回 426；历史待发送记录保留为待人工核对，不自动重发。正在领取／发送的任务不能同时直推，图片响应丢失也不会自动重新投递。详见[领取协议、验证及上线边界](docs/audit/2026-11-09-wechat-claim-validation.md)；当前整批尚未交付，未更新生产或已安装助手。
- 浏览器旧打印守护页须逐份核对纸张并点击“本份已出纸，确认”；取消打印或等待超时不会自动标记完成。“未出纸，标记失败”保留失败原因，不记录成功打印时间；结果保存失败时保留当前任务，稍后重试。无人值守出纸请在连接打印机的客户端运行 Windows 打印代理，云服务器无需连接打印机。
- 独立打印代理遇到 HTTPS 证书验证失败会停止该请求。请核对代理配置中的服务器域名、证书有效期和证书链，并在运行代理的计算机上安装或更新受信任的 CA；修复后重新下载并更新代理，不要关闭证书校验。
- 采购执行、供应商采购汇总和物料采购汇总的已入库数量/金额按已完成入库明细计算，草稿及反提交不计实收；页面、排序和Excel导出共用口径。历史仅关联采购单头的明细在同采购单、同物料内按行序归集，不改原始关联或已下推计数；仓库报表只统计已归属当前仓库的收货，未知历史仓库仍保留在采购单总执行量中，不擅自归给默认仓。
- 打印体系：全 Excel 模板化打印；统一打印模板设计中心 + 在线编辑器 v2（类 Excel，PRINT-TEMPLATE-F01~F06）；单据内置模板注册表；打印队列与重试、多工作站多打印机定向路由（`/print_routing`）、内置/独立 Windows 打印代理无人值守出纸、打印失败/滞留/离线告警与微信推送（详见 `app/routes/print_queue.py`、`print_template_center.py`、`print_template_editor.py`、`app/local_print_agent.py`、`tools/print_agent/`）。产品入库使用[专用产品入库单格式](docs/PRODUCT_RECEIPT_PRINT.md)，表头客户/工程、明细箱体编号及NO合同编号与保存数据一致。
- 共用报表页的“打印”菜单支持选择多套 Excel 模板，再“预览并打印”当前筛选的完整结果；“下载打印文件”生成 Excel，“标准清单打印”使用表格布局。模板加载失败可重试，缺失文件的模板不可选；预览最多 5000 行，超限须缩小筛选。含公式、图片、图表或不支持版式的模板会明确提示改用 Excel 文件打印，避免不完整预览；浏览器分页和字体可能与 Excel 不同，请在打印窗口确认纸张、方向和缩放。该入口适用于 `/report/view/<类型>`、6 个独立销售报表和库存查询。独立销售报表与库存查询工具栏统一刷新、导出、打印和字段设置；输出已查询筛选条件的全部结果，修改条件后须先查询。销售综合报表可选择客户汇总、物料汇总、业务员汇总或销售明细，各范围独立选择模板；库存查询沿用现有库存模板，全部仓库模式须先选择具体仓库后打印。
- 报表预览纸面显示当前仓库及期间，列宽按模板比例适配纸张；系统内置宽表自动采用 A4 横向、跨页重复表头，日期完整显示，自定义模板保留原有纸张和字号。打印菜单点击外部或有效输出后收起，内部选择模板时保持展开。出入库明细支持横向滚动以保留完整日期和名称。内置入库打印标题按业务类型显示，自定义 Excel 文件保持原样；首页待收货数量按已完成入库事实计算，与未下推量区分。
- 移动端 APP：Android 原生 APP（Kotlin + Jetpack Compose，`app/android-native-wms/`，包名 `com.factory.wms`）扫码入库/出库/盘点，提交即自动触发打印任务；未提交清单落盘 DataStore（杀进程不丢）；断网离线作业队列暂存、联网补传；崩溃自动上报；库存日报/出入库明细/库存台账只读报表；语音入口自 Android 3.9.6 起暂时隐藏（底层实现保留，见 [SHERPA_INTEGRATION.md](./SHERPA_INTEGRATION.md)）。APK 由 CI 构建发布，CI 出包是 Android 端唯一编译验收依据。
- 移动端接口：移动扫码、物料查询、扫码提交、拍照识别物料（`app/routes/mobile.py`、`native_api.py`）。
  - Android 3.9.7 起首页采用紧凑标题和浅色功能卡，全部入口保留；入出库的供应商、备注、领料部门/人、合同及照片集中在「更多信息（选填）」，仓库始终可见，收起不清除内容。清单显示完整规格，清空需确认；空清单隐藏提交按钮。我的页服务器地址可长按选择复制。需更新安装 APK 生效。
  - Android 3.9.6 起隐藏全局语音悬浮按钮、AI 聊天语音输入按钮及“我的”页语音说明；扫码、手工录入和文字聊天继续使用。更新安装新版 APK 后生效，后端无需重启。
  - Android 3.9.5 起，入库、出库、盘点扫码清单可点每行右侧「数量 / 修改」，输入确切总数量（支持小数）后确定；汇总随之更新，继续扫码仍累加。盘点允许填 0，入出库数量须大于 0；期初建账沿用点行修改数量。提交中或提交结果待核实时不可修改，取消不改变数量。需更新安装新版 APK 后使用。
- 客供登记：其他入库明细可勾选客供并选择客户；不做库存所有权隔离，客供行禁止直接下推普通出库（后端 409 硬拦截）。
- AI 单据助手：上传照片或截图后识别明细、匹配已有物料、人工确认新物料编码，并生成入库或出库草稿（LLM vision 通道，OpenAI 兼容 endpoint，带熔断器；脱敏 golden 样本见 `samples/ai_documents/`）。
- AI 物料治理：中文归一化、名称+规格加权、别名命中、低置信度二次确认（详见 `app/ai/documents/material_governance.py`）。
- AI 工作台：采购到货跟进、销售跟进、仓库巡查、补货建议、业务质量仪表盘（详见 `app/ai/agents/`、`app/ai/ops/`）。
- AI 灰度发布：灰度模式、白名单即时生效、降级保留证据（详见 `app/ai/ops/rollout_control.py`）。
- 安全：Flask-WTF CSRF 保护、生产 Cookie 硬门禁（安全Cookie或受信HTTP场景显式放行）、客户端每 25 分钟自动刷新令牌、`/api/csrf_refresh` 端点、AI 路由权限交集 + 高风险硬拦截。
- 前端统一 HTTP 层：`app/static/js/api.js` 封装 `WMS.api.get/post/put/delete`，自动注入 CSRF、统一错误处理；业务 JS 禁止原生非 GET `fetch`（pre-commit 强制）。

AI默认只创建和检查草稿；完成、审核、作废、删除及库存变动须人工操作或获得用户对具体操作的明确授权，详见AGENTS与权限矩阵。

## 库存数据口径（三账恒等式）

库存三份数据的权威关系、派生方向与写入归属铁律见 [`INVENTORY_TRUTH.md`](./INVENTORY_TRUTH.md)，要点：

- **总账** `material.stock`（全局合计，仅展示/估值）、**库位账** `location_inventory`（仓库级真相）、**流水账** `stock_transaction`（append-only 事实来源）。
  恒等式**按库位开关分两档**（[INVENTORY_TRUTH.md](./INVENTORY_TRUTH.md) §1 为准）：**开启库位管理时** 总账 = Σ库位账 = Σ流水账；**关闭库位管理时**（当前默认）库位账不落账、可能留有历史残留，只要求 **总账 = Σ流水账**，不得把残留的库位账差异当成坏账。
- 业务校验必须用仓库级 `get_warehouse_stock_quantities()`，**禁止**裸用全局 `material.stock`（lint 规则 A11 + CI 全量硬门禁强制，防"A 仓掩护 B 仓"串仓）。
- 库存写入优先通过 `apply_stock_delta` / `apply_transfer_pair` / `apply_opening_balance`；历史未收敛点及例外见INVENTORY_TRUTH，不把“收敛目标”写成所有旧调用已迁移。

## 技术栈

- Python 3.11；应用版本独立记录于 `app/version.py`，启动日志包含 `wms v版本 (git短SHA)`，不是Python版本号
- Flask 3.1 + Flask-SQLAlchemy 3.0 + SQLAlchemy 2.0（F3.1 起迁移机制唯一：启动期 auto_migrate_database() 幂等补列；Alembic/Flask-Migrate 已废弃）
- Flask-WTF（CSRF 保护）、Flask-Login、pydantic v2（新增路由输入校验，A8 强制）
- APScheduler（定时任务）、waitress（生产 WSGI）
- SQLite（默认本地数据库，WAL + `synchronous=NORMAL` + `busy_timeout=30s`）
- openpyxl / pandas / reportlab / qrcode / python-barcode 等业务工具库
- 前端：Bootstrap 5.3 + 原生 JS（`app/static/js/`），无构建链
- Android：Kotlin + Jetpack Compose（JDK 17，独立 Gradle 工程自包含）

依赖清单（全钉版）位于：

```text
app/requirements.txt          # 运行依赖
app/requirements-test.txt    # 测试依赖（pytest / pytest-xdist / PyYAML / bs4，CI 同源）
```

## 启动与更新

### 已有Windows生产部署

2026-11-07：现役为封存制品、`WMS-Warehouse`计划任务及有限重试监护。先按[现役身份核对与代码回退手册](docs/部署验证与回滚手册.md)被动核对任务、监听进程父链和制品来源；不要把下方源码手工入口用于另起现役实例。`scripts/health_check.ps1`需显式预期制品/SHA/解释器/入口，默认不发HTTP、不打开数据库，只报告身份元数据一致性。90分改善计划禁止生产数据库任何读写和生产测试HTTP，代码部署另需本批明确授权。

先核对8080监听、实际解释器和托管方式；服务已运行时不要重复启动。标准手工入口：

```bat
C:\wms\start_wms_offline.bat
```

2026-10-21的`run_wms_task.bat`为历史入口快照；2026-11-07已核对任务经监护启动封存制品`verified_entry.py`，注册动作和实际业务解释器不必相同，须沿父链确认。重启沿用实际托管方式，不能把手工窗口实例当作常驻实例。NSSM新建服务及源码自动启动模式见 [服务部署说明](docs/SERVICE_DEPLOYMENT.md)。

标准离线脚本设置生产环境及 `WMS_NO_DB_TOUCH=1`，禁止启动升级/初始化；这不是数据库只读模式。首次安装需按下方安装流程准备数据库，不能承诺每次启动都会自动迁移。现有库更新、依赖安装和生产重启均须独立维护并核验，不能直接对运行中的生产解释器执行全量pip升级。

访问：`http://127.0.0.1:8080/login`。有Nginx时还须核对实际公网入口；本地HTTP200不能代替公网验证。

退出当前账号：电脑端点击左侧菜单末尾的「退出登录」（管理员位于「系统管理」下方）；手机浏览器先点左上角菜单，再点「退出登录」。退出会返回登录页，并清除本浏览器的登录会话及「记住我」。退出前请先保存正在编辑的单据。

录单快捷键：Ctrl+S（Mac 为 Cmd+S）仅触发当前页面可用的普通「保存」或「保存草稿」，不会触发「保存并新建」或「保存并完成」。只有完成按钮的页面会提示使用页面按钮；弹窗打开时不触发页面保存。 Ctrl+N／Esc 仅点击当前页面可见、可用且已声明的「新增单据」／「返回列表（取消）」入口；没有对应入口时不跳转。输入框、中文输入法组合输入、弹窗、抽屉或菜单打开时不触发页面导航；Esc 关闭组件后不会同时返回列表。

单据「保存并完成」分为两个步骤。若草稿已保存，但完成请求被拒绝或结果尚未确认，录单页会保留单号、具体原因和「查看已保存单据」入口；请进入已保存单据核对状态或修改后再完成，避免重复录入。领料单只有保存与完成均成功后才自动打开下一张。

初次创建管理员时用户名为admin，密码优先取 `WMS_BOOTSTRAP_PASSWORD`，未设置时使用admin并警告；已有账号不会因安装/启动而重置密码，系统不随机生成密码。代理修改密码须事先获得用户对具体操作的授权。

2026-11-08凭据修复已代码交付：本人修改密码或管理员重置后，原手机访问凭据失效；需重新登录，重置后先按既有流程在网页人工改密。进行中的旧密码登录不能在改密之后另签发凭据；不改变已有网页会话策略。验证与交付状态见[B4凭据闭环记录](docs/audit/2026-11-08-improvement90-b4-credential-lifecycle.md)，本计划未操作真实账号或生产数据库，尚未部署生产。

销售新增、编辑的物料刷新使用完整分页缓存；刷新失败保留原列表和已录明细。新选物料排除停用料，已有停用关联行保留显示和原有编辑能力；模板含失效物料时提示并保留当前明细。B6验证/交付状态见[销售物料记录](docs/audit/2026-11-08-improvement90-b6-sales-materials.md)，生产需重启 WMS 服务生效，本计划尚未执行生产部署。

工单领料可按现有入口保存空草稿，完成时必须有明细；删除最后一行后仍须补明细才能完成。旧更新入口与新增/表格保存一致校验仓库及已启用的库位要求，非法仓库编号不能被当作缺省值。B7验证/交付状态见[领料边界记录](docs/audit/2026-11-08-improvement90-b7-requisition.md)，本计划未操作生产单据或库存。

### Git工作区恢复

```powershell
powershell -ExecutionPolicy Bypass -File tools\clone_wms_main.ps1
```

脚本仅使用main，目标目录已有普通文件时停止；GitHub Download ZIP不含Git历史，不能当作已同步工作区。更新代码使用根目录 `update_from_github.bat`，详见 [更新操作说明](docs/UPDATE_FROM_GITHUB.md)。

### 开发与测试依赖

在独立开发环境安装，勿套用到正在运行的生产解释器：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r app/requirements-test.txt
```

该清单引用生产钉版依赖，CI同源使用。后续开发/测试命令中的python使用该虚拟环境解释器；不要另行裸装最新版pytest或全量升级生产依赖。

## Windows 离线安装

### 用户电脑免 Python 便携版

最终用户电脑不需要安装 Python 3.11。开发/打包电脑执行：

```bat
build_portable_dist.bat
```

脚本会生成便携目录：

```text
dist\WMS\
```

> `dist/` 是构建产物，已被 `.gitignore` 排除，不提交到 Git。

该目录内包含 Python 解释器、依赖包、WMS 程序和启动入口。把整个 `dist\WMS\` 文件夹复制到用户电脑后，用户只需要双击 `启动WMS.bat` 或 `WMS.exe`，然后浏览器访问 `http://127.0.0.1:8080/login`。

便携包由 `tools\build_portable_dist.ps1` 生成。 打包电脑还需安装 Git；程序文件取自已提交的 HEAD，app/tools 已跟踪文件有未提交改动时拒绝构建。本地未跟踪文件、业务库、上传、备份、日志、环境及密钥文件不导出。输出只能是仓库 dist 下的全新直接子目录，已有目录一律拒绝覆盖，不自动删除。重复构建可指定 `build_portable_dist.bat -DistDir C:\wms\dist\WMS_20261017`；失败保留输出现场，另选新目录重试。这里只生成程序运行包，业务数据迁移与源码覆盖安装须另按对应流程。

### 源码离线安装

项目根目录提供离线安装入口：

```bat
install.bat
```

安装脚本会将系统安装到 `C:\wms`，并使用本地 `wheelhouse` 安装 Python 依赖。安装完成后可通过 `wms.bat` 或 `start_wms_offline.bat` 启动。

离线包必须与 `app/requirements.txt` 同步。发布前在联网构建机执行：

```powershell
py -m pip download --only-binary=:all: --dest wheelhouse -r app/requirements.txt pip==26.1.1 setuptools==82.0.1 wheel==0.47.0
py scripts/verify_offline_wheelhouse.py
```

### 其他安装变体

| 脚本 | 用途 |
|---|---|
| `install_e_wms.bat` | 另一套源码安装入口；执行前核对目标目录、权限及随包运行时，不据脚本名推断域账号集成 |
| `install_portable_python.bat` | 便携 Python 解释器版（不依赖系统 Python） |
| `deploy_cloud.bat` | 腾讯云 Windows 服务器部署（nssm 注册 Windows 服务自启） |

## 重要数据与备份

源码部署在C:\wms时，至少保护以下实际路径：

```text
C:\wms\app\instance\inventory.db
C:\wms\app\instance\secret_key
C:\wms\app\instance\wechat_helper_token
C:\wms\app\static\uploads\
C:\wms\app\backups\
C:\wms\backups\
C:\wms_backups\
```

数据库实际位置受 `DATABASE_URL` 影响，上传目录受 `UPLOAD_FOLDER` 影响；扁平安装包布局也可能不同。迁移前按运行配置核验，不能套用旧的 `C:\wms\instance` 或 `C:\wms\static` 路径遗漏生产数据。环境配置和本机凭证需单独保护，不上传Git。

手动/历史备份、每日自动备份、更新前备份位置及保留策略不同；每日自动备份默认在 `C:\wms_backups`，由 `WMS_BACKUP_DIR` 覆盖。详见 [备份管理说明](docs/BACKUP_MANAGEMENT.md)。活库使用SQLite backup API取得一致快照，不能只复制.db忽略WAL；完整性通过也不能代替恢复演练。生产恢复必须明确授权，测试恢复显式指定隔离目标，禁止使用默认生产路径做演练。

Windows受控入口未启动内置调度器时，可使用[独立每日备份与进程监护](docs/SCHEDULED_OPERATIONS.md)。配置工具默认只读预览；备份执行状态在管理页面显示，监护失败重试有上限。生产任务启用和服务切换须另行确认，代码提交不代表定时备份已生效。

## 配置说明

变量名以 `app/config.py`、`app/run_server.py` 及对应模块实际读取为准：

| 环境变量 | 用途 |
|---|---|
| `SECRET_KEY` / `DEV_SECRET_KEY` | 会话密钥；按部署环境使用，不能输出秘密 |
| `WMS_BOOTSTRAP_PASSWORD` | 仅首次创建管理员时使用，不重置已有密码 |
| `DATABASE_URL` | SQLAlchemy数据库地址；默认sqlite:///inventory.db按应用instance目录解析 |
| `UPLOAD_FOLDER` / `LOG_FILE` | 上传目录和日志文件；默认锚定应用目录 |
| `WMS_NO_DB_TOUCH` | 禁止启动升级/初始化及兼容维护（回填、清理、补列/索引、模板/工作站）；同样受应用目录或instance目录的 `WMS_NO_DB_TOUCH.flag` 控制。不是数据库只读模式，运行期业务写入仍按原权限执行 |
| `WMS_INIT_SAMPLE_DATA` | 默认关闭。仅在演示环境显式设为 `1` 时，服务启动会在空物料库中建立七种零库存样例，缺少的基础档案一并创建。需要数量时请按仓库办理期初单。正式环境不要开启。 |
| `WMS_SKIP_STARTUP_DB_UPGRADE` | 仅跳过主要升级/初始化，保留既有兼容维护；不等同于强禁用开关。强禁用时需提前单独准备兼容schema/模板，不会在启动时自动补齐 |
| `SESSION_COOKIE_SECURE` / `WMS_ALLOW_INSECURE_COOKIE` | 生产安全Cookie或受信HTTP显式放行；后者不是默认安全配置 |
| `WMS_SKIP_AUTO_UPDATE` | 跳过启动前自动更新 |
| `WMS_PORT` / `WMS_HOST` | 监听端口和地址；端口默认8080 |
| `WMS_THREADS` | 覆盖Waitress线程数；未设置时按CPU数量自适应，每核4线程，最少4、最多16 |
| `WMS_LOCAL_PRINT_AGENT` | 是否启动内置打印代理，默认开启 |
| `WMS_LOCAL_PRINT_BASE_URL` | 打印代理回连地址，默认本机当前启动端口 |
| `AUTO_BACKUP_ENABLED` / `AUTO_BACKUP_TIME` | 每日备份开关及时间，默认开启、02:00 |
| `WMS_BACKUP_DIR` / `BACKUP_RETENTION_DAYS` | 每日备份位置与保留天数，默认C:\wms_backups、30天 |
| `WECHAT_HELPER_TOKEN` / `WMS_WECHAT_HELPER_PORT` | 微信助手令牌与本机端口，默认端口8765 |

`WMS_DATABASE_URI` 和 `WMS_SKIP_DB_UPGRADE` 不是上述数据库配置与启动保护的有效替代名称。生产禁止关闭CSRF；安全Cookie和显式HTTP放行由生产配置硬校验。标准离线启动使用本机HTTP放行，HTTPS部署按 [服务部署说明](docs/SERVICE_DEPLOYMENT.md) 配置，不能一律写成“仅本地调试”。

生产会话密钥须按当前部署要求显式配置或使用已明确放行的文件持久化方式；不重生成已有secret_key。SQLite连接使用WAL、synchronous=NORMAL、busy_timeout；这些连接设置不能代替一致性备份与恢复验证，不承诺固定性能倍数或固定掉电丢失时间。

## 项目结构

```text
app/
  app.py                    主应用及待分批拆出的历史逻辑；禁止新增路由
  config.py                 运行配置
  run_server.py             Waitress生产入口
  startup_check.py          版本、Git SHA、配置与数据库启动检查
  version.py                应用版本
  requirements*.txt         运行/测试钉版依赖
  models/                   业务模型
  routes/                   业务路由
  services/                 仓库级库存与业务服务
  ai/                       AI识别、工具及助手
  android-native-wms/       Android客户端独立Gradle工程
  templates/  static/       页面与静态资源
  instance/  logs/  backups/ 本地运行数据，不提交
scripts/                    检查、验证与维护工具
tests/                      pytest及独立verify回归
samples/ai_documents/       脱敏golden样本
tools/                      安装、便携包及打印代理工具
docs/ledger/                BUG/AI月度台账及索引
docs/audit/                 审计、复核与整改证据
.githooks/                  本地Git钩子
.github/workflows/          CI配置
```

目录和测试数量持续变化，不在README维护易过时的行数、文件数或通过总数。

## 质量验证与记录

| 内容 | 当前依据 |
|---|---|
| 本地代码规则 | `python scripts/lint_wms_rules.py`；普通模式不等于存量已清零 |
| A11全量库存口径 | `python scripts/lint_wms_rules.py --rule a11 --full-a11` |
| 存量棘轮门禁 | `python scripts/lint_wms_rules.py --full --full-gate`；不是只运行--full |
| 已修BUG静态回归 | `python scripts/verify_wms_bugs.py`，数量以实际输出为准 |
| 全量测试/冒烟/编译 | 当前提交的CI与隔离环境实际结果，不能引用历史绿记录代替 |
| BUG和AI任务状态 | 月度分片及 `docs/ledger/INDEX.md`；查询 `python scripts/query_ledger.py --task <ID>` |
| 审计及整改关系 | [审计索引](docs/audit/INDEX.md)；原始发现须连同后续修复记录阅读 |

历史基线仅用于追溯，不证明当前提交或生产服务健康。Pillow13.0.0生产升级与重启的2026-10-21生效证据见 [复核记录](docs/audit/WMS_AUDIT_REVIEW_20261021.md)。后续版本仍需实际核验。

## 部署说明

腾讯云 Windows 服务器部署说明见 `上线部署说明.md`；发布验收模板见 [PRODUCTION_DEPLOYMENT_CHECKLIST.md](./PRODUCTION_DEPLOYMENT_CHECKLIST.md)（每次生产发布前重新填写）。

公网部署时通常由 Nginx 将域名转发到本机 WMS 服务（参考配置 `app/nginx_wms_server_block.conf`）：

```text
http://127.0.0.1:8080
```

## 项目文档

| 文档 | 用途 |
|---|---|
| `AGENTS.md` | AI 和开发代理必须遵守的项目规则（业务铁律、多任务并行与各自CI验收、A1–A14、R1–R8） |
| `WMS_AI_FUNCTION_DEVELOPMENT_PLAN.md` | 唯一 AI 开发台账：已有能力基线、任务、依赖、验收和完成记录 |
| `AI_PERMISSION_MATRIX.md` | AI 能力角色、风险等级和人工确认边界 |
| `AI_ONBOARDING_PROMPT.md` | AI 新会话上手提示词 |
| `WMS_BUSINESS_SCOPE.md` | 当前两人独立账号的 WMS 业务口径和客供料处理边界 |
| `INVENTORY_TRUTH.md` | 库存三份数据的权威关系、派生方向与写入归属铁律 |
| `PRODUCTION_DEPLOYMENT_CHECKLIST.md` | 每次生产发布前重新填写的验收模板 |
| `WMS_BUG_BASELINE.md` | 已核验 BUG、风险、误报和暂缓项基线 |
| `WMS_QUALITY_REPORT.md` | BUG 质量月报（类型分布、模块分布、Top 根因），保留最新一期；历史各期在 `docs/archive/WMS_QUALITY_REPORT_YYYY-MM.md` |
| `WMS_STABILITY_BASELINE.md` | 发布门禁覆盖的 10 条关键链路 |
| `DEVELOPMENT_RULES.md` | 开发规范：加功能 checklist、修复 BUG 流程、CI/pre-commit 门禁、防 BUG 规则详解 |
| [前端资源与 CSP](docs/FRONTEND_ASSETS.md) | 公共样式缓存、图表按需加载、默认脚本安全策略及验证入口 |
| `SHERPA_INTEGRATION.md` | Android 端 sherpa-onnx 离线中文语音识别集成说明 |
| `docs/archive/` | 已结束的 BUG、巡检、专项审计报告与已完成计划快照（含 SYSTEM_TEST_*、SALES_MANAGEMENT_*、AI-MOB-OFFLINE-01），仅供追溯 |
| `上线部署说明.md` | 腾讯云 Windows 部署和数据保护说明 |

> 为避免计划冲突，仓库只保留 `WMS_AI_FUNCTION_DEVELOPMENT_PLAN.md` 作为 AI 开发主计划，禁止另建并行 AI 计划。

## 开发校验

### 基础校验

```bash
# 编译检查
python3 -m compileall -q app scripts

# BUG 基线静态回归
python3 scripts/verify_wms_bugs.py
python3 scripts/scan_wms_risks.py

# 查看远端main的CI状态；交付时用--target-sha固定本任务目标
python3 scripts/check_ci_green.py
```

### 防 BUG 静态规则 + 钩子验证

```bash
# A1–A14 全部规则（默认模式）
python3 scripts/lint_wms_rules.py

# CI 全量模式（A11 全量 + A8/A9/A10/A13/A14 棘轮）
python3 scripts/lint_wms_rules.py --rule a11 --full-a11
python3 scripts/lint_wms_rules.py --full --full-gate

# 验证 git hooks 是否启用
python3 scripts/check_hooks_installed.py
```

### 测试套件

2026-11-08 审计发现测试隔离仍有未解决的入口和端口归属缺口。以下命令是既有用法，须在逐项证明数据库、网络、插件和子进程隔离后才能运行；未完成证明时不要执行全量或可写冒烟。

```bash
# 提交前一键：lint + BUG 回归 + pytest
make check

# 本地全量；CI另按文件分片，参数以工作流为准
python -m pytest tests/ -q -p no:pylama -n 4 --dist loadfile

# AI 子系统全量验证（smoke / core / full 三档）
python3 scripts/verify_ai_all.py --level core
python3 scripts/verify_ai_all.py --level full

# 可写业务冒烟：自动创建全新临时库、自有进程和系统分配的回环端口
python scripts/run_smoke_in_ci.py
```

`make check`当前封装lint、静态回归和串行pytest；与CI的分片并行参数不同。串行/并行失败都需定位，不能笼统宣称串行结果无效。Windows测试进程使用UTF-8：

测试分片和 verify 调度器的候选环境检查拒绝继承未知数据库地址，但当前执行入口已阻断；加载 `tests/conftest.py` 的 pytest 入口仅接受空值或 `sqlite:///:memory:` 的 `DATABASE_URL` 和 `WMS_DATABASE_URI`，这仍不足以证明运行期隔离。需要独立临时文件数据库的脚本应使用经审查的隔离启动器。

两个 pytest 调度器原候选禁用插件自动发现和用户 site，主测试分片显式加载 xdist；当前均停止执行。如有依赖其他插件的测试，须先核查插件及验证范围。若应用或顶层 config 已在 `tests/conftest.py` 的安全检查之前导入，该入口会拒绝继续。

提交钩子对 A1–A14 和 JavaScript 二次检查读取 Git 暂存快照；A9 只认已提交或已暂存的测试，未跟踪的测试不会计入。涉及规则扫描范围的索引冲突或符号链接会拒绝检查，须先处理；模板默认警告模式保留。工作区全量扫描的链接及替换竞态尚未完成隔离证明，勿在未审查的共享工作区运行。

```powershell
$env:PYTHONUTF8="1"
$env:PYTHONIOENCODING="utf-8"
```

历史冒烟设计会在一次性合成库中创建测试账号、修改其首次登录密码及提交测试数据。2026-11-08 候选增加了自有监听句柄传递，但源码复制的链接竞态、应用及子进程的出站隔离尚未证明；服务启动目前会在复制源码或导入应用之前明确阻断。隔离缺口完成修复及验收前，不应运行可写 HTTP 冒烟；可使用禁止真实连接的模拟测试。

`tests/diag_*.py` 的 8 个历史诊断入口及 26 个独立／归档脚本因可能访问现有数据库或服务，当前会在导入或运行前拒绝执行；原代码保留，须待隔离数据库及自有服务的安全边界完成后才能恢复使用。详情见 [BUG 台账](docs/ledger/bugs/entries-2026-11.md)。

浏览器验证的两个服务夹具、Node 驱动和两个启动服务的测试也暂时明确阻断；真实浏览器测试目前会失败，需先证明测试数据库、服务与出站隔离才能恢复。

另有四个直接使用未证明归属的数据库或文件路径的验证脚本已临时阻断；部分独立验证脚本要求导入应用前使用内存库。AI 验证调度器目前仍传入文件型地址，会被这些检查拒绝，相关验证尚不能通过。

`verify_wms_bugs.py` 的动态验证及依赖缓存 app 的数据库读取 helper 仍暂时阻断。`verify_inventory_identity.py` 仅允许在经真实 token 核验的 Windows LPAC 合成测试 profile 中，显式读取该 profile 内经过路径与原生句柄租约校验的新合成 SQLite 文件；普通主机进程、其他系统、未知 URI 和默认库均拒绝。依赖尚未恢复入口的现有验证和 CI 步骤仍会失败，纯静态辅助和三账计算函数保留。隔离与运行证据见 [本机隔离回归记录](docs/audit/2026-11-09-local-appcontainer-validation.md)。

AI 预发布独立验证和 AI 浏览器验证也暂时阻断，因为其路径可能触及现有备份目录；需要证明应用、备份目录和出站隔离后才能恢复。

完整测试分片和独立 verify 调度目前也会拒绝执行；部分可直接运行且未验证数据库目标的旧测试已阻断。测试入口及应用运行期隔离未完成前，不得把内存数据库配置视为完整隔离保证。

`full_smoke_test.py`被导入时不执行测试；直接运行必须传入包装器生成的`--isolation-file`，单传`--base-url`或默认运行均拒绝。每次请求及跳转均受地址和专属响应身份约束，生产8080、公网地址及身份不符的服务不允许登录或写入。不要把可写冒烟当生产巡检命令。原始误请求及验证边界见[隔离保护记录](docs/audit/2026-11-06-smoke-isolation.md)。

### 月度质量复盘

```bash
python3 scripts/monthly_bug_review.py    # 写入 WMS_QUALITY_REPORT.md
```

## Git 忽略规则

仓库已通过 `.gitignore` 排除数据库、日志、备份、上传文件、虚拟环境和密钥文件。新增功能时不要把以下内容提交到 Git：

```text
*.db
*.db-wal
*.db-shm
app/instance/
app/logs/
app/backups/
app/static/uploads/
dist/
.env
secret_key
wechat_helper_token
```

## 本地开发钩子

钩子位于 `.githooks/`，启用和检查步骤见前部“开发与发布规则”。pre-commit按实际扫描范围检查规则；pre-push检查分支和CI。不要用 `--no-verify` 代替验证。推送后验收三个必需工作流的最新结论，Android是否产生新运行由路径过滤和定时触发决定。

## 开发规范

加新功能或修复 BUG 前，请务必阅读：

- 📘 [DEVELOPMENT_RULES.md](./DEVELOPMENT_RULES.md) — 完整开发规范
- 🤖 [AGENTS.md](./AGENTS.md) — AI Agent 工作准则（含任务粒度、提交流程、反复 BUG 防护 R1–R8）
- 🐛 [WMS_BUG_BASELINE.md](./WMS_BUG_BASELINE.md) — 已知 BUG 登记

### 防 BUG 14 条规则（pre-commit 强制）

| 编号 | 规则 |
|---|---|
| A1 | `<form method="post">` 必须有 csrf_token |
| A2 | Python POST 路由必须 @login_required 或 @csrf.exempt |
| A3 | 业务 JS 不能 console.log |
| A4 | 业务 JS 不能 debugger / alert |
| A5 | 业务 JS 不能 eval / new Function |
| A6 | 业务 Python 不能 print |
| A7 | SQL 必须参数化，禁止字符串拼接 |
| A8 | 新增 POST/PUT/DELETE 路由必须用 pydantic BaseModel 输入校验 |
| A9 | 新增业务函数必须在 tests/ 至少 1 个对应 pytest 测试 |
| A10 | app/app.py 禁止新增 @app.route，强制走 app/routes/ 模块 |
| A11 | 禁止裸用 material.stock（总账）做库存校验，必须用仓库级 get_warehouse_stock_quantities()（CI 全量硬门禁） |
| A12 | 测试文件模块顶层禁止裸 app context .push()/.pop() |
| A13 | WMS_BUG_BASELINE.md及docs/ledger/bugs/新增BUG条目必须含「生效确认」字段 |
| A14 | scripts/ 下新增 app 引用脚本必须显式放行生产硬门禁 |

> A8/A9/A10/A13/A14 仅对 git staged 新增行强制；A11 双模式：pre-commit 查新增行 + CI `--full-a11` 全量。业务 JS 的非 GET 请求必须走 `WMS.api.post/put/delete`（`app/static/js/api.js`），白名单外裸调 `fetch` 会被 pre-commit 拦截。

启用钩子：`bash .githooks/install-hooks.sh`

### 修复 BUG 流程

1. 登记前先检索台账查同根因历史（R6），运行受影响模块基线；同模式复发必须排查所有同类消费点。
2. 在BUG台账分片 `docs/ledger/bugs/entries-<当月>.md` 登记（`### BUG-YYYY-MM-DD-NNN: <标题>`，含「生效确认」）；查询 `python scripts/query_ledger.py --task <ID>`，新增记录后按需要重建索引。
3. commit message 关联 BUG ID：`fix: BUG-2026-09-29-NNN xxx`
4. 加回归测试，且回退修复后新测试必须失败（回归锁自证，R8）
5. 全量 + 相邻模块回归通过、lint 0 违规、CI 三工作流转绿后，改状态为"已修复"

### 什么时候更新README或AGENTS

每次修BUG更新BUG台账、回归和生效确认；只有使用步骤、配置、安装启动、功能入口或项目事实变化时才更新README/对应专题文档。代理规则变更写AGENTS并注明日期，AGENTS单独提交。无需把每条修复都复制进README。

物料档案左侧分类树用于浏览本类及下级物料。输入关键词后点搜索、按回车或选择下拉候选，会从全部分类的第一页查找。启用状态、库存和库位条件仍然有效，导出沿用当前筛选。

物料档案搜索下拉框右侧显示全仓库存和单位，与档案列表的库存列一致。每次查询重新取数，单仓可用量请在库存查询中选仓核对。

物料档案的人工选择与合并操作见 [物料合并说明](docs/MATERIAL_MERGE_GUIDE.md)。

2026-11-04：物料档案支持勾选多条后删除未使用档案，自动保留有库存、历史引用或图片的物料，并显示逐条结果；全选仅作用于当前页，详见 [物料清理说明](docs/audit/2026-11-04-material-unused-delete.md)。

自动启动与新建Windows服务的配置及边界见 [服务部署说明](docs/SERVICE_DEPLOYMENT.md)。

备份管理可统一查看手动、每日自动和更新前备份，来源/保留策略与校验操作见 [备份管理说明](docs/BACKUP_MANAGEMENT.md)。

2026-11-04：强禁用启动仍执行只读结构检查；旧库升级须先预览、停服并备份，见 [结构升级说明](docs/SCHEMA_UPGRADE.md)。已有表缺模型索引也纳入显式升级；缺普通索引仅告警，缺唯一索引或同名定义冲突拒绝启动。手机扫码/批量草稿/人工确认支持同请求重放，失败重试保留 request_id，成功后下一次业务使用新编号。

启动自动更新仍默认关闭。2026-11-09：发现已跟踪的未提交改动时保留现场并跳过本次更新，不再自动 stash 或恢复；旧 `WMS_AUTO_UPDATE_DIRTY=stash` 也不能启用自动移动改动。干净工作区仍遵循备份成功才更新，备份后再检查有无新改动或状态查询失败。启用后，Git探测每次最多等待10秒，单条Git命令最多120秒；超时跳过本次更新并沿用现有代码启动，避免网络等待阻塞服务。见[索引及Git超时修复记录](docs/audit/2026-11-04-index-and-git-timeout.md)。

2026-11-04：备份采用校验后原子发布，失败保留原备份；特殊字符文件路径、隔离恢复与生产覆盖层上线门禁见[发布与恢复记录](docs/audit/2026-11-04-imp03-release-and-recovery.md)。完整仓库/安装包须携带app/sqlite_snapshot.py。

2026-11-04：物料录入脚本独立加载，保存期间防重复点击并支持普通保存快捷键及单位弹窗Esc；嵌入式录入页采用hash CSP试点。范围、真实Chrome CI及生产覆盖边界见[录入与CSP记录](docs/audit/2026-11-04-imp04-entry-and-csp.md)。

### 版权与问题反馈（2026-11-04）

登录页及主界面底部显示 `© 2026 OK1949-2024 版权所有`、联系微信 `OK1949-2024`，并提供 [GitHub 问题反馈](https://github.com/SIX2090/wms/issues) 入口。链接在新窗口打开，保留当前录单页面；打印单据不显示此页脚。反馈时请提供版本、操作步骤及脱敏截图。

运行依赖已移除未使用的 Flasgger。准备新的离线包时，应在全新 wheelhouse 中按 `app/requirements.txt` 下载完整依赖及 pip/setuptools/wheel，不能把旧包文件存在当作仍需安装的依据。生产需重启 WMS 服务生效。

便携版 `2026.11.2` 首次使用：解压到新目录，双击 `setup_first_run.bat` 并选择 Y，创建空业务库；再双击 `启动WMS.bat`。已有数据库时初始化入口会拒绝操作，不会重置账号或覆盖单据。默认首次账号为 admin，密码遵循既有 WMS_BOOTSTRAP_PASSWORD 或 admin 规则，登录后按页面要求修改。旧安装升级不要执行首次初始化。

2026-11-05：新发布包包含 `wms-release.json`，绑定源码来源、覆盖清单、全部封存文件、Python与固定依赖；启动前验证，拒绝文件缺失、篡改、额外注入及解释器/依赖漂移。管理员在“系统参数 → 发布与运行状态”查看完整身份及非敏感配置指纹。未登记清单的旧部署明确显示未登记；不把本地Git提交当成线上完整身份。受保护部署会在微信和设备入口显示暂停状态，停止设备认领及外部发送，普通部署保留原业务开关。制作、核验与恢复边界见[发布身份及暂停状态](docs/RELEASE_IDENTITY.md)。生产需重启 WMS 服务生效；新包发行不自动切换现有生产。

Windows 预览发行由 `Windows Portable Release` 工作流生成：仅打包当前 main 且通过完整 CI 的精确提交，重新下载离线依赖、验证临时副本首次安装与启动，再上传 ZIP 和 SHA256 校验文件到 [GitHub Releases](https://github.com/SIX2090/wms/releases)。发行包不含用户数据库、账号配置或密钥；自动发布不等于更新已有生产服务。同版本标签仅在已发布资产、源码祖先、实际构建输入及完整摘要全部核实一致时复用；输入变化或旧资产缺少证明则拒绝，须递增 `app/version.py`，不覆盖旧资产或移动旧标签。新发行额外保存来源证明和真实隔离运行回执；详见[制品版本绑定](docs/audit/2026-11-08-next-n2-windows-binding.md)。

2026-11-07：Windows 预览发行版本递增至 [2026.11.3](https://github.com/SIX2090/wms/releases/tag/windows-v2026.11.3)，包含本批统一打印版式、PDF明细完整性、页脚图片及标签排版修正；发行流程和验证边界见[2026.11.3发行记录](docs/audit/2026-11-07-windows-2026.11.3-release.md)。当前生产已运行相同的打印业务修正，发行新安装包不触发生产重启。

2026-11-09：已发布 Windows 预览版 [2026.11.6](https://github.com/SIX2090/wms/releases/tag/windows-v2026.11.6)，解决14pt物料标签变更后沿用已发布2026.11.5造成的版本冲突；完整CI、实际构建及运行验证结果见[本次发布记录](docs/audit/2026-11-09-windows-release-version-conflict.md)。


打印模板只接受模板中心列出的展示字段，旧模板中的敏感、私有、方法或未知占位符会明确提示具体字段，需修正后再打印；合法旧字段别名保留。浏览器不支持的公式/图表继续使用原Excel文件打印。打印只读取展示副本，不改变单据或库存。B8候选验证及交付状态见[打印边界记录](docs/audit/2026-11-08-improvement90-b8-print-display.md)，生产需重启 WMS 服务生效，本计划尚未部署生产。

高频录单页的标签可点击聚焦，日期使用可见输入，明细名称随栏目设置和行号更新；粘贴导入支持Tab/Escape及取消后焦点归还。B9范围和交付状态见[录单交互记录](docs/audit/2026-11-08-improvement90-b9-form-accessibility.md)。生产需重启 WMS 服务生效，本计划未部署生产。

离线恢复会拒绝目标SQLite事务旁文件，并在已有后续检查点复查，保留现场不自动清理。B10的合成全模型恢复、纯事实就绪/本地通知替身和服务端性能证据见[离线运维记录](docs/audit/2026-11-08-improvement90-b10-offline-operations.md)；未增加生产监护、探测、通知或执行生产恢复，真实RTO/RPO仍待人工确认。

- [90分改善计划执行回执与同权重复评（2026-11-08）](docs/audit/2026-11-08-improvement90-b11-b12-review.md)：已验候选88.14分，8/9组代码关闭；读权限政策与真实AI/终端/灾备证据待补，未部署生产。

2026-11-15：H5 按原生“仓库工作台／开始作业／查询与报表／资料与工具”整理已有功能，保留色彩、图标与摄像头扫码。原生显示名改为 WMS，包名仍为 com.factory.wms.mobile；已安装旧名版本需覆盖安装新 APK 才改名。未将原生专有报表或离线队列冒充为 H5 已实现能力。详见[名称与界面一致性整改](docs/audit/2026-11-15-h5-app-consistency.md)。

### 电脑登录动画（2026-12-13）

同一浏览器每天首次打开电脑登录页时播放「光能觉醒」。输入账号、按 Esc 或点击「跳过」即可登录。右上角可调整音量、重播和切换全屏。浏览器限制自动播放时可手动开启声音或点击重播。重播保留输入，切换业务账号和管理员时会清空凭据及「记住我」。

登录动画使用随包提供的本地媒体。系统启用减少动态效果时默认显示静态仓库，视频加载失败也可以登录。手机沿用原登录页。
