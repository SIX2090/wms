# WMS 开发规范（DEVELOPMENT RULES）

> 目的：减少 BUG 数量，提升代码质量，让"加功能"不再"天天几十个 BUG"
> 适用范围：所有在 WMS 仓库 `SIX2090/wms` 工作的开发者
> 最后更新：2026-12-27（本机隔离测试容量和自动回收、入口职责与规模门禁）
> 配套文件：[`AGENTS.md`](./AGENTS.md)（规则速查与流程）、[`WMS_BUG_BASELINE.md`](./WMS_BUG_BASELINE.md)（BUG 台账）

---

### Windows 测试磁盘保护（2026-12-27）

1. 所有本机 Codex 会话遵守[测试容量和回收规范](docs/TEST_CAPACITY.md)。Windows LPAC 测试使用 `scripts/run_windows_isolated.py`。兼容入口必须转交该工具，不得分叉复制运行器。共享已校验的程序，按次隔离业务状态。
2. 同一用户的并行会话使用同一容量锁。持锁检查上次残留、预计峰值和可用空间，直到本次退出回收完毕。低于 30 GiB 优先复用，创建大型副本后至少保留 20 GiB，低于 15 GiB 暂停新增高占用测试，低于 10 GiB 紧急告警。容量不足或锁冲突时只做不受阻的检查，不能降低门槛。
3. 成功、失败、取消均收尾。进程意外终止时下次启动按登记恢复。仅回收本任务已验证的可重建副本，完成情况或归属不明时保留。全部数据库及伴随文件、生产和回退程序、备份、在用文件、未提交或未推送代码、用户文件、密钥、配置、日志和唯一证据均不得自动删除。
4. 任务报告列出新增、复用、回收、剩余空间和未清原因。每次改运行器必须用独立合成样本验证低空间拒绝、并发、失败、取消、崩溃恢复和保护路径。禁止通过清空临时目录、改生产环境或放宽隔离达标。

## 一、加新功能 checklist

每次加新功能前，**必须**逐条确认：

### 1.1 前端

- [ ] 涉及单据时遵守[全系统单据统一方案](docs/agent/DOCUMENT_PAGE.md)（2026-12-18）。每类单据只用一套表单，禁止新增独立详情页。列表、旧链接、联查等直接打开原单。
- [ ] 在同一张表单上验证查找、连续翻单、状态切换和未保存保护。逐项核对原字段、动作、权限、记录及业务结果，记录未验证项。

- [ ] HTTP 请求统一用 `WMS.api`（`app/static/js/api.js`）
- [ ] 禁止直接 `fetch(` / `csrfFetch(`（除非在 `app.js` 顶部或 `base.html` 的统一封装里）
- [ ] 新增 `<form method="post">` 必须包含 `{{ form.csrf_token }}` 或 `<input name="csrf_token" type="hidden" value="{{ csrf_token() }}">`
- [ ] 业务 JS 不留 `console.log` / `debugger` / `alert(`
- [ ] 业务 JS 不写 `eval(` / `new Function(`
- [ ] 用 `showToast(msg, 'success'|'danger')` 统一提示，不写 `alert(`

### 1.2 后端

- [ ] 新增 POST 路由必须有 `@login_required` 或 `@csrf.exempt`（带理由注释）
- [ ] **新增 POST/PUT/DELETE 路由必须用 pydantic `BaseModel` 做输入校验**（A8，门禁强制）
- [ ] **新增业务函数必须先写至少 1 个 pytest 失败测试**（A9，门禁强制）
- [ ] 不直接拼接 SQL，用 SQLAlchemy 参数化
- [ ] 不写 `print(` 调试（用 `app.logger.info()` 代替）
- [ ] 关键业务逻辑加 try/except + 业务日志

### 1.3 本地提交与批次推送前（2026-11-01 修订）

