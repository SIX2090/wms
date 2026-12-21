"""One real entry per document and an explicit scope for every settings target."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / 'app/static/js/field-settings.js'
PAGES = ROOT / 'app/templates'


def test_installDocumentSettingsEntry_hidden_activation():
    """The browser gives every control an empty rect list in an inactive iframe."""
    node = shutil.which('node')
    assert node, 'Node required for column settings regression'
    js = JS.read_text(encoding='utf-8')
    source = js[js.index('    function installDocumentSettingsEntry('):js.index('    const configurableWorkbenchSections')]
    script = r"""
const assert=require('node:assert/strict');
const grid={id:'materialTable',dataset:{sheetLines:''}};
const heading={children:[],querySelector(){return this.children[0]},appendChild(n){this.children.push(n);n.parentElement=this;}};
const native={id:'columnSettingsBtn',dataset:{},getClientRects(){return []},textContent:'栏目设置',closest(){return null},
    getAttribute(k){return k==='id'?this.id:null},classList:{add(){},remove(){}},matches(s){return s.includes('columnSettingsBtn')}};
const body={querySelectorAll(){return native.parentElement===body?[native]:[]},querySelector(s){return s.includes('columnSettingsBtn')?native:s.includes('table')?grid:null}};
native.parentElement=body;
const header={querySelector(s){return s.includes('wms-document-heading')?heading:heading.children[0]}};
const document={getElementById(id){return ({wmsDocumentPage:header,wmsDocumentBody:body,columnSettingsBtn:native})[id]||null},
  querySelector(s){return s.includes('data-wms-sheet-field-settings')?heading.children[0]:null},
  createElement(){return {dataset:{}}}};
const prepareTable=t=>t===grid, findGrid=n=>grid;
""" + source + r"""
installDocumentSettingsEntry();
assert.equal(heading.children.length,1);
assert.equal(heading.children[0],native,'reuse the existing control even if its tab is hidden');
assert.equal(native._wmsFieldSettingsGrid,grid);
assert.equal(native.dataset.wmsSheetFieldSettings,'');
native.getClientRects=()=>[{}];
installDocumentSettingsEntry();
assert.equal(heading.children.length,1);
assert(!native.hidden && !native.disabled);
"""
    result = subprocess.run([node, '-e', script], capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_document_source_and_reports_have_single_settings_owner():
    source = (PAGES / 'out_order_add.html').read_text(encoding='utf-8')
    assert 'data-field-settings-caption="退货来源"' in source
    assert 'data-field-settings-excluded="true"' in source
    report = (PAGES / 'sales_report.html').read_text(encoding='utf-8')
    assert 'data-field-settings-table=' not in report
    for target in ('客户汇总', '物料汇总', '业务员汇总', '钻取明细'):
        assert f'data-field-settings-caption="{target}"' in report
    assert 'data-report-fields=' not in (PAGES / '_report_toolbar.html').read_text(encoding='utf-8')


def test_bom_standalone_uses_only_adapter():
    page = (PAGES / 'project_bom_workbench.html').read_text(encoding='utf-8')
    assert 'data-wms-field-settings-adapter-only' in page
    assert 'wmsFieldSettingsAdapterOnly' in JS.read_text(encoding='utf-8')
    assert 'WmsFieldSettings?.openAdapter' in (ROOT / 'app/static/js/pages/project-bom-workbench.js').read_text(encoding='utf-8')
    css = (ROOT / 'app/static/css/project-bom-workbench.css').read_text(encoding='utf-8')
    assert 'min-width: 1100px' not in css


def test_drill_price_fields_absent_when_disabled():
    from jinja2 import Environment
    view = (PAGES / 'sales_report.html').read_text(encoding='utf-8')
    start = view.index('<thead>', view.index('id="salesReportDrillTable"'))
    end = view.index('</table>', start)
    env = Environment(autoescape=True)
    env.filters['quantity'] = str
    table = env.from_string(view[start:end])
    sample = dict(order_id=1, price=86.01, tax_rate=0.13, untaxed_amount=70, tax_amount=9,
                  tax_included_amount=79, quantity=1, shipped_quantity=1)
    for price, columns in [(True, 11), (False, 6)]:
        markup = table.render(drill_items=[sample], show_price=price, url_for=lambda *_a, **_k: '#')
        assert markup.count('<th>') + markup.count('<th ') == columns
        assert markup.count('<td>') + markup.count('<td ') == columns
        assert ('含税单价' in markup) == price
        assert ('86.01' in markup) == price
        empty = table.render(drill_items=[], show_price=price)
        assert f'colspan="{columns}"' in empty
