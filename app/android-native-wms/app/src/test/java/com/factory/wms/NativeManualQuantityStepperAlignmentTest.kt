package com.factory.wms

import android.app.Application
import android.content.res.Configuration
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.unit.DpRect
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.ExtractedMaterial
import com.factory.wms.data.api.RecognizeMaterialResult
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.CheckOrderDto
import com.factory.wms.data.model.MaterialDto
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.ui.components.QuantityStepperButtonTopOffset
import com.factory.wms.ui.screens.OpeningStockScreen
import com.factory.wms.ui.screens.ScanBarcodeResult
import com.factory.wms.ui.screens.ScanScreenBase
import com.factory.wms.ui.screens.StocktakeRecognizeScreen
import com.factory.wms.ui.theme.CardBlue
import com.factory.wms.ui.theme.WmsTheme
import com.factory.wms.ui.viewmodel.ai.AiUiState
import com.factory.wms.ui.viewmodel.ai.AiViewModel
import com.factory.wms.ui.viewmodel.opening.OpeningStockUiState
import com.factory.wms.ui.viewmodel.opening.OpeningStockViewModel
import com.factory.wms.ui.viewmodel.scan.ScanUiState
import com.factory.wms.ui.viewmodel.scan.ScanViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.After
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
import kotlin.math.abs

