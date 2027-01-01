package com.factory.wms.ui.screens

import android.media.AudioManager
import android.media.ToneGenerator
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.CameraAlt
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material.icons.outlined.Keyboard
import androidx.compose.material.icons.outlined.PhotoLibrary
import androidx.compose.material.icons.outlined.QrCodeScanner
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.api.WmsGson
import com.factory.wms.data.model.*
import com.factory.wms.ui.components.ScannerDialog
import com.factory.wms.ui.components.WmsExpandableSection
import com.factory.wms.ui.components.WmsTopBar
import com.factory.wms.ui.components.rememberCameraLauncherWithPermission
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.common.InputImage
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import retrofit2.Response
import java.util.UUID

private fun <T> Response<ApiEnvelope<T>>.enrollmentData(): T {
    val envelope = body()
    if (isSuccessful && envelope?.isOk() == true) return requireNotNull(envelope.data)
    val fault = runCatching { WmsGson.instance.fromJson(errorBody()?.string(), ApiEnvelope::class.java) }.getOrNull()
    error(fault?.displayMessage() ?: envelope?.displayMessage() ?: "操作失败，请重新查询")
}

@Composable
private fun EnrollmentChoice(
    label: String,
    items: List<EnrollmentOption>?,
    selected: EnrollmentOption?,
    enabled: Boolean,
    choose: (EnrollmentOption?) -> Unit
) {
    var open by remember { mutableStateOf(false) }
    var filter by remember { mutableStateOf("") }
    OutlinedButton(onClick = { filter = ""; open = true }, enabled = enabled, modifier = Modifier.fillMaxWidth()) {
        Text(label + "　" + (selected?.name ?: "请选择"))
    }
    if (open) AlertDialog(
        onDismissRequest = { open = false },
        title = { Text(label) },
        text = {
            Column {
                OutlinedTextField(filter, { filter = it }, singleLine = true, label = { Text("搜索") })
                androidx.compose.foundation.lazy.LazyColumn(Modifier.heightIn(max = 320.dp)) {
                    item { TextButton(onClick = { choose(null); open = false }) { Text("清空 / 自动识别") } }
                    val matches = items.orEmpty().filter {
                        it.name.contains(filter, ignoreCase = true) ||
                            it.code.orEmpty().contains(filter, ignoreCase = true)
                    }
                    items(matches.size) { index ->
                        TextButton(onClick = { choose(matches[index]); open = false }) { Text(matches[index].name) }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = { open = false }) { Text("取消") } }
    )
}

private class EnrollmentForm {
    var name by mutableStateOf("")
    var spec by mutableStateOf("")
    var category by mutableStateOf<EnrollmentOption?>(null)
    var predictedCode by mutableStateOf("")
    var unit by mutableStateOf<EnrollmentOption?>(null)
    var supplier by mutableStateOf<EnrollmentOption?>(null)
    var location by mutableStateOf("")
    var remark by mutableStateOf("")
    var quantity by mutableStateOf("")
    var reviewed by mutableStateOf(false)
    var photo by mutableStateOf<Uri?>(null)
    var previous: Map<String, Any>? = null
    var key = ""
}

@Composable
fun ScanEnrollmentScreen(onBack: () -> Unit, onDetail: (Int) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val owner = remember { RetrofitClient.sessionSnapshot() }
    val api = remember { RetrofitClient.apiServiceFor(owner) }
    val snackbar = remember { SnackbarHostState() }
    val haptics = LocalHapticFeedback.current
    val tone = remember { runCatching { ToneGenerator(AudioManager.STREAM_NOTIFICATION, 45) }.getOrNull() }
    DisposableEffect(Unit) { onDispose { tone?.release() } }

    var options by remember { mutableStateOf<EnrollmentOptions?>(null) }
    var warehouse by remember { mutableStateOf<EnrollmentOption?>(null) }
    var useReader by remember { mutableStateOf(false) }
    val scanFocus = remember { FocusRequester() }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var continuous by remember { mutableStateOf(false) }
    var camera by remember { mutableStateOf(false) }
    var fromCamera by remember { mutableStateOf(false) }
    var lastScanCode by remember { mutableStateOf("") }
    var lastScanTime by remember { mutableStateOf(0L) }
    var message by remember { mutableStateOf("正在加载仓库与品牌规则…") }
    var result by remember { mutableStateOf<EnrollmentResult?>(null) }
    var form by remember { mutableStateOf(EnrollmentForm()) }
    var dialog by remember { mutableStateOf("") }
    var ocr by remember { mutableStateOf<EnrollmentResult?>(null) }
    var ocrBrandEdit by remember { mutableStateOf("") }
    var ocrOrderEdit by remember { mutableStateOf("") }
    var ocrModelEdit by remember { mutableStateOf("") }
    var ocrNameEdit by remember { mutableStateOf("") }
    var pictureMode by remember { mutableStateOf(false) }
    val records = remember { mutableStateListOf<Triple<String, String, String>>() }
    var showHistory by remember { mutableStateOf(false) }
    val scroll = rememberScrollState()
    val canWrite = options?.writable == true

    LaunchedEffect(useReader, busy, camera, result, dialog, showHistory) {
        if (useReader && !busy && !camera && result == null && dialog.isEmpty() && !showHistory) {
            scanFocus.requestFocus()
        }
    }

    LaunchedEffect(result, dialog) { if (result != null) scroll.scrollTo(0) }

    fun checkOwner() = check(owner.generation == RetrofitClient.sessionSnapshot().generation) { "账号已切换，请重新进入" }

    fun runAction(block: suspend () -> Unit) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                checkOwner()
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                message = if (e is IllegalStateException) e.message ?: "操作失败" else "操作失败，请检查网络后重试"
            } finally {
                busy = false
            }
        }
    }

    fun feedback(bucket: String) {
        haptics.performHapticFeedback(
            if (bucket == "重复" || bucket == "无法识别") HapticFeedbackType.LongPress else HapticFeedbackType.TextHandleMove
        )
        tone?.startTone(
            when (bucket) {
                "新增" -> ToneGenerator.TONE_PROP_ACK
                "已有" -> ToneGenerator.TONE_PROP_BEEP
                "重复", "无法识别" -> ToneGenerator.TONE_PROP_NACK
                else -> ToneGenerator.TONE_PROP_BEEP2
            },
            150
        )
    }

    fun clear() {
        result = null
        input = ""
        message = if (canWrite) "" else "只读查询"
        form = EnrollmentForm()
        ocr = null
        scope.launch { scroll.scrollTo(0) }
    }

    fun lookup(
        codeText: String = "",
        refText: String = "",
        brandText: String = "",
        modelText: String = "",
        scanned: Boolean = false,
        label: EnrollmentResult? = null
    ) {
        val wh = warehouse?.code
        val c = codeText.trim()
        val r = refText.trim()
        val m = modelText.trim()
        val b = brandText.trim()
        if (wh.isNullOrBlank() || (c.isBlank() && r.isBlank() && m.isBlank())) {
            message = "请选择仓库并扫描条码，或输入原厂订货号 / 完整产品型号"
            return
        }
        runAction {
            result = null
            form = EnrollmentForm()
            fromCamera = scanned
            if (c.isNotBlank()) input = c
            message = "正在自动识别并查重…"
            val data = api.enrollmentLookup(wh, c, r, b, m).enrollmentData()
            checkOwner()
            ocr = label
            result = data
            message = ""
            form.name = data.name ?: label?.name.orEmpty()
            form.spec = data.model?.takeIf { it.isNotBlank() } ?: data.reference.orEmpty()
            form.category = options?.categories?.find { it.id == data.categoryId }
            form.predictedCode = data.predictedCode.orEmpty()
            form.unit = options?.units?.find { it.id == data.unitId }
            val bucket = when (data.state) {
                "duplicate" -> "重复"
                "existing" -> if (data.candidateOnly) "待确认" else "已有"
                "unknown" -> "无法识别"
                else -> "待确认"
            }
            val brandLabel = data.brandName ?: data.brand ?: b.ifBlank { "未知品牌" }
            val keyLabel = listOfNotNull(data.orderCode, data.reference, data.model, data.gcCode, c)
                .firstOrNull { it.isNotBlank() }.orEmpty()
            records.add(Triple(brandLabel, keyLabel, bucket))
            feedback(bucket)
        }
    }

    fun save(again: Boolean, pendingOnly: Boolean = false) {
        val info = result ?: return
        if (!canWrite || busy) return
        val create = info.state in listOf("new", "review")
        val action = when {
            pendingOnly -> "report_pending"
            create -> "create"
            info.bound -> "unbind"
            else -> "bind"
        }
        val payload = mutableMapOf<String, Any>(
            "action" to action,
            "code" to info.code.orEmpty(),
            "brand" to (info.brandCode ?: info.brandName.orEmpty()),
            "reference" to (info.orderCode?.takeIf { it.isNotBlank() } ?: info.reference.orEmpty()),
            "model" to (info.model?.takeIf { it.isNotBlank() } ?: form.spec),
            "warehouse" to warehouse?.code.orEmpty()
        )
        if (create) {
            if (form.name.isBlank() || form.unit == null || form.category == null || ((info.state == "review" || info.candidateOnly) && !form.reviewed)) {
                message = "请填写名称、分类和单位，并勾选核对确认"
                return
            }
            payload.putAll(
                mapOf(
                    "name" to form.name,
                    "spec" to form.spec,
                    "unit_id" to form.unit!!.id!!,
                    "category_id" to form.category!!.id!!,
                    "storage_location" to form.location,
                    "remark" to form.remark,
                    "reviewed" to form.reviewed,
                    "source" to if (ocr != null) "AI" else "人工"
                )
            )
            form.supplier?.id?.let { payload["supplier_id"] = it }
        } else if (!pendingOnly) {
            if (action == "bind" && info.candidateOnly) {
                if (!form.reviewed) return
                payload["reviewed"] = true
            }
            payload["material_id"] = info.items!!.single().id
        } else {
            payload["remark"] = info.message.orEmpty()
        }
        if (form.quantity.isNotBlank() && !pendingOnly) {
            val qty = form.quantity.toIntOrNull()
            if (qty == null || qty !in 1..1000000) {
                message = "请核对包装数量"
                return
            }
            payload["quantity"] = qty
        }
        if (form.previous != payload) {
            form.previous = payload.toMap()
            form.key = UUID.randomUUID().toString()
        }
        payload["request_id"] = form.key
        runAction {
            val saved = api.saveEnrollment(payload).enrollmentData()
            checkOwner()
            val photo = form.photo
            var warning = ""
            if (create && photo != null && saved.id != null) {
                try {
                    val part = uriToMultipart(photo, context, "image")
                    checkOwner()
                    api.uploadMaterialArchiveImage(saved.id, part).enrollmentData()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    warning = "，图片上传失败，请到档案补图"
                }
            }
            checkOwner()
            if (create && records.isNotEmpty()) {
                val last = records.last()
                records[records.lastIndex] = Triple(last.first, saved.code.orEmpty().ifBlank { last.second }, "新增")
                feedback("新增")
            }
            clear()
            message = saved.message.orEmpty() + " " + saved.code.orEmpty() + warning
            if ((again || continuous) && fromCamera && warning.isEmpty()) camera = true
        }
    }

    val takePicture = rememberCameraLauncherWithPermission(snackbar) { uri ->
        if (pictureMode) {
            form.photo = uri
        } else {
            runAction {
                val label = api.readEnrollmentLabel(uriToMultipart(uri, context, "image")).enrollmentData()
                checkOwner()
                ocr = label
                ocrBrandEdit = label.brand ?: label.brandName.orEmpty()
                ocrOrderEdit = label.orderCode ?: label.reference.orEmpty()
                ocrModelEdit = label.model.orEmpty()
                ocrNameEdit = label.name.orEmpty()
                dialog = "verify"
            }
        }
    }

    val album = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) runAction {
            clear()
            useReader = false
            val image = withContext(Dispatchers.IO) { InputImage.fromFilePath(context, uri) }
            val scanner = BarcodeScanning.getClient()
            try {
                val text = kotlinx.coroutines.suspendCancellableCoroutine<String?> { continuation ->
                    scanner.process(image).addOnCompleteListener { task ->
                        val rawValues = if (task.isSuccessful) task.result.mapNotNull { it.rawValue }.distinct() else emptyList()
                        val best = rawValues.singleOrNull { it.matches(Regex("[0-9]{8}|[0-9]{12,14}")) } ?: rawValues.firstOrNull()
                        continuation.resumeWith(Result.success(best))
                    }
                }
                checkOwner()
                if (text == null) message = "未识别到清晰商品条码，请拍摄产品标签或手工输入"
                else scope.launch { kotlinx.coroutines.yield(); lookup(codeText = text) }
            } finally {
                scanner.close()
            }
        }
    }

    LaunchedEffect(Unit) {
        runAction {
            val opts = api.enrollmentOptions().enrollmentData()
            checkOwner()
            options = opts
            warehouse = opts.warehouses?.firstOrNull()
            message = if (opts.writable) "" else "只读查询"
        }
    }

    if (camera) ScannerDialog(
        onDismiss = { camera = false },
        onBarcodeScanned = { scannedCode ->
            val now = System.currentTimeMillis()
            if (scannedCode == lastScanCode && now - lastScanTime < 2500L) return@ScannerDialog
            lastScanCode = scannedCode
            lastScanTime = now
            camera = false
            lookup(codeText = scannedCode, scanned = true)
        },
        continuous = false
    )

    if (showHistory) {
        ScanHistory(records) { showHistory = false }
        return
    }
    fun goBack() {
        when {
            busy -> return
            dialog.isNotEmpty() -> dialog = ""
            result != null -> clear()
            else -> onBack()
        }
    }
    androidx.activity.compose.BackHandler(result != null || busy) { goBack() }
    if (dialog.isNotEmpty() && dialog != "bind") AlertDialog(
        onDismissRequest = { dialog = "" },
        title = {
            Text(
                when (dialog) {
                    "verify" -> "人工核对标签识别结果"
                    "unbind" -> "解绑原厂条码"
                    else -> "AI 拍摄产品标签"
                }
            )
        },
        text = {
            if (dialog == "verify") {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    val warns = buildList {
                        ocr?.lowConfidenceFields?.takeIf { it.isNotEmpty() }?.let { add("低可信度字段：" + it.joinToString("、")) }
                        ocr?.confusableWarnings?.forEach { add(it) }
                    }
                    if (warns.isNotEmpty()) Text(warns.joinToString("\n"), color = MaterialTheme.colorScheme.error)
                    OutlinedTextField(ocrBrandEdit, { ocrBrandEdit = it }, label = { Text("品牌") }, singleLine = true)
                    OutlinedTextField(ocrOrderEdit, { ocrOrderEdit = it }, label = { Text("原厂订货号") }, singleLine = true)
                    OutlinedTextField(ocrModelEdit, { ocrModelEdit = it }, label = { Text("完整产品型号") }, singleLine = true)
                    OutlinedTextField(ocrNameEdit, { ocrNameEdit = it }, label = { Text("产品名称") }, singleLine = true)
                }
            } else {
                Text(
                    if (dialog == "unbind") "只解除该条码的绑定，保留原有物料档案和库存？"
                    else "仅将产品原厂外包装标签照片交给系统识图服务，请确认图片不含内部价格或经营资料。"
                )
            }
        },
        confirmButton = {
            TextButton(onClick = {
                val choice = dialog
                dialog = ""
                when (choice) {
                    "verify" -> lookup(
                        codeText = input,
                        refText = ocrOrderEdit,
                        brandText = ocrBrandEdit,
                        modelText = ocrModelEdit,
                        label = ocr?.copy(name = ocrNameEdit)
                    )
                    "unbind" -> save(false)
                    else -> {
                        pictureMode = false
                        takePicture()
                    }
                }
            }) { Text("确认") }
        },
        dismissButton = { TextButton(onClick = { dialog = "" }) { Text("取消") } }
    )

    Scaffold(
        topBar = {
            WmsTopBar(title = if (dialog == "bind") "绑定原厂条码" else "扫码建档", onBack = { goBack() }) {
                if (records.isNotEmpty() && dialog.isEmpty()) {
                    TextButton({ showHistory = true }, enabled = !busy) {
                        Icon(Icons.Outlined.History, contentDescription = null)
                        Spacer(Modifier.width(4.dp))
                        Text("记录 ${records.size}")
                    }
                }
            }
        },
        snackbarHost = { SnackbarHost(snackbar) }
    ) { padding ->
        Column(
            Modifier.fillMaxSize().padding(padding).imePadding().verticalScroll(scroll).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            if (message.isNotBlank()) Text(message, color = MaterialTheme.colorScheme.primary)

            if (result == null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Box(Modifier.weight(1f)) {
                        EnrollmentChoice("仓库", options?.warehouses, warehouse, !busy) { warehouse = it; clear() }
                    }
                    Text("连扫", style = MaterialTheme.typography.bodyMedium)
                    Switch(continuous, { continuous = it }, enabled = !busy)
                }
                Button(
                    onClick = { clear(); useReader = false; camera = true },
                    enabled = !busy,
                    shape = MaterialTheme.shapes.large,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 156.dp)
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Icon(Icons.Outlined.QrCodeScanner, contentDescription = null, modifier = Modifier.size(56.dp))
                        Text("相机扫码", style = MaterialTheme.typography.titleLarge)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    OutlinedButton({ album.launch("image/*") }, Modifier.weight(1f), enabled = !busy,
                        contentPadding = PaddingValues(8.dp), shape = MaterialTheme.shapes.medium) {
                        Icon(Icons.Outlined.PhotoLibrary, null, Modifier.size(20.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("相册识码")
                    }
                    if (canWrite) {
                        OutlinedButton({ clear(); useReader = false; dialog = "ocr" }, Modifier.weight(1f), enabled = !busy,
                            contentPadding = PaddingValues(8.dp), shape = MaterialTheme.shapes.medium) {
                            Icon(Icons.Outlined.CameraAlt, null, Modifier.size(20.dp))
                            Spacer(Modifier.width(6.dp))
                            Text("拍摄标签")
                        }
                    }
                }
                TextButton({ useReader = !useReader }, Modifier.align(Alignment.CenterHorizontally), enabled = !busy) {
                    Icon(Icons.Outlined.Keyboard, null)
                    Spacer(Modifier.width(6.dp))
                    Text(if (useReader) "收起扫码枪" else "使用扫码枪")
                }
                if (useReader) {
                    OutlinedTextField(
                        value = input,
                        onValueChange = {
                            result = null
                            input = it.trimEnd('\r', '\n')
                            if (it.endsWith('\n') || it.endsWith('\r')) lookup(codeText = input)
                        },
                        modifier = Modifier.fillMaxWidth().focusRequester(scanFocus).onPreviewKeyEvent { event ->
                            if (event.key == Key.Enter || event.key == Key.NumPadEnter) {
                                if (event.type == KeyEventType.KeyDown && !busy) lookup(codeText = input)
                                true
                            } else false
                        },
                        enabled = !busy,
                        label = { Text("扫码枪 / PDA") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                        keyboardActions = KeyboardActions(onSearch = { lookup(codeText = input) })
                    )
                }
            }

            result?.let { info ->
                if (dialog == "bind") {
                    val item = info.items.orEmpty().single()
                    Text(item.code + "  " + item.name, style = MaterialTheme.typography.titleMedium)
                    Text(info.gcCode?.let { "G/C: " + it } ?: info.code.orEmpty())
                    PackagingQuantity(form, !busy)
                    if (info.candidateOnly) {
                        Text("此条码尚未验证，请核对实物标签与档案。", color = MaterialTheme.colorScheme.error)
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(form.reviewed, { form.reviewed = it })
                            Text("已核对，确认是同一物料")
                        }
                    }
                    Button(
                        onClick = { dialog = ""; save(false) },
                        modifier = Modifier.fillMaxWidth(),
                        enabled = !busy && (!info.candidateOnly || form.reviewed)
                    ) { Text("确认绑定") }
                    TextButton({ dialog = "" }, Modifier.align(Alignment.CenterHorizontally)) { Text("取消") }
                    return@let
                }
                val create = info.state in listOf("new", "review")
                val candidate = info.state == "existing" && info.candidateOnly
                val needsReview = info.state == "review" || (create && info.candidateOnly)
                val stateBanner = when (info.state) {
                    "new" -> "发现新物料"
                    "existing" -> if (candidate) "疑似已有物料 · 待核对" else "该物料已建档"
                    "duplicate" -> "发现重复物料，请勿重复建档"
                    "inactive" -> "该物料已停用，请勿重复建档"
                    "incomplete" -> "资料不完整，暂不能建档"
                    "review" -> "请核对后再建档"
                    else -> "暂未识别"
                }
                val normal = !candidate && info.state in listOf("existing", "new")
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    val accent = if (normal) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error
                    Icon(if (normal) Icons.Outlined.CheckCircle else Icons.Outlined.Info, null, tint = accent)
                    Text(stateBanner, style = MaterialTheme.typography.titleMedium, color = accent)
                }
                if (candidate) {
                    Text("请核对实物与原档型号，确认后再绑定。", style = MaterialTheme.typography.bodyMedium)
                } else if (info.state !in listOf("existing", "new", "duplicate", "inactive", "incomplete")) {
                    info.message?.takeIf { it.isNotBlank() }?.let { Text(it) }
                }
                if (info.state == "incomplete") {
                    info.series?.takeIf { it.isNotBlank() }?.let { Text("系列：$it") }
                    info.missingLabels?.takeIf { it.isNotEmpty() }?.let {
                        Text("待识别关键参数：" + it.joinToString("、"), color = MaterialTheme.colorScheme.error)
                    } ?: info.message?.let { Text(it) }
                }
                info.items.orEmpty().forEach { row ->
                    Card(
                        Modifier.fillMaxWidth(),
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)
                    ) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(row.code, style = MaterialTheme.typography.headlineSmall, color = MaterialTheme.colorScheme.primary)
                            Text(row.name, style = MaterialTheme.typography.titleMedium)
                            listOfNotNull(row.brand, row.spec?.takeUnless { it == row.name })
                                .filter { it.isNotBlank() }.joinToString(" · ").takeIf { it.isNotEmpty() }?.let { Text(it) }
                            HorizontalDivider()
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                val stock = row.stock?.let { java.math.BigDecimal.valueOf(it).stripTrailingZeros().toPlainString() }
                                Text(
                                    if (!row.active) "已停用"
                                    else (warehouse?.name ?: "本仓") + " · " + (stock?.let { "库存 " + it + " " + row.unit.orEmpty() } ?: "库存未知"),
                                    Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium
                                )
                                TextButton({ onDetail(row.id) }, enabled = !busy) { Text("查看物料") }
                            }
                        }
                    }
                }
                if (create && !canWrite) {
                    Text(listOfNotNull(info.brandName, info.name, info.model ?: info.reference)
                        .filter(String::isNotBlank).distinct().joinToString(" · "))
                    Text("当前账号仅可查询")
                }
                if (canWrite && create) {
                    val codePreview = if (form.predictedCode.isNotBlank()) "预计编码 ${form.predictedCode}" else "保存时自动生成内部编码"
                    val candNote = if (info.candidateOnly) "\n候选条码暂不自动绑定" else ""
                    Text("${info.brandName ?: "标准品牌"} · $codePreview$candNote")
                    OutlinedTextField(form.name, { form.name = it }, Modifier.fillMaxWidth(), enabled = !busy, label = { Text("物料名称 *") })
                    OutlinedTextField(form.spec, { form.spec = it }, Modifier.fillMaxWidth(), enabled = !busy, label = { Text("规格型号") })
                    EnrollmentChoice("物料分类 *", options?.categories, form.category, !busy) { chosen ->
                        form.category = chosen
                        form.predictedCode = ""
                        chosen?.id?.let { cid ->
                            scope.launch {
                                runCatching { api.enrollmentNextCode(cid).enrollmentData().predictedCode.orEmpty() }
                                    .onSuccess { if (form.category?.id == cid) form.predictedCode = it }
                            }
                        }
                    }
                    EnrollmentChoice("计量单位 *", options?.units, form.unit, !busy) { form.unit = it }
                    WmsExpandableSection("更多选填信息", "") {
                        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            EnrollmentChoice("供应商", options?.suppliers, form.supplier, !busy) { form.supplier = it }
                            OutlinedTextField(form.location, { form.location = it }, Modifier.fillMaxWidth(), enabled = !busy, label = { Text("存放库位") })
                            OutlinedTextField(form.remark, { form.remark = it }, Modifier.fillMaxWidth(), enabled = !busy, label = { Text("备注") })
                            if (!info.code.isNullOrBlank() && !info.bound) PackagingQuantity(form, !busy)
                            TextButton({ pictureMode = true; takePicture() }, enabled = !busy) {
                                Text(if (form.photo == null) "拍摄产品图片" else "图片已选择 · 重拍")
                            }
                        }
                    }
                    if (needsReview) Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(form.reviewed, { form.reviewed = it }, enabled = !busy)
                        Text("已核对型号和品牌，确认需要新建")
                    }
                    val ready = !busy && (!needsReview || form.reviewed)
                    Button({ save(false) }, Modifier.fillMaxWidth(), enabled = ready) { Text("确认保存") }
                    OutlinedButton({ save(true) }, Modifier.fillMaxWidth(), enabled = ready) { Text("保存并继续扫码") }
                } else {
                    val retry = info.state == "unknown" || info.state == "incomplete"
                    Button(
                        onClick = { clear(); camera = fromCamera || !useReader },
                        modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp), enabled = !busy
                    ) {
                        Icon(Icons.Outlined.QrCodeScanner, null)
                        Spacer(Modifier.width(8.dp))
                        Text(if (retry) "重新扫码" else "继续扫码")
                    }
                    if (retry && canWrite) {
                        OutlinedButton({ dialog = "ocr" }, Modifier.fillMaxWidth(), enabled = !busy) { Text("拍摄产品标签") }
                        if (info.state == "incomplete") TextButton({ save(false, pendingOnly = true) }, enabled = !busy) {
                            Text("提交电脑端待确认队列")
                        }
                    }
                    if (canWrite && info.state == "existing" && !info.code.isNullOrBlank() &&
                        info.items?.singleOrNull()?.active == true
                    ) {
                        TextButton({
                            form.reviewed = false
                            dialog = if (info.bound) "unbind" else "bind"
                        }, enabled = !busy, modifier = Modifier.align(Alignment.CenterHorizontally)) {
                            Text(if (info.bound) "解除此条码绑定" else "绑定原厂条码")
                        }
                    }
                }
                RecognitionDetails(info)
                if (create && canWrite) {
                    TextButton({ clear() }, enabled = !busy, modifier = Modifier.align(Alignment.CenterHorizontally)) {
                        Text("取消建档")
                    }
                }
            }
        }
    }
}

