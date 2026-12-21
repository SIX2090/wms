package com.factory.wms

import android.app.Application
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.AuthEventBus
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.DailyReportData
import com.factory.wms.data.model.DailyReportSummary
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.ui.viewmodel.report.ReportViewModel
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class AuditP0SessionIsolationTest {

    private val testDispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(testDispatcher)
        RetrofitClient.setSession("https://wms.example.com", "token-a", accountId = 1, localScope = "scope-a")
        AuthEventBus.reset()
    }

    @After
    fun tearDown() {
        RetrofitClient.setToken(null)
        AuthEventBus.reset()
        Dispatchers.resetMain()
    }

    @Test
    fun reportViewModelClearsStaleDataAndReloadsWarehousesOnSessionChange() = runTest {
        val app = ApplicationProvider.getApplicationContext<Application>()
        var warehouseCall = 0
        val vm = ReportViewModel(
            application = app,
            fetchWarehouses = {
                warehouseCall++
                if (warehouseCall == 1) {
                    Result.success(listOf(WarehouseDto(id = 1, code = "WH-A", name = "仓A", isDefault = true)))
                } else {
                    Result.success(listOf(WarehouseDto(id = 2, code = "WH-B", name = "仓B", isDefault = true)))
                }
            },
            fetchReport = { type, date, wid ->
                Result.success(
                    DailyReportData(
                        date = date.orEmpty(),
                        type = type,
                        typeLabel = type,
                        summary = DailyReportSummary(
                            orderCount = wid.toIntOrNull() ?: 0,
                            itemCount = wid.toIntOrNull() ?: 0,
                            quantity = wid.toDoubleOrNull() ?: 0.0
                        ),
                        items = emptyList(),
                        total = 0,
                        page = 1,
                        pageSize = 20,
                        totalPages = 1
                    )
                )
            }
        )

        vm.load()
        advanceUntilIdle()
        assertEquals("1", vm.uiState.value.selectedWarehouseId)
        assertEquals(1, vm.uiState.value.report?.summary?.orderCount)
        assertEquals(1, warehouseCall)

        // 切换到账号 B
        RetrofitClient.setSession("https://wms.example.com", "token-b", accountId = 2, localScope = "scope-b")
        vm.load()
        advanceUntilIdle()

        assertEquals(2, warehouseCall)
        assertEquals("2", vm.uiState.value.selectedWarehouseId)
        assertEquals(2, vm.uiState.value.report?.summary?.orderCount)
        assertEquals(listOf("仓B"), vm.uiState.value.warehouses.map { it.name })
    }

    @Test
    fun reportViewModelIgnoresInFlightResponseAfterSessionSwitch() = runTest {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val firstResponse = CompletableDeferred<Result<DailyReportData>>()
        var callCount = 0
        val vm = ReportViewModel(
            application = app,
            fetchWarehouses = {
                val snap = RetrofitClient.sessionSnapshot()
                if (snap.userId == 1) {
                    Result.success(listOf(WarehouseDto(id = 1, code = "WH-A", name = "仓A", isDefault = true)))
                } else {
                    Result.success(listOf(WarehouseDto(id = 2, code = "WH-B", name = "仓B", isDefault = true)))
                }
            },
            fetchReport = { type, date, _ ->
                callCount++
                if (callCount == 1) {
                    firstResponse.await()
                } else {
                    Result.success(
                        DailyReportData(
                            date = date.orEmpty(),
                            type = type,
                            typeLabel = type,
                            summary = DailyReportSummary(orderCount = 20, itemCount = 20, quantity = 20.0),
                            items = emptyList(),
                            total = 0,
                            page = 1,
                            pageSize = 20,
                            totalPages = 1
                        )
                    )
                }
            }
        )

        vm.load()
        testScheduler.runCurrent()

        // 切换会话后再完成旧请求
        RetrofitClient.setSession("https://wms.example.com", "token-b", accountId = 2, localScope = "scope-b")
        vm.syncSession()
        assertNull(vm.uiState.value.selectedWarehouseId)
        assertNull(vm.uiState.value.report)
        assertTrue(vm.uiState.value.warehouses.isEmpty())

        firstResponse.complete(
            Result.success(
                DailyReportData(
                    date = "2026-12-21",
                    type = "purchase_in",
                    typeLabel = "采购入库",
                    summary = DailyReportSummary(orderCount = 99, itemCount = 99, quantity = 99.0),
                    items = emptyList(),
                    total = 0,
                    page = 1,
                    pageSize = 20,
                    totalPages = 1
                )
            )
        )
        advanceUntilIdle()

        assertNull(vm.uiState.value.report)
    }

    @Test
    fun authViewModelContinuesHandling401AfterLogoutFailureAndWaitsBeforeCallback() = runTest {
        val app = ApplicationProvider.getApplicationContext<Application>()
        var attempts = 0
        var callbackOrder = mutableListOf<String>()
        val logoutGate = CompletableDeferred<Boolean>()
        val vm = com.factory.wms.ui.viewmodel.auth.AuthViewModel(
            application = app,
            performLogout = { gen ->
                if (gen != null) {
                    attempts++
                    if (attempts == 1) throw IllegalStateException("模拟首次登出清理异常")
                    true
                } else {
                    val result = logoutGate.await()
                    callbackOrder.add("logout_done")
                    result
                }
            }
        )
        advanceUntilIdle()

        // 第 1 次 401 抛异常
        AuthEventBus.notifyUnauthorized()
        advanceUntilIdle()
        assertEquals(1, attempts)

        // 模拟重新登录后复位门闩，第 2 次 401 仍可正常触发（旧实现 collect 已永久终止）
        AuthEventBus.reset()
        AuthEventBus.notifyUnauthorized()
        advanceUntilIdle()
        assertEquals(2, attempts)

        // logout(onComplete) 必须在 performLogout 完成后才触发回调
        vm.logout { callbackOrder.add("on_complete") }
        testScheduler.runCurrent()
        assertTrue(callbackOrder.isEmpty())
        logoutGate.complete(true)
        advanceUntilIdle()
        assertEquals(listOf("logout_done", "on_complete"), callbackOrder)
    }

    @Test
    fun retrofitClientCachesApiServicePerSessionAndInvalidatesOnSessionChange() {
        RetrofitClient.setSession("https://wms.example.com", "token-1", accountId = 1, localScope = "s1")
        val snap1 = RetrofitClient.sessionSnapshot()
        val api1a = RetrofitClient.apiServiceFor(snap1)
        val api1b = RetrofitClient.apiServiceFor(snap1)
        assertTrue(api1a === api1b)

        RetrofitClient.setSession("https://wms.example.com", "token-2", accountId = 2, localScope = "s2")
        val snap2 = RetrofitClient.sessionSnapshot()
        val api2 = RetrofitClient.apiServiceFor(snap2)
        assertTrue(api1a !== api2)
    }
}
