package com.catchat.app

import com.catchat.app.data.local.BotEntity
import com.catchat.app.data.local.CatChatDatabase
import com.catchat.app.data.local.ChatDao
import com.catchat.app.data.local.ContiguousBounds
import com.catchat.app.data.local.ConversationEntity
import com.catchat.app.data.local.MessageCursor
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.local.UserEntity
import com.catchat.app.data.remote.ActorRef
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.CardActionRequest
import com.catchat.app.data.remote.CardChecklistItem
import com.catchat.app.data.remote.CardOption
import com.catchat.app.data.remote.CardPayload
import com.catchat.app.data.remote.CardState
import com.catchat.app.data.remote.Conversation
import com.catchat.app.data.remote.Message
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.SessionStore
import com.catchat.app.data.remote.UserProfile
import com.catchat.app.data.remote.WsEvent
import com.catchat.app.data.repo.ChatRepository
import com.catchat.app.ui.common.builtinSlashCommands
import com.catchat.app.ui.common.cardPollFraction
import com.catchat.app.ui.common.computeUnreadJumpState
import com.catchat.app.ui.common.filterSlashCommands
import com.catchat.app.ui.common.formatBotStatusLabel
import com.catchat.app.ui.common.formatDraftPreview
import com.catchat.app.ui.common.resolveMentionedIds
import com.catchat.app.ui.common.skillSlashCommands
import com.catchat.app.ui.common.slashCommandFillText
import com.catchat.app.ui.room.isChecklistItemChecked
import com.catchat.app.ui.room.shouldAutoScrollToBottom
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

internal class V23FakeSessionStore : SessionStore {
    override var serverUrl: String = "http://localhost:1"
    override var accessToken: String? = "token-v23"
    override var currentUserJson: String? = null
    private var storedUser: UserProfile? = UserProfile(
        id = "u1",
        username = "wangh",
        displayName = "王同学",
        role = "user"
    )

    override fun currentUser(): UserProfile? = storedUser

    override fun saveUser(user: UserProfile) {
        storedUser = user
        currentUserJson = user.id
    }

    override fun saveLogin(
        serverUrl: String,
        accessToken: String,
        user: UserProfile
    ) {
        this.serverUrl = serverUrl
        this.accessToken = accessToken
        saveUser(user)
    }

    override fun clearToken() {
        accessToken = null
        currentUserJson = null
        storedUser = null
        deletionCursorTs = 0L
        deletionCursorId = ""
    }

    override fun isLoggedIn(): Boolean = !accessToken.isNullOrBlank()

    override var deletionCursorTs: Long = 0L
    override var deletionCursorId: String = ""

    override fun clearDeletionCursor() {
        deletionCursorTs = 0L
        deletionCursorId = ""
    }
}

internal class InMemoryChatDao : ChatDao {
    var recoverStuckSendingCalls: Int = 0
    private val conversations = linkedMapOf<String, ConversationEntity>()
    private val messages = linkedMapOf<String, MessageEntity>()
    private val bots = linkedMapOf<String, BotEntity>()
    private val users = linkedMapOf<String, UserEntity>()
    private val conversationsFlow =
        MutableStateFlow<List<ConversationEntity>>(emptyList())
    private val messagesFlow =
        MutableStateFlow<List<MessageEntity>>(emptyList())
    private val botsFlow = MutableStateFlow<List<BotEntity>>(emptyList())
    private val usersFlow = MutableStateFlow<List<UserEntity>>(emptyList())

    private fun emitConversations() {
        conversationsFlow.value = conversations.values.toList()
    }

    private fun emitMessages() {
        messagesFlow.value = messages.values.toList()
    }

    override fun observeConversations(): Flow<List<ConversationEntity>> =
        conversationsFlow

    override fun observeConversation(
        conversationId: String
    ): Flow<ConversationEntity?> =
        conversationsFlow.map { list ->
            list.firstOrNull { it.id == conversationId }
        }

    override suspend fun getConversation(
        conversationId: String
    ): ConversationEntity? = conversations[conversationId]

    override suspend fun getAllConversations(): List<ConversationEntity> =
        conversations.values.toList()

    override suspend fun getContiguousBounds(
        conversationId: String
    ): ContiguousBounds? =
        conversations[conversationId]?.let {
            ContiguousBounds(
                syncedMinCreatedAt = it.syncedMinCreatedAt,
                syncedMinMessageId = it.syncedMinMessageId,
                syncedMaxCreatedAt = it.syncedMaxCreatedAt,
                syncedMaxMessageId = it.syncedMaxMessageId
            )
        }

    override suspend fun updateContiguousBounds(
        conversationId: String,
        minCreatedAt: Long?,
        minId: String?,
        maxCreatedAt: Long?,
        maxId: String?
    ) {
        conversations[conversationId]?.let {
            conversations[conversationId] = it.copy(
                syncedMinCreatedAt = minCreatedAt,
                syncedMinMessageId = minId,
                syncedMaxCreatedAt = maxCreatedAt,
                syncedMaxMessageId = maxId
            )
            emitConversations()
        }
    }

    override suspend fun upsertConversation(conversation: ConversationEntity) {
        conversations[conversation.id] = conversation
        emitConversations()
    }

    override suspend fun upsertConversations(
        conversations: List<ConversationEntity>
    ) {
        conversations.forEach { this.conversations[it.id] = it }
        emitConversations()
    }

    override suspend fun incrementUnread(conversationId: String, delta: Int) {
        conversations[conversationId]?.let {
            conversations[conversationId] =
                it.copy(unreadCount = (it.unreadCount + delta).coerceAtLeast(0))
            emitConversations()
        }
    }

    override suspend fun clearUnread(conversationId: String) {
        conversations[conversationId]?.let {
            conversations[conversationId] = it.copy(unreadCount = 0)
            emitConversations()
        }
    }

    override suspend fun setPinned(conversationId: String, pinned: Boolean) {
        conversations[conversationId]?.let {
            conversations[conversationId] = it.copy(isPinned = pinned)
            emitConversations()
        }
    }

    override suspend fun togglePinned(conversationId: String) {
        conversations[conversationId]?.let {
            conversations[conversationId] =
                it.copy(isPinned = !it.isPinned)
            emitConversations()
        }
    }

