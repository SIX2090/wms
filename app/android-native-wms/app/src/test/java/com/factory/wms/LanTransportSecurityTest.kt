package com.factory.wms

import android.app.Application
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.repository.WmsRepository
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File
import java.io.IOException
import java.net.ConnectException
import java.security.cert.CertPathValidatorException
import javax.net.ssl.SSLHandshakeException

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class LanTransportSecurityTest {

    @Before
    fun setUp() {
        RetrofitClient.setSession("", null)
    }

    @After
    fun tearDown() {
        RetrofitClient.setSession("", null)
    }

    @Test
    fun `private and loopback hosts allow http while public hosts do not`() {
        for (host in listOf(
            "localhost",
            "localhost.localdomain",
            "ip6-localhost",
            "127.0.0.1",
            "::1",
            "10.0.2.2",
            "10.0.0.5",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.10.226"
        )) {
            assertTrue("应允许内网/回环主机：$host", RetrofitClient.isPrivateOrLoopbackHost(host))
        }

        for (host in listOf(
            "gd2026.top",
            "8.8.8.8",
            "172.15.255.254",
            "172.32.0.1",
            "192.168.10.226.evil.com",
            "192.169.0.1",
            ""
        )) {
            assertFalse("不应允许公网/欺骗主机走明文：$host", RetrofitClient.isPrivateOrLoopbackHost(host))
        }
    }

    @Test
    fun `normalizeAndValidateServerUrl allows https and lan http and strips login suffix`() {
        assertEquals("https://gd2026.top", RetrofitClient.normalizeAndValidateServerUrl("https://gd2026.top"))
        assertEquals(
            "https://192.168.10.226:8443",
            RetrofitClient.normalizeAndValidateServerUrl("https://192.168.10.226:8443")
        )
        assertEquals(
            "http://192.168.10.226:8080",
            RetrofitClient.normalizeAndValidateServerUrl("  http://192.168.10.226:8080/login  ")
        )
        assertEquals(
            "http://192.168.10.226:8081",
            RetrofitClient.normalizeAndValidateServerUrl("http://192.168.10.226:8081/login/")
        )
        assertEquals(
            "http://10.0.0.5:8080",
            RetrofitClient.normalizeAndValidateServerUrl("http://10.0.0.5:8080")
        )
        assertEquals(
            "http://172.16.1.10:8080",
            RetrofitClient.normalizeAndValidateServerUrl("http://172.16.1.10:8080")
        )
    }

    @Test
    fun `public http addresses are rejected at setBaseUrl and ensureAllowedTransport`() {
        for (badUrl in listOf(
            "http://gd2026.top",
            "http://8.8.8.8:8080",
            "http://172.32.0.1:8080",
            "http://172.15.0.1:8080",
            "http://192.168.10.226.evil.com:8080"
        )) {
            val ex = assertThrows(IllegalArgumentException::class.java) {
                RetrofitClient.setBaseUrl(badUrl)
            }
            assertEquals(RetrofitClient.PUBLIC_HTTP_REJECTED_MESSAGE, ex.message)

            val ioEx = assertThrows(IOException::class.java) {
                RetrofitClient.ensureAllowedTransport(badUrl.toHttpUrl())
            }
            assertEquals(RetrofitClient.PUBLIC_HTTP_REJECTED_MESSAGE, ioEx.message)
        }
    }

    @Test
    fun `ensureAllowedTransport allows https and lan http redirects`() {
        RetrofitClient.ensureAllowedTransport("https://gd2026.top/api/login".toHttpUrl())
        RetrofitClient.ensureAllowedTransport("https://192.168.10.226:8443/api/login".toHttpUrl())
        RetrofitClient.ensureAllowedTransport("http://192.168.10.226:8080/api/login".toHttpUrl())
        RetrofitClient.ensureAllowedTransport("http://127.0.0.1:8081/api/login".toHttpUrl())
    }

    @Test
    fun `certificate and connection failures return actionable chinese hints`() {
        val sslEx = SSLHandshakeException("handshake failed").apply {
            initCause(CertPathValidatorException("Trust anchor for certification path not found."))
        }
        val certMsg = WmsRepository.formatNetworkFailureMessage(sslEx, "网络连接失败")
        assertTrue("证书错误提示应引导安装 CA 证书，实际：$certMsg", certMsg.contains("安装 CA 证书"))
        assertTrue("证书错误提示应提示可改用局域网 8080，实际：$certMsg", certMsg.contains("8080"))

        val connMsg = WmsRepository.formatNetworkFailureMessage(ConnectException("refused"), "网络连接失败")
        assertTrue("连接失败提示应包含端口和防火墙指引，实际：$connMsg", connMsg.contains("8080/8081"))
    }

    @Test fun adaptiveLauncherIsAvailableFromMinimumSdkWithoutVersionQualifier() {
        val app = androidx.test.core.app.ApplicationProvider.getApplicationContext<Application>()
        assertEquals(R.mipmap.ic_launcher, app.applicationInfo.icon)
        assertTrue(app.resources.getDrawable(R.mipmap.ic_launcher, app.theme) is android.graphics.drawable.AdaptiveIconDrawable)
        val res = listOf("src/main/res", "app/src/main/res", "app/android-native-wms/app/src/main/res")
            .map { File(it) }.first { it.isDirectory }
        assertTrue(File(res, "mipmap-anydpi/ic_launcher.xml").isFile)
        assertFalse(File(res, "mipmap-anydpi-v26/ic_launcher.xml").exists())
    }

    @Test
    fun `network security config permits lan cleartext and trusts user ca`() {
        val candidates = listOf(
            File("src/main/res/xml/network_security_config.xml"),
            File("app/src/main/res/xml/network_security_config.xml"),
            File("app/android-native-wms/app/src/main/res/xml/network_security_config.xml")
        )
        val xmlFile = candidates.firstOrNull { it.isFile }
        assertTrue("未找到 network_security_config.xml", xmlFile != null)
        val xml = xmlFile!!.readText(Charsets.UTF_8)
        assertTrue(xml.contains("""cleartextTrafficPermitted="true""""))
        assertTrue(xml.contains("""<certificates src="system" />"""))
        assertTrue(xml.contains("""<certificates src="user" />"""))
    }
}
