package com.factory.wms

import android.app.Application
import android.os.Looper
import android.speech.tts.TextToSpeech
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.MaterialDto
import com.factory.wms.util.StockQuerySpeech
import com.factory.wms.util.stockSpeechText
import java.util.Locale
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadow.api.Shadow
import org.robolectric.shadows.ShadowTextToSpeech
import org.robolectric.shadows.ShadowToast

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class StockQuerySpeechTest {
    private val scope = MainScope()
    private val app = ApplicationProvider.getApplicationContext<Application>()
    private val speech = StockQuerySpeech(app, scope)
    private val material = MaterialDto(1, "101001", "轴承", null, null, "个", null, null, 15.0, null, null, null)

    @After fun cleanUp() {
        speech.release()
        scope.cancel()
        RetrofitClient.setSession("", null)
    }

    private fun engine(): ShadowTextToSpeech {
        shadowOf(Looper.getMainLooper()).idle()
        return Shadow.extract(ShadowTextToSpeech.getLastTextToSpeechInstance())
    }

    @Test fun quantityMatchesDisplayAndUnknownIsNeverZero() {
        assertEquals("15个", stockSpeechText(material, null))
        assertEquals("1.25米", stockSpeechText(material.copy(stock = 1.25, unit = " 米 "), null))
        assertEquals("负2个", stockSpeechText(material.copy(stock = -2.0), null))
        assertEquals("15", stockSpeechText(material.copy(unit = null), null))
        assertEquals("库存为零", stockSpeechText(material.copy(stock = 0.0), null))
        assertEquals("未获取库存", stockSpeechText(material.copy(stock = null), null))
        assertEquals("未获取库存", stockSpeechText(material.copy(stock = Double.NaN), null))
        assertEquals("离线缓存，请核对库存", stockSpeechText(material.copy(fromCache = true), null))
        assertEquals("未找到物料", stockSpeechText(null, "物料不存在"))
        assertEquals("查询失败", stockSpeechText(null, "网络超时"))
    }

    @Test fun onlyLatestScanPlaysAndSwitchStopsAndPersists() {
        ShadowTextToSpeech.addLanguageAvailability(Locale.SIMPLIFIED_CHINESE)
        val stale = speech.forScan()
        stale(material.copy(stock = 11.0), null)
        val tts = engine()
        speech.forScan()(material, null)
        stale(material.copy(stock = 22.0), null)
        tts.onInitListener.onInit(TextToSpeech.SUCCESS)
        shadowOf(Looper.getMainLooper()).idle()
        assertEquals(listOf("15个"), tts.spokenTextList)
        assertEquals(Locale.SIMPLIFIED_CHINESE, tts.currentLanguage)
        assertEquals(TextToSpeech.QUEUE_FLUSH, tts.queueMode)
        speech.forScan()(material.copy(stock = 0.0), null)
        shadowOf(Looper.getMainLooper()).idle()
        assertEquals("库存为零", tts.lastSpokenText)
        speech.toggle(false)
        assertTrue(tts.isStopped)
        assertTrue(tts.isShutdown)
        assertFalse(StockQuerySpeech(app, scope).enabled)
        val mutedScan = speech.forScan()
        speech.toggle(true)
        mutedScan(material, null)
        shadowOf(Looper.getMainLooper()).idle()
        assertSame(tts, engine())
        assertEquals(2, tts.spokenTextList.size)
    }

    @Test fun leavingWarehouseOrChangingAccountDuringStartupCancelsSpeech() {
        ShadowTextToSpeech.addLanguageAvailability(Locale.SIMPLIFIED_CHINESE)
        speech.forScan()(material, null)
        val old = engine()
        speech.release()
        old.onInitListener.onInit(TextToSpeech.SUCCESS)
        shadowOf(Looper.getMainLooper()).idle()
        assertTrue(old.isShutdown)
        assertNull(old.lastSpokenText)
        speech.forScan()(material, null)
        val next = engine()
        RetrofitClient.setSession("http://127.0.0.1:9/", "other", 92)
        next.onInitListener.onInit(TextToSpeech.SUCCESS)
        shadowOf(Looper.getMainLooper()).idle()
        assertNull(next.lastSpokenText)
    }

    @Test fun unavailableEngineGivesReadableAdviceAndDoesNotSpeak() {
        speech.forScan()(material, null)
        val tts = engine()
        tts.onInitListener.onInit(TextToSpeech.ERROR)
        shadowOf(Looper.getMainLooper()).idle()
        assertNull(tts.lastSpokenText)
        assertTrue(tts.isShutdown)
        assertTrue(ShadowToast.getTextOfLatestToast().contains("中文语音引擎"))
    }
}
