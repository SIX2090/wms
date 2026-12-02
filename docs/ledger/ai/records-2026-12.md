# 2026-12 开发记录

### AI-INVENTORY-AUDIT-FIX-20261202-001 库存报表补测发现的四项问题

| 优先级 | 子项编号 | 状态 | 验收范围 |
|---|---|---|---|
| P1 | AI-INVENTORY-AUDIT-FIX-20261202-001 | 已完成 | 普通领料部门、入库批量导出行序、库存预警边界、仓库月报价格开关 |

- 关联缺陷为 2026-12-02 的 BUG 005 至 008，分别对应 INV-R01 至 INV-R04。修复前基线 `07d140b217996009e2b8bb56790745d7ac022ff0`，版本 `2026.12.8`。
- 修复前证据来自真实浏览器、下载工作簿和隔离数据库，四项均复现。各项实际值见 `C:/wms_test_tmp/inventory-repairs-07d140b2-20261202/before/evidence/four-case-verdict.json`，同目录存有浏览器过程、隔离环境证明及原始下载文件。
- 候选版在相同浏览器场景中 4 项均通过。空部门在报表中显示 `-`，下载为空；入库导出顺序为 27 件、13 件；库存等于最低值 3 件时两个页面均显示“等于最低库存”；关闭价格时月报页面、Excel 和打印均隐藏金额。报表操作前后隔离库甲仓 8 件、乙仓 3 件，六张业务表无变化。结果见同一证据目录下的 `after/evidence/four-case-verdict.json`。
- 价格开关、真实零价、内置及自定义月报模板在两种库位模式共 4 项回归通过，结果见 `after/pytest-sandbox/logs/unified.xml` 中 `test_monthly_price_visibility_20261202` 的用例。使用人已授权本批完整 HTTP 冒烟及 BUG 回归交 GitHub Linux CI 执行。业务提交 `2517fa38f3a05058bfba7ac0e7c9328bd8805a48` 的 [WMS CI](https://github.com/SIX2090/wms/actions/runs/46842077402)、[WMS AI Verification](https://github.com/SIX2090/wms/actions/runs/46842077400)、[Android APK Build](https://github.com/SIX2090/wms/actions/runs/46842077397) 已通过，生产未部署。
