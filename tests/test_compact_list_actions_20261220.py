"""Compact list and workbench actions, independent of transactional document toolbars."""
from pathlib import Path
import re
import unittest

APP = Path(__file__).resolve().parents[1] / 'app'


def source(name):
    return (APP / 'templates' / (name + '.html')).read_text(encoding='utf-8')


class TestCompactActions(unittest.TestCase):
    def test_both_mrp_filters_wrap_beside_local_select_and_clear(self):
        page = source('mrp_workbench')
        assert 'mrp-scope-options' in page
        assert page.count('class="mrp-candidates') == 2
        assert len(re.findall(r'selectAllBoxes\([^\)]*, false\)', page)) >= 2

    def test_both_order_lists_retain_all_secondary_controls(self):
        for direction in ('in', 'out'):
            page = source(direction + '_order')
            assert 'wms_more_dropdown(' in page
            assert page.count(direction + '-order-batch-delete') == 1
            assert page.count(direction + '-order-choose-import') == 1
            assert page.count(direction + '-order-batch-complete') == 1
            assert 'dropdown-divider' in page
        assert 'id="receiptBatch"' in source('in_order')

    def test_simple_list_action_grid(self):
        for name in ('sales_dashboard','sales_outflow_report','print_routing','purchase_order','requisition'):
            assert 'compact-list-actions' in source(name)
        css = (APP / 'static/css/custom.css').read_text(encoding='utf-8')
        assert '.page-header .compact-list-actions' in css

    def test_mobile_row_commands_make_room_for_long_labels(self):
        page = source('bom')
        assert '生成领料草稿' in page and '重算成本' in page
        css = (APP / 'static/css/custom.css').read_text(encoding='utf-8')
        grid = css.split('.wms-mobile-list-card-actions {', 1)[1].split('}', 1)[0]
        controls = css.split('.wms-mobile-list-card-actions a {', 1)[1].split('}', 1)[0]
        assert 'repeat(auto-fit, minmax(min(100%, 8rem), 1fr))' in grid
        assert 'white-space: normal' in controls
        assert 'overflow-wrap: anywhere' in controls

    def test_print_tools_can_collapse_without_losing_elements(self):
        page = source('print_template_editor')
        assert 'id="fmtToolbar"' in page and 'id="btnPreview"' in page
        assert '<details' in page and '<summary' in page
        assert 'min-height: 360px' in page

    def test_project_bom_one_help_and_one_group_of_row_commands(self):
        page = source('project_bom_workbench')
        js = (APP / 'static/js/pages/project-bom-workbench.js').read_text(encoding='utf-8')
        assert page.count('data-a="help"') == 1
        assert "btn('help'," not in js
        for name in ('insert', 'remove', 'batch'):
            assert "['" + name + "'," in js
            assert "btn('" + name + "'," not in js.split("$('#tools').innerHTML =", 1)[1].split("$('#views').hidden", 1)[0]
