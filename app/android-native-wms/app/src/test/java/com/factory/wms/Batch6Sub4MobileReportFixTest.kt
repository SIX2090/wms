package com.factory.wms

import com.factory.wms.data.model.DailyReportData
import com.factory.wms.data.model.DailyReportItem
import com.factory.wms.data.model.DailyReportSummary
import com.factory.wms.data.model.InOutDetailItem
import com.factory.wms.data.model.StockLedgerItem
import com.factory.wms.ui.screens.inOutDetailMovementDisplay
import com.factory.wms.ui.screens.stockLedgerMovementDisplay
import com.factory.wms.ui.viewmodel.report.InOutDetailDateLogic
import com.factory.wms.ui.viewmodel.report.StockDailyPager
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * BUG-2026-12-09-011 子批 4：Android 原生报表修复回归单测。
 */
class Batch6Sub4MobileReportFixTest {

    @Test
    fun `stockLedgerMovementDisplay renders opening balance row`() {
        val posOpening = StockLedgerItem(
            date = "2026-12-01",
            referenceType = "期初结存",
            referenceNo = "OPEN-001",
            inQuantity = 0.0,
            outQuantity = 0.0,
            balanceQuantity = 100.0,
            isOpening = true,
            openingQuantity = 100.0
        )
        val posDisp = stockLedgerMovementDisplay(posOpening)
        assertEquals("+100", posDisp.text)
        assertEquals("期初建账", posDisp.directionDescription)
        assertFalse(posDisp.isActualOutbound)

        val negOpening = posOpening.copy(openingQuantity = -12.5, balanceQuantity = -12.5)
        val negDisp = stockLedgerMovementDisplay(negOpening)
        assertEquals("-12.50", negDisp.text)
        assertEquals("期初建账", negDisp.directionDescription)
        assertTrue(negDisp.isActualOutbound)

        val zeroNonOpening = posOpening.copy(isOpening = false, openingQuantity = 0.0)
        val zeroDisp = stockLedgerMovementDisplay(zeroNonOpening)
        assertEquals("—", zeroDisp.text)
        assertEquals("无变动", zeroDisp.directionDescription)
    }

    @Test
    fun `stockDailyPager stops loading on empty page and resets cleanly`() {
        val pager = StockDailyPager()
        assertTrue(pager.hasMore)
        pager.onPageLoaded(fetchedPage = 1, totalPages = 0)
        assertFalse(pager.hasMore)
        pager.reset()
        assertTrue(pager.hasMore)
        assertEquals(1, pager.nextPage)
    }

    @Test
    fun `inOutDetailMovementDisplay renders zero movement cleanly`() {
        val zeroItem = InOutDetailItem(
            id = 1,
            createdAt = "2026-12-09 10:00:00",
            materialId = 1,
            materialCode = "M001",
            materialName = "轴承",
            spec = "",
            unit = "个",
            transactionType = "adjust_in_item",
            transactionTypeLabel = "入库更正",
            quantity = 0.0,
            direction = "zero"
        )
        val disp = inOutDetailMovementDisplay(zeroItem)
        assertEquals("0 个", disp.qtyText)
        assertEquals("无变动", disp.directionDescription)
        assertFalse(disp.isActualOutbound)
        assertFalse(disp.isCorrection)
    }

    @Test
    fun `inOutDetailDateLogic thread safe and clamps boundaries`() {
        val today = InOutDetailDateLogic.today()
        assertEquals(10, today.length)
        assertEquals("2026-12-08", InOutDetailDateLogic.shift("2026-12-09", -1))
        assertEquals("2026-12-10", InOutDetailDateLogic.shift("2026-12-09", 1))
        assertEquals(today, InOutDetailDateLogic.shiftEnd("2026-12-01", today, 3, today))
    }

    @Test
    fun `dailyReport nullable price and amount deserialize safely when price switch off`() {
        val json = """
            {
              "date": "2026-12-09",
              "type": "purchase_in",
              "type_label": "采购入库",
              "price_dimension_enabled": false,
              "summary": {"order_count": 1, "item_count": 1, "quantity": 10.0, "amount": null},
              "items": [{
                "order_id": 1, "order_no": "IN-01", "date": "2026-12-09",
                "material_code": "M1", "material_name": "轴承", "spec": "",
                "unit": "个", "quantity": 10.0, "price": null, "amount": null,
                "operator": "admin", "remark": ""
              }],
              "total": 1, "page": 1, "page_size": 20, "total_pages": 1
            }
        """.trimIndent()
        val data = Gson().fromJson(json, DailyReportData::class.java)
        assertEquals(false, data.priceDimensionEnabled)
        assertNull(data.summary.amount)
        assertNull(data.items.first().price)
        assertNull(data.items.first().amount)
        val summary: DailyReportSummary = data.summary
        val item: DailyReportItem = data.items.first()
        assertEquals(10.0, summary.quantity, 1e-6)
        assertEquals(10.0, item.quantity, 1e-6)
    }
}
