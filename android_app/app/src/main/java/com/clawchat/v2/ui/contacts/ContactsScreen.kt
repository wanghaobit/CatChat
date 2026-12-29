@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class,
    androidx.compose.foundation.layout.ExperimentalLayoutApi::class
)

package com.clawchat.v2.ui.contacts

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ExitToApp
import androidx.compose.material.icons.filled.CleaningServices
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.clawchat.v2.AppContainer
import com.clawchat.v2.CatChatConnectionService
import com.clawchat.v2.data.remote.ConnectionState
import com.clawchat.v2.data.remote.UserProfile
import com.clawchat.v2.data.repo.MediaFileNames
import com.clawchat.v2.ui.common.FriendItem
import com.clawchat.v2.ui.common.UserAvatar
import com.clawchat.v2.ui.common.buildFriendItems
import com.clawchat.v2.ui.common.copyUriToTempImageFile
import com.clawchat.v2.ui.common.formatByteSize
import com.clawchat.v2.ui.common.formatUnreadCount
import com.clawchat.v2.ui.common.friendKey
import com.clawchat.v2.ui.common.showToast
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private val COMMON_TIMEZONES = listOf(
    "" to "跟随系统",
    "Asia/Shanghai" to "Asia/Shanghai",
    "Asia/Tokyo" to "Asia/Tokyo",
    "Asia/Hong_Kong" to "Asia/Hong_Kong",
    "Asia/Singapore" to "Asia/Singapore",
    "Europe/London" to "Europe/London",
    "America/New_York" to "America/New_York",
    "America/Los_Angeles" to "America/Los_Angeles",
    "UTC" to "UTC"
)

private suspend fun readPickedImage(
    context: android.content.Context,
    uri: android.net.Uri
): Pair<ByteArray, String>? = withContext(Dispatchers.IO) {
    val file = copyUriToTempImageFile(context, uri) ?: return@withContext null
    try {
        val bytes = runCatching { file.readBytes() }.getOrNull() ?: return@withContext null
        bytes to file.name
    } finally {
        runCatching { file.delete() }
    }
}