- [ ] 跑过 `python3 scripts/lint_wms_rules.py`，全部通过
- [ ] 每个独立小任务本地提交前完成针对性本地验证；提交检查保持启用
- [ ] 批次推送前跑过 `python3 scripts/verify_wms_bugs.py`，无 FAIL
- [ ] 批次推送前跑过受影响模块全量及相邻回归；全站 `pytest tests/` 由该批精确目标的完整 CI 执行通过，不因未推送 SHA 尚无远端 CI 阻止合规本地提交
- [ ] 如果动了模板或路由，批次推送前通过隔离环境的 `python3 scripts/full_smoke_test.py`；禁止对生产运行
- [ ] 改动 `app/templates/*.html` 时，commit message 已注明「生产需重启 WMS 服务生效」（R3）
- [ ] 按 `AGENTS.md §三` 在 main 明确本任务文件归属及提交范围；可与其他任务并行开发、推送及等待 CI，提交前核对共享暂存区，只纳入本任务文件；Git 操作短暂协调，各自固定目标 SHA 并验收完整 CI，不新增分支/PR

### 1.4 防反复自检（R1–R6，详见第七节）

- [ ] 列表/明细数据消费方已显式处理分页（不依赖默认 page_size 当全量）（R1）
- [ ] 涉及库存/出入库/报表聚合时，已验证多仓库隔离、历史脏数据兼容、汇总=明细三口径（R2）
- [ ] 涉及打印/写库心跳路径时，已做 busy_timeout + 降级兜底（R4）
- [ ] AI 新能力已留低置信度人工回退路径（R5）

---

## 二、修复 BUG 流程

### 2.1 登记

发现 BUG 后：

1. 在 BUG 台账分片 `docs/ledger/bugs/entries-<当月>.md` 添加一条（F4.4 拆分后主文件 `WMS_BUG_BASELINE.md` 只承载规则与索引；查询：`python scripts/query_ledger.py --task <ID>`）
2. 格式：`### BUG-YYYY-MM-DD-NNN: <标题>`（含「生效确认」字段，A13 门禁）
3. 状态：未修复

### 2.2 修复

1. commit message 写明：`fix(<模块>): BUG-YYYY-MM-DD-NNN <简述>`
2. 加一个回归测试（如果是 verify_wms_bugs 脚本能查的，就在那里加一条）
3. 在对应分片把状态改为"已修复"（同月分片内该条目；跨月修复在修复当月分片追加修复记录）

### 2.3 复盘（每月一次）

月底统计：

- 本月新增 BUG 数
- 按模块/类型分布
- 根因 Top 3
- 写进 `WMS_QUALITY_REPORT.md`

---

## 三、禁止事项（黑名单）

### 3.1 代码层面

- ❌ 业务 JS 裸调 `fetch(method: 'POST')`（必须 `csrfFetch` 或 `WMS.api`）
- ❌ 业务 JS 写 `console.log` / `debugger` / `alert(` / `eval(`
- ❌ 业务 Python 写 `print(`
- ❌ 业务 Python 字符串拼接 SQL
- ❌ `<form method="post">` 不带 csrf_token
- ❌ `@app.route(POST)` 不带 `@login_required` / `@csrf.exempt`

### 3.2 流程层面

- ❌ 直接 push 到 main 前不跑测试（不写 `--no-verify`）
- ❌ 修复 BUG 不写 commit message 关联 BUG ID
- ❌ 加新功能不更新文档/README

---

## 四、推荐做法

### 4.1 HTTP 请求

- ✅ 用 `WMS.api.get/post/put/delete(url, data)`
- ✅ 错误处理统一：`api.xxx().then().catch(err => showToast(err.message, 'danger'))`

### 4.2 CSRF

- ✅ 默认走 `base.html` 的全局 fetch 拦截器
- ✅ 长会话依赖 `base.html` 的 25 分钟自动刷新
- ✅ token 寿命不要再调（已稳定在 30min + 自动刷新）

### 4.3 调试

- ✅ Python 端用 `app.logger.info(msg)` 或 `app.logger.warning(msg)`
- ✅ JS 端用临时的 `console.log`，提交前删除
- ✅ 复杂 bug 用 debugger，但提交前必须删除

### 4.4 错误处理

- ✅ 业务逻辑抛业务异常（带用户可读 msg）
- ✅ 路由层统一捕获 + 返回 JSON 或友好页面
- ✅ 用 `try/except` 包裹外部调用（DB、API、文件 IO）

---

## 五、CI / pre-commit 门禁

