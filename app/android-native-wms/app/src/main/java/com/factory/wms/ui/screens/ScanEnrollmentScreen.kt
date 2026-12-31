package com.factory.wms.ui.screens

import android.media.AudioManager
import android.media.ToneGenerator
import android.net.Uri
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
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
private fun EnrollmentChoice(label: String, items: List<EnrollmentOption>?, selected: EnrollmentOption?,
                             enabled: Boolean, choose: (EnrollmentOption?) -> Unit) {
    var open by remember { mutableStateOf(false) }
    var filter by remember { mutableStateOf("") }
    OutlinedButton(onClick = { filter = ""; open = true }, enabled = enabled, modifier = Modifier.fillMaxWidth()) {
        Text(label + "　" + (selected?.name ?: "请选择"))
    }
    if (open) AlertDialog(onDismissRequest = { open = false }, title = { Text(label) }, text = {
        Column {
            OutlinedTextField(filter, { filter = it }, singleLine = true, label = { Text("搜索") })
            androidx.compose.foundation.lazy.LazyColumn(Modifier.heightIn(max = 320.dp)) {
                item { TextButton(onClick = { choose(null); open = false }) { Text("清空") } }
                val matches = items.orEmpty().filter { it.name.contains(filter, ignoreCase = true) }
                items(matches.size) { index ->
                    TextButton(onClick = { choose(matches[index]); open = false }) { Text(matches[index].name) }
                }
            }
        }
    }, confirmButton = { TextButton(onClick = { open = false }) { Text("取消") } })
}

