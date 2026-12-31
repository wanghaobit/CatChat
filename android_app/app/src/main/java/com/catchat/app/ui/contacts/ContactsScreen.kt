@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.contacts
import com.catchat.app.ui.common.localizedApiErrorMessage
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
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
import com.catchat.app.AppContainer
import com.catchat.app.data.remote.UserProfile
import com.catchat.app.data.repo.MediaFileNames
import com.catchat.app.ui.common.BotStatusPill
import com.catchat.app.ui.common.FriendItem
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.buildFriendItems
import com.catchat.app.ui.common.friendKey
import com.catchat.app.ui.common.readPickedImagePayload
import com.catchat.app.ui.common.showToast
import kotlinx.coroutines.launch

@Composable
fun ContactsScreen(
    container: AppContainer,
    onOpenChat: (String) -> Unit,
    onOpenAdminBot: (String) -> Unit = {},
    onOpenProfile: (String, String) -> Unit = { _, _ -> },
    currentUser: UserProfile? = null
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val fallbackUser = remember { container.prefs.currentUser() }
    val me = currentUser ?: fallbackUser
    val isAdmin = me?.role == "admin"

    var refreshing by remember { mutableStateOf(false) }
    var openingFriendKey by remember { mutableStateOf<String?>(null) }
    var updatingBotAvatarId by remember { mutableStateOf<String?>(null) }
    var pendingBotAvatar by remember { mutableStateOf<FriendItem?>(null) }

    val friends = remember(bots, users, me?.id) {
        buildFriendItems(bots, users, me?.id)
    }

    fun refreshFriends() {
        if (refreshing) return
        refreshing = true
        scope.launch {
            val result = runCatching {
                container.chatRepository.refreshBotsAndUsers()
            }
            if (result.isFailure) {
                showToast(context, context.getString(R.string.contacts_refresh_failed))
            }
            refreshing = false
        }
    }

    LaunchedEffect(Unit) {
        runCatching { container.chatRepository.refreshBotsAndUsers() }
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
                    val payload = readPickedImagePayload(context, uri)
                    if (payload == null) {
                        showToast(context, context.getString(R.string.drawer_image_read_failed))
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
                            context.getString(R.string.contacts_avatar_updated, updated.displayName.ifBlank { target.displayName })
                        )
                    }
                } catch (error: Exception) {
                    showToast(context, context.getString(R.string.contacts_avatar_failed, localizedApiErrorMessage(context, error)))
                } finally {
                    updatingBotAvatarId = null
                }
            }
        }
    }

    DisposableEffect(Unit) {
        onDispose {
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
                showToast(context, context.getString(R.string.contacts_open_chat_failed, localizedApiErrorMessage(context, error)))
            } finally {
                openingFriendKey = null
            }
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text(stringResource(R.string.ui_friend), fontWeight = FontWeight.Bold)
                        Text(
                            text = stringResource(R.string.contacts_title),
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
        PullToRefreshBox(
            isRefreshing = refreshing,
            onRefresh = { refreshFriends() },
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                item(key = "friends_header") {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 4.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = stringResource(R.string.contacts_title_count, friends.size),
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.weight(1f)
                        )
                        Text(
                            text = stringResource(R.string.contacts_tap_to_chat),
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
                                text = stringResource(R.string.contacts_empty),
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
                            isAdmin = isAdmin,
                            opening = openingFriendKey == friendKey(friend),
                            updatingAvatar = updatingBotAvatarId == friend.id,
                            onClick = { openDirectChat(friend) },
                            onOpenProfile = {
                                onOpenProfile(friend.type, friend.id)
                            },
                            onEditBot = { onOpenAdminBot(friend.id) },
                            onPickAvatar = {
                                if (
                                    friend.type == "bot" &&
                                    !isAdmin &&
                                    updatingBotAvatarId == null
                                ) {
                                    pendingBotAvatar = friend
                                    botAvatarLauncher.launch(
                                        PickVisualMediaRequest(
                                            ActivityResultContracts
                                                .PickVisualMedia.ImageOnly
                                        )
                                    )
                                }
                            }
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun ContactFriendRow(
    friend: FriendItem,
    isAdmin: Boolean,
    opening: Boolean,
    updatingAvatar: Boolean,
    onClick: () -> Unit,
    onOpenProfile: () -> Unit,
    onEditBot: () -> Unit,
    onPickAvatar: () -> Unit
) {
    var menuExpanded by remember { mutableStateOf(false) }
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = MaterialTheme.colorScheme.surface,
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .clickable { onOpenProfile() }
            ) {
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
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = friend.displayName,
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false)
                    )
                    if (friend.type == "bot") {
                        Spacer(Modifier.width(6.dp))
                        BotStatusPill(
                            emoji = friend.statusEmoji,
                            text = friend.statusText
                        )
                    }
                }
                val signature = friend.bio.trim()
                if (signature.isNotEmpty()) {
                    Spacer(Modifier.size(2.dp))
                    Text(
                        text = signature,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis
                    )
                } else if (friend.type == "bot") {
                    Spacer(Modifier.size(2.dp))
                    Text(
                        text = stringResource(R.string.contacts_no_bio),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(
                            alpha = 0.75f
                        ),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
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
                        enabled = !updatingAvatar,
                        modifier = Modifier.size(40.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Filled.MoreVert,
                            contentDescription = stringResource(R.string.contacts_manage_bot),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                } else {
                    Box {
                        IconButton(
                            onClick = { menuExpanded = true },
                            enabled = !updatingAvatar,
                            modifier = Modifier.size(40.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Filled.MoreVert,
                                contentDescription = stringResource(R.string.contacts_more),
                                tint = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        DropdownMenu(
                            expanded = menuExpanded,
                            onDismissRequest = { menuExpanded = false }
                        ) {
                            DropdownMenuItem(
                                text = { Text(stringResource(R.string.contacts_change_avatar)) },
                                onClick = {
                                    menuExpanded = false
                                    onPickAvatar()
                                }
                            )
                        }
                    }
                }
            }
        }
    }
}
