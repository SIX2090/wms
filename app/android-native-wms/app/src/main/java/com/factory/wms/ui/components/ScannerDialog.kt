package com.factory.wms.ui.components

import android.Manifest
import android.content.pm.PackageManager
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.Camera
import androidx.camera.core.CameraSelector
import androidx.camera.core.ExperimentalGetImage
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.animation.core.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.FlashOff
import androidx.compose.material.icons.filled.FlashOn
import androidx.compose.material.icons.outlined.WarningAmber
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.ContextCompat
import com.google.mlkit.vision.barcode.BarcodeScannerOptions
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.common.InputImage
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * AI-MOB-CONTINUOUS-SCAN-01：连续扫描的节流窗口（毫秒）。
 *
 * 为什么要节流：弹窗不再随扫码关闭后，同一件货停在镜头前会被相机连续多帧命中。
 * 900ms 的窗口既覆盖"同一码在 1~3 帧内反复命中"（30fps 下约 33~100ms），
 * 又不拖慢人手换件的节奏（实测间隔通常 > 1s）。
 */
private const val CONTINUOUS_SCAN_THROTTLE_MS = 900L

/** 持续对准同一码只记一次。连续多帧移开后再扫，或由操作员明确放行。 */
internal class BarcodePresence {
    private var last: String? = null
    private var missingSince: Long? = null
    private var misses = 0

    fun next(codes: List<String>, now: Long): String? {
        if (codes.isEmpty()) {
            if (missingSince == null) missingSince = now
            if (++misses >= 3 && now - (missingSince ?: now) >= 300L) last = null
            return null
        }
        misses = 0
        missingSince = null
        // 多个码一起出现时不能按识别顺序在相邻帧中交替加数。
        if (codes.distinct().size != 1 || last == codes.first()) return null
        return codes.first().also { last = it }
    }

    fun release() { last = null }
}

