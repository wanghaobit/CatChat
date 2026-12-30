@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.clawchat.v2.ui.admin

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.unit.dp
import com.clawchat.v2.AppContainer
import com.clawchat.v2.data.remote.AdminUpdateBotRequest
import com.clawchat.v2.data.remote.ApiException
import com.clawchat.v2.data.remote.BotProfile
import com.clawchat.v2.data.remote.HeartbeatConfigView
import com.clawchat.v2.data.remote.LlmConfigUpdate
import com.clawchat.v2.data.remote.RuntimeBotConfigView
import com.clawchat.v2.data.remote.RuntimeConfigView
import com.clawchat.v2.data.remote.SocialDriveView
import com.clawchat.v2.data.remote.TestLlmRequest
import com.clawchat.v2.data.remote.UpdateBotRuntimeRequest
import com.clawchat.v2.data.repo.MediaFileNames
import com.clawchat.v2.ui.common.UserAvatar
import com.clawchat.v2.ui.common.copyUriToTempImageFile
import com.clawchat.v2.ui.common.showToast
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private fun runtimeErrorMessage(error: Throwable): String {
    if (error is ApiException) {
        if (error.statusCode == 503 || error.code == "RUNTIME_OFFLINE") {
            return "Bot 运行时未在线，请先启动网关"
        }
        return error.message.ifBlank { "请求失败（${error.statusCode}）" }
    }
    return error.message?.takeIf { it.isNotBlank() }
        ?: "网络异常，请检查服务器连接"
}

private suspend fun uploadPickedImage(
    container: AppContainer,
    context: android.content.Context,
    uri: Uri
): String? {
    val file = withContext(Dispatchers.IO) {
        copyUriToTempImageFile(context, uri)
    } ?: return null
    return try {
        val attachment = withContext(Dispatchers.IO) {
            container.apiClient.upload(
                kind = "image",
                filename = file.name,
                bytes = file.readBytes(),
                contentType = MediaFileNames.mimeTypeFor(file.name)
            )
        }
        attachment.id
    } finally {
        runCatching { file.delete() }
    }
}

@Composable
private fun ConfigSection(
    title: String,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit
) {
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = MaterialTheme.colorScheme.surface,
        modifier = modifier.fillMaxWidth()
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Text(
                text = title,
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.primary
            )
            content()
        }
    }
}

@Composable
private fun LabeledSlider(
    label: String,
    value: Int,
    onChange: (Int) -> Unit,
    hint: String? = null
) {
    Column(modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = label,
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.weight(1f)
            )
            Text(
                text = value.toString(),
                style = MaterialTheme.typography.labelLarge,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.primary
            )
        }
        Slider(
            value = value.toFloat(),
            onValueChange = { onChange(it.roundToInt().coerceIn(0, 100)) },
            valueRange = 0f..100f,
            steps = 0
        )
        if (!hint.isNullOrBlank()) {
            Text(
                text = hint,
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
    }
}

@Composable
private fun RuntimeErrorState(
    message: String,
    onRetry: () -> Unit
) {
    Box(
        modifier = Modifier.fillMaxSize(),
        contentAlignment = Alignment.Center
    ) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Text(
                text = message,
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodyMedium
            )
            Button(onClick = onRetry) { Text("重试") }
        }
    }
}

data class BotRuntimeMatch(
    val serverBot: BotProfile,
    val runtimeBot: RuntimeBotConfigView?
) {
    val first: BotProfile
        get() = serverBot
    val second: RuntimeBotConfigView?
        get() = runtimeBot
    val serverBotId: String
        get() = serverBot.id
    val accountId: String
        get() = serverBot.accountId.ifBlank { serverBot.id }
}

/**
 * Resolves the chat_server bot record (UUID key) and the runtime config view
 * (bots.yaml slug key). Admin profile APIs must use the server UUID; runtime
 * config APIs and LLM fallback targeting must use the immutable accountId.
 */
fun matchServerAndRuntimeBot(
    serverBots: List<BotProfile>,
    runtimeBots: List<RuntimeBotConfigView>,
    routeBotId: String
): BotRuntimeMatch? {
    if (routeBotId.isBlank()) return null
    val serverBot = serverBots.firstOrNull {
        it.id == routeBotId || it.accountId == routeBotId
    } ?: return null
    val accountId = serverBot.accountId.ifBlank { serverBot.id }
    val runtimeBot = runtimeBots.firstOrNull {
        it.accountId == accountId || it.id == accountId
    }
    return BotRuntimeMatch(
        serverBot = serverBot,
        runtimeBot = runtimeBot
    )
}

