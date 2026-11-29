"""Filled Excel print files must retain data, layout and pagination in the browser."""
import importlib.util
import io
from pathlib import Path
import pytest
from openpyxl import Workbook
from openpyxl.styles import Font,Alignment
from openpyxl.worksheet.pagebreak import Break


def render(book):
    spec=importlib.util.find_spec('services.document_excel_preview')
    assert spec is not None,'A filled-workbook preview is required before offering direct Excel-template printing'
    from services.document_excel_preview import build_document_excel_preview
    stream=io.BytesIO();book.save(stream);stream.seek(0)
    return build_document_excel_preview(stream)


@pytest.mark.parametrize('landscape',[False,True])
def test_build_document_excel_preview(landscape):
    book=Workbook();s=book.active;s.title='申请单';s.merge_cells('A1:C1');s['A1']='公司 <原样> & 合同'
    s['A1'].font=Font(name='宋体',size=20,bold=True);s['A1'].alignment=Alignment(horizontal='center')
    s.column_dimensions['A'].width=20;s.row_dimensions[1].height=35;s['A2']='物料';s['B2']='001-A';s['C2']=100
    s.page_setup.paperSize=s.PAPERSIZE_A4;s.page_setup.orientation='landscape' if landscape else 'portrait'
    pages=render(book);assert len(pages)==1
    page=pages[0];assert page['orientation']==s.page_setup.orientation and page['paper']=='A4'
    cell=next(c for c in page['cells'] if c['text'].startswith('公司'))
    assert cell['text']=='公司 <原样> & 合同' and 'font-size:20pt' in cell['css'] and 'font-weight:bold' in cell['css']
    assert cell['width']>250 and cell['height']>40
    assert next(c for c in page['cells'] if c['text']=='001-A')


def test_build_document_excel_preview_keeps_every_row_across_pages_and_repeats_titles():
    book=Workbook();s=book.active;s.append(['物料','数量']);s.print_title_rows='1:1'
    for i in range(130):s.append([f'M-{i:03}',i+.5])
    s.print_area='A1:B131'
    pages=render(book);assert len(pages)>=3
    values=[c['text'] for p in pages for c in p['cells']]
    assert [v for v in values if v.startswith('M-')]==[f'M-{i:03}' for i in range(130)]
    assert values.count('物料')==len(pages)
    for p in pages:
        assert all(c['top']>=0 and c['top']+c['height']<=p['content_height']+.1 for c in p['cells'])


def test_build_document_excel_preview_respects_hidden_rows_columns_and_print_area():
    book=Workbook();s=book.active
    s['A1']='excluded';s['B2']='keep';s['C2']='hidden-column';s['B3']='hidden-row';s['B4']='keep-2'
    s.column_dimensions['C'].hidden=True;s.row_dimensions[3].hidden=True;s.print_area='B2:C4'
    values=[c['text'] for p in render(book) for c in p['cells']]
    assert 'keep' in values and 'keep-2' in values
    assert not {'excluded','hidden-column','hidden-row'}&set(values)


