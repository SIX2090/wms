package com.factory.wms

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.factory.wms.data.model.InOutDetailSummary
import com.factory.wms.data.model.UnitTotal
import com.factory.wms.ui.screens.InOutSummaryContent
import com.factory.wms.ui.theme.WmsTheme
import com.factory.wms.ui.viewmodel.report.InOutDirection
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** BUG-2026-12-10-006：出入库明细汇总卡按筛选方向显示，单向筛选不显示反向合计。 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class, qualifiers = "w360dp-h800dp-mdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class InOutSummaryDirectionTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: ActivityController<ComponentActivity>

    @Before fun setUp() {
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
    }

    @After fun tearDown() {
        disposeComposeActivity(controller)
    }

    private fun renderSummary(
        fontScale: Float = 1f,
        body: @Composable () -> Unit
    ) {
        controller.get().setContent {
            CompositionLocalProvider(LocalDensity provides Density(1f, fontScale)) {
                Box(Modifier.fillMaxSize()) {
                    WmsTheme(darkTheme = false) {
                        Box(Modifier.width(320.dp)) {
                            body()
                        }
                    }
                }
            }
        }
    }

    private fun assertTextNoOverflow(text: String) {
        val nodes = compose.onAllNodes(SemanticsMatcher("Exact summary text: $text") { node ->
            node.config.getOrNull(SemanticsProperties.Text)
                ?.any { it.text.replace("\u200B", "") == text } == true
        }, useUnmergedTree = true)
        val count = nodes.fetchSemanticsNodes().size
        assertTrue("Missing summary text: $text", count > 0)
        for (index in 0 until count) {
            val layouts = mutableListOf<TextLayoutResult>()
            nodes[index].performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
            assertFalse("Text overflow: $text", layouts.single().hasVisualOverflow)
            nodes[index].assertIsDisplayed()
        }
    }

    @Test fun allDirectionShowsCountInboundAndOutbound() {
        renderSummary {
            InOutSummaryContent(
                summary = InOutDetailSummary(totalCount = 14, totalInQuantity = 25.0, totalOutQuantity = 18.5, inUnitsData = listOf(UnitTotal("件", 25.0)), outUnitsData = listOf(UnitTotal("件", 18.5))),
                direction = InOutDirection.ALL
            )
        }
        compose.onNodeWithText("笔数").assertIsDisplayed()
        compose.onNodeWithText("14").assertIsDisplayed()
        compose.onNodeWithText("入库合计").assertIsDisplayed()
        compose.onNodeWithText("25 件").assertIsDisplayed()
        compose.onNodeWithText("出库合计").assertIsDisplayed()
        compose.onNodeWithText("18.5 件").assertIsDisplayed()
    }

    @Test fun inboundDirectionHidesOutboundTotal() {
        renderSummary {
            InOutSummaryContent(
                summary = InOutDetailSummary(totalCount = 7, totalInQuantity = 25.0, totalOutQuantity = 0.0, inUnitsData = listOf(UnitTotal("件", 25.0))),
                direction = InOutDirection.IN
            )
        }
        compose.onNodeWithText("笔数").assertIsDisplayed()
        compose.onNodeWithText("7").assertIsDisplayed()
        compose.onNodeWithText("入库合计").assertIsDisplayed()
        compose.onNodeWithText("25 件").assertIsDisplayed()
        compose.onNodeWithText("出库合计").assertDoesNotExist()
    }

    @Test fun outboundDirectionHidesInboundTotal() {
        renderSummary {
            InOutSummaryContent(
                summary = InOutDetailSummary(totalCount = 7, totalInQuantity = 0.0, totalOutQuantity = 25.0, outUnitsData = listOf(UnitTotal("件", 25.0))),
                direction = InOutDirection.OUT
            )
        }
        compose.onNodeWithText("笔数").assertIsDisplayed()
        compose.onNodeWithText("7").assertIsDisplayed()
        compose.onNodeWithText("出库合计").assertIsDisplayed()
        compose.onNodeWithText("25 件").assertIsDisplayed()
        compose.onNodeWithText("入库合计").assertDoesNotExist()
    }

    @Test fun inboundDirectionFitsWithoutOverflowAtLargeFont() {
        val bigQty = 12345678.5
        renderSummary(fontScale = 2f) {
            InOutSummaryContent(
                summary = InOutDetailSummary(totalCount = 99, totalInQuantity = bigQty, totalOutQuantity = 0.0, inUnitsData = listOf(UnitTotal("件", bigQty))),
                direction = InOutDirection.IN
            )
        }
        assertTextNoOverflow("入库合计")
        assertTextNoOverflow("12345678.5 件")
        compose.onNodeWithText("出库合计").assertDoesNotExist()
    }

    @Test fun outboundDirectionFitsWithoutOverflowAtLargeFont() {
        val bigQty = 12345678.5
        renderSummary(fontScale = 2f) {
            InOutSummaryContent(
                summary = InOutDetailSummary(totalCount = 88, totalInQuantity = 0.0, totalOutQuantity = bigQty, outUnitsData = listOf(UnitTotal("件", bigQty))),
                direction = InOutDirection.OUT
            )
        }
        assertTextNoOverflow("出库合计")
        assertTextNoOverflow("12345678.5 件")
        compose.onNodeWithText("入库合计").assertDoesNotExist()
    }
    @Test fun mixedUnitsNeverRenderAggregatesOrJoinedZeros() {
        renderSummary {
            InOutSummaryContent(
                InOutDetailSummary(14, 30.0, 0.0,
                    inUnitsData = listOf(UnitTotal("件", 20.0), UnitTotal("包", 10.0)),
                    outUnitsData = listOf(UnitTotal("件", 0.0), UnitTotal("包", 0.0)))
            )
        }
        compose.onNodeWithText("14").assertIsDisplayed()
        compose.onNodeWithText("入库合计").assertDoesNotExist()
        compose.onNodeWithText("出库合计").assertDoesNotExist()
        compose.onNodeWithText("30").assertDoesNotExist()
    }

}