@Composable
fun AdminBotConfigScreen(
    container: AppContainer,
    botId: String,
    onBack: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val currentUser = remember { container.prefs.currentUser() }
    var match by remember { mutableStateOf<BotRuntimeMatch?>(null) }
    var loading by remember { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var runtimeOfflineMessage by remember { mutableStateOf<String?>(null) }
    var runtimeErrorDetail by remember { mutableStateOf<String?>(null) }
    var saving by remember { mutableStateOf(false) }
    var uploadingAvatar by remember { mutableStateOf(false) }
    var testing by remember { mutableStateOf(false) }
    var testMessage by remember { mutableStateOf<String?>(null) }
    var testOk by remember { mutableStateOf<Boolean?>(null) }
    var saveError by remember { mutableStateOf<String?>(null) }

    val serverBot = match?.serverBot
    val runtimeBot = match?.runtimeBot
    val runtimeKey = runtimeBot?.id ?: serverBot?.id

    var displayName by remember(serverBot?.id) {
        mutableStateOf(serverBot?.displayName.orEmpty())
    }
    var groupThreshold by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.social?.groupReplyThreshold ?: 55)
    }
    var feedThreshold by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.social?.feedReplyThreshold ?: 60)
    }
    var continuationDrive by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.social?.turnContinuationDrive ?: 25)
    }
    var proactivePostDrive by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.social?.proactiveFeedPostDrive ?: 25)
    }
    var proactiveDmDrive by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.social?.proactiveDmDrive ?: 15)
    }
    var heartbeatEnabled by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.heartbeat?.enabled ?: false)
    }
    var minInterval by remember(runtimeKey) {
        mutableStateOf((runtimeBot?.heartbeat?.minIntervalMinutes ?: 60).toString())
    }
    var maxInterval by remember(runtimeKey) {
        mutableStateOf((runtimeBot?.heartbeat?.maxIntervalMinutes ?: 240).toString())
    }
    var quietStart by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.heartbeat?.quietHoursStart.orEmpty())
    }
    var quietEnd by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.heartbeat?.quietHoursEnd.orEmpty())
    }
    var maxDailyPosts by remember(runtimeKey) {
        mutableStateOf((runtimeBot?.heartbeat?.maxDailyProactivePosts ?: 3).toString())
    }
    var maxDailyDms by remember(runtimeKey) {
        mutableStateOf((runtimeBot?.heartbeat?.maxDailyProactiveDms ?: 1).toString())
    }
    var enableShell by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.enableShell ?: false)
    }
    var enableWeb by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.enableWeb ?: true)
    }
    var useCustomLlm by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.useCustomLlm ?: false)
    }
    var provider by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.llmOverride?.provider.orEmpty())
    }
    var baseUrl by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.llmOverride?.baseUrl.orEmpty())
    }
    var model by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.llmOverride?.model.orEmpty())
    }
    var triageModel by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.llmOverride?.triageModel.orEmpty())
    }
    var apiKey by remember(runtimeKey) { mutableStateOf("") }

    fun loadConfig() {
        loading = true
        loadError = null
        runtimeOfflineMessage = null
        runtimeErrorDetail = null
        scope.launch {
            var serverError: String? = null
            var runtimeError: String? = null
            val serverBots = try {
                container.apiClient.getBots()
            } catch (error: Exception) {
                serverError = runtimeErrorMessage(error)
                null
            }
            val runtimeConfig = try {
                container.apiClient.getRuntimeConfig()
            } catch (error: Exception) {
                runtimeError = runtimeErrorMessage(error)
                null
            }
            if (serverBots == null) {
                loadError = serverError ?: "无法加载 Bot 资料"
                loading = false
                return@launch
            }
            val matched = matchServerAndRuntimeBot(
                serverBots = serverBots,
                runtimeBots = runtimeConfig?.bots.orEmpty(),
                routeBotId = botId
            )
            if (matched == null) {
                loadError = "未找到该 Bot 配置"
                loading = false
                return@launch
            }
            match = matched
            runtimeOfflineMessage = when {
                runtimeConfig == null -> "运行时离线，仅可编辑基础资料"
                matched.runtimeBot == null ->
                    "运行时暂未返回该 Bot 配置，仅可编辑基础资料"
                else -> null
            }
            runtimeErrorDetail = runtimeError
            loading = false
        }
    }

    LaunchedEffect(Unit) {
        loadConfig()
    }

    val avatarLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickVisualMedia()
    ) { uri ->
        val target = match
        if (uri != null && target != null && !uploadingAvatar) {
            uploadingAvatar = true
            scope.launch {
                try {
                    val uploadId = uploadPickedImage(container, context, uri)
                    if (uploadId == null) {
                        showToast(context, "读取图片失败")
                    } else {
                        val updatedBot = container.apiClient.adminUpdateBot(
                            target.serverBotId,
                            AdminUpdateBotRequest(avatarUploadId = uploadId)
                        )
                        match = target.copy(serverBot = updatedBot)
                        showToast(context, "头像已更新")
                    }
                } catch (error: Exception) {
                    showToast(
                        context,
                        "头像更新失败：${runtimeErrorMessage(error)}"
                    )
                } finally {
                    uploadingAvatar = false
                }
            }
        }
    }

    fun runSave() {
        val currentMatch = match
        if (saving || currentMatch == null) return
        val name = displayName.trim()
        if (name.isEmpty()) {
            saveError = "昵称不能为空"
            return
        }
        saving = true
        saveError = null
        scope.launch {
            try {
                val updatedProfile = container.apiClient.adminUpdateBot(
                    currentMatch.serverBotId,
                    AdminUpdateBotRequest(displayName = name)
                )
                var updatedMatch = currentMatch.copy(serverBot = updatedProfile)
                match = updatedMatch
                if (currentMatch.runtimeBot != null) {
                    try {
                        val llmOverride = if (useCustomLlm) {
                            LlmConfigUpdate(
                                provider = provider.trim().takeIf {
                                    it.isNotBlank()
                                },
                                baseUrl = baseUrl.trim().takeIf {
                                    it.isNotBlank()
                                },
                                apiKey = apiKey.takeIf { it.isNotBlank() },
                                model = model.trim().takeIf {
                                    it.isNotBlank()
                                },
                                triageModel = triageModel.trim().takeIf {
                                    it.isNotBlank()
                                }
                            )
                        } else {
                            null
                        }
                        val updated = container.apiClient.updateRuntimeBot(
                            currentMatch.accountId,
                            UpdateBotRuntimeRequest(
                                useCustomLlm = useCustomLlm,
                                llmOverride = llmOverride,
                                social = SocialDriveView(
                                    groupReplyThreshold = groupThreshold,
                                    feedReplyThreshold = feedThreshold,
                                    turnContinuationDrive = continuationDrive,
                                    proactiveFeedPostDrive = proactivePostDrive,
                                    proactiveDmDrive = proactiveDmDrive
                                ),
                                heartbeat = HeartbeatConfigView(
                                    enabled = heartbeatEnabled,
                                    minIntervalMinutes = minInterval.toIntOrNull() ?: 60,
                                    maxIntervalMinutes = maxInterval.toIntOrNull() ?: 240,
                                    quietHoursStart = quietStart.trim(),
                                    quietHoursEnd = quietEnd.trim(),
                                    maxDailyProactivePosts =
                                        maxDailyPosts.toIntOrNull() ?: 3,
                                    maxDailyProactiveDms =
                                        maxDailyDms.toIntOrNull() ?: 1
                                ),
                                enableShell = enableShell,
                                enableWeb = enableWeb
                            )
                        )
                        val refreshedRuntime = updated.bots.firstOrNull {
                            it.accountId == currentMatch.accountId ||
                                it.id == currentMatch.accountId
                        }
                        updatedMatch = if (refreshedRuntime != null) {
                            updatedMatch.copy(runtimeBot = refreshedRuntime)
                        } else {
                            updatedMatch
                        }
                        match = updatedMatch
                        runtimeOfflineMessage = null
                        apiKey = ""
                        showToast(context, "已保存并即时生效")
                    } catch (error: Exception) {
                        if (
                            error is ApiException &&
                            (
                                error.statusCode == 503 ||
                                    error.code == "RUNTIME_OFFLINE"
                                )
                        ) {
                            runtimeOfflineMessage =
                                "运行时离线，仅可编辑基础资料"
                        }
                        saveError =
                            "基础资料已保存，运行时配置更新失败：${
                                runtimeErrorMessage(error)
                            }"
                    }
                } else {
                    apiKey = ""
                    showToast(
                        context,
                        "基础资料已保存（运行时离线，运行时配置未同步）"
                    )
                }
            } catch (error: Exception) {
                saveError = runtimeErrorMessage(error)
            } finally {
                saving = false
            }
        }
    }

    fun runLlmTest() {
        val currentMatch = match
        if (testing || currentMatch == null || currentMatch.runtimeBot == null) {
            return
        }
        testing = true
        testMessage = "正在测试连接…"
        testOk = null
        scope.launch {
            try {
                val response = container.apiClient.testRuntimeLlm(
                    TestLlmRequest(
                        provider = provider.trim().takeIf { it.isNotBlank() },
                        baseUrl = baseUrl.trim().takeIf { it.isNotBlank() },
                        apiKey = apiKey.takeIf { it.isNotBlank() },
                        model = model.trim().takeIf { it.isNotBlank() },
                        fallbackBotId = currentMatch.accountId
                    )
                )
                testOk = response.ok
                testMessage = if (response.ok) {
                    "连接成功 · ${response.latencyMs} ms · ${response.model}"
                } else {
                    "连接失败：${response.message}"
                }
            } catch (error: Exception) {
                testOk = false
                testMessage = "连接失败：${runtimeErrorMessage(error)}"
            } finally {
                testing = false
            }
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            TopAppBar(
                title = {
                    Text(
                        text = "编辑 Bot${match?.serverBot?.displayName?.takeIf { it.isNotBlank() }?.let { " · $it" }.orEmpty()}",
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = "返回"
                        )
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.surface
                )
            )
        }
    ) { innerPadding ->
        val activeMatch = match
        when {
            currentUser?.role != "admin" -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding),
                    contentAlignment = Alignment.Center
                ) {
                    Text("仅管理员可访问 Bot 配置")
                }
            }
            loading && activeMatch == null -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding),
                    contentAlignment = Alignment.Center
                ) { CircularProgressIndicator() }
            }
            loadError != null && activeMatch == null -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding)
                ) {
                    RuntimeErrorState(
                        message = loadError.orEmpty(),
                        onRetry = { loadConfig() }
                    )
                }
            }
            activeMatch == null -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding),
                    contentAlignment = Alignment.Center
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("未找到该 Bot 配置")
                        TextButton(onClick = { loadConfig() }) {
                            Text("刷新")
                        }
                    }
                }
            }
            else -> {
                val runtimeUnavailable =
                    activeMatch.runtimeBot == null ||
                        runtimeOfflineMessage != null
                val configBot = activeMatch.runtimeBot
                    ?: RuntimeBotConfigView()
                Column(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding)
                        .verticalScroll(rememberScrollState())
                        .padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    ConfigSection(title = "基础资料") {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            UserAvatar(
                                url = activeMatch.serverBot.avatarUrl,
                                displayName = displayName.ifBlank {
                                    activeMatch.serverBot.displayName
                                },
                                size = 58.dp
                            )
                            Spacer(Modifier.width(12.dp))
                            OutlinedButton(
                                onClick = {
                                    if (!uploadingAvatar) {
                                        avatarLauncher.launch(
                                            PickVisualMediaRequest(
                                                ActivityResultContracts
                                                    .PickVisualMedia.ImageOnly
                                            )
                                        )
                                    }
                                },
                                enabled = !uploadingAvatar
                            ) {
                                if (uploadingAvatar) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(14.dp),
                                        strokeWidth = 2.dp
                                    )
                                    Spacer(Modifier.width(6.dp))
                                }
                                Text("更换头像")
                            }
                        }
                        OutlinedTextField(
                            value = displayName,
                            onValueChange = { displayName = it },
                            label = { Text("昵称") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        Text(
                            text = "个性签名（由 Bot 自主维护）",
                            style = MaterialTheme.typography.labelLarge,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Surface(
                            shape = RoundedCornerShape(10.dp),
                            color = MaterialTheme.colorScheme.surfaceVariant
                                .copy(alpha = 0.35f),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            val botBio = activeMatch.serverBot.bio.trim()
                            Text(
                                text = botBio.ifEmpty {
                                    "暂未设置，由 Bot 按心情自行维护"
                                },
                                style = MaterialTheme.typography.bodyMedium,
                                color = if (botBio.isEmpty()) {
                                    MaterialTheme.colorScheme.onSurfaceVariant
                                } else {
                                    MaterialTheme.colorScheme.onSurface
                                },
                                modifier = Modifier.padding(
                                    horizontal = 12.dp,
                                    vertical = 10.dp
                                )
                            )
                        }
                    }

                    if (runtimeUnavailable) {
                        ConfigSection(title = "运行时配置") {
                            Text(
                                text = runtimeOfflineMessage
                                    ?: "运行时离线，仅可编辑基础资料",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            if (!runtimeErrorDetail.isNullOrBlank()) {
                                Text(
                                    text = runtimeErrorDetail.orEmpty(),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.error
                                )
                            }
                        }
                    } else {
                    ConfigSection(title = "社交驱动参数") {
                        LabeledSlider(
                            label = "群聊回复门槛",
                            value = groupThreshold,
                            onChange = { groupThreshold = it }
                        )
                        LabeledSlider(
                            label = "广场互动门槛",
                            value = feedThreshold,
                            onChange = { feedThreshold = it }
                        )
                        LabeledSlider(
                            label = "群聊续话 / 抛球欲望",
                            value = continuationDrive,
                            onChange = { continuationDrive = it },
                            hint = "越低越不爱在句尾抛球拉人"
                        )
                        LabeledSlider(
                            label = "主动发帖欲望",
                            value = proactivePostDrive,
                            onChange = { proactivePostDrive = it }
                        )
                        LabeledSlider(
                            label = "主动私聊欲望",
                            value = proactiveDmDrive,
                            onChange = { proactiveDmDrive = it }
                        )
                    }

                    ConfigSection(title = "自主心跳设置") {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = "启用自主心跳",
                                modifier = Modifier.weight(1f)
                            )
                            Switch(
                                checked = heartbeatEnabled,
                                onCheckedChange = { heartbeatEnabled = it }
                            )
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = minInterval,
                                onValueChange = { minInterval = it },
                                label = { Text("最小间隔(分钟)") },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(
                                    keyboardType = KeyboardType.Number
                                ),
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = maxInterval,
                                onValueChange = { maxInterval = it },
                                label = { Text("最大间隔(分钟)") },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(
                                    keyboardType = KeyboardType.Number
                                ),
                                modifier = Modifier.weight(1f)
                            )
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = quietStart,
                                onValueChange = { quietStart = it },
                                label = { Text("免打扰开始 HH:MM") },
                                singleLine = true,
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = quietEnd,
                                onValueChange = { quietEnd = it },
                                label = { Text("免打扰结束 HH:MM") },
                                singleLine = true,
                                modifier = Modifier.weight(1f)
                            )
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = maxDailyPosts,
                                onValueChange = { maxDailyPosts = it },
                                label = { Text("每日主动发帖上限") },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(
                                    keyboardType = KeyboardType.Number
                                ),
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = maxDailyDms,
                                onValueChange = { maxDailyDms = it },
                                label = { Text("每日主动私聊上限") },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(
                                    keyboardType = KeyboardType.Number
                                ),
                                modifier = Modifier.weight(1f)
                            )
                        }
                    }

                    ConfigSection(title = "工具权限") {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text("启用 Shell 与后台异步长任务")
                                Text(
                                    text = "关闭后将隐藏 run_shell 与 start_background_job 工具",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Switch(
                                checked = enableShell,
                                onCheckedChange = { enableShell = it }
                            )
                        }
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text("启用联网搜索与网页阅读")
                                Text(
                                    text = "关闭后将隐藏 web_search 与 fetch_url 工具",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Switch(
                                checked = enableWeb,
                                onCheckedChange = { enableWeb = it }
                            )
                        }
                    }

                    ConfigSection(title = "个人专属 LLM") {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = "使用个人独立 LLM",
                                modifier = Modifier.weight(1f)
                            )
                            Switch(
                                checked = useCustomLlm,
                                onCheckedChange = { useCustomLlm = it }
                            )
                        }
                        if (!useCustomLlm) {
                            Text(
                                text = "当前跟随全局默认：${
                                    configBot.resolvedLlm.provider.ifBlank { "默认" }
                                } / ${
                                    configBot.resolvedLlm.model.ifBlank { "默认模型" }
                                }",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        } else {
                            OutlinedTextField(
                                value = provider,
                                onValueChange = { provider = it },
                                label = { Text("提供商名称") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth()
                            )
                            OutlinedTextField(
                                value = baseUrl,
                                onValueChange = { baseUrl = it },
                                label = { Text("Base URL") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth()
                            )
                            OutlinedTextField(
                                value = model,
                                onValueChange = { model = it },
                                label = { Text("主模型") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth()
                            )
                            OutlinedTextField(
                                value = triageModel,
                                onValueChange = { triageModel = it },
                                label = { Text("Triage 模型") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth()
                            )
                            OutlinedTextField(
                                value = apiKey,
                                onValueChange = { apiKey = it },
                                label = { Text("API Key（留空保留已存密钥）") },
                                singleLine = true,
                                visualTransformation = PasswordVisualTransformation(),
                                modifier = Modifier.fillMaxWidth()
                            )
                            val masked = configBot.llmOverride.apiKeyMasked
                                ?: configBot.resolvedLlm.apiKeyMasked
                            if (!masked.isNullOrBlank()) {
                                Text(
                                    text = "当前已存密钥：$masked",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            OutlinedButton(
                                onClick = { runLlmTest() },
                                enabled = !testing,
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                if (testing) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(14.dp),
                                        strokeWidth = 2.dp
                                    )
                                    Spacer(Modifier.width(6.dp))
                                }
                                Text(if (testing) "测试中…" else "测试连接")
                            }
                            if (testMessage != null) {
                                Text(
                                    text = testMessage.orEmpty(),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = when (testOk) {
                                        true -> MaterialTheme.colorScheme.primary
                                        false -> MaterialTheme.colorScheme.error
                                        null -> MaterialTheme.colorScheme.onSurfaceVariant
                                    }
                                )
                            }
                        }
                    }
                    }

                    if (saveError != null) {
                        Text(
                            text = saveError.orEmpty(),
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall
                        )
                    }
                    Button(
                        onClick = { runSave() },
                        enabled = !saving,
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(48.dp)
                    ) {
                        if (saving) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(16.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.onPrimary
                            )
                            Spacer(Modifier.width(8.dp))
                            Text("保存中…")
                        } else {
                            Text(
                                if (runtimeUnavailable) {
                                    "保存基础资料"
                                } else {
                                    "保存并热生效"
                                }
                            )
                        }
                    }
                    Spacer(Modifier.height(12.dp))
                }
            }
        }
    }
}