| 工具 | 检查内容 | 必跑 |
|---|---|---|
| `scripts/lint_wms_rules.py` | 14 条防 BUG 规则（A1–A14） | ✅ pre-commit |
| `scripts/lint_no_raw_post_fetch.py` | 裸调 fetch 检查 | ✅ pre-commit |
| `scripts/verify_wms_bugs.py` | 140 项静态回归 | ✅ pre-commit |
| `pytest tests/` | 代码提交由 CI 执行全站回归；本地执行模块全量及相邻回归，规模以实跑为准 | ✅ 代码发布前 CI；本地不重复全站 |
| `scripts/verify_remote_sync.py` | 推送后本地/远端 tree blob 级同步校验（API 推送防漏推） | ✅ 每次 api_push.py 自动执行 |

**CI-ENV-2026-09-11 环境固化**：测试依赖统一由 `app/requirements-test.txt` 钉版
（含生产清单 `-r requirements.txt` + pytest==9.1.1 + PyYAML==6.0.3），
ci.yml / verify.yml 同源引用；pytest 不再裸装最新版。
生产依赖直连 import 但历史仅靠传递依赖带入的包（SQLAlchemy / pypinyin）
已在 requirements.txt 显式钉版。事故背景：API 推送漏掉 1 个提交导致远端
15 轮红 CI 而本地全绿——推送后必须跑 `python3 scripts/verify_remote_sync.py`。
| `scripts/full_smoke_test.py` | 121 项冒烟 | 推荐（需启动服务） |

pre-commit 钩子位置：`.githooks/pre-commit`
启用命令（一键脚本，**推荐**）：`bash .githooks/install-hooks.sh`
启用命令（手动等效）：`git config core.hooksPath .githooks`
验证启用：`python3 scripts/check_hooks_installed.py`

跳过钩子（紧急情况）：`git commit --no-verify`（**不推荐，会绕过所有检查**）
不要主动 `git config --unset core.hooksPath`（绕过检查，等于把责任全推给 CI）

### 5.1 分级验证与目标提交（2026-10-22）

- `README.md`、`docs/ledger/` 和 `docs/audit/` 下的 Markdown 是文档轻量检查白名单。只有 main push 的改动全部属于该白名单、Git 历史完整且上一个提交的 WMS CI / WMS AI Verification 最近运行均已成功，才允许复用其业务代码验证结论；当前提交仍须通过文档契约、台账一致性、规则及 gitleaks 凭据泄漏检查。
- 代码、依赖、测试、脚本、工作流、AGENTS 或本规则文件变化均执行全量 CI；定时、手动、PR、未知事件、无法核实基线或改动范围同样全量。首阶段不对普通页面启用选择性 CI，以免遗漏共享代码影响。
- 所需工作流保持触发，由明确的聚合检查验收所选分支；被取消、失败、未运行或意外跳过的必需任务不得当作成功。Android 继续沿用已有路径触发与每日构建；性能工作流保留原告警用途，不升级为业务发布硬门禁。
- `check_ci_green.py --target-sha <完整40位SHA>` 核验本任务固定目标在 main 的各工作流最新运行；其他任务推进 main 不改变该目标。未传参数时查看实时远端 main。Android 仅在该目标没有运行记录，且证明成功祖先、对象完整和工程/构建工作流无变化时复用；目标已有失败或待完成记录不得用旧绿替代。
- 多个独立任务可以同时开发、验证、提交、推送及等待 CI，各自的问题各自闭环。CI 不再作为其他任务开工/推送前置条件；pre-push 保留分支和发行版本校验，不调用全局 CI 阻断。各任务完整验收、同文件归属协调及共享 Git 操作短暂串行，R8 回退仅涉及本任务。B 的目标包含 A 的提交时，仍须通过该完整目标的 CI，不能掩盖共享失败（2026-11-13）。
- 查询失败只阻止该目标的交付/发布验收，不阻塞其他任务。可通过连接器核实同一目标并记录替代证据，不提取内部凭据。详见[CI 分级验证操作说明](docs/CI_VALIDATION_POLICY.md)。规则修改使用独立本地 commit，可随相关批次统一 push。生产部署/重启仍需明确授权，且实际加载文件须与已验收目标一致；共享目录存在未验收改动时不能发布成已绿版本（2026-11-13）。

### 5.2 应用入口只减不增（2026-12-27）

