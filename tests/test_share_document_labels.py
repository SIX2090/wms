"""Check that generated share files use the business identity of the saved document."""
from types import SimpleNamespace
import pytest
from PIL import ImageDraw
from pypdf import PdfReader
import app as w
from tests.test_deep_audit_batch3_price_switch_20261209 import price_env
from tests.test_quantity_mode_share import _share_order


@pytest.mark.parametrize('kind', ['pdf', 'image'])
@pytest.mark.parametrize('module, operation, title, party, date_label, detail', [
    ('out_order', '销售出库', '销售出库单', '客户', '出库日期', '出库明细'),
    ('out_order', '采购退货出库', '采购退货出库单', '供应商', '出库日期', '出库明细'),
    ('out_order', '其他出库', '其他出库单', '客户/领用单位', '出库日期', '出库明细'),
    ('out_order', '领料单', '领料单', '领料部门', '领料日期', '领料明细'),
    ('in_order', '产品入库', '产品入库单', '客户', '入库日期', '入库明细'),
    ('in_order', '采购入库', '采购入库单', '供应商', '入库日期', '入库明细'),
    ('in_order', '销售退货入库', '销售退货入库单', '退货客户', '入库日期', '入库明细'),
    ('in_order', '其他入库', '其他入库单', '客户', '入库日期', '入库明细'),
])
def test_share_order_labels(price_env, monkeypatch, kind, module, operation, title, party, date_label, detail):
    drawn = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, 'text', record)
    order = _share_order([('个', 2)])
    order.business_type = operation
    order.customer = SimpleNamespace(name='甲方') if module == 'in_order' else '乙方'
    expected = ('合成供应商' if operation == '采购入库' else '甲方') if module == 'in_order' else '乙方'
    with w.app.app_context():
        output, _ = getattr(w, '_build_order_share_' + kind)(order, module)
        text = (''.join(page.extract_text() for page in PdfReader(output).pages)
                if kind == 'pdf' else ''.join(drawn))
    compact = ''.join(text.split())
    assert title + '：UNIT-95' in compact
    assert party + expected in compact
    assert date_label in compact and detail in compact
    if operation != '领料单':
        assert '领料单' not in compact and '领料部门' not in compact
    if operation in ('产品入库', '销售退货入库', '其他入库'):
        assert '合成供应商' not in compact
