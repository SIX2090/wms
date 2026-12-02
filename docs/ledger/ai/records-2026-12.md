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
