package com.catchat.app

import com.catchat.app.data.local.FeedReplyEntity
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.remote.AdminUpdateBotRequest
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.BotProfile
import com.catchat.app.data.remote.BotUpdated
import com.catchat.app.data.remote.HeartbeatConfigView
import com.catchat.app.data.remote.RuntimeBotConfigView
import com.catchat.app.data.remote.RuntimeConfigView
import com.catchat.app.data.remote.SlashCommandReceipt
import com.catchat.app.data.remote.SocialDriveView
import com.catchat.app.data.remote.TestLlmRequest
import com.catchat.app.data.remote.UpdateBotRuntimeRequest
import com.catchat.app.data.remote.WsEvent
import com.catchat.app.data.repo.ChatRepository
import com.catchat.app.data.repo.OutboxState
import com.catchat.app.data.repo.shouldUpdateDirectTitleOnProfileEvent
import com.catchat.app.ui.admin.matchServerAndRuntimeBot
import com.catchat.app.ui.common.computeImageThumbnailDp
import com.catchat.app.ui.common.formatDateGroupLabel
import com.catchat.app.ui.common.groupMessagesByDate
import com.catchat.app.ui.common.orderThreadedReplies
import java.time.ZoneId
import java.time.ZonedDateTime
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class V21UiAndProtocolTest {
    private lateinit var server: MockWebServer
    private lateinit var client: ApiClient

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        client = ApiClient(server.url("/").toString(), "token-v21")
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

    private fun reply(
        id: String,
        createdAt: Long,
        parentId: String? = null
    ) = FeedReplyEntity(
        id = id,
        postId = "post-1",
        authorType = "user",
        authorId = "u-$id",
        authorName = "作者$id",
        parentReplyId = parentId,
        content = id,
        createdAt = createdAt
    )

    @Test
    fun ordersThreadedRepliesByRootAndChronology() {
        val replies = listOf(
            reply("root2", 200L),
            reply("deep-1", 160L, parentId = "child-1a"),
            reply("child-1a", 150L, parentId = "root1"),
            reply("root1", 100L),
            reply("child-2", 210L, parentId = "root2"),
            reply("child-1b", 120L, parentId = "root1")
        )
        val ordered = orderThreadedReplies(replies)
        assertEquals(
            listOf("root1", "child-1b", "child-1a", "deep-1", "root2", "child-2"),
            ordered.map { it.id }
        )
    }

    @Test
    fun handlesOrphanRepliesAndCyclesSafely() {
        val orphan = listOf(
            reply("orphan", 50L, parentId = "deleted-parent"),
            reply("orphan-child", 60L, parentId = "orphan"),
            reply("normal", 10L)
        )
        val ordered = orderThreadedReplies(orphan)
        assertEquals(
            listOf("normal", "orphan", "orphan-child"),
            ordered.map { it.id }
        )

        val cyclic = listOf(
            reply("a", 100L, parentId = "b"),
            reply("b", 110L, parentId = "a"),
            reply("c", 120L, parentId = "a")
        )
        val cycleOrdered = orderThreadedReplies(cyclic)
        assertEquals(3, cycleOrdered.size)
        assertEquals(setOf("a", "b", "c"), cycleOrdered.map { it.id }.toSet())
        assertEquals("a", cycleOrdered.first().id)
        assertEquals(
            emptyList<FeedReplyEntity>(),
            orderThreadedReplies(emptyList())
        )
    }

    @Test
    fun computesAdaptiveImageThumbnailDimensions() {
        assertEquals(180f to 180f, computeImageThumbnailDp(null, null))
        assertEquals(180f to 180f, computeImageThumbnailDp(0, 100))
        assertEquals(180f to 180f, computeImageThumbnailDp(100, -1))

        val square = computeImageThumbnailDp(300, 300)
        assertEquals(180f, square.first)
        assertEquals(180f, square.second)

        val landscape = computeImageThumbnailDp(800, 450)
        assertTrue(landscape.first > landscape.second)
        assertTrue(landscape.first in 120f..220f)
        assertTrue(landscape.second in 100f..260f)
        assertTrue(landscape.first / landscape.second <= 1.8f + 0.01f)

        val portrait = computeImageThumbnailDp(450, 800)
        assertTrue(portrait.second > portrait.first)
        assertTrue(portrait.first in 120f..220f)
        assertTrue(portrait.second in 100f..260f)
        assertTrue(portrait.first / portrait.second >= 0.55f - 0.01f)

        val extremeLandscape = computeImageThumbnailDp(4000, 500)
        assertTrue(extremeLandscape.first in 120f..220f)
        assertTrue(extremeLandscape.second in 100f..260f)
        assertTrue(extremeLandscape.first / extremeLandscape.second <= 1.81f)

        val extremePortrait = computeImageThumbnailDp(500, 4000)
        assertTrue(extremePortrait.first in 120f..220f)
        assertTrue(extremePortrait.second in 100f..260f)
        assertTrue(extremePortrait.first / extremePortrait.second >= 0.54f)
    }

    @Test
    fun groupsMessagesByDateAndFormatsLabels() {
        val base = ZonedDateTime.of(
            2026, 3, 15, 12, 0, 0, 0, ZoneId.systemDefault()
        )
        val today = base.toInstant().toEpochMilli()
        val yesterday = base.minusDays(1).toInstant().toEpochMilli()
        val earlier = ZonedDateTime.of(
            2025, 12, 1, 8, 0, 0, 0, ZoneId.systemDefault()
        ).toInstant().toEpochMilli()
        assertEquals("今天", formatDateGroupLabel(today, today))
        assertEquals("昨天", formatDateGroupLabel(yesterday, today))
        assertEquals("2025年12月", formatDateGroupLabel(earlier, today))
        assertEquals("未知时间", formatDateGroupLabel(0L, today))

        val messages = listOf(
            MessageEntity(id = "m1", conversationId = "c1", createdAt = today),
            MessageEntity(id = "m2", conversationId = "c1", createdAt = yesterday),
            MessageEntity(id = "m3", conversationId = "c1", createdAt = earlier)
        )
        val grouped = groupMessagesByDate(messages, today)
        assertEquals(listOf("今天", "昨天", "2025年12月"), grouped.map { it.first })
        assertEquals(listOf("m1"), grouped[0].second.map { it.id })
        assertEquals(listOf("m2"), grouped[1].second.map { it.id })
        assertEquals(listOf("m3"), grouped[2].second.map { it.id })
    }

    @Test
    fun serializesNewSlashAndWsDtos() {
        val receiptJson = """
            {
              "ok": true,
              "ephemeral": true,
              "botId": "bot-1",
              "botAccountId": "xiaohe",
              "botDisplayName": "小禾",
              "command": "/reset",
              "title": "确认重置",
              "message": "请在 60 秒内确认",
              "requiresConfirmation": true,
              "confirmCommand": "/reset confirm 7K9M2A",
              "confirmToken": "7K9M2A",
              "expiresInSeconds": 60,
              "data": { "epochId": 3 }
            }
        """.trimIndent()
        val receipt = AppJson.decodeFromString<SlashCommandReceipt>(receiptJson)
        assertEquals("bot-1", receipt.botId)
        assertEquals("xiaohe", receipt.botAccountId)
        assertTrue(receipt.ephemeral)
        assertTrue(receipt.requiresConfirmation)
        assertEquals("/reset confirm 7K9M2A", receipt.confirmCommand)
        assertEquals("7K9M2A", receipt.confirmToken)
        assertEquals(60, receipt.expiresInSeconds)
        assertEquals(
            3,
            receipt.data?.jsonObject?.get("epochId")?.jsonPrimitive?.content
                ?.toInt()
        )
        val encoded = AppJson.encodeToString(receipt)
        assertTrue(encoded.contains("\"confirmCommand\":\"/reset confirm 7K9M2A\""))

        val botEvent = AppJson.decodeFromString<WsEvent>(
            """{"type":"bot.updated","bot":{"id":"bot-1","accountId":"xiaohe","displayName":"小禾新名","bio":"新签名","enabled":true,"online":true,"profileSource":"admin"}}"""
        )
        assertEquals("bot.updated", botEvent.type)
        assertEquals("小禾新名", botEvent.bot?.displayName)
        assertEquals("admin", botEvent.bot?.profileSource)
        assertEquals(
            "admin",
            AppJson.decodeFromString<BotUpdated>(
                """{"bot":{"id":"bot-1","displayName":"小禾新名","profileSource":"admin"}}"""
            ).bot.profileSource
        )

        val userEvent = AppJson.decodeFromString<WsEvent>(
            """{"type":"user.updated","user":{"id":"u-1","username":"wangh","displayName":"王同学","bio":"新签名","role":"user","timezone":"Asia/Tokyo"}}"""
        )
        assertEquals("user.updated", userEvent.type)
        assertEquals("Asia/Tokyo", userEvent.user?.timezone)
        assertEquals("王同学", userEvent.user?.displayName)

        val encodedBot = AppJson.encodeToString(
            BotProfile(
                id = "bot-1",
                accountId = "xiaohe",
                displayName = "小禾",
                profileSource = "admin"
            )
        )
        assertTrue(encodedBot.contains("\"profileSource\":\"admin\""))
    }

    @Test
    fun decodesRuntimeConfigViewAndUpdatePayloads() {
        val runtimeJson = """
            {
              "timezone": "Asia/Shanghai",
              "providers": {
                "deepseek": {
                  "baseUrl": "https://api.deepseek.com/v1",
                  "defaultModel": "deepseek-chat",
                  "apiKeyConfigured": true,
                  "apiKeyMasked": "sk-****abcd"
                }
              },
              "defaultLlm": {
                "provider": "deepseek",
                "baseUrl": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "triageModel": "deepseek-chat",
                "contextWindowTokens": 32000,
                "apiKeyConfigured": true,
                "apiKeyMasked": "sk-****abcd"
              },
              "bots": [
                {
                  "id": "bot-1",
                  "accountId": "xiaohe",
                  "displayName": "小禾",
                  "enableShell": true,
                  "useCustomLlm": true,
                  "resolvedLlm": {
                    "provider": "local",
                    "baseUrl": "http://127.0.0.1:11434/v1",
                    "model": "qwen",
                    "triageModel": "qwen-triage",
                    "apiKeyMasked": "lo****key"
                  },
                  "llmOverride": {
                    "provider": "local",
                    "baseUrl": "http://127.0.0.1:11434/v1",
                    "model": "qwen",
                    "triageModel": "qwen-triage",
                    "apiKeyConfigured": true,
                    "apiKeyMasked": "lo****key"
                  },
                  "social": {
                    "groupReplyThreshold": 55,
                    "feedReplyThreshold": 60,
                    "turnContinuationDrive": 25,
                    "proactiveFeedPostDrive": 30,
                    "proactiveDmDrive": 15
                  },
                  "heartbeat": {
                    "enabled": true,
                    "minIntervalMinutes": 60,
                    "maxIntervalMinutes": 240,
                    "quietHoursStart": "23:30",
                    "quietHoursEnd": "08:00",
                    "maxDailyProactivePosts": 3,
                    "maxDailyProactiveDms": 1
                  }
                }
              ]
            }
        """.trimIndent()
        val config = AppJson.decodeFromString<RuntimeConfigView>(runtimeJson)
        assertEquals("Asia/Shanghai", config.timezone)
        assertEquals(
            "sk-****abcd",
            config.providers["deepseek"]?.apiKeyMasked
        )
        assertEquals("deepseek-chat", config.defaultLlm.model)
        assertEquals(32000, config.defaultLlm.contextWindowTokens)
        val bot = config.bots.single()
        assertTrue(bot.enableShell)
        assertTrue(bot.useCustomLlm)
        assertEquals("qwen", bot.resolvedLlm.model)
        assertEquals(30, bot.social.proactiveFeedPostDrive)
        assertTrue(bot.heartbeat.enabled)
        assertEquals("23:30", bot.heartbeat.quietHoursStart)

        val social = SocialDriveView(
            groupReplyThreshold = 50,
            feedReplyThreshold = 55,
            turnContinuationDrive = 20,
            proactiveFeedPostDrive = 40,
            proactiveDmDrive = 10
        )
        val request = UpdateBotRuntimeRequest(
            useCustomLlm = true,
            enableShell = false,
            social = social,
            heartbeat = HeartbeatConfigView(enabled = true)
        )
        val requestJson = AppJson.encodeToString(request)
        assertTrue(requestJson.contains("\"enableShell\":false"))
        assertTrue(requestJson.contains("\"proactiveFeedPostDrive\":40"))
        assertTrue(requestJson.contains("\"heartbeat\""))
    }

    @Test
    fun runtimeBotConfigEnableWebDefaultsAndEncoding() {
        val defaultBot = AppJson.decodeFromString<RuntimeBotConfigView>(
            """{"id":"bot-1","accountId":"xiaohe","displayName":"小禾"}"""
        )
        assertTrue(defaultBot.enableWeb)
        val disabledBot = AppJson.decodeFromString<RuntimeBotConfigView>(
            """{"id":"bot-1","accountId":"xiaohe","displayName":"小禾","enableWeb":false}"""
        )
        assertFalse(disabledBot.enableWeb)
        val enabledRequest = AppJson.encodeToString(
            UpdateBotRuntimeRequest(enableWeb = true)
        )
        assertTrue(enabledRequest.contains("\"enableWeb\":true"))
        val disabledRequest = AppJson.encodeToString(
            UpdateBotRuntimeRequest(enableWeb = false)
        )
        assertTrue(disabledRequest.contains("\"enableWeb\":false"))
    }

    @Test
    fun adminUpdateBotWithoutBioNeverEncodesBioField() {
        val encoded = AppJson.encodeToString(
            AdminUpdateBotRequest(displayName = "小颖")
        )
        assertTrue(encoded.contains("\"displayName\":\"小颖\""))
        assertFalse(encoded.contains("\"bio\""))
    }

    @Test
    fun apiClientSupportsAdminBotSlashAndTypedMessages() = runBlocking {
        enqueueJson(
            """{"bot":{"id":"bot-1","accountId":"xiaohe","displayName":"新名字","bio":"新签名","enabled":true,"online":true,"avatarUrl":"/api/avatars/a1","profileSource":"admin"}}"""
        )
        val updated = client.adminUpdateBot(
            "bot-1",
            AdminUpdateBotRequest(
                displayName = "新名字",
                bio = "新签名",
                avatarUploadId = "a1"
            )
        )
        assertEquals("新名字", updated.displayName)
        assertEquals("admin", updated.profileSource)
        val patchReq = server.takeRequest()
        assertEquals("PATCH", patchReq.method)
        assertEquals("/api/admin/bots/bot-1", patchReq.path)
        assertEquals("Bearer token-v21", patchReq.getHeader("Authorization"))
        val patchBody = AppJson.decodeFromString<Map<String, String>>(
            patchReq.body.readUtf8()
        )
        assertEquals("新名字", patchBody["displayName"])
        assertEquals("新签名", patchBody["bio"])
        assertEquals("a1", patchBody["avatarUploadId"])

        enqueueJson(
            """{"ok":true,"ephemeral":true,"botId":"bot-1","botAccountId":"xiaohe","botDisplayName":"小禾","command":"/status","title":"Bot 运行状态","message":"epoch=2","requiresConfirmation":false,"data":{"epochId":2}}"""
        )
        val receipt = client.executeSlashCommand(
            convId = "c1",
            command = "/status",
            targetBotId = "bot-1"
        )
        assertEquals("/status", receipt.command)
        assertEquals("epoch=2", receipt.message)
        assertFalse(receipt.requiresConfirmation)
        assertEquals(2, receipt.data?.jsonObject?.get("epochId")?.jsonPrimitive?.content?.toInt())
        val slashReq = server.takeRequest()
        assertEquals("POST", slashReq.method)
        assertEquals("/api/conversations/c1/command", slashReq.path)
        val slashBody = AppJson.decodeFromString<Map<String, String>>(
            slashReq.body.readUtf8()
        )
        assertEquals("/status", slashBody["command"])
        assertEquals("bot-1", slashBody["targetBotId"])

        enqueueJson(
            """{"messages":[{"id":"img-1","conversationId":"c1","senderType":"bot","sender":{"id":"bot-1","type":"bot","displayName":"小禾"},"type":"image","text":null,"attachment":{"id":"up-1","kind":"image","filename":"a.jpg","mimeType":"image/jpeg","sizeBytes":10,"width":100,"height":200,"url":"/api/media/up-1"},"createdAt":1234}],"hasMore":true}"""
        )
        val images = client.getMessages(
            conversationId = "c1",
            before = 2000L,
            beforeId = "m-older",
            limit = 50,
            type = "image"
        )
        assertEquals(1, images.messages.size)
        assertEquals("image", images.messages[0].type)
        assertTrue(images.hasMore)
        val listReq = server.takeRequest()
        assertEquals("GET", listReq.method)
        assertTrue(listReq.path!!.startsWith("/api/conversations/c1/messages?"))
        assertTrue(listReq.path!!.contains("type=image"))
        assertTrue(listReq.path!!.contains("before=2000"))
        assertTrue(listReq.path!!.contains("beforeId=m-older"))
        assertTrue(listReq.path!!.contains("limit=50"))
    }

    @Test
    fun apiClientSupportsRuntimeConfigUpdatesAndLlmTest() = runBlocking {
        val configJson = """{"timezone":"UTC","providers":{},"defaultLlm":{"provider":"mock","model":"m1"},"bots":[]}"""
        enqueueJson(configJson)
        val config = client.getRuntimeConfig()
        assertEquals("UTC", config.timezone)
        assertEquals("m1", config.defaultLlm.model)
        val getReq = server.takeRequest()
        assertEquals("GET", getReq.method)
        assertEquals("/api/admin/runtime/config", getReq.path)

        enqueueJson(configJson)
        val globalUpdated = client.updateRuntimeGlobal(
            mapOf(
                "timezone" to "Asia/Tokyo",
                "providers" to mapOf(
                    "deepseek" to mapOf(
                        "baseUrl" to "https://api.deepseek.com/v1",
                        "defaultModel" to "deepseek-chat"
                    )
                )
            )
        )
        assertEquals("UTC", globalUpdated.timezone)
        val globalReq = server.takeRequest()
        assertEquals("PUT", globalReq.method)
        assertEquals("/api/admin/runtime/global", globalReq.path)
        val globalRaw = globalReq.body.readUtf8()
        assertTrue(globalRaw.contains("\"timezone\":\"Asia/Tokyo\""))
        assertTrue(globalRaw.contains("\"deepseek\""))
        assertTrue(globalRaw.contains("\"baseUrl\":\"https://api.deepseek.com/v1\""))

        enqueueJson(configJson)
        client.updateRuntimeBot(
            "xiaohe",
            UpdateBotRuntimeRequest(
                enableShell = true,
                social = SocialDriveView(proactiveDmDrive = 22)
            )
        )
        val botReq = server.takeRequest()
        assertEquals("PUT", botReq.method)
        assertEquals("/api/admin/runtime/bots/xiaohe", botReq.path)
        val botBody = botReq.body.readUtf8()
        assertTrue(botBody.contains("\"enableShell\":true"))
        assertTrue(botBody.contains("\"proactiveDmDrive\":22"))

        enqueueJson(
            """{"ok":true,"latencyMs":42,"model":"mock-model","message":"连接成功"}"""
        )
        val result = client.testRuntimeLlm(
            TestLlmRequest(
                provider = "mock",
                baseUrl = "http://127.0.0.1:11434/v1",
                apiKey = "sk-test",
                model = "mock-model"
            )
        )
        assertTrue(result.ok)
        assertEquals(42L, result.latencyMs)
        assertEquals("mock-model", result.model)
        assertEquals("连接成功", result.message)
        val testReq = server.takeRequest()
        assertEquals("POST", testReq.method)
        assertEquals("/api/admin/runtime/llm/test", testReq.path)
        val testBody = AppJson.decodeFromString<Map<String, String>>(
            testReq.body.readUtf8()
        )
        assertEquals("mock", testBody["provider"])
        assertEquals("mock-model", testBody["model"])
        assertTrue(globalRaw.contains("\"providers\""))
    }

    @Test
    fun matchesServerUuidWithRuntimeAccountIdBothDirections() {
        val serverUuid = "550e8400-e29b-41d4-a716-446655440000"
        val serverBot = BotProfile(
            id = serverUuid,
            accountId = "xiaohe",
            displayName = "小禾",
            bio = "咖啡与代码"
        )
        val runtimeBot = RuntimeBotConfigView(
            id = "xiaohe",
            accountId = "xiaohe",
            displayName = "小禾",
            enableShell = true
        )
        val byUuid = matchServerAndRuntimeBot(
            serverBots = listOf(serverBot),
            runtimeBots = listOf(runtimeBot),
            routeBotId = serverUuid
        )
        assertNotNull(byUuid)
        assertEquals(serverUuid, byUuid!!.serverBotId)
        assertEquals("xiaohe", byUuid.accountId)
        assertEquals("xiaohe", byUuid.runtimeBot?.accountId)
        assertEquals(serverUuid, byUuid.first.id)
        assertEquals(runtimeBot, byUuid.second)
        val (matchedServer, matchedRuntime) = byUuid
        assertEquals(serverUuid, matchedServer.id)
        assertEquals("xiaohe", matchedRuntime?.accountId)

        val bySlug = matchServerAndRuntimeBot(
            serverBots = listOf(serverBot),
            runtimeBots = listOf(runtimeBot),
            routeBotId = "xiaohe"
        )
        assertNotNull(bySlug)
        assertEquals(serverUuid, bySlug!!.serverBotId)
        assertEquals("xiaohe", bySlug.accountId)
        assertEquals(runtimeBot, bySlug.runtimeBot)

        // Runtime offline (503): server bot still resolves for profile edits.
        val offline = matchServerAndRuntimeBot(
            serverBots = listOf(serverBot),
            runtimeBots = emptyList(),
            routeBotId = serverUuid
        )
        assertNotNull(offline)
        assertEquals(serverUuid, offline!!.serverBotId)
        assertEquals("xiaohe", offline.accountId)
        assertNull(offline.runtimeBot)
        assertNull(
            matchServerAndRuntimeBot(
                serverBots = listOf(serverBot),
                runtimeBots = listOf(runtimeBot),
                routeBotId = "missing-bot"
            )
        )
    }

    @Test
    fun selfProfileEventDoesNotOverwriteDirectConversationTitle() {
        assertFalse(
            shouldUpdateDirectTitleOnProfileEvent(
                senderType = "user",
                profileId = "u-self",
                currentUserId = "u-self"
            )
        )
        assertFalse(
            ChatRepository.shouldUpdateDirectTitleOnProfileEvent(
                senderType = "user",
                profileId = "u-self",
                currentUserId = "u-self"
            )
        )
        assertTrue(
            shouldUpdateDirectTitleOnProfileEvent(
                senderType = "user",
                profileId = "u-other",
                currentUserId = "u-self"
            )
        )
        assertTrue(
            shouldUpdateDirectTitleOnProfileEvent(
                senderType = "bot",
                profileId = "u-self",
                currentUserId = "u-self"
            )
        )
        assertTrue(
            shouldUpdateDirectTitleOnProfileEvent(
                senderType = "user",
                profileId = "u-any",
                currentUserId = null
            )
        )
    }

    @Test
    fun notificationIdsAreStablePositiveAndNeverKeepaliveId() {
        assertEquals(1001, CatChatNotificationHelper.KEEPALIVE_NOTIFICATION_ID)
        val conversations = listOf(
            "conv-1",
            "conv-2",
            "550e8400-e29b-41d4-a716-446655440000",
            ""
        )
        val ids = conversations.map {
            CatChatNotificationHelper.notificationIdForConversation(it)
        }
        ids.forEach { id ->
            assertTrue(id > 0)
            assertNotEquals(1001, id)
        }
        assertEquals(
            ids[0],
            CatChatNotificationHelper.notificationIdForConversation("conv-1")
        )
        assertEquals(ids[0], notificationIdForConversation("conv-1"))
        assertNotEquals(ids[0], ids[1])
        val range = 2000..(2000 + 0x0fffffff)
        ids.forEach { assertTrue(it in range) }
    }

    @Test
    fun fileAndAudioPreviewsAreFriendly() {
        val fileMessage = MessageEntity(
            id = "f1",
            messageType = "file",
            text = null
        )
        val audioMessage = MessageEntity(
            id = "a1",
            messageType = "audio",
            text = "3500"
        )
        assertEquals("[文件]", OutboxState.previewText(fileMessage))
        assertEquals("[语音]", OutboxState.previewText(audioMessage))
        assertNotNull(
            OutboxState.prepareRetry(
                OutboxState.markFailed(
                    MessageEntity(
                        id = "local-1",
                        clientNonce = "nonce-fixed",
                        messageType = "file"
                    )
                )
            ).clientNonce
        )
    }
}