    override suspend fun updateConversationPreview(
        conversationId: String,
        preview: String?,
        at: Long
    ) {
        conversations[conversationId]?.let {
            conversations[conversationId] = it.copy(
                lastMessagePreview = preview,
                lastMessageAt = at,
                updatedAt = at
            )
            emitConversations()
        }
    }

    override suspend fun updateConversationPreviewText(
        conversationId: String,
        preview: String?
    ) {
        conversations[conversationId]?.let {
            conversations[conversationId] =
                it.copy(lastMessagePreview = preview)
            emitConversations()
        }
    }

    override suspend fun updateDraft(
        conversationId: String,
        draftText: String,
        draftUpdatedAt: Long
    ) {
        conversations[conversationId]?.let {
            conversations[conversationId] = it.copy(
                draftText = draftText,
                draftUpdatedAt = draftUpdatedAt
            )
            emitConversations()
        }
    }

    override suspend fun deleteConversation(conversationId: String) {
        conversations.remove(conversationId)
        emitConversations()
    }

    override suspend fun getWorldConversationIds(): List<String> =
        conversations.values
            .filter { it.kind == "world" }
            .map { it.id }

    override suspend fun deleteWorldConversation(conversationId: String) {
        val existing = conversations[conversationId]
        if (existing != null && existing.kind == "world") {
            conversations.remove(conversationId)
            emitConversations()
        }
    }

    override suspend fun deleteArchivedWorldConversations(): Int {
        val targets = conversations.values
            .filter { it.kind == "world" && it.archivedAt != null }
            .map { it.id }
        targets.forEach { conversations.remove(it) }
        if (targets.isNotEmpty()) emitConversations()
        return targets.size
    }

    override suspend fun deleteMessagesForConversation(conversationId: String) {
        messages.entries.removeIf { it.value.conversationId == conversationId }
        emitMessages()
    }

    override fun observeMessages(conversationId: String): Flow<List<MessageEntity>> =
        messagesFlow.map { list ->
            list.filter {
                it.conversationId == conversationId && !it.hiddenLocally
            }.sortedWith(compareBy({ it.createdAt }, { it.id }))
        }

    override suspend fun getMessages(
        conversationId: String
    ): List<MessageEntity> =
        messages.values
            .filter { it.conversationId == conversationId && !it.hiddenLocally }
            .sortedWith(compareBy({ it.createdAt }, { it.id }))

    override fun observeMessagesByType(
        conversationId: String,
        messageType: String
    ): Flow<List<MessageEntity>> =
        observeMessages(conversationId).map { list ->
            list.filter {
                it.messageType == messageType && !it.deletedOnServer
            }
        }

    override suspend fun clearLocalConversationHistory(
        conversationId: String
    ): Int {
        var count = 0
        messages.entries.forEach { entry ->
            if (entry.value.conversationId == conversationId) {
                entry.setValue(entry.value.copy(hiddenLocally = true))
                count += 1
            }
        }
        emitMessages()
        return count
    }

    override suspend fun getMessage(id: String): MessageEntity? = messages[id]

    override suspend fun findByClientNonce(
        clientNonce: String
    ): MessageEntity? =
        messages.values.firstOrNull { it.clientNonce == clientNonce }

    override suspend fun findByServerId(serverId: String): MessageEntity? =
        messages.values.firstOrNull { it.serverId == serverId }

    override suspend fun upsertMessage(message: MessageEntity) {
        messages[message.id] = message
        emitMessages()
    }

    override suspend fun upsertMessages(messages: List<MessageEntity>) {
        messages.forEach { this.messages[it.id] = it }
        emitMessages()
    }

    override suspend fun backfillServerInfoByClientNonce(
        clientNonce: String,
        serverId: String?,
        sendStatus: String,
        createdAt: Long
    ) {
        messages.entries.forEach { entry ->
            if (entry.value.clientNonce == clientNonce) {
                entry.setValue(
                    entry.value.copy(
                        serverId = serverId,
                        sendStatus = sendStatus,
                        createdAt = createdAt
                    )
                )
            }
        }
        emitMessages()
    }

    override suspend fun updateSendStatus(localId: String, status: String) {
        messages[localId]?.let {
            messages[localId] = it.copy(sendStatus = status)
            emitMessages()
        }
    }

    override suspend fun markFailed(localId: String) {
        messages[localId]?.let {
            if (it.sendStatus == "SENDING" && it.serverId == null) {
                messages[localId] = it.copy(sendStatus = "FAILED")
                emitMessages()
            }
        }
    }

    override suspend fun recoverStuckSendingMessages(): Int {
        recoverStuckSendingCalls += 1
        var changed = 0
        messages.entries.forEach { entry ->
            val value = entry.value
            if (value.sendStatus == "SENDING" && value.serverId == null) {
                entry.setValue(value.copy(sendStatus = "FAILED"))
                changed += 1
            }
        }
        if (changed > 0) emitMessages()
        return changed
    }

    override suspend fun markHiddenLocally(id: String) {
        messages[id]?.let {
            messages[id] = it.copy(hiddenLocally = true)
            emitMessages()
        }
    }

    override suspend fun clearLocalMediaPath(id: String) {
        messages[id]?.let {
            messages[id] = it.copy(localMediaPath = null)
            emitMessages()
        }
    }

    override suspend fun updateMessageSender(
        senderType: String,
        senderId: String,
        displayName: String,
        avatarUrl: String?
    ): Int {
        var changed = 0
        messages.entries.forEach { entry ->
            val value = entry.value
            if (value.senderType == senderType && value.senderId == senderId) {
                entry.setValue(
                    value.copy(
                        senderName = displayName,
                        senderAvatarUrl = avatarUrl
                    )
                )
                changed += 1
            }
        }
        emitMessages()
        return changed
    }

    override suspend fun markDeletedOnServer(serverId: String) {
        messages.entries.forEach { entry ->
            val value = entry.value
            if (value.serverId == serverId || value.id == serverId) {
                entry.setValue(
                    value.copy(
                        deletedOnServer = true,
                        text = null,
                        attachmentJson = null,
                        cardJson = null
                    )
                )
            }
        }
        emitMessages()
    }

    override suspend fun updateMessageCardJson(
        serverId: String,
        cardJson: String
    ) {
        messages.entries.forEach { entry ->
            val value = entry.value
            if (value.serverId == serverId || value.id == serverId) {
                entry.setValue(value.copy(cardJson = cardJson))
            }
        }
        emitMessages()
    }

