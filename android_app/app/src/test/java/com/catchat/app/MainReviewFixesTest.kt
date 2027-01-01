package com.catchat.app

import com.catchat.app.data.local.BotEntity
import com.catchat.app.data.local.CatChatDatabase
import com.catchat.app.data.local.ChatDao
import com.catchat.app.data.local.ConversationEntity
import com.catchat.app.data.local.FeedDao
import com.catchat.app.data.local.FeedPostEntity
import com.catchat.app.data.local.FeedReplyEntity
import com.catchat.app.data.local.MARK_FAILED_MESSAGE_SQL
import com.catchat.app.data.local.MessageCursor
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.local.RECOVER_STUCK_SENDING_MESSAGES_SQL
import com.catchat.app.data.local.UserEntity
import com.catchat.app.data.remote.ActorRef
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.Attachment
import com.catchat.app.data.remote.CardPayload
import com.catchat.app.data.remote.Message
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.SessionStore
import com.catchat.app.data.remote.UserProfile
import com.catchat.app.data.remote.WsEvent
import com.catchat.app.data.repo.ChatRepository
import com.catchat.app.data.repo.FeedRepository
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.runBlocking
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

private class InMemoryFeedDao : FeedDao {
    private val posts = linkedMapOf<String, FeedPostEntity>()
    private val replies = linkedMapOf<String, FeedReplyEntity>()

    override fun observeFeedPosts(): Flow<List<FeedPostEntity>> = flowOf(posts.values.toList())
    override fun observeFeedPostsFiltered(query: String, tag: String): Flow<List<FeedPostEntity>> =
        observeFeedPosts()
    override fun observePost(postId: String): Flow<FeedPostEntity?> = flowOf(posts[postId])
    override suspend fun getPost(postId: String): FeedPostEntity? = posts[postId]
    override suspend fun getAllPosts(): List<FeedPostEntity> = posts.values.toList()
    override suspend fun upsertPost(post: FeedPostEntity) { posts[post.id] = post }
    override suspend fun upsertPosts(posts: List<FeedPostEntity>) {
        posts.forEach { this.posts[it.id] = it }
    }
    override suspend fun updateLikeCount(postId: String, likeCount: Int) {
        posts[postId]?.let { posts[postId] = it.copy(likeCount = likeCount) }
    }
    override suspend fun updateLikeState(postId: String, likeCount: Int, likedByMe: Boolean) {
        posts[postId]?.let { posts[postId] = it.copy(likeCount = likeCount, likedByMe = likedByMe) }
    }
    override suspend fun updateReplyMeta(postId: String, replyCount: Int, lastReplyAt: Long?) {
        posts[postId]?.let { posts[postId] = it.copy(replyCount = replyCount, lastReplyAt = lastReplyAt) }
    }
    override suspend fun incrementReplyCount(postId: String, at: Long) {
        posts[postId]?.let { posts[postId] = it.copy(replyCount = it.replyCount + 1, lastReplyAt = at) }
    }
    override suspend fun decrementReplyCount(postId: String) {
        posts[postId]?.let { posts[postId] = it.copy(replyCount = (it.replyCount - 1).coerceAtLeast(0)) }
    }
    override suspend fun deletePost(postId: String) { posts.remove(postId) }
    override suspend fun deleteRepliesForPost(postId: String) {
        replies.entries.removeAll { it.value.postId == postId }
    }
    override suspend fun deleteRepliesNotIn(postId: String, keepIds: List<String>) {
        val keep = keepIds.toSet()
        replies.entries.removeAll { it.value.postId == postId && it.key !in keep }
    }
    override fun observeReplies(postId: String): Flow<List<FeedReplyEntity>> =
        flowOf(replies.values.filter { it.postId == postId })
    override suspend fun getReplies(postId: String): List<FeedReplyEntity> =
        replies.values.filter { it.postId == postId }
    override suspend fun getReply(replyId: String): FeedReplyEntity? = replies[replyId]
    override suspend fun upsertReply(reply: FeedReplyEntity) { replies[reply.id] = reply }
    override suspend fun upsertReplies(replies: List<FeedReplyEntity>) {
        replies.forEach { this.replies[it.id] = it }
    }
    override suspend fun deleteReply(replyId: String) { replies.remove(replyId) }
}

