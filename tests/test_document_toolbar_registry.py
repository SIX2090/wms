"""All desktop document layouts must participate in the same command-bar contract."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / 'app' / 'templates'

# Explicit entry points (including legacy URLs). Reusing a template for another
# business type requires a separate case, not another copy of the action bar.
SHEETS = {
    '领料单': ('out_order_add', 'out_order_detail'),
    '采购入库': ('in_order_add', 'in_order_detail'),
    '销售出库': ('out_order_add', 'out_order_detail'),
    '采购退货出库': ('out_order_add', 'out_order_detail'),
    '产品入库': ('in_order_add', 'in_order_detail'),
    '销售退货入库': ('sales_return_entry', 'in_order_detail'),
    '其他入库': ('in_order_add', 'in_order_detail'),
    '其他出库': ('out_order_add', 'out_order_detail'),
    '售后出库': ('after_sale_out_add', 'after_sale_out_detail'),
    '采购申请': ('purchase_request_add', 'purchase_request_detail'),
    '采购订单': ('purchase_order_add', 'purchase_order_detail'),
    '销售订单': ('sales_order_add', 'sales_order_edit', 'sales_order_detail'),
    '委外单': ('subcontract', 'subcontract_detail'),
    '委外发料': ('subcontract_issue',),
    '委外收货': ('subcontract_receive',),
    '调拨单': ('document_table_form',),
    '库存调整单': ('adjustment_add',),
    '盘点单': ('document_table_form',),
    '工单领料单': ('document_table_form',),
    'BOM 物料清单': ('document_table_form',),
    '期初库存单': ('opening_stock', 'opening_stock_read'),
    '销售报价': ('sales_quote',),
    '发货信息': ('sales_shipment_form',),
    '生产工单': ('work_order_add', 'work_order_detail'),
    'MRP 计划': ('mrp_detail',),
}


def test_all_sheet_entry_points_use_the_shared_toolbar():
    html = {str(p.relative_to(TEMPLATES).with_suffix('').as_posix()): p.read_text('utf-8')
            for p in TEMPLATES.rglob('*.html')}
    declared = {name for name, text in html.items()
                if re.search(r'{%-?\s*set\s+document_layout\s*=', text)}
    assert declared == {name for names in SHEETS.values() for name in names}
    assert len(SHEETS) >= 25
    base = html['base']
    assert base.count('src="{{ url_for(\'static\', filename=\'js/document-toolbar.js\')') == 1
    assert base.index('js/document-toolbar.js') < base.index('js/document-browse.js')
    assert base.count("include '_document_page.html'") == 1
    for name in declared:
        assert not re.search(r'\bid=["\x27](wmsDocumentPage|wmsDocumentActions|cbGlobalActionBar)["\x27]', html[name]), name
        assert 'WmsDocumentToolbar.mount(' not in html[name], name


def test_registered_types_have_acceptance_rules():
    spec = (ROOT / 'docs/agent/DOCUMENT_PAGE.md').read_text('utf-8')
    table = spec.split('| 单据 | 必须核对的原有能力 |', 1)[1].strip().split('\n\n', 1)[0]
    assert {line.split('|')[1].strip() for line in table.splitlines()[1:]} == set(SHEETS)



def test_registered_get_routes_use_only_the_intended_toolbar():
    """Cover legacy aliases and prevent whole-document controls on child pages."""
    import json
    import subprocess
    import app as w

    routes = [(rule.rule, rule.endpoint) for rule in w.app.url_map.iter_rules()
              if 'GET' in rule.methods]
    result = subprocess.run(
        ['node', str(ROOT / 'tests/document_toolbar_routes.cjs')],
        input=json.dumps(routes), text=True, encoding='utf8',
        capture_output=True, check=True, timeout=45,
    )
    data = json.loads(result.stdout)
    assert data['problems'] == []
    # Check in reverse too. A new alias can reuse a sheet without changing either JS file.
    from inspect import unwrap
    templates = {name + '.html' for names in SHEETS.values() for name in names}
    helpers = {'_render_check_form', '_render_bom_form', '_render_transfer_form', '_render_requisition_form'}
    rendered = set()
    for path, endpoint in routes:
        if endpoint == 'opening_stock_list':  # read-only query passes doc=None
            continue
        code = getattr(unwrap(w.app.view_functions[endpoint]), '__code__', None)
        if code and (templates.intersection(code.co_consts) or helpers.intersection(code.co_names)):
            rendered.add(path)
    registered = {path for path, _, _, sheet, _, modes in data['report'] if sheet or modes}
    assert rendered == registered


def test_same_type_document_links_use_current_tab():
    import subprocess
    subprocess.run(['node', str(ROOT / 'tests/frontend_same_sheet.cjs')], check=True, timeout=30)


def test_purchase_receiving_permission_notice_opts_out_of_global_actions():
    page = (TEMPLATES / 'purchase_in_order_access_denied.html').read_text('utf-8')
    assert '{% block body_class %}wms-no-global-actionbar{% endblock %}' in page
    assert 'document_layout' not in page
    assert 'purchase_order_list' in page
