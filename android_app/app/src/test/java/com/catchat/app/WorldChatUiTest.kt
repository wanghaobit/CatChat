package com.catchat.app

import com.catchat.app.data.local.CONVERSATION_ORDER_BY_SQL
import com.catchat.app.data.local.CatChatDatabase
import com.catchat.app.data.local.ChatDao
import com.catchat.app.data.local.DELETE_ARCHIVED_WORLD_CONVERSATIONS_SQL
import com.catchat.app.data.local.LOCAL_WORLD_CONVERSATION_IDS_SQL
import com.catchat.app.data.local.OBSERVE_CONVERSATIONS_SQL
import com.catchat.app.data.local.ConversationEntity
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.Conversation
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.repo.ConversationClosingState
import com.catchat.app.data.remote.WsEvent
import com.catchat.app.data.repo.ChatRepository
import com.catchat.app.ui.common.isReadOnlyWorldMembersMode
import com.catchat.app.ui.common.isWorldConversationKind
import com.catchat.app.ui.common.localizedApiErrorMessage
import com.catchat.app.ui.common.remainingClosingSeconds
import com.catchat.app.ui.common.shouldExitArchivedWorldConversation
import com.catchat.app.ui.common.shouldShowGroupManageButton
import com.catchat.app.ui.common.worldChatArchiveMessageRes
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.decodeFromString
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

class WorldChatUiTest {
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

    @Test
    fun databaseVersion3MigrationSqlAndConversationOrdering() {
        assertEquals(4, CatChatDatabase.DATABASE_VERSION)
        val sourceCandidatesForVersion = listOf(
            File("src/main/java/com/catchat/app/data/local/CatChatDatabase.kt"),
            File("app/src/main/java/com/catchat/app/data/local/CatChatDatabase.kt")
        )
        val dbSource = sourceCandidatesForVersion.first { it.isFile }.readText()
        assertTrue(dbSource.contains("version = 4"))

        val sql = CatChatDatabase.MIGRATION_2_3_SQL
        assertEquals(sql, com.catchat.app.data.local.MIGRATION_2_3_SQL)
        assertEquals(3, sql.size)
        assertEquals(
            "ALTER TABLE conversations ADD COLUMN kind TEXT NOT NULL DEFAULT 'normal'",
            sql[0]
        )
        assertEquals(
            "ALTER TABLE conversations ADD COLUMN worldPlaceId TEXT",
            sql[1]
        )
        assertEquals(
            "ALTER TABLE conversations ADD COLUMN archivedAt INTEGER",
            sql[2]
        )
        assertTrue(sql.all { it.startsWith("ALTER TABLE conversations ") })
        assertFalse(sql.any { it.contains("DROP ", ignoreCase = true) })
        assertNotNull(CatChatDatabase.MIGRATION_2_3)
        assertEquals(4, CatChatDatabase.MIGRATION_3_4_SQL.size)
        assertEquals(
            CatChatDatabase.MIGRATION_3_4_SQL,
            com.catchat.app.data.local.MIGRATION_3_4_SQL
        )
        assertNotNull(CatChatDatabase.MIGRATION_3_4)
        assertTrue(dbSource.contains("MIGRATION_3_4"))

        val order = CONVERSATION_ORDER_BY_SQL
        assertEquals(
            "CASE WHEN kind = 'world' THEN 0 ELSE 1 END ASC, " +
                "isPinned DESC, " +
                "MAX(COALESCE(lastMessageAt, 0), draftUpdatedAt, updatedAt) DESC",
            order
        )
        assertTrue(
            OBSERVE_CONVERSATIONS_SQL.contains(
                "ORDER BY CASE WHEN kind = 'world' THEN 0 ELSE 1 END"
            )
        )
        assertTrue(
            OBSERVE_CONVERSATIONS_SQL.contains("isPinned DESC")
        )
        assertTrue(LOCAL_WORLD_CONVERSATION_IDS_SQL.contains("kind = 'world'"))
        assertTrue(
            DELETE_ARCHIVED_WORLD_CONVERSATIONS_SQL.contains("archivedAt")
        )

        val sourceCandidates = listOf(
            File("src/main/java/com/catchat/app/data/local/CatChatDatabase.kt"),
            File("app/src/main/java/com/catchat/app/data/local/CatChatDatabase.kt")
        )
        val source = sourceCandidates.first { it.isFile }.readText()
        assertTrue(source.contains("MIGRATION_2_3"))
        assertFalse(source.contains("fallbackToDestructiveMigration"))

        val defaults = ConversationEntity(id = "legacy", type = "group")
        assertEquals("normal", defaults.kind)
        assertNull(defaults.worldPlaceId)
        assertNull(defaults.archivedAt)
    }