@Composable
private fun PackagingQuantity(form: EnrollmentForm, enabled: Boolean) {
    OutlinedTextField(
        form.quantity, { form.quantity = it }, Modifier.fillMaxWidth(),
        enabled = enabled, label = { Text("包装数量（选填）") },
        singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number)
    )
}

@Composable
private fun RecognitionDetails(info: EnrollmentResult) {
    val details = listOfNotNull(
        info.brandName ?: info.brand,
        info.gcCode?.takeIf { it.isNotBlank() }?.let { "G/C:$it" },
        info.serialNumber?.takeIf { it.isNotBlank() }?.let { "已剥离S/N:$it" },
        info.productionDate?.takeIf { it.isNotBlank() }?.let { "生产日期：$it" },
        info.orderCode?.takeIf { it.isNotBlank() } ?: info.reference,
        info.materialNumber?.takeIf { it.isNotBlank() }?.let { "厂家料号：$it" },
        info.model,
        info.barcodeTrustGrade?.takeIf { it.isNotBlank() }?.let { "条码可信度：${it}级" },
        info.packaging,
        if (info.bound) "已绑定" else null,
        info.message
    ).filter(String::isNotBlank).distinct()
    if (details.isNotEmpty()) WmsExpandableSection("识别详情", "") {
        Text(details.joinToString("\n"), Modifier.padding(horizontal = 16.dp), style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun ScanHistory(records: List<Triple<String, String, String>>, close: () -> Unit) {
    androidx.activity.compose.BackHandler { close() }
    Scaffold(topBar = { WmsTopBar(title = "本次扫描 ${records.size}", onBack = close) }) { padding ->
        androidx.compose.foundation.lazy.LazyColumn(
            Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            item {
                Text(listOf("新增", "已有", "重复", "待确认", "无法识别").joinToString("  ") { label ->
                    label + " " + records.count { it.third == label }
                })
            }
            items(records.size) { index ->
                val row = records[records.lastIndex - index]
                HorizontalDivider()
                Text("${row.first} · ${row.second} · ${row.third}", Modifier.padding(top = 8.dp))
            }
        }
    }
}
