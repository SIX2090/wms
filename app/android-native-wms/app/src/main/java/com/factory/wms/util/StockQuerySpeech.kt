package com.factory.wms.util

import android.content.Context
import android.speech.tts.TextToSpeech
import android.util.Log
import android.widget.Toast
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.MaterialDto
import java.util.Locale
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

internal fun stockSpeechText(material: MaterialDto?, error: String?): String {
    if (material == null) return if (error == "物料不存在") "未找到物料" else "查询失败"
    if (material.fromCache) return "离线缓存，请核对库存"
    val stock = material.stock?.takeIf { it.isFinite() } ?: return "未获取库存"
    if (stock == 0.0) return "库存为零"
    val quantity = formatQuantity(stock)
    if (quantity == "0") return "请核对库存"
    val unit = material.unit?.trim()?.takeUnless { it == "-" }.orEmpty()
    return quantity.replace("-", "负") + unit
}

/** 只朗读当前页面的扫码结果。系统引擎异步就绪期间，旧查询和上一账号的结果均不得补播。 */
internal class StockQuerySpeech(context: Context, private val scope: CoroutineScope) {
    private val app = context.applicationContext
    private val prefs = app.getSharedPreferences("wms_settings", Context.MODE_PRIVATE)
    private val key = "stock_scan_speech"
    var enabled by mutableStateOf(prefs.getBoolean(key, true))
        private set
    private var engine: TextToSpeech? = null
    private var initialized = CompletableDeferred<Int>()
    private var playback: Job? = null
    private var sequence = 0L

    fun toggle(value: Boolean) {
        enabled = value
        if (!value) release()
        prefs.edit().putBoolean(key, value).apply()
    }

    fun stop() {
        sequence++
        playback?.cancel()
        playback = null
        runCatching { engine?.stop() }.onFailure { Log.w("StockSpeech", "停止播报失败", it) }
    }

    fun release() {
        stop()
        runCatching { engine?.shutdown() }.onFailure { Log.w("StockSpeech", "释放语音引擎失败", it) }
        engine = null
        initialized = CompletableDeferred()
    }

    fun forScan(): (MaterialDto?, String?) -> Unit {
        stop()
        if (!enabled) return { _, _ -> }
        val request = sequence
        val owner = RetrofitClient.sessionSnapshot().generation
        return { material, error ->
            if (enabled && request == sequence && owner == RetrofitClient.sessionSnapshot().generation) {
                playback = scope.launch {
                    try {
                        val ready = initialized
                        val tts = engine ?: TextToSpeech(app) { ready.complete(it) }.also { engine = it }
                        val status = withTimeoutOrNull(5000) { ready.await() }
                        if (request != sequence || owner != RetrofitClient.sessionSnapshot().generation) return@launch
                        if (status != TextToSpeech.SUCCESS || tts.setLanguage(Locale.SIMPLIFIED_CHINESE) < 0 ||
                            tts.speak(stockSpeechText(material, error), TextToSpeech.QUEUE_FLUSH, null, "stock-$request") == TextToSpeech.ERROR
                        ) unavailable()
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        Log.w("StockSpeech", "库存播报不可用", e)
                        unavailable()
                    }
                }
            }
        }
    }

    private fun unavailable() {
        release()
        Toast.makeText(app, "无法播报，请检查手机的中文语音引擎", Toast.LENGTH_SHORT).show()
    }
}