- 新功能优先在独立注册模块装配。路由、服务、AI 分别放在 `app/routes/`、`app/services/`、`app/ai/`。入口只留应用创建、扩展初始化、必要启动保护、中间件、错误处理、集中注册和薄兼容转发。禁止回填已迁实现、在旧函数里追加业务、反向引入应用实例或增加循环。禁止压行、删注释腾额度或用动态加载绕过检查。
- `arch_entry` 与 A10 同时执行。入口按 UTF-8-SIG 解码后调用 `splitlines()` 计数，普通变更上限取上一可信快照实际行数与核准值中的较小值，缩短后立即收紧。无需逐次手改 JSON。1,000 行是入口长期目标。其他 Python 模块 1,000 行、函数 400 行为硬上限，超限存量按路径和限定名只减不增。模块、函数、类增长超过 800、100、500 行分别预警。
- 本地先启用钩子。仓库根目录运行 `python -I -S -B -X utf8 scripts/arch_entry.py --staged` 核对 HEAD 与索引。WMS CI 在 changes 中独立验证。主线推送逐个核对第一父链及整体，PR 检查合并基准到候选及进入主线的合并结果，手动和定时检查最近最多 20 步。缺证据失败。首次启用在业务集成后单独提交，保持入口不变，并按实际规模下调冻结值。干净副本运行 `python -I -S -B -X utf8 scripts/arch_entry.py --verify-lock` 验收首次锁定。
- 复杂别名、条件注册、委托目标、副作用与检查器变更须单独复核。无法证明为纯装配时先迁出。禁止提高违规数、删保护项、扩大排除范围或与应用同批覆盖检查逻辑。确需增加额度时须另行明确批准，说明原因、范围并单独评审。普通注释和环境变量不能豁免。

---

## 六、防 BUG 规则清单

`scripts/lint_wms_rules.py` 共 14 条规则，每条独立可开关：

| 编号 | 规则 | 防的 BUG | 扫描范围 |
|---|---|---|---|
| **A1** | `<form method="post">` 必须有 csrf_token | 表单 400 / 死循环 | `app/templates/*.html` |
| **A2** | Python POST 路由必须 `@login_required` 或 `@csrf.exempt` | 漏 CSRF 保护 | `app/**/*.py`（除 `app/ai/`） |
| **A3** | 业务 JS 不能 `console.log` | 调试代码泄漏 | `app/static/js/*.js` |
| **A4** | 业务 JS 不能 `debugger` / `alert` | 调试残留 / 体验差 | `app/static/js/*.js` |
| **A5** | 业务 JS 不能 `eval` / `new Function`（严格） | XSS / 注入 | `app/static/js/*.js` |
| **A6** | 业务 Python 不能 `print` | 调试代码污染日志 | `app/**/*.py`（除 `app/ai/` 与 runner 脚本） |
| **A7** | SQL 必须参数化，禁止字符串拼接（严格） | SQL 注入 | `app/**/*.py`（除 `app/ai/`） |
| **A8** | **新增** POST/PUT/DELETE 路由必须用 pydantic `BaseModel` 输入校验 | 数据类型 BUG / 字段漂移 | `app/**/*.py`（除 `app/ai/`，仅看 git staged 新增行） |
| **A9** | **新增** 业务函数必须在 `tests/` 至少有 1 个对应 pytest 测试 | 未测试代码上线 | `app/**/*.py`（除 `app/ai/`，仅看 git staged 新增行） |
| **A10** | **新增** `app/app.py` 禁止新增 `@app.route` 路由，强制走 `app/routes/` 模块 | app.py 重新膨胀 / 可维护性下滑 | `app/app.py`（仅看 git staged 新增行） |
| **A11** | **新增** 禁止裸用 `material.stock`（总账）做**库存校验**，必须用仓库级口径 | 多仓库口径串仓 / 同根因反复 BUG | `app/**/*.py`（除 `app/utils.py`；pre-commit 看 staged 新增行，CI 另以 `--full-a11` 全量硬门禁） |
| **A12** | 测试文件模块顶层禁止裸 app context `.push()`/`.pop()`（R7 机械化） | 全量 pytest 顺序依赖假失败 | `tests/*.py`（跳过三引号字符串块；行尾 `# allow-ctx-push` 可豁免） |
| **A13** | `WMS_BUG_BASELINE.md` **新增** BUG 条目必须含「生效确认」字段（R3 机械化） | 修复→生效无确认回路 / "改了没重启"反复 | `WMS_BUG_BASELINE.md`（仅看 git staged 新增行中的条目头；编辑存量条目不触发） |
| **A14** | `scripts/` 下**新增** app 引用的脚本必须显式放行生产硬门禁（`WMS_ALLOW_INSECURE_COOKIE=1` 等）（R6 机械化） | 生产硬门禁引入后漏排查消费点 → CI 变红（BUG-2026-09-20-004） | `scripts/*.py`（仅看 git staged 新增行中的 app 引用；切 testing / 不导入 app / 行尾 `# allow-no-optin` 放行） |