@Composable
fun ContactsScreen(
    container: AppContainer,
    onOpenChat: (String) -> Unit,
    onLogout: () -> Unit,
    onOpenAdminBot: (String) -> Unit = {},
    onOpenGlobalLlm: () -> Unit = {}
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val connectionState by container.realtimeClient.connectionState.collectAsState()

    var me by remember { mutableStateOf(container.prefs.currentUser()) }
    var cacheSize by remember { mutableStateOf(0L) }
    var clearingCache by remember { mutableStateOf(false) }
    var uploadingAvatar by remember { mutableStateOf(false) }
    var showEditProfile by remember { mutableStateOf(false) }
    var displayNameDraft by remember { mutableStateOf("") }
    var bioDraft by remember { mutableStateOf("") }
    var timezoneDraft by remember { mutableStateOf("") }
    var notificationsEnabled by remember {
        mutableStateOf(container.prefs.notificationsEnabled)
    }
    var keepaliveEnabled by remember {
        mutableStateOf(container.prefs.keepaliveEnabled)
    }
    var savingProfile by remember { mutableStateOf(false) }
    var showLogoutConfirm by remember { mutableStateOf(false) }
    var loggingOut by remember { mutableStateOf(false) }
    var openingFriendKey by remember { mutableStateOf<String?>(null) }
    var updatingBotAvatarId by remember { mutableStateOf<String?>(null) }
    var pendingBotAvatar by remember { mutableStateOf<FriendItem?>(null) }

    val friends = remember(bots, users, me?.id) {
        buildFriendItems(bots, users, me?.id)
    }

    fun refreshCacheSize() {
        scope.launch {
            cacheSize = runCatching {
                container.mediaRepository.computeCacheSizeBytes()
            }.getOrDefault(0L)
        }
    }

    LaunchedEffect(Unit) {
        refreshCacheSize()
        runCatching { container.chatRepository.refreshBotsAndUsers() }
        runCatching { container.authRepository.refreshMe() }
            .getOrNull()
            ?.let { refreshed ->
                me = refreshed
                refreshCacheSize()
            }
    }

    LaunchedEffect(users) {
        container.prefs.currentUser()?.let { stored ->
            if (me == null || stored.id == me?.id) {
                me = stored
            }
        }
    }

    val notificationPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        notificationsEnabled = granted
        container.prefs.notificationsEnabled = granted
        if (!granted) {
            showToast(context, "未授予通知权限，无法在后台提醒新消息")
        }
    }

    fun toggleNotifications(enabled: Boolean) {
        if (!enabled) {
            notificationsEnabled = false
            container.prefs.notificationsEnabled = false
            return
        }
        if (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            notificationPermissionLauncher.launch(
                Manifest.permission.POST_NOTIFICATIONS
            )
        } else {
            notificationsEnabled = true
            container.prefs.notificationsEnabled = true
        }
    }

    fun toggleKeepalive(enabled: Boolean) {
        keepaliveEnabled = enabled
        container.prefs.keepaliveEnabled = enabled
        if (enabled) {
            CatChatConnectionService.start(context)
        } else {
            CatChatConnectionService.stop(context)
        }
    }

    val myAvatarLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickVisualMedia()
    ) { uri ->
        if (uri != null) {
            uploadingAvatar = true
            scope.launch {
                try {
                    val payload = readPickedImage(context, uri)
                    if (payload == null) {
                        showToast(context, "读取图片失败")
                    } else {
                        val updated = container.authRepository.uploadAndUpdateAvatar(
                            bytes = payload.first,
                            filename = payload.second,
                            mimeType = MediaFileNames.mimeTypeFor(payload.second)
                        )
                        me = updated
                        showToast(context, "头像已更新")
                        runCatching { container.chatRepository.refreshBotsAndUsers() }
                    }
                } catch (error: Exception) {
                    showToast(context, "头像更新失败：${error.message ?: "请检查网络"}")
                } finally {
                    uploadingAvatar = false
                }
            }
        }
    }

    val botAvatarLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickVisualMedia()
    ) { uri ->
        val target = pendingBotAvatar
        pendingBotAvatar = null
        if (uri != null && target != null) {
            updatingBotAvatarId = target.id
            scope.launch {
                try {
                    val payload = readPickedImage(context, uri)
                    if (payload == null) {
                        showToast(context, "读取图片失败")
                    } else {
                        val attachment = container.apiClient.upload(
                            kind = "image",
                            filename = payload.second,
                            bytes = payload.first,
                            contentType = MediaFileNames.mimeTypeFor(payload.second)
                        )
                        val updated = container.chatRepository.updateBotAvatar(
                            target.id,
                            attachment.id
                        )
                        showToast(
                            context,
                            "已更新 ${updated.displayName.ifBlank { target.displayName }} 的头像"
                        )
                    }
                } catch (error: Exception) {
                    showToast(context, "头像更新失败：${error.message ?: "请检查网络"}")
                } finally {
                    updatingBotAvatarId = null
                }
            }
        }
    }

    DisposableEffect(Unit) {
        onDispose {
            // Ensure pending picker state doesn't leak across screens.
            pendingBotAvatar = null
        }
    }

    fun openDirectChat(friend: FriendItem) {
        if (openingFriendKey != null) return
        val key = friendKey(friend)
        openingFriendKey = key
        scope.launch {
            try {
                val conversation = container.chatRepository.openDirectConversation(
                    userId = friend.id.takeIf { friend.type == "user" },
                    botId = friend.id.takeIf { friend.type == "bot" }
                )
                onOpenChat(conversation.id)
            } catch (error: Exception) {
                showToast(context, "打开聊天失败：${error.message ?: "请检查网络"}")
            } finally {
                openingFriendKey = null
            }
        }
    }

    fun clearCache() {
        if (clearingCache) return
        clearingCache = true
        scope.launch {
            try {
                val before = runCatching {
                    container.mediaRepository.computeCacheSizeBytes()
                }.getOrDefault(0L)
                val keepPaths = runCatching {
                    container.chatRepository.pendingOutgoingMediaPaths()
                }.getOrDefault(emptySet())
                container.mediaRepository.clearMediaCache(keepPaths)
                container.imageLoader.memoryCache?.clear()
                val after = runCatching {
                    container.mediaRepository.computeCacheSizeBytes()
                }.getOrDefault(0L)
                cacheSize = after
                val freed = (before - after).coerceAtLeast(0L)
                showToast(
                    context,
                    if (freed > 0L) {
                        "已清理 ${formatByteSize(freed)} 缓存"
                    } else {
                        "没有可清理的缓存（待发送图片已保留）"
                    }
                )
            } catch (error: Exception) {
                showToast(context, "清理失败：${error.message ?: "未知错误"}")
            } finally {
                clearingCache = false
            }
        }
    }

    val wsLabel = when (connectionState) {
        ConnectionState.CONNECTED -> "已连接"
        ConnectionState.CONNECTING -> "连接中…"
        ConnectionState.RECONNECTING -> "重连中…"
        ConnectionState.DISCONNECTED -> "未连接"
    }
    val wsColor = when (connectionState) {
        ConnectionState.CONNECTED -> Color(0xFF34C759)
        ConnectionState.CONNECTING, ConnectionState.RECONNECTING ->
            MaterialTheme.colorScheme.primary
        ConnectionState.DISCONNECTED -> MaterialTheme.colorScheme.error
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("好友", fontWeight = FontWeight.Bold)
                        Text(
                            text = "好友与我的",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.background
                )
            )
        }
    ) { innerPadding ->
        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding),
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            item(key = "my_profile") {
                Surface(
                    shape = RoundedCornerShape(18.dp),
                    color = MaterialTheme.colorScheme.surface,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Column(modifier = Modifier.padding(16.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Box(
                                modifier = Modifier
                                    .clip(CircleShape)
                                    .clickable(enabled = !uploadingAvatar) {
                                        myAvatarLauncher.launch(
                                            PickVisualMediaRequest(
                                                ActivityResultContracts.PickVisualMedia.ImageOnly
                                            )
                                        )
                                    },
                                contentAlignment = Alignment.Center
                            ) {
                                UserAvatar(
                                    url = me?.avatarUrl,
                                    displayName = me?.displayName?.ifBlank { "我" } ?: "我",
                                    size = 68.dp
                                )
                                if (uploadingAvatar) {
                                    Box(
                                        modifier = Modifier
                                            .size(68.dp)
                                            .clip(CircleShape)
                                            .background(Color.Black.copy(alpha = 0.35f)),
                                        contentAlignment = Alignment.Center
                                    ) {
                                        CircularProgressIndicator(
                                            modifier = Modifier.size(24.dp),
                                            strokeWidth = 2.dp,
                                            color = Color.White
                                        )
                                    }
                                }
                            }
                            Spacer(Modifier.width(14.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(
                                        text = me?.displayName?.ifBlank { "我" } ?: "我",
                                        style = MaterialTheme.typography.titleMedium,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f, fill = false)
                                    )
                                    IconButton(
                                        onClick = {
                                            displayNameDraft = me?.displayName.orEmpty()
                                            bioDraft = me?.bio.orEmpty()
                                            timezoneDraft = me?.timezone.orEmpty()
                                            showEditProfile = true
                                        },
                                        modifier = Modifier.size(32.dp)
                                    ) {
                                        Icon(
                                            imageVector = Icons.Filled.Edit,
                                            contentDescription = "编辑资料",
                                            modifier = Modifier.size(16.dp),
                                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                                        )
                                    }
                                }
                                Text(
                                    text = me?.bio?.takeIf { it.isNotBlank() }
                                        ?: "还没有个性签名，点编辑写一句吧",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                Spacer(Modifier.size(2.dp))
                                Text(
                                    text = "时区：${
                                        me?.timezone?.takeIf { it.isNotBlank() }
                                            ?: "跟随系统"
                                    } · 点击头像更换 · 当前账号 ${me?.username ?: ""}",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.primary
                                )
                            }
                        }
                        Spacer(Modifier.size(12.dp))
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        Spacer(Modifier.size(12.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(
                                imageVector = Icons.Filled.Settings,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "当前服务器",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Text(
                                    text = container.prefs.serverUrl,
                                    style = MaterialTheme.typography.bodySmall,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Box(
                                    modifier = Modifier
                                        .size(8.dp)
                                        .clip(CircleShape)
                                        .background(wsColor)
                                )
                                Spacer(Modifier.width(5.dp))
                                Text(
                                    text = wsLabel,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = wsColor
                                )
                            }
                        }
                        Spacer(Modifier.size(10.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(
                                imageVector = Icons.Filled.CleaningServices,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "本地媒体缓存",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Text(
                                    text = formatByteSize(cacheSize),
                                    style = MaterialTheme.typography.bodySmall
                                )
                            }
                            TextButton(
                                onClick = { clearCache() },
                                enabled = !clearingCache
                            ) {
                                if (clearingCache) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(14.dp),
                                        strokeWidth = 2.dp
                                    )
                                    Spacer(Modifier.width(6.dp))
                                }
                                Text("清理")
                            }
                        }
                        Spacer(Modifier.size(10.dp))
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        Spacer(Modifier.size(10.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(
                                imageVector = Icons.Filled.Notifications,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "后台新消息通知",
                                    style = MaterialTheme.typography.bodyMedium
                                )
                                Text(
                                    text = "App 在后台或未打开会话时接收系统提醒",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Switch(
                                checked = notificationsEnabled,
                                onCheckedChange = { toggleNotifications(it) }
                            )
                        }
                        Spacer(Modifier.size(6.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(
                                imageVector = Icons.Filled.Shield,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = "后台常驻连接保活",
                                    style = MaterialTheme.typography.bodyMedium
                                )
                                Text(
                                    text = "低打扰前台服务，保持与 Bot 的实时连接",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Switch(
                                checked = keepaliveEnabled,
                                onCheckedChange = { toggleKeepalive(it) }
                            )
                        }
                        if (me?.role == "admin") {
                            Spacer(Modifier.size(10.dp))
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            Spacer(Modifier.size(10.dp))
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable { onOpenGlobalLlm() }
                                    .padding(vertical = 4.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Icon(
                                    imageVector = Icons.Filled.Tune,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.primary,
                                    modifier = Modifier.size(18.dp)
                                )
                                Spacer(Modifier.width(10.dp))
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = "全局模型与提供商设置",
                                        style = MaterialTheme.typography.bodyMedium,
                                        fontWeight = FontWeight.Medium
                                    )
                                    Text(
                                        text = "管理员专属：全局时区、提供商池与默认 LLM",
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                                Text(
                                    text = "进入",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.primary
                                )
                            }
                        }
                        Spacer(Modifier.size(10.dp))
                        OutlinedButton(
                            onClick = { showLogoutConfirm = true },
                            colors = ButtonDefaults.outlinedButtonColors(
                                contentColor = MaterialTheme.colorScheme.error
                            ),
                            shape = RoundedCornerShape(12.dp),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Icon(
                                imageVector = Icons.AutoMirrored.Filled.ExitToApp,
                                contentDescription = null,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(6.dp))
                            Text("退出登录")
                        }
                    }
                }
            }

            item(key = "friends_header") {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 4.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = "好友与伙伴（${friends.size}）",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.weight(1f)
                    )
                    Text(
                        text = "点击发起聊天",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }

            if (friends.isEmpty()) {
                item(key = "friends_empty") {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 36.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(
                            text = "还没有好友，请检查网络连接或稍后下拉刷新",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
            } else {
                items(
                    items = friends,
                    key = { friendKey(it) }
                ) { friend ->
                    ContactFriendRow(
                        friend = friend,
                        isAdmin = me?.role == "admin",
                        opening = openingFriendKey == friendKey(friend),
                        updatingAvatar = updatingBotAvatarId == friend.id,
                        onClick = { openDirectChat(friend) },
                        onEditBot = { onOpenAdminBot(friend.id) },
                        onPickAvatar = {
                            if (friend.type == "bot" && updatingBotAvatarId == null) {
                                pendingBotAvatar = friend
                                botAvatarLauncher.launch(
                                    PickVisualMediaRequest(
                                        ActivityResultContracts.PickVisualMedia.ImageOnly
                                    )
                                )
                            }
                        }
                    )
                }
            }
        }
    }

    if (showEditProfile) {
        AlertDialog(
            onDismissRequest = { if (!savingProfile) showEditProfile = false },
            title = { Text("编辑资料") },
            text = {
                Column(
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    OutlinedTextField(
                        value = displayNameDraft,
                        onValueChange = { displayNameDraft = it },
                        label = { Text("昵称") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth()
                    )
                    OutlinedTextField(
                        value = bioDraft,
                        onValueChange = { bioDraft = it },
                        label = { Text("个性签名") },
                        minLines = 2,
                        maxLines = 4,
                        modifier = Modifier.fillMaxWidth()
                    )
                    Text(
                        text = "个人时区",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        COMMON_TIMEZONES.forEach { (value, label) ->
                            FilterChip(
                                selected = timezoneDraft == value,
                                onClick = { timezoneDraft = value },
                                label = { Text(label) }
                            )
                        }
                    }
                    OutlinedTextField(
                        value = timezoneDraft,
                        onValueChange = { timezoneDraft = it },
                        label = { Text("IANA 时区（留空跟随系统）") },
                        placeholder = { Text("例如 Asia/Shanghai 或 UTC") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth()
                    )
                }
            },
            confirmButton = {
                TextButton(
                    enabled = !savingProfile,
                    onClick = {
                        val name = displayNameDraft.trim()
                        if (name.isEmpty()) {
                            showToast(context, "昵称不能为空")
                        } else {
                            savingProfile = true
                            scope.launch {
                                try {
                                    val updated: UserProfile = container.authRepository
                                        .updateProfile(
                                            displayName = name,
                                            bio = bioDraft.trim(),
                                            timezone = timezoneDraft.trim()
                                        )
                                    me = updated
                                    showEditProfile = false
                                    showToast(context, "资料已更新")
                                    runCatching {
                                        container.chatRepository.refreshBotsAndUsers()
                                    }
                                } catch (error: Exception) {
                                    showToast(
                                        context,
                                        "保存失败：${error.message ?: "请检查网络"}"
                                    )
                                } finally {
                                    savingProfile = false
                                }
                            }
                        }
                    }
                ) {
                    if (savingProfile) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text("保存")
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !savingProfile,
                    onClick = { showEditProfile = false }
                ) {
                    Text("取消")
                }
            }
        )
    }

    if (showLogoutConfirm) {
        AlertDialog(
            onDismissRequest = { if (!loggingOut) showLogoutConfirm = false },
            title = { Text("退出登录") },
            text = { Text("退出后将清除本地聊天记录与个人缓存，确定要退出当前账号吗？") },
            confirmButton = {
                TextButton(
                    enabled = !loggingOut,
                    onClick = {
                        if (!loggingOut) {
                            loggingOut = true
                            scope.launch {
                                try {
                                    CatChatConnectionService.stop(context)
                                    container.prefs.keepaliveEnabled = false
                                    container.authRepository.logout()
                                } finally {
                                    loggingOut = false
                                    showLogoutConfirm = false
                                    onLogout()
                                }
                            }
                        }
                    }
                ) {
                    if (loggingOut) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text("退出登录", color = MaterialTheme.colorScheme.error)
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !loggingOut,
                    onClick = { showLogoutConfirm = false }
                ) {
                    Text("取消")
                }
            }
        )
    }
}

@Composable
private fun ContactFriendRow(
    friend: FriendItem,
    isAdmin: Boolean,
    opening: Boolean,
    updatingAvatar: Boolean,
    onClick: () -> Unit,
    onEditBot: () -> Unit,
    onPickAvatar: () -> Unit
) {
    var menuExpanded by remember { mutableStateOf(false) }
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = MaterialTheme.colorScheme.surface,
        modifier = Modifier.fillMaxWidth()
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .combinedClickable(
                    onClick = onClick,
                    onLongClick = { onPickAvatar() }
                )
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(contentAlignment = Alignment.Center) {
                UserAvatar(
                    url = friend.avatarUrl,
                    displayName = friend.displayName,
                    size = 46.dp,
                    online = friend.online
                )
                if (updatingAvatar) {
                    Box(
                        modifier = Modifier
                            .size(46.dp)
                            .clip(CircleShape)
                            .background(Color.Black.copy(alpha = 0.35f)),
                        contentAlignment = Alignment.Center
                    ) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            strokeWidth = 2.dp,
                            color = Color.White
                        )
                    }
                }
            }
            Spacer(Modifier.width(12.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = friend.displayName,
                    style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                Spacer(Modifier.size(2.dp))
                Text(
                    text = friend.bio.takeIf { it.isNotBlank() }
                        ?: "这个人很神秘，什么都没写",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
            if (opening) {
                CircularProgressIndicator(
                    modifier = Modifier.size(18.dp),
                    strokeWidth = 2.dp
                )
            } else if (friend.type == "bot") {
                if (isAdmin) {
                    IconButton(
                        onClick = onEditBot,
                        enabled = !updatingAvatar
                    ) {
                        Icon(
                            imageVector = Icons.Filled.Edit,
                            contentDescription = "管理 / 编辑 Bot",
                            tint = MaterialTheme.colorScheme.primary
                        )
                    }
                }
                Box {
                    IconButton(
                        onClick = { menuExpanded = true },
                        enabled = !updatingAvatar
                    ) {
                        Icon(
                            imageVector = Icons.Filled.MoreVert,
                            contentDescription = "更多操作",
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    DropdownMenu(
                        expanded = menuExpanded,
                        onDismissRequest = { menuExpanded = false }
                    ) {
                        if (isAdmin) {
                            DropdownMenuItem(
                                text = { Text("管理 / 编辑 Bot") },
                                onClick = {
                                    menuExpanded = false
                                    onEditBot()
                                }
                            )
                        }
                        DropdownMenuItem(
                            text = { Text("更换头像") },
                            onClick = {
                                menuExpanded = false
                                onPickAvatar()
                            }
                        )
                        DropdownMenuItem(
                            text = { Text("发消息") },
                            onClick = {
                                menuExpanded = false
                                onClick()
                            }
                        )
                    }
                }
            }
        }
    }
}
