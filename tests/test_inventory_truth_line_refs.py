# -*- coding: utf-8 -*-
"""P1-8 防腐（卡片 4 升级）：校验 INVENTORY_TRUTH.md 中的「模块::符号」归属与代码唯一存在性。

2026-12-15（卡片 4）升级说明：
旧版按固定行号双向锁死（`app/app.py:5376` 等），导致 app.py 任意增删空行或迁出无关函数
都会触发大面积行号假红，阻碍渐进式拆分重构。
现升级为更稳健的「模块归属 + 符号唯一存在」契约（断言不削弱，只消除行号噪音）：
  1. 代码侧：REFS 中每个符号必须在指定模块（及锚点函数/类）内真实且唯一存在；
  2. 文档侧：INVENTORY_TRUTH.md 必须准确引用对应的 `模块::符号` 锚点；
  3. 防回退：禁止在 INVENTORY_TRUTH.md 中重新写入易腐的 `app/app.py:<行号>` 硬编码行号。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# (符号文本, 模块路径, 锚点函数/类, 文档中的稳定符号标识) —— 与 INVENTORY_TRUTH.md 逐条对应。
REFS = [
    ("def deduct_stock_atomic(", "app/services/stock_primitives.py", None, "app/services/stock_primitives.py::deduct_stock_atomic"),
    ("def add_stock(", "app/services/stock_primitives.py", None, "app/services/stock_primitives.py::add_stock"),
    ("def _apply_opening_stock_balance(", "app/services/opening_lines.py", None, "app/services/opening_lines.py::_apply_opening_stock_balance"),
    ("def add_stock_transaction(", "app/services/stock_primitives.py", None, "app/services/stock_primitives.py::add_stock_transaction"),
    ("def add_location_inventory_atomic(", "app/services/stock_primitives.py", None, "app/services/stock_primitives.py::add_location_inventory_atomic"),
    ("def deduct_location_inventory_atomic(", "app/services/stock_primitives.py", None, "app/services/stock_primitives.py::deduct_location_inventory_atomic"),
    ("def update_location_inventory(", "app/services/stock_primitives.py", None, "app/services/stock_primitives.py::update_location_inventory"),
    ("def backfill_stock_txn_warehouse_id(", "app/services/stock_warehouse_backfill.py", None, "app/services/stock_warehouse_backfill.py::backfill_stock_txn_warehouse_id"),
    ("def _material_stock_unattributed(", "app/services/stock_primitives.py", None, "app/services/stock_primitives.py::_material_stock_unattributed"),
    # 单仓库短路（文档 §3.3 (a)，在 get_warehouse_stock_quantities 内部）。
    ("if Warehouse.query.count() == 1:", "app/services/stock_primitives.py",
     "def get_warehouse_stock_quantities(", "app/services/stock_primitives.py::get_warehouse_stock_quantities"),
    # 列定义：位于模型文件 app/models/inventory.py 的 StockTransaction 类内。
    ("warehouse_id = db.Column(db.Integer, db.ForeignKey('warehouse.id'))",
     "app/models/inventory.py", "class StockTransaction", "app/models/inventory.py::StockTransaction.warehouse_id"),
]


def _locate_in_text(source: str, rel: str, needle: str, anchor: str | None = None) -> int:
    """在 source 中定位 needle（1-based 行号）；提供 anchor 时限定在该顶层函数/类体内。"""
    lines = source.splitlines()
    start = 0
    end = len(lines)
    if anchor is not None:
        anchor_idx = None
        for i, line in enumerate(lines):
            if anchor in line:
                anchor_idx = i
                break
        if anchor_idx is None:
            raise AssertionError(f"{rel} 中找不到锚点 {anchor!r}")
        start = anchor_idx
        # 若能从 AST 拿到该锚点函数/类的精确范围，限定在其定义体内
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.lineno - 1 == anchor_idx:
                end = node.end_lineno or end
                break
    hits = [i + 1 for i in range(start, end) if needle in lines[i]]
    if not hits:
        raise AssertionError(
            f"{rel} 中找不到 {needle!r}（锚点 {anchor!r} 内）——"
            f"符号被改名、迁移或删除，请同步更新 INVENTORY_TRUTH.md 与本文件的 REFS 清单。"
        )
    assert len(hits) == 1, f"{rel} 中 {needle!r} 出现多处定义/匹配（行 {hits}），请消歧"
    return hits[0]


def _locate(rel: str, needle: str, anchor: str | None = None) -> int:
    source = (ROOT / rel).read_text(encoding="utf-8")
    return _locate_in_text(source, rel, needle, anchor)


@pytest.mark.parametrize("needle,rel,anchor,_doc_ref", REFS)
def test_symbol_locatable_in_code(needle, rel, anchor, _doc_ref):
    """引用的符号必须在对应模块及锚点内唯一存在（删改或迁模块未同步即红）。"""
    _locate(rel, needle, anchor)


@pytest.mark.parametrize("needle,rel,anchor,doc_ref", REFS)
def test_doc_cites_current_symbol(needle, rel, anchor, doc_ref):
    """INVENTORY_TRUTH.md 必须准确引用符号的当前模块归属（模块::符号）。"""
    _locate(rel, needle, anchor)
    doc = (ROOT / "INVENTORY_TRUTH.md").read_text(encoding="utf-8")
    assert doc_ref in doc, (
        f"INVENTORY_TRUTH.md 缺少符号引用 {doc_ref!r}——"
        f"请同步文档中的模块与符号归属。"
    )


def test_doc_has_no_stale_line_references():
    """禁止在 INVENTORY_TRUTH.md 中残留易腐的硬编码行号引用，且所有模块::符号均在清单内。"""
    paths = "|".join(re.escape(rel) for rel in sorted({"app/app.py"} | {rel for _, rel, _, _ in REFS}))
    doc = (ROOT / "INVENTORY_TRUTH.md").read_text(encoding="utf-8")
    brittle_lines = sorted(set(re.findall(rf"(?:{paths}):\d+\b", doc)))
    assert not brittle_lines, (
        f"INVENTORY_TRUTH.md 不应再使用易腐硬编码行号（请改用 模块::符号）：{brittle_lines}"
    )
    expected_refs = {doc_ref for _, _, _, doc_ref in REFS}
    actual_refs = set(re.findall(rf"(?:{paths})::[A-Za-z_][A-Za-z0-9_.]*", doc))
    unexpected = actual_refs - expected_refs
    assert not unexpected, f"INVENTORY_TRUTH.md 有未纳入 REFS 清单的符号引用：{sorted(unexpected)}"


def test_unrelated_line_shift_does_not_break_symbol_locator():
    """回归：文件前部增删无关空行/代码时，符号定位仍稳定通过；删除符号则立刻失败。"""
    source = (ROOT / "app/services/stock_primitives.py").read_text(encoding="utf-8")
    shifted = "\n" * 50 + source
    line_orig = _locate_in_text(source, "app/services/stock_primitives.py", "def deduct_stock_atomic(", None)
    line_shifted = _locate_in_text(shifted, "app/services/stock_primitives.py", "def deduct_stock_atomic(", None)
    assert line_shifted == line_orig + 50
    with pytest.raises(AssertionError):
        _locate_in_text(
            source.replace("def deduct_stock_atomic(", "def renamed_deduct_stock_atomic(", 1),
            "app/services/stock_primitives.py",
            "def deduct_stock_atomic(",
            None,
        )
