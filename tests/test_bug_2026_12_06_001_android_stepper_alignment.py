# -*- coding: utf-8 -*-
"""BUG-2026-12-06-001 回归：手机端数量步进器 `-`/`+` 按钮与输入框垂直对齐。

覆盖全系统 5 处 `OutlinedTextField(label=...)` 步进器消费点：
1. ScanScreenBase.kt（入库 / 出库 / 盘点共用「手动添加」弹窗）
2. OpeningStockScreen.kt（期初手动添加、编辑已建账明细、修改数量共 3 处）
3. AiScreens.kt（识物盘点实盘数量步进器）

真实渲染几何坐标验证见 Android 单元测试
`NativeManualQuantityStepperAlignmentTest.kt`。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms"


def _read(relative: str) -> str:
    return (SRC / relative).read_text(encoding="utf-8")


def _field_block(src: str, value_var: str) -> str:
    m = re.search(rf"OutlinedTextField\s*\(\s*value\s*=\s*{re.escape(value_var)}\s*,", src)
    assert m, f"未找到 value = {value_var} 的 OutlinedTextField"
    start = src.index("(", m.start())
    depth = 0
    for idx in range(start, len(src)):
        ch = src[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return src[start : idx + 1]
    raise AssertionError(f"value = {value_var} 的 OutlinedTextField 括号未闭合")


def test_shared_stepper_alignment_primitives_defined():
    components = _read("ui/components/WmsComponents.kt")
    assert "internal val QuantityStepperButtonTopOffset = 8.dp" in components
    assert "internal fun QuantityStepperSupportingText(" in components


def test_manual_dialog_supporting_text_decoupled_from_outlined_text_field():
    for rel in ("ui/screens/ScanScreenBase.kt", "ui/screens/OpeningStockScreen.kt"):
        src = _read(rel)
        qty_field = _field_block(src, "manualQty")
        assert "supportingText" not in qty_field, (
            f"{rel} 的 manualQty OutlinedTextField 内仍嵌有 supportingText，"
            "会撑高输入框底部导致 -/+ 按钮与输入框错位"
        )
        assert "QuantityStepperSupportingText(" in src, (
            f"{rel} 必须在步进器行下方渲染 QuantityStepperSupportingText"
        )


def test_all_five_labeled_quantity_steppers_apply_top_offset():
    expectations = (
        ("ui/screens/ScanScreenBase.kt", 2),      # 1 处步进器（-/+ 共 2 个按钮）
        ("ui/screens/OpeningStockScreen.kt", 6),  # 3 处步进器（-/+ 共 6 个按钮）
        ("ui/screens/AiScreens.kt", 2),           # 1 处步进器（-/+ 共 2 个按钮）
    )
    pattern = re.compile(
        r"\.padding\(\s*top\s*=\s*QuantityStepperButtonTopOffset\s*\)\s*\.size\(\s*WmsDimens\.TouchTargetMin\s*\)"
    )
    for rel, expected_count in expectations:
        src = _read(rel)
        found = len(pattern.findall(src))
        assert found == expected_count, (
            f"{rel} 期望 {expected_count} 个带 QuantityStepperButtonTopOffset 的步进按钮，实际 {found}"
        )
