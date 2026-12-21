"""Exercise real downloads. Inspect PDF text and every PNG drawing call without sending a message."""
import io
import json
from datetime import date, datetime
from types import SimpleNamespace as Obj

import pytest

from PIL import Image, ImageDraw
from pypdf import PdfReader

import app as w
from tests.test_deep_audit_batch3_price_switch_20261209 import price_env
from utils import ASSIGNABLE_ROLES


def test_quantity_mode_order_share_files(price_env, monkeypatch):
    _, ids = price_env
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        origin = w.User.query.filter_by(username='admin').one()
        actors = {}
        for role in sorted(ASSIGNABLE_ROLES):
            actor = w.User(username='file_' + role, role=role, status='normal',
                           must_change_password=False, password_hash=origin.password_hash)
            w.db.session.add(actor)
            w.db.session.flush()
            actors[role] = str(actor.get_id())
        w.db.session.commit()
        before = w.StockTransaction.query.count()

    drawn = []
    original = ImageDraw.ImageDraw.text

    def recording(draw, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, 'text', recording)
    mismatches = []
    for enabled in (True, False):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            w.db.session.commit()
        for role, actor_id in actors.items():
            client = w.app.test_client()
            with client.session_transaction() as session:
                session['_user_id'] = actor_id
                session['_fresh'] = True
            allowed = role in {'admin', 'warehouse', 'finance', 'purchase', 'sales', 'production'}
            for key, oid, number, total in [('in_order', ids['ino'], 'IN1', '777.70'),
                                             ('out_order', ids['outo'], 'OUT1', '388.85')]:
                for kind in ('pdf', 'image'):
                    path = f'/api/share_{kind}/{key}/{oid}'
                    drawn.clear()
                    response = client.get(path)
                    if allowed:
                        assert response.status_code == 200
                        if kind == 'pdf':
                            assert response.mimetype == 'application/pdf'
                            reader = PdfReader(io.BytesIO(response.data))
                            content = '\n'.join(page.extract_text() for page in reader.pages)
                        else:
                            assert response.mimetype == 'image/png'
                            with Image.open(io.BytesIO(response.data)) as image:
                                assert image.format == 'PNG'
                                image.verify()
                            content = '\n'.join(drawn)
                        assert number in content and 'M1' in content, content
                    else:
                        assert response.status_code == 403
                        content = response.get_data(as_text=True)
                        assert number not in content
                    found = [value for value in ('77.77', total) if value in content]
                    required = ['77.77', total] if enabled and allowed else []
                    passed = found == required and (not required or content.count(total) == 3)
                    if not required:
                        passed = passed and not any(label in content for label in ('单价', '金额', '¥'))
                    row = dict(role=role, enabled=enabled, path=path, status=response.status_code,
                               expected=200 if allowed else 403, required=required, observed=found,
                               total_count=content.count(total), result=passed)
                    print('ENG95_SHARE ' + json.dumps(row), flush=True)
                    if not passed:
                        mismatches.append(row)
    with w.app.app_context():
        assert w.StockTransaction.query.count() == before
    assert not mismatches, mismatches


def _share_order(entries):
    return Obj(order_no='UNIT-95', date=date(2026, 12, 20), supplier=Obj(name='合成供应商'),
               operator=Obj(username='合成操作人'), customer='合成客户', purpose='核验',
               business_type='其他', warehouse='合成仓', status='completed', remark='测试',
               created_at=datetime(2026, 12, 20),
               items=[Obj(quantity=qty, price=3.5, amount=3.5 * qty,
                          material=Obj(name='合成物料', code=f'M{i}', spec='S', unit=Obj(name=unit), stock=100))
                      for i, (unit, qty) in enumerate(entries, 1)])


@pytest.mark.parametrize('kind', ['pdf', 'image'])
@pytest.mark.parametrize('enabled', [False, True])
def test_share_quantity_summary(price_env, monkeypatch, kind, enabled):
    drawn = []
    original = ImageDraw.ImageDraw.text

    def recording(draw, xy, text, *args, **kwargs):
        drawn.append((text, draw.textbbox(xy, text, font=kwargs['font'])))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, 'text', recording)
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
        for entries, expected in [
            ([('个', 10), ('箱', 5), ('个', 2)], '12个/5箱'),
            ([('个', 10), ('个', 2)], '12.00'),
            ([('长单位01', 1), ('长单位02', 2)], '1长单位01/2长单位02'),
            ([], '0.00'),
        ]:
            drawn.clear()
            output, _ = getattr(w, '_build_order_share_' + kind)(_share_order(entries), 'in_order')
            if kind == 'pdf':
                text = ''.join(page.extract_text() for page in PdfReader(output).pages)
            else:
                text = ''.join(t for t, _ in drawn)
                footer_top = next(box[1] for t, box in drawn if t.startswith('生成时间'))
                assert all(box[3] < footer_top for t, box in drawn if not t.startswith('生成时间'))
            text = ''.join(text.split())
            assert '合计' + expected in text
            assert '总数量' not in text
            if '长单位' in expected:
                assert text.count('长单位01') == text.count('长单位02') == 2
            if enabled:
                assert '总金额' in text
            else:
                assert f'明细行数{len(entries)}' in text and '金额' not in text


def _check_source_quantity_files(builder, module_key, kind, enabled, monkeypatch):
    drawn = []
    original = ImageDraw.ImageDraw.text

    def recording(draw, xy, text, *args, **kwargs):
        drawn.append((str(text), draw.textbbox(xy, text, font=kwargs['font'])))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, 'text', recording)
    for entries, expected in [
        ([('套', 0.0001), ('箱', 1), ('套', 1.235)], '1.2351套/1箱'),
        ([('套', 0.0001), ('套', 1.235)], '1.2351'),
        ([('套', 123456.7891)], '123456.7891'),
    ]:
        order = _share_order(entries)
        order.business_type = '销售出库' if module_key == 'out_order' else '销售退货入库'
        order.items[0].material.stock = 12345.6789
        if expected == '123456.7891':
            order.items[0].price = 1234.56
            order.items[0].amount = 152414813.55
        drawn.clear()
        output, _ = builder(order, module_key)
        if kind == 'pdf':
            text = ''.join(page.extract_text() for page in PdfReader(output).pages)
        else:
            with Image.open(output) as image:
                assert image.format == 'PNG'
                image.verify()
            text = ''.join(t for t, _ in drawn)
            footer_top = next(box[1] for t, box in drawn if t.startswith('生成时间'))
            assert all(box[3] < footer_top for t, box in drawn if not t.startswith('生成时间'))
        details, sep, total = ''.join(text.split()).partition('合计')
        assert '12345.6789' in details
        for _, quantity in entries:
            assert ('1.00' if quantity == 1 else str(quantity)) in details
        assert sep and total.startswith(expected)
        if expected == '123456.7891':
            assert ('¥152414813.55' in details) == enabled
            assert ('¥1234.56' in details) == enabled
        if enabled:
            assert '总金额' in text
        else:
            assert '金额' not in text and '¥' not in text


@pytest.mark.parametrize('module_key', ['in_order', 'out_order'])
@pytest.mark.parametrize('kind', ['pdf', 'image'])
@pytest.mark.parametrize('enabled', [False, True])
def test_share_pdf_qty(price_env, monkeypatch, module_key, kind, enabled):
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
        w.db.session.commit()
        builder = getattr(w, '_build_order_share_' + kind)
        _check_source_quantity_files(builder, module_key, kind, enabled, monkeypatch)
