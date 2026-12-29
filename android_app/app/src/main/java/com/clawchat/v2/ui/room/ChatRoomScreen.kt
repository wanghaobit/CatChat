@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class
)

package com.clawchat.v2.ui.room

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.AlternateEmail
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Error
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.clawchat.v2.AppContainer
import com.clawchat.v2.data.local.ConversationEntity
import com.clawchat.v2.data.local.MessageEntity
import com.clawchat.v2.data.repo.OutboxState
import com.clawchat.v2.ui.common.AuthImage
import com.clawchat.v2.ui.common.FriendRow
import com.clawchat.v2.ui.common.FriendItem
import com.clawchat.v2.ui.common.FullscreenImageViewerDialog
import com.clawchat.v2.ui.common.UserAvatar
import com.clawchat.v2.ui.common.applyMentionSelection
import com.clawchat.v2.ui.common.copyUriToTempImageFile
import com.clawchat.v2.ui.common.formatChatTime
import com.clawchat.v2.ui.common.isOwnMessage
import com.clawchat.v2.ui.common.messagePreviewText
import com.clawchat.v2.ui.common.otherDirectMember
import com.clawchat.v2.ui.common.parseMembers
import com.clawchat.v2.ui.common.parseSingleAttachment
import com.clawchat.v2.ui.common.resolveMentionedBotIds
import com.clawchat.v2.ui.common.shouldOpenMentionPicker
import com.clawchat.v2.ui.common.shouldShowTimeDivider
import com.clawchat.v2.ui.common.showToast
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
fun ChatRoomScreen(
    container: AppContainer,
    conversationId: String,
    onBack: () -> Unit,
    onOpenSearch: () -> Unit,
    onOpenGroupManage: () -> Unit,
    highlightMessageId: String? = null,
    onHighlightConsumed: () -> Unit = {}
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val conversation by remember(conversationId) {
        container.chatRepository.observeConversation(conversationId)
    }.collectAsState(initial = null)
    val messages by remember(conversationId) {
        container.chatRepository.observeMessages(conversationId)
    }.collectAsState(initial = emptyList())
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val typingMap by container.chatRepository.typingActors.collectAsState()
    val typingActors = typingMap[conversationId].orEmpty()
    val currentUser = remember { container.prefs.currentUser() }
    val currentUserId = currentUser?.id
    val isAdmin = currentUser?.role == "admin"
    val isGroup = conversation?.type == "group"
    val members = remember(conversation?.membersJson) {
        parseMembers(conversation?.membersJson ?: "[]")
    }
    val botMap = remember(bots) { bots.associateBy { it.id } }
    val userMap = remember(users) { users.associateBy { it.id } }
    val other = remember(conversation, currentUserId) {
        conversation?.takeIf { it.type == "direct" }?.let {
            otherDirectMember(it, currentUserId)
        }
    }
    val liveBot = other?.profile?.id?.let { botMap[it] }
    val liveUser = other?.profile?.id?.let { userMap[it] }
    val title = if (isGroup) {
        conversation?.title?.takeIf { it.isNotBlank() } ?: "群聊"
    } else {
        liveBot?.displayName?.takeIf { it.isNotBlank() }
            ?: liveUser?.displayName?.takeIf { it.isNotBlank() }
            ?: other?.profile?.displayName?.takeIf { it.isNotBlank() }
            ?: conversation?.title?.takeIf { it.isNotBlank() }
            ?: "聊天"
    }
    val otherOnline = if (isGroup) {
        false
    } else {
        liveBot?.online ?: liveUser?.online ?: other?.profile?.online ?: false
    }
    val subtitle = when {
        typingActors.isNotEmpty() -> {
            val names = typingActors.joinToString("、") {
                it.displayName.ifBlank { "对方" }
            }
            "$names 正在输入..."
        }
        !isGroup -> if (otherOnline) "在线" else "离线"
        members.isNotEmpty() -> "${members.size} 位成员"
        else -> ""
    }

    val listState = rememberLazyListState()
    var firstScrollDone by remember(conversationId) { mutableStateOf(false) }
    var selectedMessage by remember { mutableStateOf<MessageEntity?>(null) }
    var replyTarget by remember { mutableStateOf<MessageEntity?>(null) }
    var viewerMessage by remember { mutableStateOf<MessageEntity?>(null) }
    var inputText by remember(conversationId) { mutableStateOf("") }
    var mentionedBotIds by remember(conversationId) { mutableStateOf(setOf<String>()) }
    var showMentionPicker by remember(conversationId) { mutableStateOf(false) }
    var imageSending by remember { mutableStateOf(false) }
    var highlightedMessageKey by remember(conversationId) { mutableStateOf<String?>(null) }

    val mentionCandidates = remember(members, currentUserId, isGroup) {
        if (!isGroup) {
            emptyList()
        } else {
            members.filterNot { it.type == "user" && it.profile.id == currentUserId }
        }
    }

    val lookup = remember(messages) {
        val map = HashMap<String, MessageEntity>()
        for (message in messages) {
            map[message.id] = message
            message.serverId?.let { map[it] = message }
            message.clientNonce?.let { map[it] = message }
        }
        map
    }

    val isAtBottom by remember {
        androidx.compose.runtime.derivedStateOf {
            val layoutInfo = listState.layoutInfo
            if (layoutInfo.totalItemsCount == 0) {
                true
            } else {
                val lastVisible = layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: -1
                lastVisible >= layoutInfo.totalItemsCount - 1
            }
        }
    }

    LaunchedEffect(conversationId) {
        container.chatRepository.markConversationOpen(conversationId)
        runCatching { container.chatRepository.fetchNewMessages(conversationId) }
    }

    DisposableEffect(conversationId) {
        onDispose {
            container.chatRepository.markConversationClosed(conversationId)
            container.chatRepository.clearTyping(conversationId)
        }
    }

    LaunchedEffect(conversationId, messages.size) {
        if (messages.isEmpty()) return@LaunchedEffect
        val last = messages.last()
        if (!firstScrollDone) {
            if (highlightMessageId.isNullOrBlank()) {
                listState.scrollToItem(messages.lastIndex)
            }
            firstScrollDone = true
        } else if (
            highlightMessageId.isNullOrBlank() &&
            (isAtBottom || isOwnMessage(last, currentUserId))
        ) {
            listState.animateScrollToItem(messages.lastIndex)
        }
    }

    LaunchedEffect(highlightMessageId, messages) {
        val targetId = highlightMessageId
        if (targetId.isNullOrBlank()) return@LaunchedEffect
        val index = messages.indexOfFirst {
            it.id == targetId || it.serverId == targetId || it.clientNonce == targetId
        }
        if (index >= 0) {
            val target = messages[index]
            highlightedMessageKey = target.clientNonce ?: target.id
            listState.animateScrollToItem(index)
            delay(1_800L)
            highlightedMessageKey = null
            onHighlightConsumed()
        } else if (messages.isNotEmpty()) {
            onHighlightConsumed()
        }
    }

    val imagePickerLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickVisualMedia()
    ) { uri ->
        if (uri != null) {
            imageSending = true
            scope.launch {
                val file = withContext(Dispatchers.IO) {
                    copyUriToTempImageFile(context, uri)
                }
                if (file == null) {
                    showToast(context, "读取图片失败")
                } else {
                    val replyId = replyTarget?.let { it.serverId ?: it.id }
                    val mentions = resolveMentionedBotIds(
                        text = inputText,
                        members = members,
                        pickedBotIds = mentionedBotIds
                    )
                    val result = runCatching {
                        container.chatRepository.sendImageMessage(
                            conversationId = conversationId,
                            localMediaPath = file.absolutePath,
                            replyToId = replyId,
                            mentionedBotIds = mentions
                        )
                    }
                    if (result.isFailure) {
                        showToast(context, "发送图片失败")
                    }
                    replyTarget = null
                    mentionedBotIds = emptySet()
                    showMentionPicker = false
                }
                imageSending = false
            }
        }
    }

    fun sendTextMessage() {
        val text = inputText.trim()
        if (text.isEmpty()) return
        if (conversation == null) {
            showToast(context, "会话加载中，请稍候")
            return
        }
        val replyId = replyTarget?.let { it.serverId ?: it.id }
        val mentions = resolveMentionedBotIds(
            text = text,
            members = members,
            pickedBotIds = mentionedBotIds
        )
        inputText = ""
        replyTarget = null
        mentionedBotIds = emptySet()
        showMentionPicker = false
        scope.launch {
            runCatching {
                container.chatRepository.sendTextMessage(
                    conversationId = conversationId,
                    text = text,
                    replyToId = replyId,
                    mentionedBotIds = mentions
                )
            }.onFailure {
                showToast(context, "发送失败")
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
                        Text(
                            text = title,
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                        if (subtitle.isNotBlank()) {
                            Text(
                                text = subtitle,
                                style = MaterialTheme.typography.labelSmall,
                                color = if (typingActors.isNotEmpty()) {
                                    MaterialTheme.colorScheme.primary
                                } else {
                                    MaterialTheme.colorScheme.onSurfaceVariant
                                },
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                        }
                    }
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = "返回"
                        )
                    }
                },
                actions = {
                    IconButton(onClick = onOpenSearch) {
                        Icon(
                            imageVector = Icons.Filled.Search,
                            contentDescription = "搜索聊天记录"
                        )
                    }
                    if (isGroup) {
                        IconButton(onClick = onOpenGroupManage) {
                            Icon(
                                imageVector = Icons.Filled.Settings,
                                contentDescription = "群设置"
                            )
                        }
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.surface
                )
            )
        },
        bottomBar = {
            ChatInputBar(
                isGroup = isGroup,
                inputText = inputText,
                onInputChange = { newValue ->
                    val opensMention = isGroup &&
                        shouldOpenMentionPicker(inputText, newValue)
                    inputText = newValue
                    if (opensMention) showMentionPicker = true
                },
                replyTarget = replyTarget,
                onCancelReply = { replyTarget = null },
                showMentionPicker = showMentionPicker && isGroup,
                mentionCandidates = mentionCandidates,
                onMentionSelected = { member ->
                    inputText = applyMentionSelection(
                        inputText,
                        member.profile.displayName.ifBlank { "成员" }
                    )
                    if (member.type == "bot") {
                        mentionedBotIds = mentionedBotIds + member.profile.id
                    }
                    showMentionPicker = false
                },
                onMentionButtonClick = {
                    if (isGroup) showMentionPicker = !showMentionPicker
                },
                onPickImage = {
                    if (!imageSending) {
                        imagePickerLauncher.launch(
                            PickVisualMediaRequest(
                                ActivityResultContracts.PickVisualMedia.ImageOnly
                            )
                        )
                    }
                },
                imageSending = imageSending,
                onSend = { sendTextMessage() }
            )
        }
    ) { innerPadding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            if (messages.isEmpty()) {
                Column(
                    modifier = Modifier.align(Alignment.Center),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    Text(
                        text = "还没有消息",
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    Text(
                        text = "打个招呼，开始聊天吧",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.75f)
                    )
                }
            } else {
                LazyColumn(
                    state = listState,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    itemsIndexed(
                        items = messages,
                        key = { _, message -> message.clientNonce ?: message.id }
                    ) { index, message ->
                        val mine = isOwnMessage(message, currentUserId)
                        val previousCreatedAt = if (index > 0) {
                            messages[index - 1].createdAt
                        } else {
                            null
                        }
                        Column(modifier = Modifier.fillMaxWidth()) {
                            if (
                                shouldShowTimeDivider(
                                    previousCreatedAt = previousCreatedAt,
                                    currentCreatedAt = message.createdAt
                                )
                            ) {
                                ChatTimeDivider(createdAt = message.createdAt)
                            }
                            ChatMessageItem(
                                message = message,
                                isMine = mine,
                                isGroup = isGroup,
                                quotedMessage = message.replyToId?.let { lookup[it] },
                                highlighted = highlightedMessageKey != null &&
                                    highlightedMessageKey == (message.clientNonce ?: message.id),
                                onLongPress = {
                                    if (!message.deletedOnServer) {
                                        selectedMessage = message
                                    }
                                },
                                onImageClick = { viewerMessage = message },
                                onRetry = {
                                    scope.launch {
                                        container.chatRepository.retryFailedMessage(message.id)
                                    }
                                }
                            )
                        }
                    }
                }
            }
        }
    }

    selectedMessage?.let { message ->
        MessageActionDialog(
            message = message,
            isMine = isOwnMessage(message, currentUserId),
            isAdmin = isAdmin,
            onDismiss = { selectedMessage = null },
            onCopy = {
                val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                clipboard.setPrimaryClip(
                    ClipData.newPlainText("消息", message.text.orEmpty())
                )
                selectedMessage = null
                showToast(context, "已复制到剪贴板")
            },
            onReply = {
                replyTarget = message
                selectedMessage = null
                showMentionPicker = false
            },
            onDeleteLocal = {
                selectedMessage = null
                scope.launch {
                    container.chatRepository.deleteMessageLocally(message.id)
                }
            },
            onRecall = {
                selectedMessage = null
                val serverId = message.serverId
                if (serverId.isNullOrBlank()) {
                    showToast(context, "消息尚未发送成功，无法撤回")
                } else {
                    scope.launch {
                        val ok = container.chatRepository.recallMessage(
                            conversationId,
                            serverId
                        )
                        if (!ok) {
                            showToast(context, "撤回失败，请稍后重试")
                        }
                    }
                }
            }
        )
    }

    val viewer = viewerMessage
    if (viewer != null) {
        val attachment = parseSingleAttachment(viewer.attachmentJson)
        val localFile = viewer.localMediaPath
            ?.takeIf { it.isNotBlank() }
            ?.let { File(it) }
            ?.takeIf { it.isFile }
        val source = localFile?.absolutePath
            ?: attachment?.url?.takeIf { it.isNotBlank() }
                ?.let { container.prefs.resolveUrl(it) }
            ?: ""
        if (source.isNotBlank()) {
            FullscreenImageViewerDialog(
                imageUrlOrLocalPath = source,
                filename = attachment?.filename,
                mediaRepository = container.mediaRepository,
                onDismiss = { viewerMessage = null }
            )
        }
    }
}

