@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.clawchat.v2.ui.room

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
import com.clawchat.v2.AppContainer
import com.clawchat.v2.data.local.BotEntity
import com.clawchat.v2.data.local.UserEntity
import com.clawchat.v2.data.remote.ConversationMember
import com.clawchat.v2.data.remote.ConversationSettings
import com.clawchat.v2.ui.common.MultiFriendSelectionList
import com.clawchat.v2.ui.common.UserAvatar
import com.clawchat.v2.ui.common.buildFriendItems
import com.clawchat.v2.ui.common.friendKey
import com.clawchat.v2.ui.common.parseConversationSettings
import com.clawchat.v2.ui.common.parseMembers
import com.clawchat.v2.ui.common.showToast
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
                title = { Text("群管理", fontWeight = FontWeight.SemiBold) },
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
                                    text = "群聊名称",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Spacer(Modifier.size(2.dp))
                                Text(
                                    text = conversation?.title?.takeIf { it.isNotBlank() } ?: "群聊",
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                Spacer(Modifier.size(4.dp))
                                Text(
                                    text = if (canManage) {
                                        "群主与管理员可以修改群名称、成员与互动设置"
                                    } else {
                                        "仅群主或管理员可修改群资料"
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
                                        contentDescription = "修改群名称"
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
                            text = "群成员（${members.size}）",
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
                                Text("邀请新成员")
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
                        ?: member.profile.displayName.ifBlank { "成员" }
                    val avatarUrl = liveBot?.avatarUrl
                        ?: liveUser?.avatarUrl
                        ?: member.profile.avatarUrl
                    val online = liveBot?.online
                        ?: liveUser?.online
                        ?: member.profile.online
                    val roleLabel = when (member.role) {
                        "owner" -> "群主"
                        "admin" -> "管理员"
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
                                        text = if (isSelf) "$displayName（我）" else displayName,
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
                                        contentDescription = "移除成员",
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
                            Text("退出群聊")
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
                                    text = "高级设置",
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
                                    contentDescription = if (settingsExpanded) "收起" else "展开"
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
                                            text = "群聊自主互动",
                                            style = MaterialTheme.typography.bodyLarge,
                                            fontWeight = FontWeight.Medium
                                        )
                                        Spacer(Modifier.size(2.dp))
                                        Text(
                                            text = "开启后群里的伙伴可以自然接话、发起话题；关闭后仅在 @ 时回复。",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant
                                        )
                                        if (!canManage) {
                                            Spacer(Modifier.size(4.dp))
                                            Text(
                                                text = "仅群主或管理员可修改",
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
                                                                    "已开启群聊自主互动"
                                                                } else {
                                                                    "已关闭群聊自主互动"
                                                                }
                                                            )
                                                        } catch (error: Exception) {
                                                            showToast(
                                                                context,
                                                                "设置更新失败：${error.message ?: "请检查网络"}"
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
                                        text = "异常熔断阈值",
                                        style = MaterialTheme.typography.bodyMedium,
                                        modifier = Modifier.weight(1f)
                                    )
                                    Text(
                                        text = "${currentSettings.emergencyMaxBotStreak} 条连续伙伴消息",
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
            title = { Text("修改群名称") },
            text = {
                OutlinedTextField(
                    value = titleDraft,
                    onValueChange = { titleDraft = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text("群名称") },
                    singleLine = true
                )
            },
            confirmButton = {
                TextButton(
                    enabled = !updatingTitle && titleDraft.trim().isNotEmpty(),
                    onClick = {
                        val newTitle = titleDraft.trim()
                        if (newTitle.isEmpty()) {
                            showToast(context, "群名称不能为空")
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
                                    showToast(context, "群名称已更新")
                                } catch (error: Exception) {
                                    showToast(
                                        context,
                                        "修改失败：${error.message ?: "请检查网络"}"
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
                        Text("保存")
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !updatingTitle,
                    onClick = { showTitleDialog = false }
                ) {
                    Text("取消")
                }
            }
        )
    }

    if (showInviteDialog) {
        AlertDialog(
            onDismissRequest = { if (!inviting) showInviteDialog = false },
            title = { Text("邀请新成员") },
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
                            showToast(context, "请至少选择一位好友")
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
                                    showToast(context, "已邀请 ${selected.size} 位成员")
                                } catch (error: Exception) {
                                    showToast(
                                        context,
                                        "邀请失败：${error.message ?: "请检查网络"}"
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
                        Text("邀请")
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !inviting,
                    onClick = { showInviteDialog = false }
                ) {
                    Text("取消")
                }
            }
        )
    }

    removingMember?.let { member ->
        val displayName = member.profile.displayName.ifBlank { "该成员" }
        AlertDialog(
            onDismissRequest = { if (!removingInProgress) removingMember = null },
            title = { Text("移除成员") },
            text = { Text("确定将 $displayName 移出群聊吗？") },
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
                                showToast(context, "已移除 $displayName")
                            } catch (error: Exception) {
                                showToast(
                                    context,
                                    "移除失败：${error.message ?: "请检查网络"}"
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
                        Text("移除", color = MaterialTheme.colorScheme.error)
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !removingInProgress,
                    onClick = { removingMember = null }
                ) {
                    Text("取消")
                }
            }
        )
    }

    if (showExitConfirm) {
        AlertDialog(
            onDismissRequest = { if (!leaving) showExitConfirm = false },
            title = { Text("退出群聊") },
            text = { Text("退出后将不再接收该群消息，确定退出吗？") },
            confirmButton = {
                TextButton(
                    enabled = !leaving,
                    onClick = {
                        val uid = currentUserId
                        if (uid.isNullOrBlank()) {
                            showToast(context, "无法获取当前用户信息")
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
                                        "退出失败：${error.message ?: "请检查网络"}"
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
                        Text("退出", color = MaterialTheme.colorScheme.error)
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !leaving,
                    onClick = { showExitConfirm = false }
                ) {
                    Text("取消")
                }
            }
        )
    }
}

@Composable
private fun RoleBadge(label: String) {
    val isOwner = label == "群主"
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
