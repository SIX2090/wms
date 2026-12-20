"""Regression checks for the shared document field-settings panel."""

from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
APP_JS = (ROOT / "app/static/js/app.js").read_text(encoding="utf-8")
JS = (ROOT / "app/static/js/field-settings.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/css/field-settings.css").read_text(encoding="utf-8")


def require(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"PASS {message}")


require("window.WmsFieldSettings" in JS, "共享栏目设置 API 已注册")
require("wms:field-settings:v3:" in JS and "localStorage.setItem" in JS, "设置按页面持久化")
require("data-fs-tab=\"head\"" in JS and "data-fs-tab=\"detail\"" in JS, "提供表头和明细页签")
require("data-fs-tab=\"summary\"" in JS and "data-fs-tab=\"foot\"" in JS, "提供汇总和表尾页签")
require("data-fs-search" in JS and "data-fs-locate" in JS, "支持字段搜索和定位")
require(all(token in JS for token in ('data-fs-move=\"top\"', 'data-fs-move=\"up\"', 'data-fs-move=\"down\"', 'data-fs-move=\"bottom\"')), "支持置顶、上移、下移和置底")
require("state.labels" in JS and "setHeaderLabel" in JS, "支持修改显示名称")
require("state.hidden" in JS and "wms-field-column-hidden" in JS, "支持显示和隐藏字段")
require("column && !column.locked" in JS and "fieldSettingsRequired === 'true'" in JS, "显式必显的字段不能被旧设置隐藏")
# 合同编号和工程名称已改为可选业务字段；直接验证隐藏、重排、刷新及锁定的结构列。
for layout in ("plain", "report", "dynamic"):
    subprocess.run(
        ["node", str(ROOT / "tests/frontend_field_settings_runtime.cjs"), str(ROOT), f"business-columns-{layout}"],
        check=True, timeout=25,
    )
for scenario in ("document-head-picking", "document-head-purchase", "document-head-purchase-checked", "document-summary-footer"):
    subprocess.run(
        ["node", str(ROOT / "tests/frontend_field_settings_runtime.cjs"), str(ROOT), scenario],
        check=True, timeout=25,
    )
for scenario in ("material", "material-mobile", "bom"):
    subprocess.run(
        ["node", str(ROOT / "tests/frontend_adapter_labels_runtime.cjs"), str(ROOT), scenario],
        check=True, timeout=25,
    )
require("MutationObserver" in JS, "动态新增明细行自动应用设置")
require("prepareTable" in JS and "column_" in JS, "未标注列键的旧单据自动兼容")
require("[hidden]{display:none!important}" in CSS, "弹窗关闭状态可靠")
require("@media(max-width:640px)" in CSS, "移动端布局已适配")
require("window.WmsFillDown" in APP_JS and "wms-fill-down-btn" in APP_JS, "全局明细字段向下填充已注册")
require("table.addEventListener('focusin'" in APP_JS, "向下填充以当前编辑行作为起点")
require("control.dispatchEvent(new Event('input'" in APP_JS and "control.dispatchEvent(new Event('change'" in APP_JS, "填充后触发金额等联动计算")
excluded_line = next(line for line in APP_JS.splitlines() if "var excludedKeys = new Set" in line)
require("contract_no" not in excluded_line and "project_name" not in excluded_line, "合同编号和工程名称支持向下填充")

print("PASS FIELD-SETTINGS: shared T+-style field settings verified")
