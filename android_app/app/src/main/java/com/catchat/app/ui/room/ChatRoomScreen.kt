@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class
)

package com.catchat.app.ui.room
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.SystemClock
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.AlternateEmail
import androidx.compose.material.icons.filled.AttachFile
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Error
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.outlined.Backspace
import androidx.compose.material.icons.outlined.Keyboard
import androidx.compose.material.icons.outlined.SentimentSatisfied
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.catchat.app.AppContainer
import com.catchat.app.CatChatNotificationHelper
import com.catchat.app.data.local.ConversationEntity
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.CardActionRequest
import com.catchat.app.data.remote.SlashCommandDescriptor
import com.catchat.app.data.remote.SlashCommandReceipt
import com.catchat.app.data.remote.WorldObservableEvent
import com.catchat.app.data.remote.WorldUserView
import com.catchat.app.data.repo.ChatRepository
import com.catchat.app.data.repo.FavoriteSticker
import com.catchat.app.data.repo.OutboxState
import com.catchat.app.ui.common.AuthImage
import com.catchat.app.ui.common.CatEmojiItem
import com.catchat.app.ui.common.CatEmojiPack
import com.catchat.app.ui.common.CatEmojiText
import com.catchat.app.ui.common.catEmojisForPack
import com.catchat.app.ui.common.deleteLastCatEmojiOrChar
import com.catchat.app.ui.common.stickerCollectMessageRes
import com.catchat.app.ui.common.CompactInputField
import com.catchat.app.ui.common.FriendRow
import com.catchat.app.ui.common.FriendItem
import com.catchat.app.ui.common.FullscreenImageViewerDialog
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.UnreadJumpState
import com.catchat.app.ui.common.ViewerImageItem
import com.catchat.app.ui.common.applyMentionSelection
import com.catchat.app.ui.common.builtinSlashCommands
import com.catchat.app.ui.common.computeImageThumbnailDp
import com.catchat.app.ui.common.computeUnreadJumpState
import com.catchat.app.ui.common.copyUriToOutgoingFile
import com.catchat.app.ui.common.copyUriToTempImageFile
import com.catchat.app.ui.common.filterSlashCommands
import com.catchat.app.ui.common.formatBotStatusLabel
import com.catchat.app.ui.common.formatChatTime
import com.catchat.app.ui.common.formatObservableEventSummary
import com.catchat.app.ui.common.filterActiveObservableEvents
import com.catchat.app.ui.common.isOwnMessage
import com.catchat.app.ui.common.isReadOnlyWorldMembersMode
import com.catchat.app.ui.common.isWorldConversationKind
import com.catchat.app.ui.common.languageTagFor
import com.catchat.app.ui.common.localizePreviewToken
import com.catchat.app.ui.common.localizeSlashCommands
import com.catchat.app.ui.common.localizedBuiltinSlashCommands
import com.catchat.app.ui.common.localizedMessagePreviewText
import com.catchat.app.ui.common.otherDirectMember
import com.catchat.app.ui.common.parseCardPayload
import com.catchat.app.ui.common.parseMembers
import com.catchat.app.ui.common.parseSingleAttachment
import com.catchat.app.ui.common.remainingClosingSeconds
import com.catchat.app.ui.common.resolveMentionedBotIds
import com.catchat.app.ui.common.shouldOpenMentionPicker
import com.catchat.app.ui.common.shouldExitArchivedWorldConversation
import com.catchat.app.ui.common.shouldShowGroupManageButton
import com.catchat.app.ui.common.shouldShowTimeDivider
import com.catchat.app.ui.common.showToast
import com.catchat.app.ui.common.worldChatArchiveMessageRes
import com.catchat.app.ui.common.worldObservableEventsForPlace
import com.catchat.app.ui.common.skillSlashCommands
import com.catchat.app.ui.common.slashCommandFillText
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private data class SlashReceiptEntry(
    val id: Long,
    val receipt: SlashCommandReceipt,
    val targetBotId: String?
)

private fun formatRecordingElapsed(elapsedMs: Long): String {
    val seconds = (elapsedMs / 1000L).coerceAtLeast(0L)
    val minutes = seconds / 60L
    val rem = seconds % 60L
    return String.format(java.util.Locale.US, "%02d:%02d", minutes, rem)
}

fun shouldAutoScrollToBottom(
    firstScrollDone: Boolean,
    highlightMessageId: String?,
    previousLastMessageId: String?,
    currentLastMessageId: String?,
    isAtBottom: Boolean,
    isOwnLastMessage: Boolean
): Boolean {
    if (!firstScrollDone) {
        return highlightMessageId.isNullOrBlank()
    }
    if (!highlightMessageId.isNullOrBlank()) {
        return false
    }
    if (
        currentLastMessageId == null ||
        currentLastMessageId == previousLastMessageId
    ) {
        return false
    }
    return isAtBottom || isOwnLastMessage
}

private enum class EmojiPanelTab(
    val labelRes: Int,
    val pack: CatEmojiPack?
) {
    CATGIRL(R.string.cat_emoji_tab_catgirl, CatEmojiPack.CATGIRL),
    FAVORITES(R.string.cat_emoji_tab_favorites, null),
    CREAM(R.string.cat_emoji_tab_cream, CatEmojiPack.CREAM),
    ORANGE(R.string.cat_emoji_tab_orange, CatEmojiPack.ORANGE),
    INK(R.string.cat_emoji_tab_ink, CatEmojiPack.INK)
}