### 6.1 白名单与例外

- **A1**：`app/templates/csrf_error.html` 是 CSRF 错误页，本身不写 form；其它 form 可加注释 `<!-- nocsrf:reason -->` 豁免。
- **A2**：登录前的端点（`/api/login`、`/api/csrf_refresh`、`/api/webhook/*`、`/wechat/*`、`/login`）豁免。
- **A3**：行尾加 `// allow-console` 注释可豁免。
- **A4**：`debugger;` 加 `// allow-debugger`，`alert(` 加 `// allow-alert`。
- **A5**：完全禁止，无白名单。
- **A6**：行尾加 `# allow-print` 注释可豁免；`if __name__ == '__main__':` 块内不检查；`scripts/audit/*`、`scripts/benchmark_*`、`scripts/verify_*` 是测试脚本。
- **A7**：完全禁止，无白名单。必须用 SQLAlchemy 参数化（`text("..."), {"param": val}`）。
- **A8**：路由装饰器行/上一行/紧邻 `def` 行加 `# pydantic:reason=<理由>` 注释可豁免；登录/csrf/webhook/wechat 端点与 A2 一致豁免。
- **A9**：同行/上一行加 `# no-test:reason=<理由>` 注释可豁免；`_xxx` 内部 helper、`test_xxx` 测试函数、`__dunder__` 魔术方法、装饰器（`@property` / `@staticmethod` / `@classmethod`）以及路由函数（`@app.route` 装饰的 def）均不算"业务函数"。
- **A10**：`@app.route` 装饰器行/上一行/下一行加 `# route-in-app:reason=<理由>` 注释可豁免（用于确有必要留在 app.py 的极少数特殊端点）；仅适用于 A10，不能豁免 §5.2 的入口检查（2026-12-27）。
- **A11**：行内或上一行加 `# stock-truth:reason=<理由>` 注释可豁免；`app/utils.py`（库存工具模块本身）整体豁免。**只抓"校验语境"**（比较运算符 / `is_stock_sufficient` 传参 / 赋值后隔行比较），放过展示用途（序列化输出、f-string 报表、排序聚合）。**双模式**（2026-09-20）：pre-commit 默认仅拦 git staged 新增行；CI 以 `lint_wms_rules.py --rule a11 --full-a11` 跑全量硬门禁（P0-1 存量清零后启用，豁免注释两种模式通用）。

### 6.2 排除路径

- A2 / A6 / A7 / A8 / A9 都排除 `app/ai/`（AI 子包）。
- A10 仅作用于 `app/app.py` 这一个文件，`app/routes/` 等其他文件天然不适用。
- A11 排除 `app/utils.py`（库存工具模块本身）与 `app/tests` / `app/android-native-wms`。
- A6 额外排除 `app/run_server.py`、`app/auto_update.py`、`app/restart.py`、`app/notifications.py`、`app/wechat_helper.py`（这些是 CLI / 启动 / 辅助脚本，`print` 是合法的运维输出）。
- A3 / A4 / A5 自动跳过 `app/static/js/lib/` 和 `xlsx.full.min.js` 等第三方库。
- **A8 / A9 / A10 / A11 是"新增代码生效"规则**：仅扫描 `git diff --cached` 的新增行（含 `--diff-filter=A` 新增文件），存量代码不会一次性报几百条违规。其中 **A11 自 2026-09-20 起为双模式**：pre-commit 维持新增行生效，CI 追加 `--full-a11` 全量硬门禁（存量已清零，违规即红）。

---

### 6.3 为什么强制 pydantic + 测试

**为什么强制 pydantic**（A8）：

- 手工 `if not x: return error` 容易漏掉类型校验（数字/字符串混淆、None 检查遗漏）。
- 没有契约文档，前端 / 后端字段名/类型漂移几个月后才被业务用户发现。
- pydantic 一次给出 422 + 详细错误，避免脏数据进库。
- 团队 3 个月以来 BUG 数居高不下，根因 Top 3 之一就是"输入校验不全"。A8 是对症下药。