    @Test
    fun conversationDtoAndConversationWsEventsDeserialize() {
        val created = AppJson.decodeFromString<WsEvent>(
            """
            {
              "type": "conversation.created",
              "conversation": {
                "id": "conv-world-1",
                "type": "group",
                "kind": "world",
                "title": "📍 301实验室",
                "worldPlaceId": "wp_lab",
                "archivedAt": null,
                "updatedAt": 1000,
                "members": [
                  {
                    "type": "user",
                    "role": "owner",
                    "profile": {"id": "u-1", "displayName": "王同学"}
                  }
                ]
              }
            }
            """.trimIndent()
        )
        assertEquals("conversation.created", created.type)
        val conv = created.conversation
        assertNotNull(conv)
        assertEquals("world", conv?.kind)
        assertEquals("wp_lab", conv?.worldPlaceId)
        assertNull(conv?.archivedAt)
        assertEquals("📍 301实验室", conv?.title)
        assertEquals("u-1", conv?.members?.single()?.profile?.id)

        val updated = AppJson.decodeFromString<WsEvent>(
            """
            {
              "type": "conversation.updated",
              "conversation": {
                "id": "conv-world-1",
                "type": "group",
                "kind": "world",
                "worldPlaceId": "wp_lab",
                "archivedAt": 1234
              }
            }
            """.trimIndent()
        )
        assertEquals("conversation.updated", updated.type)
        assertEquals(1234L, updated.conversation?.archivedAt)

        val archived = AppJson.decodeFromString<WsEvent>(
            """
            {
              "type": "conversation.archived",
              "conversationId": "conv-world-1",
              "reason": "user_left",
              "archivedAt": 1780000000000
            }
            """.trimIndent()
        )
        assertEquals("conversation.archived", archived.type)
        assertEquals("conv-world-1", archived.conversationId)
        assertEquals("user_left", archived.reason)
        assertEquals(1780000000000L, archived.archivedAt)

        val legacy = AppJson.decodeFromString<Conversation>(
            """{"id":"c-normal","type":"group","title":"旧普通群"}"""
        )
        assertEquals("normal", legacy.kind)
        assertNull(legacy.worldPlaceId)
        assertNull(legacy.archivedAt)
    }

    @Test
    fun refreshConversationsRemovesStaleWorldAndMissingNormalGroupKeepsDirect() = runBlocking {
        val dao = InMemoryChatDao()
        dao.upsertConversation(
            ConversationEntity(
                id = "cw-stale",
                type = "group",
                title = "📍 旧实验室",
                kind = "world",
                worldPlaceId = "wp-old"
            )
        )
        dao.upsertConversation(
            ConversationEntity(
                id = "cn-local-only",
                type = "group",
                title = "已被解散普通群",
                kind = "normal"
            )
        )
        dao.upsertConversation(
            ConversationEntity(
                id = "cd-local-only",
                type = "direct",
                title = "私聊保留",
                kind = "normal"
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "m-world",
                conversationId = "cw-stale",
                text = "过期现场消息"
            )
        )
        dao.upsertMessage(
            MessageEntity(
                id = "m-normal",
                conversationId = "cn-local-only",
                text = "普通消息"
            )
        )
        enqueueJson(
            """
            {
              "conversations": [{
                "id": "cw-active",
                "type": "group",
                "kind": "world",
                "title": "📍 301实验室",
                "worldPlaceId": "wp_lab",
                "archivedAt": null,
                "updatedAt": 2000,
                "members": [],
                "settings": {}
              }]
            }
            """.trimIndent()
        )
        enqueueJson(
            """{"serverNow": 2500, "deletions": [], "hasMore": false}"""
        )
        val repo = repository(dao)
        val result = repo.refreshConversations()
        assertEquals(1, result.size)
        assertNull(dao.getConversation("cw-stale"))
        assertTrue(dao.getMessages("cw-stale").isEmpty())
        assertNull(dao.getConversation("cn-local-only"))
        assertTrue(dao.getMessages("cn-local-only").isEmpty())
        assertNotNull(dao.getConversation("cd-local-only"))
        val active = dao.getConversation("cw-active")
        assertNotNull(active)
        assertEquals("world", active?.kind)
        assertEquals("wp_lab", active?.worldPlaceId)
        assertNull(active?.archivedAt)
    }