@Composable
private fun ChatTimeDivider(createdAt: Long) {
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 2.dp),
        contentAlignment = Alignment.Center
    ) {
        Surface(
            shape = RoundedCornerShape(50),
            color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.75f)
        ) {
            Text(
                text = formatChatTime(createdAt),
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 3.dp),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
    }
}

@Composable
private fun ChatMessageItem(
    message: MessageEntity,
    isMine: Boolean,
    isGroup: Boolean,
    quotedMessage: MessageEntity?,
    highlighted: Boolean,
    onLongPress: () -> Unit,
    onImageClick: () -> Unit,
    onRetry: () -> Unit
) {
    if (message.deletedOnServer) {
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .padding(vertical = 4.dp),
            contentAlignment = Alignment.Center
        ) {
            Surface(
                shape = RoundedCornerShape(50),
                color = MaterialTheme.colorScheme.surfaceVariant
            ) {
                Text(
                    text = "已撤回一条消息",
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }
        return
    }

    val bubbleColor = if (isMine) {
        MaterialTheme.colorScheme.primary
    } else {
        MaterialTheme.colorScheme.surface
    }
    val contentColor = if (isMine) {
        MaterialTheme.colorScheme.onPrimary
    } else {
        MaterialTheme.colorScheme.onSurface
    }
    val quoteBg = if (isMine) {
        MaterialTheme.colorScheme.onPrimary.copy(alpha = 0.16f)
    } else {
        MaterialTheme.colorScheme.surfaceVariant
    }
    val quoteText = if (isMine) {
        MaterialTheme.colorScheme.onPrimary.copy(alpha = 0.9f)
    } else {
        MaterialTheme.colorScheme.onSurfaceVariant
    }
    val bubbleShape = if (isMine) {
        RoundedCornerShape(
            topStart = 16.dp,
            topEnd = 16.dp,
            bottomStart = 16.dp,
            bottomEnd = 4.dp
        )
    } else {
        RoundedCornerShape(
            topStart = 16.dp,
            topEnd = 16.dp,
            bottomStart = 4.dp,
            bottomEnd = 16.dp
        )
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .then(
                if (highlighted) {
                    Modifier
                        .clip(RoundedCornerShape(14.dp))
                        .background(
                            MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.45f)
                        )
                        .padding(4.dp)
                } else {
                    Modifier
                }
            ),
        horizontalArrangement = if (isMine) Arrangement.End else Arrangement.Start,
        verticalAlignment = Alignment.Top
    ) {
        if (!isMine) {
            UserAvatar(
                url = message.senderAvatarUrl,
                displayName = message.senderName.ifBlank { "好友" },
                size = 38.dp
            )
            Spacer(Modifier.width(8.dp))
        }
        Column(
            modifier = Modifier.widthIn(max = 300.dp),
            horizontalAlignment = if (isMine) Alignment.End else Alignment.Start
        ) {
            if (!isMine && isGroup) {
                Text(
                    text = message.senderName.ifBlank { "好友" },
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(start = 4.dp, bottom = 2.dp)
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (isMine) {
                    OutboxStatusIndicator(
                        status = message.sendStatus,
                        onRetry = onRetry
                    )
                    if (
                        message.sendStatus == OutboxState.SENDING ||
                        message.sendStatus == OutboxState.FAILED
                    ) {
                        Spacer(Modifier.width(4.dp))
                    }
                }
                Surface(
                    shape = bubbleShape,
                    color = bubbleColor,
                    shadowElevation = if (isMine) 0.dp else 1.dp,
                    modifier = Modifier.combinedClickable(
                        onClick = {
                            if (message.messageType == "image") onImageClick()
                        },
                        onLongClick = onLongPress
                    )
                ) {
                    Column(
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp)
                    ) {
                        if (message.replyToId != null) {
                            Column(
                                modifier = Modifier
                                    .clip(RoundedCornerShape(8.dp))
                                    .background(quoteBg)
                                    .padding(horizontal = 8.dp, vertical = 5.dp)
                            ) {
                                Text(
                                    text = "${quotedMessage?.senderName?.takeIf { it.isNotBlank() } ?: "消息"}: ${messagePreviewText(quotedMessage)}",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = quoteText,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                            Spacer(Modifier.height(6.dp))
                        }
                        if (message.messageType == "image") {
                            val attachment = parseSingleAttachment(message.attachmentJson)
                            val localFile = message.localMediaPath
                                ?.takeIf { it.isNotBlank() }
                                ?.let { File(it) }
                                ?.takeIf { it.isFile }
                            val model: Any? = localFile ?: attachment?.url
                            AuthImage(
                                model = model,
                                contentDescription = "图片消息",
                                modifier = Modifier
                                    .width(210.dp)
                                    .height(190.dp),
                                shape = RoundedCornerShape(12.dp),
                                contentScale = ContentScale.Crop
                            )
                            val caption = message.text?.trim().orEmpty()
                            if (caption.isNotEmpty()) {
                                Spacer(Modifier.height(6.dp))
                                Text(
                                    text = caption,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = contentColor
                                )
                            }
                        } else {
                            Text(
                                text = message.text.orEmpty(),
                                style = MaterialTheme.typography.bodyMedium,
                                color = contentColor
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun OutboxStatusIndicator(
    status: String,
    onRetry: () -> Unit
) {
    when (status) {
        OutboxState.SENDING -> {
            CircularProgressIndicator(
                modifier = Modifier.size(14.dp),
                strokeWidth = 2.dp
            )
        }
        OutboxState.FAILED -> {
            IconButton(
                onClick = onRetry,
                modifier = Modifier.size(26.dp)
            ) {
                Icon(
                    imageVector = Icons.Filled.Error,
                    contentDescription = "重发消息",
                    tint = MaterialTheme.colorScheme.error,
                    modifier = Modifier.size(20.dp)
                )
            }
        }
    }
}

@Composable
private fun MessageActionDialog(
    message: MessageEntity,
    isMine: Boolean,
    isAdmin: Boolean,
    onDismiss: () -> Unit,
    onCopy: () -> Unit,
    onReply: () -> Unit,
    onDeleteLocal: () -> Unit,
    onRecall: () -> Unit
) {
    val hasText = !message.text.isNullOrBlank()
    val canRecall = !message.deletedOnServer &&
        !message.serverId.isNullOrBlank() &&
        ((isMine && message.sendStatus == OutboxState.SENT) || isAdmin)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("消息操作") },
        text = {
            Column {
                if (hasText) {
                    TextButton(
                        onClick = onCopy,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text("复制", modifier = Modifier.fillMaxWidth())
                    }
                }
                TextButton(
                    onClick = onReply,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text("引用回复", modifier = Modifier.fillMaxWidth())
                }
                TextButton(
                    onClick = onDeleteLocal,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text("仅本地删除", modifier = Modifier.fillMaxWidth())
                }
                if (canRecall) {
                    TextButton(
                        onClick = onRecall,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(
                            text = "撤回",
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.fillMaxWidth()
                        )
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("取消") }
        }
    )
}

@Composable
private fun ChatInputBar(
    isGroup: Boolean,
    inputText: String,
    onInputChange: (String) -> Unit,
    replyTarget: MessageEntity?,
    onCancelReply: () -> Unit,
    showMentionPicker: Boolean,
    mentionCandidates: List<com.clawchat.v2.data.remote.ConversationMember>,
    onMentionSelected: (com.clawchat.v2.data.remote.ConversationMember) -> Unit,
    onMentionButtonClick: () -> Unit,
    onPickImage: () -> Unit,
    imageSending: Boolean,
    onSend: () -> Unit
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.surface)
            .navigationBarsPadding()
            .imePadding()
    ) {
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        if (showMentionPicker && isGroup) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 6.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween
                ) {
                    Text(
                        text = "选择要 @ 的成员",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    TextButton(onClick = onMentionButtonClick) {
                        Text("收起")
                    }
                }
                if (mentionCandidates.isEmpty()) {
                    Text(
                        text = "群里还没有其他成员",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(vertical = 6.dp)
                    )
                } else {
                    LazyColumn(
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(max = 200.dp)
                    ) {
                        items(
                            items = mentionCandidates,
                            key = { "${it.type}:${it.profile.id}" }
                        ) { member ->
                            FriendRow(
                                friend = FriendItem(
                                    id = member.profile.id,
                                    type = member.type,
                                    displayName = member.profile.displayName
                                        .ifBlank { "成员" },
                                    avatarUrl = member.profile.avatarUrl,
                                    online = member.profile.online,
                                    bio = member.profile.bio
                                ),
                                onClick = { onMentionSelected(member) }
                            )
                        }
                    }
                }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
        if (replyTarget != null) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f))
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "回复 ${replyTarget.senderName.ifBlank { "好友" }}",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.primary
                    )
                    Text(
                        text = messagePreviewText(replyTarget),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                IconButton(
                    onClick = onCancelReply,
                    modifier = Modifier.size(28.dp)
                ) {
                    Icon(
                        imageVector = Icons.Filled.Close,
                        contentDescription = "取消引用"
                    )
                }
            }
        }
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 6.dp, vertical = 6.dp),
            verticalAlignment = Alignment.Bottom
        ) {
            IconButton(
                onClick = onPickImage,
                enabled = !imageSending
            ) {
                if (imageSending) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(18.dp),
                        strokeWidth = 2.dp
                    )
                } else {
                    Icon(
                        imageVector = Icons.Filled.Image,
                        contentDescription = "发送图片",
                        tint = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
            if (isGroup) {
                IconButton(onClick = onMentionButtonClick) {
                    Icon(
                        imageVector = Icons.Filled.AlternateEmail,
                        contentDescription = "提及成员",
                        tint = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
            OutlinedTextField(
                value = inputText,
                onValueChange = onInputChange,
                modifier = Modifier.weight(1f),
                placeholder = {
                    Text(if (isGroup) "说点什么… 输入 @ 提及伙伴" else "说点什么…")
                },
                maxLines = 4,
                shape = RoundedCornerShape(20.dp)
            )
            IconButton(
                onClick = onSend,
                enabled = inputText.isNotBlank()
            ) {
                Icon(
                    imageVector = Icons.AutoMirrored.Filled.Send,
                    contentDescription = "发送",
                    tint = if (inputText.isNotBlank()) {
                        MaterialTheme.colorScheme.primary
                    } else {
                        MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.4f)
                    }
                )
            }
        }
    }
}
