"""Operator regressions for the material list, label printing and sheet editor."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def _node(source):
    subprocess.run(["node", "-"], input=source, encoding="utf-8", check=True, cwd=ROOT)


def _read(path):
    return (APP / path).read_text(encoding="utf-8")


def test_material_label_menu_follows_selection():
    source = _read("static/js/pages/material-list.js")
    _node("""
    const assert = require("node:assert/strict"), nodes = {};
    const document = {getElementById(id) {return nodes[id] ||= {};}};
    const materialPageData = {canDelete:true,urls:{printBatch:'/label/batch_print'}};
    const materialBatchEditBusy=false, materialDeleteBusy=false;
    let selected = ['3','9'];
    function getSelectedMaterialIds(){return selected;}
    """ + source[source.index("function updateToolbarButtons"):source.index("function initToolbarActions")] + """
    const link=document.getElementById('materialBatchLabelLink');
    updateToolbarButtons();
    assert.equal(link.href, '/label/batch_print?ids=3,9');
    assert.equal(nodes.toolbarMergeBtn.disabled,false);
    selected.push('7');updateToolbarButtons();
    assert.equal(nodes.toolbarMergeBtn.disabled,true);
    assert.equal(nodes.mergeSelectionHint.hidden,false);
    selected=[];updateToolbarButtons();
    assert.equal(link.href, '/label/batch_print');
    assert.equal(nodes.mergeSelectionHint.hidden,true);
    """)
    html = _read("templates/material.html")
    assert 'id="materialBatchLabelLink"' in html
    assert 'id="mergeSelectionHint"' in html


def test_material_merge_repreview():
    subprocess.run(["node", "tests/js/material_merge_receipt.cjs",
                    "app/static/js/material_merge.js", "retry"], check=True, cwd=ROOT)
    assert 'id="mergeRetryBtn"' in _read("templates/material.html")


def test_editor_physical_direction():
    source = _read("static/js/pages/print-template-editor.js")
    _node('const assert=require("node:assert/strict"),PAPER={A4:[210,297]};\n'
          + source[source.index("function pageDims"):source.index("function syncPaperBadge")] + """
    const cfg={size:'custom',w:90,h:50,orient:'portrait'};
    assert.equal(formatPaperSummary(cfg), '90×50mm 横向');
    assert.equal(formatPaperSummary({...cfg,orient:'landscape'}), '50×90mm 纵向');
    assert.equal(formatPaperSummary({...cfg,size:'A4',w:210,h:297}), 'A4（210×297mm 纵向）');
    """)


def test_editor_preview_bounds():
    source = _read("static/js/pages/print-template-editor.js")
    _node("""
    const assert=require("node:assert/strict"),wuToPx=x=>x,huToPx=x=>x,
        columnWidth=(st,c)=>st.cols[c],styleToCssText=()=>'',fillCellHtml=t=>t;
    const sh={S:{print_area:'$B$2:$C$2',cols:[150,180,100,50],
        rows:['out','in','out'].map(t=>({cells:[1,2,3,4].map(i=>({t:t+i}))}))}};
    function expandSheetForPreview(){return {rows:[0,1,1,2].map((srcRow,row)=>({srcRow,row})),merges:[],rowHeights:[]};}
    """ + source[source.index("function parsePrintAreaRect"):source.index("function updatePrintAreaSummary")]
          + source[source.index("function renderPreviewSheet"):source.index("function renderPreview()")] + """
    const html=renderPreviewSheet(sh,{});
    assert.doesNotMatch(html,/out|in1|in4|150px/);
    assert.equal(html.match(/in2/g).length,2);
    assert.equal(html.match(/in3/g).length,2);
    sh.S.print_area='';
    assert.match(renderPreviewSheet(sh,{}), /out4/);
    """)


def test_print_controls_and_paused_guidance():
    editor = _read("templates/print_template_editor.html")
    assert "flex-wrap: wrap" in editor.split(".editor-tool-row {")[1].split("}")[0]
    assert "page-margins" in editor
    center = _read("templates/print_template_center.html")
    assert center.index("<table") < center.index("上传 Excel 模板")
    assert "col-md-1 form-check ms-2" not in center
    route = _read("templates/print_routing.html")
    from jinja2 import Environment

    start = route.index("{% for ws in workstations %}")
    end = route.index("{% endfor %}", route.index("还没有工作站")) + len("{% endfor %}")
    workstations = Environment(autoescape=True).from_string(route[start:end])
    station = dict(id=1, name="离线测试", code="QA", enabled=False, warehouse_id=None,
                   auth_token="sha256:dummy", print_devices=[])
    paused = workstations.render(workstations=[station], runtime_external_paused=True)
    assert "恢复后可添加打印机" in paused and "可手工新增" not in paused
    assert "请点「重置令牌」" not in paused
    enabled = workstations.render(workstations=[station], runtime_external_paused=False)
    assert "可手工新增" in enabled and "请点「重置令牌」" in enabled
    empty = workstations.render(workstations=[], runtime_external_paused=True)
    assert "恢复后可新增工作站" in empty and "点击右上角" not in empty
    batch = _read("templates/print_batch_labels.html")
    assert "每物料一张标签" not in batch


def test_fit_label_rows(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    import doc_print_excel as templates
    from doc_print_excel import generate_builtin_template
    from services.label_excel_preview import build_excel_label_preview

    path = tmp_path / 'card.xlsx'
    raw = generate_builtin_template("material_label").getvalue()
    path.write_bytes(raw)
    material = dict(name="智能低压成套配电控制柜超长名称多功能一体型",
                    spec="800×600×2200mm IP54 380V/50Hz 含PLC控制单元",
                    code="FG-CTRL-800")
    labels = build_excel_label_preview(path, [material, dict(name="箱体", spec="A", code="B")],
                                       "https://wms.example")
    for label in labels:
        assert (label["width"], label["height"]) == (90, 50)
        assert .85 * 86 <= label["content_width"] * label["scale"] * 25.4 / 96 <= 86.01
        qr = next(cell for cell in label["cells"] if cell.get("image"))
        assert min(qr["width"], qr["height"]) * label["scale"] >= 86
    assert material['spec'] in {cell['text'] for cell in labels[0]['cells']}
    assert path.read_bytes() == raw

    monkeypatch.setattr(templates, "resolve_excel_template", lambda *args, **kwargs: None)
    output, _ = templates.render_label_excel_print(
        "material_label", [material], static_folder=str(tmp_path), qr_base_url="https://wms.example")
    book = load_workbook(output)
    sheet = book.active
    assert sheet.page_setup.fitToWidth == sheet.page_setup.fitToHeight == 1
    assert sheet.sheet_properties.pageSetUpPr.fitToPage
    assert sheet['A2'].value == material['name'] and sheet['A3'].value == material['spec']
    assert len(sheet._images) == 1
    extent = sheet._images[0].anchor.ext
    assert extent.cx == extent.cy and extent.cx / 9525 * labels[0]['scale'] >= 86
    book.close()

    custom = load_workbook(path)
    custom.active.column_dimensions['B'].width = 17
    custom.save(path)
    custom.close()
    original = path.read_bytes()
    result = build_excel_label_preview(path, [material], "https://wms.example")[0]
    assert result['content_width'] == 194 + 124
    assert path.read_bytes() == original
