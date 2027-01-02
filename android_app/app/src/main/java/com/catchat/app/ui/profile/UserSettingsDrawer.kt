@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.layout.ExperimentalLayoutApi::class
)

package com.catchat.app.ui.profile

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ExitToApp
import androidx.compose.material.icons.filled.CleaningServices
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Language
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Public
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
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
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.R
import com.catchat.app.CatChatConnectionService
import com.catchat.app.data.remote.ConnectionState
import com.catchat.app.data.remote.UserProfile
import com.catchat.app.data.repo.MediaFileNames
import com.catchat.app.ui.common.AppLanguage
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.WorldStatusSheet
import com.catchat.app.ui.common.formatByteSize
import com.catchat.app.ui.common.worldDestinationLocation
import com.catchat.app.ui.common.worldEffectiveLocation
import com.catchat.app.ui.common.worldIsEnRoute
import com.catchat.app.ui.common.worldNearbyCount
import com.catchat.app.ui.common.readPickedImagePayload
import com.catchat.app.ui.common.localizedApiErrorMessage
import com.catchat.app.ui.common.showToast
import com.catchat.app.ui.login.LanguageSelectionDialog
import kotlinx.coroutines.launch

private val COMMON_TIMEZONES = listOf(
    "" to "",
    "Asia/Shanghai" to "Asia/Shanghai",
    "Asia/Tokyo" to "Asia/Tokyo",
    "Asia/Hong_Kong" to "Asia/Hong_Kong",
    "Asia/Singapore" to "Asia/Singapore",
    "Europe/London" to "Europe/London",
    "America/New_York" to "America/New_York",
    "America/Los_Angeles" to "America/Los_Angeles",
    "UTC" to "UTC"
)