**为什么强制测试**（A9）：

- AI 写完函数直接 commit 到 `main`，没有红绿循环 → 上线后才发现 BUG。
- "我人工测过了" 不能替代自动化测试：每次重构、改字段、改 SQL 时人工测试 100% 漏掉。
- 仓库 `tests/` 从 v2 时期的 3 个文件增长到 2026-08-28 的 **265 个文件 / 945 个用例**，2026-09-12 已达 **1500 个用例**——A9 是这套增长的核心推手，继续保持"每个新增业务函数至少 1 个失败测试"，逼迫 AI 写可验证的代码。
- 修复 BUG 时（A1-A7 触发的）也算"新增业务函数"，A9 顺带把回归测试也强制了。

写测试和写实现不矛盾——A9 不要求覆盖率 100%，只要求"新增的每个 def 至少 1 个 test_xxx 跑得过"。对"小工具函数"用 `_xxx` 命名直接豁免，对路由函数按 A2 走（不重复强制）。

### 6.4 为什么禁止裸用总账做库存校验（A11，2026-09-11 新增）

**问题**：系统里"库存"有三个口径（详见 [`INVENTORY_TRUTH.md`](./INVENTORY_TRUTH.md)）：

| 数据 | 粒度 | 用途 |
|---|---|---|
| `material.stock` | 全系统合计 | 展示、估值 |
| `location_inventory.quantity` | 仓库 × 库位 | **仓库级真相** |
| `stock_transaction.quantity` | 物料 × 单据 | **事实来源** |

业务校验（够不够扣）如果用全局 `material.stock`，多仓库下会把"A仓+B仓合计"当成"A仓可用"。

**实证代价**：同一根因在四个消费点分别复发——

- `BUG-2026-09-02-001`：`native_api` 盘点取全局账面 → 盘盈盘亏全算错
- `BUG-2026-09-03-001`：Excel 导入盘点同样取全局
- `BUG-2026-09-03-002`：`mobile` 物料接口展示固定取全局
- `BUG-2026-09-03-004`：Android 原生物料展示同样取全局

加上 `BUG-2026-08-16-009`（A 仓掩护 B 仓）与 `BUG-2026-08-16-006`（仓库级库存恒为 0），
`AGENTS.md` R2 的实证计数写着"08-16/08-17/08-23/08-27 系列 **20+ 条**"。

**为什么用 lint 而不是靠人记住**：R6 要求"判定为同一根因复发时，必须同时排查所有消费点"——
但消费点多达 36 处（`in_order` / `transfer` / `sales` / `requisition` / `subcontract` / `check` 等），
靠人记性排查必然遗漏。A11 把 R6 从"靠人记住去查"变成"工具不让写"。

**正确写法**：

```python
wh_stock = get_warehouse_stock_quantities(warehouse)   # 仓库级，绝不回退全局
available = wh_stock.get(material.id, 0.0)
if not is_stock_sufficient(available, quantity):
    return api_error(f'物料 {material.code} 在 {warehouse.name} 库存不足：需 {quantity:g}，可用 {available:g}')
```

**为什么只抓"校验"不抓"展示"**：物料列表的"库存"列、报表文案、排序聚合本来就该用全局合计，
一律禁止会把规则变成噪音，最终被整体忽略。规则的价值在于**精准**，不在于覆盖广。

---

## 七、防反复 BUG 规则（R1–R8，2026-08-28 新增，2026-09-20 补 R8）

> 台账统计显示，大量 BUG 是**同一根因在不同消费点反复出现**（锁×17、多仓库×11、合同×9、分页/翻页×11、重启×6）。R 系列为场景自检规则（人工/AI 执行，暂不做 lint 门禁），与 A1–A10 并列执行；[`AGENTS.md`](./AGENTS.md) 第七节为同源速查版。

### R1 分页默认值不得当业务上限

- **禁止**：数据消费方（前端页面、Android App、AI 工具、脚本）调用列表/明细接口时依赖默认 `page_size` 就当作"全量"。
- **必须**：①显式传足够大的 `page_size` 并按响应 `total_pages` 翻页合并取全；或 ②调用方明确知晓并注释"仅取前 N 条"。
- **新接口**：必须返回完整分页元数据（`total` / `page` / `page_size` / `total_pages`）；汇总统计必须与分页解耦（汇总基于全集，列表基于分页）。
- 实证：BUG-2026-08-28-001（待确认页）、BUG-2026-08-28-002（每日报表）等 10+ 条同类。

