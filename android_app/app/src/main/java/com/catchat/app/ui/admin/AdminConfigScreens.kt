@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.admin
import com.catchat.app.ui.common.localizedApiErrorMessage
import com.catchat.app.R
import androidx.compose.ui.res.stringResource
import android.content.Context

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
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
import androidx.compose.material3.RadioButton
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.data.remote.AdminUpdateBotRequest
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.BotProfile
import com.catchat.app.data.remote.HeartbeatConfigView
import com.catchat.app.data.remote.LlmConfigUpdate
import com.catchat.app.data.remote.ProviderConfigView
import com.catchat.app.data.remote.RuntimeBotConfigView
import com.catchat.app.data.remote.RuntimeConfigView
import com.catchat.app.data.remote.SocialDriveView
import com.catchat.app.data.remote.TestLlmRequest
import com.catchat.app.data.remote.UpdateBotRuntimeRequest
import com.catchat.app.data.repo.MediaFileNames
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.copyUriToTempImageFile
import com.catchat.app.ui.common.showToast
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private fun runtimeErrorMessage(context: Context, error: Throwable): String {
    if (error is ApiException) {
        if (error.statusCode == 503 || error.code == "RUNTIME_OFFLINE") {
            return context.getString(R.string.admin_runtime_offline_gateway)
        }
        return error.message.ifBlank {
            context.getString(R.string.admin_request_failed_code, error.statusCode)
        }
    }
    return error.message?.takeIf { it.isNotBlank() }
        ?: context.getString(R.string.admin_net_error)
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
            Button(onClick = onRetry) { Text(stringResource(R.string.common_retry)) }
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
    var runtimeConfig by remember { mutableStateOf<RuntimeConfigView?>(null) }
    var useCustomLlm by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.useCustomLlm ?: false)
    }
    var provider by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.llmOverride?.provider.orEmpty())
    }
    var model by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.llmOverride?.model.orEmpty())
    }
    var triageModel by remember(runtimeKey) {
        mutableStateOf(runtimeBot?.llmOverride?.triageModel.orEmpty())
    }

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
                serverError = runtimeErrorMessage(context, error)
                null
            }
            val loadedRuntimeConfig = try {
                container.apiClient.getRuntimeConfig()
            } catch (error: Exception) {
                runtimeError = runtimeErrorMessage(context, error)
                null
            }
            runtimeConfig = loadedRuntimeConfig
            if (serverBots == null) {
                loadError = serverError ?: context.getString(R.string.admin_bot_profile_load_failed)
                loading = false
                return@launch
            }
            val matched = matchServerAndRuntimeBot(
                serverBots = serverBots,
                runtimeBots = loadedRuntimeConfig?.bots.orEmpty(),
                routeBotId = botId
            )
            if (matched == null) {
                loadError = context.getString(R.string.admin_bot_config_missing)
                loading = false
                return@launch
            }
            match = matched
            runtimeOfflineMessage = when {
                loadedRuntimeConfig == null -> context.getString(R.string.admin_runtime_offline_edit)
                matched.runtimeBot == null ->
                    context.getString(R.string.admin_runtime_no_config)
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
                        showToast(context, context.getString(R.string.drawer_image_read_failed))
                    } else {
                        val updatedBot = container.apiClient.adminUpdateBot(
                            target.serverBotId,
                            AdminUpdateBotRequest(avatarUploadId = uploadId)
                        )
                        match = target.copy(serverBot = updatedBot)
                        showToast(context, context.getString(R.string.drawer_avatar_updated))
                    }
                } catch (error: Exception) {
                    showToast(
                        context,
                        context.getString(R.string.drawer_avatar_failed, runtimeErrorMessage(context, error))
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
            saveError = context.getString(R.string.drawer_nickname_empty)
            return
        }
        val parsedMinInterval = minInterval.trim().toIntOrNull()
        val parsedMaxInterval = maxInterval.trim().toIntOrNull()
        val parsedMaxPosts = maxDailyPosts.trim().toIntOrNull()
        val parsedMaxDms = maxDailyDms.trim().toIntOrNull()
        if (currentMatch.runtimeBot != null) {
            if (useCustomLlm && provider.isBlank()) {
                saveError = context.getString(R.string.admin_select_provider_required)
                return
            }
            if (parsedMinInterval == null || parsedMinInterval < 1) {
                saveError = context.getString(R.string.admin_err_min_interval)
                return
            }
            if (parsedMaxInterval == null || parsedMaxInterval < parsedMinInterval) {
                saveError = context.getString(R.string.admin_err_max_interval)
                return
            }
            if (parsedMaxPosts == null || parsedMaxPosts < 0) {
                saveError = context.getString(R.string.admin_err_daily_post_limit)
                return
            }
            if (parsedMaxDms == null || parsedMaxDms < 0) {
                saveError = context.getString(R.string.admin_err_daily_dm_limit)
                return
            }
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
                                    minIntervalMinutes = parsedMinInterval!!,
                                    maxIntervalMinutes = parsedMaxInterval!!,
                                    quietHoursStart = quietStart.trim(),
                                    quietHoursEnd = quietEnd.trim(),
                                    maxDailyProactivePosts = parsedMaxPosts!!,
                                    maxDailyProactiveDms = parsedMaxDms!!
                                ),
                                enableShell = enableShell,
                                enableWeb = enableWeb
                            )
                        )
                        runtimeConfig = updated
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
                        showToast(context, context.getString(R.string.admin_saved_live))
                    } catch (error: Exception) {
                        if (
                            error is ApiException &&
                            (
                                error.statusCode == 503 ||
                                    error.code == "RUNTIME_OFFLINE"
                                )
                        ) {
                            runtimeOfflineMessage =
                                context.getString(R.string.admin_runtime_offline_edit)
                        }
                        saveError =
                            "基础资料已保存，运行时配置更新失败：${
                                runtimeErrorMessage(context, error)
                            }"
                    }
                } else {
                    showToast(
                        context,
                        context.getString(R.string.admin_saved_runtime_offline)
                    )
                }
            } catch (error: Exception) {
                saveError = runtimeErrorMessage(context, error)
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
        testMessage = context.getString(R.string.admin_test_connecting)
        testOk = null
        scope.launch {
            try {
                val response = container.apiClient.testRuntimeLlm(
                    TestLlmRequest(
                        provider = provider.trim().takeIf { it.isNotBlank() },
                        model = model.trim().takeIf { it.isNotBlank() },
                        fallbackBotId = currentMatch.accountId
                    )
                )
                testOk = response.ok
                testMessage = if (response.ok) {
                    context.getString(R.string.admin_test_success, response.latencyMs, response.model)
                } else {
                    context.getString(R.string.admin_test_failed, response.message)
                }
            } catch (error: Exception) {
                testOk = false
                testMessage = context.getString(R.string.admin_test_failed, runtimeErrorMessage(context, error))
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
                        text = context.getString(R.string.admin_edit_bot, match?.serverBot?.displayName?.takeIf { it.isNotBlank() }?.let { " · $it" }.orEmpty()),
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = context.getString(R.string.common_back)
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
                    Text(context.getString(R.string.admin_only_admin_bot))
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
                        Text(context.getString(R.string.admin_bot_config_missing))
                        TextButton(onClick = { loadConfig() }) {
                            Text(context.getString(R.string.admin_refresh))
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
                    ConfigSection(title = context.getString(R.string.admin_basic_info)) {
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
                                Text(context.getString(R.string.contacts_change_avatar))
                            }
                        }
                        OutlinedTextField(
                            value = displayName,
                            onValueChange = { displayName = it },
                            label = { Text(context.getString(R.string.profile_nickname)) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        Text(
                            text = context.getString(R.string.admin_bot_bio_placeholder),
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
                                    context.getString(R.string.admin_bot_bio_empty)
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
                        ConfigSection(title = context.getString(R.string.admin_runtime_config)) {
                            Text(
                                text = runtimeOfflineMessage
                                    ?: context.getString(R.string.admin_runtime_offline_edit),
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
                    ConfigSection(title = context.getString(R.string.admin_social_drive)) {
                        LabeledSlider(
                            label = context.getString(R.string.admin_group_reply_threshold),
                            value = groupThreshold,
                            onChange = { groupThreshold = it }
                        )
                        LabeledSlider(
                            label = context.getString(R.string.admin_feed_interaction_threshold),
                            value = feedThreshold,
                            onChange = { feedThreshold = it }
                        )
                        LabeledSlider(
                            label = context.getString(R.string.admin_group_continue_desire),
                            value = continuationDrive,
                            onChange = { continuationDrive = it },
                            hint = context.getString(R.string.admin_group_continue_hint)
                        )
                        LabeledSlider(
                            label = context.getString(R.string.admin_proactive_post_desire),
                            value = proactivePostDrive,
                            onChange = { proactivePostDrive = it }
                        )
                        LabeledSlider(
                            label = context.getString(R.string.admin_proactive_dm_desire),
                            value = proactiveDmDrive,
                            onChange = { proactiveDmDrive = it }
                        )
                    }

                    ConfigSection(title = context.getString(R.string.admin_heartbeat_settings)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = context.getString(R.string.admin_enable_heartbeat),
                                modifier = Modifier.weight(1f)
                            )
                            Switch(
                                checked = heartbeatEnabled,
                                onCheckedChange = { heartbeatEnabled = it }
                            )
                        }
                        val minVal = minInterval.trim().toIntOrNull()
                        val maxVal = maxInterval.trim().toIntOrNull()
                        val minInvalid = minVal == null || minVal < 1
                        val maxInvalid = maxVal == null || (minVal != null && maxVal < minVal)
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = minInterval,
                                onValueChange = {
                                    minInterval = it
                                    saveError = null
                                },
                                label = { Text(context.getString(R.string.admin_min_interval)) },
                                isError = minInvalid,
                                supportingText = if (minInvalid) {
                                    { Text(context.getString(R.string.admin_err_min_interval)) }
                                } else {
                                    null
                                },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(
                                    keyboardType = KeyboardType.Number
                                ),
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = maxInterval,
                                onValueChange = {
                                    maxInterval = it
                                    saveError = null
                                },
                                label = { Text(context.getString(R.string.admin_max_interval)) },
                                isError = maxInvalid,
                                supportingText = if (maxInvalid) {
                                    { Text(context.getString(R.string.admin_err_max_interval)) }
                                } else {
                                    null
                                },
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
                                label = { Text(context.getString(R.string.admin_dnd_start)) },
                                singleLine = true,
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = quietEnd,
                                onValueChange = { quietEnd = it },
                                label = { Text(context.getString(R.string.admin_dnd_end)) },
                                singleLine = true,
                                modifier = Modifier.weight(1f)
                            )
                        }
                        val postsVal = maxDailyPosts.trim().toIntOrNull()
                        val dmsVal = maxDailyDms.trim().toIntOrNull()
                        val postsInvalid = postsVal == null || postsVal < 0
                        val dmsInvalid = dmsVal == null || dmsVal < 0
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = maxDailyPosts,
                                onValueChange = {
                                    maxDailyPosts = it
                                    saveError = null
                                },
                                label = { Text(context.getString(R.string.admin_daily_post_limit)) },
                                isError = postsInvalid,
                                supportingText = if (postsInvalid) {
                                    { Text(context.getString(R.string.admin_err_daily_post_limit)) }
                                } else {
                                    null
                                },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(
                                    keyboardType = KeyboardType.Number
                                ),
                                modifier = Modifier.weight(1f)
                            )
                            OutlinedTextField(
                                value = maxDailyDms,
                                onValueChange = {
                                    maxDailyDms = it
                                    saveError = null
                                },
                                label = { Text(context.getString(R.string.admin_daily_dm_limit)) },
                                isError = dmsInvalid,
                                supportingText = if (dmsInvalid) {
                                    { Text(context.getString(R.string.admin_err_daily_dm_limit)) }
                                } else {
                                    null
                                },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(
                                    keyboardType = KeyboardType.Number
                                ),
                                modifier = Modifier.weight(1f)
                            )
                        }
                    }

                    ConfigSection(title = context.getString(R.string.admin_tools_permissions)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(context.getString(R.string.admin_enable_shell))
                                Text(
                                    text = context.getString(R.string.admin_enable_shell_hint),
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
                                Text(context.getString(R.string.admin_enable_web))
                                Text(
                                    text = context.getString(R.string.admin_enable_web_hint),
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

                    ConfigSection(title = context.getString(R.string.admin_personal_llm)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = context.getString(R.string.admin_use_personal_llm),
                                modifier = Modifier.weight(1f)
                            )
                            Switch(
                                checked = useCustomLlm,
                                onCheckedChange = { enabled ->
                                    useCustomLlm = enabled
                                    if (enabled && provider.isBlank()) {
                                        val first = runtimeConfig
                                            ?.providers
                                            ?.keys
                                            ?.firstOrNull()
                                        if (!first.isNullOrBlank()) {
                                            provider = first
                                        }
                                    }
                                }
                            )
                        }
                        val providerPool = runtimeConfig?.providers.orEmpty()
                        if (!useCustomLlm) {
                            Text(
                                text = context.getString(
                                    R.string.admin_follow_global_llm,
                                    configBot.resolvedLlm.provider.ifBlank {
                                        context.getString(R.string.admin_default)
                                    },
                                    configBot.resolvedLlm.model.ifBlank {
                                        context.getString(R.string.admin_default_model)
                                    }
                                ),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        } else {
                            if (providerPool.isEmpty()) {
                                Text(
                                    text = context.getString(
                                        R.string.admin_bot_provider_empty_hint
                                    ),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            } else {
                                Text(
                                    text = context.getString(
                                        R.string.admin_bot_provider_select_hint
                                    ),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                providerPool.forEach { (name, view) ->
                                    ProviderPoolOption(
                                        name = name,
                                        baseUrl = view.baseUrl,
                                        defaultModel = view.defaultModel,
                                        selected = provider.trim() == name,
                                        onClick = {
                                            if (provider.trim() != name) {
                                                if (runtimeBot?.llmOverride?.provider != name) {
                                                    model = view.defaultModel
                                                    triageModel = ""
                                                } else {
                                                    model = runtimeBot.llmOverride.model
                                                    triageModel = runtimeBot.llmOverride.triageModel
                                                }
                                                provider = name
                                                testMessage = null
                                                testOk = null
                                            }
                                        }
                                    )
                                }
                            }
                            OutlinedTextField(
                                value = model,
                                onValueChange = { model = it },
                                label = {
                                    Text(
                                        context.getString(
                                            R.string.admin_primary_model_optional
                                        )
                                    )
                                },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth()
                            )
                            OutlinedTextField(
                                value = triageModel,
                                onValueChange = { triageModel = it },
                                label = {
                                    Text(
                                        context.getString(
                                            R.string.admin_triage_model
                                        )
                                    )
                                },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth()
                            )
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
                                Text(
                                    context.getString(
                                        if (testing) {
                                            R.string.admin_testing_short
                                        } else {
                                            R.string.admin_test_connection
                                        }
                                    )
                                )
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
                            Text(context.getString(R.string.admin_saving))
                        } else {
                            Text(
                                if (runtimeUnavailable) {
                                    context.getString(R.string.admin_save_basic)
                                } else {
                                    context.getString(R.string.admin_save_hot)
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

@Composable
private fun ProviderPoolOption(
    name: String,
    baseUrl: String,
    defaultModel: String,
    selected: Boolean,
    onClick: () -> Unit
) {
    val context = LocalContext.current
    Surface(
        shape = RoundedCornerShape(10.dp),
        color = if (selected) {
            MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.55f)
        } else {
            MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f)
        },
        border = if (selected) {
            BorderStroke(1.dp, MaterialTheme.colorScheme.primary)
        } else {
            null
        },
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            RadioButton(
                selected = selected,
                onClick = onClick
            )
            Spacer(Modifier.width(6.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = name,
                    fontWeight = FontWeight.SemiBold
                )
                if (baseUrl.isNotBlank()) {
                    Text(
                        text = baseUrl,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                if (defaultModel.isNotBlank()) {
                    Text(
                        text = "${context.getString(R.string.admin_default_model)}: $defaultModel",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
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

    var showAddProviderForm by remember { mutableStateOf(false) }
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
            llmBaseUrl = ""
            llmModel = loaded.defaultLlm.model
            llmTriageModel = loaded.defaultLlm.triageModel
            llmContextWindowTokens =
                loaded.defaultLlm.contextWindowTokens?.toString().orEmpty()
            llmApiKey = ""
            if (force) {
                showAddProviderForm = false
            }
        }
    }

    fun loadConfig() {
        loading = true
        loadError = null
        scope.launch {
            try {
                applyConfig(container.apiClient.getRuntimeConfig())
            } catch (error: Exception) {
                loadError = runtimeErrorMessage(context, error)
            } finally {
                loading = false
            }
        }
    }

    LaunchedEffect(Unit) {
        loadConfig()
    }

    fun resetNewProviderForm() {
        newProviderName = ""
        newProviderBaseUrl = ""
        newProviderModel = ""
        newProviderApiKey = ""
    }

    fun addProvider() {
        val name = newProviderName.trim()
        if (name.isEmpty()) {
            showToast(context, context.getString(R.string.admin_enter_provider_name))
            return
        }
        if (newProviderBaseUrl.isBlank()) {
            showToast(context, context.getString(R.string.admin_enter_base_url))
            return
        }
        providers = providers + (
            name to ProviderDraft(
                baseUrl = newProviderBaseUrl.trim(),
                defaultModel = newProviderModel.trim(),
                apiKey = newProviderApiKey
            )
        )
        resetNewProviderForm()
        showAddProviderForm = false
        showToast(context, context.getString(R.string.admin_provider_added, name))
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
                showToast(context, context.getString(R.string.admin_global_saved_live))
            } catch (error: Exception) {
                saveError = runtimeErrorMessage(context, error)
            } finally {
                saving = false
            }
        }
    }

    fun runTest() {
        if (testing || config == null) return
        testing = true
        testMessage = context.getString(R.string.admin_test_connecting)
        testOk = null
        scope.launch {
            try {
                val selectedDraft = providers[llmProvider.trim()]
                val response = container.apiClient.testRuntimeLlm(
                    TestLlmRequest(
                        provider = llmProvider.trim().takeIf {
                            it.isNotBlank()
                        },
                        baseUrl = selectedDraft?.baseUrl?.trim()?.takeIf {
                            it.isNotBlank()
                        },
                        model = llmModel.trim().takeIf { it.isNotBlank() }
                            ?: selectedDraft?.defaultModel?.trim()?.takeIf {
                                it.isNotBlank()
                            },
                        apiKey = selectedDraft?.apiKey?.takeIf {
                            it.isNotBlank()
                        }
                    )
                )
                testOk = response.ok
                testMessage = if (response.ok) {
                    context.getString(R.string.admin_test_success, response.latencyMs, response.model)
                } else {
                    context.getString(R.string.admin_test_failed, response.message)
                }
            } catch (error: Exception) {
                testOk = false
                testMessage = context.getString(R.string.admin_test_failed, runtimeErrorMessage(context, error))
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
                    Text(context.getString(R.string.admin_global_title), fontWeight = FontWeight.SemiBold)
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = context.getString(R.string.common_back)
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
                ) { Text(context.getString(R.string.admin_only_admin_global)) }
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
                    ConfigSection(title = context.getString(R.string.admin_global_timezone)) {
                        OutlinedTextField(
                            value = timezone,
                            onValueChange = { timezone = it },
                            label = { Text(context.getString(R.string.admin_iana_timezone_hint)) },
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

                    ConfigSection(title = context.getString(R.string.admin_global_default_llm)) {
                        if (providers.isEmpty()) {
                            Text(
                                text = context.getString(
                                    R.string.admin_global_provider_empty_hint
                                ),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        } else {
                            Text(
                                text = context.getString(
                                    R.string.admin_provider_pool_select_hint
                                ),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            providers.forEach { (name, draft) ->
                                ProviderPoolOption(
                                    name = name,
                                    baseUrl = draft.baseUrl,
                                    defaultModel = draft.defaultModel,
                                    selected = llmProvider.trim() == name,
                                    onClick = {
                                        if (llmProvider.trim() != name) {
                                            llmProvider = name
                                            llmModel = draft.defaultModel
                                            llmTriageModel = ""
                                            llmBaseUrl = ""
                                            llmApiKey = ""
                                            testMessage = null
                                            testOk = null
                                        }
                                    }
                                )
                            }
                        }
                        OutlinedTextField(
                            value = llmModel,
                            onValueChange = { llmModel = it },
                            label = {
                                Text(
                                    context.getString(
                                        R.string.admin_primary_model_pool_optional
                                    )
                                )
                            },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = llmTriageModel,
                            onValueChange = { llmTriageModel = it },
                            label = { Text(context.getString(R.string.admin_triage_model)) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = llmContextWindowTokens,
                            onValueChange = { llmContextWindowTokens = it },
                            label = { Text(context.getString(R.string.admin_context_tokens)) },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(
                                keyboardType = KeyboardType.Number
                            ),
                            modifier = Modifier.fillMaxWidth()
                        )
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
                            Text(context.getString(if (testing) R.string.admin_testing_short else R.string.admin_test_connection))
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

                    ConfigSection(title = context.getString(R.string.admin_provider_pool)) {
                        if (providers.isEmpty()) {
                            Text(
                                text = context.getString(
                                    R.string.admin_provider_pool_empty_hint
                                ),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        providers.forEach { (name, draft) ->
                            val isGlobalDefault = llmProvider.trim() == name
                            val boundBots = config
                                ?.bots
                                .orEmpty()
                                .filter {
                                    it.useCustomLlm &&
                                        it.llmOverride.provider == name
                                }
                                .map { bot ->
                                    bot.displayName.ifBlank { bot.accountId }
                                }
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
                                        label = { Text(context.getString(R.string.admin_default_model)) },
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
                                        label = { Text(context.getString(R.string.admin_api_key_label)) },
                                        singleLine = true,
                                        visualTransformation = PasswordVisualTransformation(),
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                        verticalAlignment = Alignment.CenterVertically
                                    ) {
                                        if (isGlobalDefault) {
                                            Text(
                                                text = context.getString(
                                                    R.string.admin_provider_global_default_badge
                                                ),
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.primary,
                                                fontWeight = FontWeight.SemiBold
                                            )
                                        }
                                        if (boundBots.isNotEmpty()) {
                                            Text(
                                                text = context.getString(
                                                    R.string.admin_provider_bound_bots,
                                                    boundBots.joinToString(", ")
                                                ),
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant
                                            )
                                        }
                                        if (!isGlobalDefault && boundBots.isEmpty()) {
                                            Text(
                                                text = context.getString(
                                                    R.string.admin_provider_unused
                                                ),
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant
                                            )
                                        }
                                    }
                                }
                            }
                        }
                        OutlinedButton(
                            onClick = { showAddProviderForm = true },
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Text(
                                "+ " + context.getString(
                                    R.string.admin_add_provider
                                )
                            )
                        }
                        if (showAddProviderForm) {
                            Surface(
                                shape = RoundedCornerShape(10.dp),
                                color = MaterialTheme.colorScheme.surfaceVariant.copy(
                                    alpha = 0.35f
                                )
                            ) {
                                Column(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(10.dp),
                                    verticalArrangement = Arrangement.spacedBy(6.dp)
                                ) {
                                    Text(
                                        text = context.getString(
                                            R.string.admin_new_provider
                                        ),
                                        style = MaterialTheme.typography.labelLarge,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                    OutlinedTextField(
                                        value = newProviderName,
                                        onValueChange = { newProviderName = it },
                                        label = {
                                            Text(
                                                context.getString(
                                                    R.string.admin_provider_name_example
                                                )
                                            )
                                        },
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
                                        label = {
                                            Text(
                                                context.getString(
                                                    R.string.admin_default_model
                                                )
                                            )
                                        },
                                        singleLine = true,
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                    OutlinedTextField(
                                        value = newProviderApiKey,
                                        onValueChange = { newProviderApiKey = it },
                                        label = {
                                            Text(
                                                context.getString(
                                                    R.string.admin_api_key_optional
                                                )
                                            )
                                        },
                                        singleLine = true,
                                        visualTransformation = PasswordVisualTransformation(),
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.spacedBy(8.dp)
                                    ) {
                                        TextButton(
                                            onClick = {
                                                resetNewProviderForm()
                                                showAddProviderForm = false
                                            },
                                            modifier = Modifier.weight(1f)
                                        ) {
                                            Text(
                                                context.getString(
                                                    R.string.common_cancel
                                                )
                                            )
                                        }
                                        Button(
                                            onClick = { addProvider() },
                                            modifier = Modifier.weight(1f)
                                        ) {
                                            Text(
                                                context.getString(
                                                    R.string.admin_add_provider
                                                )
                                            )
                                        }
                                    }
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
                            Text(context.getString(R.string.admin_saving))
                        } else {
                            Text(context.getString(R.string.admin_save_hot))
                        }
                    }
                    Spacer(Modifier.height(12.dp))
                }
            }
        }
    }
}