/**
 * BUG-2026-12-06-001 回归：手机端手动添加物料弹窗及同类数量步进器中，
 * `-`/`+` 按钮与数量输入框边框本体必须严格垂直居中对齐，提示文案移至行下全宽展示。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class, qualifiers = "w320dp-h800dp-mdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NativeManualQuantityStepperAlignmentTest {
    @get:Rule(order = Int.MIN_VALUE)
    val wmsSettings = WmsSettingsDataStoreRule()

    @get:Rule
    val compose = createEmptyComposeRule()

    private lateinit var activity: ActivityController<ComponentActivity>
    private lateinit var originalConfig: Configuration
    private val viewModels = mutableListOf<androidx.lifecycle.ViewModel>()

    @Before
    fun before() {
        activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        originalConfig = Configuration(activity.get().resources.configuration)
    }

    @After
    fun after() {
        try {
            closeWmsTestViewModels(viewModels)
            viewModels.clear()
            @Suppress("DEPRECATION")
            activity.get().resources.updateConfiguration(originalConfig, activity.get().resources.displayMetrics)
            disposeComposeActivity(activity)
        } finally {
            RetrofitClient.setToken(null)
            RetrofitClient.setBaseUrl("")
        }
    }

    private fun DpRect.centerYDp(): Float = (top.value + bottom.value) / 2f
    private fun DpRect.widthDp(): Float = right.value - left.value
    private fun DpRect.heightDp(): Float = bottom.value - top.value

    private fun assertStepperAligned(
        scene: String,
        minusBounds: DpRect,
        plusBounds: DpRect,
        fieldBounds: DpRect,
        supportingBounds: DpRect? = null
    ) {
        val fieldBoxTop = fieldBounds.top.value + QuantityStepperButtonTopOffset.value
        val fieldBoxBottom = fieldBounds.bottom.value
        val fieldBoxCenterY = (fieldBoxTop + fieldBoxBottom) / 2f
        val minusCenterY = minusBounds.centerYDp()
        val plusCenterY = plusBounds.centerYDp()

        assertTrue(
            "$scene: 减号按钮尺寸不足 48dp (${minusBounds.widthDp()}x${minusBounds.heightDp()})",
            minusBounds.widthDp() >= 47.5f && minusBounds.heightDp() >= 47.5f
        )
        assertTrue(
            "$scene: 加号按钮尺寸不足 48dp (${plusBounds.widthDp()}x${plusBounds.heightDp()})",
            plusBounds.widthDp() >= 47.5f && plusBounds.heightDp() >= 47.5f
        )

        if (supportingBounds != null) {
            assertTrue(
                "$scene: 辅助提示应位于输入框下方独立行 (supporting.top=${supportingBounds.top}, field.bottom=${fieldBounds.bottom})",
                supportingBounds.top.value >= fieldBounds.bottom.value - 0.5f
            )
        }

        assertTrue(
            "$scene: 减号与加号未水平对齐 (minusY=$minusCenterY, plusY=$plusCenterY)",
            abs(minusCenterY - plusCenterY) <= 0.5f
        )
        assertTrue(
            "$scene: 减号按钮与输入框边框未垂直居中对齐 (minusY=$minusCenterY, fieldBoxCenterY=$fieldBoxCenterY, field=$fieldBounds, minus=$minusBounds)",
            abs(minusCenterY - fieldBoxCenterY) <= 1.0f
        )
        assertTrue(
            "$scene: 加号按钮与输入框边框未垂直居中对齐 (plusY=$plusCenterY, fieldBoxCenterY=$fieldBoxCenterY, field=$fieldBounds, plus=$plusBounds)",
            abs(plusCenterY - fieldBoxCenterY) <= 1.0f
        )
    }

    private fun renderScanManualDialog(fontScale: Float) {
        val resources = activity.get().resources
        @Suppress("DEPRECATION")
        resources.updateConfiguration(Configuration(originalConfig).apply { this.fontScale = fontScale }, resources.displayMetrics)
        val vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { viewModels += it }
        var quantity by mutableStateOf("1")
        activity.get().setContent {
            WmsTheme(darkTheme = false) {
                ScanScreenBase(
                    title = "入库",
                    subtitle = "合成验证",
                    gradient = CardBlue,
                    onBack = {},
                    scanLines = emptyList(),
                    totalQuantity = 0.0,
                    viewModel = vm,
                    snackbarHostState = remember { SnackbarHostState() },
                    isLoading = false,
                    showScannerDialog = true,
                    onShowScanner = {},
                    onDismissScanner = {},
                    manualCode = "M-1",
                    manualQty = quantity,
                    onManualCodeChange = {},
                    onManualQtyChange = { quantity = it },
                    onManualAdd = {},
                    onScanBarcode = { ScanBarcodeResult.Rejected },
                    onSubmitClick = {},
                    submitLabel = "提交入库",
                    submitColor = CardBlue
                )
            }
        }
        val minus = compose.onNodeWithContentDescription("减1").getUnclippedBoundsInRoot()
        val plus = compose.onNodeWithContentDescription("加1").getUnclippedBoundsInRoot()
        val field = compose.onNode(hasSetTextAction() and hasText("数量")).getUnclippedBoundsInRoot()
        val hint = compose.onNodeWithText("数量必须大于 0，支持小数").assertIsDisplayed().getUnclippedBoundsInRoot()
        assertStepperAligned("ScanScreenBase(fontScale=$fontScale)", minus, plus, field, hint)
    }

    @Test
    fun scanManualDialogStepperAlignsAtDefaultFont() = renderScanManualDialog(1.0f)

    @Test
    fun scanManualDialogStepperAlignsAtLargeFont() = renderScanManualDialog(1.5f)

    @Suppress("UNCHECKED_CAST")
    @Test
    fun openingStockManualDialogStepperAligns() {
        RetrofitClient.setSession("http://127.0.0.1:9/", "synthetic-owner", 91)
        val vm = OpeningStockViewModel(ApplicationProvider.getApplicationContext<Application>()).also { viewModels += it }
        val warehouse = WarehouseDto(1, "WH1", "一号仓")
        val state = OpeningStockViewModel::class.java.getDeclaredField("_uiState")
            .also { it.isAccessible = true }
            .get(vm) as MutableStateFlow<OpeningStockUiState>
        state.value = OpeningStockUiState(warehouses = listOf(warehouse), selectedWarehouse = warehouse)

        activity.get().setContent {
            WmsTheme(darkTheme = false) {
                OpeningStockScreen(vm, canEdit = true) {}
            }
        }
        compose.onNodeWithText("手动添加").assertIsDisplayed().performClick()
        val minus = compose.onNodeWithContentDescription("减1").getUnclippedBoundsInRoot()
        val plus = compose.onNodeWithContentDescription("加1").getUnclippedBoundsInRoot()
        val field = compose.onNode(hasSetTextAction() and hasText("数量")).getUnclippedBoundsInRoot()
        val hint = compose.onNodeWithText("数量必须大于 0，支持小数").assertIsDisplayed().getUnclippedBoundsInRoot()
        assertStepperAligned("OpeningStockScreen(manualAdd)", minus, plus, field, hint)
    }

    @Suppress("UNCHECKED_CAST")
    @Test
    fun aiStocktakeQuantityStepperAligns() {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val ai = AiViewModel(app).also { viewModels += it }
        val scan = ScanViewModel(app).also { viewModels += it }
        val scanField = ScanViewModel::class.java.getDeclaredField("_uiState").also { it.isAccessible = true }
        (scanField.get(scan) as MutableStateFlow<ScanUiState>).value = ScanUiState(
            selectedWarehouse = WarehouseDto(1, "WH1", "一号仓"),
            selectedCheckOrder = CheckOrderDto(1, "PD-20261206-001"),
            selectedLocation = "A 区"
        )
        val aiField = AiViewModel::class.java.getDeclaredField("_uiState").also { it.isAccessible = true }
        (aiField.get(ai) as MutableStateFlow<AiUiState>).value = AiUiState(
            recognizedMaterial = RecognizeMaterialResult(
                null,
                ExtractedMaterial(null, "内六角螺栓", "M8×30", null, .92, "银色"),
                listOf(
                    MaterialDto(1, "WL-000238", "不锈钢内六角螺栓", null, "M8×30", "件", "紧固件", null, null, null, null, null),
                    MaterialDto(2, "WL-000241", "镀锌内六角螺栓", null, "M8×30", "件", "紧固件", null, null, null, null, null)
                ),
                2
            )
        )

        activity.get().setContent {
            WmsTheme(darkTheme = false) {
                StocktakeRecognizeScreen(ai, scan) {}
            }
        }
        compose.onNodeWithText("WL-000238").performScrollTo().performClick()
        // 先滚动整行最高元素（输入框）到视口内，再在同一滚动位置同步测量三个节点，
        // 避免分次 performScrollTo() 引入 4dp 滚动位置差。
        val field = compose.onNode(hasSetTextAction() and hasText("数量")).performScrollTo().getUnclippedBoundsInRoot()
        val minus = compose.onNodeWithContentDescription("减1").getUnclippedBoundsInRoot()
        val plus = compose.onNodeWithContentDescription("加1").getUnclippedBoundsInRoot()
        assertStepperAligned("AiScreens(StocktakeRecognize)", minus, plus, field)
    }
}
