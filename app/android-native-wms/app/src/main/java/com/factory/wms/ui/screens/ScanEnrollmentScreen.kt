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
    var selectedBrand by remember { mutableStateOf<EnrollmentOption?>(null) }
    val scanFocus = remember { FocusRequester() }
    var input by remember { mutableStateOf("") }
    var manualModel by remember { mutableStateOf("") }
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
    val scroll = rememberScrollState()
    val canWrite = options?.writable == true

    LaunchedEffect(continuous, busy, camera, result, dialog) {
        if (continuous && !busy && !camera && result == null && dialog.isEmpty()) scanFocus.requestFocus()
    }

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
        manualModel = ""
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
            message = data.message.orEmpty()
            form.name = data.name ?: label?.name.orEmpty()
            form.spec = data.model?.takeIf { it.isNotBlank() } ?: data.reference.orEmpty()
            form.category = options?.categories?.find { it.id == data.categoryId }
            form.predictedCode = data.predictedCode.orEmpty()
            form.unit = options?.units?.find { it.id == data.unitId }
            val bucket = when (data.state) {
                "duplicate" -> "重复"
                "existing" -> "已有"
                "unknown" -> "无法识别"
                else -> "待确认"
            }
            val brandLabel = data.brandName ?: data.brand ?: b.ifBlank { "未知品牌" }
            val keyLabel = data.orderCode?.takeIf { it.isNotBlank() } ?: data.reference ?: data.model ?: c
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
            "brand" to (info.brandCode ?: info.brandName ?: selectedBrand?.code.orEmpty()),
            "reference" to (info.orderCode?.takeIf { it.isNotBlank() } ?: info.reference.orEmpty()),
            "model" to (info.model?.takeIf { it.isNotBlank() } ?: form.spec),
            "warehouse" to warehouse?.code.orEmpty()
        )
        if (create) {
            if (form.name.isBlank() || form.unit == null || form.category == null || (info.state == "review" && !form.reviewed)) {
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
            message = if (opts.writable) "等待扫码 · 全品牌统一入口，无需先选品牌" else "只读查询模式"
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

    if (dialog.isNotEmpty()) AlertDialog(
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
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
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
        topBar = { WmsTopBar(title = "扫码建档", subtitle = "全品牌智能识别", onBack = onBack) },
        snackbarHost = { SnackbarHost(snackbar) }
    ) { padding ->
        Column(
            Modifier.fillMaxSize().padding(padding).imePadding().verticalScroll(scroll).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            EnrollmentChoice("查询仓库", options?.warehouses, warehouse, !busy) { warehouse = it; clear() }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("连续扫码建档", Modifier.weight(1f))
                Switch(continuous, { continuous = it }, enabled = !busy)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button({ camera = true }, Modifier.weight(1f), enabled = !busy) { Text("相机扫码") }
                OutlinedButton({ album.launch("image/*") }, Modifier.weight(1f), enabled = !busy) { Text("相册识码") }
            }
            if (canWrite) {
                FilledTonalButton({ dialog = "ocr" }, Modifier.fillMaxWidth(), enabled = !busy) {
                    Text("拍摄产品标签（AI 智能识别）")
                }
            }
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
                label = { Text("商品条码 / PDA / 扫码枪（无需先选品牌）") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { lookup(codeText = input) })
            )
            EnrollmentChoice("手工选品牌（扫码时无需选择）", options?.brands, selectedBrand, !busy) { selectedBrand = it }
            OutlinedTextField(
                value = manualModel,
                onValueChange = { manualModel = it },
                modifier = Modifier.fillMaxWidth(),
                enabled = !busy,
                label = { Text("手工输入原厂订货号或完整型号") },
                singleLine = true
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton({ lookup(codeText = input) }, Modifier.weight(1f), enabled = !busy) { Text("条码查询") }
                OutlinedButton(
                    {
                        val text = manualModel.ifBlank { input }
                        lookup(
                            refText = if (selectedBrand?.code == "schneider" || selectedBrand == null) text else "",
                            brandText = selectedBrand?.code.orEmpty(),
                            modelText = if (selectedBrand?.code != "schneider" && selectedBrand != null) text else ""
                        )
                    },
                    Modifier.weight(1f),
                    enabled = !busy
                ) { Text("型号/订货号查重") }
            }

            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            Text(message, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.titleMedium)

            result?.let { info ->
                val create = info.state in listOf("new", "review")
                val stateBanner = when (info.state) {
                    "new" -> "发现新物料"
                    "existing" -> "该物料已建档"
                    "duplicate" -> "发现重复物料 · 请勿重复建档"
                    "inactive" -> "该物料已停用 · 请勿重复建档"
                    "incomplete" -> "产品资料需要确认 · 暂不能建档"
                    "review" -> "发现相似档案或歧义品牌 · 请核对"
                    else -> "未查询到可靠产品资料"
                }
                Text(stateBanner, style = MaterialTheme.typography.titleSmall)
                Text(
                    listOfNotNull(
                        info.brandName ?: info.brand,
                        info.gcCode?.takeIf { it.isNotBlank() }?.let { "G/C:$it" },
                        info.serialNumber?.takeIf { it.isNotBlank() }?.let { "已剥离S/N:$it" },
                        info.productionDate?.takeIf { it.isNotBlank() }?.let { "日期:$it" },
                        info.orderCode?.takeIf { it.isNotBlank() } ?: info.reference,
                        info.materialNumber?.takeIf { it.isNotBlank() }?.let { "厂家料号:$it" },
                        info.model?.takeIf { it.isNotBlank() && it != info.reference },
                        info.barcodeTrustGrade?.takeIf { it.isNotBlank() }?.let { "条码可信度:${it}级" },
                        info.packaging,
                        if (info.bound) "已绑定" else null
                    ).filter { it.isNotBlank() }.joinToString(" · ")
                )

                if (info.state == "incomplete") {
                    info.series?.takeIf { it.isNotBlank() }?.let { Text("系列：$it") }
                    info.missingLabels?.takeIf { it.isNotEmpty() }?.let {
                        Text("待识别关键参数：" + it.joinToString("、"), color = MaterialTheme.colorScheme.error)
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton({ camera = true }, Modifier.weight(1f), enabled = !busy) { Text("重新扫码") }
                        if (canWrite) OutlinedButton({ dialog = "ocr" }, Modifier.weight(1f), enabled = !busy) { Text("拍摄产品标签") }
                    }
                    if (canWrite) OutlinedButton({ save(false, pendingOnly = true) }, Modifier.fillMaxWidth(), enabled = !busy) {
                        Text("提交电脑端待确认队列")
                    }
                }

                if (info.state == "unknown") {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (canWrite) Button({ dialog = "ocr" }, Modifier.weight(1f), enabled = !busy) { Text("拍摄产品标签") }
                        OutlinedButton({ camera = true }, Modifier.weight(1f), enabled = !busy) { Text("重新扫码") }
                    }
                }

                info.items.orEmpty().forEach { row ->
                    Card(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(12.dp)) {
                            Text(row.code + "　" + row.name, style = MaterialTheme.typography.titleMedium)
                            Text(row.brand.orEmpty() + " · " + row.spec.orEmpty())
                            Text(if (row.active) "本仓库存 " + row.stock + " " + row.unit.orEmpty() else "已停用")
                            TextButton({ onDetail(row.id) }, enabled = !busy) { Text("查看物料") }
                        }
                    }
                }

                if (canWrite && create) {
                    val codePreview = if (form.predictedCode.isNotBlank()) "预计编码 ${form.predictedCode}（保存时服务端重算）" else "保存时自动生成内部编码"
                    val candNote = if (info.candidateOnly) " · 候选条码暂不自动绑定" else ""
                    Text("${info.brandName ?: "标准品牌"} · $codePreview · 初始库存为零$candNote")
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
                    EnrollmentChoice("供应商", options?.suppliers, form.supplier, !busy) { form.supplier = it }
                    OutlinedTextField(form.location, { form.location = it }, Modifier.fillMaxWidth(), enabled = !busy, label = { Text("存放库位") })
                    OutlinedTextField(form.remark, { form.remark = it }, Modifier.fillMaxWidth(), enabled = !busy, label = { Text("备注") })
                    TextButton({ pictureMode = true; takePicture() }, enabled = !busy) {
                        Text(if (form.photo == null) "拍摄产品图片" else "图片已选择 · 重拍")
                    }
                    if (info.state == "review") Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(form.reviewed, { form.reviewed = it }, enabled = !busy)
                        Text("已核对相似档案或品牌归属，确认继续建档")
                    }
                }
                if (canWrite && (create || (info.state == "existing" && !info.code.isNullOrBlank()))) {
                    if (!info.code.isNullOrBlank() && !info.bound) {
                        OutlinedTextField(
                            form.quantity, { form.quantity = it }, Modifier.fillMaxWidth(),
                            enabled = !busy, label = { Text("包装数量（核实后填写）") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number)
                        )
                    }
                    Button({ if (info.bound) dialog = "unbind" else save(false) }, Modifier.fillMaxWidth(), enabled = !busy) {
                        Text(if (create) "确认保存" else if (info.bound) "解除此条码绑定" else "绑定原厂条码")
                    }
                    if (create) {
                        OutlinedButton({ save(true) }, Modifier.fillMaxWidth(), enabled = !busy) { Text("保存并继续扫码") }
                    }
                }
                TextButton({ clear(); message = "等待扫码"; camera = continuous && fromCamera }, enabled = !busy) {
                    Text("取消 / 继续扫码")
                }
            }

            HorizontalDivider()
            Text("本次扫描 " + records.size, style = MaterialTheme.typography.titleMedium)
            Text(
                listOf("新增", "已有", "重复", "待确认", "无法识别").joinToString("　") { label ->
                    label + " " + records.count { it.third == label }
                }
            )
            for (row in records.asReversed().take(20)) {
                Text("${row.first} · ${row.second} · ${row.third}")
            }
        }
    }
}
