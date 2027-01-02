@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class
)

package com.catchat.app.ui.chats
import android.content.Context
import com.catchat.app.ui.common.localizedApiErrorMessage
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ChatBubbleOutline
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Group
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.PushPin
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.catchat.app.AppContainer
import com.catchat.app.data.local.BotEntity
import com.catchat.app.data.local.ConversationEntity
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.local.UserEntity
import com.catchat.app.data.remote.UserProfile
import com.catchat.app.ui.common.CompactInputField
import com.catchat.app.ui.common.FriendItem
import com.catchat.app.ui.common.GroupAvatar
import com.catchat.app.ui.common.MultiFriendSelectionList
import com.catchat.app.ui.common.SingleFriendPickerDialog
import com.catchat.app.ui.common.CatEmojiText
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.buildFriendItems
import com.catchat.app.ui.common.conversationTitle
import com.catchat.app.ui.common.formatChatTime
import com.catchat.app.ui.common.languageTagFor
import com.catchat.app.ui.common.localizePreviewToken
import com.catchat.app.ui.common.formatRelativeTime
import com.catchat.app.ui.common.formatUnreadCount
import com.catchat.app.ui.common.friendKey
import com.catchat.app.ui.common.isWorldConversationKind
import com.catchat.app.ui.common.otherDirectMember
import com.catchat.app.ui.common.parseMembers
import com.catchat.app.ui.common.showToast
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun ChatsScreen(
    container: AppContainer,
    onOpenChat: (String, String?) -> Unit,
    currentUser: UserProfile? = null,
    onOpenSettings: () -> Unit = {}
) {
    val context = LocalContext.current
    val focusManager = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    val conversations by container.chatRepository.conversations.collectAsState(initial = emptyList())
    val closingConversations by container.chatRepository.closingConversations
        .collectAsState(initial = emptyMap())
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val fallbackUser = remember { container.prefs.currentUser() }
    val me = currentUser ?: fallbackUser
    val currentUserId = me?.id
    val botMap = remember(bots) { bots.associateBy { it.id } }
    val userMap = remember(users) { users.associateBy { it.id } }
    val friends = remember(bots, users, currentUserId) {
        buildFriendItems(bots, users, currentUserId)
    }
    val conversationsById = remember(conversations) { conversations.associateBy { it.id } }

    var plusMenuExpanded by remember { mutableStateOf(false) }
    var showDirectPicker by remember { mutableStateOf(false) }
    var showGroupDialog by remember { mutableStateOf(false) }
    var creatingConversation by remember { mutableStateOf(false) }
    var menuConversation by remember { mutableStateOf<ConversationEntity?>(null) }

    var searchQuery by remember { mutableStateOf("") }
    var searchResults by remember { mutableStateOf<List<MessageEntity>>(emptyList()) }
    var searching by remember { mutableStateOf(false) }
    var refreshing by remember { mutableStateOf(false) }

    LaunchedEffect(searchQuery) {
        val query = searchQuery.trim()
        if (query.isEmpty()) {
            searchResults = emptyList()
            searching = false
            return@LaunchedEffect
        }
        searching = true
        delay(220)
        searchResults = runCatching {
            container.chatRepository.searchMessagesGlobal(query)
        }.getOrDefault(emptyList())
        searching = false
    }

    fun refreshConversations() {
        if (refreshing) return
        refreshing = true
        scope.launch {
            val result = runCatching {
                container.chatRepository.refreshConversations()
                container.chatRepository.refreshBotsAndUsers()
            }
            if (result.isFailure) {
                showToast(context, context.getString(R.string.chats_refresh_failed))
            }
            refreshing = false
        }
    }

    fun startDirectChat(friend: FriendItem) {
        if (creatingConversation) return
        creatingConversation = true
        scope.launch {
            try {
                val conversation = container.chatRepository.openDirectConversation(
                    userId = friend.id.takeIf { friend.type == "user" },
                    botId = friend.id.takeIf { friend.type == "bot" }
                )
                showDirectPicker = false
                onOpenChat(conversation.id, null)
            } catch (error: Exception) {
                showToast(context, context.getString(R.string.chats_open_dm_failed, localizedApiErrorMessage(context, error)))
            } finally {
                creatingConversation = false
            }
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        contentWindowInsets = androidx.compose.foundation.layout.WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = {
                    Text(
                        text = stringResource(R.string.chats_title),
                        fontWeight = FontWeight.Bold
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onOpenSettings) {
                        UserAvatar(
                            url = me?.avatarUrl,
                            displayName = me?.displayName
                                ?.ifBlank { context.getString(R.string.ui_me) } ?: context.getString(R.string.ui_me),
                            size = 34.dp
                        )
                    }
                },
                actions = {
                    Box {
                        IconButton(onClick = { plusMenuExpanded = true }) {
                            Icon(
                                imageVector = Icons.Filled.Add,
                                contentDescription = context.getString(R.string.chats_new_conversation)
                            )
                        }
                        DropdownMenu(
                            expanded = plusMenuExpanded,
                            onDismissRequest = { plusMenuExpanded = false }
                        ) {
                            DropdownMenuItem(
                                text = { Text(stringResource(R.string.chats_start_dm)) },
                                leadingIcon = {
                                    Icon(Icons.Filled.Person, contentDescription = null)
                                },
                                onClick = {
                                    plusMenuExpanded = false
                                    showDirectPicker = true
                                }
                            )
                            DropdownMenuItem(
                                text = { Text(stringResource(R.string.chats_create_group)) },
                                leadingIcon = {
                                    Icon(Icons.Filled.Group, contentDescription = null)
                                },
                                onClick = {
                                    plusMenuExpanded = false
                                    showGroupDialog = true
                                }
                            )
                        }
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.background
                )
            )
        }
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            CompactInputField(
                value = searchQuery,
                onValueChange = { searchQuery = it },
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                placeholder = context.getString(R.string.chats_search_history),
                leadingIcon = {
                    Icon(
                        imageVector = Icons.Filled.Search,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(18.dp)
                    )
                },
                trailingIcon = {
                    if (searchQuery.isNotEmpty()) {
                        Box(
                            modifier = Modifier
                                .size(22.dp)
                                .clip(CircleShape)
                                .clickable { searchQuery = "" },
                            contentAlignment = Alignment.Center
                        ) {
                            Icon(
                                imageVector = Icons.Filled.Close,
                                contentDescription = stringResource(R.string.chats_clear_search),
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(16.dp)
                            )
                        }
                    }
                },
                singleLine = true,
                maxLines = 1,
                keyboardOptions = KeyboardOptions(
                    imeAction = ImeAction.Search
                ),
                keyboardActions = KeyboardActions(
                    onSearch = { focusManager.clearFocus() }
                )
            )

            if (searchQuery.isNotBlank()) {
                if (searching && searchResults.isEmpty()) {
                    Box(
                        modifier = Modifier.fillMaxSize(),
                        contentAlignment = Alignment.Center
                    ) {
                        CircularProgressIndicator(modifier = Modifier.size(28.dp), strokeWidth = 3.dp)
                    }
                } else if (searchResults.isEmpty()) {
                    Box(
                        modifier = Modifier.fillMaxSize(),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(
                            text = stringResource(R.string.chats_search_empty),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                } else {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        contentPadding = androidx.compose.foundation.layout.PaddingValues(
                            horizontal = 12.dp,
                            vertical = 4.dp
                        )
                    ) {
                        items(
                            items = searchResults,
                            key = { it.clientNonce ?: it.id }
                        ) { message ->
                            val conversation = conversationsById[message.conversationId]
                            val conversationName = conversation?.let {
                                conversationTitle(it, currentUserId)
                            } ?: context.getString(R.string.chats_conversations)
                            SearchResultRow(
                                message = message,
                                conversationName = conversationName,
                                onClick = {
                                    onOpenChat(
                                        message.conversationId,
                                        message.serverId ?: message.id
                                    )
                                }
                            )
                        }
                    }
                }
            } else {
                PullToRefreshBox(
                    isRefreshing = refreshing,
                    onRefresh = { refreshConversations() },
                    modifier = Modifier.fillMaxSize()
                ) {
                    if (conversations.isEmpty()) {
                        Box(
                            modifier = Modifier.fillMaxSize(),
                            contentAlignment = Alignment.Center
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                Icon(
                                    imageVector = Icons.Filled.ChatBubbleOutline,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.5f),
                                    modifier = Modifier.size(52.dp)
                                )
                                Spacer(Modifier.height(10.dp))
                                Text(
                                    text = stringResource(R.string.chats_empty),
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Text(
                                    text = stringResource(R.string.chats_empty_hint),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.8f)
                                )
                            }
                        }
                    } else {
                        LazyColumn(modifier = Modifier.fillMaxSize()) {
                            items(
                                items = conversations,
                                key = { it.id }
                            ) { conversation ->
                                ConversationListItem(
                                    conversation = conversation,
                                    currentUserId = currentUserId,
                                    botsById = botMap,
                                    usersById = userMap,
                                    isClosing = isWorldConversationKind(conversation.kind) &&
                                        closingConversations.containsKey(conversation.id),
                                    onClick = { onOpenChat(conversation.id, null) },
                                    onLongClick = { menuConversation = conversation }
                                )
                            }
                        }
                    }
                }
            }
        }
    }

    if (showDirectPicker) {
        SingleFriendPickerDialog(
            title = context.getString(R.string.chats_start_dm),
            friends = friends,
            emptyHint = context.getString(R.string.chats_no_friends),
            onDismiss = { if (!creatingConversation) showDirectPicker = false },
            onSelect = { friend -> startDirectChat(friend) }
        )
    }

    if (showGroupDialog) {
        var groupTitle by remember { mutableStateOf("") }
        var selectedKeys by remember { mutableStateOf(setOf<String>()) }
        AlertDialog(
            onDismissRequest = {
                if (!creatingConversation) showGroupDialog = false
            },
            title = { Text(stringResource(R.string.chats_create_group)) },
            text = {
                Column {
                    OutlinedTextField(
                        value = groupTitle,
                        onValueChange = { groupTitle = it },
                        modifier = Modifier.fillMaxWidth(),
                        label = { Text(stringResource(R.string.chats_group_name)) },
                        singleLine = true
                    )
                    Spacer(Modifier.height(10.dp))
                    Text(
                        text = stringResource(R.string.chats_pick_members),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    MultiFriendSelectionList(
                        friends = friends,
                        selectedKeys = selectedKeys,
                        onToggle = { friend ->
                            val key = friendKey(friend)
                            selectedKeys = if (key in selectedKeys) {
                                selectedKeys - key
                            } else {
                                selectedKeys + key
                            }
                        },
                        modifier = Modifier.fillMaxWidth()
                    )
                }
            },
            confirmButton = {
                TextButton(
                    enabled = !creatingConversation,
                    onClick = {
                        val title = groupTitle.trim()
                        if (title.isEmpty()) {
                            showToast(context, context.getString(R.string.chats_group_name_required))
                        } else if (selectedKeys.isEmpty()) {
                            showToast(context, context.getString(R.string.chats_pick_member_required))
                        } else {
                            val selected = friends.filter { friendKey(it) in selectedKeys }
                            val userIds = selected.filter { it.type == "user" }.map { it.id }
                            val botIds = selected.filter { it.type == "bot" }.map { it.id }
                            creatingConversation = true
                            scope.launch {
                                try {
                                    val conversation = container.chatRepository
                                        .createGroupConversation(title, userIds, botIds)
                                    showGroupDialog = false
                                    onOpenChat(conversation.id, null)
                                } catch (error: Exception) {
                                    showToast(
                                        context,
                                        context.getString(R.string.chats_create_group_failed, localizedApiErrorMessage(context, error))
                                    )
                                } finally {
                                    creatingConversation = false
                                }
                            }
                        }
                    }
                ) {
                    if (creatingConversation) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text(stringResource(R.string.common_create))
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !creatingConversation,
                    onClick = { showGroupDialog = false }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    menuConversation?.let { conversation ->
        val displayTitle = remember(conversation.id, conversation.membersJson, currentUserId) {
            conversationTitle(conversation, currentUserId)
        }
        val isWorldChat = isWorldConversationKind(conversation.kind)
        AlertDialog(
            onDismissRequest = { menuConversation = null },
            title = { Text(displayTitle, maxLines = 1, overflow = TextOverflow.Ellipsis) },
            text = {
                Column {
                    if (!isWorldChat) {
                        TextButton(
                            onClick = {
                                val target = conversation
                                menuConversation = null
                                scope.launch {
                                    container.chatRepository.setConversationPinned(
                                        target.id,
                                        !target.isPinned
                                    )
                                }
                            },
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Text(
                                text = if (conversation.isPinned) context.getString(R.string.chats_unpin) else context.getString(R.string.chats_pin),
                                modifier = Modifier.fillMaxWidth()
                            )
                        }
                    }
                    TextButton(
                        onClick = {
                            val target = conversation
                            menuConversation = null
                            scope.launch {
                                container.chatRepository.markConversationRead(target.id)
                            }
                        },
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(
                            text = context.getString(R.string.chats_mark_read),
                            modifier = Modifier.fillMaxWidth()
                        )
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { menuConversation = null }) { Text(stringResource(R.string.common_cancel)) }
            }
        )
    }
}

@Composable
private fun ConversationListItem(
    conversation: ConversationEntity,
    currentUserId: String?,
    botsById: Map<String, BotEntity>,
    usersById: Map<String, UserEntity>,
    isClosing: Boolean = false,
    onClick: () -> Unit,
    onLongClick: () -> Unit
) {
    val context = LocalContext.current
    val isGroup = conversation.type == "group"
    val isWorldChat = isWorldConversationKind(conversation.kind)
    val members = remember(conversation.membersJson) {
        parseMembers(conversation.membersJson)
    }
    val other = remember(conversation.membersJson, currentUserId, isGroup) {
        if (isGroup) null else otherDirectMember(conversation, currentUserId)
    }
    val otherId = other?.profile?.id
    val liveBot = otherId?.let { botsById[it] }
    val liveUser = otherId?.let { usersById[it] }
    val displayName = if (isGroup) {
        conversation.title?.takeIf { it.isNotBlank() } ?: context.getString(R.string.ui_group)
    } else {
        liveBot?.displayName?.takeIf { it.isNotBlank() }
            ?: liveUser?.displayName?.takeIf { it.isNotBlank() }
            ?: other?.profile?.displayName?.takeIf { it.isNotBlank() }
            ?: conversation.title?.takeIf { it.isNotBlank() }
            ?: context.getString(R.string.ui_direct)
    }
    val avatarUrl = if (isGroup) {
        conversation.avatarUrl
    } else {
        liveBot?.avatarUrl ?: liveUser?.avatarUrl ?: other?.profile?.avatarUrl
    }
    val online = if (isGroup) {
        false
    } else {
        liveBot?.online ?: liveUser?.online ?: other?.profile?.online ?: false
    }
    val languageTag = languageTagFor(context)
    val hasDraft = conversation.draftText.isNotBlank()
    val basePreview = when {
        hasDraft -> {
            val draftPrefix = localizePreviewToken("[草稿]", languageTag)
            "$draftPrefix ${conversation.draftText}"
        }
        else -> conversation.lastMessagePreview
            ?.takeIf { it.isNotBlank() }
            ?.let { localizePreviewToken(it, languageTag) }
            ?: context.getString(R.string.chats_no_messages)
    }
    val preview = if (isWorldChat && !hasDraft) {
        val membersLabel = context.getString(
            R.string.world_chat_subtitle_members,
            members.size
        )
        if (basePreview == context.getString(R.string.chats_no_messages)) {
            membersLabel
        } else {
            "$membersLabel · $basePreview"
        }
    } else {
        basePreview
    }
    val previewWithClosing = if (isWorldChat && isClosing) {
        val closingBadge = context.getString(R.string.world_chat_closing_badge)
        if (preview.isBlank()) closingBadge else "$closingBadge · $preview"
    } else {
        preview
    }
    val timeText = formatRelativeTime(
        maxOf(
            conversation.lastMessageAt ?: 0L,
            conversation.draftUpdatedAt,
            conversation.updatedAt
        )
    )

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(
                when {
                    isWorldChat -> MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.22f)
                    conversation.isPinned -> MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.28f)
                    else -> MaterialTheme.colorScheme.surface
                }
            )
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .combinedClickable(onClick = onClick, onLongClick = onLongClick)
                .padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            if (isGroup && avatarUrl.isNullOrBlank()) {
                GroupAvatar(
                    members = members,
                    title = displayName,
                    size = 50.dp
                )
            } else {
                UserAvatar(
                    url = avatarUrl,
                    displayName = displayName,
                    size = 50.dp,
                    online = online
                )
            }
            Spacer(Modifier.width(12.dp))
            Column(modifier = Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (conversation.isPinned) {
                        Icon(
                            imageVector = Icons.Filled.PushPin,
                            contentDescription = context.getString(R.string.chats_pinned),
                            tint = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.size(14.dp)
                        )
                        Spacer(Modifier.width(4.dp))
                    }
                    Text(
                        text = displayName,
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f)
                    )
                    if (isWorldChat) {
                        Spacer(Modifier.width(6.dp))
                        Surface(
                            shape = RoundedCornerShape(50),
                            color = MaterialTheme.colorScheme.primaryContainer
                        ) {
                            Text(
                                text = stringResource(R.string.world_chat_badge),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onPrimaryContainer,
                                modifier = Modifier.padding(
                                    horizontal = 6.dp,
                                    vertical = 2.dp
                                )
                            )
                        }
                    }
                    if (timeText.isNotBlank()) {
                        Spacer(Modifier.width(8.dp))
                        Text(
                            text = timeText,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
                Spacer(Modifier.height(3.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    CatEmojiText(
                        text = previewWithClosing,
                        style = MaterialTheme.typography.bodySmall.copy(
                            fontWeight = if (hasDraft) {
                                FontWeight.SemiBold
                            } else {
                                FontWeight.Normal
                            }
                        ),
                        color = if (hasDraft) {
                            MaterialTheme.colorScheme.error
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        inlineEmojiSize = 16.sp,
                        allowStandaloneLarge = false,
                        modifier = Modifier.weight(1f)
                    )
                    if (conversation.unreadCount > 0) {
                        Spacer(Modifier.width(8.dp))
                        Box(
                            modifier = Modifier
                                .defaultMinSize(minWidth = 20.dp, minHeight = 20.dp)
                                .clip(CircleShape)
                                .background(MaterialTheme.colorScheme.error)
                                .padding(horizontal = 6.dp, vertical = 2.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = formatUnreadCount(conversation.unreadCount),
                                color = MaterialTheme.colorScheme.onError,
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.SemiBold
                            )
                        }
                    }
                }
            }
        }
        HorizontalDivider(
            modifier = Modifier.padding(start = 76.dp),
            color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f)
        )
    }
}

@Composable
private fun SearchResultRow(
    message: MessageEntity,
    conversationName: String,
    onClick: () -> Unit
) {
    val context = LocalContext.current
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp)
            .clip(RoundedCornerShape(12.dp))
            .background(MaterialTheme.colorScheme.surface)
            .combinedClickable(onClick = onClick, onLongClick = onClick)
            .padding(horizontal = 12.dp, vertical = 10.dp)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            UserAvatar(
                url = message.senderAvatarUrl,
                displayName = message.senderName.ifBlank { context.getString(R.string.ui_friend) },
                size = 36.dp
            )
            Spacer(Modifier.width(10.dp))
            Column(modifier = Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = message.senderName.ifBlank { context.getString(R.string.ui_friend) },
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        text = "· $conversationName",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.primary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f)
                    )
                    Text(
                        text = formatChatTime(context, message.createdAt),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                Spacer(Modifier.height(3.dp))
                Text(
                    text = messagePreviewForSearch(message, context),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis
                )
            }
        }
    }
}

private fun messagePreviewForSearch(message: MessageEntity, context: Context): String {
    val text = message.text?.trim().orEmpty()
    return when {
        text.isNotEmpty() -> text
        message.messageType == "image" -> context.getString(R.string.chats_preview_image)
        message.messageType == "audio" -> context.getString(R.string.chats_preview_voice)
        message.messageType == "file" -> context.getString(R.string.chats_preview_file)
        else -> context.getString(R.string.chats_preview_message)
    }
}
