"""BUG-2026-10-25-007: zero prices survive actual Excel label preview and Excel GETs."""
import io
import json
import re
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook


@pytest.fixture
def label_price_gets(tmp_path, monkeypatch):
    from app import app, db, User, Material, ExcelPrintTemplate

    monkeypatch.setitem(app.config, 'TESTING', True)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    static = tmp_path / 'static'
    template_dir = static / 'uploads' / 'print_templates'
    template_dir.mkdir(parents=True)
    workbook = Workbook()
    workbook.active.append(['Code', 'Price'])
    workbook.active.append(['{item.code}', '{item.price}'])
    workbook.save(template_dir / 'zero-price.xlsx')
    monkeypatch.setattr(app, 'static_folder', str(static))
    with app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        user = User(username='label-zero-fixture', role='admin',
                    password_hash='unused', must_change_password=False)
        materials = [Material(code='ZERO', name='零价', price=Decimal('0')),
                     Material(code='NONE', name='未填写', price=1),
                     Material(code='POS', name='正价', price=12.5)]
        excel = ExcelPrintTemplate(name='零价', target_type='label', target_code='material_label',
                                   template_type='excel', is_default=True,
                                   excel_template_path='/static/uploads/print_templates/zero-price.xlsx')
        db.session.add_all([user, *materials, excel])
        db.session.commit()
        # Set after INSERT so the model's default=0 does not replace explicit None.
        materials[1].price = None
        db.session.commit()
        ids = [material.id for material in materials]
        user_id, excel_id = user.id, excel.id
        before = [(material.id, material.price) for material in materials]
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user_id)
        session['_fresh'] = True
    yield client, ids, excel_id
    with app.app_context():
        after = [(db.session.get(Material, mid).id, db.session.get(Material, mid).price)
                 for mid in ids]
        assert after == before, 'label GETs must not change prices'
        db.session.remove()
        db.drop_all()


def test_actual_batch_get_serializes_zero_without_replacing_empty_price(label_price_gets):
    client, ids, _ = label_price_gets
    response = client.get('/label/batch_print?ids=' + ','.join(map(str, ids)))
    assert response.status_code == 200
    binding = re.search(r'var MATERIALS\s*=\s*(.*?);', response.get_data(as_text=True))
    assert binding
    data = json.loads(binding.group(1))
    assert [(row['code'], row['price']) for row in data] == [
        ('ZERO', '0.0'), ('NONE', ''), ('POS', '12.5')]


def test_actual_excel_preview_keeps_zero_and_none_distinct(label_price_gets):
    client, ids, excel_id = label_price_gets
    response = client.get('/label/excel_preview?ids=' + ','.join(map(str, ids))
                          + f'&template_id={excel_id}')
    assert response.status_code == 200
    labels = response.json['labels']
    assert len(labels) == 3
    prices = [next(c['text'] for c in label['cells'] if c['text'] not in ('Code', 'Price', 'ZERO', 'NONE', 'POS'))
              for label in labels]
    assert prices == ['0.0', '', '12.5']


def test_actual_excel_get_fills_zero_in_real_workbook(label_price_gets):
    client, ids, excel_id = label_price_gets
    response = client.get('/label/batch_print_excel?ids=' + ','.join(map(str, ids))
                          + f'&template_id={excel_id}')
    assert response.status_code == 200
    assert response.mimetype == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    workbook = load_workbook(io.BytesIO(response.data))
    rows = list(workbook.active.iter_rows(values_only=True))
    assert rows == [('Code', 'Price'), ('ZERO', '0.0'), ('NONE', None), ('POS', '12.5')]