@androidx.annotation.OptIn(
    markerClass = [
        ExperimentalGetImage::class,
        androidx.camera.camera2.interop.ExperimentalCamera2Interop::class
    ]
)
@Composable
fun ScannerDialog(
    onDismiss: () -> Unit,
    onBarcodeScanned: (String) -> Unit,
    /**
     * 连续扫描模式（AI-MOB-CONTINUOUS-SCAN-01）。
     *
     * 开启后扫中一码**不关闭**对话框，相机保持预览，用户可以接着扫下一件。
     * 仓库现场一个托盘常 20~50 件货，旧行为"扫一码关一次相机 + 手动再点开"
     * 会让一次收货多出 40~100 次点击，是移动端最大的一处效率损耗。
     *
     * 关闭时保持旧行为（扫中即回调并退出），供"只需扫一个码"的场景使用。
     */
    continuous: Boolean = true,
    /** 连续模式下已扫条数，用于顶部计数回显（由调用方维护，弹窗不自己计数）。 */
    scannedCount: Int = 0,
    /** 连续模式下最近一次扫中的条码，用于顶部回显"已加 XXX"。 */
    lastScannedCode: String? = null,
    feedbackMessage: String? = null,
    onManualInput: () -> Unit = onDismiss,
    onUndo: (() -> Unit)? = null,
    pendingScans: Int = 0,
    onChooseCodes: ((List<String>) -> Unit)? = null,
    waitForRemoval: String? = null,
    highResolution: Boolean = false,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    var hasCameraPermission by remember { mutableStateOf(false) }
    var isTorchOn by remember { mutableStateOf(false) }
    var cameraError by remember { mutableStateOf<String?>(null) }

    // Track the camera provider and preview view for cleanup
    var previewView by remember { mutableStateOf<PreviewView?>(null) }
    var cameraProvider by remember { mutableStateOf<ProcessCameraProvider?>(null) }
    // Camera object returned by bindToLifecycle, used to control the torch (C1)
    var camera by remember { mutableStateOf<Camera?>(null) }

    // Reuse the ML Kit scanner and the analysis executor across fibre creations (H2/C2).
    // They are created once and explicitly shut down on dispose to avoid leaks.
    val barcodeScanner = remember {
        BarcodeScanning.getClient(
            BarcodeScannerOptions.Builder()
                .setBarcodeFormats(Barcode.FORMAT_ALL_FORMATS)
                .build()
        )
    }
    val analysisExecutor = remember { Executors.newSingleThreadExecutor() }
    // Thread-safe guard so the scanf callback fires only once per dialog open (H4)
    val scannedFlag = remember { AtomicBoolean(false) }
    val presence = remember {
        BarcodePresence().apply { waitForRemoval?.let { next(listOf(it), 0L) } }
    }
    var zoomed by remember { mutableStateOf(false) }
    var separate by remember { mutableStateOf(false) }
    val disposed = remember { AtomicBoolean(false) }
    val deliver = rememberUpdatedState(onBarcodeScanned)
    var multiple by remember { mutableStateOf(false) }

    // AI-MOB-CONTINUOUS-SCAN-01：连续模式下 scannedFlag 不再"一置位到底"，
    // 而是每次回调后延迟复位，形成节流窗口：
    //   - 挡住同一件货在镜头前停留时被重复回调（原先靠"关弹窗"达到同样效果，现在弹窗不关）；
    //   - 窗口过后自动放行，下一条码立即可扫。
    // 节流窗口取 900ms：实测人手换件的间隔通常 > 1s，而相机在 30fps 下
    // 同一码会在 1~3 帧内被反复命中，900ms 足以覆盖两条极端情况且不拖慢节奏。
    val continuousRef = rememberUpdatedState(continuous)

    // 节流窗口用"令牌"实现，避免 postDelayed 与手动放行（继续扫按钮）互相踩：
    //   - requestId 每开一个新窗口就自增；定时复位只在"自己仍是当前窗口"时生效。
    //   - 若用户点了"继续扫"（手动开新窗口），先前排队的定时复位会发现 requestId
    //     已经变了，于是直接放弃 —— 否则它会把用户刚扫中的码错误放行出去。
    val throttleOwner = remember {
        object {
            val handler = android.os.Handler(android.os.Looper.getMainLooper())
            var requestId = 0

            /** 开一个节流窗口：窗口结束后自动复位 scannedFlag。 */
            fun arm() {
                requestId++
                val mine = requestId
                handler.postDelayed({
                    if (requestId == mine) scannedFlag.set(false)
                }, CONTINUOUS_SCAN_THROTTLE_MS)
            }

            /** 立即复位并接管为当前窗口（用户在窗口期内又扫了一件）。 */
            fun releaseNow() {
                requestId++
                scannedFlag.set(false)
            }
        }
    }

    val permissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        hasCameraPermission = granted
        cameraError = if (granted) null else "未取得相机权限"
    }

    LaunchedEffect(Unit) {
        when {
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA)
                == PackageManager.PERMISSION_GRANTED -> hasCameraPermission = true
            else -> permissionLauncher.launch(Manifest.permission.CAMERA)
        }
    }

    // Release all camera resources and the executor/scanner when the dialog is dismissed (C2/H2)
    DisposableEffect(Unit) {
        onDispose {
            disposed.set(true)
            cameraProvider?.unbindAll()
            analysisExecutor.shutdown()
            barcodeScanner.close()
            camera = null
            previewView = null
            cameraProvider = null
        }
    }

    // Scanning animation
    val infiniteTransition = rememberInfiniteTransition(label = "scan_line")
    val scanLineOffset by infiniteTransition.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(
            animation = tween(2000, easing = LinearEasing),
            repeatMode = RepeatMode.Restart
        ),
        label = "scan_line_offset"
    )

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(
            usePlatformDefaultWidth = false,
            decorFitsSystemWindows = false
        )
    ) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(Color.Black)
        ) {
            if (hasCameraPermission && cameraError == null) {
                AndroidView(
                    factory = { ctx ->
                        val view = PreviewView(ctx).apply {
                            scaleType = PreviewView.ScaleType.FIT_CENTER
                        }
                        previewView = view

                        // Initialize camera asynchronously using addListener (non-blocking)
                        val cameraProviderFuture = ProcessCameraProvider.getInstance(ctx)
                        cameraProviderFuture.addListener({
                            if (disposed.get()) return@addListener
                            try {
                                val provider = cameraProviderFuture.get()
                                cameraProvider = provider

                                val preview = Preview.Builder().build().also {
                                    it.setSurfaceProvider(view.surfaceProvider)
                                }

                                // BUG-2026-08-09-002 / P-08（2026-11-24）：继续使用 CameraX 1.3+ ResolutionSelector
                                // 包装标签的小码需要更多像素，其余出入库连扫保持原分辨率。
                                val resolutionSelector = ResolutionSelector.Builder()
                                    .setAspectRatioStrategy(AspectRatioStrategy.RATIO_16_9_FALLBACK_AUTO_STRATEGY)
                                    .setResolutionStrategy(
                                        ResolutionStrategy(
                                            if (highResolution) android.util.Size(1920, 1080) else android.util.Size(1280, 720),
                                            ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER
                                        )
                                    )
                                    .build()

                                val imageAnalysis = ImageAnalysis.Builder()
                                    .setResolutionSelector(resolutionSelector)
                                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                                    .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_YUV_420_888)
                                    .build()
                                    .also {
                                        it.setAnalyzer(analysisExecutor) { imageProxy: ImageProxy ->
                                            val mediaImage = imageProxy.image
                                            if (mediaImage != null) {
                                                val image = InputImage.fromMediaImage(
                                                    mediaImage,
                                                    imageProxy.imageInfo.rotationDegrees
                                                )
                                                // 连扫期间持续分析画面，让不同编码无需等上一个定时器。
                                                if (disposed.get() || (!continuousRef.value && scannedFlag.get())) {
                                                    imageProxy.close()
                                                } else {
                                                    barcodeScanner.process(image)
                                                        .addOnSuccessListener { barcodes ->
                                                            if (disposed.get()) return@addOnSuccessListener
                                                            val codes = barcodes.mapNotNull { it.rawValue?.let(::materialScanCode) }
                                                                .filter(String::isNotEmpty).distinct()
                                                            multiple = codes.size > 1
                                                            if (multiple && onChooseCodes != null && scannedFlag.compareAndSet(false, true)) {
                                                                onChooseCodes(codes)
                                                                return@addOnSuccessListener
                                                            }
                                                            if (waitForRemoval != null && !continuousRef.value) {
                                                                separate = codes.singleOrNull() == waitForRemoval
                                                                if (presence.next(codes, android.os.SystemClock.elapsedRealtime()) == null) return@addOnSuccessListener
                                                            }
                                                            val rawValue = if (continuousRef.value) {
                                                                presence.next(codes, android.os.SystemClock.elapsedRealtime())
                                                                    ?.also { throttleOwner.releaseNow() }
                                                            } else codes.singleOrNull()
                                                            if (!rawValue.isNullOrEmpty() && scannedFlag.compareAndSet(false, true)) {
                                                                deliver.value(rawValue)
                                                                if (continuousRef.value) {
                                                                    throttleOwner.arm()
                                                                }
                                                            }
                                                        }
                                                        .addOnFailureListener { e ->
                                                            android.util.Log.w("ScannerDialog", "条码识别失败，继续分析后续帧", e)
                                                        }
                                                        .addOnCompleteListener {
                                                            // Close exactly once, here, after success/failure
                                                            imageProxy.close()
                                                        }
                                                }
                                            } else {
                                                imageProxy.close()
                                            }
                                        }
                                    }

                                val cameraSelector = CameraSelector.DEFAULT_BACK_CAMERA

                                provider.unbindAll()
                                camera = provider.bindToLifecycle(
                                    lifecycleOwner,
                                    cameraSelector,
                                    preview,
                                    imageAnalysis
                                )

                                // Enable continuous autofocus for reliable barcode scanning
                                camera?.let { cam ->
                                    val camera2Control = androidx.camera.camera2.interop.Camera2CameraControl.from(cam.cameraControl)
                                    val options = androidx.camera.camera2.interop.CaptureRequestOptions.Builder()
                                        .setCaptureRequestOption(
                                            android.hardware.camera2.CaptureRequest.CONTROL_AF_MODE,
                                            android.hardware.camera2.CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_PICTURE
                                        )
                                        .build()
                                    camera2Control.captureRequestOptions = options
                                }
                            } catch (e: Exception) {
                                cameraError = e.message ?: "相机启动失败"
                                Toast.makeText(ctx, cameraError, Toast.LENGTH_SHORT).show()
                            }
                        }, ContextCompat.getMainExecutor(ctx))

                        view
                    },
                    modifier = Modifier.fillMaxSize()
                )

                ScannerFrameOverlay(scanLineOffset)

            } else if (cameraError != null) {
                ScannerUnavailableContent(
                    onManualInput = onManualInput,
                    onRetry = {
                        cameraProvider?.unbindAll()
                        camera = null
                        isTorchOn = false
                        if (hasCameraPermission) cameraError = null
                        else permissionLauncher.launch(Manifest.permission.CAMERA)
                    }
                )
            }

            // Top bar
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 48.dp)
                    .statusBarsPadding(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                IconButton(
                    onClick = onDismiss,
                    modifier = Modifier
                        .size(48.dp)
                        .background(
                            Color.White.copy(alpha = 0.15f),
                            RoundedCornerShape(12.dp)
                        )
                ) {
                    Icon(
                        Icons.Filled.Close,
                        "关闭",
                        tint = Color.White,
                        modifier = Modifier.size(22.dp)
                    )
                }

                Text(
                    if (cameraError != null) {
                        if (continuous) "连续扫码" else "单次扫码"
                    } else if (continuous && scannedCount > 0) "已扫 $scannedCount 次 · 继续扫下一件"
                    else "将条码置于框内扫描",
                    color = if (continuous && scannedCount > 0) Color(0xFF7CFFB2) else Color.White,
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Medium
                )

                // Torch toggle actually drives CameraControl.enableTorch (C1)
                IconButton(
                    enabled = camera != null && cameraError == null,
                    onClick = {
                        val cam = camera
                        if (cam != null && cam.cameraInfo.hasFlashUnit()) {
                            val newValue = !isTorchOn
                            cam.cameraControl.enableTorch(newValue)
                            isTorchOn = newValue
                        }
                    },
                    modifier = Modifier
                        .size(48.dp)
                        .background(
                            Color.White.copy(alpha = 0.15f),
                            RoundedCornerShape(12.dp)
                        )
                ) {
                    Icon(
                        if (isTorchOn) Icons.Filled.FlashOn else Icons.Filled.FlashOff,
                        if (isTorchOn) "关闭手电筒" else "打开手电筒",
                        tint = if (isTorchOn) Color(0xFFFFD700) else Color.White,
                        modifier = Modifier.size(22.dp)
                    )
                }
            }

            // Recovery controls occupy this area in the camera-error state.
            if (cameraError == null) Column(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .fillMaxWidth()
                    .padding(horizontal = 24.dp)
                    .padding(bottom = 48.dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                if (onChooseCodes != null) {
                    if (!feedbackMessage.isNullOrBlank()) Text(feedbackMessage, color = Color.White)
                    if (separate) Text("请移开上一个条码", color = Color.White)
                    Row {
                        TextButton(onClick = {
                            camera?.let { cam ->
                                val max = cam.cameraInfo.zoomState.value?.maxZoomRatio ?: 1f
                                cam.cameraControl.setZoomRatio(if (zoomed) 1f else minOf(max, 2f))
                                zoomed = !zoomed
                            }
                        }) { Text(if (zoomed) "恢复 1×" else "放大 2×", color = Color.White) }
                        TextButton(onClick = onManualInput) { Text("补充资料", color = Color.White) }
                    }
                }
                if (continuous && lastScannedCode != null) {
                    // 回显"刚扫到了什么"——连续模式下弹窗不关，用户需要确认这一件确实进去了，
                    // 否则会怀疑漏扫而重复扫（重复扫会被 addScanLine 累加，反而多货）。
                    Surface(
                        color = Color(0xFF1B5E20).copy(alpha = 0.92f),
                        shape = RoundedCornerShape(10.dp)
                    ) {
                        Text(
                            feedbackMessage ?: "已加入：$lastScannedCode",
                            color = Color.White,
                            fontSize = 15.sp,
                            fontWeight = FontWeight.Medium,
                            modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp)
                        )
                    }
                    Spacer(modifier = Modifier.height(14.dp))
                }

                if (onUndo != null && pendingScans == 0) {
                    TextButton(onClick = onUndo) { Text("撤销上次添加", color = Color.White) }
                }
                Text(
                    when {
                        pendingScans > 0 -> "还有 $pendingScans 次扫码正在核对，请稍候"
                        multiple -> "检测到多个条码，请只对准一个"
                        continuous -> "同码移开再扫，或点「继续扫」再加一件"
                        else -> "将条码对准扫描框，自动识别"
                    },
                    color = Color.White.copy(alpha = 0.7f),
                    fontSize = 14.sp,
                    textAlign = TextAlign.Center
                )

                if (continuous) {
                    Spacer(modifier = Modifier.height(16.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(12.dp)
                    ) {
                        // 手速快于节流窗口时不用干等，点一下立即放行
                        OutlinedButton(
                            enabled = pendingScans == 0,
                            onClick = { presence.release(); throttleOwner.releaseNow() },
                            modifier = Modifier
                                .weight(1f)
                                .height(48.dp),
                            shape = RoundedCornerShape(12.dp),
                            colors = ButtonDefaults.outlinedButtonColors(
                                contentColor = Color.White
                            )
                        ) {
                            Text("继续扫", fontSize = 15.sp)
                        }
                        Button(
                            onClick = onDismiss,
                            enabled = pendingScans == 0,
                            modifier = Modifier
                                .weight(1f)
                                .height(48.dp),
                            shape = RoundedCornerShape(12.dp),
                            colors = ButtonDefaults.buttonColors(
                                containerColor = Color(0xFF4361EE)
                            )
                        ) {
                            Text(
                                if (scannedCount > 0) "完成（$scannedCount）" else "完成",
                                fontSize = 15.sp,
                                fontWeight = FontWeight.SemiBold
                            )
                        }
                    }
                }
            }
        }
    }
}