    override suspend fun getLatestMessage(
        conversationId: String
    ): MessageEntity? =
        messages.values
            .filter { it.conversationId == conversationId }
            .maxWithOrNull(compareBy({ it.createdAt }, { it.id }))

    override suspend fun getLatestVisibleMessage(
        conversationId: String
    ): MessageEntity? =
        messages.values
            .filter {
                it.conversationId == conversationId && !it.hiddenLocally
            }
            .maxWithOrNull(compareBy({ it.createdAt }, { it.id }))

    override suspend fun getPendingLocalMediaPaths(): List<String> =
        messages.values
            .filter {
                !it.localMediaPath.isNullOrBlank() &&
                    it.sendStatus in setOf("SENDING", "FAILED")
            }
            .mapNotNull { it.localMediaPath }

    private fun syncedMessages(conversationId: String): List<MessageEntity> =
        messages.values.filter {
            it.conversationId == conversationId &&
                it.sendStatus == "SENT" &&
                it.serverId != null
        }

    override suspend fun getMaxMessageCursor(
        conversationId: String
    ): MessageCursor? =
        syncedMessages(conversationId)
            .maxWithOrNull(
                compareBy({ it.createdAt }, { it.serverId ?: "" })
            )
            ?.let { MessageCursor(it.createdAt, it.serverId.orEmpty()) }

    override suspend fun getMinMessageCursor(
        conversationId: String
    ): MessageCursor? =
        syncedMessages(conversationId)
            .minWithOrNull(
                compareBy({ it.createdAt }, { it.serverId ?: "" })
            )
            ?.let { MessageCursor(it.createdAt, it.serverId.orEmpty()) }

    override suspend fun countSyncedMessages(conversationId: String): Int =
        syncedMessages(conversationId).size

    override suspend fun searchMessagesInConversation(
        conversationId: String,
        query: String
    ): List<MessageEntity> =
        messages.values.filter {
            it.conversationId == conversationId &&
                !it.hiddenLocally &&
                !it.deletedOnServer &&
                (it.text.orEmpty().contains(query) ||
                    it.senderName.contains(query))
        }

    override suspend fun searchMessagesGlobal(query: String): List<MessageEntity> =
        messages.values.filter {
            !it.hiddenLocally &&
                !it.deletedOnServer &&
                (it.text.orEmpty().contains(query) ||
                    it.senderName.contains(query))
        }

    override fun observeBots(): Flow<List<BotEntity>> = botsFlow

    override suspend fun getBots(): List<BotEntity> = bots.values.toList()

    override suspend fun getBot(botId: String): BotEntity? = bots[botId]

    override suspend fun upsertBot(bot: BotEntity) {
        bots[bot.id] = bot
        botsFlow.value = bots.values.toList()
    }

    override suspend fun upsertBots(bots: List<BotEntity>) {
        bots.forEach { this.bots[it.id] = it }
        botsFlow.value = this.bots.values.toList()
    }

    override suspend fun updateBotOnline(botId: String, online: Boolean) {
        bots[botId]?.let {
            bots[botId] = it.copy(online = online)
            botsFlow.value = bots.values.toList()
        }
    }

    override fun observeUsers(): Flow<List<UserEntity>> = usersFlow

    override suspend fun getUsers(): List<UserEntity> = users.values.toList()

    override suspend fun getUser(userId: String): UserEntity? = users[userId]

    override suspend fun upsertUser(user: UserEntity) {
        users[user.id] = user
        usersFlow.value = users.values.toList()
    }

    override suspend fun upsertUsers(users: List<UserEntity>) {
        users.forEach { this.users[it.id] = it }
        usersFlow.value = this.users.values.toList()
    }

    override suspend fun updateUserOnline(userId: String, online: Boolean) {
        users[userId]?.let {
            users[userId] = it.copy(online = online)
            usersFlow.value = users.values.toList()
        }
    }
}

class V23UiAndSyncTest {
    private lateinit var server: MockWebServer
    private lateinit var apiClient: ApiClient
    private lateinit var prefs: V23FakeSessionStore

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        prefs = V23FakeSessionStore().apply {
            serverUrl = server.url("/").toString()
        }
        apiClient = ApiClient(
            baseUrlProvider = { prefs.serverUrl },
            tokenProvider = { prefs.accessToken }
        )
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun enqueueJson(json: String, code: Int = 200) {
        server.enqueue(
            MockResponse()
                .setResponseCode(code)
                .addHeader("Content-Type", "application/json; charset=utf-8")
                .setBody(json)
        )
    }

    private fun repository(dao: InMemoryChatDao): ChatRepository =
        ChatRepository(
            chatDao = dao,
            apiClient = apiClient,
            prefs = prefs,
            realtimeClient = RealtimeClient(prefs.serverUrl, prefs.accessToken),
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        )

    private fun messageJson(
        id: String,
        createdAt: Long,
        conversationId: String = "c1",
        senderType: String = "user",
        senderId: String = "u-2",
        text: String = "msg-$id"
    ): String = """
        {
          "id": "$id",
          "conversationId": "$conversationId",
          "senderType": "$senderType",
          "sender": {
            "id": "$senderId",
            "type": "$senderType",
            "displayName": "朋友"
          },
          "type": "text",
          "text": "$text",
          "attachment": null,
          "replyToId": null,
          "mentionedBotIds": [],
          "clientNonce": null,
          "deleted": false,
          "deletedAt": null,
          "createdAt": $createdAt
        }
    """.trimIndent()

    @Test
    fun migration1To2IsLosslessAndDeclaresSixColumns() {
        val sql = CatChatDatabase.MIGRATION_1_2_SQL
        assertEquals(6, sql.size)
        assertEquals(sql, com.catchat.app.data.local.MIGRATION_1_2_SQL)
        assertEquals(
            "ALTER TABLE conversations ADD COLUMN draftText TEXT NOT NULL DEFAULT ''",
            sql[0]
        )
        assertEquals(
            "ALTER TABLE conversations ADD COLUMN draftUpdatedAt INTEGER NOT NULL DEFAULT 0",
            sql[1]
        )
        assertEquals(
            "ALTER TABLE messages ADD COLUMN cardJson TEXT",
            sql[2]
        )
        assertTrue(sql.any { it.contains("statusEmoji TEXT NOT NULL DEFAULT ''") })
        assertTrue(sql.any { it.contains("statusText TEXT NOT NULL DEFAULT ''") })
        assertTrue(sql.any { it.contains("statusUpdatedAt INTEGER") })
        assertTrue(sql.all { it.startsWith("ALTER TABLE ") })
        assertFalse(sql.any { it.contains("DROP ", ignoreCase = true) })
    }

