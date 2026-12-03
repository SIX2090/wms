package com.factory.wms

import com.factory.wms.data.model.MaterialDto
import com.factory.wms.ui.viewmodel.scan.MATERIAL_PENDING
import com.factory.wms.ui.viewmodel.scan.scanMaterialWarning
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException

class FieldMaterialEntryTest {
    private fun response(status: String, historical: Boolean = false) = Result.success(
        Gson().fromJson("""{"code":"000123","status":"$status","existing_check_line":$historical}""", MaterialDto::class.java)
    )

    @Test fun `active matches the exact code including leading zeros`() {
        assertNull(scanMaterialWarning("000123", response("active")))
        assertEquals("物料编码不匹配", scanMaterialWarning("123", response("active")))
        assertEquals("物料不存在", scanMaterialWarning("404", Result.failure(IllegalArgumentException("物料不存在"))))
    }

    @Test fun `inactive needs the selected historical check line or an opening balance`() {
        assertEquals("物料已停用", scanMaterialWarning("000123", response("inactive", true)))
        assertEquals("物料已停用", scanMaterialWarning("000123", response("inactive"), 42))
        assertNull(scanMaterialWarning("000123", response("inactive", true), 42))
        assertNull(scanMaterialWarning("000123", response("inactive"), openingBalance = true))
        assertNull(scanMaterialWarning("000123", response("inactive", true), openingBalance = true))
    }

    @Test fun `offline or old archive data remains unverified`() {
        assertEquals(MATERIAL_PENDING, scanMaterialWarning("000123", Result.failure(IOException("离线"))))
        val cached = response("active").getOrThrow().copy(fromCache = true)
        assertEquals(MATERIAL_PENDING, scanMaterialWarning("000123", Result.success(cached)))
        assertEquals(MATERIAL_PENDING, scanMaterialWarning("000123", response("")))
    }
}
