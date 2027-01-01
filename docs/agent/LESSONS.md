# WMS 历史教训与回归入口

2026-12-12 从 [11 月](../ledger/bugs/entries-2026-11.md)和 [12 月](../ledger/bugs/entries-2026-12.md)的 BUG 台账提炼。用 `python scripts/query_ledger.py --task BUG-2026-12-03-019` 查原记录。表中每行给出一个可运行的验证入口，覆盖范围按实际断言判断。仍须核查同类调用、相邻流程和当前版本。

| 业务与触发条件 | 历史编号 | 优先验证的结果 | 回归入口 |
|---|---|---|---|
| 同单去重和不同单据并排保留（2026-12-29） | BUG-2026-12-29-009 | 用模块和真实主键核对同单的查看、编辑、来源和历史地址。浏览器实点来源→A→来源→B→A，核对原框架、单号和输入框。另验原位翻单撞到已开目标、慢响应、来源回跳及满额刷新 | `tests/test_tabs_report_state_runtime.py::test_restore_all_supported_tabs` |
| 单据菜单点开成明细表（2026-12-27） | BUG-2026-12-27-021 | 分开验证菜单实际目标与重入识别。按角色核对业务类型，配合 menu_reentry.cjs 和 frontend_document_search_runtime.cjs 检查真实点击、焦点及空查找。只看模板链接或路由返回码无法发现脚本改写 | `tests/test_menu_document_regressions.py::test_sidebar_direct_creation_by_role` |
| 采购退货后补收 | BUG-2026-12-10-011 | 订 10 收 10 退 4，选择补发后可补 4，终止退回量不能再补。核对原行占用与补收反提交顺序 | `tests/test_purchase_fulfillment_20261210.py::test_apply_purchase_return_reservations` |
| 采购在途与工单算料 | BUG-2026-12-10-011 | 用不同需料日、不同仓和部分确认量，只有按期到仓的确认量参加抵扣，不重复分配 | `tests/test_purchase_fulfillment_20261210.py::test_mrp_only_offsets_confirmed_supply_by_requirement_date` |
| 销售退货与同名客户 | BUG-2026-12-02-010 | 以稳定客户 ID 和原出库行核对，拒绝同名跨客户混入，检查单张和批量完成 | `tests/test_sales_audit_20261202_fixes.py::test_def01_sales_return_rejects_cross_customer_same_name_mixed_edit_and_completions` |
| 销售订单分仓可发 | BUG-2026-12-10-012 | 切仓后核对当前仓数量与占用，防止使用物料总量代替所选仓可发量 | `tests/test_sales_fulfillment_20261210.py::test_sales_warehouse_availability` |
| 库存查询缺仓库 | BUG-2026-12-03-025 | 配置默认仓仍须显式传查询仓库。分别验证漏传、指定仓与允许的全仓入口 | `tests/test_android_field_data_20261203.py::test_stock_reads_require_explicit_warehouse_even_with_default` |
| 盘点多卡板 | BUG-2026-12-03-019 | 每行只显示本卡板实盘，按批次、物料合计后只减一次冻结账面。空白与零分开验证 | `tests/test_android_field_stocktake_20261203.py::test_count_one_book_per_material` |
| 月报价格开关 | BUG-2026-12-02-008 | 切换后重新查询，核对响应、Excel 和打印。其他自定义模板另验 | `tests/test_monthly_price_visibility_20261202.py::test_price_toggle_query_export_and_builtin_print` |
| 安卓出入库明细 | BUG-2026-12-03-020 | 接口和客户端模型保留原业务日和操作时间。2027-01-01 起卡片改显合同编号、工程名称，另验跨月汇总与真机 | `tests/test_android_field_stocktake_20261203.py::test_in_out_detail_shows_contract_and_project_instead_of_dates` |
| 物料档案只读权限 | BUG-2026-12-03-024 | 角色变化后复核上传、删除及打印能力，按钮与后端都要验 | `tests/test_android_field_data_20261203.py::test_material_archive_capabilities` |
| AI 识别草稿 | BUG-2026-12-03-023 | 不只看首页入口，保存时复核账号、灰度与权限 | `tests/test_android_field_data_20261203.py::test_recognized_draft_access` |
| 打印发送重试 | BUG-2026-11-29-002 | 同一请求重用原回执，改变内容须冲突，用户重新发起才新增任务 | `tests/test_print_queue.py::test_print_request_replays_original_job_but_allows_another_print` |
| 生产 BOM 导入 | BUG-2026-12-10-003 | 老格式与有效无效混合行均需实测，避免新增列改变旧行校验分支 | `tests/test_bom_lifecycle_audit.py::test_import_mixed_rows_only_commits_valid_rows` |
| 生产领料与退料 | BUG-2026-12-10-004 | 多笔领料后按实际领退关系分配退料，分别核对剩余量 | `tests/test_production_trial_fixes_20261210.py::test_allocate_work_order_returns_to_requisitions` |
| 委外 BOM 发料 | BUG-2026-12-10-005 | 核对带入的子件、发料仓及草稿状态，另验分批办理和重复请求 | `tests/test_production_audit_batch_b_20261210.py::test_part_b_subcontract_bom_issue_draft_http` |

## 维护与运行

在仓库根目录运行 `python .agents/skills/wms-regression-test/scripts/check_guidance.py 采购`，可将“采购”替换成上表中的关键词或 BUG 编号。不加关键词时检查全部引用。脚本不导入 WMS、不执行测试、不连接数据库。

按 [开发规范](../../DEVELOPMENT_RULES.md) 在隔离运行时用表中的 pytest 节点做针对性验证。涉及多仓库存时同时跑 `python scripts/lint_wms_rules.py --rule a11 --full-a11`，前端请求检查用 `python scripts/lint_no_raw_post_fetch.py`。静态检查、应用回归、浏览器、真机、实物打印各自记录范围。

复盘时同类教训直接修订原行，注明变更日期与适用条件。新行引用真实 BUG 编号和对应测试，原始证据仍留在台账。用例重命名或业务规则更新后，重新核对断言和关联范围。
