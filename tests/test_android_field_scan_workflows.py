from pathlib import Path


SRC = Path(__file__).resolve().parents[1] / 'app/android-native-wms/app/src/main/java/com/factory/wms'


def source(path):
    return (SRC / path).read_text(encoding='utf-8')


def test_home_warehouse_is_passed_to_all_primary_stock_routes():
    nav = source('ui/navigation/NavGraph.kt')
    for screen in ('InboundScreen', 'OutboundScreen', 'StockQueryScreen', 'OpeningStockScreen', 'StocktakeScreen'):
        call = nav.split(screen + '(', 1)[1].split('onBack =', 1)[0]
        assert 'homeWarehouseId = homeWarehouseId' in call, screen


def test_inbound_outbound_classify_live_archive_status_before_camera_feedback():
    model = source('data/model/MaterialDto.kt')
    vm = source('ui/viewmodel/scan/ScanViewModel.kt')
    base = source('ui/screens/ScanScreenBase.kt')
    assert 'val status: String?' in model
    assert 'material.status' in vm and 'material.fromCache' in vm
    assert '待校验' in vm
    assert 'ScanBarcodeResult.Pending' in base


def test_stock_speech_is_only_triggered_by_the_current_warehouse_scan_callback():
    screens = source('ui/screens/ScanScreens.kt')
    stock = screens.split('fun StockQueryScreen(', 1)[1].split('private fun StockQuerySearchAction(', 1)[0]
    scan = stock.split('onBarcodeScanned = { barcode ->', 1)[1].split('if (showWarehouseDialog)', 1)[0]
    assert screens.count('speech.forScan()') == scan.count('speech.forScan()') == 1
    assert scan.count('viewModel.searchMaterialByCode(barcode)') == 1
    callback = scan.split('viewModel.searchMaterialByCode(barcode)', 1)[1]
    assert 'val result = viewModel.uiState.value' in callback
    assert 'result.selectedWarehouse?.code == warehouseCode' in callback
    assert 'announce(result.scannedMaterial, result.error)' in callback
    assert 'Lifecycle.Event.ON_PAUSE' in stock and 'speech.release()' in stock
    manifest = (SRC.parents[3] / 'AndroidManifest.xml').read_text(encoding='utf-8')
    assert 'android.intent.action.TTS_SERVICE' in manifest