### R2 库存/出入库/报表改动必验多仓库边界

改动涉及库存数量、出入库单据、报表聚合时，必须同时验证三个口径，缺一不算完成：

1. **多仓库隔离**：两个及以上仓库之间数据互不串仓（汇总=各仓库之和）。
2. **历史脏数据兼容**：历史 `warehouse`/`location` 为空或解析不到的记录不得导致"查不出来/库存不足"误判。
3. **汇总 = 明细**：报表合计行必须等于明细行全集之和，不得以分页/抽样数据近似。

实证：08-16/08-17/08-23/08-27 系列 20+ 条。

### R3 模板改动必须标重启

- 凡改动 `app/templates/*.html`（Jinja 模板），commit message 与 BUG 台账记录**必须注明「生产需重启 WMS 服务生效」**（生产模式模板有缓存）。

### R4 打印/写库链路必须降级兜底

- 改动打印代理、写库心跳、Spooler/WMI 依赖路径时，必须处理 `database is locked`（busy_timeout + 低频重试 + 降级静默），禁止裸抛 traceback 刷屏；Windows 打印服务异常必须给中文操作指引，不得抛英文原生错误。

### R5 AI 功能必须留人工确认边界与失败回退

- AI 识别/解读/生成的新能力：**低置信度必须回退人工**，禁止 AI 结果不经确认直接写入业务数据；失败/不确定时明确告知"我不确定"，禁止编造输出。

### R6 新 BUG 登记前必查同根因历史

- 登记新 BUG 前必须 grep 台账查同模式历史 BUG；若判定为**同一根因的复发**，必须同时排查并修复**所有同类消费点**（不只修报告的那一处），并在台账注明"同类点已排查"。

### R7 测试模块顶层禁止常驻 push app context（实证：全量 pytest 81~221 项顺序依赖假失败，2026-09-03 治理归零）

> **R7 的机械化防护是 A12**（`scripts/lint_wms_rules.py`，2026-09-19 新增）：扫描 `tests/*.py`，拦截列 0（无缩进）的 `ctx/context .push()/.pop()` 裸调用，跳过三引号字符串块（嵌入子进程脚本不算），把 R7 从"靠人记"变成"工具拦"。行尾 `# allow-ctx-push` 可豁免。

- pytest **先收集（import）全部模块、再执行**。测试文件模块顶层写 `_ctx = app.app_context(); _ctx.push()` 会在收集期把所有模块的 ctx 全部压栈，执行时再各自 pop 会把栈弹乱，残留 ctx 导致**后续模块**的请求内事务/系统设置读取异常（`location_management_enabled` 等读成默认值、LocationInventory 写入丢失等），全量失败项随顺序漂移。
- **必须**：顶层只保留 `_ctx = app.app_context()`，用模块级 autouse fixture 包住 push/pop，例如：
  ```python
  _ctx = app_module.app.app_context()

  @pytest.fixture(autouse=True, scope="module")
  def _module_app_ctx():
      _ctx.push()
      yield
      try:
          _ctx.pop()
      except Exception:
          pass
  ```
- 新增测试文件若沿用 `_ctx` 模板，必须按上述模式，禁止顶层裸 `_ctx.push()`。

### R8 修 BUG 不得引入新 BUG；修不好就别修（净收益原则，2026-09-20 新增）

> 与 `AGENTS.md §七 R8` 同一条文，此处为执行侧细化。R 系列以人工/AI 自检为主。

- **铁律**：一次修复的**净收益必须为正**。带病交付（修了 A 坏了 B）比不修更糟——
  未修的 BUG 在台账里看得见，新引入的 BUG 要等用户在现场踩到才发现。
- **禁止**：①为让测试变绿而放宽/删除既有断言（改测试迁就代码 = 伪修复）；
  ②只跑自己新增的用例就宣称完成；③明知引入新失败仍推送；
  ④口径未定/涉及面过大/无法验证时硬改业务账务逻辑。