class MainReviewSessionFake : SessionStore {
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


class MainReviewChatDao : ChatDao {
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


class MainReviewFixesTest {
    @Test
    fun roomSchemaVersionStaysTwoWithoutWorldOrBoundsColumns() {
        val source = listOf(
            File("src/main/java/com/catchat/app/data/local/CatChatDatabase.kt"),
            File("app/src/main/java/com/catchat/app/data/local/CatChatDatabase.kt")
        ).first { it.isFile }.readText()
        assertTrue(source.contains("version = 2"))
        assertFalse(source.contains("version = 3"))
        assertFalse(source.contains("version = 4"))
        assertFalse(source.contains("MIGRATION_3_4"))
        assertFalse(source.contains("fallbackToDestructiveMigration"))
        val entities = listOf(
            File("src/main/java/com/catchat/app/data/local/Entities.kt"),
            File("app/src/main/java/com/catchat/app/data/local/Entities.kt")
        ).first { it.isFile }.readText()
        assertFalse(entities.contains("syncedMinCreatedAt"))
        assertFalse(entities.contains("syncedMaxCreatedAt"))
    }

    private lateinit var server: MockWebServer
    private lateinit var apiClient: ApiClient
    private lateinit var prefs: MainReviewSessionFake

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        prefs = MainReviewSessionFake().apply {
            serverUrl = server.url("/").toString()
            accessToken = "token-v23"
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

    private fun repository(
        dao: MainReviewChatDao,
        prefsStore: MainReviewSessionFake = prefs
    ): ChatRepository = ChatRepository(
        chatDao = dao,
        apiClient = apiClient,
        prefs = prefsStore,
        realtimeClient = RealtimeClient(prefsStore.serverUrl, prefsStore.accessToken),
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
    )

    private fun messageJson(
        id: String,
        createdAt: Long,
        conversationId: String = "c1",
        text: String = "msg-$id",
        senderType: String = "user",
        senderId: String = "u-2"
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

    private fun conversationJson(
        id: String,
        type: String = "direct",
        title: String = "私聊",
        updatedAt: Long = 5000L
    ): String = """
        {
          "id": "$id",
          "type": "$type",
          "title": "$title",
          "updatedAt": $updatedAt,
          "members": [],
          "settings": {}
        }
    """.trimIndent()

    private fun emptyDeletions(serverNow: Long = 10_000L): String =
        """{"serverNow": $serverNow, "deletions": [], "hasMore": false}"""

    @Test
    fun messageDeletionsApiDtoAndQueryParameters() = runBlocking {
        enqueueJson(
            """
            {
              "serverNow": 1700000002000,
              "deletions": [{
                "messageId": "m1",
                "conversationId": "c1",
                "deletedAt": 1700000001000,
                "deletedByType": "user",
                "deletedById": "u1"
              }],
              "hasMore": true
            }
            """.trimIndent()
        )
        val response = apiClient.getMessageDeletions(
            sinceTs = 1700000000000L,
            sinceId = "m0",
            conversationId = "c1",
            limit = 200
        )
        assertEquals(1700000002000L, response.serverNow)
        assertTrue(response.hasMore)
        val item = response.deletions.single()
        assertEquals("m1", item.messageId)
        assertEquals("c1", item.conversationId)
        assertEquals(1700000001000L, item.deletedAt)
        assertEquals("user", item.deletedByType)
        assertEquals("u1", item.deletedById)
        val path = server.takeRequest().path.orEmpty()
        assertTrue(path.startsWith("/api/messages/deletions?"))
        assertTrue(path.contains("sinceTs=1700000000000"))
        assertTrue(path.contains("sinceId=m0"))
        assertTrue(path.contains("conversationId=c1"))
        assertTrue(path.contains("limit=200"))
    }

    @Test
    fun offlineDeletionSyncMarksDeletedRefreshesPreviewAndAdvancesCursor() = runBlocking {
        val dao = MainReviewChatDao()
        val repo = repository(dao)
        dao.upsertConversation(
            ConversationEntity(
                id = "c-del",
                type = "direct",
                title = "私聊",
                lastMessagePreview = "秘密",
                lastMessageAt = 1000L,
                updatedAt = 1000L
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "local-m1",
                serverId = "m1",
                conversationId = "c-del",
                senderType = "user",
                senderId = "u2",
                senderName = "朋友",
                text = "秘密",
                attachmentJson = "{\"id\":\"u1\"}",
                cardJson = "{\"cardType\":\"poll\"}",
                sendStatus = "SENT",
                createdAt = 1000L
            )
        )
        enqueueJson("""{"conversations":[${conversationJson("c-del", updatedAt = 1500L)}]}""")
        enqueueJson(
            """
            {
              "serverNow": 3000,
              "deletions": [{
                "messageId": "m1",
                "conversationId": "c-del",
                "deletedAt": 2000,
                "deletedByType": "user",
                "deletedById": "u2"
              }],
              "hasMore": false
            }
            """.trimIndent()
        )
        repo.refreshConversations()
        val convRequest = server.takeRequest()
        val deleteRequest = server.takeRequest()
        assertTrue(convRequest.path.orEmpty().startsWith("/api/conversations"))
        assertTrue(deleteRequest.path.orEmpty().startsWith("/api/messages/deletions?"))
        assertTrue(deleteRequest.path.orEmpty().contains("sinceTs=0"))
        val stored = dao.findByServerId("m1")
        assertNotNull(stored)
        assertTrue(stored?.deletedOnServer == true)
        assertNull(stored?.text)
        assertNull(stored?.attachmentJson)
        assertNull(stored?.cardJson)
        assertEquals("[消息已撤回]", dao.getConversation("c-del")?.lastMessagePreview)
        assertEquals(2000L, prefs.deletionCursorTs)
        assertEquals("m1", prefs.deletionCursorId)

        dao.upsertMessage(
            MessageEntity(
                id = "local-m2",
                serverId = "m2",
                conversationId = "c-del",
                senderType = "user",
                senderId = "u2",
                text = "第二条",
                sendStatus = "SENT",
                createdAt = 1100L
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "local-m3",
                serverId = "m3",
                conversationId = "c-del",
                senderType = "user",
                senderId = "u2",
                text = "第三条",
                sendStatus = "SENT",
                createdAt = 1200L
            )
        )
        enqueueJson("""{"conversations":[${conversationJson("c-del", updatedAt = 1600L)}]}""")
        enqueueJson(
            """{"serverNow":4000,"deletions":[{"messageId":"m2","conversationId":"c-del","deletedAt":2100,"deletedByType":"user","deletedById":"u2"}],"hasMore":true}"""
        )
        enqueueJson(
            """{"serverNow":4000,"deletions":[{"messageId":"m3","conversationId":"c-del","deletedAt":2200,"deletedByType":"user","deletedById":"u2"}],"hasMore":false}"""
        )
        repo.refreshConversations()
        server.takeRequest()
        val firstPage = server.takeRequest()
        val secondPage = server.takeRequest()
        assertTrue(firstPage.path.orEmpty().contains("sinceTs=2000"))
        assertTrue(firstPage.path.orEmpty().contains("sinceId=m1"))
        assertTrue(secondPage.path.orEmpty().contains("sinceTs=2100"))
        assertTrue(secondPage.path.orEmpty().contains("sinceId=m2"))
        assertTrue(dao.findByServerId("m2")?.deletedOnServer == true)
        assertTrue(dao.findByServerId("m3")?.deletedOnServer == true)
        assertEquals(2200L, prefs.deletionCursorTs)
        assertEquals("m3", prefs.deletionCursorId)
    }

    @Test
    fun deletionSync404DegradesSilently() = runBlocking {
        val dao = MainReviewChatDao()
        val repo = repository(dao)
        dao.upsertConversation(ConversationEntity(id = "c-404", type = "direct", title = "私聊"))
        dao.upsertMessage(
            MessageEntity(
                id = "m-keep",
                serverId = "m-keep",
                conversationId = "c-404",
                text = "保留原文",
                sendStatus = "SENT",
                createdAt = 1000L
            )
        )
        enqueueJson("""{"conversations":[${conversationJson("c-404")}]}""")
        enqueueJson("""{"error":{"code":"NOT_FOUND","message":"missing"}}""", code = 404)
        val result = repo.refreshConversations()
        assertEquals(1, result.size)
        assertTrue(dao.findByServerId("m-keep")?.deletedOnServer == false)
        assertEquals("保留原文", dao.findByServerId("m-keep")?.text)
    }

    @Test
    fun deletedOnServerIsIrreversibleAgainstLateOldHistoryDto() = runBlocking {
        val dao = MainReviewChatDao()
        val repo = repository(dao)
        val attachment = Attachment(
            id = "u1",
            kind = "image",
            filename = "photo.png",
            mimeType = "image/png",
            sizeBytes = 12,
            url = "/api/uploads/u1"
        )
        val card = CardPayload(cardType = "poll", title = "投票")
        val deletedDto = Message(
            id = "srv-deleted",
            conversationId = "c1",
            senderType = "user",
            sender = ActorRef(id = "u2", type = "user", displayName = "朋友"),
            type = "image",
            text = "被撤回原文",
            attachment = attachment,
            card = card,
            deleted = true,
            createdAt = 1000L
        )
        repo.mergeIncomingMessage(deletedDto, incrementUnreadIfNew = false)
        val afterDelete = dao.findByServerId("srv-deleted")
        assertNotNull(afterDelete)
        assertTrue(afterDelete?.deletedOnServer == true)
        assertNull(afterDelete?.text)
        assertNull(afterDelete?.attachmentJson)
        assertNull(afterDelete?.cardJson)

        val lateStaleDto = deletedDto.copy(
            deleted = false,
            text = "迟到的旧正文",
            attachment = attachment,
            card = card
        )
        repo.mergeIncomingMessage(lateStaleDto, incrementUnreadIfNew = false)
        val afterStale = dao.findByServerId("srv-deleted")
        assertTrue(afterStale?.deletedOnServer == true)
        assertNull(afterStale?.text)
        assertNull(afterStale?.attachmentJson)
        assertNull(afterStale?.cardJson)

        enqueueJson(
            """
            {"messages":[{
              "id":"srv-deleted",
              "conversationId":"c1",
              "senderType":"user",
              "sender":{"id":"u2","type":"user","displayName":"朋友"},
              "type":"text",
              "text":"搜索迟到的旧正文",
              "attachment":${AppJson.encodeToString(Attachment.serializer(), attachment)},
              "deleted":false,
              "createdAt":1000
            }],"hasMore":false}
            """.trimIndent()
        )
        repo.searchMessagesInConversation("c1", "旧", includeRemote = true)
        val afterSearch = dao.findByServerId("srv-deleted")
        assertTrue(afterSearch?.deletedOnServer == true)
        assertNull(afterSearch?.text)
        assertNull(afterSearch?.attachmentJson)
        assertNull(afterSearch?.cardJson)
    }

    @Test
    fun outboxSqlHasGuardsAndColdStartRecoveryPreservesNonce() = runBlocking {
        assertTrue(MARK_FAILED_MESSAGE_SQL.contains("WHERE id = :localId"))
        assertTrue(MARK_FAILED_MESSAGE_SQL.contains("sendStatus = 'SENDING'"))
        assertTrue(MARK_FAILED_MESSAGE_SQL.contains("serverId IS NULL"))
        assertTrue(
            RECOVER_STUCK_SENDING_MESSAGES_SQL.contains(
                "sendStatus = 'SENDING' AND serverId IS NULL"
            )
        )
        assertFalse(RECOVER_STUCK_SENDING_MESSAGES_SQL.contains(":localId"))

        val dao = MainReviewChatDao()
        dao.upsertMessage(
            MessageEntity(
                id = "stuck-sending",
                serverId = null,
                conversationId = "c1",
                senderType = "user",
                senderId = "u1",
                text = "杀进程前发出的消息",
                clientNonce = "nonce-keep-me",
                sendStatus = "SENDING"
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "confirmed-sending-status",
                serverId = "srv-confirmed",
                conversationId = "c1",
                senderType = "user",
                senderId = "u1",
                text = "已确认但状态尚未更新",
                clientNonce = "nonce-confirmed",
                sendStatus = "SENDING"
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "already-failed",
                serverId = null,
                conversationId = "c1",
                senderType = "user",
                senderId = "u1",
                text = "失败消息",
                clientNonce = "nonce-failed",
                sendStatus = "FAILED"
            )
        )
        val loggedIn = MainReviewSessionFake().apply {
            serverUrl = server.url("/").toString()
            accessToken = "token-v23"
        }
        val repo = repository(dao, prefsStore = loggedIn)
        assertNotNull(repo)
        assertEquals(1, dao.recoverStuckSendingCalls)
        val recovered = dao.getMessage("stuck-sending")
        assertEquals("FAILED", recovered?.sendStatus)
        assertEquals("nonce-keep-me", recovered?.clientNonce)
        assertEquals("SENDING", dao.getMessage("confirmed-sending-status")?.sendStatus)
        assertEquals("nonce-confirmed", dao.getMessage("confirmed-sending-status")?.clientNonce)
        assertEquals("FAILED", dao.getMessage("already-failed")?.sendStatus)
    }

    @Test
    fun markFailedNeverOverwritesConfirmedServerAck() = runBlocking {
        val dao = MainReviewChatDao()
        val repo = repository(dao)
        dao.upsertConversation(ConversationEntity(id = "c1", type = "direct", title = "私聊"))
        dao.upsertMessage(
            MessageEntity(
                id = "race-local",
                serverId = null,
                conversationId = "c1",
                senderType = "user",
                senderId = "u1",
                senderName = "我",
                text = "航行中",
                clientNonce = "race-nonce",
                sendStatus = "SENDING",
                createdAt = 1000L
            )
        )
        repo.mergeIncomingMessage(
            Message(
                id = "srv-race",
                conversationId = "c1",
                senderType = "user",
                sender = ActorRef(id = "u1", type = "user", displayName = "我"),
                type = "text",
                text = "航行中",
                clientNonce = "race-nonce",
                createdAt = 1000L
            ),
            incrementUnreadIfNew = false
        )
        val confirmed = dao.findByClientNonce("race-nonce")
        assertEquals("srv-race", confirmed?.serverId)
        assertEquals("SENT", confirmed?.sendStatus)
        dao.markFailed("race-local")
        val afterLateError = dao.getMessage("race-local")
        assertEquals("SENT", afterLateError?.sendStatus)
        assertEquals("srv-race", afterLateError?.serverId)

        dao.upsertMessage(
            MessageEntity(
                id = "truly-failed",
                conversationId = "c1",
                clientNonce = "nonce-fail",
                sendStatus = "SENDING"
            )
        )
        dao.markFailed("truly-failed")
        assertEquals("FAILED", dao.getMessage("truly-failed")?.sendStatus)
        assertEquals("nonce-fail", dao.getMessage("truly-failed")?.clientNonce)
    }

    @Test
    fun refreshConversationsRemovesMissingNormalGroupsKeepsDirectAndPersistsBounds() =
        runBlocking {
            val dao = MainReviewChatDao()
            val repo = repository(dao)
            dao.upsertConversation(
                ConversationEntity(
                    id = "g-gone",
                    type = "group",
                    title = "被解散的群",
                    draftText = "草稿",
                    draftUpdatedAt = 123L
                )
            )
            dao.upsertMessage(
                MessageEntity(
                    id = "gm1",
                    serverId = "gm1",
                    conversationId = "g-gone",
                    text = "群里消息",
                    sendStatus = "SENT",
                    createdAt = 100L
                )
            )
            dao.upsertConversation(
                ConversationEntity(
                    id = "d-keep",
                    type = "direct",
                    title = "私聊保留",
                )
            )
            dao.upsertConversation(
                ConversationEntity(
                    id = "g-active",
                    type = "group",
                    title = "仍在的群",
                )
            )
            enqueueJson(
                """{"conversations":[${conversationJson("g-active", type = "group", title = "仍在的群")}]}"""
            )
            enqueueJson(emptyDeletions())
            val result = repo.refreshConversations()
            assertEquals(1, result.size)
            assertNull(dao.getConversation("g-gone"))
            assertTrue(dao.getMessages("g-gone").isEmpty())
            assertNotNull(dao.getConversation("d-keep"))
            val keep = dao.getConversation("d-keep")
            val active = dao.getConversation("g-active")
            assertNotNull(active)
        }

    @Test
    fun refreshConversationsNetworkFailureNeverDeletesLocalNormalGroups() = runBlocking {
        val dao = MainReviewChatDao()
        val repo = repository(dao)
        dao.upsertConversation(
            ConversationEntity(
                id = "g-local",
                type = "group",
                title = "不能误删的群",
                draftText = "留着",
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "m1",
                serverId = "m1",
                conversationId = "g-local",
                text = "历史",
                sendStatus = "SENT",
                createdAt = 1L
            )
        )
        enqueueJson("""{"error":{"code":"INTERNAL","message":"boom"}}""", code = 500)
        val outcome = runCatching { repo.refreshConversations() }
        assertTrue(outcome.isFailure)
        assertNotNull(dao.getConversation("g-local"))
        assertEquals("留着", dao.getConversation("g-local")?.draftText)
        assertEquals(1, dao.getMessages("g-local").size)
        assertEquals(1, server.requestCount)
    }

    private fun feedRepository(dao: InMemoryFeedDao): FeedRepository =
        FeedRepository(
            feedDao = dao,
            apiClient = apiClient,
            prefs = prefs,
            realtimeClient = RealtimeClient(prefs.serverUrl, prefs.accessToken),
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        )

    private fun seedFeedPost(dao: InMemoryFeedDao, id: String, createdAt: Long) {
        runBlocking {
            dao.upsertPost(
                FeedPostEntity(
                    id = id,
                    authorType = "user",
                    authorId = "u1",
                    authorName = "作者",
                    content = "帖子 $id",
                    createdAt = createdAt
                )
            )
        }
    }

    private fun seedFeedReply(dao: InMemoryFeedDao, postId: String, id: String, createdAt: Long) {
        runBlocking {
            dao.upsertReply(
                FeedReplyEntity(
                    id = id,
                    postId = postId,
                    authorType = "user",
                    authorId = "u1",
                    authorName = "作者",
                    content = "评论 $id",
                    createdAt = createdAt
                )
            )
        }
    }

    @Test
    fun loadPostDetailCleansPostAndRepliesOn404AndZombieRepliesOnCompleteList() =
        runBlocking {
            val dao = InMemoryFeedDao()
            val repo = feedRepository(dao)
            seedFeedPost(dao, "p-404", 1000L)
            seedFeedReply(dao, "p-404", "r1", 1100L)
            seedFeedReply(dao, "p-404", "r2", 1200L)
            enqueueJson("""{"error":{"code":"NOT_FOUND","message":"deleted"}}""", code = 404)
            assertNull(repo.loadPostDetail("p-404"))
            assertNull(dao.getPost("p-404"))
            assertTrue(dao.getReplies("p-404").isEmpty())

            seedFeedPost(dao, "p-detail", 2000L)
            seedFeedReply(dao, "p-detail", "r-keep", 2100L)
            seedFeedReply(dao, "p-detail", "r-zombie", 2200L)
            enqueueJson(
                """
                {
                  "post": {
                    "id": "p-detail",
                    "authorType": "user",
                    "author": {"id": "u1", "type": "user", "displayName": "作者"},
                    "content": "详情帖",
                    "replyCount": 1,
                    "createdAt": 2000
                  },
                  "replies": [{
                    "id": "r-keep",
                    "postId": "p-detail",
                    "authorType": "user",
                    "author": {"id": "u2", "type": "user", "displayName": "朋友"},
                    "content": "保留评论",
                    "createdAt": 2100
                  }]
                }
                """.trimIndent()
            )
            val detail = repo.loadPostDetail("p-detail")
            assertNotNull(detail)
            assertEquals(listOf("r-keep"), dao.getReplies("p-detail").map { it.id })
            assertEquals(1, detail?.replyCount)

            seedFeedPost(dao, "p-empty", 2500L)
            seedFeedReply(dao, "p-empty", "r-old", 2600L)
            enqueueJson(
                """
                {
                  "post": {
                    "id": "p-empty",
                    "authorType": "user",
                    "author": {"id": "u1", "type": "user", "displayName": "作者"},
                    "content": "无评论帖",
                    "replyCount": 0,
                    "createdAt": 2500
                  },
                  "replies": []
                }
                """.trimIndent()
            )
            assertNotNull(repo.loadPostDetail("p-empty"))
            assertTrue(dao.getReplies("p-empty").isEmpty())
        }

    @Test
    fun refreshFeedFirstPageReconcilesOnlyWindowAndNeverFilteredPages() = runBlocking {
        val dao = InMemoryFeedDao()
        val repo = feedRepository(dao)
        seedFeedPost(dao, "p-window-deleted", 3000L)
        seedFeedReply(dao, "p-window-deleted", "rw", 3100L)
        seedFeedPost(dao, "p-older-page", 1000L)
        seedFeedReply(dao, "p-older-page", "ro", 1100L)
        seedFeedPost(dao, "p-keep", 3000L)
        seedFeedPost(dao, "p-new", 4000L)
        enqueueJson(
            """
            {
              "posts": [
                {
                  "id": "p-new",
                  "authorType": "user",
                  "author": {"id": "u1", "type": "user", "displayName": "作者"},
                  "content": "新帖",
                  "createdAt": 4000
                },
                {
                  "id": "p-keep",
                  "authorType": "user",
                  "author": {"id": "u1", "type": "user", "displayName": "作者"},
                  "content": "仍在首页",
                  "createdAt": 3000
                }
              ],
              "hasMore": true
            }
            """.trimIndent()
        )
        assertTrue(repo.refreshFeed(limit = 2))
        assertNull(dao.getPost("p-window-deleted"))
        assertTrue(dao.getReplies("p-window-deleted").isEmpty())
        assertNotNull(dao.getPost("p-older-page"))
        assertNotNull(dao.getPost("p-keep"))
        assertNotNull(dao.getPost("p-new"))

        enqueueJson(
            """
            {
              "posts": [{
                "id": "p-tag-filter",
                "authorType": "user",
                "author": {"id": "u2", "type": "user", "displayName": "朋友"},
                "content": "咖啡",
                "tags": ["咖啡"],
                "createdAt": 5000
              }],
              "hasMore": true
            }
            """.trimIndent()
        )
        repo.refreshFeed(tag = "咖啡")
        assertNotNull(dao.getPost("p-new"))
        assertNotNull(dao.getPost("p-keep"))
        assertNotNull(dao.getPost("p-older-page"))

        enqueueJson(
            """
            {
              "posts": [{
                "id": "p-before",
                "authorType": "user",
                "author": {"id": "u2", "type": "user", "displayName": "朋友"},
                "content": "更早一页",
                "createdAt": 800
              }],
              "hasMore": false
            }
            """.trimIndent()
        )
        repo.refreshFeed(before = 1000L, beforeId = "p-older-page")
        assertNotNull(dao.getPost("p-new"))
        assertNotNull(dao.getPost("p-keep"))

        enqueueJson("""{"posts":[],"hasMore":false}""")
        repo.refreshFeed()
        assertTrue(dao.getAllPosts().isEmpty())
        assertTrue(dao.getReplies("p-older-page").isEmpty())

        seedFeedPost(dao, "p-safe", 9000L)
        enqueueJson("""{"error":{"code":"INTERNAL","message":"boom"}}""", code = 500)
        assertFalse(repo.refreshFeed())
        assertNotNull(dao.getPost("p-safe"))
    }
}
