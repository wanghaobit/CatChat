@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.room
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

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
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.PersonAdd
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.data.local.BotEntity
import com.catchat.app.data.local.UserEntity
import com.catchat.app.data.remote.ConversationMember
import com.catchat.app.data.remote.ConversationSettings
import com.catchat.app.ui.common.MultiFriendSelectionList
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.buildFriendItems
import com.catchat.app.ui.common.friendKey
import com.catchat.app.ui.common.parseConversationSettings
import com.catchat.app.ui.common.parseMembers
import com.catchat.app.ui.common.showToast
import kotlinx.coroutines.launch

@Composable
fun GroupManageScreen(
    container: AppContainer,
    conversationId: String,
    onBack: () -> Unit,
    onExited: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val conversation by remember(conversationId) {
        container.chatRepository.observeConversation(conversationId)
    }.collectAsState(initial = null)
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val currentUser = remember { container.prefs.currentUser() }
    val currentUserId = currentUser?.id
    val isGroup = conversation?.type == "group"
    val members = remember(conversation?.membersJson) {
        parseMembers(conversation?.membersJson ?: "[]")
    }
    val currentSettings: ConversationSettings = remember(conversation?.settingsJson) {
        parseConversationSettings(conversation?.settingsJson ?: "{}")
    }
    val botMap = remember(bots) { bots.associateBy { it.id } }
    val userMap = remember(users) { users.associateBy { it.id } }
    val friends = remember(bots, users, currentUserId) {
        buildFriendItems(bots, users, currentUserId)
    }
    val memberKeys = remember(members) {
        members.map { "${it.type}:${it.profile.id}" }.toSet()
    }
    val inviteCandidates = remember(friends, memberKeys) {
        friends.filterNot { friendKey(it) in memberKeys }
    }
    val myMemberRole = members.firstOrNull {
        it.type == "user" && it.profile.id == currentUserId
    }?.role
    val isSystemAdmin = currentUser?.role == "admin"
    val canManage = myMemberRole == "owner" ||
        myMemberRole == "admin" ||
        isSystemAdmin

    var settingsExpanded by remember { mutableStateOf(false) }
    var togglingAutonomy by remember { mutableStateOf(false) }
    var showTitleDialog by remember { mutableStateOf(false) }
    var titleDraft by remember { mutableStateOf("") }
    var updatingTitle by remember { mutableStateOf(false) }
    var showInviteDialog by remember { mutableStateOf(false) }
    var inviteSelectedKeys by remember { mutableStateOf(setOf<String>()) }
    var inviting by remember { mutableStateOf(false) }
    var removingMember by remember { mutableStateOf<ConversationMember?>(null) }
    var removingInProgress by remember { mutableStateOf(false) }
    var showExitConfirm by remember { mutableStateOf(false) }
    var leaving by remember { mutableStateOf(false) }

    LaunchedEffect(conversationId) {
        runCatching { container.apiClient.getConversationSettings(conversationId) }
            .getOrNull()
            ?.let { settings ->
                container.chatRepository.persistConversationSettings(conversationId, settings)
            }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = { Text(stringResource(R.string.group_manage_title), fontWeight = FontWeight.SemiBold) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = stringResource(R.string.common_back)
                        )
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.surface
                )
            )
        }
    ) { innerPadding ->
        if (conversation == null) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(innerPadding),
                contentAlignment = Alignment.Center
            ) {
                CircularProgressIndicator()
            }
        } else {
            LazyColumn(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(innerPadding)
                    .navigationBarsPadding(),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                item(key = "group_info") {
                    Surface(
                        shape = RoundedCornerShape(16.dp),
                        color = MaterialTheme.colorScheme.surface,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(16.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    text = stringResource(R.string.group_name_label),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Spacer(Modifier.size(2.dp))
                                Text(
                                    text = conversation?.title?.takeIf { it.isNotBlank() } ?: stringResource(R.string.group_title),
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                Spacer(Modifier.size(4.dp))
                                Text(
                                    text = if (canManage) {
                                        stringResource(R.string.group_manage_subtitle)
                                    } else {
                                        stringResource(R.string.group_manage_only_admin)
                                    },
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                            if (canManage) {
                                IconButton(
                                    onClick = {
                                        titleDraft = conversation?.title.orEmpty()
                                        showTitleDialog = true
                                    }
                                ) {
                                    Icon(
                                        imageVector = Icons.Filled.Edit,
                                        contentDescription = stringResource(R.string.group_manage_change_name)
                                    )
                                }
                            }
                        }
                    }
                }

                item(key = "members_header") {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 4.dp, vertical = 2.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = stringResource(R.string.group_manage_members_count, members.size),
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.weight(1f)
                        )
                        if (canManage && isGroup) {
                            TextButton(
                                onClick = {
                                    inviteSelectedKeys = emptySet()
                                    showInviteDialog = true
                                }
                            ) {
                                Icon(
                                    imageVector = Icons.Filled.PersonAdd,
                                    contentDescription = null,
                                    modifier = Modifier.size(18.dp)
                                )
                                Spacer(Modifier.width(4.dp))
                                Text(stringResource(R.string.group_manage_invite))
                            }
                        }
                    }
                }

                items(
                    items = members,
                    key = { "${it.type}:${it.profile.id}" }
                ) { member ->
                    val isSelf = member.type == "user" &&
                        member.profile.id == currentUserId
                    val liveBot: BotEntity? = botMap[member.profile.id]
                    val liveUser: UserEntity? = userMap[member.profile.id]
                    val displayName = liveBot?.displayName?.takeIf { it.isNotBlank() }
                        ?: liveUser?.displayName?.takeIf { it.isNotBlank() }
                        ?: member.profile.displayName.ifBlank { stringResource(R.string.chat_members) }
                    val avatarUrl = liveBot?.avatarUrl
                        ?: liveUser?.avatarUrl
                        ?: member.profile.avatarUrl
                    val online = liveBot?.online
                        ?: liveUser?.online
                        ?: member.profile.online
                    val roleLabel = when (member.role) {
                        "owner" -> stringResource(R.string.group_manage_owner)
                        "admin" -> stringResource(R.string.group_manage_admin)
                        else -> null
                    }
                    Surface(
                        shape = RoundedCornerShape(14.dp),
                        color = MaterialTheme.colorScheme.surface,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            UserAvatar(
                                url = avatarUrl,
                                displayName = displayName,
                                size = 42.dp,
                                online = online
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(
                                        text = if (isSelf) stringResource(R.string.group_manage_me_suffix, displayName) else displayName,
                                        style = MaterialTheme.typography.bodyLarge,
                                        fontWeight = FontWeight.Medium,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f)
                                    )
                                    if (roleLabel != null) {
                                        Spacer(Modifier.width(6.dp))
                                        RoleBadge(roleLabel)
                                    }
                                }
                                if (member.profile.bio.isNotBlank()) {
                                    Spacer(Modifier.size(3.dp))
                                    Text(
                                        text = member.profile.bio,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                }
                            }
                            val isOwnerProtected = member.role == "owner" && !isSystemAdmin
                            if (canManage && !isSelf && !isOwnerProtected) {
                                IconButton(onClick = { removingMember = member }) {
                                    Icon(
                                        imageVector = Icons.Filled.Delete,
                                        contentDescription = stringResource(R.string.group_manage_remove),
                                        tint = MaterialTheme.colorScheme.error
                                    )
                                }
                            }
                        }
                    }
                }

                if (isGroup) {
                    item(key = "leave_group") {
                        OutlinedButton(
                            onClick = { showExitConfirm = true },
                            enabled = !leaving,
                            colors = ButtonDefaults.outlinedButtonColors(
                                contentColor = MaterialTheme.colorScheme.error
                            ),
                            shape = RoundedCornerShape(14.dp),
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(top = 4.dp)
                        ) {
                            Text(stringResource(R.string.group_manage_leave))
                        }
                    }
                }

                item(key = "advanced_settings") {
                    Surface(
                        shape = RoundedCornerShape(16.dp),
                        color = MaterialTheme.colorScheme.surface,
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(top = 4.dp)
                    ) {
                        Column(modifier = Modifier.fillMaxWidth()) {
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable { settingsExpanded = !settingsExpanded }
                                    .padding(16.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Icon(
                                    imageVector = Icons.Filled.Settings,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.size(18.dp)
                                )
                                Spacer(Modifier.width(8.dp))
                                Text(
                                    text = stringResource(R.string.group_manage_advanced),
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.SemiBold,
                                    modifier = Modifier.weight(1f)
                                )
                                Icon(
                                    imageVector = if (settingsExpanded) {
                                        Icons.Filled.ExpandLess
                                    } else {
                                        Icons.Filled.ExpandMore
                                    },
                                    contentDescription = stringResource(if (settingsExpanded) R.string.group_manage_collapse else R.string.group_manage_expand)
                                )
                            }
                            if (settingsExpanded) {
                                HorizontalDivider(
                                    color = MaterialTheme.colorScheme.outlineVariant
                                )
                                Row(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(16.dp),
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Column(modifier = Modifier.weight(1f)) {
                                        Text(
                                            text = stringResource(R.string.group_manage_autonomy),
                                            style = MaterialTheme.typography.bodyLarge,
                                            fontWeight = FontWeight.Medium
                                        )
                                        Spacer(Modifier.size(2.dp))
                                        Text(
                                            text = stringResource(R.string.group_manage_autonomy_desc),
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant
                                        )
                                        if (!canManage) {
                                            Spacer(Modifier.size(4.dp))
                                            Text(
                                                text = stringResource(R.string.group_only_admin_short),
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant
                                            )
                                        }
                                    }
                                    Spacer(Modifier.width(8.dp))
                                    if (togglingAutonomy) {
                                        CircularProgressIndicator(
                                            modifier = Modifier.size(20.dp),
                                            strokeWidth = 2.dp
                                        )
                                    } else {
                                        Switch(
                                            checked = currentSettings.autonomyEnabled,
                                            onCheckedChange = { checked ->
                                                if (canManage && !togglingAutonomy) {
                                                    togglingAutonomy = true
                                                    scope.launch {
                                                        try {
                                                            val updated = container.apiClient
                                                                .updateConversationSettings(
                                                                    conversationId = conversationId,
                                                                    autonomyEnabled = checked
                                                                )
                                                            container.chatRepository
                                                                .persistConversationSettings(
                                                                    conversationId,
                                                                    updated
                                                                )
                                                            showToast(
                                                                context,
                                                                if (updated.autonomyEnabled) {
                                                                    context.getString(R.string.group_manage_autonomy_on)
                                                                } else {
                                                                    context.getString(R.string.group_manage_autonomy_off)
                                                                }
                                                            )
                                                        } catch (error: Exception) {
                                                            showToast(
                                                                context,
                                                                context.getString(R.string.group_manage_settings_failed, error.message ?: context.getString(R.string.common_check_network))
                                                            )
                                                        } finally {
                                                            togglingAutonomy = false
                                                        }
                                                    }
                                                }
                                            },
                                            enabled = canManage
                                        )
                                    }
                                }
                                HorizontalDivider(
                                    color = MaterialTheme.colorScheme.outlineVariant
                                )
                                Row(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(16.dp),
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(
                                        text = stringResource(R.string.group_manage_breaker),
                                        style = MaterialTheme.typography.bodyMedium,
                                        modifier = Modifier.weight(1f)
                                    )
                                    Text(
                                        text = stringResource(R.string.group_manage_breaker_value, currentSettings.emergencyMaxBotStreak),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    if (showTitleDialog) {
        AlertDialog(
            onDismissRequest = { if (!updatingTitle) showTitleDialog = false },
            title = { Text(stringResource(R.string.group_manage_change_name)) },
            text = {
                OutlinedTextField(
                    value = titleDraft,
                    onValueChange = { titleDraft = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text(stringResource(R.string.chats_group_name)) },
                    singleLine = true
                )
            },
            confirmButton = {
                TextButton(
                    enabled = !updatingTitle && titleDraft.trim().isNotEmpty(),
                    onClick = {
                        val newTitle = titleDraft.trim()
                        if (newTitle.isEmpty()) {
                            showToast(context, context.getString(R.string.group_manage_name_required))
                        } else {
                            updatingTitle = true
                            scope.launch {
                                try {
                                    val updated = container.apiClient.updateConversation(
                                        conversationId = conversationId,
                                        title = newTitle
                                    )
                                    container.chatRepository.upsertConversationDto(updated)
                                    showTitleDialog = false
                                    showToast(context, context.getString(R.string.group_manage_name_updated))
                                } catch (error: Exception) {
                                    showToast(
                                        context,
                                        context.getString(R.string.group_manage_update_failed, error.message ?: context.getString(R.string.common_check_network))
                                    )
                                } finally {
                                    updatingTitle = false
                                }
                            }
                        }
                    }
                ) {
                    if (updatingTitle) {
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
                    enabled = !updatingTitle,
                    onClick = { showTitleDialog = false }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    if (showInviteDialog) {
        AlertDialog(
            onDismissRequest = { if (!inviting) showInviteDialog = false },
            title = { Text(stringResource(R.string.group_manage_invite)) },
            text = {
                MultiFriendSelectionList(
                    friends = inviteCandidates,
                    selectedKeys = inviteSelectedKeys,
                    onToggle = { friend ->
                        val key = friendKey(friend)
                        inviteSelectedKeys = if (key in inviteSelectedKeys) {
                            inviteSelectedKeys - key
                        } else {
                            inviteSelectedKeys + key
                        }
                    },
                    modifier = Modifier.fillMaxWidth()
                )
            },
            confirmButton = {
                TextButton(
                    enabled = !inviting && inviteSelectedKeys.isNotEmpty(),
                    onClick = {
                        if (inviteSelectedKeys.isEmpty()) {
                            showToast(context, context.getString(R.string.group_manage_invite_required))
                        } else {
                            val selected = inviteCandidates.filter {
                                friendKey(it) in inviteSelectedKeys
                            }
                            val userIds = selected.filter { it.type == "user" }.map { it.id }
                            val botIds = selected.filter { it.type == "bot" }.map { it.id }
                            inviting = true
                            scope.launch {
                                try {
                                    val updated = container.apiClient.addConversationMembers(
                                        conversationId = conversationId,
                                        userIds = userIds.takeIf { it.isNotEmpty() },
                                        botIds = botIds.takeIf { it.isNotEmpty() }
                                    )
                                    container.chatRepository.upsertConversationDto(updated)
                                    showInviteDialog = false
                                    inviteSelectedKeys = emptySet()
                                    showToast(context, context.getString(R.string.group_manage_invited, selected.size))
                                } catch (error: Exception) {
                                    showToast(
                                        context,
                                        context.getString(R.string.group_manage_invite_failed, error.message ?: context.getString(R.string.common_check_network))
                                    )
                                } finally {
                                    inviting = false
                                }
                            }
                        }
                    }
                ) {
                    if (inviting) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text(stringResource(R.string.common_invite))
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !inviting,
                    onClick = { showInviteDialog = false }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    removingMember?.let { member ->
        val displayName = member.profile.displayName.ifBlank { stringResource(R.string.group_manage_this_member) }
        AlertDialog(
            onDismissRequest = { if (!removingInProgress) removingMember = null },
            title = { Text(stringResource(R.string.group_manage_remove)) },
            text = { Text(stringResource(R.string.group_manage_remove_confirm, displayName)) },
            confirmButton = {
                TextButton(
                    enabled = !removingInProgress,
                    onClick = {
                        removingInProgress = true
                        scope.launch {
                            try {
                                val updated = container.apiClient.removeConversationMember(
                                    conversationId = conversationId,
                                    memberType = member.type,
                                    memberId = member.profile.id
                                )
                                container.chatRepository.upsertConversationDto(updated)
                                removingMember = null
                                showToast(context, context.getString(R.string.group_manage_removed, displayName))
                            } catch (error: Exception) {
                                showToast(
                                    context,
                                    context.getString(R.string.group_manage_remove_failed, error.message ?: context.getString(R.string.common_check_network))
                                )
                            } finally {
                                removingInProgress = false
                            }
                        }
                    }
                ) {
                    if (removingInProgress) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text(stringResource(R.string.group_manage_remove), color = MaterialTheme.colorScheme.error)
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !removingInProgress,
                    onClick = { removingMember = null }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    if (showExitConfirm) {
        AlertDialog(
            onDismissRequest = { if (!leaving) showExitConfirm = false },
            title = { Text(stringResource(R.string.group_manage_leave)) },
            text = { Text(stringResource(R.string.group_manage_leave_confirm)) },
            confirmButton = {
                TextButton(
                    enabled = !leaving,
                    onClick = {
                        val uid = currentUserId
                        if (uid.isNullOrBlank()) {
                            showToast(context, context.getString(R.string.group_manage_no_user))
                        } else {
                            leaving = true
                            scope.launch {
                                try {
                                    container.apiClient.removeConversationMember(
                                        conversationId = conversationId,
                                        memberType = "user",
                                        memberId = uid
                                    )
                                    container.chatRepository.removeConversationLocally(
                                        conversationId
                                    )
                                    showExitConfirm = false
                                    onExited()
                                } catch (error: Exception) {
                                    showToast(
                                        context,
                                        context.getString(R.string.group_manage_leave_failed, error.message ?: context.getString(R.string.common_check_network))
                                    )
                                } finally {
                                    leaving = false
                                }
                            }
                        }
                    }
                ) {
                    if (leaving) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text(stringResource(R.string.common_exit), color = MaterialTheme.colorScheme.error)
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !leaving,
                    onClick = { showExitConfirm = false }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }
}

@Composable
private fun RoleBadge(label: String) {
    val isOwner = label == stringResource(R.string.group_manage_owner)
    val containerColor = if (isOwner) {
        MaterialTheme.colorScheme.primaryContainer
    } else {
        MaterialTheme.colorScheme.secondaryContainer
    }
    val contentColor = if (isOwner) {
        MaterialTheme.colorScheme.onPrimaryContainer
    } else {
        MaterialTheme.colorScheme.onSecondaryContainer
    }
    Surface(
        shape = RoundedCornerShape(50),
        color = containerColor
    ) {
        Text(
            text = label,
            modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
            style = MaterialTheme.typography.labelSmall,
            color = contentColor
        )
    }
}