/** Visible recovery actions when camera permission or initialization is unavailable. */
@Composable
internal fun ScannerUnavailableContent(onManualInput: () -> Unit, onRetry: () -> Unit) {
    Column(Modifier.fillMaxSize().padding(horizontal = 24.dp, vertical = 120.dp),
        horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Icon(Icons.Outlined.WarningAmber, contentDescription = null, tint = Color.White, modifier = Modifier.size(32.dp))
        Spacer(Modifier.height(8.dp))
        Text("摄像头不可用", color = Color.White, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(8.dp))
        Text("无法使用摄像头，可改为手动输入编码", color = Color.White, fontSize = 16.sp,
            textAlign = TextAlign.Center)
        Spacer(Modifier.height(16.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(onClick = onManualInput, modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                colors = ButtonDefaults.outlinedButtonColors(contentColor = Color.White)) { Text("手动输入") }
            Button(onClick = onRetry, modifier = Modifier.weight(1f).heightIn(min = 48.dp)) { Text("重试") }
        }
    }
}

/**
 * Visual overlay only; CameraX continues to analyze the entire image.
 * Regression: NativeScannerFullscreenFrameTest.allFourCornersRemainAtTheScreenEdges,
 * scanningLineTraversesTheFullPreviewHeightAndWidth and originalBlueCornersLeaveOtherCameraPixelsUnmasked.
 */
@Composable
internal fun ScannerFrameOverlay(scanLineOffset: Float) {
    Canvas(modifier = Modifier.fillMaxSize()) {
        val scanBoxWidth = size.width
        val scanBoxHeight = size.height
        val scanBoxLeft = 0f
        val scanBoxTop = 0f

        val cornerLength = 48f
        val strokeWidth = 5f
        val cornerColor = Color(0xFF4361EE)
        val inset = 24f

        // Corner markers stay near the screen edges to delimit the fullscreen frame
        val left = scanBoxLeft + inset
        val top = scanBoxTop + inset
        val right = scanBoxLeft + scanBoxWidth - inset
        val bottom = scanBoxTop + scanBoxHeight - inset

        drawLine(cornerColor, Offset(left, top + cornerLength), Offset(left, top), strokeWidth)
        drawLine(cornerColor, Offset(left, top), Offset(left + cornerLength, top), strokeWidth)

        drawLine(cornerColor, Offset(right - cornerLength, top), Offset(right, top), strokeWidth)
        drawLine(cornerColor, Offset(right, top), Offset(right, top + cornerLength), strokeWidth)

        drawLine(cornerColor, Offset(left, bottom - cornerLength), Offset(left, bottom), strokeWidth)
        drawLine(cornerColor, Offset(left, bottom), Offset(left + cornerLength, bottom), strokeWidth)

        drawLine(cornerColor, Offset(right - cornerLength, bottom), Offset(right, bottom), strokeWidth)
        drawLine(cornerColor, Offset(right, bottom), Offset(right, bottom - cornerLength), strokeWidth)

        val lineY = top + (bottom - top - 4f) * scanLineOffset
        drawLine(
            color = Color(0xFF4361EE).copy(alpha = 0.8f),
            start = Offset(left + 8f, lineY),
            end = Offset(right - 8f, lineY),
            strokeWidth = 2f
        )
    }
}