    @Test
    fun upsertConversationDtoNeverMergesLastMessageIntoMessages() = runBlocking {
        val dao = InMemoryChatDao()
        val repo = repository(dao)
        val conversation = AppJson.decodeFromString<Conversation>(
            """
            {
              "id": "c1",
              "type": "group",
              "title": "测试群",
              "updatedAt": 2000,
              "lastMessage": ${messageJson("m-last", 1999, text = "最后一条预览")}
            }
            """.trimIndent()
        )
        repo.upsertConversationDto(conversation)
        assertTrue(dao.getMessages("c1").isEmpty())
        assertNull(dao.getMaxMessageCursor("c1"))
        assertNull(dao.getMinMessageCursor("c1"))
        val stored = dao.getConversation("c1")
        assertNotNull(stored)
        assertEquals("最后一条预览", stored?.lastMessagePreview)
        assertEquals(1999L, stored?.lastMessageAt)

        repo.saveDraft("c1", "还没写完的草稿")
        val withDraft = dao.getConversation("c1")
        assertEquals("还没写完的草稿", withDraft?.draftText)
        assertTrue((withDraft?.draftUpdatedAt ?: 0L) > 0L)
        repo.upsertConversationDto(conversation.copy(title = "改名后的群"))
        assertTrue(dao.getMessages("c1").isEmpty())
        assertEquals("还没写完的草稿", dao.getConversation("c1")?.draftText)
        assertTrue((dao.getConversation("c1")?.draftUpdatedAt ?: 0L) > 0L)
    }

    @Test
    fun fetchNewMessagesLoopsUntilHasMoreIsFalse() = runBlocking {
        val dao = InMemoryChatDao()
        val repo = repository(dao)
        enqueueJson(
            """{"messages":[${messageJson("m1", 100)},${messageJson("m2", 200)}],"hasMore":true}"""
        )
        enqueueJson(
            """{"messages":[${messageJson("m3", 300)}],"hasMore":false}"""
        )
        repo.fetchNewMessages("c1", limit = 2, incrementUnreadIfNew = false)
        assertEquals(
            listOf("m1", "m2", "m3"),
            dao.getMessages("c1").map { it.id }
        )
        val firstRequest = server.takeRequest()
        val secondRequest = server.takeRequest()
        assertTrue(firstRequest.path.orEmpty().contains("limit=2"))
        assertFalse(firstRequest.path.orEmpty().contains("after="))
        assertTrue(secondRequest.path.orEmpty().contains("after=200"))
        assertTrue(secondRequest.path.orEmpty().contains("afterId=m2"))
    }

    @Test
    fun fetchNewMessagesCapsAtTenPages() = runBlocking {
        val dao = InMemoryChatDao()
        val repo = repository(dao)
        repeat(10) { page ->
            val index = page + 1
            enqueueJson(
                """{"messages":[${messageJson("m$index", index * 100L)}],"hasMore":true}"""
            )
        }
        repo.fetchNewMessages("c1", limit = 1, incrementUnreadIfNew = false)
        assertEquals(10, server.requestCount)
        assertEquals(10, dao.getMessages("c1").size)
    }

    @Test
    fun fetchOlderMessagesUsesMinCursorAndPreservesUnreadCount() = runBlocking {
        val dao = InMemoryChatDao()
        dao.upsertConversation(
            ConversationEntity(
                id = "c1",
                type = "group",
                title = "旧会话",
                unreadCount = 5,
                syncedMinCreatedAt = 1000L,
                syncedMinMessageId = "m-newest",
                syncedMaxCreatedAt = 1000L,
                syncedMaxMessageId = "m-newest"
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "m-newest",
                serverId = "m-newest",
                conversationId = "c1",
                senderType = "user",
                senderId = "u-2",
                text = "最新一条",
                sendStatus = "SENT",
                createdAt = 1000L
            )
        )
        val repo = repository(dao)
        enqueueJson(
            """{"messages":[${messageJson("m-old", 500, text = "更早的历史")}],"hasMore":true}"""
        )
        val hasMore = repo.fetchOlderMessages("c1", limit = 100)
        assertTrue(hasMore)
        assertEquals(
            listOf("m-old", "m-newest"),
            dao.getMessages("c1").map { it.id }
        )
        assertEquals(5, dao.getConversation("c1")?.unreadCount)
        val request = server.takeRequest()
        assertTrue(request.path.orEmpty().contains("before=1000"))
        assertTrue(request.path.orEmpty().contains("beforeId=m-newest"))
        assertTrue(request.path.orEmpty().contains("limit=100"))
    }