private class EnrollmentForm {
    var name by mutableStateOf("")
    var spec by mutableStateOf("")
    var category by mutableStateOf<EnrollmentOption?>(null)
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
    val scanFocus = remember { FocusRequester() }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var continuous by remember { mutableStateOf(false) }
    var camera by remember { mutableStateOf(false) }
    var fromCamera by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("正在加载仓库…") }
    var result by remember { mutableStateOf<EnrollmentResult?>(null) }
    var form by remember { mutableStateOf(EnrollmentForm()) }
    var dialog by remember { mutableStateOf("") }
    var ocr by remember { mutableStateOf<EnrollmentResult?>(null) }
    var pictureMode by remember { mutableStateOf(false) }
    val records = remember { mutableStateListOf<Pair<String,String>>() }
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
            try { checkOwner(); block() }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) { message = if (e is IllegalStateException) e.message ?: "操作失败" else "操作失败，请检查网络后重试" }
            finally { busy = false }
        }
    }
    fun feedback(state: String) {
        haptics.performHapticFeedback(if (state=="重复") HapticFeedbackType.LongPress else HapticFeedbackType.TextHandleMove)
        tone?.startTone(when (state) {
            "新增" -> ToneGenerator.TONE_PROP_ACK
            "已有" -> ToneGenerator.TONE_PROP_BEEP
            "重复" -> ToneGenerator.TONE_PROP_NACK
            else -> ToneGenerator.TONE_PROP_BEEP2
        }, 150)
    }
    fun clear() {
        result = null; input = ""; form = EnrollmentForm(); ocr = null
        scope.launch { scroll.scrollTo(0) }
    }
    fun lookup(text: String, manual: Boolean = false, scanned: Boolean = false, label: EnrollmentResult? = null) {
        val wh = warehouse?.code
        if (wh.isNullOrBlank() || text.isBlank()) { message = "请选择仓库并输入条码或订货号"; return }
        runAction {
            clear(); fromCamera = scanned; input = text.trim(); message = "正在查重…"
            val data = api.enrollmentLookup(wh, if (manual) "" else input, if (manual) input else "").enrollmentData()
            checkOwner()
            ocr = label; result = data; message = data.message.orEmpty()
            form.name = data.name ?: label?.name.orEmpty()
            form.spec = data.model?.takeIf { it.isNotBlank() } ?: data.reference.orEmpty()
            form.category = options?.categories?.find { it.id == data.categoryId }
            form.unit = options?.units?.find { it.id == data.unitId }
            val state = when (data.state) { "duplicate" -> "重复"; "existing" -> "已有"; else -> "待确认" }
            records.add((data.reference ?: input) to state); feedback(state)
        }
    }
    fun save(again: Boolean) {
        val info = result ?: return
        if (!canWrite || busy) return
        val create = info.state in listOf("new","review")
        val action = if (create) "create" else if (info.bound) "unbind" else "bind"
        val payload = mutableMapOf<String,Any>("action" to action, "code" to info.code.orEmpty(),
            "reference" to info.reference.orEmpty(), "warehouse" to warehouse?.code.orEmpty())
        if (create) {
            if (form.name.isBlank() || form.unit == null || form.category == null || (info.state == "review" && !form.reviewed)) {
                message = "请填写名称、分类和单位，核对相似旧档"; return
            }
            payload.putAll(mapOf("name" to form.name, "spec" to form.spec, "unit_id" to form.unit!!.id!!,
                "category_id" to form.category!!.id!!, "storage_location" to form.location, "remark" to form.remark,
                "reviewed" to form.reviewed, "source" to if (ocr != null) "OCR" else "人工"))
            form.supplier?.id?.let { payload["supplier_id"] = it }
        } else payload["material_id"] = info.items!!.single().id
        if (form.quantity.isNotBlank()) {
            val qty = form.quantity.toIntOrNull()
            if (qty == null || qty !in 1..1000000) { message = "请核对包装数量"; return }
            payload["quantity"] = qty
        }
        if (form.previous != payload) { form.previous = payload.toMap(); form.key = UUID.randomUUID().toString() }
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
                } catch (e: CancellationException) { throw e }
                catch (_: Exception) { warning = "，图片上传失败，请到档案补图" }
            }
            checkOwner()
            if (create) {
                records[records.lastIndex] = info.reference.orEmpty() to "新增"
                feedback("新增")
            }
            clear(); message = saved.message.orEmpty()+" "+saved.code.orEmpty()+warning
            if ((again || continuous) && fromCamera && warning.isEmpty()) camera = true
        }
    }
    val takePicture = rememberCameraLauncherWithPermission(snackbar) { uri ->
        if (pictureMode) form.photo = uri else runAction {
            val label = api.readEnrollmentLabel(uriToMultipart(uri, context, "image")).enrollmentData()
            checkOwner(); ocr = label; dialog = "verify"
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
                        continuation.resumeWith(Result.success(if (task.isSuccessful)
                            task.result.mapNotNull { it.rawValue }.distinct().singleOrNull { it.matches(Regex("[0-9]{12,14}")) }
                                ?: task.result.singleOrNull()?.rawValue else null))
                    }
                }
                checkOwner()
                if (text == null) message = "请选用只包含一个商品码的照片"
                else scope.launch { kotlinx.coroutines.yield(); lookup(text) }
            } finally { scanner.close() }
        }
    }
    LaunchedEffect(Unit) {
        runAction {
            val opts = api.enrollmentOptions().enrollmentData()
            checkOwner(); options = opts; warehouse = opts.warehouses?.firstOrNull()
            message = if (opts.writable) "等待扫码 · 保存前再次查重" else "只读查询"
        }
    }

    if (camera) ScannerDialog(onDismiss = { camera = false },
        onBarcodeScanned = { camera = false; lookup(it, scanned = true) }, continuous = false)
    if (dialog.isNotEmpty()) AlertDialog(onDismissRequest = { dialog = "" },
        title = { Text(when(dialog) { "verify" -> "核对订货号"; "unbind" -> "解绑原厂条码"; else -> "识别原厂标签" }) },
        text = { Text(when(dialog) {
            "verify" -> "请与标签核对：" + ocr?.reference.orEmpty()
            "unbind" -> "只解除该条码的绑定，保留原有物料和库存？"
            else -> "仅将原厂标签照片交给系统配置的识图服务。请确保照片不含内部资料。"
        }) },
        confirmButton = { TextButton(onClick = {
            val choice = dialog; dialog = ""
            when(choice) {
                "verify" -> lookup(ocr?.reference.orEmpty(), manual = true, label = ocr)
                "unbind" -> save(false)
                else -> { clear(); pictureMode = false; takePicture() }
            }
        }) { Text("确认") } },
        dismissButton = { TextButton(onClick = { dialog = "" }) { Text("取消") } })
    Scaffold(topBar = { WmsTopBar(title = "扫码建档", subtitle = "施耐德电气", onBack = onBack) },
        snackbarHost = { SnackbarHost(snackbar) }) { padding ->
        Column(Modifier.fillMaxSize().padding(padding).imePadding().verticalScroll(scroll).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            EnrollmentChoice("查询仓库", options?.warehouses, warehouse, !busy) { warehouse = it; clear() }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("连续扫码", Modifier.weight(1f))
                Switch(continuous, { continuous = it }, enabled = !busy)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Button({ camera = true }, Modifier.weight(1f), enabled = !busy) { Text("相机扫码") }
                OutlinedButton({ album.launch("image/*") }, Modifier.weight(1f), enabled = !busy) { Text("相册识码") }
            }
            OutlinedTextField(input, {
                result = null; input = it.trimEnd('\r','\n')
                if (it.endsWith('\n') || it.endsWith('\r')) lookup(input)
            }, Modifier.fillMaxWidth().focusRequester(scanFocus).onPreviewKeyEvent { event ->
                if (event.key == Key.Enter || event.key == Key.NumPadEnter) {
                    if (event.type == KeyEventType.KeyDown && !busy) lookup(input)
                    true
                } else false
            }, enabled = !busy, label = { Text("商品条码或原厂订货号") },
                singleLine = true, keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { lookup(input) }))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton({ lookup(input) }, Modifier.weight(1f), enabled = !busy) { Text("条码查询") }
                OutlinedButton({ lookup(input, manual = true) }, Modifier.weight(1f), enabled = !busy) { Text("订货号查重") }
            }
            if (canWrite) TextButton({ dialog = "ocr" }, enabled = !busy) { Text("拍摄标签识别订货号") }
            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            Text(message, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.titleMedium)
            result?.let { info ->
                val create = info.state in listOf("new", "review")
                Text(listOfNotNull(info.reference,info.model,info.packaging,if (info.bound) "已绑定" else null)
                    .filter { it.isNotBlank() }.joinToString(" · "))
                info.items.orEmpty().forEach { row ->
                    Card(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(12.dp)) {
                            Text(row.code+"　"+row.name, style = MaterialTheme.typography.titleMedium)
                            Text(row.brand.orEmpty()+" · "+row.spec.orEmpty())
                            Text(if (row.active) "本仓库存 "+row.stock+" "+row.unit.orEmpty() else "已停用")
                            TextButton({ onDetail(row.id) }, enabled = !busy) { Text("查看物料") }
                        }
                    }
                }
                if (canWrite && create) {
                    Text("施耐德 · 按分类自动编号 · 初始库存为零")
                    OutlinedTextField(form.name,{form.name=it},Modifier.fillMaxWidth(),enabled=!busy,label={Text("物料名称 *")})
                    OutlinedTextField(form.spec,{form.spec=it},Modifier.fillMaxWidth(),enabled=!busy,label={Text("规格型号")})
                    EnrollmentChoice("物料分类 *",options?.categories,form.category,!busy){form.category=it}
                    EnrollmentChoice("计量单位 *",options?.units,form.unit,!busy){form.unit=it}
                    EnrollmentChoice("供应商",options?.suppliers,form.supplier,!busy){form.supplier=it}
                    OutlinedTextField(form.location,{form.location=it},Modifier.fillMaxWidth(),enabled=!busy,label={Text("存放库位")})
                    OutlinedTextField(form.remark,{form.remark=it},Modifier.fillMaxWidth(),enabled=!busy,label={Text("备注")})
                    TextButton({pictureMode=true;takePicture()}, enabled=!busy) { Text(if (form.photo==null) "拍摄产品图片" else "图片已选择 · 重拍") }
                    if (info.state=="review") Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(form.reviewed,{form.reviewed=it},enabled=!busy)
                        Text("已核对相似旧档，确认不是同一订货号")
                    }
                }
                if (canWrite && (create || (info.state=="existing" && !info.code.isNullOrBlank()))) {
                    if (!info.code.isNullOrBlank() && !info.bound) OutlinedTextField(form.quantity,{form.quantity=it},
                        Modifier.fillMaxWidth(), enabled=!busy,label={Text("包装数量（核实后填写）")},
                        keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Number))
                    Button({ if(info.bound) dialog="unbind" else save(false) }, Modifier.fillMaxWidth(), enabled=!busy) {
                        Text(if (create) "确认保存" else if(info.bound) "解除此条码绑定" else "绑定原厂条码")
                    }
                    if (create) OutlinedButton({save(true)},Modifier.fillMaxWidth(),enabled=!busy){Text("保存并继续扫码")}
                }
                TextButton({clear();message="等待扫码";camera=continuous && fromCamera},enabled=!busy){Text("取消 / 继续扫码")}
            }
            HorizontalDivider()
            Text("本次扫描 " + records.size, style=MaterialTheme.typography.titleMedium)
            Text(listOf("新增","已有","重复","待确认").joinToString("　"){ label -> label + " " + records.count { it.second == label } })
            for (row in records.asReversed()) Text(row.first+" · "+row.second)
        }
    }
}
