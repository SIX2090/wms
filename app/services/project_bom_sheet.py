"""Engineering BOM source lines. Only the server-calculated plan enters supply."""
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
import re
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from services.project_bom import prepare_project_bom_rows


# Discrete inventory units round the group's reserve up once. Other units keep
# the same two decimal places as the existing engineering material ledger.
PIECE_UNITS = ('个', '只', '件', '套', '台', '根', '张', '片', '支', '条', '颗', '对', '盒', '包', '卷', '盘', '块', 'PCS', 'pcs')


class SourceLine(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,80}$')
    # Accept previous clients without carrying source page numbers into new snapshots.
    page: int | None = Field(default=None, exclude=True, ge=1, le=9999)
    cab: str = Field(default='', max_length=100)
    pos: str = Field(default='', max_length=100)
    note: str = Field(default='', max_length=500)
    code: str = Field(max_length=50)
    unit: str = Field(max_length=50)
    qty: str = Field(max_length=24)
    mode: Literal['历史汇总', '待核对', '无需预留', '百分比', '固定量', '已含损耗']
    arg: str = Field(default='', max_length=24)
    ack: bool = False


class SheetCursor(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(max_length=80)
    k: str = Field(max_length=20)
    page: int | None = Field(default=None, exclude=True, ge=0, le=9999)
    cab: str = Field(max_length=100)


class SheetInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    revision_id: PositiveInt | None
    impact_token: str | None = Field(default=None, max_length=64)
    cursor: SheetCursor | None = None
    token: str = Field(max_length=40)
    scope: Literal['', '工程', '分柜']
    rows: list[SourceLine] = Field(max_length=2000)
    note: str = Field(default='', max_length=500)


def _amount(text, whole, idx):
    if re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', text):
        value = Decimal(text)
        if 0 < value <= 999999999 and (not whole or value == int(value)):
            value = value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if value > 0:
                return value
    raise ValueError(f'第 {idx} 行请核对数量和单位，整件用整数，其他最多两位小数')


def calculate_sheet_totals(sheet, current, *, preview=False):
    """Group source lines, keeping included losses separate from extra reserves."""
    if not sheet.rows or (not preview and not sheet.note.strip()):
        raise ValueError('请填写明细和变更说明')
    counts = Counter(line.code for line in sheet.rows)
    groups, units, totals = {}, {}, defaultdict(Decimal)
    for idx, line in enumerate(sheet.rows, 1):
        code, unit, mode = line.code, line.unit, line.mode
        if mode == '历史汇总' and not line.id.startswith('legacy-'):
            raise ValueError(f'第 {idx} 行请核对损耗方式')
        if line.cab != line.cab.strip() or not code.strip() or code != code.strip() or not unit.strip() or unit != units.setdefault(code, unit):
            raise ValueError(f'第 {idx} 行物料编码或库存单位无效')
        if counts[code] > 1 and not line.ack:
            raise ValueError(f'第 {idx} 行请确认重复来源')
        if mode == '待核对' or (not sheet.scope and mode in ('百分比', '固定量')):
            raise ValueError(f'第 {idx} 行请明确损耗方式和预留范围')
        if sheet.scope == '分柜' and not line.cab.strip():
            raise ValueError(f'第 {idx} 行请填写柜号')
        whole = unit in PIECE_UNITS
        qty = _amount(line.qty, whole, idx)
        arg = Decimal(0)
        if mode in ('固定量', '百分比'):
            arg = _amount(line.arg, whole and mode == '固定量', idx)
            if mode == '百分比' and arg >= 100:
                raise ValueError(f'第 {idx} 行损耗率必须小于 100%')
        elif line.arg:
            raise ValueError(f'第 {idx} 行无需损耗参数')
        key = (code, line.cab.strip() if sheet.scope == '分柜' else '', mode, arg if mode == '百分比' else 0)
        previous, fixed = groups.get(key, (Decimal(0), arg))
        if fixed != arg:
            raise ValueError(f'第 {idx} 行同组固定预留不一致')
        groups[key] = previous + qty, arg

    for (code, _, mode, _rate), (qty, arg) in groups.items():
        reserve = arg
        if mode == '百分比':
            whole = units[code] in PIECE_UNITS
            reserve = (qty * arg / 100).quantize(Decimal('1' if whole else '0.01'),
                                                 rounding=ROUND_CEILING if whole else ROUND_HALF_UP)
        totals[code] += qty + reserve
    items = [SimpleNamespace(code=code, quantity=qty, unit=units[code], remove=False)
             for code, qty in totals.items()]
    candidate = prepare_project_bom_rows(current, items, replace=True)
    if any(row['unit_name'] != units[row['code']] for row in candidate.values()):
        raise ValueError('库存单位已变更，请刷新后核对')
    return candidate