    @Test
    fun cardDtosAndWsCardUpdateAndNotificationDecode() {
        val message = AppJson.decodeFromString<com.catchat.app.data.remote.Message>(
            """
            {
              "id": "card-1",
              "conversationId": "c1",
              "senderType": "bot",
              "sender": {"id": "b1", "type": "bot", "displayName": "小禾"},
              "type": "card",
              "text": "[投票] 周末去哪吃",
              "card": {
                "cardType": "poll",
                "title": "周末去哪吃",
                "description": "选一个",
                "multiSelect": true,
                "options": [
                  {"id": "o1", "label": "拉面"},
                  {"id": "o2", "label": "火锅"}
                ],
                "state": {
                  "totalVoters": 2,
                  "counts": {"o1": 2, "o2": 1},
                  "mySelections": ["o1"]
                }
              },
              "createdAt": 100
            }
            """.trimIndent()
        )
        val card = message.card
        assertNotNull(card)
        assertEquals("poll", card?.cardType)
        assertEquals(2, card?.options?.size)
        assertEquals(2, card?.state?.counts?.get("o1"))
        assertEquals(listOf("o1"), card?.state?.mySelections)
        assertEquals(1f, cardPollFraction(2, 2))
        assertEquals(0f, cardPollFraction(0, 0))

        val encoded = AppJson.encodeToString(
            CardPayload.serializer(),
            card!!
        )
        val reparsed = AppJson.decodeFromString<CardPayload>(encoded)
        assertEquals("周末去哪吃", reparsed.title)

        val checklist = AppJson.decodeFromString<CardPayload>(
            """{"cardType":"checklist","title":"清单","items":[{"id":"i1","text":"身份证","checked":true}],"state":{"checkedIds":["i1"]}}"""
        )
        assertEquals("身份证", checklist.items.single().text)
        assertEquals(listOf("i1"), checklist.state?.checkedIds)

        val actionJson = AppJson.encodeToString(
            CardActionRequest(action = "vote", optionId = "o1")
        )
        assertTrue(actionJson.contains("\"optionId\":\"o1\""))

        val cardUpdated = AppJson.decodeFromString<WsEvent>(
            """
            {
              "type": "message.card.updated",
              "conversationId": "c1",
              "messageId": "card-1",
              "card": {"cardType":"poll","title":"周末去哪吃","state":{"counts":{"o1":3}}},
              "actor": {"type":"user","id":"u1","displayName":"王同学"}
            }
            """.trimIndent()
        )
        assertEquals("card-1", cardUpdated.messageId)
        assertEquals(3, cardUpdated.card?.state?.counts?.get("o1"))
        assertEquals("王同学", cardUpdated.actor?.displayName)

        val notificationEvent = AppJson.decodeFromString<WsEvent>(
            """
            {
              "type": "feed.notification.created",
              "unreadCount": 4,
              "notification": {
                "id": "n1",
                "kind": "mention",
                "actor": {"id":"u1","type":"user","displayName":"王同学"},
                "postId": "p1",
                "replyId": "r1",
                "preview": "快来 @小禾",
                "read": false,
                "createdAt": 1000
              }
            }
            """.trimIndent()
        )
        assertEquals(4, notificationEvent.unreadCount)
        assertEquals("n1", notificationEvent.notification?.id)
        assertEquals("mention", notificationEvent.notification?.kind)
        assertEquals("王同学", notificationEvent.notification?.actor?.displayName)
    }

    @Test
    fun draftUnreadCapsuleAndSlashFilterPureLogic() {
        assertEquals("[草稿] 还没写完", formatDraftPreview("还没写完"))
        assertEquals("☕ 手冲咖啡中", formatBotStatusLabel("☕", "手冲咖啡中"))
        assertEquals("手冲咖啡中", formatBotStatusLabel("", "手冲咖啡中"))
        assertEquals("", formatBotStatusLabel("☕", " "))

        val messages = listOf(
            MessageEntity(
                id = "m0",
                conversationId = "g1",
                senderType = "user",
                senderId = "u2",
                senderName = "阿周",
                text = "旧消息",
                createdAt = 1
            ),
            MessageEntity(
                id = "m1",
                conversationId = "g1",
                senderType = "user",
                senderId = "u2",
                senderName = "阿周",
                text = "在吗 @王同学",
                createdAt = 2
            ),
            MessageEntity(
                id = "m2",
                conversationId = "g1",
                senderType = "user",
                senderId = "u2",
                senderName = "阿周",
                text = "普通消息",
                createdAt = 3
            )
        )
        val mentionState = computeUnreadJumpState(
            messages = messages,
            initialUnreadCount = 2,
            currentUserId = "u1",
            currentUserDisplayName = "王同学"
        )
        assertEquals(2, mentionState.initialUnreadCount)
        assertEquals("m1", mentionState.firstUnreadMessageId)
        assertEquals(listOf("m1"), mentionState.unreadMentionMessageIds)
        assertTrue(mentionState.hasMention)
        assertTrue(mentionState.showMentionCapsule)
        assertFalse(mentionState.showCountCapsule)

        val countState = computeUnreadJumpState(
            messages = messages,
            initialUnreadCount = 8,
            currentUserId = "u1",
            currentUserDisplayName = "李明"
        )
        assertFalse(countState.showMentionCapsule)
        assertTrue(countState.showCountCapsule)
        val bigMessages = (1..10).map { index ->
            MessageEntity(
                id = "x$index",
                conversationId = "g1",
                senderType = "user",
                senderId = "u2",
                text = "消息 $index",
                createdAt = index.toLong()
            )
        }
        val bigState = computeUnreadJumpState(
            messages = bigMessages,
            initialUnreadCount = 8,
            currentUserId = "u1",
            currentUserDisplayName = "王同学"
        )
        assertEquals("x3", bigState.firstUnreadMessageId)
        assertTrue(bigState.showCountCapsule)
        assertEquals(
            "↑ 8 条新消息",
            "↑ ${bigState.initialUnreadCount} 条新消息"
        )

        val commands = listOf(
            com.catchat.app.data.remote.SlashCommandDescriptor(
                command = "/status",
                title = "状态",
                source = "builtin"
            ),
            com.catchat.app.data.remote.SlashCommandDescriptor(
                command = "/skill:tea",
                title = "泡茶",
                source = "skill",
                skillSlug = "tea"
            ),
            com.catchat.app.data.remote.SlashCommandDescriptor(
                command = "/weekly",
                title = "周末",
                source = "skill",
                skillSlug = "weekly"
            )
        )
        assertEquals(
            listOf("/status"),
            filterSlashCommands(commands, "/st").map { it.command }
        )
        assertEquals(
            listOf("/status", "/skill:tea"),
            filterSlashCommands(commands, "/s").map { it.command }
        )
        assertEquals(
            listOf("/skill:tea"),
            filterSlashCommands(commands, "/skill").map { it.command }
        )
        assertEquals(
            listOf("/weekly"),
            filterSlashCommands(commands, "/w").map { it.command }
        )
        assertEquals(emptyList<String>(), filterSlashCommands(commands, "/skill:tea ").map { it.command })
        assertEquals(
            listOf("/status"),
            builtinSlashCommands(commands).map { it.command }
        )
        assertEquals(
            listOf("/skill:tea", "/weekly"),
            skillSlashCommands(commands).map { it.command }
        )
        assertEquals("/skill:tea ", slashCommandFillText("/skill:tea"))
        assertEquals("/model ", slashCommandFillText("/model"))
        assertEquals("/status", slashCommandFillText("/status"))
    }

