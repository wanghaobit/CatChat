package com.catchat.app.data.repo

import android.os.SystemClock
import com.catchat.app.data.local.BotEntity
import com.catchat.app.data.local.ChatDao
import com.catchat.app.data.local.ConversationEntity
import com.catchat.app.data.local.MessageCursor
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.local.UserEntity
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.Attachment
import com.catchat.app.data.remote.BotProfile
import com.catchat.app.data.remote.CardActionRequest
import com.catchat.app.data.remote.CardPayload
import com.catchat.app.data.remote.Conversation
import com.catchat.app.data.remote.ConversationMember
import com.catchat.app.data.remote.ConversationSettings
import com.catchat.app.data.remote.CreateConversationRequest
import com.catchat.app.data.remote.Message
import com.catchat.app.data.remote.SendMessageRequest
import com.catchat.app.data.remote.ServerUrls
import com.catchat.app.data.remote.SessionStore
import com.catchat.app.data.remote.SlashCommandDescriptor
import com.catchat.app.data.remote.UserProfile
import com.catchat.app.data.remote.WsEvent
import com.catchat.app.data.remote.guessMimeType
import com.catchat.app.data.remote.RealtimeClient
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString

data class TypingActor(
    val actorType: String,
    val actorId: String,
    val displayName: String
)

data class ConversationArchivedEvent(
    val conversationId: String,
    val reason: String? = null,
    val archivedAt: Long? = null
)

data class ConversationClosingState(
    val conversationId: String,
    val reason: String?,
    val closeAtMs: Long,
    val graceSeconds: Int,
    val deadlineElapsedMs: Long
)

private fun monotonicElapsedRealtimeMs(): Long =
    runCatching { SystemClock.elapsedRealtime() }
        .getOrElse { System.nanoTime() / 1_000_000L }

fun shouldUpdateDirectTitleOnProfileEvent(
    senderType: String,
    profileId: String,
    currentUserId: String?
): Boolean = !(
    senderType == "user" &&
        !currentUserId.isNullOrBlank() &&
        profileId == currentUserId
)

