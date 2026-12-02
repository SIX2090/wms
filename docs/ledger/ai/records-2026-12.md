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
| P1 | AI-SALES-AUDIT-FIX-20261202-001 | 进行中（待推送与目标 CI） | 销售退货跨客户校验、跨单合并发货对账、只读详情/列表工具栏、执行报表中文状态导出、列表筛选返回、待处理出库草稿提示与上限，及 SALES-DEF-02 排除回归锁定 |

- 关联缺陷：`BUG-2026-12-02-010` 至 `BUG-2026-12-02-015`（对应审计编号 `SALES-DEF-01`、`SALES-DEF-03`～`SALES-DEF-06` 及第 7 项）；`SALES-DEF-02` 经独立等价草稿实测排除并写入回归锁定。原审计基线 `07d140b217996009e2b8bb56790745d7ac022ff0`（`2026.12.8`），当前本地开发基线 `f39285185eb4d2e2f8993abd604aedf00628d068`（`2026.12.10`）。
- 隔离回归：在 LPAC + WFP 断网沙箱与内存 SQLite 运行 25 个销售相关测试文件（含新增 `tests/test_sales_audit_20261202_fixes.py` 及透传可写 `TEMP` 的 `test_reconciliation_in_explicit_guarded_child` 24 个子测试），共 **218 passed, 0 failed**；补齐 `sales_order.html`/`sales_outbound_list.html` 同类只读工具栏后复跑专项 5 项全通过。
- 隔离浏览器与数据库复验（`http://127.0.0.1:62816`，`sqlite:///:memory:`，`errors=0`）：完成第一笔端到端主业务（A12/B3 → 确认 10×¥11.30/13% → 发 4/发 6 → 退 2 到 B 仓 A2/B5，发 10/¥113.00、退 2/¥22.60、净发 8/¥90.40）、历史改价（真实 `/material` 编辑弹窗读 `#edit_revision` 改 ¥88.88，旧单金额不变）、价格维度开启（读回生效值并验页面/Excel/打印预览）以及 7 项修前/修后对照；终态 4 种物料三账 100% 恒等。证据归档于 `C:/wms_test_tmp/sales-fix-07d140b2-20261202/销售管理审计问题修复与复验报告.md`。
- 边界与待办：未测实体手机硬件扫码；尚未推送 `origin/main`、尚未执行目标 SHA GitHub CI 及生产重启部署（模板与路由改动须生产重启 WMS 服务生效）。
