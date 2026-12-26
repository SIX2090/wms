from pathlib import Path


SRC = Path(__file__).resolve().parents[1] / 'app/android-native-wms/app/src/main/java/com/factory/wms'


def source(path):
    return (SRC / path).read_text(encoding='utf-8')


def test_each_final_confirmation_includes_expandable_identity_and_quantity():
    screens = source('ui/screens/ScanScreens.kt')
    for title in ('确认入库', '确认出库', '确认盘点'):
        dialog = screens.split('title = "' + title, 1)[1].split('\n        )\n', 1)[0]
        assert 'ScanConfirmationLines(' in dialog, title
    details = source('ui/screens/ScanConfirmationLines.kt').split('fun ScanConfirmationLines(', 1)[1]
    for field in ('material_code', 'material_spec', 'quantity', 'material_unit'):
        assert field in details
    vm = source('ui/viewmodel/scan/ScanViewModel.kt')
    assert 'materialSpecs = state.scanLines' in vm and 'draft.materialSpecs?.get(line.material_code)' in vm
    assert 'materialNames = state.scanLines' in vm and 'draft.materialNames?.get(line.material_code)' in vm


def test_outbound_remark_follows_contract_in_optional_details():
    screen = source('ui/screens/ScanScreens.kt').split('fun OutboundScreen(', 1)[1]
    details = screen.split('details = {', 1)[1].split('banner = {', 1)[0]
    assert details.index('contractNo = uiState.contractNo') < details.index('remark = uiState.outboundRemark')


def test_inbound_and_outbound_print_only_on_manual_action():
    screens = source('ui/screens/ScanScreens.kt')
    for name in ('InboundScreen', 'OutboundScreen'):
        screen = screens.split('fun ' + name + '(', 1)[1].split('\n}', 1)[0]
        assert 'PrintConfirmationDialog(' not in screen, name
        assert 'submittedPrint = uiState.submittedPrint' in screen, name
        assert 'onPrintOrder = { viewModel.printSubmittedOrder() }' in screen, name
        assert screen.count('printSubmittedOrder(') == 1, name
    base = source('ui/screens/ScanScreenBase.kt')
    assert 'onClick = { onPrintOrder?.invoke() }' in base
    assert '提交成功' in base and 'info.orderNo' in base


def test_outbound_note_roundtrips_through_entry_draft_and_wire_body():
    vm = source('ui/viewmodel/scan/ScanViewModel.kt')
    screen = source('ui/screens/ScanScreens.kt').split('fun OutboundScreen(', 1)[1].split('fun StockQueryScreen(', 1)[0]
    draft = source('data/model/ScanEditDraft.kt')
    assert 'uiState.outboundRemark' in screen
    assert 'outboundRemark' in draft
    assert 'draft.outboundRemark' in vm
    assert 'remark = state.outboundRemark' in vm.split('val request = OutboundRequest(', 1)[1]