    @Test
    fun resolvesMentionedIdsForBotsAndUsersAndNotifications() {
        val bots = listOf(
            BotEntity(id = "b1", accountId = "xiaohe", displayName = "小禾")
        )
        val users = listOf(
            UserEntity(id = "u2", username = "azhou", displayName = "阿周"),
            UserEntity(id = "u1", username = "wangh", displayName = "王同学")
        )
        val resolution = resolveMentionedIds(
            text = "周末一起 @小禾 @阿周",
            bots = bots,
            users = users,
            pickedBotIds = setOf("b1"),
            pickedUserIds = setOf("u2")
        )
        assertEquals(listOf("b1"), resolution.botIds)
        assertEquals(listOf("u2"), resolution.userIds)
        assertEquals(resolution.botIds, resolution.first)
        assertEquals(resolution.userIds, resolution.second)
        val ghost = resolveMentionedIds(
            text = "没有提及",
            bots = bots,
            users = users,
            pickedBotIds = setOf("b1"),
            pickedUserIds = setOf("u2")
        )
        assertTrue(ghost.botIds.isEmpty())
        assertTrue(ghost.userIds.isEmpty())
        val notification = com.catchat.app.data.remote.FeedNotification(
            id = "n1",
            kind = "like",
            actor = com.catchat.app.data.remote.ActorRef(
                id = "b1",
                type = "bot",
                displayName = "小禾"
            )
        )
        assertEquals(
            "小禾 赞了你的动态",
            com.catchat.app.ui.common.feedNotificationActionText(
                notification.kind,
                notification.actor.displayName,
                notification.preview
            )
        )
    }

    @Test
    fun autoScrollAndChecklistAuthorityPureLogic() {
        assertTrue(
            shouldAutoScrollToBottom(
                firstScrollDone = false,
                highlightMessageId = null,
                previousLastMessageId = null,
                currentLastMessageId = "m1",
                isAtBottom = false,
                isOwnLastMessage = false
            )
        )
        assertFalse(
            shouldAutoScrollToBottom(
                firstScrollDone = true,
                highlightMessageId = null,
                previousLastMessageId = "m-last",
                currentLastMessageId = "m-last",
                isAtBottom = false,
                isOwnLastMessage = true
            )
        )
        assertFalse(
            shouldAutoScrollToBottom(
                firstScrollDone = true,
                highlightMessageId = null,
                previousLastMessageId = "m-last",
                currentLastMessageId = "m-last",
                isAtBottom = true,
                isOwnLastMessage = true
            )
        )
        assertTrue(
            shouldAutoScrollToBottom(
                firstScrollDone = true,
                highlightMessageId = null,
                previousLastMessageId = "m1",
                currentLastMessageId = "m2",
                isAtBottom = true,
                isOwnLastMessage = false
            )
        )
        assertTrue(
            shouldAutoScrollToBottom(
                firstScrollDone = true,
                highlightMessageId = null,
                previousLastMessageId = "m1",
                currentLastMessageId = "m2",
                isAtBottom = false,
                isOwnLastMessage = true
            )
        )
        assertFalse(
            shouldAutoScrollToBottom(
                firstScrollDone = true,
                highlightMessageId = null,
                previousLastMessageId = "m1",
                currentLastMessageId = "m2",
                isAtBottom = false,
                isOwnLastMessage = false
            )
        )
        assertFalse(
            shouldAutoScrollToBottom(
                firstScrollDone = true,
                highlightMessageId = "m2",
                previousLastMessageId = "m1",
                currentLastMessageId = "m2",
                isAtBottom = true,
                isOwnLastMessage = true
            )
        )

        val item = CardChecklistItem(
            id = "i1",
            text = "身份证",
            checked = true
        )
        assertTrue(isChecklistItemChecked(item, null))
        assertFalse(
            isChecklistItemChecked(
                item,
                CardState(checkedIds = emptyList())
            )
        )
        assertTrue(
            isChecklistItemChecked(
                item,
                CardState(checkedIds = listOf("i1"))
            )
        )
        assertFalse(
            isChecklistItemChecked(
                CardChecklistItem(
                    id = "i2",
                    text = "充电宝",
                    checked = true
                ),
                CardState(checkedIds = listOf("i1"))
            )
        )
    }

    @Test
    fun mergeIncomingDeletedCardClearsLocalCardJson() = runBlocking {
        val dao = InMemoryChatDao()
        val repo = repository(dao)
        val liveCard = Message(
            id = "card-srv-1",
            conversationId = "c1",
            senderType = "bot",
            sender = ActorRef(
                id = "bot-1",
                type = "bot",
                displayName = "小禾"
            ),
            type = "card",
            text = "[投票] 周末去哪吃",
            card = CardPayload(
                cardType = "poll",
                title = "周末去哪吃",
                options = listOf(
                    CardOption(id = "o1", label = "拉面"),
                    CardOption(id = "o2", label = "火锅")
                )
            ),
            createdAt = 1000L
        )
        repo.mergeIncomingMessage(liveCard, incrementUnreadIfNew = false)
        val before = dao.findByServerId("card-srv-1")
        assertNotNull(before?.cardJson)
        repo.mergeIncomingMessage(
            liveCard.copy(deleted = true),
            incrementUnreadIfNew = false
        )
        val after = dao.findByServerId("card-srv-1")
        assertNotNull(after)
        assertTrue(after?.deletedOnServer == true)
        assertNull(after?.cardJson)
        dao.markDeletedOnServer("card-srv-1")
        assertNull(dao.findByServerId("card-srv-1")?.cardJson)
    }

