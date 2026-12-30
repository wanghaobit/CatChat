package com.catchat.app

import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.CreateFeedPostRequest
import com.catchat.app.data.remote.CreateFeedReplyRequest
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class ApiClientTest {
    private lateinit var server: MockWebServer
    private lateinit var client: ApiClient

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        client = ApiClient(server.url("/").toString(), "token-123")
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

    @Test
    fun loginPostsCredentialsAndParsesUser() = runBlocking {
        enqueueJson(
            """{"accessToken":"jwt-abc","user":{"id":"u-1","type":"user","username":"wangh","displayName":"王同学","bio":"你好","role":"admin","online":true,"avatarUrl":null}}"""
        )
        val response = client.login("wangh", "secret")
        assertEquals("jwt-abc", response.accessToken)
        assertEquals("王同学", response.user.displayName)
        assertEquals("admin", response.user.role)

        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/auth/login", request.path)
        assertNull(request.getHeader("Authorization"))
        val body = Json.parseToJsonElement(request.body.readUtf8()).jsonObject
        assertEquals("wangh", body["username"]?.jsonPrimitive?.content)
        assertEquals("secret", body["password"]?.jsonPrimitive?.content)
    }

    @Test
    fun authorizedRequestsSendBearerTokenAndUseCursorQuery() = runBlocking {
        enqueueJson(
            """{"messages":[{"id":"m1","conversationId":"c1","senderType":"user","sender":{"id":"u1","type":"user","displayName":"王同学","avatarUrl":null},"type":"text","text":"hi","mentionedBotIds":[],"clientNonce":null,"deleted":false,"deletedAt":null,"createdAt":1000}],"hasMore":false}"""
        )
        val messages = client.getMessages(
            conversationId = "c1",
            after = 900L,
            afterId = "m0",
            limit = 50,
            q = "hi"
        )
        assertEquals(1, messages.messages.size)
        assertEquals("m1", messages.messages[0].id)

        val request = server.takeRequest()
        assertEquals("GET", request.method)
        assertEquals("Bearer token-123", request.getHeader("Authorization"))
        assertTrue(request.path!!.startsWith("/api/conversations/c1/messages?"))
        assertTrue(request.path!!.contains("after=900"))
        assertTrue(request.path!!.contains("afterId=m0"))
        assertTrue(request.path!!.contains("limit=50"))
        assertTrue(request.path!!.contains("q=hi"))
    }

    @Test
    fun sendMessageIsIdempotentWithClientNonceAndDeleteUsesServerId() = runBlocking {
        val messageJson = """{"id":"srv-1","conversationId":"c1","senderType":"user","sender":{"id":"u1","type":"user","displayName":"王同学","avatarUrl":null},"type":"text","text":"hello","mentionedBotIds":[],"clientNonce":"nonce-fixed","deleted":false,"deletedAt":null,"createdAt":2000}"""
        enqueueJson("""{"message":$messageJson}""", 201)
        enqueueJson("""{"message":$messageJson}""", 200)
        val first = client.sendTextMessage(
            conversationId = "c1",
            text = "hello",
            mentionedBotIds = listOf("bot-1"),
            clientNonce = "nonce-fixed"
        )
        val second = client.sendTextMessage(
            conversationId = "c1",
            text = "hello",
            mentionedBotIds = listOf("bot-1"),
            clientNonce = "nonce-fixed"
        )
        assertEquals("srv-1", first.id)
        assertEquals("srv-1", second.id)
        val request1 = server.takeRequest()
        val request2 = server.takeRequest()
        assertEquals("POST", request1.method)
        assertEquals("/api/conversations/c1/messages", request1.path)
        val body1 = Json.parseToJsonElement(request1.body.readUtf8()).jsonObject
        val body2 = Json.parseToJsonElement(request2.body.readUtf8()).jsonObject
        assertEquals("nonce-fixed", body1["clientNonce"]?.jsonPrimitive?.content)
        assertEquals("nonce-fixed", body2["clientNonce"]?.jsonPrimitive?.content)
        assertEquals("text", body1["type"]?.jsonPrimitive?.content)
        assertEquals(
            listOf("bot-1"),
            body1["mentionedBotIds"]?.jsonArray?.map { it.jsonPrimitive.content }
        )

        enqueueJson("""{"messageId":"srv-1","deletedAt":3000}""")
        val deleted = client.deleteMessage("c1", "srv-1")
        assertEquals("srv-1", deleted.messageId)
        assertEquals(3000L, deleted.deletedAt)
        val deleteRequest = server.takeRequest()
        assertEquals("DELETE", deleteRequest.method)
        assertEquals("/api/conversations/c1/messages/srv-1", deleteRequest.path)
        assertEquals("Bearer token-123", deleteRequest.getHeader("Authorization"))
    }

    @Test
    fun uploadsBytesAsRawBodyAndDownloadsMedia() = runBlocking {
        enqueueJson(
            """{"upload":{"id":"up-9","kind":"image","filename":"photo.jpg","mimeType":"image/jpeg","sizeBytes":3,"width":1,"height":1,"url":"/api/media/up-9"}}""",
            201
        )
        val bytes = byteArrayOf(1, 2, 3)
        val attachment = client.upload("image", "photo.jpg", bytes, "image/jpeg")
        assertEquals("up-9", attachment.id)
        assertEquals("image/jpeg", attachment.mimeType)
        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertTrue(request.path!!.startsWith("/api/uploads?"))
        assertTrue(request.path!!.contains("kind=image"))
        assertTrue(request.path!!.contains("filename=photo.jpg"))
        assertEquals("image/jpeg", request.getHeader("Content-Type"))
        assertArrayEquals(bytes, request.body.readByteArray())

        server.enqueue(
            MockResponse().setResponseCode(200).setBody(okio.Buffer().write(bytes))
        )
        val downloaded = client.downloadMedia("up-9")
        assertArrayEquals(bytes, downloaded)
        val mediaRequest = server.takeRequest()
        assertEquals("GET", mediaRequest.method)
        assertEquals("/api/media/up-9", mediaRequest.path)
        assertEquals("Bearer token-123", mediaRequest.getHeader("Authorization"))
    }

    @Test
    fun feedCreateLikeCommentAndErrorsAreParsed() = runBlocking {
        enqueueJson(
            """{"post":{"id":"p1","authorType":"user","author":{"id":"u1","type":"user","displayName":"王同学","avatarUrl":null},"content":"咖啡日常","tags":["咖啡"],"attachments":[],"likeCount":0,"likedByMe":false,"replyCount":0,"lastReplyAt":null,"createdAt":4000}}""",
            201
        )
        val post = client.createFeedPost(
            CreateFeedPostRequest(
                content = "咖啡日常",
                tags = listOf("咖啡"),
                uploadIds = listOf("up-1")
            )
        )
        assertEquals("p1", post.id)
        val postRequest = server.takeRequest()
        assertEquals("POST", postRequest.method)
        assertEquals("/api/feed/posts", postRequest.path)
        val postBody = Json.parseToJsonElement(postRequest.body.readUtf8()).jsonObject
        assertEquals("咖啡日常", postBody["content"]?.jsonPrimitive?.content)
        assertEquals(
            listOf("up-1"),
            postBody["uploadIds"]?.jsonArray?.map { it.jsonPrimitive.content }
        )

        enqueueJson("""{"postId":"p1","likeCount":1,"likedByMe":true}""")
        val like = client.likeFeedPost("p1")
        assertEquals(1, like.likeCount)
        assertTrue(like.likedByMe)
        val likeRequest = server.takeRequest()
        assertEquals("POST", likeRequest.method)
        assertEquals("/api/feed/posts/p1/like", likeRequest.path)

        enqueueJson(
            """{"reply":{"id":"r1","postId":"p1","authorType":"user","author":{"id":"u1","type":"user","displayName":"王同学","avatarUrl":null},"parentReplyId":null,"content":"好喝","attachments":[],"createdAt":5000}}""",
            201
        )
        val reply = client.createFeedReply(
            "p1",
            CreateFeedReplyRequest(content = "好喝", parentReplyId = null)
        )
        assertEquals("r1", reply.id)
        assertEquals("好喝", reply.content)
        val replyRequest = server.takeRequest()
        assertEquals("POST", replyRequest.method)
        assertEquals("/api/feed/posts/p1/replies", replyRequest.path)
        val replyBody = Json.parseToJsonElement(replyRequest.body.readUtf8()).jsonObject
        assertEquals("好喝", replyBody["content"]?.jsonPrimitive?.content)

        enqueueJson(
            """{"error":{"code":"FORBIDDEN","message":"无权执行该操作","details":null}}""",
            403
        )
        var caught: ApiException? = null
        try {
            client.getMe()
        } catch (e: ApiException) {
            caught = e
        }
        assertNotNull(caught)
        assertEquals(403, caught!!.statusCode)
        assertEquals("FORBIDDEN", caught!!.code)
        assertEquals("无权执行该操作", caught!!.message)
    }
}
