package com.factory.wms

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.unit.Density
import com.factory.wms.data.model.ScanLine
import com.factory.wms.ui.screens.ScanConfirmationLines
import com.factory.wms.ui.theme.WmsTheme
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class, qualifiers = "w320dp-h800dp-mdpi")
class FieldScanConfirmationTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var activity: ActivityController<ComponentActivity>

    @Before fun before() { activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible() }
    @After fun after() { disposeComposeActivity(activity) }

    private fun render(lines: List<ScanLine>, counting: Boolean) {
        activity.get().setContent {
            CompositionLocalProvider(LocalDensity provides Density(1f, 2f)) {
                WmsTheme { Column { ScanConfirmationLines(lines, counting) } }
            }
        }
    }

    @Test fun singleLineShowsCodeSpecQuantityAndUnit() {
        render(listOf(ScanLine("00012", 3.5, material_name = "轴承", material_spec = "6204", material_unit = "件")), false)
        compose.onNodeWithText("核对明细（1 行）").performClick()
        listOf("编码：00012", "规格：6204", "数量：3.5 件").forEach { compose.onNodeWithText(it).assertIsDisplayed() }
        compose.onNodeWithText("收起明细").performClick()
        compose.onNodeWithText("编码：00012").assertDoesNotExist()
    }

    @Test fun distinguishSameNamesAndExplicitZeroCountAtLargeFont() {
        render(listOf(
            ScanLine("00012", 0.0, material_name = "轴承", material_spec = "6204", material_unit = "件"),
            ScanLine("00013", 2.0, material_name = "轴承", material_spec = "6205", material_unit = "套")
        ), true)
        compose.onNodeWithText("核对明细（2 行）").performClick()
        compose.onAllNodesWithText("轴承").assertCountEquals(2)
        for (value in listOf("编码：00012", "规格：6204", "实盘：0 件", "实盘为零", "编码：00013", "规格：6205", "实盘：2 套")) {
            compose.onNodeWithText(value).assertExists()
        }
    }
}