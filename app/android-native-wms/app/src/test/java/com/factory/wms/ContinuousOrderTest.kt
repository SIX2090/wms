package com.factory.wms

import com.factory.wms.data.model.MobileOrderDto
import com.factory.wms.ui.viewmodel.list.*
import org.junit.Assert.*
import org.junit.Test

class ContinuousOrderTest {
    private fun row(id: Int, type: String?, wh: String = "A", status: String = "completed") =
        MobileOrderDto(id, "N$id", "2026-12-18", type, wh, null, status, null, null, null, null, 1)

    @Test fun preservesTypeWarehouseDateAndStatus() {
        val first = row(1, "领料单")
        val last = row(7, "Android扫码出库")
        val list = ListUiState(kind = ListKind.OUT_ORDER, warehouseId = "1", statusFilter = "completed",
            selectedOrder = first, businessDate = first.date, orders = listOf(first, first,
            row(2, "销售出库"), row(3, "领料单", "B"), row(4, "领料单", status = "pending"),
            row(5, "领料单").copy(date = "2026-12-17"), row(6, "采购退货出库"), last))
        assertEquals(last, list.adjacent(1))
        assertEquals(first, list.copy(selectedOrder = last).adjacent(-1))
        assertNull(list.adjacent(-1))
        assertNull(list.adjacent(0, "N3"))
        assertEquals(last, list.adjacent(0, "n7"))
    }

    @Test fun inboundLegacyAndMissingSource() {
        val first = row(1, null)
        val second = row(2, "采购入库")
        val list = ListUiState(kind = ListKind.IN_ORDER, warehouseId = "1", selectedOrder = first,
            orders = listOf(first, row(3, "其他入库"), second))
        assertEquals(second, list.adjacent(1))
        assertNull(list.copy(selectedOrder = second).adjacent(1))
        assertNull(list.copy(warehouseId = "").adjacent(1))
        assertNull(list.copy(orders = listOf(second)).adjacent(1))
    }
}
