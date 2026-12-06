package com.factory.wms

import com.factory.wms.data.model.DEFAULT_OTHER_OUT_DIRECT_REASONS
import com.factory.wms.data.model.DEFAULT_OTHER_OUT_PURPOSES
import com.factory.wms.data.model.DEFAULT_REQUISITION_DIRECT_REASONS
import com.factory.wms.data.model.OutboundQrConfigDto
import com.factory.wms.data.model.OutboundQrDraftResult
import com.factory.wms.data.model.OutboundQrStatusResult
import com.factory.wms.data.model.OutboundRequest
import com.factory.wms.data.model.ScanLine
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 手机端出库（生产领料 OU / 其他出库 OO）微信扫码确认模型与序列化单元测试（2026-12-06）。
 */
class OutboundWechatQrConfirmTest {

    private val gson = Gson()

    @Test
    fun `OutboundRequest 保持默认领料单并支持其他出库与直出原因序列化`() {
        val line = ScanLine(material_code = "M-001", quantity = 3.0)
        val reqDefault = OutboundRequest(lines = listOf(line), warehouseCode = "WH-A")
        assertEquals("领料单", reqDefault.businessType)
        assertNull(reqDefault.purpose)
        assertNull(reqDefault.employeeId)
        assertNull(reqDefault.fallbackReason)

        val reqOther = OutboundRequest(
            lines = listOf(line),
            businessType = "其他出库",
            warehouseCode = "WH-A",
            receiver = "研发测试组",
            employeeId = 12L,
            picker = "李四",
            purpose = "破损报损",
            fallbackReason = "破损报损",
            fallbackDetail = "搬运磕碰"
        )
        val json = gson.toJson(reqOther)
        assertTrue(json.contains("\"business_type\":\"其他出库\""))
        assertTrue(json.contains("\"employee_id\":12"))
        assertTrue(json.contains("\"purpose\":\"破损报损\""))
        assertTrue(json.contains("\"fallback_reason\":\"破损报损\""))
        assertTrue(json.contains("\"fallback_detail\":\"搬运磕碰\""))
    }

    @Test
    fun `OutboundQrConfigDto 兼容后端可空字段并区分生产领料与其他出库开关`() {
        val emptyFromGson = gson.fromJson("{}", OutboundQrConfigDto::class.java)
        assertTrue(emptyFromGson.qrConfirmEnabled())
        assertTrue(emptyFromGson.allowDirectFor("领料单"))
        assertTrue(emptyFromGson.allowDirectFor("其他出库"))
        assertEquals(DEFAULT_OTHER_OUT_PURPOSES, emptyFromGson.purposesForOtherOut())
        assertEquals(DEFAULT_REQUISITION_DIRECT_REASONS, emptyFromGson.directReasonsFor("领料单"))
        assertEquals(DEFAULT_OTHER_OUT_DIRECT_REASONS, emptyFromGson.directReasonsFor("其他出库"))

        val strictReqOnly = gson.fromJson(
            """
            {
              "outbound_qr_confirm_enabled": true,
              "outbound_allow_direct_fallback": false,
              "other_out_allow_direct": true,
              "outbound_qr_ttl_seconds": 180
            }
            """.trimIndent(),
            OutboundQrConfigDto::class.java
        )
        assertTrue(strictReqOnly.qrConfirmEnabled())
        assertFalse(strictReqOnly.allowDirectFor("领料单"))
        assertTrue(strictReqOnly.allowDirectFor("其他出库"))
        assertEquals(180, strictReqOnly.outboundQrTtlSeconds)
    }

    @Test
    fun `OutboundQrDraftResult 与 OutboundQrStatusResult 反序列化完整字段`() {
        val draft = gson.fromJson(
            """
            {
              "order_id": 108,
              "order_no": "OO202612060001",
              "business_type": "其他出库",
              "purpose": "样品/外借",
              "confirm_url": "http://192.168.1.50:8080/m/pick-confirm/abc",
              "qr_png_base64": "iVBORw0KGgo=",
              "expires_at": "2026-12-06 11:30:00",
              "ttl_seconds": 300,
              "preset_picker_name": "张三",
              "preset_employee_id": 5
            }
            """.trimIndent(),
            OutboundQrDraftResult::class.java
        )
        assertEquals(108L, draft.orderId)
        assertEquals("OO202612060001", draft.orderNo)
        assertEquals("其他出库", draft.businessType)
        assertEquals("样品/外借", draft.purpose)
        assertEquals("张三", draft.presetPickerName)

        val status = gson.fromJson(
            """
            {
              "order_id": 108,
              "order_no": "OO202612060001",
              "business_type": "其他出库",
              "order_status": "completed",
              "status": "confirmed",
              "confirmed_by": "张三",
              "confirmed_at": "2026-12-06 11:26:12",
              "remaining_seconds": 0
            }
            """.trimIndent(),
            OutboundQrStatusResult::class.java
        )
        assertEquals("confirmed", status.status)
        assertEquals("张三", status.confirmedBy)
        assertEquals("completed", status.orderStatus)
    }

    @Test
    fun `ScanEditDraft 持久化活跃扫码会话与直出原因并兼容旧版草稿`() {
        val draft = com.factory.wms.data.model.ScanEditDraft(
            lines = listOf(com.factory.wms.data.model.DraftScanLine(ScanLine("M001", 2.0))),
            warehouse = com.factory.wms.data.model.WarehouseDto(id = 1, code = "WH-A", name = "A仓库"),
            department = null,
            employee = null,
            contractNo = "",
            outboundBusinessType = "领料单",
            pendingQrSession = com.factory.wms.data.model.PersistedQrSessionDraft(
                orderId = 202L,
                orderNo = "OU202612060009",
                businessType = "领料单",
                warehouseLabel = "WH-A A仓库",
                presetPickerName = "张三",
                lineCount = 1,
                totalQuantity = 2.0,
                qrPngBase64 = "iVBORw0KGgo=",
                remainingSeconds = 240
            ),
            outboundFallbackReason = "未带手机",
            outboundFallbackDetail = "现场忘记带"
        )
        val restored = gson.fromJson(gson.toJson(draft), com.factory.wms.data.model.ScanEditDraft::class.java)
        assertEquals(202L, restored.pendingQrSession?.orderId)
        assertEquals("OU202612060009", restored.pendingQrSession?.orderNo)
        assertEquals("未带手机", restored.outboundFallbackReason)
        assertEquals("现场忘记带", restored.outboundFallbackDetail)

        val legacyJson = """{"lines":[],"contractNo":"","inboundBusinessType":"采购入库","inboundRemark":""}"""
        val legacy = gson.fromJson(legacyJson, com.factory.wms.data.model.ScanEditDraft::class.java)
        assertEquals(null, legacy.pendingQrSession)
        assertEquals(null, legacy.outboundFallbackReason)
        assertEquals(null, legacy.outboundFallbackDetail)
    }
}
