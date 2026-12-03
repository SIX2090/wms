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