    @Test
    fun conversationCreatedUpdatedAndArchivedEventsSyncRoomAndArchiveFlow() = runBlocking {
        val dao = InMemoryChatDao()
        dao.upsertConversation(
            ConversationEntity(
                id = "cn-keep",
                type = "group",
                title = "普通群",
                kind = "normal"
            )
        )
        val repo = repository(dao)
        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.created",
                conversation = Conversation(
                    id = "cw-1",
                    type = "group",
                    kind = "world",
                    title = "📍 图书馆",
                    worldPlaceId = "wp_lib"
                )
            )
        )
        val stored = dao.getConversation("cw-1")
        assertNotNull(stored)
        assertEquals("world", stored?.kind)
        assertEquals("wp_lib", stored?.worldPlaceId)
        assertNull(stored?.archivedAt)

        // conversation.archived removes the local world row and broadcasts.
        dao.upsertMessage(
            MessageEntity(id = "m-arch", conversationId = "cw-1", text = "hi")
        )
        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.archived",
                conversationId = "cw-1",
                reason = "user_left",
                archivedAt = 5555L
            )
        )
        assertNull(dao.getConversation("cw-1"))
        assertTrue(dao.getMessages("cw-1").isEmpty())
        assertNotNull(dao.getConversation("cn-keep"))
        val archiveEvent = repo.archivedConversations.first()
        assertEquals("cw-1", archiveEvent.conversationId)
        assertEquals("user_left", archiveEvent.reason)
        assertEquals(5555L, archiveEvent.archivedAt)

        // conversation.updated with archivedAt also removes and broadcasts.
        dao.upsertConversation(
            ConversationEntity(
                id = "cw-2",
                type = "group",
                kind = "world",
                title = "📍 操场"
            )
        )
        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.updated",
                conversation = Conversation(
                    id = "cw-2",
                    type = "group",
                    kind = "world",
                    archivedAt = 6666L
                )
            )
        )
        assertNull(dao.getConversation("cw-2"))
        val secondEvent = repo.archivedConversations.first()
        assertEquals("cw-2", secondEvent.conversationId)
        assertEquals(6666L, secondEvent.archivedAt)
        assertNotNull(dao.getConversation("cn-keep"))

        // conversation.updated without payload triggers best-effort refresh.
        dao.upsertConversation(
            ConversationEntity(
                id = "cw-refresh-stale",
                type = "group",
                kind = "world",
                title = "📍 过期现场"
            )
        )
        enqueueJson(
            """
            {
              "conversations": [{
                "id": "cn-keep",
                "type": "group",
                "title": "普通群",
                "kind": "normal"
              }]
            }
            """.trimIndent()
        )
        enqueueJson(
            """{"serverNow": 7000, "deletions": [], "hasMore": false}"""
        )
        repo.handleRealtimeEvent(WsEvent(type = "conversation.updated"))
        assertNull(dao.getConversation("cw-refresh-stale"))
        assertNotNull(dao.getConversation("cn-keep"))
        assertTrue(
            server.takeRequest().path.orEmpty().startsWith("/api/conversations")
        )
    }

    @Test
    fun sendMessageWorldChatArchivedCleansLocalAndEmitsArchive() = runBlocking {
        val dao = InMemoryChatDao()
        dao.upsertConversation(
            ConversationEntity(
                id = "cw-send",
                type = "group",
                kind = "world",
                title = "📍 301实验室"
            )
        )
        dao.upsertConversation(
            ConversationEntity(
                id = "cn-send",
                type = "group",
                kind = "normal",
                title = "普通群"
            )
        )
        enqueueJson(
            """{"error":{"code":"WORLD_CHAT_ARCHIVED","message":"现场临时群已归档"}}""",
            code = 400
        )
        val repo = repository(dao)
        repo.sendTextMessage("cw-send", "还能发吗")
        withTimeout(3_000) {
            while (dao.getConversation("cw-send") != null) {
                delay(10)
            }
        }
        assertNull(dao.getConversation("cw-send"))
        assertTrue(dao.getMessages("cw-send").isEmpty())
        assertNotNull(dao.getConversation("cn-send"))
        val event = repo.archivedConversations.first()
        assertEquals("cw-send", event.conversationId)
        assertNotNull(event.archivedAt)
        val request = server.takeRequest()
        assertEquals(
            "/api/conversations/cw-send/messages",
            request.path
        )
    }

    @Test
    fun worldChatHelpersArchiveMessagesAndReadOnlyMembership() {
        assertTrue(isWorldConversationKind("world"))
        assertTrue(isWorldConversationKind(" WORLD "))
        assertFalse(isWorldConversationKind("normal"))
        assertFalse(isWorldConversationKind(null))

        assertFalse(shouldShowGroupManageButton("group", "world"))
        assertTrue(shouldShowGroupManageButton("group", "normal"))
        assertFalse(shouldShowGroupManageButton("direct", "normal"))
        assertTrue(isReadOnlyWorldMembersMode("world"))
        assertFalse(isReadOnlyWorldMembersMode("normal"))

        assertEquals(
            R.string.world_chat_archived_user_left,
            worldChatArchiveMessageRes("user_left")
        )
        assertEquals(
            R.string.world_chat_archived_ended,
            worldChatArchiveMessageRes("ended")
        )
        assertEquals(
            R.string.world_chat_archived_empty,
            worldChatArchiveMessageRes("empty")
        )
        assertEquals(
            R.string.world_chat_archived_disabled,
            worldChatArchiveMessageRes("disabled")
        )
        assertEquals(
            R.string.world_chat_archived_unknown,
            worldChatArchiveMessageRes(null)
        )
        assertEquals(
            R.string.world_chat_archived_unknown,
            worldChatArchiveMessageRes("something_else")
        )
        assertTrue(
            shouldExitArchivedWorldConversation(
                currentConversationId = "cw-1",
                archivedConversationId = "cw-1",
                conversationKind = "world"
            )
        )
        assertFalse(
            shouldExitArchivedWorldConversation(
                currentConversationId = "cw-1",
                archivedConversationId = "cw-1",
                conversationKind = "normal"
            )
        )
        assertFalse(
            shouldExitArchivedWorldConversation(
                currentConversationId = "cw-1",
                archivedConversationId = "cw-2",
                conversationKind = "world"
            )
        )
        assertTrue(
            localizedApiErrorMessage(
                "zh-CN",
                ApiException(400, "WORLD_CHAT_ARCHIVED", "archived")
            ).isNotBlank()
        )
        assertTrue(
            localizedApiErrorMessage(
                "en",
                ApiException(400, "WORLD_CHAT_MANAGED_BY_ENGINE", "managed")
            ).isNotBlank()
        )
    }


    @Test
    fun closingConversationDtoAndWsEventDeserialize() {
        val conversation = AppJson.decodeFromString<Conversation>(
            """
            {
              "id": "cw-closing",
              "type": "group",
              "kind": "world",
              "title": "📍 301实验室",
              "archivedAt": null,
              "closingAt": 1780000015000,
              "closingReason": "user_left"
            }
            """.trimIndent()
        )
        assertEquals(1780000015000L, conversation.closingAt)
        assertEquals("user_left", conversation.closingReason)
        assertNull(conversation.archivedAt)

        val event = AppJson.decodeFromString<WsEvent>(
            """
            {
              "type": "conversation.closing",
              "conversationId": "cw-closing",
              "reason": "user_left",
              "closeAt": 1780000015000,
              "graceSeconds": 15
            }
            """.trimIndent()
        )
        assertEquals("conversation.closing", event.type)
        assertEquals("cw-closing", event.conversationId)
        assertEquals("user_left", event.reason)
        assertEquals(1780000015000L, event.closeAt)
        assertEquals(15, event.graceSeconds)

        val legacy = AppJson.decodeFromString<Conversation>(
            """{"id":"legacy-world","type":"group","kind":"world"}"""
        )
        assertNull(legacy.closingAt)
        assertNull(legacy.closingReason)
    }

    @Test
    fun remainingClosingSecondsBoundaryAndClamping() {
        val state = ConversationClosingState(
            conversationId = "cw-1",
            reason = "user_left",
            closeAtMs = 2_000_000L,
            graceSeconds = 15,
            deadlineElapsedMs = 15_000L
        )
        assertEquals(15, remainingClosingSeconds(state, 0L))
        assertEquals(15, remainingClosingSeconds(state, 1L))
        assertEquals(14, remainingClosingSeconds(state, 1_001L))
        assertEquals(2, remainingClosingSeconds(state, 13_001L))
        assertEquals(1, remainingClosingSeconds(state, 14_000L))
        assertEquals(1, remainingClosingSeconds(state, 14_999L))
        assertEquals(0, remainingClosingSeconds(state, 15_000L))
        assertEquals(0, remainingClosingSeconds(state, 30_000L))
        assertEquals(0, remainingClosingSeconds(null, 0L))

        val overClamped = state.copy(deadlineElapsedMs = 120_000L)
        assertEquals(60, remainingClosingSeconds(overClamped, 0L))
        assertEquals(60, remainingClosingSeconds(overClamped, -10_000L))
    }

    @Test
    fun repositoryClosingCountdownLifecycle() = runBlocking {
        val dao = InMemoryChatDao()
        dao.upsertConversation(
            ConversationEntity(
                id = "cw-countdown",
                type = "group",
                title = "📍 301实验室",
                kind = "world",
                worldPlaceId = "wp_lab"
            )
        )
        val repo = repository(dao)
        val closeAt = System.currentTimeMillis() + 15_000L

        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.closing",
                conversationId = "cw-countdown",
                reason = "user_left",
                closeAt = closeAt,
                graceSeconds = 15
            )
        )
        val closing = repo.closingConversations.value["cw-countdown"]
        assertNotNull(closing)
        assertEquals("cw-countdown", closing?.conversationId)
        assertEquals("user_left", closing?.reason)
        assertEquals(closeAt, closing?.closeAtMs)
        assertEquals(15, closing?.graceSeconds)
        assertTrue((closing?.deadlineElapsedMs ?: 0L) > 0L)
        val baselineDeadline = closing?.deadlineElapsedMs ?: 0L
        assertEquals(
            1,
            remainingClosingSeconds(
                closing,
                baselineDeadline - 500L
            )
        )

        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.updated",
                conversation = Conversation(
                    id = "cw-countdown",
                    type = "group",
                    kind = "world",
                    title = "📍 301实验室",
                    worldPlaceId = "wp_lab",
                    closingAt = closeAt,
                    closingReason = "user_left"
                )
            )
        )
        assertEquals(
            baselineDeadline,
            repo.closingConversations.value["cw-countdown"]
                ?.deadlineElapsedMs
        )

        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.updated",
                conversation = Conversation(
                    id = "cw-countdown",
                    type = "group",
                    kind = "world",
                    title = "📍 301实验室",
                    worldPlaceId = "wp_lab",
                    closingAt = null,
                    closingReason = null
                )
            )
        )
        assertNull(repo.closingConversations.value["cw-countdown"])
        assertNotNull(dao.getConversation("cw-countdown"))

        val dtoCloseAt = System.currentTimeMillis() + 12_000L
        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.updated",
                conversation = Conversation(
                    id = "cw-countdown",
                    type = "group",
                    kind = "world",
                    title = "📍 301实验室",
                    worldPlaceId = "wp_lab",
                    closingAt = dtoCloseAt,
                    closingReason = "ended"
                )
            )
        )
        val restored = repo.closingConversations.value["cw-countdown"]
        assertNotNull(restored)
        assertEquals(dtoCloseAt, restored?.closeAtMs)
        assertEquals("ended", restored?.reason)
        assertTrue((restored?.graceSeconds ?: 0) in 1..60)

        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.closing",
                conversationId = "cw-countdown",
                reason = "ended",
                closeAt = dtoCloseAt,
                graceSeconds = 15
            )
        )
        assertNotNull(repo.closingConversations.value["cw-countdown"])
        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.archived",
                conversationId = "cw-countdown",
                reason = "ended",
                archivedAt = dtoCloseAt
            )
        )
        assertNull(repo.closingConversations.value["cw-countdown"])
        assertNull(dao.getConversation("cw-countdown"))
        val archived = repo.archivedConversations.first()
        assertEquals("cw-countdown", archived.conversationId)
        assertEquals("ended", archived.reason)
        assertEquals(dtoCloseAt, archived.archivedAt)

        val derivedCloseAt = System.currentTimeMillis() + 9_000L
        repo.handleRealtimeEvent(
            WsEvent(
                type = "conversation.closing",
                conversationId = "cw-derived",
                reason = "empty",
                closeAt = derivedCloseAt,
                graceSeconds = null
            )
        )
        val derived = repo.closingConversations.value["cw-derived"]
        assertNotNull(derived)
        assertTrue((derived?.graceSeconds ?: 0) in 1..60)
        assertTrue((derived?.graceSeconds ?: 0) >= 8)
        repo.clearInMemoryState()
        assertTrue(repo.closingConversations.value.isEmpty())
    }

    @Test
    fun closingCountdownUiSourceContracts() {
        val roomSource = sequenceOf(
            File("src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt"),
            File("app/src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt")
        ).first { it.isFile }.readText()
        assertTrue(roomSource.contains("closingConversations"))
        assertTrue(roomSource.contains("LaunchedEffect(closingState)"))
        assertTrue(roomSource.contains("remainingClosingSeconds"))
        assertTrue(roomSource.contains("refreshConversations()"))
        assertTrue(roomSource.contains("world_chat_closing_countdown"))
        assertTrue(roomSource.contains("world_chat_closing_finishing"))
        assertTrue(roomSource.contains("world_chat_leave_now"))
        assertTrue(roomSource.contains("showWorldMembersDialog = false"))
        assertTrue(roomSource.contains("onBack()"))

        val chatsSource = sequenceOf(
            File("src/main/java/com/catchat/app/ui/chats/ChatsScreen.kt"),
            File("app/src/main/java/com/catchat/app/ui/chats/ChatsScreen.kt")
        ).first { it.isFile }.readText()
        assertTrue(chatsSource.contains("closingConversations"))
        assertTrue(chatsSource.contains("world_chat_closing_badge"))

        for (path in listOf(
            "src/main/res/values/strings.xml",
            "src/main/res/values-zh-rTW/strings.xml",
            "src/main/res/values-en/strings.xml"
        )) {
            val file = sequenceOf(
                File(path),
                File("app/$path")
            ).first { it.isFile }
            val text = file.readText()
            assertTrue(text.contains("world_chat_closing_countdown"))
            assertTrue(text.contains("%1\$d"))
            assertTrue(text.contains("world_chat_closing_finishing"))
            assertTrue(text.contains("world_chat_leave_now"))
            assertTrue(text.contains("world_chat_closing_badge"))
        }
    }
}
