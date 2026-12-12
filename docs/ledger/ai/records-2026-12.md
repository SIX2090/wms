# 2026-12 开发记录

### AI-INVENTORY-AUDIT-FIX-20261202-001 库存报表补测发现的四项问题

| 优先级 | 子项编号 | 状态 | 验收范围 |
|---|---|---|---|
| P1 | AI-INVENTORY-AUDIT-FIX-20261202-001 | 已完成 | 普通领料部门、入库批量导出行序、库存预警边界、仓库月报价格开关 |

- 关联缺陷为 2026-12-02 的 BUG 005 至 008，分别对应 INV-R01 至 INV-R04。修复前基线 `07d140b217996009e2b8bb56790745d7ac022ff0`，版本 `2026.12.8`。
- 修复前证据来自真实浏览器、下载工作簿和隔离数据库，四项均复现。各项实际值见 `C:/wms_test_tmp/inventory-repairs-07d140b2-20261202/before/evidence/four-case-verdict.json`，同目录存有浏览器过程、隔离环境证明及原始下载文件。
- 候选版在相同浏览器场景中 4 项均通过。空部门在报表中显示 `-`，下载为空；入库导出顺序为 27 件、13 件；库存等于最低值 3 件时两个页面均显示“等于最低库存”；关闭价格时月报页面、Excel 和打印均隐藏金额。报表操作前后隔离库甲仓 8 件、乙仓 3 件，六张业务表无变化。结果见同一证据目录下的 `after/evidence/four-case-verdict.json`。
- 价格开关、真实零价、内置及自定义月报模板在两种库位模式共 4 项回归通过，结果见 `after/pytest-sandbox/logs/unified.xml` 中 `test_monthly_price_visibility_20261202` 的用例。使用人已授权本批完整 HTTP 冒烟及 BUG 回归交 GitHub Linux CI 执行。业务提交 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 的 [WMS CI](https://github.com/SIX2090/wms/actions/runs/46842077402)、[WMS AI Verification](https://github.com/SIX2090/wms/actions/runs/46842077400)、[Android APK Build](https://github.com/SIX2090/wms/actions/runs/46842077397) 已通过，生产已于北京时间 2026-12-02 17:22:16 运行版本 2026.12.10，部署提交 `aae3c172c42139aace9ced106e0dfb440d4b89a7`。部署与线上只读验收见 `C:/wms_test_tmp/wms-20261202-inventory-price-aae3c172-deploy/post-deployment.json`。

### AI-INVENTORY-AUDIT-FIX-20261202-002 入库单列表跟随显示价格开关

| 任务编号 | 状态 | 验收范围 |
|---|---|---|
| AI-INVENTORY-AUDIT-FIX-20261202-002 | 已完成 | 共用入库列表的单价、金额、数量、栏目设置和勾选导出 |

- 使用人确认 INV-OBS01。关闭显示价格时入库单列表隐藏价格及金额，打开后恢复原值。BUG 编号为 BUG-2026-12-02-009。
- 修复前基线为 `dd4d62159400dc4b03f5881ca4c650b0776c512d`，版本 `2026.12.9`。验收对照同一笔入库在两种开关设置下的列表和 Excel，并核对数量及库存。
- 隔离 Chromium 实点产品入库列表的栏目设置与勾选导出。旧版关闭价格后仍显示 5 元和 135 元，修复后两项隐藏，重新开启后可见原值。三次读取的入库数量均为 27 件。前后对照见 `C:/wms_test_tmp/inbound-price-dd4d6215-20261202/browser/` 下的 `before/verdict.json` 和 `after/verdict.json`。
- 本项新增的 6 个用例在旧版全部复现问题。修复后运行包含这些用例的 10 个业务测试文件，共 256 项通过、0 项跳过，日志见同一审计目录的 `evidence/red.log` 和 `evidence/green.log`。另跑台账契约 10 项全部通过。
- 生产已于北京时间 2026-12-02 17:22:16 运行版本 2026.12.10，部署提交 `aae3c172c42139aace9ced106e0dfb440d4b89a7`。生产入库列表模板与隔离浏览器验证的模板一致，见 `C:/wms_test_tmp/wms-20261202-inventory-price-aae3c172-deploy/price-acceptance.json`。登录后的按钮和导出在隔离库实测。

### AI-SALES-AUDIT-FIX-20261202-001 销售管理审计缺陷修复与同口径隔离复验

| 优先级 | 子项编号 | 状态 | 验收范围 |
|---|---|---|---|
| P1 | AI-SALES-AUDIT-FIX-20261202-001 | 已完成 | 销售退货跨客户校验、跨单合并发货对账、只读详情/列表工具栏、执行报表中文状态导出、列表筛选返回、待处理出库草稿提示与上限，及 SALES-DEF-02 排除回归锁定 |

- 关联缺陷：`BUG-2026-12-02-010` 至 `BUG-2026-12-02-015`（对应审计编号 `SALES-DEF-01`、`SALES-DEF-03`～`SALES-DEF-06` 及第 7 项）；`SALES-DEF-02` 经独立等价草稿实测排除并写入回归锁定。原审计基线 `07d140b217996009e2b8bb56790745d7ac022ff0`（`2026.12.8`），本地开发基线 `f39285185eb4d2e2f8993abd604aedf00628d068`（`2026.12.10`）。
- 隔离回归：在 LPAC + WFP 断网沙箱与内存 SQLite 运行 25 个销售相关测试文件（含新增 `tests/test_sales_audit_20261202_fixes.py` 及透传可写 `TEMP` 的 `test_reconciliation_in_explicit_guarded_child` 24 个子测试），共 **218 passed, 0 failed**；首版 `2026.12.11`（`9aa16f3356f4d7caaf9a17ff4f89f0d4a995657c`）经 `WMS CI` 检出独立 Jinja 单测 `test_sales_detail_transport_runtime.py` 未注入 `filtered_list_return`/`request`，补齐模板回退守卫并在隔离沙箱复跑 9 个销售模板回归文件（`216 passed, 0 failed`）后按 pre-push 门禁递增至 `2026.12.12`。
- 隔离浏览器与数据库复验（`http://127.0.0.1:62816`，`sqlite:///:memory:`，`errors=0`）：完成第一笔端到端主业务（A12/B3 → 确认 10×¥11.30/13% → 发 4/发 6 → 退 2 到 B 仓 A2/B5，发 10/¥113.00、退 2/¥22.60、净发 8/¥90.40）、历史改价（真实 `/material` 编辑弹窗读 `#edit_revision` 改 ¥88.88，旧单金额不变）、价格维度开启（读回生效值并验页面/Excel/打印预览）以及 7 项修前/修后对照；终态 4 种物料三账 100% 恒等。证据归档于 `C:/wms_test_tmp/sales-fix-07d140b2-20261202/销售管理审计问题修复与复验报告.md`。
- CI 与生产生效确认：最终发布提交 `282de548ffad58c5ebd650eb708661f42a4b4e46`（版本 `2026.12.12`）的 [WMS CI](https://github.com/SIX2090/wms/actions/runs/46881652083)、[WMS AI Verification](https://github.com/SIX2090/wms/actions/runs/46881652460)、[WMS Perf Baseline](https://github.com/SIX2090/wms/actions/runs/46881652137) 全部通过；Android 构建输入相对严格祖先 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 零变化，复用其 [Android APK Build](https://github.com/SIX2090/wms/actions/runs/46842077397)。生产已完成一致性数据库快照备份（`pre_release_20261202_282de548/inventory.db`，`PRAGMA integrity_check=ok`）、签名包预检与计划任务 `WMS-Warehouse` 重启，于北京时间 2026-12-02 20:58:05 起稳定运行版本 `2026.12.12`（PID `12100`，`artifact_id=b4d23dfda811517125c3020a866f4bfe393c781783bed65b5a45d824af2890bc`），本地 `127.0.0.1:8080` 与公网 `https://gd2026.top` 只读验收均通过且零生产业务写入，证据见 `C:/wms_test_tmp/wms-20261202-sales-fixes-282de548-deploy/post-deployment.json`；仅实体手机硬件扫码待现场真机核对。


### AI-BROWSER-AUDIT-FIX-20261211-001 库存报表、首页待办与打印代理

| 任务编号 | 状态 | 验收范围 |
|---|---|---|
| AI-BROWSER-AUDIT-FIX-20261211-001 | 开发验证 | BUG-2026-12-11-009 至 BUG-2026-12-11-012 |

- 复核版本 `334c0149044567417dd3def24d3ff399bcad3e2f`，开发基线 `9b6474f14c729f7994915da97138ff8fafeac36e`。使用独立工作树及双仓合成数据库，保存 Chrome 截图、Excel、下载 ZIP 和清单验收证据于 `C:/wms_test_tmp/browser-audit-fixes-20261211/`。
- 局部改动覆盖报表服务及模板、首页入库摘要、打印下载路径和封存清单。生产需重启 WMS 服务生效。生产部署和数据库连接不属于本任务。
- CI 纠正：首轮 `cb3cd7b2` 通过 AI 验证、业务专项、静态及冒烟，完整 WMS CI 检出库存文档行号和 BUG 台账索引、状态断言漏同步，并发现库存自定义模板预览需继续按完整字段校验。按 R8 以 `44858b3a` 恢复原程序树后，重提业务修复并补齐契约，沿用原状态分布断言。
- 第二轮 CI 发现直接调用 Excel 渲染器时，库存列校验不应读取数据库设置。按 R8 回退第二轮后，沿用已选列并允许已有价格占位符，渲染仍按价格开关清除。

### AI-BROWSER-AUDIT-FIX-20261211-002 采购入库、领料单与物料操作

| 任务编号 | 状态 | 验收范围 |
|---|---|---|
| AI-BROWSER-AUDIT-FIX-20261211-002 | 开发验证 | BUG-2026-12-11-013 |

- 从审计基线 581b4798 独立检出，核对跨页重复建单、完成冲突、异常回包和关页恢复。保留单次采购保存完成和原有权限。目标 CI 与生产生效待确认。

### 2026-12-12 WMS 全系统实用性审计整改候选

- 基线为生产同版 main 5968fb51b068d2f7502875a08c01e4ee15d1a604。独立检出保留共享目录已有工作。
- 本轮覆盖审计 P1-01 至 P1-05、P2-01 至 P2-06 的相关入口。有效账务证据来自合成单据。两编码及 121 编码发货、按箱号整台退货补发、撤回后按仓核账、旧完工单按可靠来源筛选和小屏录入已实测。
- 状态为进行中。整台限制的移动及批量入口、金额开关全域、补发实际新箱号登记和全量 CI 仍待验收。未部署。逐项事实和剩余范围见本次整改交付目录的验收报告及清单。

### 2026-12-12 剩余七项专项整改候选

- 接续 5968fb51b068d2f7502875a08c01e4ee15d1a604 独立候选，保留原工作区。整台检查、逐台退换、价格展示、术语、工程检索、混合合同及委外控件按审计编号分项验收。
- 合成数据实测两账号争退与补发、原仓冲回、混合采购及四档网页宽度。新增可空补发箱号列，旧合成库连续升级两次。明细与限制见 output/WMS剩余7项闭环验收_20261212。
- 旧测试要求同一箱号保存多台，与现行业务冲突。保留断言，补测无箱号汇总更正和一箱多台拒绝。正式 pytest、Android 构建和上线尚未验收。

### 2026-12-12 六项续验及报价专项

- BUG-2026-12-12-004、005。识别设备数量保留原值核对，异常转人工确认，创建请购草稿前再校验。无新增 AI 权限。
- 证据见 output/WMS六项整改验收_20261212，复跑脚本按独立候选源文件摘要核对。两编码和 121 编码均从报价走到补发撤回。仅合成测试，未上线。

### 2026-12-12 旧库外键专项迁移

- BUG-2026-12-12-007。新增独立离线维护脚本和隔离回归，保留常规升级和真实启动预警。无新增 AI 权限或线上入口。
- 验证见 tests/test_repair_wms_foreign_keys.py 和 docs/SCHEMA_UPGRADE.md。生产只有只读核查，实际迁移与验收待另行授权。

### 2026-12-12 库存草稿删除、移动期初、语音价格及退货筛选

- BUG-2026-12-12-008、009、010。删除前核对流水净额，安卓关价允许仅改数量，退货提交先核对隐藏行。
- AI-ASSISTANT-MOBILE-001-FIX-PRICE-20261212-001。语音出库候选和重试回执按当前价格开关过滤，无新增 AI 能力或权限，沿用原草稿限制。
- 验证见 tests/test_native_ai_replay_permissions.py、tests/test_native_request_atomicity.py、tests/test_draft_stock_guard.py 和 tests/test_stock_save_post_runtime.py。生产未操作。
- 首轮全量回归发现原测试混用了开关和异常流水。补齐隔离提取依赖及异常拒绝验证，保留原已冲平清理和开价金额断言，安卓候选递增为 125。

### 2026-12-12 工程 BOM 来源和损耗工作台

- BUG-2026-12-12-011。用料按原纸、柜号和位置分行，按工程或柜组计算预留，确认新版后沿用工程请购和领料额度。
- 个人草稿、重复提交与并发覆盖保护见 tests/test_project_bom_sheet.py。没有增加 AI 权限或自动办理业务。

### 2026-12-12 工程总 BOM 连续录入

- BUG-2026-12-12-012。取消纸页录入和筛选，保留柜号、损耗与打印自动分页。历史版本按原数据保存，比较时忽略纸页。未新增 AI 权限或业务操作。