- **修复"完成"的六项判据（缺一不得向用户报完成）**：
  1. **修复前基线**：先跑受影响模块全量，记录本来就红的项；
  2. **回归锁**：新增针对本 BUG 的用例；
  3. **回退验证**：回退修复后新用例**必须失败**（否则是无效锁）。
     回退用文件备份法（`cp` 备份 → `git checkout --` → 跑测试 → `cp` 恢复），
     **不要用 `git stash`**（本环境 2026-09-20 曾因 stash 被 SIGTERM 中断损坏仓库）；
  4. **全量 + 相邻**：受影响模块全量 + 相邻模块回归 + `scripts/lint_wms_rules.py` 0 违规；
  5. **CI 实证**：本地无法真实验证者（Android/Kotlin 等）必须等三工作流转绿才算完成；
  6. **登记闭环**：台账写清根因/危害/修复/回归/**生效确认**（A13）。
- **修不好就别修**：无法在可控范围内修好时**只登记**（建议方案 + 生效确认「待确认」），
  代码一行不动，等用户拍板后再纳入明确批次实施（2026-10-25 对齐批次）。
- **已引入新失败**：本任务负责人立即按 R8 回退本任务的修复并重新评估；先协调共享历史和依赖，不得撤销其他任务。其他独立任务继续推进，本任务未通过自身 CI 不得报告完成（2026-11-13）。
- **实证**：2026-09-20 两次"本地看着绿就推送"——①`"$label前一天"` 中文标识符导致
  `compileReleaseKotlin` 失败；②归档误迁 `fix_inventory_check_columns.bat`
  （测试用 `ROOT / "xxx.bat"` 拼接路径，字符串 grep 查不到）导致 CI 单测红灯。

---

## 八、新人上手

1. 克隆仓库：`git clone https://github.com/SIX2090/wms.git`
2. 启用 pre-commit：**`bash .githooks/install-hooks.sh`**（不要手动设、不要 unset）
3. 读 `README.md`、`AGENTS.md`、`DEVELOPMENT_RULES.md`、`WMS_BUG_BASELINE.md`
4. 看 `app/static/js/api.js` 了解 HTTP 调用方式
5. 跑测试：`python3 scripts/verify_wms_bugs.py` `pytest tests/ -q`
6. 验证钩子：`python3 scripts/check_hooks_installed.py`（应输出 `✓ core.hooksPath 已正确指向 .githooks`）

---

## 九、规则扩展流程

要新增一条防 BUG 规则：

1. 在 `scripts/lint_wms_rules.py` 加一个新 Rule 子类
2. 在 `RULES` 字典里注册
3. 更新本文档"防 BUG 规则清单"
4. 提 PR（如果未来加 review 制度）

---

## 十、版本

| 日期 | 修订 | 修订人 |
|---|---|---|
| 2026-07-31 | 初版（A1-A7 7 条规则） | AI + SIX2090 |
| 2026-07-31 | v2：新增 A8（pydantic 必填） + A9（必写测试） | AI + SIX2090 |
| 2026-08-05 | v3：新增 A10（app.py 禁止新增路由，防膨胀） | AI + SIX2090 |
| 2026-08-28 | v4：新增 R1–R6 防反复规则（第七节）；checklist 补 1.4 防反复自检与模板重启项；CI 门禁数字同步真实规模（10 条 A 规则 / 140 项静态回归 / 945 项 pytest / 265 个测试文件）；「六点五」并入 6.3；版本表补齐 | AI + SIX2090 |
| 2026-09-20 | v5：新增 **R8**（修 BUG 不得引入新 BUG；修不好就别修）——修复"完成"六项判据（修复前基线 / 回归锁 / **回退验证** / 全量+相邻 / CI 实证 / 登记闭环）、禁止改测试迁就代码、引入新失败立即 revert、无法修好只登记；第七节标题 R1–R6 → R1–R8（R7 已于 09-19 补登） | AI + SIX2090 |
| 2026-11-01 | 单人 main 开发采用逐项本地提交、相关任务分批推送、批次精确目标完整 CI；区分本地检查点与交付，允许等待期间不冲突的隔离检测/分析。R8、生产及安全边界不变，不改工作流或权限 | AI + SIX2090 |
| 2026-11-13 | 用户授权多个独立任务同时开发、提交、推送并分别验收目标 SHA；取消跨任务全局 CI 等待，明确文件归属、共享 Git 操作协调和任务自身失败闭环；部署仍核对干净已验收快照 | AI + SIX2090 |
