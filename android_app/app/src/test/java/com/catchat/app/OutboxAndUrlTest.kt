package com.catchat.app

import com.catchat.app.data.local.CatChatDatabase
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.remote.Message
import com.catchat.app.data.remote.ServerUrls
import com.catchat.app.data.remote.SessionPrefs
import com.catchat.app.data.repo.ChatRepository
import com.catchat.app.data.repo.MediaFileNames
import com.catchat.app.data.repo.OutboxState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OutboxAndUrlTest {
    @Test
    fun normalizesServerUrlsAndDerivesWebSocketUrls() {
        assertEquals(
            "http://127.0.0.1:8787",
            ServerUrls.normalize("http://127.0.0.1:8787/")
        )
        assertEquals(
            "https://chat.example.com",
            ServerUrls.normalize(" https://chat.example.com/// ")
        )
        assertEquals(
            "http://192.168.1.8:8787",
            ServerUrls.normalize("192.168.1.8:8787/")
        )
        assertEquals(
            "http://10.0.2.2:8787",
            ServerUrls.normalize("HTTP://10.0.2.2:8787/")
        )
        assertEquals(ServerUrls.DEFAULT_SERVER_URL, ServerUrls.normalize(null))
        assertEquals(ServerUrls.DEFAULT_SERVER_URL, ServerUrls.normalize("   "))

        assertEquals(
            "ws://127.0.0.1:8787/ws/client",
            ServerUrls.webSocketUrl("http://127.0.0.1:8787/")
        )
        assertEquals(
            "wss://chat.example.com/ws/client",
            ServerUrls.webSocketUrl("https://chat.example.com/")
        )
        assertEquals(
            "ws://192.168.1.8:8787/ws/client",
            ServerUrls.webSocketUrl("192.168.1.8:8787")
        )

        assertEquals(
            "http://127.0.0.1:8787/api/media/up-1",
            ServerUrls.resolve("http://127.0.0.1:8787/", "/api/media/up-1")
        )
        assertEquals(
            "https://cdn.example.com/a.jpg",
            ServerUrls.resolve("http://127.0.0.1:8787", "https://cdn.example.com/a.jpg")
        )
        assertEquals(
            "https://chat.example.com",
            SessionPrefs.normalizeServerUrl("https://chat.example.com/")
        )
        assertEquals(
            "wss://chat.example.com/ws/client",
            SessionPrefs.webSocketUrlFor("https://chat.example.com/")
        )
        assertEquals(
            "https://demo-tunnel.ngrok-free.dev",
            ServerUrls.normalize("demo-tunnel.ngrok-free.dev")
        )
        assertEquals(
            "wss://demo-tunnel.ngrok-free.dev/ws/client",
            ServerUrls.webSocketUrl("demo-tunnel.ngrok-free.dev")
        )
    }

    @Test
    fun exposesCatchatSessionContractAndLegacyMigrationRule() {
        assertEquals("catchat_session", SessionPrefs.PREFS_NAME)
        assertEquals("clawchat_session", SessionPrefs.LEGACY_PREFS_NAME)
        assertEquals("catchat.db", CatChatDatabase.DB_NAME)
        assertEquals("clawchat_v2.db", CatChatDatabase.LEGACY_DB_NAME)
        assertTrue(
            SessionPrefs.shouldMigrateLegacySession(null, "legacy-token")
        )
        assertTrue(
            SessionPrefs.shouldMigrateLegacySession("  ", "legacy-token")
        )
        assertFalse(
            SessionPrefs.shouldMigrateLegacySession("new-token", "legacy-token")
        )
        assertFalse(SessionPrefs.shouldMigrateLegacySession(null, null))
        assertFalse(SessionPrefs.shouldMigrateLegacySession(null, "   "))
        assertEquals(
            "ws://10.0.2.2:8787/ws/client",
            ServerUrls.webSocketUrl(null)
        )
        assertEquals(
            "http://10.0.2.2:8787/api/health",
            ServerUrls.resolve(null, "/api/health")
        )
    }

    @Test
    fun outboxStateMachinePreservesNonceAcrossRetries() {
        val sending = MessageEntity(
            id = "local-1",
            conversationId = "c1",
            text = "hello",
            clientNonce = "fixed-nonce",
            sendStatus = OutboxState.SENDING
        )
        assertEquals(OutboxState.SENDING, sending.sendStatus)
        assertNotNull(sending.clientNonce)

        val failed = OutboxState.markFailed(sending)
        assertEquals(OutboxState.FAILED, failed.sendStatus)
        assertEquals("local-1", failed.id)
        assertEquals("fixed-nonce", failed.clientNonce)

        val retrying = OutboxState.prepareRetry(failed)
        assertEquals(OutboxState.SENDING, retrying.sendStatus)
        assertEquals("fixed-nonce", retrying.clientNonce)
        assertEquals("local-1", retrying.id)
        assertEquals("SENDING", retrying.sendStatus)

        val sent = OutboxState.markSent(retrying, "server-1", 12345L)
        assertEquals(OutboxState.SENT, sent.sendStatus)
        assertEquals("server-1", sent.serverId)
        assertEquals("local-1", sent.id)
        assertEquals("fixed-nonce", sent.clientNonce)
        assertEquals(12345L, sent.createdAt)

        // A new message gets a fresh nonce; an existing nonce is reused.
        val nonceA = OutboxState.newClientNonce()
        val nonceB = OutboxState.newClientNonce()
        assertNotEquals(nonceA, nonceB)
        assertEquals("existing", OutboxState.ensureClientNonce("existing"))
        assertNotNull(OutboxState.ensureClientNonce(null))
        assertTrue(OutboxState.ensureClientNonce("  ").isNotBlank())

        val fresh = OutboxState.markSending(
            sending.copy(clientNonce = null, sendStatus = OutboxState.FAILED)
        )
        assertEquals(OutboxState.SENDING, fresh.sendStatus)
        assertEquals("hello", OutboxState.previewText(sending))
        assertEquals(
            "[图片]",
            OutboxState.previewText(sending.copy(text = null, messageType = "image"))
        )
    }

    @Test
    fun previewTextHandlesRecalledMessagesConsistently() {
        assertEquals(
            "[消息已撤回]",
            ChatRepository.previewMessage(
                Message(id = "m1", type = "text", text = "secret", deleted = true)
            )
        )
        assertEquals(
            "[消息已撤回]",
            ChatRepository.previewMessage(
                Message(id = "m2", type = "image", text = null, deleted = true)
            )
        )
        assertEquals(
            "hello",
            ChatRepository.previewMessage(
                Message(id = "m3", type = "text", text = " hello ", deleted = false)
            )
        )
        assertEquals(
            "[图片]",
            ChatRepository.previewMessage(
                Message(id = "m4", type = "image", text = null, deleted = false)
            )
        )
        assertEquals(
            "[消息已撤回]",
            OutboxState.previewText(
                MessageEntity(
                    id = "e1",
                    messageType = "image",
                    text = "secret",
                    deletedOnServer = true
                )
            )
        )
        assertEquals(
            "[消息已撤回]",
            OutboxState.previewText(
                MessageEntity(
                    id = "e2",
                    messageType = "text",
                    text = null,
                    deletedOnServer = true
                )
            )
        )
    }

    @Test
    fun sanitizesGalleryFilenamesAndMimeTypes() {
        assertEquals("photo 1.png", MediaFileNames.sanitizeFilename("../../evil/photo 1.png"))
        assertEquals("a_b_c_.jpg", MediaFileNames.sanitizeFilename("a:b*c?.jpg"))
        assertEquals("catchat_image.jpg", MediaFileNames.sanitizeFilename(""))
        assertEquals("catchat_image.png", MediaFileNames.sanitizeFilename(null, "png"))
        assertEquals("name.jpg", MediaFileNames.sanitizeFilename("name"))
        assertEquals("normal.jpeg", MediaFileNames.sanitizeFilename(" normal.jpeg "))
        assertEquals("image/png", MediaFileNames.mimeTypeFor("PIC.PNG"))
        assertEquals("image/jpeg", MediaFileNames.mimeTypeFor("photo.webp_bad"))
        assertEquals("webp", MediaFileNames.extensionOf("album/cover.WEBP"))

        val longName = MediaFileNames.sanitizeFilename("x".repeat(400) + ".png")
        assertTrue(longName.length <= 120)
        assertTrue(longName.endsWith(".png"))
        assertFalse(longName.contains('/'))
        assertFalse(longName.contains(".."))

        val cacheName = MediaFileNames.cacheFilenameFor(
            "http://127.0.0.1:8787/api/media/up-1?token=abc",
            "jpg"
        )
        assertFalse(cacheName.contains('?'))
        assertFalse(cacheName.contains('/'))
        assertTrue(cacheName.isNotBlank())
    }
}
