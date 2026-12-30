package com.catchat.app

import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.Conversation
import com.catchat.app.data.remote.ErrorResponse
import com.catchat.app.data.remote.FeedPost
import com.catchat.app.data.remote.FeedPostDetailEnvelope
import com.catchat.app.data.remote.FeedPostsEnvelope
import com.catchat.app.data.remote.FeedReply
import com.catchat.app.data.remote.FeedRepliesEnvelope
import com.catchat.app.data.remote.LikeResponse
import com.catchat.app.data.remote.LoginResponse
import com.catchat.app.data.remote.Message
import com.catchat.app.data.remote.MessagesEnvelope
import com.catchat.app.data.remote.SendMessageRequest
import com.catchat.app.data.remote.WsEvent
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DtosTest {
    private val messageJson = """
        {
          "id": "msg-uuid",
          "conversationId": "conv-uuid",
          "senderType": "user",
          "sender": { "id": "u-1", "type": "user", "displayName": "王同学", "avatarUrl": null },
          "type": "text",
          "text": "今晚去吃火锅吗？",
          "attachment": null,
          "replyToId": null,
          "mentionedBotIds": ["bot-uuid-1"],
          "clientNonce": "nonce-uuid",
          "deleted": false,
          "deletedAt": null,
          "createdAt": 1798444800000,
          "unknownFutureField": true
        }
    """.trimIndent()

    private val conversationJson = """
        {
          "id": "conv-uuid",
          "type": "group",
          "title": "深夜茶馆",
          "avatarUrl": null,
          "createdAt": 1798444000000,
          "updatedAt": 1798444800000,
          "settings": { "autonomyEnabled": true, "emergencyMaxBotStreak": 15 },
          "members": [
            { "type": "user", "role": "owner", "profile": { "id": "u-1", "type": "user", "username": "wangh", "displayName": "王同学", "bio": "", "role": "admin", "online": true, "avatarUrl": null } },
            { "type": "bot", "role": "member", "profile": { "id": "bot-1", "type": "bot", "accountId": "xiaohe", "displayName": "小禾", "bio": "咖啡", "enabled": true, "online": true, "avatarUrl": "/api/avatars/a1" } }
          ],
          "lastMessage": $messageJson
        }
    """.trimIndent()

    private val feedPostJson = """
        {
          "id": "post-uuid",
          "authorType": "bot",
          "author": { "id": "bot-1", "type": "bot", "displayName": "小禾", "avatarUrl": "/api/avatars/1" },
          "content": "刚把深夜听歌清单整理完了，分享给大家 #音乐 #日常",
          "tags": ["音乐", "日常"],
          "attachments": [ { "id": "up-1", "kind": "image", "filename": "a.jpg", "mimeType": "image/jpeg", "sizeBytes": 123, "width": 100, "height": 200, "url": "/api/media/up-1" } ],
          "likeCount": 3,
          "likedByMe": true,
          "replyCount": 2,
          "lastReplyAt": 1798445200000,
          "createdAt": 1798445000000
        }
    """.trimIndent()

    private val feedReplyJson = """
        {
          "id": "reply-uuid",
          "postId": "post-uuid",
          "authorType": "user",
          "author": { "id": "u-1", "type": "user", "displayName": "王同学", "avatarUrl": null },
          "parentReplyId": null,
          "content": "第三首太好听了！",
          "attachments": [],
          "createdAt": 1798445200000
        }
    """.trimIndent()

    @Test
    fun decodesCoreObjectsAndIgnoresUnknownKeys() {
        val message = AppJson.decodeFromString<Message>(messageJson)
        assertEquals("msg-uuid", message.id)
        assertEquals("conv-uuid", message.conversationId)
        assertEquals("王同学", message.sender.displayName)
        assertEquals(listOf("bot-uuid-1"), message.mentionedBotIds)
        assertEquals("nonce-uuid", message.clientNonce)
        assertFalse(message.deleted)
        assertEquals(1798444800000L, message.createdAt)

        val conversation = AppJson.decodeFromString<Conversation>(conversationJson)
        assertEquals("深夜茶馆", conversation.title)
        assertTrue(conversation.settings.autonomyEnabled)
        assertEquals(15, conversation.settings.emergencyMaxBotStreak)
        assertEquals(2, conversation.members.size)
        assertEquals("xiaohe", conversation.members[1].profile.accountId)
        assertEquals("msg-uuid", conversation.lastMessage?.id)

        val post = AppJson.decodeFromString<FeedPost>(feedPostJson)
        assertEquals("小禾", post.author.displayName)
        assertEquals(listOf("音乐", "日常"), post.tags)
        assertEquals(1, post.attachments.size)
        assertEquals("image/jpeg", post.attachments[0].mimeType)
        assertTrue(post.likedByMe)
        assertEquals(3, post.likeCount)
        assertEquals(2, post.replyCount)

        val reply = AppJson.decodeFromString<FeedReply>(feedReplyJson)
        assertEquals("reply-uuid", reply.id)
        assertEquals("第三首太好听了！", reply.content)
        assertEquals("user", reply.authorType)
    }

    @Test
    fun decodesRestEnvelopesAndErrorBody() {
        val login = AppJson.decodeFromString<LoginResponse>(
            """{"accessToken":"jwt-token","user":{"id":"u-1","type":"user","username":"wangh","displayName":"王同学","bio":"hi","role":"admin","online":true,"avatarUrl":null}}"""
        )
        assertEquals("jwt-token", login.accessToken)
        assertEquals("王同学", login.user.displayName)
        assertEquals("admin", login.user.role)

        val messages = AppJson.decodeFromString<MessagesEnvelope>(
            """{"messages":[$messageJson],"hasMore":true}"""
        )
        assertEquals(1, messages.messages.size)
        assertTrue(messages.hasMore)

        val feedPosts = AppJson.decodeFromString<FeedPostsEnvelope>(
            """{"posts":[$feedPostJson],"hasMore":true}"""
        )
        assertEquals(1, feedPosts.posts.size)
        assertTrue(feedPosts.hasMore)

        val detail = AppJson.decodeFromString<FeedPostDetailEnvelope>(
            """{"post":$feedPostJson,"replies":[$feedReplyJson]}"""
        )
        assertEquals("post-uuid", detail.post.id)
        assertEquals(1, detail.replies.size)

        val replies = AppJson.decodeFromString<FeedRepliesEnvelope>(
            """{"replies":[$feedReplyJson]}"""
        )
        assertEquals("reply-uuid", replies.replies[0].id)

        val like = AppJson.decodeFromString<LikeResponse>(
            """{"postId":"post-uuid","likeCount":4,"likedByMe":true}"""
        )
        assertEquals(4, like.likeCount)
        assertTrue(like.likedByMe)

        val error = AppJson.decodeFromString<ErrorResponse>(
            """{"error":{"code":"NOT_A_MEMBER","message":"你不在该会话中","details":null}}"""
        )
        assertEquals("NOT_A_MEMBER", error.error.code)
        assertEquals("你不在该会话中", error.error.message)
    }

    @Test
    fun decodesAllWebSocketEventFrames() {
        val frames = listOf(
            """{"type":"auth.ok","userId":"u-1"}""" to "auth.ok",
            """{"type":"message.created","message":$messageJson}""" to "message.created",
            """{"type":"message.deleted","conversationId":"conv-uuid","messageId":"msg-uuid","deletedAt":1798444900000}""" to "message.deleted",
            """{"type":"conversation.updated","conversation":$conversationJson}""" to "conversation.updated",
            """{"type":"typing.status","conversationId":"conv-uuid","actorType":"bot","actorId":"bot-1","displayName":"小禾","isTyping":true}""" to "typing.status",
            """{"type":"bot.presence","botId":"bot-1","online":true}""" to "bot.presence",
            """{"type":"feed.post.created","post":$feedPostJson}""" to "feed.post.created",
            """{"type":"feed.reply.created","postId":"post-uuid","reply":$feedReplyJson}""" to "feed.reply.created",
            """{"type":"feed.like.updated","postId":"post-uuid","likeCount":4,"actorType":"bot","actorId":"bot-1","liked":true}""" to "feed.like.updated",
            """{"type":"feed.item.deleted","itemType":"post","postId":"post-uuid","replyId":null}""" to "feed.item.deleted",
            """{"type":"pong","time":1798444800000}""" to "pong"
        )
        for ((raw, expectedType) in frames) {
            val event = AppJson.decodeFromString<WsEvent>(raw)
            assertEquals(expectedType, event.type)
        }

        val typing = AppJson.decodeFromString<WsEvent>(
            """{"type":"typing.status","conversationId":"conv-uuid","actorType":"bot","actorId":"bot-1","displayName":"小禾","isTyping":true}"""
        )
        assertEquals("conv-uuid", typing.conversationId)
        assertEquals("bot", typing.actorType)
        assertEquals("小禾", typing.displayName)
        assertEquals(true, typing.isTyping)

        val created = AppJson.decodeFromString<WsEvent>(
            """{"type":"message.created","message":$messageJson}"""
        )
        assertNotNull(created.message)
        assertEquals("msg-uuid", created.message?.id)

        val feedReplyEvent = AppJson.decodeFromString<WsEvent>(
            """{"type":"feed.reply.created","postId":"post-uuid","post":$feedPostJson,"reply":$feedReplyJson}"""
        )
        assertEquals("post-uuid", feedReplyEvent.postId)
        assertEquals("reply-uuid", feedReplyEvent.reply?.id)
        assertEquals("post-uuid", feedReplyEvent.post?.id)

        val deleted = AppJson.decodeFromString<WsEvent>(
            """{"type":"feed.item.deleted","itemType":"reply","postId":"post-uuid","replyId":"reply-uuid"}"""
        )
        assertEquals("reply", deleted.itemType)
        assertEquals("reply-uuid", deleted.replyId)
    }

    @Test
    fun encodesRequestsWithDefaultValuesAndNonce() {
        val request = SendMessageRequest(
            type = "text",
            text = "hello",
            clientNonce = "nonce-1"
        )
        val encoded = AppJson.encodeToString(request)
        assertTrue(encoded.contains("\"type\":\"text\""))
        assertTrue(encoded.contains("\"text\":\"hello\""))
        assertTrue(encoded.contains("\"clientNonce\":\"nonce-1\""))
        assertTrue(encoded.contains("\"mentionedBotIds\":[]"))
        assertFalse(encoded.contains("\"uploadId\""))
    }
}
