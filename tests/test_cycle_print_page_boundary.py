"""The workbook engine validates paper independently of the print editor routes."""
import math

import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from print_fill import _apply_sheet_page_setup
from services.print_page_setup import _PageSetupModel


def test_validate_size():
    assert _PageSetupModel.model_validate({'size': 'B5'}).size == 'B5'
    with pytest.raises(ValidationError, match='纸张大小无效'):
        _PageSetupModel.model_validate({'size': 'unexpected'})


def test_validate_orientation():
    assert _PageSetupModel.model_validate({'orient': 'landscape'}).orient == 'landscape'
    with pytest.raises(ValidationError, match='纸张方向无效'):
        _PageSetupModel.model_validate({'orient': 'unexpected'})


def test_apply_sheet_page_setup():
    wb = Workbook()
    try:
        sheet = wb.active
        _apply_sheet_page_setup(sheet, {'size': 'A5', 'orient': 'landscape', 'mt': 18, 'scale': 88})
        assert sheet.page_setup.paperSize == int(sheet.PAPERSIZE_A5)
        assert sheet.page_setup.orientation == 'landscape'
        assert sheet.page_setup.scale == 88
        assert math.isclose(sheet.page_margins.top, 18 / 25.4)
        with pytest.raises(ValidationError):
            _apply_sheet_page_setup(sheet, {'size': 'B5', 'mt': -1})
        assert sheet.page_setup.paperSize == int(sheet.PAPERSIZE_A5)
        assert math.isclose(sheet.page_margins.top, 18 / 25.4)
    finally:
        wb.close()


def test_template_routes_share_edit_lock():
    from routes import print_template_center, print_template_editor
    from services.print_template_locks import _get_template_edit_lock

    assert print_template_center._get_template_edit_lock is _get_template_edit_lock
    assert print_template_editor._get_template_edit_lock is _get_template_edit_lock
    assert _get_template_edit_lock('global', 19) is _get_template_edit_lock('global', '19')
    assert _get_template_edit_lock('global', 19) is not _get_template_edit_lock('in_order', 19)
