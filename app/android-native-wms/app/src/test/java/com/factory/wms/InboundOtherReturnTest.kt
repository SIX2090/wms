package com.factory.wms

import com.factory.wms.data.model.DEFAULT_OTHER_IN_PURPOSES
import com.factory.wms.data.model.DepartmentDto
import com.factory.wms.data.model.DraftScanLine
import com.factory.wms.data.model.EmployeeDto
import com.factory.wms.data.model.InboundRequest
import com.factory.wms.data.model.ScanEditDraft
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.model.WarehouseDto
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 2026-12-06 手机端入库（方案 A：采购入库 / 其他入库含生产退料）模型与草稿单测。
 */
class InboundOtherReturnTest {
    private val gson = Gson()

    @Test
    fun otherInRequestSerializesReturnDepartmentEmployeeAndPurpose() {
        val req = InboundRequest(
            lines = listOf(ScanLine(material_code = "M-RET-01", quantity = 3.0)),
            businessType = "其他入库",
            warehouse = "WH-A",
            warehouseCode = "WH-A",
            supplierId = null,
            supplier = null,
            contractNo = "HT-2026-01",
            purpose = "生产退料",
            departmentId = 5L,
            department = "装配车间",
            employeeId = 12L,
            returner = "张三",
            remark = "余料退仓"
        )
        val json = gson.toJson(req)
        assertTrue(json.contains("\"business_type\":\"其他入库\""))
        assertTrue(json.contains("\"purpose\":\"生产退料\""))
        assertTrue(json.contains("\"department_id\":5"))
        assertTrue(json.contains("\"department\":\"装配车间\""))
        assertTrue(json.contains("\"employee_id\":12"))
        assertTrue(json.contains("\"returner\":\"张三\""))
        assertTrue(json.contains("\"remark\":\"余料退仓\""))
    }

    @Test
    fun defaultOtherInPurposesStartsWithProductionReturn() {
        assertEquals("生产退料", DEFAULT_OTHER_IN_PURPOSES.first())
        assertTrue(DEFAULT_OTHER_IN_PURPOSES.contains("其他入库"))
    }

    @Test
    fun scanEditDraftPersistsInboundBusinessTypeAndPurposeWithLegacyCompat() {
        val draft = ScanEditDraft(
            lines = listOf(DraftScanLine(ScanLine("M-01", 2.0))),
            warehouse = WarehouseDto(id = 1, code = "WH-A", name = "A仓库"),
            department = DepartmentDto(id = 5L, code = "D01", name = "装配车间"),
            employee = EmployeeDto(id = 12L, code = "E01", name = "张三"),
            contractNo = "",
            inboundBusinessType = "其他入库",
            inboundPurpose = "生产退料",
            inboundRemark = "工单余料"
        )
        val restored = gson.fromJson(gson.toJson(draft), ScanEditDraft::class.java)
        assertEquals("其他入库", restored.inboundBusinessType)
        assertEquals("生产退料", restored.inboundPurpose)
        assertEquals("装配车间", restored.department?.name)
        assertEquals("张三", restored.employee?.name)

        // 旧版草稿 JSON 不含 inboundPurpose 时安全反序列化为 null
        val legacyJson = """{"lines":[],"contractNo":"","inboundBusinessType":"采购入库","inboundRemark":""}"""
        val legacy = gson.fromJson(legacyJson, ScanEditDraft::class.java)
        assertEquals("采购入库", legacy.inboundBusinessType)
        assertNull(legacy.inboundPurpose)
    }
}