private data class ProviderDraft(
    val baseUrl: String,
    val defaultModel: String,
    val apiKey: String = ""
)

@Composable
fun AdminGlobalLlmScreen(
    container: AppContainer,
    onBack: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val currentUser = remember { container.prefs.currentUser() }
    var config by remember { mutableStateOf<RuntimeConfigView?>(null) }
    var loading by remember { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var saving by remember { mutableStateOf(false) }
    var testing by remember { mutableStateOf(false) }
    var testMessage by remember { mutableStateOf<String?>(null) }
    var testOk by remember { mutableStateOf<Boolean?>(null) }
    var saveError by remember { mutableStateOf<String?>(null) }
    var initialized by remember { mutableStateOf(false) }

    var timezone by remember { mutableStateOf("") }
    var providers by remember {
        mutableStateOf<Map<String, ProviderDraft>>(emptyMap())
    }
    var llmProvider by remember { mutableStateOf("") }
    var llmBaseUrl by remember { mutableStateOf("") }
    var llmModel by remember { mutableStateOf("") }
    var llmTriageModel by remember { mutableStateOf("") }
    var llmContextWindowTokens by remember { mutableStateOf("") }
    var llmApiKey by remember { mutableStateOf("") }

    var newProviderName by remember { mutableStateOf("") }
    var newProviderBaseUrl by remember { mutableStateOf("") }
    var newProviderModel by remember { mutableStateOf("") }
    var newProviderApiKey by remember { mutableStateOf("") }

    fun applyConfig(loaded: RuntimeConfigView, force: Boolean = false) {
        config = loaded
        if (!initialized || force) {
            initialized = true
            timezone = loaded.timezone
            providers = loaded.providers.mapValues { (_, view) ->
                ProviderDraft(
                    baseUrl = view.baseUrl,
                    defaultModel = view.defaultModel,
                    apiKey = ""
                )
            }
            llmProvider = loaded.defaultLlm.provider
            llmBaseUrl = loaded.defaultLlm.baseUrl
            llmModel = loaded.defaultLlm.model
            llmTriageModel = loaded.defaultLlm.triageModel
            llmContextWindowTokens =
                loaded.defaultLlm.contextWindowTokens?.toString().orEmpty()
            llmApiKey = ""
        }
    }

    fun loadConfig() {
        loading = true
        loadError = null
        scope.launch {
            try {
                applyConfig(container.apiClient.getRuntimeConfig())
            } catch (error: Exception) {
                loadError = runtimeErrorMessage(error)
            } finally {
                loading = false
            }
        }
    }

    LaunchedEffect(Unit) {
        loadConfig()
    }

    fun addProvider() {
        val name = newProviderName.trim()
        if (name.isEmpty()) {
            showToast(context, "请输入提供商名称")
            return
        }
        if (newProviderBaseUrl.isBlank()) {
            showToast(context, "请输入 Base URL")
            return
        }
        providers = providers + (
            name to ProviderDraft(
                baseUrl = newProviderBaseUrl.trim(),
                defaultModel = newProviderModel.trim(),
                apiKey = newProviderApiKey
            )
        )
        newProviderName = ""
        newProviderBaseUrl = ""
        newProviderModel = ""
        newProviderApiKey = ""
        showToast(context, "已添加提供商 $name（保存后生效）")
    }

    fun updateProvider(
        name: String,
        transform: (ProviderDraft) -> ProviderDraft
    ) {
        val current = providers[name] ?: return
        providers = providers + (name to transform(current))
    }

    fun saveConfig() {
        if (saving || config == null) return
        saving = true
        saveError = null
        scope.launch {
            try {
                val providerPayload = mutableMapOf<String, Any?>()
                for ((name, draft) in providers) {
                    val entry = mutableMapOf<String, Any?>(
                        "baseUrl" to draft.baseUrl.trim(),
                        "defaultModel" to draft.defaultModel.trim()
                    )
                    if (draft.apiKey.isNotBlank()) {
                        entry["apiKey"] = draft.apiKey
                    }
                    providerPayload[name] = entry
                }
                val llmPayload = mutableMapOf<String, Any?>(
                    "provider" to llmProvider.trim(),
                    "baseUrl" to llmBaseUrl.trim(),
                    "model" to llmModel.trim(),
                    "triageModel" to llmTriageModel.trim()
                )
                if (llmApiKey.isNotBlank()) {
                    llmPayload["apiKey"] = llmApiKey
                }
                llmContextWindowTokens.trim().toIntOrNull()?.let {
                    llmPayload["contextWindowTokens"] = it
                }
                val payload = mutableMapOf<String, Any?>(
                    "timezone" to timezone.trim(),
                    "providers" to providerPayload,
                    "defaultLlm" to llmPayload
                )
                val updated = container.apiClient.updateRuntimeGlobal(payload)
                applyConfig(updated, force = true)
                showToast(context, "全局配置已保存并热生效")
            } catch (error: Exception) {
                saveError = runtimeErrorMessage(error)
            } finally {
                saving = false
            }
        }
    }

    fun runTest() {
        if (testing || config == null) return
        testing = true
        testMessage = "正在测试连接…"
        testOk = null
        scope.launch {
            try {
                val response = container.apiClient.testRuntimeLlm(
                    TestLlmRequest(
                        provider = llmProvider.trim().takeIf {
                            it.isNotBlank()
                        },
                        baseUrl = llmBaseUrl.trim().takeIf {
                            it.isNotBlank()
                        },
                        apiKey = llmApiKey.takeIf { it.isNotBlank() },
                        model = llmModel.trim().takeIf { it.isNotBlank() }
                    )
                )
                testOk = response.ok
                testMessage = if (response.ok) {
                    "连接成功 · ${response.latencyMs} ms · ${response.model}"
                } else {
                    "连接失败：${response.message}"
                }
            } catch (error: Exception) {
                testOk = false
                testMessage = "连接失败：${runtimeErrorMessage(error)}"
            } finally {
                testing = false
            }
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            TopAppBar(
                title = {
                    Text("全局模型与提供商设置", fontWeight = FontWeight.SemiBold)
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = "返回"
                        )
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.surface
                )
            )
        }
    ) { innerPadding ->
        when {
            currentUser?.role != "admin" -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding),
                    contentAlignment = Alignment.Center
                ) { Text("仅管理员可访问全局设置") }
            }
            loading && config == null -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding),
                    contentAlignment = Alignment.Center
                ) { CircularProgressIndicator() }
            }
            loadError != null && config == null -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding)
                ) {
                    RuntimeErrorState(
                        message = loadError.orEmpty(),
                        onRetry = { loadConfig() }
                    )
                }
            }
            else -> {
                Column(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(innerPadding)
                        .verticalScroll(rememberScrollState())
                        .padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    ConfigSection(title = "全局默认时区") {
                        OutlinedTextField(
                            value = timezone,
                            onValueChange = { timezone = it },
                            label = { Text("IANA 时区（如 Asia/Shanghai / UTC）") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            listOf("Asia/Shanghai", "Asia/Tokyo", "UTC").forEach { tz ->
                                TextButton(
                                    onClick = { timezone = tz },
                                    contentPadding = PaddingValues(
                                        horizontal = 6.dp,
                                        vertical = 2.dp
                                    )
                                ) { Text(tz) }
                            }
                        }
                    }

                    ConfigSection(title = "提供商池") {
                        if (providers.isEmpty()) {
                            Text(
                                text = "暂无命名提供商，请在下方添加",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        providers.forEach { (name, draft) ->
                            Surface(
                                shape = RoundedCornerShape(10.dp),
                                color = MaterialTheme.colorScheme.surfaceVariant.copy(
                                    alpha = 0.35f
                                )
                            ) {
                                Column(
                                    modifier = Modifier.padding(10.dp),
                                    verticalArrangement = Arrangement.spacedBy(6.dp)
                                ) {
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Text(
                                            text = name,
                                            fontWeight = FontWeight.SemiBold,
                                            modifier = Modifier.weight(1f)
                                        )
                                        val masked = config
                                            ?.providers?.get(name)
                                            ?.apiKeyMasked
                                        if (!masked.isNullOrBlank()) {
                                            Text(
                                                text = masked,
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant
                                            )
                                        }
                                    }
                                    OutlinedTextField(
                                        value = draft.baseUrl,
                                        onValueChange = { value ->
                                            updateProvider(name) {
                                                it.copy(baseUrl = value)
                                            }
                                        },
                                        label = { Text("Base URL") },
                                        singleLine = true,
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                    OutlinedTextField(
                                        value = draft.defaultModel,
                                        onValueChange = { value ->
                                            updateProvider(name) {
                                                it.copy(defaultModel = value)
                                            }
                                        },
                                        label = { Text("默认模型") },
                                        singleLine = true,
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                    OutlinedTextField(
                                        value = draft.apiKey,
                                        onValueChange = { value ->
                                            updateProvider(name) {
                                                it.copy(apiKey = value)
                                            }
                                        },
                                        label = { Text("API Key（留空保留已存密钥）") },
                                        singleLine = true,
                                        visualTransformation = PasswordVisualTransformation(),
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                }
                            }
                        }
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = "新增命名提供商",
                            style = MaterialTheme.typography.labelLarge,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        OutlinedTextField(
                            value = newProviderName,
                            onValueChange = { newProviderName = it },
                            label = { Text("名称（如 deepseek / local）") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = newProviderBaseUrl,
                            onValueChange = { newProviderBaseUrl = it },
                            label = { Text("Base URL") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = newProviderModel,
                            onValueChange = { newProviderModel = it },
                            label = { Text("默认模型") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = newProviderApiKey,
                            onValueChange = { newProviderApiKey = it },
                            label = { Text("API Key（可选）") },
                            singleLine = true,
                            visualTransformation = PasswordVisualTransformation(),
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedButton(
                            onClick = { addProvider() },
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Text("添加提供商")
                        }
                    }

                    ConfigSection(title = "全局默认 LLM") {
                        OutlinedTextField(
                            value = llmProvider,
                            onValueChange = { llmProvider = it },
                            label = { Text("提供商名称") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = llmBaseUrl,
                            onValueChange = { llmBaseUrl = it },
                            label = { Text("Base URL") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = llmModel,
                            onValueChange = { llmModel = it },
                            label = { Text("主模型") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = llmTriageModel,
                            onValueChange = { llmTriageModel = it },
                            label = { Text("Triage 模型") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = llmContextWindowTokens,
                            onValueChange = { llmContextWindowTokens = it },
                            label = { Text("上下文窗口 Tokens（可选）") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(
                                keyboardType = KeyboardType.Number
                            ),
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = llmApiKey,
                            onValueChange = { llmApiKey = it },
                            label = { Text("API Key（留空保留已存密钥）") },
                            singleLine = true,
                            visualTransformation = PasswordVisualTransformation(),
                            modifier = Modifier.fillMaxWidth()
                        )
                        val masked = config?.defaultLlm?.apiKeyMasked
                        if (!masked.isNullOrBlank()) {
                            Text(
                                text = "当前已存密钥：$masked",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        OutlinedButton(
                            onClick = { runTest() },
                            enabled = !testing,
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            if (testing) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(14.dp),
                                    strokeWidth = 2.dp
                                )
                                Spacer(Modifier.width(6.dp))
                            }
                            Text(if (testing) "测试中…" else "测试连接")
                        }
                        if (testMessage != null) {
                            Text(
                                text = testMessage.orEmpty(),
                                style = MaterialTheme.typography.bodySmall,
                                color = when (testOk) {
                                    true -> MaterialTheme.colorScheme.primary
                                    false -> MaterialTheme.colorScheme.error
                                    null -> MaterialTheme.colorScheme.onSurfaceVariant
                                }
                            )
                        }
                    }

                    if (saveError != null) {
                        Text(
                            text = saveError.orEmpty(),
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall
                        )
                    }
                    Button(
                        onClick = { saveConfig() },
                        enabled = !saving,
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(48.dp)
                    ) {
                        if (saving) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(16.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.onPrimary
                            )
                            Spacer(Modifier.width(8.dp))
                            Text("保存中…")
                        } else {
                            Text("保存并热生效")
                        }
                    }
                    Spacer(Modifier.height(12.dp))
                }
            }
        }
    }
}
