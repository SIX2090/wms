from types import SimpleNamespace

import pytest

from services.material_merge_preview import _merged_opening_values


@pytest.mark.parametrize('target,source,expected', [
    ((1.2345, 1.01, 0.82), (0.0001, 1.02, 10200), (1.2346, 2.03, 1.64)),
    ((1, 1.00, 1.00), (1, 1.01, 1.01), (2.0, 2.01, 1.01)),
    ((None, None, 4.555), (0, 0, 2), (0.0, 0.0, 4.56)),
    ((0, 0, None), (0, 0, 3.335), (0.0, 0.0, 3.34)),
])
def test_merged_opening_values(target, source, expected):
    """保留历史期初量四位，单价半分向上，零量时依次取目标、来源单价。"""
    dup = SimpleNamespace(quantity=target[0], amount=target[1], price=target[2])
    row = SimpleNamespace(quantity=source[0], amount=source[1], price=source[2])
    assert _merged_opening_values(dup, row) == expected
