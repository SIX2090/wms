package com.factory.wms.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

class StableOccurrenceKeyTest {

    private data class Row(val code: String, val ref: String)

    @Test
    fun `unique business keys stay unchanged when item inserted at top`() {
        val before = listOf(Row("M001", "IN-1"), Row("M002", "IN-2"))
        val after = listOf(Row("M000", "IN-0")) + before

        val keyM001Before = before.stableOccurrenceKey(0) { "${it.code}|${it.ref}" }
        val keyM001After = after.stableOccurrenceKey(1) { "${it.code}|${it.ref}" }
        val keyM002Before = before.stableOccurrenceKey(1) { "${it.code}|${it.ref}" }
        val keyM002After = after.stableOccurrenceKey(2) { "${it.code}|${it.ref}" }

        assertEquals("M001|IN-1#0", keyM001Before)
        assertEquals(keyM001Before, keyM001After)
        assertEquals("M002|IN-2#0", keyM002Before)
        assertEquals(keyM002Before, keyM002After)
    }

    @Test
    fun `duplicate business keys remain distinct and deterministic`() {
        val rows = listOf(
            Row("M001", "IN-1"),
            Row("M002", "IN-2"),
            Row("M001", "IN-1")
        )
        val keys = rows.indices.map { idx ->
            rows.stableOccurrenceKey(idx) { "${it.code}|${it.ref}" }
        }
        assertEquals(listOf("M001|IN-1#0", "M002|IN-2#0", "M001|IN-1#1"), keys)
        assertNotEquals(keys[0], keys[2])
    }
}
