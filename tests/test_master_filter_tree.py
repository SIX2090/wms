"""基础资料分类树的排序、孤立数据、循环和编辑排除规则。"""
from types import SimpleNamespace

from services.master_filters import build_category_parent_options, build_category_tree_rows


def test_walk():
    nodes = [
        SimpleNamespace(id=i, code=code, name=code, parent_id=parent)
        for i, code, parent in [
            (1, 'Z', None), (2, 'A', 99), (3, 'D', 2), (4, 'C', 2),
            (5, 'E', 5), (6, 'F', 7), (7, 'G', 6),
        ]
    ]
    rows = build_category_tree_rows(nodes)
    assert [(r['category'].id, r['level']) for r in rows] == [
        (2, 0), (4, 1), (3, 1), (5, 0), (1, 0), (6, 0), (7, 0),
    ]
    assert rows[0]['has_children'] and not rows[1]['has_children']
    ordered = build_category_tree_rows(nodes, preserve_order=True)
    assert [r['category'].id for r in ordered] == [1, 2, 3, 4, 5, 6, 7]


def test_build_category_parent_options():
    root = SimpleNamespace(id=10, code='A', name='电气', parent_id=None)
    child = SimpleNamespace(id=11, code='B', name='开关', parent_id=10)
    sibling = SimpleNamespace(id=12, code='C', name='灯具', parent_id=10)
    assert build_category_parent_options([child, sibling, root], exclude_id=11) == [
        {'id': 10, 'label': 'A 电气', 'level': 0},
        {'id': 12, 'label': '    └─ C 灯具', 'level': 1},
    ]
    assert build_category_parent_options([]) == []