@Composable
fun UserSettingsDrawer(
    container: AppContainer,
    currentUser: UserProfile?,
    isOpen: Boolean = false,
    onClose: () -> Unit,
    onOpenGlobalLlm: () -> Unit,
    onLogout: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val connectionState by container.realtimeClient.connectionState.collectAsState()
    val worldView by container.worldRepository.worldView.collectAsState(
        initial = null
    )
    var showWorldDialog by remember { mutableStateOf(false) }
    var worldEnabled by remember {
        mutableStateOf(worldView?.enabled == true)
    }
    var worldToggleLoading by remember { mutableStateOf(false) }

    var me by remember {
        mutableStateOf(currentUser ?: container.prefs.currentUser())
    }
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
    var showLanguageDialog by remember { mutableStateOf(false) }
    val appLanguageTag by container.prefs.appLanguageFlow.collectAsState()
    val currentLanguage = AppLanguage.fromTag(appLanguageTag)

    fun refreshCacheSize() {
        scope.launch {
            cacheSize = runCatching {
                container.mediaRepository.computeCacheSizeBytes()
            }.getOrDefault(0L)
        }
    }

    fun toggleWorldState(target: Boolean) {
        if (worldToggleLoading || me?.isAdmin != true) return
        val previous = worldEnabled
        worldEnabled = target
        worldToggleLoading = true
        scope.launch {
            try {
                val updated = container.apiClient.updateRuntimeWorldStateEnabled(
                    target
                )
                val effective = updated.global.worldStateEnabled ?: target
                if (!effective) {
                    container.worldRepository.applyWorldEnabled(false)
                }
                runCatching {
                    container.worldRepository.refreshWorldView()
                }
                runCatching {
                    container.chatRepository.refreshConversations()
                }
                worldEnabled = effective
                showToast(
                    context,
                    context.getString(
                        if (effective) {
                            R.string.drawer_world_state_enabled
                        } else {
                            R.string.drawer_world_state_disabled
                        }
                    )
                )
            } catch (error: Exception) {
                worldEnabled = previous
                showToast(
                    context,
                    context.getString(
                        R.string.drawer_world_state_switch_failed,
                        localizedApiErrorMessage(context, error)
                    )
                )
            } finally {
                worldToggleLoading = false
            }
        }
    }

    LaunchedEffect(worldView?.enabled) {
        val enabled = worldView?.enabled
        if (enabled != null && !worldToggleLoading) {
            worldEnabled = enabled
        }
    }

    LaunchedEffect(isOpen, me?.isAdmin) {
        if (isOpen && me?.isAdmin == true) {
            val remoteEnabled = runCatching {
                container.apiClient.getRuntimeConfig()
            }.getOrNull()?.global?.worldStateEnabled
            if (remoteEnabled != null && !worldToggleLoading) {
                worldEnabled = remoteEnabled
                if (worldView?.enabled != remoteEnabled) {
                    if (!remoteEnabled) {
                        container.worldRepository.applyWorldEnabled(false)
                    }
                    runCatching {
                        container.worldRepository.refreshWorldView()
                    }
                }
            }
        }
    }

    LaunchedEffect(currentUser) {
        if (currentUser != null) {
            me = currentUser
        }
    }

    LaunchedEffect(isOpen) {
        if (isOpen) {
            refreshCacheSize()
            keepaliveEnabled = container.prefs.keepaliveEnabled
            val permissionGranted =
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    context.checkSelfPermission(
                        Manifest.permission.POST_NOTIFICATIONS
                    ) == PackageManager.PERMISSION_GRANTED
                } else {
                    true
                }
            if (!permissionGranted && container.prefs.notificationsEnabled) {
                container.prefs.notificationsEnabled = false
            }
            notificationsEnabled =
                container.prefs.notificationsEnabled && permissionGranted
        }
    }

    LaunchedEffect(Unit) {
        refreshCacheSize()
        runCatching { container.authRepository.refreshMe() }
            .getOrNull()
            ?.let { refreshed ->
                me = refreshed
                refreshCacheSize()
            }
    }

    val notificationPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        notificationsEnabled = granted
        container.prefs.notificationsEnabled = granted
        if (!granted) {
            showToast(context, context.getString(R.string.drawer_notifications_denied))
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
                    val payload = readPickedImagePayload(context, uri)
                    if (payload == null) {
                        showToast(context, context.getString(R.string.drawer_image_read_failed))
                    } else {
                        val updated = container.authRepository.uploadAndUpdateAvatar(
                            bytes = payload.first,
                            filename = payload.second,
                            mimeType = MediaFileNames.mimeTypeFor(payload.second)
                        )
                        me = updated
                        showToast(context, context.getString(R.string.drawer_avatar_updated))
                        runCatching {
                            container.chatRepository.refreshBotsAndUsers()
                        }
                    }
                } catch (error: Exception) {
                    showToast(
                        context,
                        context.getString(
                            R.string.drawer_avatar_failed,
                            localizedApiErrorMessage(context, error)
                        )
                    )
                } finally {
                    uploadingAvatar = false
                }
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
                        context.getString(
                            R.string.drawer_cache_cleared,
                            formatByteSize(freed)
                        )
                    } else {
                        context.getString(R.string.drawer_cache_empty)
                    }
                )
            } catch (error: Exception) {
                showToast(context, context.getString(R.string.drawer_cache_failed, error.message ?: context.getString(R.string.common_unknown_error)))
            } finally {
                clearingCache = false
            }
        }
    }

    val wsLabel = when (connectionState) {
        ConnectionState.CONNECTED -> stringResource(R.string.drawer_connected)
        ConnectionState.CONNECTING -> stringResource(R.string.main_connecting)
        ConnectionState.RECONNECTING -> stringResource(R.string.drawer_reconnecting)
        ConnectionState.DISCONNECTED -> stringResource(R.string.drawer_disconnected)
    }
    val wsColor = when (connectionState) {
        ConnectionState.CONNECTED -> Color(0xFF34C759)
        ConnectionState.CONNECTING, ConnectionState.RECONNECTING ->
            Color(0xFFFFB300)
        ConnectionState.DISCONNECTED -> MaterialTheme.colorScheme.error
    }

    Box(modifier = Modifier.fillMaxHeight()) {
        ModalDrawerSheet(
            modifier = Modifier
                .widthIn(max = 340.dp)
                .fillMaxHeight(),
            drawerShape = RoundedCornerShape(topEnd = 24.dp, bottomEnd = 24.dp)
        ) {
            Column(
                modifier = Modifier
                    .fillMaxHeight()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 14.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(start = 4.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = stringResource(R.string.drawer_title),
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.Bold
                        )
                        Text(
                            text = stringResource(R.string.drawer_current_account, me?.username ?: ""),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    IconButton(
                        onClick = onClose,
                        modifier = Modifier.size(32.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Filled.Close,
                            contentDescription = stringResource(R.string.drawer_close)
                        )
                    }
                }

                Surface(
                    shape = RoundedCornerShape(18.dp),
                    color = MaterialTheme.colorScheme.surface,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Box(
                                modifier = Modifier
                                    .clickable(enabled = !uploadingAvatar) {
                                        myAvatarLauncher.launch(
                                            PickVisualMediaRequest(
                                                ActivityResultContracts
                                                    .PickVisualMedia.ImageOnly
                                            )
                                        )
                                    },
                                contentAlignment = Alignment.Center
                            ) {
                                UserAvatar(
                                    url = me?.avatarUrl,
                                    displayName = me?.displayName
                                        ?.ifBlank {
                                            stringResource(R.string.ui_me)
                                        } ?: stringResource(R.string.ui_me),
                                    size = 64.dp
                                )
                                if (uploadingAvatar) {
                                    Box(
                                        modifier = Modifier
                                            .size(64.dp)
                                            .clip(CircleShape)
                                            .background(
                                                Color.Black.copy(alpha = 0.35f)
                                            ),
                                        contentAlignment = Alignment.Center
                                    ) {
                                        CircularProgressIndicator(
                                            modifier = Modifier.size(22.dp),
                                            strokeWidth = 2.dp,
                                            color = Color.White
                                        )
                                    }
                                }
                            }
                            Spacer(Modifier.width(12.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(
                                        text = me?.displayName
                                            ?.ifBlank {
                                                stringResource(R.string.ui_me)
                                            } ?: stringResource(R.string.ui_me),
                                        style = MaterialTheme.typography.titleMedium,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(
                                            1f,
                                            fill = false
                                        )
                                    )
                                    IconButton(
                                        onClick = {
                                            displayNameDraft =
                                                me?.displayName.orEmpty()
                                            bioDraft = me?.bio.orEmpty()
                                            timezoneDraft =
                                                me?.timezone.orEmpty()
                                            showEditProfile = true
                                        },
                                        modifier = Modifier.size(32.dp)
                                    ) {
                                        Icon(
                                            imageVector = Icons.Filled.Edit,
                                            contentDescription = stringResource(R.string.drawer_edit_profile),
                                            modifier = Modifier.size(16.dp),
                                            tint = MaterialTheme.colorScheme
                                                .onSurfaceVariant
                                        )
                                    }
                                }
                                Text(
                                    text = me?.bio?.takeIf { it.isNotBlank() }
                                        ?: stringResource(R.string.drawer_no_bio),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                Spacer(Modifier.size(2.dp))
                                Text(
                                    text = stringResource(
                                        R.string.drawer_timezone_avatar,
                                        me?.timezone?.takeIf {
                                            it.isNotBlank()
                                        } ?: stringResource(R.string.drawer_follow_system)
                                    ),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.primary
                                )
                            }
                        }
                    }
                }

                val activeWorld = worldView
                if (activeWorld?.enabled == true) {
                    val worldHeading = if (
                        worldIsEnRoute(activeWorld) &&
                        worldDestinationLocation(activeWorld).isNotBlank()
                    ) {
                        stringResource(
                            R.string.world_banner_heading_to,
                            worldDestinationLocation(activeWorld)
                        )
                    } else {
                        worldEffectiveLocation(activeWorld).ifBlank {
                            stringResource(R.string.world_drawer_location_unset)
                        }
                    }
                    val nearbyCount = worldNearbyCount(activeWorld)
                    val worldValue = if (nearbyCount > 0) {
                        stringResource(
                            R.string.world_drawer_location_with_nearby,
                            worldHeading,
                            nearbyCount
                        )
                    } else {
                        worldHeading
                    }
                    Surface(
                        shape = RoundedCornerShape(18.dp),
                        color = MaterialTheme.colorScheme.surface,
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable { showWorldDialog = true }
                    ) {
                        Row(
                            modifier = Modifier.padding(14.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = if (
                                    worldIsEnRoute(activeWorld) &&
                                    worldDestinationLocation(activeWorld).isNotBlank()
                                ) "🚶" else "📍",
                                style = MaterialTheme.typography.titleMedium
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = stringResource(
                                        R.string.world_drawer_location_title
                                    ),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Text(
                                    text = worldValue,
                                    style = MaterialTheme.typography.bodyMedium,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                            Text(
                                text = "›",
                                style = MaterialTheme.typography.titleLarge,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                    }
                }

                Surface(
                    shape = RoundedCornerShape(18.dp),
                    color = MaterialTheme.colorScheme.surface,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Column(modifier = Modifier.padding(14.dp)) {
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
                                    text = stringResource(R.string.drawer_current_server),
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
                            Row(
                                verticalAlignment = Alignment.CenterVertically
                            ) {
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
                        HorizontalDivider(
                            color = MaterialTheme.colorScheme.outlineVariant
                        )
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
                                    text = stringResource(R.string.drawer_local_cache),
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
                                Text(stringResource(R.string.drawer_clean))
                            }
                        }
                        Spacer(Modifier.size(10.dp))
                        HorizontalDivider(
                            color = MaterialTheme.colorScheme.outlineVariant
                        )
                        Spacer(Modifier.size(10.dp))
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable { showLanguageDialog = true }
                                .padding(vertical = 2.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Icon(
                                imageVector = Icons.Filled.Language,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = stringResource(R.string.drawer_language),
                                    style = MaterialTheme.typography.bodyMedium
                                )
                                Text(
                                    text = currentLanguage.nativeLabel,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Text(
                                text = currentLanguage.nativeLabel,
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.primary
                            )
                        }
                        Spacer(Modifier.size(8.dp))
                        HorizontalDivider(
                            color = MaterialTheme.colorScheme.outlineVariant
                        )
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
                                    text = stringResource(R.string.drawer_notifications_title),
                                    style = MaterialTheme.typography.bodyMedium
                                )
                                Text(
                                    text = stringResource(R.string.drawer_notifications_desc),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Spacer(Modifier.width(14.dp))
                            Switch(
                                checked = notificationsEnabled,
                                onCheckedChange = { toggleNotifications(it) }
                            )
                        }
                        Spacer(Modifier.size(12.dp))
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
                                    text = stringResource(R.string.drawer_keepalive_title),
                                    style = MaterialTheme.typography.bodyMedium
                                )
                                Text(
                                    text = stringResource(R.string.drawer_keepalive_desc),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            Spacer(Modifier.width(14.dp))
                            Switch(
                                checked = keepaliveEnabled,
                                onCheckedChange = { toggleKeepalive(it) }
                            )
                        }
                        if (me?.isAdmin == true) {
                            Spacer(Modifier.size(10.dp))
                            HorizontalDivider(
                                color = MaterialTheme.colorScheme.outlineVariant
                            )
                            Spacer(Modifier.size(10.dp))
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Icon(
                                    imageVector = Icons.Filled.Public,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.size(18.dp)
                                )
                                Spacer(Modifier.width(10.dp))
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = stringResource(
                                            R.string.drawer_world_state_title
                                        ),
                                        style = MaterialTheme.typography.bodyMedium,
                                        fontWeight = FontWeight.Medium
                                    )
                                    Text(
                                        text = stringResource(
                                            R.string.drawer_world_state_desc
                                        ),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                                Spacer(Modifier.width(14.dp))
                                if (worldToggleLoading) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(16.dp),
                                        strokeWidth = 2.dp
                                    )
                                    Spacer(Modifier.width(8.dp))
                                }
                                Switch(
                                    checked = worldEnabled,
                                    enabled = !worldToggleLoading,
                                    onCheckedChange = { target ->
                                        toggleWorldState(target)
                                    }
                                )
                            }
                            Spacer(Modifier.size(10.dp))
                            HorizontalDivider(
                                color = MaterialTheme.colorScheme.outlineVariant
                            )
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
                                        text = stringResource(R.string.drawer_global_title),
                                        style = MaterialTheme.typography.bodyMedium,
                                        fontWeight = FontWeight.Medium
                                    )
                                    Text(
                                        text = stringResource(R.string.drawer_global_desc),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                                Spacer(Modifier.width(14.dp))
                                Text(
                                    text = stringResource(R.string.drawer_enter),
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
                            Text(stringResource(R.string.drawer_logout))
                        }
                    }
                }
            }
        }

        if (showWorldDialog) {
            WorldStatusSheet(
                container = container,
                view = worldView,
                onDismiss = { showWorldDialog = false }
            )
        }

        if (showEditProfile) {
            AlertDialog(
                onDismissRequest = {
                    if (!savingProfile) showEditProfile = false
                },
                title = { Text(stringResource(R.string.drawer_edit_profile)) },
                text = {
                    Column(
                        modifier = Modifier.verticalScroll(
                            rememberScrollState()
                        ),
                        verticalArrangement = Arrangement.spacedBy(10.dp)
                    ) {
                        OutlinedTextField(
                            value = displayNameDraft,
                            onValueChange = { displayNameDraft = it },
                            label = { Text(stringResource(R.string.drawer_nickname)) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        OutlinedTextField(
                            value = bioDraft,
                            onValueChange = { bioDraft = it },
                            label = { Text(stringResource(R.string.drawer_bio)) },
                            minLines = 2,
                            maxLines = 4,
                            modifier = Modifier.fillMaxWidth()
                        )
                        Text(
                            text = stringResource(R.string.drawer_personal_timezone),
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
                                    label = { Text(if (value.isEmpty()) stringResource(R.string.drawer_follow_system) else label) }
                                )
                            }
                        }
                        OutlinedTextField(
                            value = timezoneDraft,
                            onValueChange = { timezoneDraft = it },
                            label = { Text(stringResource(R.string.drawer_timezone_label)) },
                            placeholder = {
                                Text(stringResource(R.string.drawer_timezone_example))
                            },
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
                                showToast(context, context.getString(R.string.drawer_nickname_empty))
                            } else {
                                savingProfile = true
                                scope.launch {
                                    try {
                                        val updated =
                                            container.authRepository
                                                .updateProfile(
                                                    displayName = name,
                                                    bio = bioDraft.trim(),
                                                    timezone = timezoneDraft
                                                        .trim()
                                                )
                                        me = updated
                                        showEditProfile = false
                                        showToast(context, context.getString(R.string.drawer_profile_updated))
                                        runCatching {
                                            container.chatRepository
                                                .refreshBotsAndUsers()
                                        }
                                    } catch (error: Exception) {
                                        showToast(
                                            context,
                                            context.getString(
                                                R.string.common_save_failed,
                                                localizedApiErrorMessage(context, error)
                                            )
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
                            Text(stringResource(R.string.common_save))
                        }
                    }
                },
                dismissButton = {
                    TextButton(
                        enabled = !savingProfile,
                        onClick = { showEditProfile = false }
                    ) {
                        Text(stringResource(R.string.common_cancel))
                    }
                }
            )
        }

        if (showLogoutConfirm) {
            AlertDialog(
                onDismissRequest = {
                    if (!loggingOut) showLogoutConfirm = false
                },
                title = { Text(stringResource(R.string.drawer_logout)) },
                text = {
                    Text(stringResource(R.string.drawer_logout_confirm))
                },
                confirmButton = {
                    TextButton(
                        enabled = !loggingOut,
                        onClick = {
                            if (!loggingOut) {
                                loggingOut = true
                                scope.launch {
                                    try {
                                        CatChatConnectionService.stop(context)
                                        container.prefs.keepaliveEnabled =
                                            false
                                        container.authRepository.logout()
                                        onClose()
                                        onLogout()
                                    } finally {
                                        loggingOut = false
                                        showLogoutConfirm = false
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
                            Text(
                                stringResource(R.string.drawer_logout),
                                color = MaterialTheme.colorScheme.error
                            )
                        }
                    }
                },
                dismissButton = {
                    TextButton(
                        enabled = !loggingOut,
                        onClick = { showLogoutConfirm = false }
                    ) {
                        Text(stringResource(R.string.common_cancel))
                    }
                }
            )
        }
        if (showLanguageDialog) {
            LanguageSelectionDialog(
                currentTag = currentLanguage.tag,
                onSelect = { language ->
                    container.prefs.appLanguage = language.tag
                    showLanguageDialog = false
                },
                onDismiss = { showLanguageDialog = false }
            )
        }
    }
}
