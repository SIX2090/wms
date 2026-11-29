"""Isolated Excel dimension and paper-setting round trips."""
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def use_local_print_engine(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "app"))


def test_reset_dimensions_after_moving_rows_and_columns(tmp_path):
    from openpyxl import Workbook, load_workbook
    from print_fill import apply_print_template_grid, serialize_print_template_grid

    path = tmp_path / 'dimensions.xlsx'
    workbook = Workbook()
    sheet = workbook.active
    sheet['A1'] = '标题'
    sheet.sheet_format.defaultColWidth = 11
    sheet.sheet_format.defaultRowHeight = 18
    sheet.column_dimensions.group('B', 'D', outline_level=1)
    sheet.column_dimensions['B'].width = 19
    sheet.column_dimensions['E'].width = 23
    sheet.row_dimensions[1].height = 30
    sheet.row_dimensions[1].hidden = True
    sheet.row_dimensions[3].height = 44
    sheet_name = sheet.title
    workbook.save(path)
    workbook.close()

    original = serialize_print_template_grid(path)['sheets'][0]
    assert original['max_row'] == 3 and original['max_col'] == 5
    assert original['col_widths'] == {'2': 19, '3': 19, '4': 19, '5': 23}
    assert original['row_heights'] == {'1': 30, '3': 44}
    assert original['default_col_width'] == 11 and original['default_row_height'] == 18

    out = apply_print_template_grid(path, [{
        'name': sheet_name,
        'col_widths': {'2': None, '3': 21, '5': None},
        'row_heights': {'1': None, '2': 30, '3': None},
    }])
    grid = serialize_print_template_grid(out)['sheets'][0]
    assert grid['col_widths'] == {'2': 11, '3': 21, '4': 19}
    assert grid['row_heights'] == {'2': 30}
    out.seek(0)
    workbook = load_workbook(out)
    sheet = workbook.active
    assert sheet.row_dimensions[1].hidden
    assert sheet.row_dimensions[1].height is None
    assert sheet.column_dimensions['B'].outlineLevel == 1
    assert sheet.column_dimensions['C'].outlineLevel == 1
    assert 'E' not in sheet.column_dimensions
    workbook.close()


@pytest.mark.parametrize(('updated_widths', 'expected_widths'), [
    ({'3': 21}, {'2': 19, '3': 21, '4': 25, '5': 19, '6': 19}),
    ({'4': None}, {'2': 19, '3': 19, '5': 19, '6': 19}),
])
def test_edit_column_width_with_an_independent_dimension_inside_group(
    tmp_path, updated_widths, expected_widths
):
    from openpyxl import Workbook
    from print_fill import apply_print_template_grid, serialize_print_template_grid

    path = tmp_path / 'grouped-columns.xlsx'
    workbook = Workbook()
    sheet = workbook.active
    sheet.column_dimensions.group('B', 'F', outline_level=1)
    sheet.column_dimensions['B'].width = 19
    sheet.column_dimensions['D'].width = 25
    sheet_name = sheet.title
    workbook.save(path)
    workbook.close()

    out = apply_print_template_grid(path, [{'name': sheet_name, 'col_widths': updated_widths}])
    assert serialize_print_template_grid(out)['sheets'][0]['col_widths'] == expected_widths


def test_b5_editor_uses_jis_dimensions_for_landscape_workbook(tmp_path):
    from openpyxl import Workbook
    from print_fill import serialize_print_template_grid

    path = tmp_path / 'b5.xlsx'
    workbook = Workbook()
    workbook.active.page_setup.paperSize = 13
    workbook.active.page_setup.orientation = 'landscape'
    workbook.save(path)
    workbook.close()

    page = serialize_print_template_grid(path)['sheets'][0]['page_setup']
    assert (page['size'], page['orient'], page['w'], page['h']) == ('B5', 'landscape', 182, 257)