@Composable
fun ChatRoomScreen(
    container: AppContainer,
    conversationId: String,
    onBack: () -> Unit,
    onOpenSearch: () -> Unit,
    onOpenGroupManage: () -> Unit,
    highlightMessageId: String? = null,
    onHighlightConsumed: () -> Unit = {},
    onOpenProfile: (String, String) -> Unit = { _, _ -> }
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
    val closingConversations by container.chatRepository.closingConversations
        .collectAsState(initial = emptyMap())
    val currentUser = remember { container.prefs.currentUser() }
    val currentUserId = currentUser?.id
    val isAdmin = currentUser?.role == "admin"
    val isGroup = conversation?.type == "group"
    val isWorldChat = isWorldConversationKind(conversation?.kind)
    val closingState = if (isWorldChat) {
        closingConversations[conversationId]
    } else {
        null
    }
    val worldView by remember(conversationId, isWorldChat) {
        if (isWorldChat) {
            container.worldRepository.worldView
        } else {
            flowOf<WorldUserView?>(null)
        }
    }.collectAsState(initial = null)
    val rawObservableEvents = remember(
        isWorldChat,
        conversation?.worldPlaceId,
        worldView
    ) {
        if (isWorldChat) {
            worldObservableEventsForPlace(
                worldView,
                conversation?.worldPlaceId
            )
        } else {
            emptyList()
        }
    }
    var worldEventClockTick by remember(conversationId) {
        mutableStateOf(0L)
    }
    val worldViewBaseNowMs = worldView?.nowMs ?: 0L
    val worldViewReceivedAtElapsed = remember(worldView) {
        SystemClock.elapsedRealtime()
    }
    val observableEvents = remember(
        rawObservableEvents,
        worldViewBaseNowMs,
        worldViewReceivedAtElapsed,
        worldEventClockTick
    ) {
        val serverNow = if (worldViewBaseNowMs > 0L) {
            worldViewBaseNowMs +
                (SystemClock.elapsedRealtime() - worldViewReceivedAtElapsed)
        } else {
            System.currentTimeMillis()
        }
        filterActiveObservableEvents(rawObservableEvents, serverNow)
    }
    LaunchedEffect(observableEvents) {
        val nextExpiry = observableEvents
            .mapNotNull { event ->
                event.expiresAt.takeIf { it > 0L }
            }
            .minOrNull() ?: return@LaunchedEffect
        val serverNow = if (worldViewBaseNowMs > 0L) {
            worldViewBaseNowMs +
                (SystemClock.elapsedRealtime() - worldViewReceivedAtElapsed)
        } else {
            System.currentTimeMillis()
        }
        val waitMs = nextExpiry - serverNow
        if (waitMs > 0L) {
            delay(waitMs + 100L)
        }
        worldEventClockTick += 1L
    }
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
        conversation?.title?.takeIf { it.isNotBlank() } ?: stringResource(R.string.chat_group)
    } else {
        liveBot?.displayName?.takeIf { it.isNotBlank() }
            ?: liveUser?.displayName?.takeIf { it.isNotBlank() }
            ?: other?.profile?.displayName?.takeIf { it.isNotBlank() }
            ?: conversation?.title?.takeIf { it.isNotBlank() }
            ?: stringResource(R.string.chat_title)
    }
    val otherOnline = if (isGroup) {
        false
    } else {
        liveBot?.online ?: liveUser?.online ?: other?.profile?.online ?: false
    }
    val botStatusLabel = if (!isGroup) {
        liveBot?.let {
            formatBotStatusLabel(it.statusEmoji, it.statusText)
        }.orEmpty()
    } else {
        ""
    }
    val subtitle = when {
        typingActors.isNotEmpty() -> {
            val names = typingActors.joinToString("、") {
                it.displayName.ifBlank { context.getString(R.string.chat_other) }
            }
            context.getString(R.string.chat_typing, names)
        }
        !isGroup && botStatusLabel.isNotBlank() -> botStatusLabel
        !isGroup -> if (otherOnline) context.getString(R.string.chat_online) else context.getString(R.string.chat_offline)
        isWorldChat && members.isNotEmpty() -> context.getString(
            R.string.world_chat_subtitle_members,
            members.size
        )
        members.isNotEmpty() -> context.getString(R.string.chat_members_count, members.size)
        else -> ""
    }
    val directProfileType = other?.type
    val directProfileId = other?.profile?.id
    val canOpenDirectProfile = !isGroup && !directProfileId.isNullOrBlank()

    val listState = rememberLazyListState()
    var firstScrollDone by remember(conversationId) { mutableStateOf(false) }
    var previousLastMessageId by remember(conversationId) {
        mutableStateOf<String?>(null)
    }
    var selectedMessage by remember { mutableStateOf<MessageEntity?>(null) }
    var showWorldMembersDialog by remember(conversationId) { mutableStateOf(false) }
    var showWorldObservableDialog by remember(conversationId) { mutableStateOf(false) }
    var archiveHandled by remember(conversationId) { mutableStateOf(false) }
    var closingRemainingSeconds by remember(conversationId) {
        mutableStateOf(0)
    }
    LaunchedEffect(closingState) {
        if (closingState == null) {
            closingRemainingSeconds = 0
            return@LaunchedEffect
        }
        while (true) {
            val remaining = remainingClosingSeconds(
                closingState,
                SystemClock.elapsedRealtime()
            )
            closingRemainingSeconds = remaining
            if (remaining <= 0) {
                delay(1_000L)
                runCatching {
                    container.chatRepository.refreshConversations()
                }
                break
            }
            delay(250L)
        }
    }
    var replyTarget by remember { mutableStateOf<MessageEntity?>(null) }
    var viewerMessage by remember { mutableStateOf<MessageEntity?>(null) }
    var inputText by remember(conversationId) { mutableStateOf("") }
    var mentionedBotIds by remember(conversationId) { mutableStateOf(setOf<String>()) }
    var showMentionPicker by remember(conversationId) { mutableStateOf(false) }
    var imageSending by remember { mutableStateOf(false) }
    var highlightedMessageKey by remember(conversationId) { mutableStateOf<String?>(null) }
    var showAttachmentPanel by remember(conversationId) { mutableStateOf(false) }
    var showEmojiPanel by remember(conversationId) { mutableStateOf(false) }
    var emojiPanelTab by remember(conversationId) {
        mutableStateOf(EmojiPanelTab.CATGIRL)
    }
    val favoriteStickers by container.stickerRepository.favorites.collectAsState()
    var favoriteToDelete by remember { mutableStateOf<FavoriteSticker?>(null) }
    var isRecording by remember { mutableStateOf(false) }
    var recordingElapsedMs by remember { mutableStateOf(0L) }
    var recordingStartedAt by remember { mutableStateOf(0L) }
    val voiceRecorder = remember(conversationId) { VoiceRecorder(context) }
    val receiptEntries = remember(conversationId) {
        mutableStateListOf<SlashReceiptEntry>()
    }
    var receiptSeed by remember(conversationId) { mutableStateOf(0L) }
    var pendingSlashCommand by remember { mutableStateOf<String?>(null) }
    var showTargetBotPicker by remember { mutableStateOf(false) }
    var draftRestored by remember(conversationId) { mutableStateOf(false) }
    var loadingOlder by remember(conversationId) { mutableStateOf(false) }
    var hasMoreOlder by remember(conversationId) {
        mutableStateOf(
            !container.chatRepository.hasExhaustedOlderHistory(conversationId)
        )
    }
    var slashCommands by remember(conversationId, isAdmin) {
        mutableStateOf<List<SlashCommandDescriptor>>(
            localizedBuiltinSlashCommands(context, isAdmin)
        )
    }
    var unreadJumpState by remember(conversationId) {
        mutableStateOf<UnreadJumpState?>(null)
    }
    var unreadCapsuleVisible by remember(conversationId) {
        mutableStateOf(false)
    }
    val latestInputText by rememberUpdatedState(inputText)
    val latestDraftRestored by rememberUpdatedState(draftRestored)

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

    LaunchedEffect(conversationId, conversation?.id) {
        if (!draftRestored && conversation != null) {
            inputText = conversation?.draftText.orEmpty()
            draftRestored = true
        }
    }

    LaunchedEffect(conversationId, inputText, draftRestored) {
        if (!draftRestored) return@LaunchedEffect
        if (inputText == conversation?.draftText.orEmpty()) return@LaunchedEffect
        delay(300L)
        runCatching {
            container.chatRepository.saveDraft(conversationId, inputText)
        }
    }

    LaunchedEffect(conversationId) {
        val initialConversation = runCatching {
            container.chatRepository.cachedConversation(conversationId)
        }.getOrNull()
        val initialMessages = runCatching {
            container.chatRepository.cachedMessages(conversationId)
        }.getOrDefault(emptyList())
        if (
            initialConversation?.type == "group" &&
            initialConversation.unreadCount > 0
        ) {
            val state = computeUnreadJumpState(
                messages = initialMessages,
                initialUnreadCount = initialConversation.unreadCount,
                currentUserId = currentUserId,
                currentUserDisplayName = currentUser?.displayName
            )
            unreadJumpState = state
            unreadCapsuleVisible = state.visible
        }
        container.chatRepository.markConversationOpen(conversationId)
        CatChatNotificationHelper.cancelForConversation(context, conversationId)
        runCatching {
            if (container.chatRepository.needsRoomCatchUp(conversationId)) {
                container.chatRepository.fetchNewMessages(conversationId)
            }
            if (
                !container.chatRepository.hasExhaustedOlderHistory(conversationId) &&
                container.chatRepository.countSyncedMessages(conversationId) <
                ChatRepository.AUTO_HISTORY_MIN_SYNCED
            ) {
                hasMoreOlder = container.chatRepository.fetchOlderMessages(
                    conversationId
                )
            } else if (
                container.chatRepository.hasExhaustedOlderHistory(conversationId)
            ) {
                hasMoreOlder = false
            }
        }
        runCatching {
            val commands = container.chatRepository.loadSlashCommands(
                conversationId
            )
            if (commands.isNotEmpty()) {
                slashCommands = commands
            }
        }
    }

    val latestOnBack by rememberUpdatedState(onBack)
    val latestConversationKind by rememberUpdatedState(conversation?.kind)
    val worldChatKnown = remember(conversationId) {
        booleanArrayOf(isWorldChat)
    }
    if (isWorldChat) worldChatKnown[0] = true
    LaunchedEffect(conversationId) {
        container.chatRepository.archivedConversations.collect { event ->
            val currentKind = if (worldChatKnown[0]) {
                "world"
            } else {
                latestConversationKind
            }
            if (
                !archiveHandled &&
                shouldExitArchivedWorldConversation(
                    currentConversationId = conversationId,
                    archivedConversationId = event.conversationId,
                    conversationKind = currentKind
                )
            ) {
                archiveHandled = true
                showWorldMembersDialog = false
                showWorldObservableDialog = false
                showToast(
                    context,
                    context.getString(
                        worldChatArchiveMessageRes(event.reason)
                    )
                )
                latestOnBack()
            }
        }
    }

    DisposableEffect(conversationId) {
        onDispose {
            if (latestDraftRestored) {
                container.applicationScope.launch {
                    runCatching {
                        container.chatRepository.saveDraft(
                            conversationId,
                            latestInputText
                        )
                    }
                }
            }
            container.chatRepository.markConversationClosed(conversationId)
            container.chatRepository.clearTyping(conversationId)
            voiceRecorder.cancel()
        }
    }

    LaunchedEffect(conversationId, messages.size, messages.lastOrNull()?.id) {
        if (messages.isEmpty()) return@LaunchedEffect
        val last = messages.last()
        val currentLastMessageId = last.id
        val shouldScroll = shouldAutoScrollToBottom(
            firstScrollDone = firstScrollDone,
            highlightMessageId = highlightMessageId,
            previousLastMessageId = previousLastMessageId,
            currentLastMessageId = currentLastMessageId,
            isAtBottom = isAtBottom,
            isOwnLastMessage = isOwnMessage(last, currentUserId)
        )
        if (shouldScroll) {
            if (!firstScrollDone) {
                listState.scrollToItem(messages.lastIndex)
            } else {
                listState.animateScrollToItem(messages.lastIndex)
            }
        }
        if (!firstScrollDone) {
            firstScrollDone = true
        }
        previousLastMessageId = currentLastMessageId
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
        contract = ActivityResultContracts.PickMultipleVisualMedia(9)
    ) { uris ->
        if (uris.isNotEmpty()) {
            imageSending = true
            scope.launch {
                val replyId = replyTarget?.let { it.serverId ?: it.id }
                val mentions = resolveMentionedBotIds(
                    text = inputText,
                    members = members,
                    pickedBotIds = mentionedBotIds
                )
                var queued = 0
                for (uri in uris.take(9)) {
                    val file = withContext(Dispatchers.IO) {
                        copyUriToTempImageFile(context, uri)
                    }
                    if (file == null) continue
                    val result = runCatching {
                        container.chatRepository.sendImageMessage(
                            conversationId = conversationId,
                            localMediaPath = file.absolutePath,
                            replyToId = replyId,
                            mentionedBotIds = mentions
                        )
                    }
                    if (result.isSuccess) {
                        queued += 1
                    } else {
                        runCatching { file.delete() }
                    }
                }
                if (queued == 0) {
                    showToast(context, context.getString(R.string.chat_image_read_failed))
                } else if (queued < uris.size) {
                    showToast(context, context.getString(R.string.chat_images_sent_partial, queued))
                }
                replyTarget = null
                mentionedBotIds = emptySet()
                showMentionPicker = false
                imageSending = false
            }
        }
    }

    val stickerPickerLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickVisualMedia()
    ) { uri ->
        if (uri != null) {
            scope.launch {
                val result = container.stickerRepository.collectFromUri(
                    context,
                    uri
                )
                showToast(
                    context,
                    context.getString(stickerCollectMessageRes(result))
                )
            }
        }
    }

    val filePickerLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            showAttachmentPanel = false
            replyTarget = null
            mentionedBotIds = emptySet()
            showMentionPicker = false
            scope.launch {
                val picked = withContext(Dispatchers.IO) {
                    copyUriToOutgoingFile(context, uri, "file")
                }
                if (picked == null) {
                    showToast(context, context.getString(R.string.chat_file_read_failed))
                } else {
                    runCatching {
                        container.chatRepository.sendFileMessage(
                            conversationId = conversationId,
                            tempFile = picked.file,
                            fileName = picked.displayName,
                            mimeType = picked.mimeType
                        )
                    }.onFailure {
                        showToast(context, context.getString(R.string.chat_file_send_failed))
                        runCatching { picked.file.delete() }
                    }
                }
            }
        }
    }

    fun startRecording() {
        if (isRecording) return
        val file = voiceRecorder.start()
        if (file == null) {
            showToast(context, context.getString(R.string.chat_mic_unavailable))
            return
        }
        recordingStartedAt = SystemClock.elapsedRealtime()
        recordingElapsedMs = 0L
        isRecording = true
        showAttachmentPanel = false
    }

    val recordPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            startRecording()
        } else {
            showToast(context, context.getString(R.string.chat_mic_permission))
        }
    }

    fun stopRecording(cancel: Boolean) {
        if (!isRecording) return
        isRecording = false
        val elapsed = if (recordingStartedAt > 0L) {
            SystemClock.elapsedRealtime() - recordingStartedAt
        } else {
            recordingElapsedMs
        }
        recordingStartedAt = 0L
        recordingElapsedMs = 0L
        if (cancel) {
            voiceRecorder.cancel()
            return
        }
        val result = voiceRecorder.stop()
        if (result == null) {
            showToast(context, context.getString(R.string.chat_record_failed))
            return
        }
        val (file, duration) = result
        if (duration < 1_000L && elapsed < 1_000L) {
            runCatching { file.delete() }
            showToast(context, context.getString(R.string.chat_record_too_short))
            return
        }
        scope.launch {
            runCatching {
                container.chatRepository.sendAudioMessage(
                    conversationId = conversationId,
                    tempFile = file,
                    durationMs = duration
                )
            }.onFailure {
                showToast(context, context.getString(R.string.chat_voice_send_failed))
                runCatching { file.delete() }
            }
        }
    }

    fun toggleVoiceRecording() {
        if (isRecording) return
        if (
            context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        ) {
            startRecording()
        } else {
            recordPermissionLauncher.launch(
                Manifest.permission.RECORD_AUDIO
            )
        }
    }

    LaunchedEffect(isRecording) {
        while (isRecording) {
            val elapsed = if (recordingStartedAt > 0L) {
                SystemClock.elapsedRealtime() - recordingStartedAt
            } else {
                0L
            }
            recordingElapsedMs = elapsed
            if (elapsed >= 60_000L) {
                stopRecording(cancel = false)
                break
            }
            delay(200L)
        }
    }

    fun appendReceipt(
        receipt: SlashCommandReceipt,
        targetBotId: String?
    ) {
        receiptSeed += 1L
        receiptEntries.add(
            SlashReceiptEntry(receiptSeed, receipt, targetBotId)
        )
        while (receiptEntries.size > 4) {
            receiptEntries.removeAt(0)
        }
    }

    fun runSlashCommand(command: String, targetBotId: String?) {
        scope.launch {
            try {
                val receipt = container.apiClient.executeSlashCommand(
                    convId = conversationId,
                    command = command,
                    targetBotId = targetBotId
                )
                appendReceipt(receipt, targetBotId)
            } catch (error: Exception) {
                if (
                    error is ApiException &&
                    error.statusCode == 400 &&
                    error.code == "AMBIGUOUS_TARGET"
                ) {
                    pendingSlashCommand = command
                    showTargetBotPicker = true
                } else {
                    val message = (error as? ApiException)?.message
                        ?: error.message
                        ?: context.getString(R.string.common_please_wait)
                    showToast(context, context.getString(R.string.chat_cmd_failed, message))
                }
            }
        }
    }

    fun sendTextMessage() {
        val text = inputText.trim()
        if (text.isEmpty()) return
        if (conversation == null) {
            showToast(context, context.getString(R.string.chat_loading_conversation))
            return
        }
        if (text.startsWith("/")) {
            inputText = ""
            replyTarget = null
            mentionedBotIds = emptySet()
            showMentionPicker = false
            showAttachmentPanel = false
            scope.launch {
                runCatching {
                    container.chatRepository.saveDraft(conversationId, "")
                }
            }
            runSlashCommand(text, null)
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
        showAttachmentPanel = false
        scope.launch {
            runCatching {
                container.chatRepository.saveDraft(conversationId, "")
                container.chatRepository.sendTextMessage(
                    conversationId = conversationId,
                    text = text,
                    replyToId = replyId,
                    mentionedBotIds = mentions
                )
            }.onFailure {
                showToast(context, context.getString(R.string.chat_send_failed))
            }
        }
    }

    fun loadOlderMessages() {
        if (loadingOlder) return
        loadingOlder = true
        scope.launch {
            hasMoreOlder = runCatching {
                container.chatRepository.fetchOlderMessages(conversationId)
            }.getOrDefault(false)
            loadingOlder = false
        }
    }

    fun consumeUnreadCapsule() {
        val state = unreadJumpState ?: return
        val mentionTarget = state.unreadMentionMessageIds.firstOrNull()
        val targetId = mentionTarget ?: state.firstUnreadMessageId
        if (!targetId.isNullOrBlank()) {
            scope.launch {
                val index = messages.indexOfFirst {
                    it.id == targetId ||
                        it.serverId == targetId ||
                        it.clientNonce == targetId
                }
                if (index >= 0) {
                    val target = messages[index]
                    highlightedMessageKey = target.clientNonce ?: target.id
                    listState.animateScrollToItem(index)
                    delay(1_800L)
                    if (
                        highlightedMessageKey ==
                        (target.clientNonce ?: target.id)
                    ) {
                        highlightedMessageKey = null
                    }
                }
            }
        }
        if (mentionTarget != null) {
            val remaining = state.unreadMentionMessageIds.drop(1)
            val nextState = state.copy(
                unreadMentionMessageIds = remaining
            )
            unreadJumpState = nextState
            unreadCapsuleVisible = nextState.visible
        } else {
            unreadCapsuleVisible = false
            unreadJumpState = state.copy(initialUnreadCount = 0)
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = {
                    Row(
                        modifier = Modifier.then(
                            when {
                                isWorldChat && isReadOnlyWorldMembersMode(conversation?.kind) -> {
                                    Modifier.clickable { showWorldMembersDialog = true }
                                }
                                canOpenDirectProfile -> Modifier.clickable {
                                    onOpenProfile(
                                        directProfileType ?: "bot",
                                        directProfileId.orEmpty()
                                    )
                                }
                                else -> Modifier
                            }
                        ),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        if (canOpenDirectProfile) {
                            UserAvatar(
                                url = liveBot?.avatarUrl
                                    ?: liveUser?.avatarUrl
                                    ?: other?.profile?.avatarUrl,
                                displayName = title,
                                size = 34.dp,
                                online = otherOnline
                            )
                            Spacer(Modifier.width(8.dp))
                        }
                        Column {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    text = title,
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f, fill = false)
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
                            }
                            if (subtitle.isNotBlank()) {
                                Text(
                                    text = subtitle,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = if (typingActors.isNotEmpty()) {
                                        MaterialTheme.colorScheme.primary
                                    } else if (!isGroup && botStatusLabel.isNotBlank()) {
                                        MaterialTheme.colorScheme.primary
                                    } else {
                                        MaterialTheme.colorScheme.onSurfaceVariant
                                    },
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                        }
                    }
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = stringResource(R.string.common_back)
                        )
                    }
                },
                actions = {
                    IconButton(onClick = onOpenSearch) {
                        Icon(
                            imageVector = Icons.Filled.Search,
                            contentDescription = stringResource(R.string.chat_history)
                        )
                    }
                    if (
                        shouldShowGroupManageButton(
                            conversationType = conversation?.type,
                            conversationKind = conversation?.kind
                        )
                    ) {
                        IconButton(onClick = onOpenGroupManage) {
                            Icon(
                                imageVector = Icons.Filled.Settings,
                                contentDescription = stringResource(R.string.chat_group_settings)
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
                        member.profile.displayName.ifBlank { context.getString(R.string.chat_members) }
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
                    showAttachmentPanel = false
                    showEmojiPanel = false
                    if (!imageSending) {
                        imagePickerLauncher.launch(
                            PickVisualMediaRequest(
                                ActivityResultContracts.PickVisualMedia.ImageOnly
                            )
                        )
                    }
                },
                onPickFile = {
                    showAttachmentPanel = false
                    showEmojiPanel = false
                    filePickerLauncher.launch(arrayOf("*/*"))
                },
                imageSending = imageSending,
                showAttachmentPanel = showAttachmentPanel,
                onToggleAttachmentPanel = {
                    if (!isRecording) {
                        showAttachmentPanel = !showAttachmentPanel
                        if (showAttachmentPanel) showEmojiPanel = false
                    }
                },
                showEmojiPanel = showEmojiPanel,
                onToggleEmojiPanel = {
                    if (!isRecording) {
                        showEmojiPanel = !showEmojiPanel
                        if (showEmojiPanel) {
                            showAttachmentPanel = false
                            showMentionPicker = false
                        }
                    }
                },
                emojiPanelTab = emojiPanelTab,
                onEmojiTabChange = { emojiPanelTab = it },
                favorites = favoriteStickers,
                onEmojiSelected = { code ->
                    inputText += code
                },
                onEmojiBackspace = {
                    inputText = deleteLastCatEmojiOrChar(inputText)
                },
                onAddFavorite = {
                    stickerPickerLauncher.launch(
                        PickVisualMediaRequest(
                            ActivityResultContracts.PickVisualMedia.ImageOnly
                        )
                    )
                },
                onSendFavorite = { sticker ->
                    scope.launch {
                        val file = File(sticker.localPath)
                        if (!file.isFile) {
                            showToast(
                                context,
                                context.getString(
                                    R.string.cat_emoji_favorite_send_failed
                                )
                            )
                            return@launch
                        }
                        val replyId = replyTarget?.let {
                            it.serverId ?: it.id
                        }
                        val mentions = resolveMentionedBotIds(
                            text = inputText,
                            members = members,
                            pickedBotIds = mentionedBotIds
                        )
                        val ok = runCatching {
                            container.chatRepository.sendImageMessage(
                                conversationId = conversationId,
                                localMediaPath = file.absolutePath,
                                replyToId = replyId,
                                mentionedBotIds = mentions
                            )
                        }.isSuccess
                        if (ok) {
                            replyTarget = null
                            mentionedBotIds = emptySet()
                            showMentionPicker = false
                            showEmojiPanel = false
                        } else {
                            showToast(
                                context,
                                context.getString(
                                    R.string.cat_emoji_favorite_send_failed
                                )
                            )
                        }
                    }
                },
                onLongPressFavorite = { favoriteToDelete = it },
                slashSuggestionsVisible = inputText.startsWith("/") &&
                    !inputText.contains(' ') &&
                    !inputText.contains('\n'),
                slashCommands = slashCommands,
                onSlashSelected = { command ->
                    inputText = slashCommandFillText(command)
                    showMentionPicker = false
                    showAttachmentPanel = false
                    showEmojiPanel = false
                },
                isRecording = isRecording,
                recordingElapsedMs = recordingElapsedMs,
                onToggleVoice = { toggleVoiceRecording() },
                onCancelRecording = { stopRecording(cancel = true) },
                onSendRecording = { stopRecording(cancel = false) },
                onSend = {
                    showEmojiPanel = false
                    sendTextMessage()
                }
            )
        }
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            if (isWorldChat && closingState != null) {
                WorldChatClosingBanner(
                    remainingSeconds = closingRemainingSeconds,
                    onLeaveNow = {
                        showWorldMembersDialog = false
                        showWorldObservableDialog = false
                        onBack()
                    }
                )
            }
            if (isWorldChat && observableEvents.isNotEmpty()) {
                WorldObservableEventsStrip(
                    events = observableEvents,
                    resolveActorName = { event ->
                        event.actorName.takeIf { it.isNotBlank() }
                            ?: botMap[event.actorId]?.displayName?.takeIf { it.isNotBlank() }
                            ?: userMap[event.actorId]?.displayName?.takeIf { it.isNotBlank() }
                    },
                    onClick = { showWorldObservableDialog = true }
                )
            }
            if (receiptEntries.isNotEmpty()) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    receiptEntries.forEach { entry ->
                        SlashReceiptCard(
                            entry = entry,
                            onDismiss = { receiptEntries.remove(entry) },
                            onConfirm = {
                                val confirmCommand =
                                    entry.receipt.confirmCommand
                                receiptEntries.remove(entry)
                                if (!confirmCommand.isNullOrBlank()) {
                                    runSlashCommand(
                                        confirmCommand,
                                        entry.targetBotId
                                    )
                                }
                            }
                        )
                    }
                }
            }
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
            ) {
                if (messages.isEmpty()) {
                    Column(
                        modifier = Modifier.align(Alignment.Center),
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Text(
                            text = stringResource(R.string.chat_no_messages),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(
                            text = stringResource(R.string.chat_say_hello),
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
                        item(key = "load_older") {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 2.dp),
                                contentAlignment = Alignment.Center
                            ) {
                                when {
                                    loadingOlder -> CircularProgressIndicator(
                                        modifier = Modifier.size(18.dp),
                                        strokeWidth = 2.dp
                                    )
                                    hasMoreOlder -> TextButton(
                                        onClick = { loadOlderMessages() }
                                    ) {
                                        Text(stringResource(R.string.chat_load_older))
                                    }
                                    else -> Text(
                                        text = stringResource(R.string.chat_no_older),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                            }
                        }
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
                                    },
                                    onOpenProfile = onOpenProfile,
                                    onCardAction = { target, action ->
                                        scope.launch {
                                            val updated = container.chatRepository
                                                .submitCardAction(
                                                    target.serverId ?: target.id,
                                                    action
                                                )
                                            if (updated == null) {
                                                showToast(
                                                    context,
                                                    context.getString(R.string.chat_card_action_failed)
                                                )
                                            }
                                        }
                                    }
                                )
                            }
                        }
                    }
                }
                val currentUnreadState = unreadJumpState
                if (unreadCapsuleVisible && currentUnreadState != null) {
                    val mentionCapsule = currentUnreadState.showMentionCapsule
                    val capsuleText = if (mentionCapsule) {
                        stringResource(R.string.chat_someone_mentioned)
                    } else {
                        stringResource(R.string.chat_new_messages, currentUnreadState.initialUnreadCount)
                    }
                    Surface(
                        shape = RoundedCornerShape(50),
                        color = if (mentionCapsule) {
                            MaterialTheme.colorScheme.primary
                        } else {
                            MaterialTheme.colorScheme.surfaceVariant
                        },
                        shadowElevation = 2.dp,
                        modifier = Modifier
                            .align(Alignment.TopEnd)
                            .padding(top = 8.dp, end = 10.dp)
                            .clip(RoundedCornerShape(50))
                            .clickable { consumeUnreadCapsule() }
                    ) {
                        Text(
                            text = capsuleText,
                            style = MaterialTheme.typography.labelMedium,
                            color = if (mentionCapsule) {
                                MaterialTheme.colorScheme.onPrimary
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant
                            },
                            modifier = Modifier.padding(
                                horizontal = 12.dp,
                                vertical = 6.dp
                            )
                        )
                    }
                }
            }
        }
    }

    if (showWorldMembersDialog) {
        AlertDialog(
            onDismissRequest = { showWorldMembersDialog = false },
            title = { Text(stringResource(R.string.world_chat_members_title)) },
            text = {
                Column(
                    modifier = Modifier
                        .heightIn(max = 360.dp)
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    if (members.isEmpty()) {
                        Text(
                            text = stringResource(R.string.world_chat_members_empty),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    } else {
                        members.forEach { member ->
                            val liveBotProfile = botMap[member.profile.id]
                            val liveUserProfile = userMap[member.profile.id]
                            val memberName = member.profile.displayName
                                .takeIf { it.isNotBlank() }
                                ?: liveBotProfile?.displayName?.takeIf { it.isNotBlank() }
                                ?: liveUserProfile?.displayName?.takeIf { it.isNotBlank() }
                                ?: context.getString(R.string.chat_members)
                            val memberAvatar = member.profile.avatarUrl
                                ?: liveBotProfile?.avatarUrl
                                ?: liveUserProfile?.avatarUrl
                            Row(
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                UserAvatar(
                                    url = memberAvatar,
                                    displayName = memberName,
                                    size = 36.dp
                                )
                                Spacer(Modifier.width(10.dp))
                                Text(
                                    text = memberName,
                                    style = MaterialTheme.typography.bodyMedium,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                        }
                    }
                }
            },
            confirmButton = {},
            dismissButton = {
                TextButton(onClick = { showWorldMembersDialog = false }) {
                    Text(stringResource(R.string.common_close))
                }
            }
        )
    }

    if (showWorldObservableDialog) {
        AlertDialog(
            onDismissRequest = { showWorldObservableDialog = false },
            title = { Text(stringResource(R.string.world_observable_title)) },
            text = {
                Column(
                    modifier = Modifier
                        .heightIn(max = 360.dp)
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(12.dp)
                ) {
                    if (observableEvents.isEmpty()) {
                        Text(
                            text = stringResource(R.string.world_observable_empty),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    } else {
                        observableEvents.forEach { event ->
                            val liveBotProfile = botMap[event.actorId]
                            val liveUserProfile = userMap[event.actorId]
                            val actorName = event.actorName
                                .takeIf { it.isNotBlank() }
                                ?: liveBotProfile?.displayName?.takeIf { it.isNotBlank() }
                                ?: liveUserProfile?.displayName?.takeIf { it.isNotBlank() }
                                ?: context.getString(R.string.chat_members)
                            val actorAvatar = liveBotProfile?.avatarUrl
                                ?: liveUserProfile?.avatarUrl
                            Row(
                                verticalAlignment = Alignment.Top
                            ) {
                                UserAvatar(
                                    url = actorAvatar,
                                    displayName = actorName,
                                    size = 34.dp
                                )
                                Spacer(Modifier.width(10.dp))
                                Column(
                                    modifier = Modifier.weight(1f),
                                    verticalArrangement = Arrangement.spacedBy(2.dp)
                                ) {
                                    Text(
                                        text = actorName,
                                        style = MaterialTheme.typography.bodyMedium,
                                        fontWeight = FontWeight.SemiBold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    Text(
                                        text = event.description.trim(),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                            }
                        }
                    }
                }
            },
            confirmButton = {},
            dismissButton = {
                TextButton(onClick = { showWorldObservableDialog = false }) {
                    Text(stringResource(R.string.common_close))
                }
            }
        )
    }

    if (showTargetBotPicker) {
        val botMembers = members.filter { it.type == "bot" }
        AlertDialog(
            onDismissRequest = {
                showTargetBotPicker = false
                pendingSlashCommand = null
            },
            title = { Text(stringResource(R.string.chat_select_target_bot)) },
            text = {
                Column {
                    if (botMembers.isEmpty()) {
                        Text(
                            text = stringResource(R.string.chat_no_bots),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    } else {
                        Text(
                            text = stringResource(R.string.chat_cmd_needs_bot),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Spacer(Modifier.height(6.dp))
                        botMembers.forEach { member ->
                            TextButton(
                                onClick = {
                                    val command = pendingSlashCommand
                                    showTargetBotPicker = false
                                    pendingSlashCommand = null
                                    if (!command.isNullOrBlank()) {
                                        runSlashCommand(
                                            command,
                                            member.profile.id
                                        )
                                    }
                                },
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                Text(
                                    text = member.profile.displayName
                                        .ifBlank { "Bot" },
                                    modifier = Modifier.fillMaxWidth()
                                )
                            }
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        showTargetBotPicker = false
                        pendingSlashCommand = null
                    }
                ) { Text(stringResource(R.string.common_cancel)) }
            }
        )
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
                    ClipData.newPlainText(context.getString(R.string.chat_title), message.text.orEmpty())
                )
                selectedMessage = null
                showToast(context, context.getString(R.string.chat_copied))
            },
            onReply = {
                replyTarget = message
                selectedMessage = null
                showMentionPicker = false
            },
            onCollectSticker = if (
                message.messageType == "image" &&
                !message.deletedOnServer
            ) {
                {
                    val item = messageViewerImageItem(container, message)
                    selectedMessage = null
                    if (item != null) {
                        scope.launch {
                            val result = container.stickerRepository
                                .collectFromImageSource(
                                    imageUrlOrLocalPath = item.imageUrlOrLocalPath,
                                    filename = item.filename,
                                    mediaRepository = container.mediaRepository
                                )
                            showToast(
                                context,
                                context.getString(
                                    stickerCollectMessageRes(result)
                                )
                            )
                        }
                    }
                }
            } else {
                null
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
                    showToast(context, context.getString(R.string.chat_cannot_recall))
                } else {
                    scope.launch {
                        val ok = container.chatRepository.recallMessage(
                            conversationId,
                            serverId
                        )
                        if (!ok) {
                            showToast(context, context.getString(R.string.chat_recall_failed))
                        }
                    }
                }
            }
        )
    }

    favoriteToDelete?.let { sticker ->
        AlertDialog(
            onDismissRequest = { favoriteToDelete = null },
            title = {
                Text(stringResource(R.string.cat_emoji_favorite_delete_title))
            },
            text = {
                Text(
                    stringResource(
                        R.string.cat_emoji_favorite_delete_confirm
                    )
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        favoriteToDelete = null
                        scope.launch {
                            container.stickerRepository.removeFavorite(
                                sticker.id
                            )
                            showToast(
                                context,
                                context.getString(
                                    R.string.cat_emoji_favorite_removed
                                )
                            )
                        }
                    }
                ) {
                    Text(
                        stringResource(R.string.common_delete),
                        color = MaterialTheme.colorScheme.error
                    )
                }
            },
            dismissButton = {
                TextButton(onClick = { favoriteToDelete = null }) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    val viewer = viewerMessage
    if (viewer != null) {
        val viewerEntries = remember(messages, container.prefs.serverUrl) {
            messages
                .filter {
                    it.messageType == "image" &&
                        !it.deletedOnServer &&
                        !it.hiddenLocally
                }
                .sortedWith(
                    compareBy<MessageEntity>({ it.createdAt }, { it.id })
                )
                .mapNotNull { message ->
                    messageViewerImageItem(container, message)?.let {
                        message to it
                    }
                }
        }
        if (viewerEntries.isNotEmpty()) {
            val initialIndex = viewerEntries
                .indexOfFirst { it.first.id == viewer.id }
                .coerceAtLeast(0)
            FullscreenImageViewerDialog(
                images = viewerEntries.map { it.second },
                initialIndex = initialIndex,
                mediaRepository = container.mediaRepository,
                onDismiss = { viewerMessage = null },
                onCollectSticker = { index ->
                    val item = viewerEntries.getOrNull(index)?.second
                    if (item != null) {
                        scope.launch {
                            val result = container.stickerRepository
                                .collectFromImageSource(
                                    imageUrlOrLocalPath = item.imageUrlOrLocalPath,
                                    filename = item.filename,
                                    mediaRepository = container.mediaRepository
                                )
                            showToast(
                                context,
                                context.getString(
                                    stickerCollectMessageRes(result)
                                )
                            )
                        }
                    }
                }
            )
        }
    }
}

@Composable
private fun WorldChatClosingBanner(
    remainingSeconds: Int,
    onLeaveNow: () -> Unit
) {
    val text = if (remainingSeconds > 0) {
        stringResource(
            R.string.world_chat_closing_countdown,
            remainingSeconds
        )
    } else {
        stringResource(R.string.world_chat_closing_finishing)
    }
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.tertiaryContainer,
        shadowElevation = 0.dp
    ) {
        Row(
            modifier = Modifier.padding(
                start = 12.dp,
                end = 4.dp,
                top = 2.dp,
                bottom = 2.dp
            ),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = text,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onTertiaryContainer,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
            TextButton(onClick = onLeaveNow) {
                Text(stringResource(R.string.world_chat_leave_now))
            }
        }
    }
    HorizontalDivider(
        color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f)
    )
}

@Composable
private fun WorldObservableEventsStrip(
    events: List<WorldObservableEvent>,
    resolveActorName: (WorldObservableEvent) -> String? = { it.actorName },
    onClick: () -> Unit
) {
    val summaries = events
        .map { event ->
            formatObservableEventSummary(
                event = event,
                fallbackActorName = resolveActorName(event)
            )
        }
        .filter { it.isNotEmpty() }
        .take(2)
    if (summaries.isEmpty()) return
    val prefix = stringResource(R.string.world_chat_observable_prefix)
    Surface(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
        shadowElevation = 0.dp
    ) {
        Row(
            modifier = Modifier.padding(
                horizontal = 12.dp,
                vertical = 6.dp
            ),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = prefix,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.primary,
                maxLines = 1
            )
            Spacer(Modifier.width(8.dp))
            Text(
                text = summaries.joinToString(" · "),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
        }
    }
    HorizontalDivider(
        color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f)
    )
}

@Composable
private fun ChatTimeDivider(createdAt: Long) {
    val context = LocalContext.current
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
                text = formatChatTime(context, createdAt),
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
    onRetry: () -> Unit,
    onOpenProfile: (String, String) -> Unit,
    onCardAction: (MessageEntity, CardActionRequest) -> Unit
) {
    val context = LocalContext.current
    val languageTag = languageTagFor(context)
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
                    text = stringResource(R.string.chat_recalled_one),
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }
        return
    }

    val quotePreview = if (quotedMessage?.deletedOnServer == true) {
        localizePreviewToken("[消息已撤回]", languageTag)
    } else {
        localizedMessagePreviewText(quotedMessage, languageTag)
    }
    val attachment = parseSingleAttachment(message.attachmentJson)
    val localFile = message.localMediaPath
        ?.takeIf { it.isNotBlank() }
        ?.let { File(it) }
        ?.takeIf { it.isFile }
    val imageModel: Any? = localFile ?: attachment?.url
    val (thumbWidth, thumbHeight) = computeImageThumbnailDp(
        attachment?.width,
        attachment?.height
    )
    val hasImageMetadata =
        (attachment?.width ?: 0) > 0 && (attachment?.height ?: 0) > 0
    val thumbnailModifier = if (hasImageMetadata) {
        Modifier
            .width(thumbWidth.dp)
            .height(thumbHeight.dp)
    } else {
        Modifier
            .widthIn(min = 100.dp, max = 220.dp)
            .heightIn(min = 80.dp, max = 260.dp)
    }
    val pureImage = message.messageType == "image" &&
        message.text.isNullOrBlank()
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

    val canOpenSenderProfile = message.senderId.isNotBlank() &&
        (message.senderType == "bot" || message.senderType == "user")
    val avatarModifier = Modifier
        .then(
            if (canOpenSenderProfile) {
                Modifier.clickable {
                    onOpenProfile(message.senderType, message.senderId)
                }
            } else {
                Modifier
            }
        )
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
            Box(modifier = avatarModifier) {
                UserAvatar(
                    url = message.senderAvatarUrl,
                    displayName = message.senderName.ifBlank { stringResource(R.string.ui_friend) },
                    size = 38.dp
                )
            }
            Spacer(Modifier.width(8.dp))
        }
        Column(
            modifier = Modifier.widthIn(max = 300.dp),
            horizontalAlignment = if (isMine) Alignment.End else Alignment.Start
        ) {
            if (!isMine && isGroup) {
                Text(
                    text = message.senderName.ifBlank { stringResource(R.string.ui_friend) },
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(start = 4.dp, bottom = 2.dp)
                )
            }
            if (pureImage) {
                if (message.replyToId != null) {
                    Surface(
                        shape = RoundedCornerShape(8.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant,
                        modifier = Modifier.padding(bottom = 4.dp)
                    ) {
                        CatEmojiText(
                            text = "${
                                quotedMessage?.senderName
                                    ?.takeIf { it.isNotBlank() } ?: stringResource(R.string.chat_title)
                            }: $quotePreview",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            inlineEmojiSize = 16.sp,
                            allowStandaloneLarge = false,
                            modifier = Modifier.padding(
                                horizontal = 8.dp,
                                vertical = 5.dp
                            )
                        )
                    }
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
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.surface,
                        shadowElevation = 0.dp,
                        border = BorderStroke(
                            0.5.dp,
                            MaterialTheme.colorScheme.outlineVariant
                        ),
                        modifier = Modifier.combinedClickable(
                            onClick = onImageClick,
                            onLongClick = onLongPress
                        )
                    ) {
                        AuthImage(
                            model = imageModel,
                            contentDescription = stringResource(R.string.chat_image_tab),
                            modifier = thumbnailModifier,
                            shape = RoundedCornerShape(12.dp),
                            contentScale = ContentScale.Fit
                        )
                    }
                }
                Text(
                    text = formatChatTime(context, message.createdAt),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant.copy(
                        alpha = 0.7f
                    ),
                    modifier = Modifier.padding(top = 2.dp, start = 2.dp)
                )
            } else {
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
                                if (message.messageType == "image") {
                                    onImageClick()
                                }
                            },
                            onLongClick = onLongPress
                        )
                    ) {
                        Column(
                            modifier = Modifier.padding(
                                horizontal = 12.dp,
                                vertical = 8.dp
                            )
                        ) {
                            if (message.replyToId != null) {
                                Column(
                                    modifier = Modifier
                                        .clip(RoundedCornerShape(8.dp))
                                        .background(quoteBg)
                                        .padding(horizontal = 8.dp, vertical = 5.dp)
                                ) {
                                    CatEmojiText(
                                        text = "${
                                            quotedMessage?.senderName
                                                ?.takeIf { it.isNotBlank() } ?: stringResource(R.string.chat_title)
                                        }: $quotePreview",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = quoteText,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        inlineEmojiSize = 16.sp,
                                        allowStandaloneLarge = false
                                    )
                                }
                                Spacer(Modifier.height(6.dp))
                            }
                            when (message.messageType) {
                                "image" -> {
                                    AuthImage(
                                        model = imageModel,
                                        contentDescription = stringResource(R.string.chat_image_tab),
                                        modifier = thumbnailModifier,
                                        shape = RoundedCornerShape(12.dp),
                                        contentScale = ContentScale.Fit
                                    )
                                    val caption = message.text?.trim().orEmpty()
                                    if (caption.isNotEmpty()) {
                                        Spacer(Modifier.height(6.dp))
                                        CatEmojiText(
                                            text = caption,
                                            style = MaterialTheme.typography.bodyMedium,
                                            color = contentColor,
                                            allowStandaloneLarge = false
                                        )
                                    }
                                }
                                "file" -> FileMessageCard(
                                    message = message,
                                    contentColor = contentColor
                                )
                                "audio" -> AudioMessageBubble(
                                    message = message,
                                    contentColor = contentColor
                                )
                                "card" -> {
                                    val card = parseCardPayload(message.cardJson)
                                    if (card != null) {
                                        MiniCardBubble(
                                            card = card,
                                            onAction = { action ->
                                                onCardAction(message, action)
                                            }
                                        )
                                    } else {
                                        Text(
                                            text = message.text.orEmpty(),
                                            style = MaterialTheme.typography.bodyMedium,
                                            color = contentColor
                                        )
                                    }
                                }
                                else -> CatEmojiText(
                                    text = message.text.orEmpty(),
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = contentColor,
                                    allowStandaloneLarge = true
                                )
                            }
                        }
                    }
                }
            }
        }
        if (isMine) {
            Spacer(Modifier.width(8.dp))
            Box(modifier = avatarModifier) {
                UserAvatar(
                    url = message.senderAvatarUrl,
                    displayName = message.senderName.ifBlank { stringResource(R.string.chat_me) },
                    size = 38.dp
                )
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
                    contentDescription = stringResource(R.string.chat_resend),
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
    onCollectSticker: (() -> Unit)? = null,
    onDeleteLocal: () -> Unit,
    onRecall: () -> Unit
) {
    val hasText = !message.text.isNullOrBlank()
    val canRecall = !message.deletedOnServer &&
        !message.serverId.isNullOrBlank() &&
        ((isMine && message.sendStatus == OutboxState.SENT) || isAdmin)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(stringResource(R.string.chat_msg_actions)) },
        text = {
            Column {
                if (hasText) {
                    TextButton(
                        onClick = onCopy,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(stringResource(R.string.chat_copy), modifier = Modifier.fillMaxWidth())
                    }
                }
                TextButton(
                    onClick = onReply,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text(stringResource(R.string.chat_quote_reply), modifier = Modifier.fillMaxWidth())
                }
                if (onCollectSticker != null) {
                    TextButton(
                        onClick = onCollectSticker,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(
                            text = stringResource(
                                R.string.cat_emoji_collect_action
                            ),
                            modifier = Modifier.fillMaxWidth()
                        )
                    }
                }
                TextButton(
                    onClick = onDeleteLocal,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text(stringResource(R.string.chat_delete_local), modifier = Modifier.fillMaxWidth())
                }
                if (canRecall) {
                    TextButton(
                        onClick = onRecall,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(
                            text = stringResource(R.string.chat_recall),
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.fillMaxWidth()
                        )
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text(stringResource(R.string.common_cancel)) }
        }
    )
}

@Composable
private fun SlashReceiptCard(
    entry: SlashReceiptEntry,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit
) {
    val receipt = entry.receipt
    var remaining by remember(entry.id, receipt.expiresInSeconds) {
        mutableStateOf(receipt.expiresInSeconds.coerceAtLeast(0))
    }
    LaunchedEffect(entry.id, receipt.requiresConfirmation) {
        if (receipt.requiresConfirmation) {
            while (remaining > 0) {
                delay(1_000L)
                remaining = (remaining - 1).coerceAtLeast(0)
            }
        }
    }
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.65f),
        border = BorderStroke(
            1.dp,
            MaterialTheme.colorScheme.primary.copy(alpha = 0.28f)
        ),
        tonalElevation = 1.dp
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 10.dp, vertical = 8.dp)
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = stringResource(R.string.chat_only_you),
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.Bold,
                    color = MaterialTheme.colorScheme.primary
                )
                Spacer(Modifier.width(6.dp))
                Text(
                    text = receipt.title.ifBlank { stringResource(R.string.chat_cmd_receipt) },
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
                IconButton(
                    onClick = onDismiss,
                    modifier = Modifier.size(26.dp)
                ) {
                    Icon(
                        imageVector = Icons.Filled.Close,
                        contentDescription = stringResource(R.string.chat_close_receipt),
                        modifier = Modifier.size(16.dp)
                    )
                }
            }
            if (receipt.botDisplayName.isNotBlank() || receipt.command.isNotBlank()) {
                Text(
                    text = listOf(
                        receipt.botDisplayName.takeIf { it.isNotBlank() }?.let {
                            "Bot：$it"
                        },
                        receipt.command.takeIf { it.isNotBlank() }?.let {
                            stringResource(R.string.chat_cmd_text, it)
                        }
                    ).filterNotNull().joinToString(" · "),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            if (receipt.message.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = receipt.message,
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 8,
                    overflow = TextOverflow.Ellipsis
                )
            }
            if (receipt.requiresConfirmation) {
                Spacer(Modifier.height(6.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = if (remaining > 0) {
                            stringResource(R.string.chat_confirm_ttl, remaining)
                        } else {
                            stringResource(R.string.chat_confirm_expired)
                        },
                        style = MaterialTheme.typography.labelSmall,
                        color = if (remaining > 0) {
                            MaterialTheme.colorScheme.error
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                        modifier = Modifier.weight(1f)
                    )
                    Spacer(Modifier.width(6.dp))
                    Button(
                        onClick = onConfirm,
                        enabled = remaining > 0 &&
                            !receipt.confirmCommand.isNullOrBlank(),
                        colors = ButtonDefaults.buttonColors(
                            containerColor = MaterialTheme.colorScheme.error,
                            contentColor = MaterialTheme.colorScheme.onError
                        ),
                        contentPadding = PaddingValues(
                            horizontal = 10.dp,
                            vertical = 4.dp
                        )
                    ) {
                        Text(
                            text = stringResource(R.string.chat_confirm_reset),
                            style = MaterialTheme.typography.labelMedium
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun SlashCommandRow(
    descriptor: SlashCommandDescriptor,
    onClick: () -> Unit
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .clickable { onClick() }
            .padding(horizontal = 6.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(
            text = descriptor.command,
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.primary,
            fontWeight = FontWeight.SemiBold
        )
        if (descriptor.title.isNotBlank()) {
            Spacer(Modifier.width(8.dp))
            Text(
                text = descriptor.title,
                style = MaterialTheme.typography.labelMedium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
        }
    }
}

@Composable
private fun ChatInputBar(
    isGroup: Boolean,
    inputText: String,
    onInputChange: (String) -> Unit,
    replyTarget: MessageEntity?,
    onCancelReply: () -> Unit,
    showMentionPicker: Boolean,
    mentionCandidates: List<com.catchat.app.data.remote.ConversationMember>,
    onMentionSelected: (com.catchat.app.data.remote.ConversationMember) -> Unit,
    onMentionButtonClick: () -> Unit,
    onPickImage: () -> Unit,
    onPickFile: () -> Unit,
    imageSending: Boolean,
    showAttachmentPanel: Boolean,
    onToggleAttachmentPanel: () -> Unit,
    slashSuggestionsVisible: Boolean,
    slashCommands: List<SlashCommandDescriptor>,
    onSlashSelected: (String) -> Unit,
    isRecording: Boolean,
    recordingElapsedMs: Long,
    onToggleVoice: () -> Unit,
    onCancelRecording: () -> Unit,
    onSendRecording: () -> Unit,
    onSend: () -> Unit,
    showEmojiPanel: Boolean,
    onToggleEmojiPanel: () -> Unit,
    emojiPanelTab: EmojiPanelTab,
    onEmojiTabChange: (EmojiPanelTab) -> Unit,
    favorites: List<FavoriteSticker>,
    onEmojiSelected: (String) -> Unit,
    onEmojiBackspace: () -> Unit,
    onAddFavorite: () -> Unit,
    onSendFavorite: (FavoriteSticker) -> Unit,
    onLongPressFavorite: (FavoriteSticker) -> Unit
) {
    val context = LocalContext.current
    val languageTag = languageTagFor(context)
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.surface)
            .navigationBarsPadding()
            .imePadding()
    ) {
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        if (slashSuggestionsVisible) {
            val localizedCommands = localizeSlashCommands(context, slashCommands)
            val filtered = filterSlashCommands(localizedCommands, inputText)
            if (filtered.isNotEmpty()) {
                val builtin = builtinSlashCommands(filtered)
                val skills = skillSlashCommands(filtered)
                Surface(
                    color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 10.dp, vertical = 4.dp)
                    ) {
                        if (builtin.isNotEmpty()) {
                            Text(
                                text = stringResource(R.string.chat_builtin_commands),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(vertical = 3.dp)
                            )
                            builtin.forEach { descriptor ->
                                SlashCommandRow(
                                    descriptor = descriptor,
                                    onClick = {
                                        onSlashSelected(descriptor.command)
                                    }
                                )
                            }
                        }
                        if (skills.isNotEmpty()) {
                            Text(
                                text = stringResource(R.string.chat_bot_skills),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(vertical = 3.dp)
                            )
                            skills.forEach { descriptor ->
                                SlashCommandRow(
                                    descriptor = descriptor,
                                    onClick = {
                                        onSlashSelected(descriptor.command)
                                    }
                                )
                            }
                        }
                    }
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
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
                        text = stringResource(R.string.chat_pick_mention),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    TextButton(onClick = onMentionButtonClick) {
                        Text(stringResource(R.string.group_manage_collapse))
                    }
                }
                if (mentionCandidates.isEmpty()) {
                    Text(
                        text = stringResource(R.string.chat_group_no_members),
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
                                        .ifBlank { stringResource(R.string.chat_members) },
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
                        text = stringResource(R.string.chat_replying, replyTarget.senderName.ifBlank { stringResource(R.string.ui_friend) }),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.primary
                    )
                    CatEmojiText(
                        text = localizedMessagePreviewText(replyTarget, languageTag),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        inlineEmojiSize = 16.sp,
                        allowStandaloneLarge = false
                    )
                }
                IconButton(
                    onClick = onCancelReply,
                    modifier = Modifier.size(28.dp)
                ) {
                    Icon(
                        imageVector = Icons.Filled.Close,
                        contentDescription = stringResource(R.string.chat_cancel_reply)
                    )
                }
            }
        }
        if (isRecording) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Box(
                    modifier = Modifier
                        .size(10.dp)
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.error)
                )
                Spacer(Modifier.width(8.dp))
                Text(
                    text = stringResource(R.string.chat_recording, formatRecordingElapsed(recordingElapsedMs)),
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f)
                )
                TextButton(onClick = onCancelRecording) {
                    Text(
                        text = stringResource(R.string.common_cancel),
                        color = MaterialTheme.colorScheme.error
                    )
                }
                Button(onClick = onSendRecording) {
                    Text(stringResource(R.string.chat_send))
                }
            }
        } else {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 4.dp, vertical = 4.dp),
                verticalAlignment = Alignment.Bottom
            ) {
                IconButton(
                    onClick = onToggleAttachmentPanel,
                    enabled = !imageSending,
                    modifier = Modifier.size(40.dp)
                ) {
                    if (imageSending) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Icon(
                            imageVector = Icons.Filled.Add,
                            contentDescription = stringResource(R.string.chat_more_attachments),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
                if (isGroup) {
                    IconButton(
                        onClick = onMentionButtonClick,
                        modifier = Modifier.size(40.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Filled.AlternateEmail,
                            contentDescription = stringResource(R.string.chat_mention_desc),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
                CompactInputField(
                    value = inputText,
                    onValueChange = onInputChange,
                    modifier = Modifier.weight(1f),
                    placeholder = null,
                    singleLine = false,
                    minLines = 1,
                    maxLines = 4,
                    onFocus = {
                        if (showEmojiPanel) onToggleEmojiPanel()
                    }
                )
                IconButton(
                    onClick = onToggleEmojiPanel,
                    enabled = !imageSending && !isRecording,
                    modifier = Modifier.size(40.dp)
                ) {
                    Icon(
                        imageVector = if (showEmojiPanel) {
                            Icons.Outlined.Keyboard
                        } else {
                            Icons.Outlined.SentimentSatisfied
                        },
                        contentDescription = stringResource(
                            if (showEmojiPanel) {
                                R.string.cat_emoji_close_panel
                            } else {
                                R.string.cat_emoji_open_panel
                            }
                        ),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                IconButton(
                    onClick = onToggleVoice,
                    enabled = !imageSending,
                    modifier = Modifier.size(40.dp)
                ) {
                    Icon(
                        imageVector = Icons.Filled.Mic,
                        contentDescription = stringResource(R.string.chat_record_voice),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                IconButton(
                    onClick = onSend,
                    enabled = inputText.isNotBlank() && !isRecording,
                    modifier = Modifier.size(40.dp)
                ) {
                    Icon(
                        imageVector = Icons.AutoMirrored.Filled.Send,
                        contentDescription = stringResource(R.string.chat_send),
                        tint = if (inputText.isNotBlank()) {
                            MaterialTheme.colorScheme.primary
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.4f)
                        }
                    )
                }
            }
        }
        if (showEmojiPanel && !isRecording) {
            Surface(
                color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .height(272.dp)
                    .padding(horizontal = 8.dp, vertical = 4.dp)
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(8.dp)
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Row(
                            modifier = Modifier
                                .weight(1f)
                                .horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(4.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            EmojiPanelTab.entries.forEach { tab ->
                                val selected = emojiPanelTab == tab
                                Surface(
                                    shape = RoundedCornerShape(50),
                                    color = if (selected) {
                                        MaterialTheme.colorScheme.primaryContainer
                                    } else {
                                        Color.Transparent
                                    },
                                    modifier = Modifier.clickable {
                                        onEmojiTabChange(tab)
                                    }
                                ) {
                                    Text(
                                        text = stringResource(tab.labelRes),
                                        style = MaterialTheme.typography.labelMedium,
                                        fontWeight = if (selected) {
                                            FontWeight.SemiBold
                                        } else {
                                            FontWeight.Normal
                                        },
                                        color = if (selected) {
                                            MaterialTheme.colorScheme.onPrimaryContainer
                                        } else {
                                            MaterialTheme.colorScheme.onSurfaceVariant
                                        },
                                        modifier = Modifier.padding(
                                            horizontal = 10.dp,
                                            vertical = 5.dp
                                        )
                                    )
                                }
                            }
                        }
                        IconButton(
                            onClick = onEmojiBackspace,
                            modifier = Modifier.size(36.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Outlined.Backspace,
                                contentDescription = stringResource(
                                    R.string.cat_emoji_backspace
                                ),
                                tint = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                    }
                    Spacer(Modifier.height(6.dp))
                    val activePack = emojiPanelTab.pack
                    if (activePack != null) {
                        val items = catEmojisForPack(activePack)
                        Column(
                            modifier = Modifier
                                .fillMaxWidth()
                                .weight(1f)
                                .verticalScroll(rememberScrollState()),
                            verticalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            items.chunked(5).forEach { rowItems ->
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                                ) {
                                    rowItems.forEach { item ->
                                        Box(
                                            modifier = Modifier
                                                .weight(1f)
                                                .aspectRatio(1f)
                                                .clip(RoundedCornerShape(8.dp))
                                                .background(
                                                    MaterialTheme.colorScheme.surface
                                                )
                                                .clickable {
                                                    onEmojiSelected(item.code)
                                                },
                                            contentAlignment = Alignment.Center
                                        ) {
                                            Image(
                                                painter = painterResource(
                                                    item.drawableRes
                                                ),
                                                contentDescription = stringResource(
                                                    item.labelRes
                                                ),
                                                modifier = Modifier.size(46.dp),
                                                contentScale = ContentScale.Fit
                                            )
                                        }
                                    }
                                    repeat(5 - rowItems.size) {
                                        Spacer(
                                            modifier = Modifier
                                                .weight(1f)
                                                .aspectRatio(1f)
                                        )
                                    }
                                }
                            }
                        }
                    } else {
                        val cells: List<FavoriteSticker?> =
                            listOf<FavoriteSticker?>(null) + favorites
                        Column(
                            modifier = Modifier
                                .fillMaxWidth()
                                .weight(1f)
                                .verticalScroll(rememberScrollState()),
                            verticalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            cells.chunked(4).forEach { rowItems ->
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                                ) {
                                    rowItems.forEach { favorite ->
                                        if (favorite == null) {
                                            Box(
                                                modifier = Modifier
                                                    .weight(1f)
                                                    .aspectRatio(1f)
                                                    .clip(RoundedCornerShape(8.dp))
                                                    .background(
                                                        MaterialTheme.colorScheme.surface
                                                    )
                                                    .clickable { onAddFavorite() },
                                                contentAlignment = Alignment.Center
                                            ) {
                                                Column(
                                                    horizontalAlignment = Alignment.CenterHorizontally
                                                ) {
                                                    Icon(
                                                        imageVector = Icons.Filled.Add,
                                                        contentDescription = stringResource(
                                                            R.string.cat_emoji_add_favorite
                                                        ),
                                                        tint = MaterialTheme.colorScheme.primary
                                                    )
                                                    Text(
                                                        text = stringResource(
                                                            R.string.cat_emoji_add_favorite
                                                        ),
                                                        style = MaterialTheme.typography.labelSmall,
                                                        color = MaterialTheme.colorScheme.primary
                                                    )
                                                }
                                            }
                                        } else {
                                            Box(
                                                modifier = Modifier
                                                    .weight(1f)
                                                    .aspectRatio(1f)
                                                    .clip(RoundedCornerShape(8.dp))
                                                    .combinedClickable(
                                                        onClick = {
                                                            onSendFavorite(favorite)
                                                        },
                                                        onLongClick = {
                                                            onLongPressFavorite(favorite)
                                                        }
                                                    )
                                            ) {
                                                AuthImage(
                                                    model = File(favorite.localPath),
                                                    contentDescription = favorite.filename
                                                        ?: stringResource(
                                                            R.string.cat_emoji_tab_favorites
                                                        ),
                                                    modifier = Modifier.fillMaxSize(),
                                                    shape = RoundedCornerShape(8.dp),
                                                    contentScale = ContentScale.Fit
                                                )
                                            }
                                        }
                                    }
                                    repeat(4 - rowItems.size) {
                                        Spacer(
                                            modifier = Modifier
                                                .weight(1f)
                                                .aspectRatio(1f)
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        if (showAttachmentPanel && !isRecording) {
            Surface(
                color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 8.dp, vertical = 4.dp)
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    TextButton(
                        onClick = onPickImage,
                        enabled = !imageSending
                    ) {
                        Icon(
                            imageVector = Icons.Filled.Image,
                            contentDescription = null,
                            modifier = Modifier.size(18.dp)
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(stringResource(R.string.chat_image_tab))
                    }
                    TextButton(
                        onClick = onPickFile,
                        enabled = !imageSending
                    ) {
                        Icon(
                            imageVector = Icons.Filled.AttachFile,
                            contentDescription = null,
                            modifier = Modifier.size(18.dp)
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(stringResource(R.string.chat_file_tab))
                    }
                }
            }
        }
    }
}

private fun messageViewerImageItem(
    container: AppContainer,
    message: MessageEntity
): ViewerImageItem? {
    if (message.messageType != "image" || message.deletedOnServer) {
        return null
    }
    val attachment = parseSingleAttachment(message.attachmentJson)
    val localFile = message.localMediaPath
        ?.takeIf { it.isNotBlank() }
        ?.let { File(it) }
        ?.takeIf { it.isFile }
    val source = localFile?.absolutePath
        ?: attachment?.url?.takeIf { it.isNotBlank() }
            ?.let { container.prefs.resolveUrl(it) }
        ?: ""
    if (source.isBlank()) return null
    return ViewerImageItem(
        imageUrlOrLocalPath = source,
        filename = attachment?.filename
    )
}
