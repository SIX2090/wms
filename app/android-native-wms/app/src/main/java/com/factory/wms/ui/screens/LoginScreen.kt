package com.factory.wms.ui.screens

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.input.*
import androidx.compose.ui.unit.dp
import com.factory.wms.BuildConfig
import com.factory.wms.ui.components.StatusBarIconEffect
import com.factory.wms.ui.components.WmsIdentityPanel
import com.factory.wms.ui.components.WmsPrimaryButton
import com.factory.wms.ui.theme.*
import com.factory.wms.ui.viewmodel.auth.AuthViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle

@Composable
fun LoginScreen(viewModel: AuthViewModel, onLoginSuccess: () -> Unit) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }
    StatusBarIconEffect(darkIcons = MaterialTheme.colorScheme.background.luminance() > 0.5f)
    LaunchedEffect(uiState.isLoggedIn) {
        if (uiState.isLoggedIn) onLoginSuccess()
    }
    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Short)
            viewModel.clearError()
        }
    }
    Scaffold(snackbarHost = { SnackbarHost(snackbarHostState) }, containerColor = Background) { padding ->
        LoginForm(uiState.baseUrl.ifEmpty { BuildConfig.DEFAULT_SERVER_URL }, uiState.isLoading,
            Modifier.padding(padding), onLogin = viewModel::login)
    }
}

/** 测试直接操作真实登录表单；不会构造仓库、账号或请求。 */
@Composable
internal fun LoginForm(initialBaseUrl: String, isLoading: Boolean, modifier: Modifier = Modifier,
    onLogin: (String, String, String) -> Unit) {
    var username by rememberSaveable { mutableStateOf("") }
    // 密码只驻留当前组合，不写入可保存状态。
    var password by remember { mutableStateOf("") }
    var baseUrl by rememberSaveable { mutableStateOf(initialBaseUrl) }
    var showPassword by remember { mutableStateOf(false) }
    var showConnection by rememberSaveable { mutableStateOf(false) }
    val focusManager = LocalFocusManager.current
    LaunchedEffect(initialBaseUrl) { if (initialBaseUrl.isNotBlank()) baseUrl = initialBaseUrl }
    val loginEnabled = !isLoading && username.isNotBlank() && password.isNotBlank()
    val login = {
        focusManager.clearFocus()
        if (loginEnabled) onLogin(username, password, baseUrl)
    }
    Column(modifier.fillMaxSize().verticalScroll(rememberScrollState()).imePadding()
        .padding(horizontal = 16.dp, vertical = 16.dp), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        WmsIdentityPanel(Modifier.widthIn(max = 480.dp)) {
            Text("仓库工作台", style = MaterialTheme.typography.headlineSmall, color = OnPrimary)
        }
        Surface(modifier = Modifier.widthIn(max = 480.dp), color = CardBackground,
            border = androidx.compose.foundation.BorderStroke(1.dp, BorderSoft), shape = MaterialTheme.shapes.large) {
            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedTextField(username, { username = it }, label = { Text("用户名") },
                    leadingIcon = { Icon(Icons.Outlined.Person, null) }, singleLine = true,
                    modifier = Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
                    keyboardActions = KeyboardActions(onNext = { focusManager.moveFocus(FocusDirection.Down) }))
                OutlinedTextField(password, { password = it }, label = { Text("密码") },
                    leadingIcon = { Icon(Icons.Outlined.Lock, null) }, singleLine = true,
                    modifier = Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium,
                    visualTransformation = if (showPassword) VisualTransformation.None else PasswordVisualTransformation(),
                    trailingIcon = { IconButton(onClick = { showPassword = !showPassword }, modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp)) {
                        Icon(if (showPassword) Icons.Outlined.VisibilityOff else Icons.Outlined.Visibility,
                            if (showPassword) "隐藏密码" else "显示密码")
                    } }, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = { login() }))
                WmsPrimaryButton("登录", login, Modifier.fillMaxWidth(), loading = isLoading, enabled = loginEnabled)
                HorizontalDivider(color = DividerSoft)
                TextButton(onClick = { showConnection = !showConnection }, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                    Icon(Icons.Outlined.Dns, null)
                    Spacer(Modifier.width(8.dp))
                    Text(if (showConnection) "收起连接设置" else "连接设置")
                    Icon(if (showConnection) Icons.Outlined.ExpandLess else Icons.Outlined.ExpandMore, null)
                }
                // 保留服务器可配置能力，收起不清空地址，也不保存或更改真实账号凭据。
                if (showConnection) {
                    OutlinedTextField(baseUrl, { baseUrl = it.filterNot { ch -> ch == '\n' || ch == '\r' } },
                        label = { Text("服务器地址") },
                        placeholder = { Text("https://域名 或 http://局域网IP:8080") },
                        modifier = Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Done),
                        keyboardActions = KeyboardActions(onDone = { focusManager.clearFocus() }))
                }
            }
        }
        Text("版本 ${BuildConfig.VERSION_NAME}", style = MaterialTheme.typography.labelLarge,
            color = OnSurfaceVariant, modifier = Modifier.align(Alignment.CenterHorizontally))
    }
}
