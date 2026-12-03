package com.factory.wms

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import com.factory.wms.data.model.ReceiptOrderDetail
import com.factory.wms.data.model.ReceiptOrderLine
import com.factory.wms.data.model.SyncReceipt
import com.factory.wms.ui.components.SyncReceiptHistory
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SyncReceiptHistoryTest {
    @get:Rule val compose = createEmptyComposeRule()
    private val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
    @After fun close() { disposeComposeActivity(activity) }

    @Test fun mixedReceiptsStayVisibleAfterQueueEmptiesAndOpenTheSpecificDocument() {
        val receipts = listOf("inbound", "outbound", "stocktake").map {
            SyncReceipt(it, it, "B", "SYN-$it", 17, 1000)
        }
        val visible = mutableStateOf(receipts)
        val opened = mutableListOf<String>()
        activity.get().setContent {
            SyncReceiptHistory(visible.value) { row ->
                opened += row.number
                Result.success(ReceiptOrderDetail(row.number, "B", "2026-12-01", "合成仓管", "completed",
                    listOf(ReceiptOrderLine("SYN-M", "轴承", "6204", 2.0, "件"))))
            }
        }
        compose.onNodeWithText("最近补传结果（3）").performClick()
        listOf("入库已过账", "出库已过账", "已挂盘点批次").zip(receipts).forEach { (status, row) ->
            compose.onNodeWithText("$status · ${row.number}").performClick()
            compose.onNodeWithText("仓库 B").assertIsDisplayed()
            compose.onNodeWithText("SYN-M · 轴承 · 6204 · 2件").assertIsDisplayed()
            compose.onNodeWithText("返回结果").performClick()
        }
        assertEquals(receipts.map { it.number }, opened)
        compose.runOnIdle { visible.value = emptyList() }
        compose.onNodeWithText("最近补传结果", substring = true).assertDoesNotExist()
    }
}
