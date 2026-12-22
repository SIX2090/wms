package com.factory.wms.update

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.LocalContext
import android.widget.Toast
import androidx.compose.ui.unit.dp

@Composable
internal fun AppUpdatePanel(manager: AppUpdateManager) {
    val state by manager.state.collectAsStateWithLifecycle()
    val uriHandler = LocalUriHandler.current
    val context = LocalContext.current
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)) {
        if (!state.busy && !state.ready && !state.installing) {
            Text("点击检查更新会下载可用新版，安装需另行确认。", style = MaterialTheme.typography.bodySmall)
        }
        if (state.message.isNotBlank()) {
            Text(state.message, style = MaterialTheme.typography.bodySmall)
        }
        state.progress?.let { progress ->
            LinearProgressIndicator(progress = { progress / 100f }, modifier = Modifier.fillMaxWidth())
            Text("$progress%", style = MaterialTheme.typography.labelSmall)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(onClick = { manager.check() }, enabled = !state.busy && !state.installing) {
                Text(if (state.message.startsWith("更新未完成")) "重试更新" else "检查更新")
            }
            if (state.ready) TextButton(onClick = { manager.install() }, enabled = !state.installing) {
                Text("安装更新")
            }
            if (state.message.startsWith("更新未完成")) {
                TextButton(onClick = {
                    try {
                        uriHandler.openUri(MANUAL_UPDATE_URL)
                    } catch (_: IllegalArgumentException) {
                        Toast.makeText(context, "请在浏览器打开 $MANUAL_UPDATE_URL", Toast.LENGTH_LONG).show()
                    }
                }) {
                    Text("手动下载")
                }
            }
        }
    }
}