class ChatRepository(
    private val chatDao: ChatDao,
    private val apiClient: ApiClient,
    private val prefs: SessionStore,
    private val realtimeClient: RealtimeClient,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val cacheDir: File? = null,
    private val notificationDispatcher: ((MessageEntity, String?) -> Unit)? = null,
    private val isAppInForeground: () -> Boolean = { true }
) {
    companion object {
        const val MAX_MESSAGE_FETCH_PAGES = 10
        const val AUTO_HISTORY_MIN_SYNCED = 50

        fun shouldUpdateDirectTitleOnProfileEvent(
            senderType: String,
            profileId: String,
            currentUserId: String?
        ): Boolean = !(
            senderType == "user" &&
                !currentUserId.isNullOrBlank() &&
                profileId == currentUserId
        )

        /** Pure preview policy for conversation-list `lastMessage` sync. */
        fun previewMessage(message: Message): String {
            if (message.deleted) return "[消息已撤回]"
            if (message.type == "file") return "[文件]"
            if (message.type == "audio") return "[语音]"
            val text = message.text?.trim().orEmpty()
            return when {
                text.isNotEmpty() -> text
                message.type == "image" -> "[图片]"
                else -> ""
            }
        }
    }

    val conversations: Flow<List<ConversationEntity>> =
        chatDao.observeConversations()

    val bots: Flow<List<BotEntity>> = chatDao.observeBots()

    val users: Flow<List<UserEntity>> = chatDao.observeUsers()

    private val _typingActors = MutableStateFlow<Map<String, List<TypingActor>>>(emptyMap())
    val typingActors: StateFlow<Map<String, List<TypingActor>>> =
        _typingActors.asStateFlow()

    private val _archivedConversations = MutableSharedFlow<ConversationArchivedEvent>(
        replay = 1,
        extraBufferCapacity = 8
    )
    val archivedConversations: SharedFlow<ConversationArchivedEvent> =
        _archivedConversations.asSharedFlow()

    private val _closingConversations =
        MutableStateFlow<Map<String, ConversationClosingState>>(emptyMap())
    val closingConversations: StateFlow<Map<String, ConversationClosingState>> =
        _closingConversations.asStateFlow()

    private val activeConversations = mutableSetOf<String>()
    private val slashCommandCache = mutableMapOf<String, List<SlashCommandDescriptor>>()
    private val fetchNewMessagesLocks = mutableMapOf<String, Mutex>()
    private val exhaustedOlderConversations = mutableSetOf<String>()
    private val knownEmptyConversationUpdatedAt = mutableMapOf<String, Long>()
    private var started = false
    private var deletionCursorScopeKey: String? = null
    private var deletionCursorTsCache: Long = 0L
    private var deletionCursorIdCache: String = ""
    private var stuckSendingRecoveryDone = false

    init {
        scope.launch { recoverStuckOutboxIfNeeded() }
    }

    private suspend fun recoverStuckOutboxIfNeeded() {
        if (stuckSendingRecoveryDone || !prefs.isLoggedIn()) return
        stuckSendingRecoveryDone = true
        runCatching { chatDao.recoverStuckSendingMessages() }
    }

    private fun fetchLock(conversationId: String): Mutex =
        synchronized(fetchNewMessagesLocks) {
            fetchNewMessagesLocks.getOrPut(conversationId) { Mutex() }
        }

    fun hasExhaustedOlderHistory(conversationId: String): Boolean =
        synchronized(exhaustedOlderConversations) {
            conversationId in exhaustedOlderConversations
        }

    private fun markOlderHistoryExhausted(conversationId: String) {
        synchronized(exhaustedOlderConversations) {
            exhaustedOlderConversations.add(conversationId)
        }
    }

    fun observeConversation(conversationId: String): Flow<ConversationEntity?> =
        chatDao.observeConversation(conversationId)

    fun observeMessages(conversationId: String): Flow<List<MessageEntity>> =
        chatDao.observeMessages(conversationId)

    fun observeMessagesByType(
        conversationId: String,
        messageType: String
    ): Flow<List<MessageEntity>> =
        chatDao.observeMessagesByType(conversationId, messageType)

    fun start() {
        if (started) return
        started = true
        scope.launch { recoverStuckOutboxIfNeeded() }
        scope.launch {
            realtimeClient.events.collect { event -> handleRealtimeEvent(event) }
        }
        scope.launch {
            realtimeClient.reconnectEvents.collect { syncOnReconnect() }
        }
    }

    fun markConversationOpen(conversationId: String) {
        activeConversations.add(conversationId)
        scope.launch { chatDao.clearUnread(conversationId) }
    }

    fun markConversationClosed(conversationId: String) {
        activeConversations.remove(conversationId)
    }

    fun setActiveConversation(conversationId: String?) {
        if (conversationId != null) {
            markConversationOpen(conversationId)
        }
    }

    fun clearTyping(conversationId: String) {
        val updated = _typingActors.value.toMutableMap()
        updated.remove(conversationId)
        _typingActors.value = updated
    }

    /** Clears account-scoped in-memory state when logging out or switching accounts. */
    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    fun resetInMemoryState() {
        activeConversations.clear()
        slashCommandCache.clear()
        synchronized(exhaustedOlderConversations) {
            exhaustedOlderConversations.clear()
        }
        synchronized(knownEmptyConversationUpdatedAt) {
            knownEmptyConversationUpdatedAt.clear()
        }
        _typingActors.value = emptyMap()
        _closingConversations.value = emptyMap()
        _archivedConversations.resetReplayCache()
        deletionCursorScopeKey = null
        deletionCursorTsCache = 0L
        deletionCursorIdCache = ""
        runCatching { prefs.deletionCursorTs = 0L }
        runCatching { prefs.deletionCursorId = "" }
        runCatching { prefs.clearDeletionCursor() }
    }

    fun clearInMemoryState() {
        resetInMemoryState()
    }

    private fun purgeLocalConversationState(conversationId: String) {
        val id = conversationId.trim()
        if (id.isEmpty()) return
        activeConversations.remove(id)
        clearTyping(id)
        removeClosingState(id)
        slashCommandCache.remove(id)
        synchronized(exhaustedOlderConversations) {
            exhaustedOlderConversations.remove(id)
        }
        synchronized(knownEmptyConversationUpdatedAt) {
            knownEmptyConversationUpdatedAt.remove(id)
        }
        synchronized(fetchNewMessagesLocks) {
            fetchNewMessagesLocks.remove(id)
        }
    }

    private fun removeClosingState(conversationId: String) {
        val id = conversationId.trim()
        if (id.isEmpty()) return
        if (id in _closingConversations.value) {
            _closingConversations.value =
                _closingConversations.value - id
        }
    }

    private fun derivedClosingGraceSeconds(closeAtMs: Long?): Int {
        val closeAt = closeAtMs ?: return 15
        val remainingMs = closeAt - System.currentTimeMillis()
        if (remainingMs <= 0L) return 1
        return ((remainingMs + 999L) / 1000L)
            .coerceIn(1L, 60L)
            .toInt()
    }

    private fun handleConversationClosingEvent(event: WsEvent) {
        val conversationId = event.conversationId
            ?.takeIf { it.isNotBlank() }
            ?: event.conversation?.id?.takeIf { it.isNotBlank() }
            ?: return
        val id = conversationId.trim()
        val closeAtMs = event.closeAt
            ?: event.conversation?.closingAt
            ?: 0L
        val graceSeconds = event.graceSeconds
            ?.coerceIn(1, 60)
            ?: derivedClosingGraceSeconds(closeAtMs)
        val state = ConversationClosingState(
            conversationId = id,
            reason = event.reason ?: event.conversation?.closingReason,
            closeAtMs = closeAtMs,
            graceSeconds = graceSeconds,
            deadlineElapsedMs = monotonicElapsedRealtimeMs() +
                graceSeconds * 1000L
        )
        _closingConversations.value =
            _closingConversations.value + (id to state)
    }

    private fun syncClosingStateFromConversation(
        conversation: Conversation
    ) {
        val id = conversation.id.trim()
        if (id.isEmpty()) return
        if (conversation.archivedAt != null) {
            removeClosingState(id)
            return
        }
        val closingAt = conversation.closingAt
        if (closingAt == null) {
            removeClosingState(id)
            return
        }
        val current = _closingConversations.value
        val existing = current[id]
        if (existing != null && existing.closeAtMs == closingAt) {
            // Same deadline: preserve the monotonic countdown baseline,
            // only refresh reason metadata if it changed.
            if (existing.reason != conversation.closingReason) {
                _closingConversations.value = current + (
                    id to existing.copy(
                        reason = conversation.closingReason
                    )
                )
            }
            return
        }
        val graceSeconds = derivedClosingGraceSeconds(closingAt)
        val state = ConversationClosingState(
            conversationId = id,
            reason = conversation.closingReason,
            closeAtMs = closingAt,
            graceSeconds = graceSeconds,
            deadlineElapsedMs = monotonicElapsedRealtimeMs() +
                graceSeconds * 1000L
        )
        _closingConversations.value = current + (id to state)
    }

    suspend fun cachedConversation(conversationId: String): ConversationEntity? =
        chatDao.getConversation(conversationId)

    suspend fun cachedMessages(conversationId: String): List<MessageEntity> =
        chatDao.getMessages(conversationId)

    suspend fun saveDraft(
        conversationId: String,
        draftText: String,
        updatedAt: Long = System.currentTimeMillis()
    ) {
        val timestamp = if (draftText.isBlank()) 0L else updatedAt
        chatDao.updateDraft(conversationId, draftText, timestamp)
    }

    fun cachedSlashCommands(conversationId: String): List<SlashCommandDescriptor> =
        slashCommandCache[conversationId].orEmpty()

    suspend fun loadSlashCommands(
        conversationId: String,
        targetBotId: String? = null
    ): List<SlashCommandDescriptor> = runCatching {
        val commands = apiClient.getSlashCommands(
            conversationId = conversationId,
            botId = targetBotId
        ).commands
        slashCommandCache[conversationId] = commands
        commands
    }.getOrDefault(emptyList())

    suspend fun submitCardAction(
        messageId: String,
        request: CardActionRequest
    ): CardPayload? = submitCardAction(
        messageId = messageId,
        action = request.action,
        optionId = request.optionId,
        itemId = request.itemId
    )

    suspend fun submitCardAction(
        messageId: String,
        action: String? = null,
        optionId: String? = null,
        itemId: String? = null
    ): CardPayload? = runCatching {
        val response = apiClient.postCardAction(
            messageId = messageId,
            request = CardActionRequest(
                action = action,
                optionId = optionId,
                itemId = itemId
            )
        )
        val card = response.card ?: return@runCatching null
        chatDao.updateMessageCardJson(
            messageId,
            AppJson.encodeToString(CardPayload.serializer(), card)
        )
        card
    }.getOrNull()

    suspend fun pendingOutgoingMediaPaths(): Set<String> =
        chatDao.getPendingLocalMediaPaths().toSet()

    // ------------------------------------------------------------------
    // Realtime event ingestion
    // ------------------------------------------------------------------
    suspend fun handleRealtimeEvent(event: WsEvent) {
        when (event.type) {
            "message.created" -> event.message?.let { mergeIncomingMessage(it, true) }
            "message.deleted" -> {
                val messageId = event.messageId
                if (!messageId.isNullOrBlank()) {
                    val existing = chatDao.findByServerId(messageId)
                        ?: chatDao.getMessage(messageId)
                    chatDao.markDeletedOnServer(messageId)
                    advanceDeletionCursor(event.deletedAt, messageId)
                    val conversationId = event.conversationId
                        ?.takeIf { it.isNotBlank() }
                        ?: existing?.conversationId
                    if (!conversationId.isNullOrBlank()) {
                        refreshConversationPreview(conversationId)
                    }
                }
            }
            "conversation.created", "conversation.updated" -> {
                handleConversationUpsertEvent(event)
            }
            "conversation.closing" -> handleConversationClosingEvent(event)
            "conversation.archived" -> handleConversationArchivedEvent(event)
            "typing.status" -> handleTypingEvent(event)
            "bot.presence" -> {
                val botId = event.botId ?: return
                chatDao.updateBotOnline(botId, event.online ?: false)
            }
            "bot.updated" -> event.bot?.let { handleBotUpdated(it) }
            "user.updated" -> event.user?.let { handleUserUpdated(it) }
            "message.updated" -> event.message?.let { mergeIncomingMessage(it, true) }
            "message.card.updated" -> {
                val messageId = event.messageId
                val card = event.card
                if (!messageId.isNullOrBlank() && card != null) {
                    chatDao.updateMessageCardJson(
                        serverId = messageId,
                        cardJson = AppJson.encodeToString(
                            CardPayload.serializer(),
                            card
                        )
                    )
                }
            }
        }
    }

    private suspend fun handleConversationUpsertEvent(event: WsEvent) {
        val conversation = event.conversation
        if (conversation == null) {
            runCatching { refreshConversations() }
            return
        }
        val archivedAt = conversation.archivedAt ?: event.archivedAt
        if (archivedAt != null) {
            archiveWorldConversationLocally(
                conversationId = conversation.id,
                reason = event.reason,
                archivedAt = archivedAt
            )
            return
        }
        syncClosingStateFromConversation(conversation)
        upsertConversationDto(conversation)
    }

    private suspend fun handleConversationArchivedEvent(event: WsEvent) {
        val conversationId = event.conversationId
            ?.takeIf { it.isNotBlank() }
            ?: event.conversation?.id?.takeIf { it.isNotBlank() }
            ?: return
        val archivedAt = event.archivedAt ?: event.conversation?.archivedAt
        archiveWorldConversationLocally(
            conversationId = conversationId,
            reason = event.reason,
            archivedAt = archivedAt
        )
    }

    private suspend fun archiveWorldConversationLocally(
        conversationId: String,
        reason: String?,
        archivedAt: Long?
    ) {
        val id = conversationId.trim()
        if (id.isEmpty()) return
        removeClosingState(id)
        val existing = chatDao.getConversation(id)
        if (existing != null && existing.kind != "world") return
        activeConversations.remove(id)
        clearTyping(id)
        chatDao.deleteMessagesForConversation(id)
        chatDao.deleteConversation(id)
        _archivedConversations.emit(
            ConversationArchivedEvent(
                conversationId = id,
                reason = reason,
                archivedAt = archivedAt
            )
        )
    }

    private suspend fun handleBotUpdated(bot: BotProfile) {
        if (bot.id.isBlank()) return
        chatDao.upsertBot(botToEntity(bot))
        updateProfilesInCachedViews(
            senderType = "bot",
            profileId = bot.id,
            displayName = bot.displayName,
            bio = bot.bio,
            avatarUrl = bot.avatarUrl,
            online = bot.online,
            statusEmoji = bot.statusEmoji,
            statusText = bot.statusText,
            statusUpdatedAt = bot.statusUpdatedAt
        )
    }

    private suspend fun handleUserUpdated(user: UserProfile) {
        if (user.id.isBlank()) return
        chatDao.upsertUser(userToEntity(user))
        if (prefs.currentUser()?.id == user.id) {
            prefs.saveUser(user)
        }
        updateProfilesInCachedViews(
            senderType = "user",
            profileId = user.id,
            displayName = user.displayName,
            bio = user.bio,
            avatarUrl = user.avatarUrl,
            online = user.online
        )
    }

    private suspend fun updateProfilesInCachedViews(
        senderType: String,
        profileId: String,
        displayName: String,
        bio: String,
        avatarUrl: String?,
        online: Boolean,
        statusEmoji: String = "",
        statusText: String = "",
        statusUpdatedAt: Long? = null
    ) {
        chatDao.updateMessageSender(
            senderType = senderType,
            senderId = profileId,
            displayName = displayName,
            avatarUrl = avatarUrl
        )
        val updateDirectTitle = shouldUpdateDirectTitleOnProfileEvent(
            senderType = senderType,
            profileId = profileId,
            currentUserId = currentUser()?.id
        )
        val conversations = runCatching { chatDao.getAllConversations() }
            .getOrDefault(emptyList())
        for (conversation in conversations) {
            if (conversation.type != "direct") continue
            val members = runCatching {
                AppJson.decodeFromString<List<ConversationMember>>(
                    conversation.membersJson
                )
            }.getOrDefault(emptyList())
            if (members.isEmpty()) continue
            var matched = false
            val updatedMembers = members.map { member ->
                if (
                    member.type == senderType &&
                    member.profile.id == profileId
                ) {
                    matched = true
                    member.copy(
                        profile = member.profile.copy(
                            displayName = displayName.ifBlank {
                                member.profile.displayName
                            },
                            bio = bio,
                            avatarUrl = avatarUrl,
                            online = online,
                            statusEmoji = if (senderType == "bot") {
                                statusEmoji
                            } else {
                                member.profile.statusEmoji
                            },
                            statusText = if (senderType == "bot") {
                                statusText
                            } else {
                                member.profile.statusText
                            },
                            statusUpdatedAt = if (senderType == "bot") {
                                statusUpdatedAt
                            } else {
                                member.profile.statusUpdatedAt
                            }
                        )
                    )
                } else {
                    member
                }
            }
            if (!matched) continue
            val updatedTitle = if (updateDirectTitle) {
                displayName.takeIf { it.isNotBlank() }
                    ?: conversation.title
            } else {
                conversation.title
            }
            chatDao.upsertConversation(
                conversation.copy(
                    title = updatedTitle,
                    membersJson = AppJson.encodeToString(updatedMembers)
                )
            )
        }
    }

    private fun handleTypingEvent(event: WsEvent) {
        val conversationId = event.conversationId ?: return
        val actor = TypingActor(
            actorType = event.actorType ?: "user",
            actorId = event.actorId ?: "",
            displayName = event.displayName ?: ""
        )
        val isTyping = event.isTyping ?: false
        val updated = _typingActors.value.toMutableMap()
        val list = (updated[conversationId] ?: emptyList())
            .filterNot { it.actorType == actor.actorType && it.actorId == actor.actorId }
            .toMutableList()
        if (isTyping) list.add(actor)
        if (list.isEmpty()) updated.remove(conversationId) else updated[conversationId] = list
        _typingActors.value = updated
    }

    // ------------------------------------------------------------------
    // DTO <-> Entity conversion / merge
    // ------------------------------------------------------------------
    private fun conversationToEntity(
        conversation: Conversation,
        existing: ConversationEntity?
    ): ConversationEntity {
        val preview = conversation.lastMessage?.let { previewMessage(it) }
        return ConversationEntity(
            id = conversation.id,
            type = conversation.type,
            title = conversation.title,
            avatarUrl = conversation.avatarUrl,
            unreadCount = existing?.unreadCount ?: 0,
            isPinned = existing?.isPinned ?: false,
            lastMessagePreview = preview ?: existing?.lastMessagePreview,
            lastMessageAt = conversation.lastMessage?.createdAt ?: existing?.lastMessageAt,
            membersJson = AppJson.encodeToString(conversation.members),
            settingsJson = AppJson.encodeToString(conversation.settings),
            updatedAt = conversation.updatedAt,
            draftText = existing?.draftText ?: "",
            draftUpdatedAt = existing?.draftUpdatedAt ?: 0L,
            kind = conversation.kind.ifBlank { "normal" },
            worldPlaceId = conversation.worldPlaceId,
            archivedAt = conversation.archivedAt,
            syncedMinCreatedAt = existing?.syncedMinCreatedAt,
            syncedMinMessageId = existing?.syncedMinMessageId,
            syncedMaxCreatedAt = existing?.syncedMaxCreatedAt,
            syncedMaxMessageId = existing?.syncedMaxMessageId
        )
    }

    private fun messageToEntity(message: Message): MessageEntity {
        val attachmentJson = message.attachment?.let {
            AppJson.encodeToString(Attachment.serializer(), it)
        }
        val cardJson = message.card?.let {
            AppJson.encodeToString(CardPayload.serializer(), it)
        }
        return MessageEntity(
            id = message.id.ifBlank { message.clientNonce ?: "" },
            serverId = message.id.takeIf { it.isNotBlank() },
            conversationId = message.conversationId,
            senderType = message.senderType,
            senderId = message.sender.id,
            senderName = message.sender.displayName,
            senderAvatarUrl = message.sender.avatarUrl,
            messageType = message.type,
            text = if (message.deleted) null else message.text,
            attachmentJson = if (message.deleted) null else attachmentJson,
            localMediaPath = null,
            replyToId = message.replyToId,
            mentionedBotIdsJson = AppJson.encodeToString(message.mentionedBotIds),
            clientNonce = message.clientNonce,
            sendStatus = OutboxState.SENT,
            hiddenLocally = false,
            deletedOnServer = message.deleted,
            createdAt = message.createdAt,
            cardJson = if (message.deleted) null else cardJson
        )
    }

    private fun previewTextForMessage(message: MessageEntity?): String? {
        if (message == null) return null
        if (message.deletedOnServer) return "[消息已撤回]"
        val preview = OutboxState.previewText(message)
        if (preview.isNotBlank()) return preview
        return when (message.messageType) {
            "image" -> "[图片]"
            "audio" -> "[语音]"
            "file" -> "[文件]"
            else -> null
        }
    }

    private suspend fun refreshConversationPreview(conversationId: String) {
        val latest = chatDao.getLatestVisibleMessage(conversationId)
        chatDao.updateConversationPreviewText(conversationId, previewTextForMessage(latest))
    }

    private fun botToEntity(bot: BotProfile): BotEntity = BotEntity(
        id = bot.id,
        accountId = bot.accountId,
        displayName = bot.displayName,
        bio = bot.bio,
        enabled = bot.enabled,
        online = bot.online,
        avatarUrl = bot.avatarUrl,
        statusEmoji = bot.statusEmoji,
        statusText = bot.statusText,
        statusUpdatedAt = bot.statusUpdatedAt
    )

    private fun userToEntity(user: UserProfile): UserEntity = UserEntity(
        id = user.id,
        username = user.username.orEmpty(),
        displayName = user.displayName,
        bio = user.bio,
        role = user.role,
        online = user.online,
        avatarUrl = user.avatarUrl
    )

    suspend fun upsertConversationDto(conversation: Conversation) {
        syncClosingStateFromConversation(conversation)
        val existing = chatDao.getConversation(conversation.id)
        chatDao.upsertConversation(
            conversationToEntity(conversation, existing)
        )
        // IMPORTANT: never merge conversation.lastMessage into `messages`.
        // The preview/time already live on the conversation row; merging the
        // isolated latest message would poison getMaxMessageCursor and cause
        // older history to be skipped after a long offline period.
    }

    suspend fun mergeIncomingMessage(
        message: Message,
        incrementUnreadIfNew: Boolean = true,
        updateConversationPreview: Boolean = true
    ) {
        val incoming = messageToEntity(message)
        val existingByNonce = message.clientNonce?.let { chatDao.findByClientNonce(it) }
        val existingByServer = chatDao.findByServerId(message.id)
        val existing = existingByNonce ?: existingByServer
        val merged = if (existing != null) {
            if (existing.deletedOnServer || incoming.deletedOnServer) {
                existing.copy(
                    serverId = message.id.takeIf { it.isNotBlank() } ?: existing.serverId,
                    senderType = incoming.senderType,
                    senderId = incoming.senderId,
                    senderName = incoming.senderName,
                    senderAvatarUrl = incoming.senderAvatarUrl,
                    messageType = incoming.messageType,
                    text = null,
                    attachmentJson = null,
                    replyToId = incoming.replyToId,
                    mentionedBotIdsJson = incoming.mentionedBotIdsJson,
                    clientNonce = existing.clientNonce ?: incoming.clientNonce,
                    sendStatus = OutboxState.SENT,
                    hiddenLocally = existing.hiddenLocally,
                    deletedOnServer = true,
                    createdAt = if (message.createdAt > 0L) message.createdAt else existing.createdAt,
                    localMediaPath = existing.localMediaPath,
                    cardJson = null
                )
            } else {
                existing.copy(
                    serverId = message.id.takeIf { it.isNotBlank() } ?: existing.serverId,
                    senderType = incoming.senderType,
                    senderId = incoming.senderId,
                    senderName = incoming.senderName,
                    senderAvatarUrl = incoming.senderAvatarUrl,
                    messageType = incoming.messageType,
                    text = incoming.text,
                    attachmentJson = incoming.attachmentJson ?: existing.attachmentJson,
                    replyToId = incoming.replyToId,
                    mentionedBotIdsJson = incoming.mentionedBotIdsJson,
                    clientNonce = existing.clientNonce ?: incoming.clientNonce,
                    sendStatus = OutboxState.SENT,
                    hiddenLocally = existing.hiddenLocally,
                    deletedOnServer = false,
                    createdAt = if (message.createdAt > 0L) message.createdAt else existing.createdAt,
                    localMediaPath = existing.localMediaPath,
                    cardJson = incoming.cardJson ?: existing.cardJson
                )
            }
        } else {
            if (incoming.deletedOnServer) {
                incoming.copy(
                    text = null,
                    attachmentJson = null,
                    cardJson = null
                )
            } else {
                incoming
            }
        }
        chatDao.upsertMessage(merged)
        val conversation = chatDao.getConversation(merged.conversationId)
        if (conversation != null) {
            if (
                UnreadPolicy.shouldIncrementUnread(
                    existing = existing,
                    merged = merged,
                    currentUserId = currentUser()?.id,
                    conversationIsActive = merged.conversationId in activeConversations,
                    incrementUnreadIfNew = incrementUnreadIfNew
                )
            ) {
                chatDao.incrementUnread(merged.conversationId, 1)
            }
            if (
                updateConversationPreview &&
                merged.createdAt >= (conversation.lastMessageAt ?: 0L)
            ) {
                chatDao.updateConversationPreview(
                    merged.conversationId,
                    previewTextForMessage(merged) ?: "",
                    merged.createdAt
                )
            }
        }
        if (existing == null && incrementUnreadIfNew && !merged.deletedOnServer) {
            val me = currentUser()
            val fromOther = !(
                merged.senderType == "user" &&
                    !me?.id.isNullOrBlank() &&
                    merged.senderId == me?.id
            )
            if (
                fromOther &&
                prefs.notificationsEnabled &&
                (
                    !isAppInForeground() ||
                        merged.conversationId !in activeConversations
                )
            ) {
                notificationDispatcher?.invoke(
                    merged,
                    notificationTitleFor(conversation, merged)
                )
            }
        }
    }

    private fun notificationTitleFor(
        conversation: ConversationEntity?,
        message: MessageEntity
    ): String? {
        if (conversation == null) return null
        if (conversation.type == "group") {
            return conversation.title?.takeIf { it.isNotBlank() }
        }
        val members = runCatching {
            AppJson.decodeFromString<List<ConversationMember>>(
                conversation.membersJson
            )
        }.getOrDefault(emptyList())
        val currentUserId = currentUser()?.id
        val other = members.firstOrNull {
            !(it.type == "user" && it.profile.id == currentUserId)
        } ?: members.firstOrNull()
        return other?.profile?.displayName?.takeIf { it.isNotBlank() }
            ?: conversation.title?.takeIf { it.isNotBlank() }
            ?: message.senderName.takeIf { it.isNotBlank() }
    }

    // ------------------------------------------------------------------
    // Continuous sync bounds / deletion cursor
    // ------------------------------------------------------------------
    private fun cursorBefore(
        leftAt: Long,
        leftId: String,
        rightAt: Long,
        rightId: String
    ): Boolean =
        leftAt < rightAt || (leftAt == rightAt && leftId < rightId)

    private fun cursorAfter(
        leftAt: Long,
        leftId: String,
        rightAt: Long,
        rightId: String
    ): Boolean =
        leftAt > rightAt || (leftAt == rightAt && leftId > rightId)

    private suspend fun updateContiguousBoundsFromMessages(
        conversationId: String,
        messages: List<Message>
    ) {
        val usable = messages
            .filter { it.id.isNotBlank() }
            .sortedWith(compareBy({ it.createdAt }, { it.id }))
        if (usable.isEmpty()) return
        val incomingMin = usable.first()
        val incomingMax = usable.last()
        val existing = chatDao.getContiguousBounds(conversationId) ?: return
        var minAt = existing.syncedMinCreatedAt
        var minId = existing.syncedMinMessageId
        var maxAt = existing.syncedMaxCreatedAt
        var maxId = existing.syncedMaxMessageId
        if (
            minAt == null ||
            minId == null ||
            cursorBefore(
                incomingMin.createdAt,
                incomingMin.id,
                minAt,
                minId
            )
        ) {
            minAt = incomingMin.createdAt
            minId = incomingMin.id
        }
        if (
            maxAt == null ||
            maxId == null ||
            cursorAfter(
                incomingMax.createdAt,
                incomingMax.id,
                maxAt,
                maxId
            )
        ) {
            maxAt = incomingMax.createdAt
            maxId = incomingMax.id
        }
        chatDao.updateContiguousBounds(
            conversationId,
            minAt,
            minId,
            maxAt,
            maxId
        )
    }

    private fun currentDeletionScope(): String {
        val server = runCatching {
            ServerUrls.normalize(prefs.serverUrl)
        }.getOrDefault(prefs.serverUrl)
        val userId = currentUser()?.id.orEmpty()
        return "$server|$userId"
    }

    private fun readDeletionCursor(): Pair<Long, String> {
        val scope = currentDeletionScope()
        val storedTs = runCatching { prefs.deletionCursorTs }
            .getOrDefault(0L)
            .coerceAtLeast(0L)
        val storedId = runCatching { prefs.deletionCursorId }
            .getOrDefault("")
            .orEmpty()
        if (deletionCursorScopeKey != scope) {
            deletionCursorScopeKey = scope
            deletionCursorTsCache = storedTs
            deletionCursorIdCache = storedId
        } else if (
            cursorAfter(
                storedTs,
                storedId,
                deletionCursorTsCache,
                deletionCursorIdCache
            )
        ) {
            deletionCursorTsCache = storedTs
            deletionCursorIdCache = storedId
        }
        return deletionCursorTsCache to deletionCursorIdCache
    }

    private fun writeDeletionCursor(
        ts: Long,
        cursorId: String
    ): Boolean {
        val validTs = ts.coerceAtLeast(0L)
        if (validTs <= 0L) return false
        val normalizedId = cursorId.orEmpty()
        val (currentTs, currentId) = readDeletionCursor()
        if (
            !cursorAfter(
                validTs,
                normalizedId,
                currentTs,
                currentId
            )
        ) {
            return false
        }
        deletionCursorScopeKey = currentDeletionScope()
        deletionCursorTsCache = validTs
        deletionCursorIdCache = normalizedId
        runCatching { prefs.deletionCursorTs = validTs }
        runCatching { prefs.deletionCursorId = normalizedId }
        return true
    }

    private fun advanceDeletionCursor(
        deletedAt: Long?,
        messageId: String?
    ): Boolean {
        val ts = deletedAt ?: return false
        val id = messageId?.trim().orEmpty()
        if (ts <= 0L || id.isEmpty()) return false
        return writeDeletionCursor(ts, id)
    }

    private suspend fun syncDeletedMessages() {
        var (cursorTs, cursorId) = readDeletionCursor()
        var baselineNeeded = cursorTs <= 0L && cursorId.isBlank()
        var pages = 0
        while (pages < 5) {
            val response = try {
                apiClient.getMessageDeletions(
                    sinceTs = if (baselineNeeded) 0L else cursorTs,
                    sinceId = if (baselineNeeded) "" else cursorId,
                    limit = 200
                )
            } catch (_: ApiException) {
                // 404 / old server / network failure: skip silently.
                return
            } catch (_: Exception) {
                return
            }
            pages += 1
            val items = response.deletions
            val touchedConversations = linkedSetOf<String>()
            var advanced = false
            for (item in items) {
                val existing = chatDao.findByServerId(item.messageId)
                    ?: chatDao.getMessage(item.messageId)
                chatDao.markDeletedOnServer(item.messageId)
                val conversationId = existing?.conversationId
                    ?.takeIf { it.isNotBlank() }
                    ?: item.conversationId
                if (conversationId.isNotBlank()) {
                    touchedConversations.add(conversationId)
                }
                if (advanceDeletionCursor(item.deletedAt, item.messageId)) {
                    advanced = true
                }
            }
            val updated = readDeletionCursor()
            cursorTs = updated.first
            cursorId = updated.second
            for (conversationId in touchedConversations) {
                refreshConversationPreview(conversationId)
            }
            if (items.isEmpty()) {
                if (baselineNeeded) {
                    val baselineTs = response.serverNow
                        .takeIf { it > 0L }
                        ?: System.currentTimeMillis()
                    writeDeletionCursor(baselineTs, "")
                }
                break
            }
            baselineNeeded = false
            if (!response.hasMore || !advanced) break
        }
    }

    // ------------------------------------------------------------------
    // Sync / reconnect catch-up
    // ------------------------------------------------------------------
    suspend fun refreshConversations(): List<Conversation> {
        val list = apiClient.getConversations()
        val activeServerIds = list.map { it.id }.toSet()
        for (conversation in list) {
            upsertConversationDto(conversation)
        }
        for (worldId in chatDao.getWorldConversationIds()) {
            val local = chatDao.getConversation(worldId) ?: continue
            if (worldId !in activeServerIds || local.archivedAt != null) {
                purgeLocalConversationState(worldId)
                chatDao.deleteMessagesForConversation(worldId)
                chatDao.deleteWorldConversation(worldId)
            }
        }
        for (local in chatDao.getAllConversations()) {
            if (local.id in activeServerIds) continue
            if (local.kind == "normal" && local.type == "group") {
                purgeLocalConversationState(local.id)
                chatDao.deleteMessagesForConversation(local.id)
                chatDao.deleteConversation(local.id)
            }
        }
        runCatching { syncDeletedMessages() }
        return list
    }

    suspend fun setConversationPinned(conversationId: String, pinned: Boolean) {
        chatDao.setPinned(conversationId, pinned)
    }

    suspend fun markConversationRead(conversationId: String) {
        chatDao.clearUnread(conversationId)
    }

    suspend fun removeConversationLocally(conversationId: String) {
        purgeLocalConversationState(conversationId)
        chatDao.deleteMessagesForConversation(conversationId)
        chatDao.deleteConversation(conversationId)
    }

    /** Idempotent direct conversation creation via POST /api/conversations. */
    suspend fun openDirectConversation(userId: String?, botId: String?): Conversation {
        val conversation = apiClient.createConversation(
            CreateConversationRequest(
                type = "direct",
                userIds = userId?.takeIf { it.isNotBlank() }?.let { listOf(it) },
                botIds = botId?.takeIf { it.isNotBlank() }?.let { listOf(it) } ?: emptyList()
            )
        )
        upsertConversationDto(conversation)
        return conversation
    }

    suspend fun createGroupConversation(
        title: String,
        userIds: List<String>,
        botIds: List<String>
    ): Conversation {
        val conversation = apiClient.createConversation(
            CreateConversationRequest(
                type = "group",
                title = title,
                userIds = userIds.takeIf { it.isNotEmpty() },
                botIds = botIds
            )
        )
        upsertConversationDto(conversation)
        return conversation
    }

    suspend fun updateBotAvatar(botId: String, avatarUploadId: String): BotProfile {
        val bot = apiClient.updateBotAvatar(botId, avatarUploadId)
        chatDao.upsertBot(botToEntity(bot))
        return bot
    }

    suspend fun persistConversationSettings(
        conversationId: String,
        settings: ConversationSettings
    ) {
        val existing = chatDao.getConversation(conversationId) ?: return
        chatDao.upsertConversation(
            existing.copy(
                settingsJson = AppJson.encodeToString(
                    ConversationSettings.serializer(),
                    settings
                )
            )
        )
    }

    suspend fun refreshBotsAndUsers() {
        runCatching {
            apiClient.getBots().forEach { chatDao.upsertBot(botToEntity(it)) }
        }
        runCatching {
            apiClient.getUsers().forEach { chatDao.upsertUser(userToEntity(it)) }
        }
    }

    suspend fun fetchNewMessages(
        conversationId: String,
        limit: Int = 200,
        incrementUnreadIfNew: Boolean = true
    ) {
        fetchLock(conversationId).withLock {
            val existingBounds = chatDao.getContiguousBounds(conversationId)
            var cursor = if (
                existingBounds?.syncedMaxCreatedAt != null &&
                existingBounds.syncedMaxMessageId != null
            ) {
                MessageCursor(
                    existingBounds.syncedMaxCreatedAt,
                    existingBounds.syncedMaxMessageId
                )
            } else {
                null
            }
            val hadExistingCursor = cursor != null
            val effectiveIncrementUnread =
                incrementUnreadIfNew && hadExistingCursor
            var pages = 0
            var latestFetched: Message? = null
            var receivedAny = false
            while (pages < MAX_MESSAGE_FETCH_PAGES) {
                val response = apiClient.getMessages(
                    conversationId = conversationId,
                    after = cursor?.createdAt,
                    afterId = cursor?.id,
                    limit = limit
                )
                val messages = response.messages
                if (messages.isEmpty()) {
                    if (!hadExistingCursor && pages == 0) {
                        markOlderHistoryExhausted(conversationId)
                    }
                    break
                }
                receivedAny = true
                for (message in messages) {
                    mergeIncomingMessage(
                        message = message,
                        incrementUnreadIfNew = effectiveIncrementUnread,
                        updateConversationPreview = false
                    )
                    if (
                        latestFetched == null ||
                        message.createdAt >= latestFetched.createdAt
                    ) {
                        latestFetched = message
                    }
                }
                updateContiguousBoundsFromMessages(
                    conversationId,
                    messages
                )
                pages += 1
                if (!response.hasMore) {
                    if (!hadExistingCursor && pages == 1) {
                        markOlderHistoryExhausted(conversationId)
                    }
                    break
                }
                val last = messages.lastOrNull() ?: break
                val nextCursor = MessageCursor(
                    createdAt = last.createdAt,
                    id = last.id
                )
                if (
                    cursor != null &&
                    nextCursor.createdAt == cursor.createdAt &&
                    nextCursor.id == cursor.id
                ) {
                    break
                }
                cursor = nextCursor
            }
            if (latestFetched != null) {
                synchronized(knownEmptyConversationUpdatedAt) {
                    knownEmptyConversationUpdatedAt.remove(conversationId)
                }
                val conversation = chatDao.getConversation(conversationId)
                if (
                    conversation != null &&
                    latestFetched.createdAt >= (conversation.lastMessageAt ?: 0L)
                ) {
                    chatDao.updateConversationPreview(
                        conversationId,
                        previewMessage(latestFetched),
                        latestFetched.createdAt
                    )
                }
            } else if (!receivedAny && !hadExistingCursor) {
                val conv = chatDao.getConversation(conversationId)
                if (conv != null) {
                    synchronized(knownEmptyConversationUpdatedAt) {
                        knownEmptyConversationUpdatedAt[conversationId] =
                            conv.updatedAt
                    }
                }
            }
        }
    }

    suspend fun countSyncedMessages(conversationId: String): Int =
        chatDao.countSyncedMessages(conversationId)

    /**
     * Pulls one page of older history using the oldest synced local cursor.
     * Returns the server's `hasMore` so the room can decide whether to keep
     * offering「加载更早消息」.
     */
    suspend fun fetchOlderMessages(
        conversationId: String,
        limit: Int = 100
    ): Boolean {
        var bounds = chatDao.getContiguousBounds(conversationId)
        if (
            bounds?.syncedMinCreatedAt == null ||
            bounds.syncedMinMessageId == null
        ) {
            // No confirmed contiguous baseline yet (old upgrade / polluted
            // local cache): fetch the latest page to establish bounds first.
            val latest = apiClient.getMessages(
                conversationId = conversationId,
                limit = limit
            )
            for (message in latest.messages) {
                mergeIncomingMessage(
                    message = message,
                    incrementUnreadIfNew = false,
                    updateConversationPreview = false
                )
            }
            updateContiguousBoundsFromMessages(
                conversationId,
                latest.messages
            )
            if (!latest.hasMore) {
                markOlderHistoryExhausted(conversationId)
            }
            return latest.hasMore
        }
        val cursor = MessageCursor(
            bounds.syncedMinCreatedAt,
            bounds.syncedMinMessageId
        )
        val response = apiClient.getMessages(
            conversationId = conversationId,
            before = cursor.createdAt,
            beforeId = cursor.id,
            limit = limit
        )
        for (message in response.messages) {
            mergeIncomingMessage(
                message = message,
                incrementUnreadIfNew = false,
                updateConversationPreview = false
            )
        }
        updateContiguousBoundsFromMessages(
            conversationId,
            response.messages
        )
        if (!response.hasMore) {
            markOlderHistoryExhausted(conversationId)
        }
        return response.hasMore
    }

    private suspend fun shouldFetchNewMessages(
        serverConversation: Conversation
    ): Boolean {
        val bounds = chatDao.getContiguousBounds(serverConversation.id)
        val localMax = if (
            bounds?.syncedMaxCreatedAt != null &&
            bounds.syncedMaxMessageId != null
        ) {
            MessageCursor(
                bounds.syncedMaxCreatedAt,
                bounds.syncedMaxMessageId
            )
        } else {
            null
        }
        val serverLast = serverConversation.lastMessage
        if (serverLast != null) {
            if (localMax == null) return true
            return cursorAfter(
                serverLast.createdAt,
                serverLast.id,
                localMax.createdAt,
                localMax.id
            )
        }
        if (localMax != null && localMax.createdAt >= serverConversation.updatedAt) {
            return false
        }
        val knownEmptyUpdatedAt = synchronized(knownEmptyConversationUpdatedAt) {
            knownEmptyConversationUpdatedAt[serverConversation.id]
        }
        if (
            localMax == null &&
            knownEmptyUpdatedAt != null &&
            knownEmptyUpdatedAt >= serverConversation.updatedAt
        ) {
            return false
        }
        return true
    }

    suspend fun needsRoomCatchUp(conversationId: String): Boolean {
        if (
            realtimeClient.connectionState.value !=
            com.catchat.app.data.remote.ConnectionState.CONNECTED
        ) {
            return true
        }
        val conversation = chatDao.getConversation(conversationId) ?: return true
        val serverLastAt = conversation.lastMessageAt ?: return false
        val bounds = chatDao.getContiguousBounds(conversationId)
        val localMaxAt = bounds?.syncedMaxCreatedAt ?: return true
        if (bounds.syncedMaxMessageId == null) return true
        return localMaxAt < serverLastAt
    }

    suspend fun syncAll() {
        val serverConversations = runCatching { refreshConversations() }
            .getOrDefault(emptyList())
        runCatching { refreshBotsAndUsers() }
        val serverById = serverConversations.associateBy { it.id }
        for (conversation in chatDao.getAllConversations()) {
            val serverDto = serverById[conversation.id]
            if (serverDto != null && !shouldFetchNewMessages(serverDto)) {
                continue
            }
            runCatching {
                fetchNewMessages(conversation.id, incrementUnreadIfNew = false)
            }
        }
    }

    suspend fun syncOnReconnect() {
        val serverConversations = runCatching { refreshConversations() }
            .getOrDefault(emptyList())
        val serverById = serverConversations.associateBy { it.id }
        for (conversation in chatDao.getAllConversations()) {
            val serverDto = serverById[conversation.id]
            if (serverDto != null && !shouldFetchNewMessages(serverDto)) {
                continue
            }
            runCatching {
                fetchNewMessages(
                    conversation.id,
                    incrementUnreadIfNew = conversation.id !in activeConversations
                )
            }
        }
    }

    // ------------------------------------------------------------------
    // Outbox optimistic send / retry / recall
    // ------------------------------------------------------------------
    private fun currentUser(): UserProfile? = prefs.currentUser()

    private fun parseMentionedBotIds(json: String): List<String> =
        runCatching { AppJson.decodeFromString<List<String>>(json) }.getOrDefault(emptyList())

    suspend fun sendTextMessage(
        conversationId: String,
        text: String,
        replyToId: String? = null,
        mentionedBotIds: List<String> = emptyList()
    ): String {
        val user = currentUser()
        val nonce = OutboxState.newClientNonce()
        val now = System.currentTimeMillis()
        val entity = MessageEntity(
            id = nonce,
            serverId = null,
            conversationId = conversationId,
            senderType = "user",
            senderId = user?.id ?: "me",
            senderName = user?.displayName ?: "我",
            senderAvatarUrl = user?.avatarUrl,
            messageType = "text",
            text = text,
            attachmentJson = null,
            localMediaPath = null,
            replyToId = replyToId,
            mentionedBotIdsJson = AppJson.encodeToString(mentionedBotIds),
            clientNonce = nonce,
            sendStatus = OutboxState.SENDING,
            hiddenLocally = false,
            deletedOnServer = false,
            createdAt = now
        )
        chatDao.upsertMessage(entity)
        chatDao.updateConversationPreview(conversationId, text, now)
        scope.launch { deliverMessage(entity.id) }
        return entity.id
    }

    suspend fun sendImageMessage(
        conversationId: String,
        localMediaPath: String,
        text: String? = null,
        replyToId: String? = null,
        mentionedBotIds: List<String> = emptyList()
    ): String {
        val user = currentUser()
        val nonce = OutboxState.newClientNonce()
        val now = System.currentTimeMillis()
        val entity = MessageEntity(
            id = nonce,
            serverId = null,
            conversationId = conversationId,
            senderType = "user",
            senderId = user?.id ?: "me",
            senderName = user?.displayName ?: "我",
            senderAvatarUrl = user?.avatarUrl,
            messageType = "image",
            text = text,
            attachmentJson = null,
            localMediaPath = localMediaPath,
            replyToId = replyToId,
            mentionedBotIdsJson = AppJson.encodeToString(mentionedBotIds),
            clientNonce = nonce,
            sendStatus = OutboxState.SENDING,
            hiddenLocally = false,
            deletedOnServer = false,
            createdAt = now
        )
        chatDao.upsertMessage(entity)
        chatDao.updateConversationPreview(conversationId, "[图片]", now)
        scope.launch { deliverMessage(entity.id) }
        return entity.id
    }

    suspend fun sendFileMessage(
        conversationId: String,
        tempFile: File,
        fileName: String,
        mimeType: String
    ): String {
        val user = currentUser()
        val nonce = OutboxState.newClientNonce()
        val now = System.currentTimeMillis()
        val safeName = fileName.ifBlank { tempFile.name }
        val safeMime = mimeType.ifBlank { guessMimeType(safeName) }
        val attachment = Attachment(
            id = "",
            kind = "file",
            filename = safeName,
            mimeType = safeMime,
            sizeBytes = tempFile.length(),
            url = ""
        )
        val entity = MessageEntity(
            id = nonce,
            serverId = null,
            conversationId = conversationId,
            senderType = "user",
            senderId = user?.id ?: "me",
            senderName = user?.displayName ?: "我",
            senderAvatarUrl = user?.avatarUrl,
            messageType = "file",
            text = null,
            attachmentJson = AppJson.encodeToString(
                Attachment.serializer(),
                attachment
            ),
            localMediaPath = tempFile.absolutePath,
            replyToId = null,
            mentionedBotIdsJson = "[]",
            clientNonce = nonce,
            sendStatus = OutboxState.SENDING,
            hiddenLocally = false,
            deletedOnServer = false,
            createdAt = now
        )
        chatDao.upsertMessage(entity)
        chatDao.updateConversationPreview(conversationId, "[文件]", now)
        scope.launch { deliverMessage(entity.id) }
        return entity.id
    }

    suspend fun sendAudioMessage(
        conversationId: String,
        tempFile: File,
        durationMs: Long
    ): String {
        val user = currentUser()
        val nonce = OutboxState.newClientNonce()
        val now = System.currentTimeMillis()
        val attachment = Attachment(
            id = "",
            kind = "audio",
            filename = tempFile.name,
            mimeType = guessMimeType(tempFile.name).takeIf {
                it.startsWith("audio/")
            } ?: "audio/mp4",
            sizeBytes = tempFile.length(),
            url = ""
        )
        val entity = MessageEntity(
            id = nonce,
            serverId = null,
            conversationId = conversationId,
            senderType = "user",
            senderId = user?.id ?: "me",
            senderName = user?.displayName ?: "我",
            senderAvatarUrl = user?.avatarUrl,
            messageType = "audio",
            text = durationMs.coerceAtLeast(0L).toString(),
            attachmentJson = AppJson.encodeToString(
                Attachment.serializer(),
                attachment
            ),
            localMediaPath = tempFile.absolutePath,
            replyToId = null,
            mentionedBotIdsJson = "[]",
            clientNonce = nonce,
            sendStatus = OutboxState.SENDING,
            hiddenLocally = false,
            deletedOnServer = false,
            createdAt = now
        )
        chatDao.upsertMessage(entity)
        chatDao.updateConversationPreview(conversationId, "[语音]", now)
        scope.launch { deliverMessage(entity.id) }
        return entity.id
    }

    private suspend fun deliverMessage(localId: String) {
        var local = chatDao.getMessage(localId) ?: return
        val nonce = OutboxState.ensureClientNonce(local.clientNonce)
        if (local.clientNonce != nonce) {
            local = local.copy(clientNonce = nonce)
            chatDao.upsertMessage(local)
        }
        try {
            val mentioned = parseMentionedBotIds(local.mentionedBotIdsJson)
            val outgoing = SendMessageRequest(
                type = local.messageType,
                text = local.text,
                uploadId = null,
                replyToId = local.replyToId,
                mentionedBotIds = mentioned,
                clientNonce = nonce
            )
            val localAttachment = local.attachmentJson?.let {
                runCatching {
                    AppJson.decodeFromString<Attachment>(it)
                }.getOrNull()
            }
            val request = if (
                local.messageType in setOf("image", "file", "audio") &&
                !local.localMediaPath.isNullOrBlank()
            ) {
                val file = File(local.localMediaPath!!)
                val uploadKind = local.messageType
                val uploadName = localAttachment?.filename
                    ?.takeIf { it.isNotBlank() }
                    ?: file.name
                val uploadMime = localAttachment?.mimeType
                    ?.takeIf { it.isNotBlank() }
                    ?: guessMimeType(uploadName)
                val attachment = apiClient.upload(
                    kind = uploadKind,
                    filename = uploadName,
                    bytes = file.readBytes(),
                    contentType = uploadMime
                )
                outgoing.copy(type = local.messageType, uploadId = attachment.id)
            } else {
                outgoing
            }
            val serverMessage = apiClient.sendMessage(local.conversationId, request)
            mergeIncomingMessage(serverMessage, incrementUnreadIfNew = false)
            cleanupSentOutgoingMedia(local.id, nonce)
        } catch (error: Exception) {
            if (
                error is ApiException &&
                error.code == "WORLD_CHAT_ARCHIVED"
            ) {
                archiveWorldConversationLocally(
                    conversationId = local.conversationId,
                    reason = null,
                    archivedAt = System.currentTimeMillis()
                )
            } else {
                chatDao.markFailed(local.id)
            }
        }
    }

    /**
     * After the server confirms a media/file message, remove its temporary
     * `cacheDir/outgoing/` copy and forget the local path. Failed messages keep
     * both the path and file so the red retry button can re-upload them.
     */
    private suspend fun cleanupSentOutgoingMedia(localId: String, nonce: String) {
        val confirmed = chatDao.findByClientNonce(nonce) ?: chatDao.getMessage(localId)
        if (confirmed == null) return
        if (confirmed.sendStatus != OutboxState.SENT) return
        if (confirmed.attachmentJson.isNullOrBlank()) return
        val path = confirmed.localMediaPath?.takeIf { it.isNotBlank() } ?: return
        val cache = cacheDir ?: return
        val outgoingDir = runCatching { File(cache, "outgoing").canonicalFile }.getOrNull()
            ?: return
        val file = runCatching { File(path).canonicalFile }.getOrNull() ?: return
        if (file.parentFile != outgoingDir) return
        val removed = runCatching {
            !file.exists() || file.delete()
        }.getOrDefault(false)
        if (removed) {
            chatDao.clearLocalMediaPath(confirmed.id)
        }
    }

    suspend fun retryFailedMessage(localId: String) {
        val existing = chatDao.getMessage(localId) ?: return
        if (existing.sendStatus == OutboxState.SENT) return
        val retrying = OutboxState.prepareRetry(existing)
        chatDao.upsertMessage(retrying)
        scope.launch { deliverMessage(retrying.id) }
    }

    suspend fun deleteMessageLocally(id: String) {
        chatDao.markHiddenLocally(id)
    }

    suspend fun recallMessage(conversationId: String, serverId: String): Boolean {
        return try {
            val response = apiClient.deleteMessage(conversationId, serverId)
            chatDao.markDeletedOnServer(serverId)
            advanceDeletionCursor(response.deletedAt, serverId)
            refreshConversationPreview(conversationId)
            true
        } catch (_: Exception) {
            false
        }
    }

    // ------------------------------------------------------------------
    // History search (local + optional remote backfill)
    // ------------------------------------------------------------------
    suspend fun searchMessagesInConversation(
        conversationId: String,
        query: String,
        includeRemote: Boolean = true
    ): List<MessageEntity> {
        var results = chatDao.searchMessagesInConversation(conversationId, query)
        if (includeRemote && prefs.isLoggedIn() && query.isNotBlank()) {
            runCatching {
                apiClient.getMessages(
                    conversationId = conversationId,
                    limit = 100,
                    q = query
                ).messages.forEach {
                    mergeIncomingMessage(it, incrementUnreadIfNew = false)
                }
            }
            results = chatDao.searchMessagesInConversation(conversationId, query)
        }
        return results
    }

    suspend fun clearLocalConversationHistory(conversationId: String) {
        chatDao.clearLocalConversationHistory(conversationId)
    }

    /**
     * Pulls cloud-filtered history (image/file/audio) for a conversation and
     * merges it into Room. Returns whether the server reports older pages.
     */
    suspend fun syncTypedHistory(
        conversationId: String,
        type: String,
        before: Long? = null,
        beforeId: String? = null
    ): Boolean {
        val response = apiClient.getMessages(
            conversationId = conversationId,
            before = before,
            beforeId = beforeId,
            limit = 100,
            type = type
        )
        for (message in response.messages) {
            mergeIncomingMessage(message, incrementUnreadIfNew = false)
        }
        return response.hasMore
    }

    suspend fun searchMessagesGlobal(
        query: String,
        includeRemote: Boolean = false
    ): List<MessageEntity> {
        var results = chatDao.searchMessagesGlobal(query)
        if (includeRemote && prefs.isLoggedIn() && query.isNotBlank()) {
            runCatching {
                val conversations = apiClient.getConversations()
                for (conversation in conversations) {
                    apiClient.getMessages(
                        conversationId = conversation.id,
                        limit = 100,
                        q = query
                    ).messages.forEach {
                        mergeIncomingMessage(it, incrementUnreadIfNew = false)
                    }
                }
            }
            results = chatDao.searchMessagesGlobal(query)
        }
        return results
    }
}