def test_build_document_excel_preview_keeps_sheet_pages_logo_and_footer():
    import base64
    from openpyxl.drawing.image import Image
    book=Workbook();s=book.active;s['A1']='页一';s['A2']='细节';s.print_area='A1:C8'
    logo=Image(io.BytesIO(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')))
    s.add_image(logo,'A1');s.oddFooter.center.text='第 &P / &N 页'
    other=book.create_sheet('页二');other['A1']='页二';other.print_area='A1:B3'
    pages=render(book);assert len(pages)==2
    assert pages[0]['images'][0]['src'].startswith('data:image/png;base64,')
    assert pages[0]['footer']['center']=='第 1 / 2 页'
    assert any(c['text']=='页二' for c in pages[1]['cells'])


def test_build_document_excel_preview_honors_explicit_page_break():
    book=Workbook();s=book.active
    for i in range(10):s.append([f'R-{i}'])
    s.row_breaks.append(Break(id=5));s.print_area='A1:A10'
    pages=render(book);assert len(pages)==2
    assert [c['text'] for c in pages[0]['cells']]==[f'R-{i}' for i in range(5)]


def test_build_document_excel_preview_respects_fit_to_one_page():
    book=Workbook();s=book.active
    for i in range(30):
        s.append([f'R-{i}']);s.row_dimensions[i+1].height=50
    s.sheet_properties.pageSetUpPr.fitToPage=True
    s.page_setup.fitToWidth=1;s.page_setup.fitToHeight=1
    pages=render(book)
    assert len(pages)==1
    assert [c['text'] for c in pages[0]['cells']]==[f'R-{i}' for i in range(30)]


def test_worksheet_print_paper():
    from services.excel_print_layout import worksheet_print_paper

    sheet = Workbook().active
    sheet.page_setup.paperSize = 13
    assert worksheet_print_paper(sheet) == ('B5', 'portrait', 182, 257)
    sheet.page_setup.paperWidth = '120mm'
    with pytest.raises(ValueError, match='自定义纸张尺寸无效'):
        worksheet_print_paper(sheet)


def test_worksheet_fixed_print_scale():
    from services.excel_print_layout import worksheet_fixed_print_scale

    sheet = Workbook().active
    sheet.page_setup.scale = 60
    assert worksheet_fixed_print_scale(sheet) == 0.6
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    assert worksheet_fixed_print_scale(sheet) is None
    sheet.sheet_properties.pageSetUpPr.fitToPage = False
    sheet.page_setup.scale = 500
    with pytest.raises(ValueError, match='缩放比例无效'):
        worksheet_fixed_print_scale(sheet)


@pytest.mark.parametrize('paper_size,custom_size,orientation,expected', [
    (13, None, 'portrait', ('B5', 182, 257)),
    (13, None, 'landscape', ('B5', 257, 182)),
    (9, ('12cm', '190mm'), 'portrait', ('custom', 120, 190)),
    (None, ('4in', '540pt'), 'landscape', ('custom', 190.5, 101.6)),
])
def test_saved_paper_dimensions_are_used_in_document_preview(paper_size, custom_size, orientation, expected):
    book = Workbook()
    sheet = book.active
    sheet['A1'] = '合成单据'
    sheet.page_setup.paperSize = paper_size
    sheet.page_setup.orientation = orientation
    if custom_size:
        sheet.page_setup.paperWidth, sheet.page_setup.paperHeight = custom_size

    page = render(book)[0]

    assert page['paper'] == expected[0]
    assert (page['page_width'], page['page_height']) == pytest.approx(expected[1:])
    assert page['orientation'] == orientation


@pytest.mark.parametrize('percent', [60, 100, 150])
def test_fixed_excel_scale_controls_zoom_and_pagination(percent):
    book = Workbook()
    sheet = book.active
    sheet.page_setup.scale = percent
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = False
    for row in range(1, 31):
        sheet.cell(row, 1, f'R-{row}')
        sheet.row_dimensions[row].height = 38

    pages = render(book)

    assert len(pages) == {60: 1, 100: 2, 150: 3}[percent]
    assert all(page['scale'] == page['requested_scale'] == percent / 100 for page in pages)
    assert [cell['text'] for page in pages for cell in page['cells']] == [f'R-{i}' for i in range(1, 31)]


def test_preview_uses_page_setup_saved_by_the_editor_engine(tmp_path):
    from print_fill import apply_print_template_grid, serialize_print_template_grid
    from services.document_excel_preview import build_document_excel_preview

    book = Workbook()
    sheet = book.active
    sheet['A1'] = '保存前的合成抬头'
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = sheet.page_setup.fitToHeight = 1
    path = tmp_path / 'print-template.xlsx'
    book.save(path)
    setup = dict(size='custom', orient='landscape', w=120, h=190, mt=9, mb=5, ml=3, mr=4, scale=60)
    updated = apply_print_template_grid(path, [{
        'name': 'Sheet', 'page_setup': setup, 'upserts': [[1, 1, '保存后的合成抬头']],
    }])
    path.write_bytes(updated.getvalue())

    assert serialize_print_template_grid(path)['sheets'][0]['page_setup'] == setup
    page = build_document_excel_preview(updated)[0]
    assert (page['page_width'], page['page_height'], page['scale']) == (190, 120, 0.6)
    assert page['margins'] == pytest.approx({'top': 9, 'bottom': 5, 'left': 3, 'right': 4})
    assert page['cells'][0]['text'] == '保存后的合成抬头'


def test_fit_to_page_takes_precedence_over_inactive_fixed_scale():
    book = Workbook()
    sheet = book.active
    for row in range(1, 26):
        sheet.cell(row, 1, f'R-{row}')
        sheet.row_dimensions[row].height = 55
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = sheet.page_setup.fitToHeight = 1
    sheet.page_setup.scale = 30

    pages = render(book)

    assert len(pages) == 1
    assert pages[0]['requested_scale'] is None
    assert 0.30 < pages[0]['scale'] < 1


def test_too_wide_fixed_scale_reports_clamp_and_keeps_all_columns():
    book = Workbook()
    sheet = book.active
    sheet['A1'] = '左端'
    sheet['B1'] = '右端'
    sheet.column_dimensions['A'].width = sheet.column_dimensions['B'].width = 100
    sheet.page_setup.scale = 100

    page = render(book)[0]

    assert page['requested_scale'] == 1
    assert page['scale'] < page['requested_scale']
    assert [cell['text'] for cell in page['cells']] == ['左端', '右端']
    printable_width = page['page_width'] - page['margins']['left'] - page['margins']['right']
    assert page['content_width'] * page['scale'] == pytest.approx(printable_width * 96 / 25.4)


@pytest.mark.parametrize('custom_size,expected_paper,expected_dimension', [
    (None, 'B5', (257, 182)),
    (('120mm', '190mm'), 'custom', (190, 120)),
])
@pytest.mark.parametrize('filename', ['report.xlsx', 'builtin_report_inventory_default.xlsx'])
def test_custom_report_template_reads_saved_paper_and_fixed_scale(tmp_path, custom_size,
                                                                expected_paper, expected_dimension, filename):
    from services.report_print_preview import build_report_print_preview

    book = Workbook()
    sheet = book.active
    sheet['A1'] = '合成报表'
    sheet['A2'] = '{item.code}'
    sheet.page_setup.paperSize = 13
    sheet.page_setup.orientation = 'landscape'
    sheet.page_setup.scale = 60
    if custom_size:
        sheet.page_setup.paperWidth, sheet.page_setup.paperHeight = custom_size
    template = tmp_path / filename
    book.save(template)

    preview = build_report_print_preview('合成报表', [{'field': 'code', 'title': '编码'}],
                                         [{'code': 'M-1'}], template_path=template)[0]

    assert preview['paper'] == expected_paper
    assert (preview['page_width'], preview['page_height']) == expected_dimension
    assert preview['requested_scale'] == preview['scale'] == 0.6
    assert preview['content_width'] == sum(preview['widths']) > 0
    assert [cell['text'] for row in preview['rows'] for cell in row['cells']] == ['合成报表', 'M-1']


def test_build_document_excel_preview_preserves_date_format():
    from datetime import datetime
    book=Workbook();s=book.active;s['A1']=datetime(2026,11,7);s['A1'].number_format='yyyy年m月d日'
    assert render(book)[0]['cells'][0]['text']=='2026年11月7日'


@pytest.mark.parametrize('fault',['formula','chart','multiple_areas','unknown_paper','partial_custom_paper',
                                 'invalid_scale','oversized_merge'])
def test_build_document_excel_preview_blocks_inaccurate_or_unsupported_output(fault):
    book=Workbook();s=book.active;s['A1']='数据';s['B1']=1
    if fault=='formula':s['A2']='=SUM(B1:B1)'
    elif fault=='chart':
        from openpyxl.chart import BarChart
        s.add_chart(BarChart(),'C1')
    elif fault=='multiple_areas':s.print_area=['A1:B2','D1:E2']
    elif fault=='unknown_paper':s.page_setup.paperSize='99'
    elif fault=='partial_custom_paper':s.page_setup.paperWidth='120mm'
    elif fault=='invalid_scale':s.page_setup.scale=500
    else:
        s.merge_cells('A1:A150')
        for row in range(1,151):s.row_dimensions[row].height=30
    with pytest.raises(ValueError):render(book)