    @Test
    fun syncOnReconnectCoversInactiveConversationAndIncrementsUnread() =
        runBlocking {
            val dao = InMemoryChatDao()
            val repo = repository(dao)
            enqueueJson(
                """
                {
                  "conversations": [{
                    "id": "c-bg",
                    "type": "group",
                    "title": "后台群",
                    "updatedAt": 1000,
                    "members": []
                  }]
                }
                """.trimIndent()
            )
            enqueueJson(
                """{"serverNow": 1500, "deletions": [], "hasMore": false}"""
            )
            enqueueJson(
                """{"messages":[${messageJson("m-bg", 2000, conversationId = "c-bg", senderType = "user", senderId = "u-2")}],"hasMore":false}"""
            )
            repo.syncOnReconnect()
            val conversation = dao.getConversation("c-bg")
            assertNotNull(conversation)
            // First sync on an empty local database must not mark history unread.
            assertEquals(0, conversation?.unreadCount)
            assertNotNull(dao.findByServerId("m-bg"))
            val firstRequest = server.takeRequest()
            val deletionRequest = server.takeRequest()
            val messageRequest = server.takeRequest()
            assertTrue(
                firstRequest.path.orEmpty().startsWith("/api/conversations")
            )
            assertTrue(
                deletionRequest.path.orEmpty()
                    .startsWith("/api/messages/deletions")
            )
            assertTrue(
                messageRequest.path.orEmpty()
                    .startsWith("/api/conversations/c-bg/messages")
            )
            // With an existing cursor, a newly fetched message increments unread.
            dao.upsertConversation(conversation!!.copy(unreadCount = 0))
            dao.upsertMessage(
                MessageEntity(
                    id = "m-bg",
                    conversationId = "c-bg",
                    serverId = "m-bg",
                    senderType = "user",
                    senderId = "u-2",
                    senderName = "朋友",
                    text = "msg-m-bg",
                    sendStatus = "SENT",
                    createdAt = 2000L
                )
            )
            enqueueJson(
                """
                {
                  "conversations": [{
                    "id": "c-bg",
                    "type": "group",
                    "title": "后台群",
                    "updatedAt": 3000,
                    "members": []
                  }]
                }
                """.trimIndent()
            )
            enqueueJson(
                """{"serverNow": 3500, "deletions": [], "hasMore": false}"""
            )
            enqueueJson(
                """{"messages":[${messageJson("m-bg-2", 3000, conversationId = "c-bg", senderType = "user", senderId = "u-2")}],"hasMore":false}"""
            )
            repo.syncOnReconnect()
            assertEquals(1, dao.getConversation("c-bg")?.unreadCount)
            assertNotNull(dao.findByServerId("m-bg-2"))
            assertNotNull(server.takeRequest())
            assertNotNull(server.takeRequest())
            assertNotNull(server.takeRequest())
        }

    @Test
    fun apiClientSupportsV23CardProfileNotificationsAndSlashEndpoints() =
        runBlocking {
            enqueueJson(
                """
                {
                  "messageId": "card-1",
                  "conversationId": "c1",
                  "card": {
                    "cardType": "poll",
                    "title": "周末去哪吃",
                    "options": [{"id":"o1","label":"拉面"}],
                    "state": {"totalVoters":1,"counts":{"o1":1}}
                  }
                }
                """.trimIndent()
            )
            val action = apiClient.postCardAction(
                "card-1",
                CardActionRequest(action = "vote", optionId = "o1")
            )
            assertEquals("card-1", action.messageId)
            assertEquals(1, action.card?.state?.counts?.get("o1"))
            val actionRequest = server.takeRequest()
            assertEquals("POST", actionRequest.method)
            assertEquals("/api/messages/card-1/card-action", actionRequest.path)
            val actionBody = AppJson.decodeFromString<Map<String, String>>(
                actionRequest.body.readUtf8()
            )
            assertEquals("vote", actionBody["action"])
            assertEquals("o1", actionBody["optionId"])

            enqueueJson(
                """
                {
                  "profile": {
                    "id": "bot-1",
                    "type": "bot",
                    "accountId": "xiaohe",
                    "displayName": "小禾",
                    "bio": "咖啡",
                    "online": true,
                    "statusEmoji": "☕",
                    "statusText": "手冲咖啡中",
                    "statusUpdatedAt": 1234
                  },
                  "stats": {"feedPostCount": 3},
                  "canEditProfile": false,
                  "canAdminConfigureBot": true,
                  "directConversationId": "c1"
                }
                """.trimIndent()
            )
            val profile = apiClient.getProfile("bot", "bot-1")
            assertEquals("小禾", profile.profile.displayName)
            assertEquals("☕", profile.profile.statusEmoji)
            assertEquals(1234L, profile.profile.statusUpdatedAt)
            assertEquals(3, profile.stats.feedPostCount)
            assertEquals("c1", profile.directConversationId)
            val profileRequest = server.takeRequest()
            assertEquals("/api/profiles/bot/bot-1", profileRequest.path)

            enqueueJson(
                """{"posts":[],"hasMore":false}"""
            )
            apiClient.getFeedPosts(
                limit = 10,
                authorType = "bot",
                authorId = "bot-1"
            )
            val feedRequest = server.takeRequest()
            assertTrue(feedRequest.path.orEmpty().contains("authorType=bot"))
            assertTrue(feedRequest.path.orEmpty().contains("authorId=bot-1"))
            assertTrue(feedRequest.path.orEmpty().contains("limit=10"))

            enqueueJson(
                """
                {
                  "notifications": [{
                    "id":"n1","kind":"reply",
                    "actor":{"id":"u2","type":"user","displayName":"阿周"},
                    "postId":"p1","replyId":"r1","preview":"回复",
                    "read":false,"createdAt":500
                  }],
                  "unreadCount": 1,
                  "hasMore": false
                }
                """.trimIndent()
            )
            val notifications = apiClient.getFeedNotifications(limit = 20)
            assertEquals(1, notifications.notifications.size)
            assertEquals("r1", notifications.notifications.single().replyId)
            assertEquals(1, notifications.unreadCount)
            val notificationsRequest = server.takeRequest()
            assertEquals("/api/feed/notifications?limit=20", notificationsRequest.path)

            enqueueJson("""{"unreadCount":2}""")
            assertEquals(2, apiClient.getFeedUnreadCount().unreadCount)
            val unreadRequest = server.takeRequest()
            assertEquals("/api/feed/notifications/unread-count", unreadRequest.path)

            enqueueJson("""{"ok":true,"unreadCount":0}""")
            val marked = apiClient.markFeedNotificationsRead(all = true)
            assertEquals(0, marked.unreadCount)
            val markRequest = server.takeRequest()
            assertEquals("/api/feed/notifications/mark-read", markRequest.path)
            val markBody = markRequest.body.readUtf8()
            assertTrue(markBody.contains("\"all\":true"))
            assertTrue(markBody.contains("\"ids\":[]"))

            enqueueJson(
                """
                {
                  "botId": "xiaohe",
                  "botDisplayName": "小禾",
                  "fallback": false,
                  "commands": [{
                    "command": "/skill:tea",
                    "title": "泡茶",
                    "description": "技能",
                    "usage": "/skill:tea",
                    "source": "skill",
                    "adminOnly": false,
                    "requiresConfirm": false,
                    "skillSlug": "tea"
                  }]
                }
                """.trimIndent()
            )
            val slash = apiClient.getSlashCommands("c1", "bot-1")
            assertFalse(slash.fallback)
            assertEquals("/skill:tea", slash.commands.single().command)
            val slashRequest = server.takeRequest()
            assertTrue(
                slashRequest.path.orEmpty()
                    .startsWith("/api/conversations/c1/slash-commands?")
            )
            assertTrue(slashRequest.path.orEmpty().contains("botId=bot-1"))
        }

