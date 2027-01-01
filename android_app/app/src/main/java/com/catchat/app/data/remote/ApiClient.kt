package com.catchat.app.data.remote

import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody

class ApiException(
    val statusCode: Int,
    val code: String,
    override val message: String
) : Exception(message)

class ApiClient(
    private val baseUrlProvider: () -> String,
    private val tokenProvider: () -> String? = { null },
    private val httpClient: OkHttpClient = defaultHttpClient()
) {
    constructor(baseUrl: String, accessToken: String? = null) : this(
        { ServerUrls.normalize(baseUrl) },
        { accessToken },
        defaultHttpClient()
    )

    companion object {
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaTypeOrNull()
        private val EMPTY_BODY = ByteArray(0).toRequestBody(null)

        fun defaultHttpClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .build()
    }

    fun httpClient(): OkHttpClient = httpClient

    private fun buildUrl(path: String, query: Map<String, String?>): HttpUrl {
        val base = baseUrlProvider().trimEnd('/')
        val builder = (base + path).toHttpUrl().newBuilder()
        for ((key, value) in query) {
            if (value != null) builder.addQueryParameter(key, value)
        }
        return builder.build()
    }

    private fun jsonBody(json: String): RequestBody =
        json.toRequestBody(JSON_MEDIA_TYPE)

    private suspend fun requestBytes(
        method: String,
        path: String,
        query: Map<String, String?> = emptyMap(),
        body: RequestBody? = null,
        includeAuth: Boolean = true
    ): ByteArray = withContext(Dispatchers.IO) {
        val requestBuilder = Request.Builder().url(buildUrl(path, query))
        if (includeAuth) {
            val token = tokenProvider()
            if (!token.isNullOrBlank()) {
                requestBuilder.header("Authorization", "Bearer $token")
            }
        }
        requestBuilder.header("Accept", "application/json")
        requestBuilder.header("ngrok-skip-browser-warning", "true")
        when (method) {
            "GET" -> requestBuilder.get()
            "DELETE" -> requestBuilder.delete()
            else -> requestBuilder.method(method, body ?: EMPTY_BODY)
        }
        httpClient.newCall(requestBuilder.build()).execute().use { response ->
            if (!response.isSuccessful) {
                val rawError = response.body?.string().orEmpty()
                throw parseApiException(response.code, response.message, rawError)
            }
            response.body?.bytes() ?: ByteArray(0)
        }
    }

    private fun parseApiException(
        statusCode: Int,
        statusMessage: String,
        rawBody: String
    ): ApiException {
        val parsed = runCatching {
            AppJson.decodeFromString<ErrorResponse>(rawBody)
        }.getOrNull()
        val detail = parsed?.error
        val code = detail?.code?.takeIf { it.isNotBlank() } ?: "HTTP_$statusCode"
        val message = detail?.message?.takeIf { it.isNotBlank() }
            ?: statusMessage.takeIf { it.isNotBlank() }
            ?: "请求失败"
        return ApiException(statusCode, code, message)
    }

    private suspend fun requestText(
        method: String,
        path: String,
        query: Map<String, String?> = emptyMap(),
        body: RequestBody? = null,
        includeAuth: Boolean = true
    ): String {
        val bytes = requestBytes(method, path, query, body, includeAuth)
        return bytes.toString(Charsets.UTF_8)
    }

    private inline fun <reified T> decode(body: String): T =
        AppJson.decodeFromString<T>(body)

    // ------------------------------------------------------------------
    // Health / auth / profile / users / bots
    // ------------------------------------------------------------------
    suspend fun health(): HealthResponse =
        decode(requestText("GET", "/health", includeAuth = false))

    suspend fun login(username: String, password: String): LoginResponse {
        val payload = AppJson.encodeToString(LoginRequest(username, password))
        return decode(
            requestText(
                "POST",
                "/api/auth/login",
                body = jsonBody(payload),
                includeAuth = false
            )
        )
    }

    suspend fun getMe(): UserProfile =
        decode<UserEnvelope>(requestText("GET", "/api/me")).user

    suspend fun updateMe(
        displayName: String? = null,
        bio: String? = null,
        avatarUploadId: String? = null,
        timezone: String? = null
    ): UserProfile {
        val payload = AppJson.encodeToString(
            UpdateMeRequest(
                displayName = displayName,
                bio = bio,
                avatarUploadId = avatarUploadId,
                timezone = timezone
            )
        )
        return decode<UserEnvelope>(
            requestText("PUT", "/api/me", body = jsonBody(payload))
        ).user
    }

    // ------------------------------------------------------------------
    // World state (/api/world/me)
    // ------------------------------------------------------------------
    suspend fun getWorldMe(): WorldUserView =
        decode(requestText("GET", "/api/world/me"))

    suspend fun updateWorldMe(request: UpdateUserWorldRequest): WorldUserView {
        val payload = AppJson.encodeToString(request)
        return decode(
            requestText("PUT", "/api/world/me", body = jsonBody(payload))
        )
    }

    suspend fun getUsers(): List<UserProfile> =
        decode<UsersEnvelope>(requestText("GET", "/api/users")).users

    suspend fun getBots(): List<BotProfile> =
        decode<BotsEnvelope>(requestText("GET", "/api/bots")).bots

    suspend fun createUser(request: CreateUserRequest): UserProfile {
        val payload = AppJson.encodeToString(request)
        return decode<UserEnvelope>(
            requestText("POST", "/api/admin/users", body = jsonBody(payload))
        ).user
    }

    suspend fun createBot(request: CreateBotRequest): CreateBotResponse {
        val payload = AppJson.encodeToString(request)
        return decode(
            requestText("POST", "/api/admin/bots", body = jsonBody(payload))
        )
    }

    suspend fun updateBotAvatar(botId: String, avatarUploadId: String): BotProfile {
        val payload = AppJson.encodeToString(UpdateAvatarRequest(avatarUploadId))
        return decode<BotEnvelope>(
            requestText(
                "PUT",
                "/api/bots/$botId/avatar",
                body = jsonBody(payload)
            )
        ).bot
    }

    suspend fun adminUpdateBot(
        botId: String,
        request: AdminUpdateBotRequest
    ): BotProfile {
        val payload = AppJson.encodeToString(request)
        return decode<BotEnvelope>(
            requestText(
                "PATCH",
                "/api/admin/bots/$botId",
                body = jsonBody(payload)
            )
        ).bot
    }

    // ------------------------------------------------------------------
    // Conversations and members/settings
    // ------------------------------------------------------------------
    suspend fun getConversations(): List<Conversation> =
        decode<ConversationsEnvelope>(requestText("GET", "/api/conversations")).conversations

    suspend fun createConversation(request: CreateConversationRequest): Conversation {
        val payload = AppJson.encodeToString(request)
        return decode<ConversationEnvelope>(
            requestText("POST", "/api/conversations", body = jsonBody(payload))
        ).conversation
    }

    suspend fun updateConversation(
        conversationId: String,
        title: String? = null,
        avatarUploadId: String? = null
    ): Conversation {
        val payload = AppJson.encodeToString(
            UpdateConversationRequest(title, avatarUploadId)
        )
        return decode<ConversationEnvelope>(
            requestText(
                "PATCH",
                "/api/conversations/$conversationId",
                body = jsonBody(payload)
            )
        ).conversation
    }

    suspend fun addConversationMembers(
        conversationId: String,
        userIds: List<String>? = null,
        botIds: List<String>? = null
    ): Conversation {
        val payload = AppJson.encodeToString(AddMembersRequest(userIds, botIds))
        return decode<ConversationEnvelope>(
            requestText(
                "POST",
                "/api/conversations/$conversationId/members",
                body = jsonBody(payload)
            )
        ).conversation
    }

    suspend fun removeConversationMember(
        conversationId: String,
        memberType: String,
        memberId: String
    ): Conversation =
        decode<ConversationEnvelope>(
            requestText(
                "DELETE",
                "/api/conversations/$conversationId/members/$memberType/$memberId"
            )
        ).conversation

    suspend fun getConversationSettings(conversationId: String): ConversationSettings =
        decode<ConversationSettingsEnvelope>(
            requestText("GET", "/api/conversations/$conversationId/settings")
        ).settings

    suspend fun updateConversationSettings(
        conversationId: String,
        autonomyEnabled: Boolean? = null,
        emergencyMaxBotStreak: Int? = null
    ): ConversationSettings {
        val payload = AppJson.encodeToString(
            UpdateConversationSettingsRequest(autonomyEnabled, emergencyMaxBotStreak)
        )
        return decode<ConversationSettingsEnvelope>(
            requestText(
                "PUT",
                "/api/conversations/$conversationId/settings",
                body = jsonBody(payload)
            )
        ).settings
    }

    // ------------------------------------------------------------------
    // Messages
    // ------------------------------------------------------------------
    suspend fun getMessages(
        conversationId: String,
        after: Long? = null,
        afterId: String? = null,
        before: Long? = null,
        beforeId: String? = null,
        limit: Int? = null,
        q: String? = null,
        type: String? = null
    ): MessagesEnvelope = decode(
        requestText(
            "GET",
            "/api/conversations/$conversationId/messages",
            query = mapOf(
                "after" to after?.toString(),
                "afterId" to afterId,
                "before" to before?.toString(),
                "beforeId" to beforeId,
                "limit" to limit?.toString(),
                "q" to q,
                "type" to type
            )
        )
    )

    suspend fun executeSlashCommand(
        convId: String,
        command: String,
        targetBotId: String? = null
    ): SlashCommandReceipt {
        val payload = AppJson.encodeToString(
            SlashCommandRequest(command = command, targetBotId = targetBotId)
        )
        return decode(
            requestText(
                "POST",
                "/api/conversations/$convId/command",
                body = jsonBody(payload)
            )
        )
    }

    suspend fun sendMessage(
        conversationId: String,
        request: SendMessageRequest
    ): Message {
        val payload = AppJson.encodeToString(request)
        return decode<MessageEnvelope>(
            requestText(
                "POST",
                "/api/conversations/$conversationId/messages",
                body = jsonBody(payload)
            )
        ).message
    }

    suspend fun sendTextMessage(
        conversationId: String,
        text: String,
        replyToId: String? = null,
        mentionedBotIds: List<String> = emptyList(),
        clientNonce: String? = null
    ): Message = sendMessage(
        conversationId,
        SendMessageRequest(
            type = "text",
            text = text,
            replyToId = replyToId,
            mentionedBotIds = mentionedBotIds,
            clientNonce = clientNonce
        )
    )

    suspend fun deleteMessage(
        conversationId: String,
        messageId: String
    ): DeleteMessageResponse = decode(
        requestText(
            "DELETE",
            "/api/conversations/$conversationId/messages/$messageId"
        )
    )

    suspend fun getMessageDeletions(
        sinceTs: Long,
        sinceId: String = "",
        conversationId: String? = null,
        limit: Int? = null
    ): MessageDeletionsResponse = decode(
        requestText(
            "GET",
            "/api/messages/deletions",
            query = mapOf(
                "sinceTs" to sinceTs.toString(),
                "sinceId" to sinceId,
                "conversationId" to conversationId,
                "limit" to limit?.toString()
            )
        )
    )

    suspend fun postCardAction(
        messageId: String,
        request: CardActionRequest
    ): CardActionResponse {
        val payload = AppJson.encodeToString(request)
        return decode(
            requestText(
                "POST",
                "/api/messages/$messageId/card-action",
                body = jsonBody(payload)
            )
        )
    }

    // ------------------------------------------------------------------
    // Uploads / media
    // ------------------------------------------------------------------
    suspend fun upload(
        kind: String,
        filename: String,
        bytes: ByteArray,
        contentType: String? = null
    ): Attachment {
        val mediaType = (contentType ?: guessMimeType(filename)).toMediaTypeOrNull()
        val body = bytes.toRequestBody(mediaType)
        val text = requestText(
            "POST",
            "/api/uploads",
            query = mapOf("kind" to kind, "filename" to filename),
            body = body
        )
        return decode<UploadEnvelope>(text).upload
    }

    suspend fun uploadMedia(
        kind: String,
        filename: String,
        bytes: ByteArray,
        contentType: String? = null
    ): Attachment {
        require(kind in setOf("image", "file", "audio")) {
            "kind 必须为 image、file 或 audio"
        }
        return upload(kind, filename, bytes, contentType)
    }

    suspend fun downloadMedia(uploadId: String): ByteArray =
        requestBytes("GET", "/api/media/$uploadId")

    suspend fun downloadAvatar(uploadId: String): ByteArray =
        requestBytes("GET", "/api/avatars/$uploadId")

    // ------------------------------------------------------------------
    // Public feed
    // ------------------------------------------------------------------
    suspend fun getFeedPosts(
        before: Long? = null,
        beforeId: String? = null,
        limit: Int? = null,
        tag: String? = null,
        q: String? = null,
        authorType: String? = null,
        authorId: String? = null
    ): FeedPostsEnvelope = decode(
        requestText(
            "GET",
            "/api/feed/posts",
            query = mapOf(
                "before" to before?.toString(),
                "beforeId" to beforeId,
                "limit" to limit?.toString(),
                "tag" to tag,
                "q" to q,
                "authorType" to authorType,
                "authorId" to authorId
            )
        )
    )

    suspend fun getFeedNotifications(
        limit: Int? = null,
        before: Long? = null,
        beforeId: String? = null
    ): FeedNotificationsResponse = decode(
        requestText(
            "GET",
            "/api/feed/notifications",
            query = mapOf(
                "limit" to limit?.toString(),
                "before" to before?.toString(),
                "beforeId" to beforeId
            )
        )
    )

    suspend fun getFeedUnreadCount(): UnreadCountResponse =
        decode(
            requestText(
                "GET",
                "/api/feed/notifications/unread-count"
            )
        )

    suspend fun markFeedNotificationsRead(
        all: Boolean = false,
        ids: List<String> = emptyList()
    ): UnreadCountResponse = markFeedNotificationsRead(
        MarkReadRequest(all = all, ids = ids)
    )

    suspend fun markFeedNotificationsRead(
        request: MarkReadRequest
    ): UnreadCountResponse {
        val payload = AppJson.encodeToString(request)
        return decode(
            requestText(
                "POST",
                "/api/feed/notifications/mark-read",
                body = jsonBody(payload)
            )
        )
    }

    suspend fun getSlashCommands(
        conversationId: String,
        botId: String? = null
    ): SlashCommandsResponse = decode(
        requestText(
            "GET",
            "/api/conversations/$conversationId/slash-commands",
            query = mapOf("botId" to botId)
        )
    )

    suspend fun getProfile(
        actorType: String,
        actorId: String
    ): ProfileResponse = decode(
        requestText("GET", "/api/profiles/$actorType/$actorId")
    )

    suspend fun createFeedPost(request: CreateFeedPostRequest): FeedPost {
        val payload = AppJson.encodeToString(request)
        return decode<FeedPostEnvelope>(
            requestText("POST", "/api/feed/posts", body = jsonBody(payload))
        ).post
    }

    suspend fun getFeedPost(postId: String): FeedPostDetailEnvelope =
        decode(requestText("GET", "/api/feed/posts/$postId"))

    suspend fun deleteFeedPost(postId: String): DeleteFeedPostResponse =
        decode(requestText("DELETE", "/api/feed/posts/$postId"))

    suspend fun likeFeedPost(postId: String): LikeResponse =
        decode(requestText("POST", "/api/feed/posts/$postId/like"))

    suspend fun unlikeFeedPost(postId: String): LikeResponse =
        decode(requestText("DELETE", "/api/feed/posts/$postId/like"))

    suspend fun getFeedReplies(
        postId: String,
        after: Long? = null,
        limit: Int? = null
    ): List<FeedReply> = decode<FeedRepliesEnvelope>(
        requestText(
            "GET",
            "/api/feed/posts/$postId/replies",
            query = mapOf(
                "after" to after?.toString(),
                "limit" to limit?.toString()
            )
        )
    ).replies

    suspend fun createFeedReply(
        postId: String,
        request: CreateFeedReplyRequest
    ): FeedReply {
        val payload = AppJson.encodeToString(request)
        return decode<FeedReplyEnvelope>(
            requestText(
                "POST",
                "/api/feed/posts/$postId/replies",
                body = jsonBody(payload)
            )
        ).reply
    }

    suspend fun deleteFeedReply(replyId: String): DeleteFeedReplyResponse =
        decode(requestText("DELETE", "/api/feed/replies/$replyId"))

    // ------------------------------------------------------------------
    // Admin runtime configuration proxy
    // ------------------------------------------------------------------
    suspend fun getRuntimeConfig(): RuntimeConfigView =
        decode(requestText("GET", "/api/admin/runtime/config"))

    private fun payloadBody(payload: Any?): RequestBody {
        val encoded = when (payload) {
            null -> "{}"
            is JsonElement -> AppJson.encodeToString(JsonElement.serializer(), payload)
            is UpdateGlobalRuntimeRequest ->
                AppJson.encodeToString(payload)
            is UpdateBotRuntimeRequest ->
                AppJson.encodeToString(payload)
            is TestLlmRequest ->
                AppJson.encodeToString(payload)
            is Map<*, *> -> {
                val obj = buildJsonObject {
                    for ((key, value) in payload) {
                        if (key == null) continue
                        put(key.toString(), toJsonElement(value))
                    }
                }
                AppJson.encodeToString(JsonElement.serializer(), obj)
            }
            else -> throw IllegalArgumentException("不支持的请求负载类型")
        }
        return jsonBody(encoded)
    }

    suspend fun updateRuntimeGlobal(
        payload: UpdateGlobalRuntimeRequest
    ): RuntimeConfigView {
        return decode(
            requestText(
                "PUT",
                "/api/admin/runtime/global",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun updateRuntimeGlobal(
        payload: Map<String, Any?>
    ): RuntimeConfigView {
        return decode(
            requestText(
                "PUT",
                "/api/admin/runtime/global",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun updateRuntimeGlobal(
        worldStateEnabled: Boolean
    ): RuntimeConfigView =
        updateRuntimeGlobal(mapOf("worldStateEnabled" to worldStateEnabled))

    suspend fun updateRuntimeWorldStateEnabled(
        enabled: Boolean
    ): RuntimeConfigView = updateRuntimeGlobal(worldStateEnabled = enabled)

    suspend fun updateRuntimeWorldState(
        enabled: Boolean
    ): RuntimeConfigView = updateRuntimeWorldStateEnabled(enabled)

    suspend fun updateRuntimeGlobal(
        payload: JsonElement
    ): RuntimeConfigView {
        return decode(
            requestText(
                "PUT",
                "/api/admin/runtime/global",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun updateRuntimeBot(
        botAccountId: String,
        payload: UpdateBotRuntimeRequest
    ): RuntimeConfigView {
        return decode(
            requestText(
                "PUT",
                "/api/admin/runtime/bots/$botAccountId",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun updateRuntimeBot(
        botAccountId: String,
        payload: Map<String, Any?>
    ): RuntimeConfigView {
        return decode(
            requestText(
                "PUT",
                "/api/admin/runtime/bots/$botAccountId",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun updateRuntimeBot(
        botAccountId: String,
        payload: JsonElement
    ): RuntimeConfigView {
        return decode(
            requestText(
                "PUT",
                "/api/admin/runtime/bots/$botAccountId",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun testRuntimeLlm(payload: TestLlmRequest): TestLlmResponse {
        return decode(
            requestText(
                "POST",
                "/api/admin/runtime/llm/test",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun testRuntimeLlm(payload: Map<String, Any?>): TestLlmResponse {
        return decode(
            requestText(
                "POST",
                "/api/admin/runtime/llm/test",
                body = payloadBody(payload)
            )
        )
    }

    suspend fun testRuntimeLlm(payload: JsonElement): TestLlmResponse {
        return decode(
            requestText(
                "POST",
                "/api/admin/runtime/llm/test",
                body = payloadBody(payload)
            )
        )
    }
}

private fun toJsonElement(value: Any?): JsonElement = when (value) {
    null -> JsonNull
    is JsonElement -> value
    is String -> JsonPrimitive(value)
    is Number -> JsonPrimitive(value)
    is Boolean -> JsonPrimitive(value)
    is Map<*, *> -> JsonObject(
        value.entries
            .filter { it.key != null }
            .associate { it.key.toString() to toJsonElement(it.value) }
    )
    is Iterable<*> -> JsonArray(value.map { toJsonElement(it) })
    else -> JsonPrimitive(value.toString())
}

fun guessMimeType(filename: String): String {
    val lower = filename.lowercase()
    return when {
        lower.endsWith(".png") -> "image/png"
        lower.endsWith(".webp") -> "image/webp"
        lower.endsWith(".gif") -> "image/gif"
        lower.endsWith(".jpg") || lower.endsWith(".jpeg") -> "image/jpeg"
        lower.endsWith(".mp3") -> "audio/mpeg"
        lower.endsWith(".m4a") -> "audio/mp4"
        lower.endsWith(".wav") -> "audio/wav"
        lower.endsWith(".json") -> "application/json"
        lower.endsWith(".txt") -> "text/plain"
        else -> "application/octet-stream"
    }
}
