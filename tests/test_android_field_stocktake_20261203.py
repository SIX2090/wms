"""盘点明细只记录卡板实盘，单独核对同批次净差。"""
from datetime import date, datetime
import pytest
from tests.test_android_audit_batch2_20261203 import _ctx
from tests.test_android_field_data_20261203 import material


@pytest.mark.parametrize(("second", "expected"), [(6, 0), (5, -1), (None, None)])
def test_count_one_book_per_material(second, expected):
    with _ctx() as (w, client, ids):
        mat = material(w, ids)
        check = w.InventoryCheck(check_no="CK-PAL", warehouse="B仓", date=date.today(), status="pending")
        w.db.session.add(check)
        w.db.session.flush()
        scans = []
        for i, qty in enumerate((4, second)):
            batch_row = w.InventoryCheckItem(inventory_check_id=check.id, material_id=mat.id, area=str(i),
                                             system_stock=10, actual_stock=10 if qty is None else qty,
                                             counted_at=datetime.now() if qty is not None else None, difference=0)
            w.db.session.add(batch_row)
            if qty is None:
                continue
            scan = w.InventoryCheckScan(check_no=f"SCAN-{i}", check_id=check.id, warehouse="B仓",
                                        status="completed", operator_id=ids["wh_user_id"])
            w.db.session.add(scan)
            w.db.session.flush()
            w.db.session.add(w.InventoryCheckScanItem(check_scan_id=scan.id, batch_item_id=batch_row.id,
                                                     material_id=mat.id, area=str(i), system_stock=10,
                                                     actual_stock=qty, difference=qty-10))
            scans.append((scan, qty))
        w.db.session.commit()
        header = ids["login_token"]("b2_wh")
        for scan, qty in scans:
            data = client.get(f"/api/mobile/stocktake/detail?id={scan.id}", headers=header).get_json()["data"]
            assert data["items"][0]["actual_stock"] == qty
            assert data["items"][0].get("difference") is None
            assert data["batch_totals"][0]["difference"] == expected
        listed = client.get("/api/mobile/stocktake/list?warehouse=WHB", headers=header).get_json()["data"]["items"]
        assert len(listed) == len(scans)
        assert all(item["diff_count"] == (None if expected is None else int(expected != 0)) for item in listed)
        if second == 5:
            adjustment = w.AdjustmentOrder(adjustment_no="TZ-PAL", date=date.today(), adjustment_type="loss",
                                           warehouse="B仓", source_type="check", source_id=check.id, status="cancelled")
            w.db.session.add(adjustment)
            w.db.session.commit()
            rows = client.get("/api/mobile/stocktake/list?warehouse=WHB", headers=header).get_json()["data"]["items"]
            assert len(rows) == 2 and all(row["adjustment_status"] == "cancelled" for row in rows)
        assert w.StockTransaction.query.count() == 0


def test_in_out_detail_shows_contract_and_project_instead_of_dates():
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "app/android-native-wms/app/src/main/java/com/factory/wms"
    dto = (path/"data/model/InOutDetailReportModels.kt").read_text("utf8")
    screen = (path/"ui/screens/InOutDetailReportScreen.kt").read_text("utf8")
    row = screen.split("fun InOutDetailItemRow(", 1)[1].split("\n}", 1)[0]
    for key in ("business_date", "created_at", "transaction_type_label", "contract_no", "project_name"):
        assert f'@SerializedName("{key}")' in dto
    assert "item.contractNo" in row and "合同编号" in row
    assert "item.projectName" in row and "工程名称" in row
    for old in ("item.transactionTypeLabel", "item.businessDate", "item.createdAt", "业务日期", "操作时间",
                "item.operator", "操作人"):
        assert old not in row


def test_stocktake_recognition_route_reacts_to_profile_changes():
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "app/android-native-wms/app/src/main/java/com/factory/wms"
    graph = (path/"ui/navigation/NavGraph.kt").read_text("utf8")
    route = graph.split("composable(Screen.StocktakeRecognize.route)", 1)[1].split("composable(", 1)[0]
    assert "canObjectRecognize" in route and "canStocktake" in route
    assert "ON_RESUME" in graph
    assert "403" in (path/"data/api/RetrofitClient.kt").read_text("utf8")