    @Test
    fun realtimeDisconnectResetsHasConnectedOnce() {
        val client = RealtimeClient("http://127.0.0.1:1", "token")
        val field = RealtimeClient::class.java.getDeclaredField(
            "hasConnectedOnce"
        )
        field.isAccessible = true
        field.setBoolean(client, true)
        assertTrue(field.getBoolean(client))
        client.disconnect()
        assertFalse(field.getBoolean(client))
    }

    @Test
    fun firstEmptyHistorySyncDoesNotIncrementUnreadOrNotify() = runBlocking {
        val dao = InMemoryChatDao()
        dao.upsertConversation(
            ConversationEntity(
                id = "c1",
                type = "group",
                title = "测试群",
                unreadCount = 0
            )
        )
        val notifications = mutableListOf<String>()
        val repo = ChatRepository(
            chatDao = dao,
            apiClient = apiClient,
            prefs = prefs,
            realtimeClient = RealtimeClient(prefs.serverUrl, prefs.accessToken),
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined),
            notificationDispatcher = { message, _ ->
                notifications.add(message.id)
            },
            isAppInForeground = { false }
        )
        enqueueJson(
            """{"messages":[${messageJson("m1", 100)}],"hasMore":false}"""
        )
        repo.fetchNewMessages("c1", incrementUnreadIfNew = true)
        assertEquals(0, dao.getConversation("c1")?.unreadCount)
        assertTrue(notifications.isEmpty())
        assertNotNull(dao.findByServerId("m1"))

        enqueueJson(
            """{"messages":[${messageJson("m2", 200)}],"hasMore":false}"""
        )
        repo.fetchNewMessages("c1", incrementUnreadIfNew = true)
        assertEquals(1, dao.getConversation("c1")?.unreadCount)
        assertEquals(listOf("m2"), notifications)
    }

    @Test
    fun apiClientSendsNgrokSkipBrowserWarningHeader() = runBlocking {
        enqueueJson(
            """{"id":"u1","type":"user","username":"alice","displayName":"Alice","bio":"","role":"user","online":false,"avatarUrl":null}"""
        )
        apiClient.getMe()
        val request = server.takeRequest()
        assertEquals(
            "true",
            request.getHeader("ngrok-skip-browser-warning")
        )
    }

    @Test
    fun syncAllSkipsMessageFetchWhenLocalDbAlreadyHasLatestMessage() = runBlocking {
        val dao = InMemoryChatDao()
        val repo = repository(dao)
        dao.upsertConversation(
            ConversationEntity(
                id = "c-synced",
                type = "direct",
                title = "苏禾",
                lastMessagePreview = "最新一条",
                lastMessageAt = 5000L,
                updatedAt = 5000L,
                syncedMinCreatedAt = 5000L,
                syncedMinMessageId = "m-latest",
                syncedMaxCreatedAt = 5000L,
                syncedMaxMessageId = "m-latest"
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "m-latest",
                serverId = "m-latest",
                conversationId = "c-synced",
                senderType = "bot",
                senderId = "b-1",
                senderName = "苏禾",
                text = "最新一条",
                sendStatus = "SENT",
                createdAt = 5000L
            )
        )
        enqueueJson(
            """
            {
              "conversations": [{
                "id": "c-synced",
                "type": "direct",
                "title": "苏禾",
                "updatedAt": 5000,
                "members": [],
                "lastMessage": ${messageJson("m-latest", 5000, conversationId = "c-synced", senderType = "bot", senderId = "b-1")}
              }]
            }
            """.trimIndent()
        )
        enqueueJson(
            """{"serverNow": 5500, "deletions": [], "hasMore": false}"""
        )
        enqueueJson("""{"bots":[]}""")
        enqueueJson("""{"users":[]}""")

        repo.syncAll()

        // Conversations + deletion sync + bots/users — ZERO /messages fetches!
        assertEquals(4, server.requestCount)
        assertTrue(server.takeRequest().path.orEmpty().startsWith("/api/conversations"))
        assertTrue(
            server.takeRequest().path.orEmpty()
                .startsWith("/api/messages/deletions")
        )
        assertTrue(server.takeRequest().path.orEmpty().startsWith("/api/bots"))
        assertTrue(server.takeRequest().path.orEmpty().startsWith("/api/users"))
    }

    @Test
    fun fetchOlderMessagesDoesNotOverwriteLatestConversationPreview() = runBlocking {
        val dao = InMemoryChatDao()
        val repo = repository(dao)
        dao.upsertConversation(
            ConversationEntity(
                id = "c-hist",
                type = "direct",
                title = "苏禾",
                lastMessagePreview = "最新消息",
                lastMessageAt = 9000L,
                updatedAt = 9000L,
                syncedMinCreatedAt = 9000L,
                syncedMinMessageId = "m-new",
                syncedMaxCreatedAt = 9000L,
                syncedMaxMessageId = "m-new"
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "m-new",
                serverId = "m-new",
                conversationId = "c-hist",
                senderType = "bot",
                senderId = "b-1",
                senderName = "苏禾",
                text = "最新消息",
                sendStatus = "SENT",
                createdAt = 9000L
            )
        )
        enqueueJson(
            """{"messages":[${messageJson("m-old", 1000, conversationId = "c-hist", senderType = "bot", senderId = "b-1")}],"hasMore":false}"""
        )

        val hasMore = repo.fetchOlderMessages("c-hist", limit = 100)
        assertFalse(hasMore)
        assertTrue(repo.hasExhaustedOlderHistory("c-hist"))
        assertNotNull(dao.findByServerId("m-old"))
        val conv = dao.getConversation("c-hist")
        assertEquals("最新消息", conv?.lastMessagePreview)
        assertEquals(9000L, conv?.lastMessageAt)
    }
}
