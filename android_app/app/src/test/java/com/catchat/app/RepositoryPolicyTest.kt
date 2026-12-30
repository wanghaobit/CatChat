package com.catchat.app

import com.catchat.app.data.local.MAX_MESSAGE_CURSOR_SQL
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.remote.isActiveSocket
import com.catchat.app.data.repo.UnreadPolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RepositoryPolicyTest {
    private fun message(
        senderType: String = "user",
        senderId: String = "u-2",
        deletedOnServer: Boolean = false
    ) = MessageEntity(
        id = "m1",
        conversationId = "c1",
        senderType = senderType,
        senderId = senderId,
        text = "hello",
        deletedOnServer = deletedOnServer
    )

    @Test
    fun unreadIncrementsOnlyForNewMessagesFromOthersInInactiveConversation() {
        val other = message()
        // New message from another human in group (senderType user, different id).
        assertTrue(
            UnreadPolicy.shouldIncrementUnread(
                existing = null,
                merged = other,
                currentUserId = "u-1",
                conversationIsActive = false,
                incrementUnreadIfNew = true
            )
        )
        // New message from a bot also counts.
        assertTrue(
            UnreadPolicy.shouldIncrementUnread(
                existing = null,
                merged = message(senderType = "bot", senderId = "bot-1"),
                currentUserId = "u-1",
                conversationIsActive = false
            )
        )
        // Existing messages (refreshConversations/upsert lastMessage) never
        // increment unread again.
        assertFalse(
            UnreadPolicy.shouldIncrementUnread(
                existing = other,
                merged = other,
                currentUserId = "u-1",
                conversationIsActive = false
            )
        )
        // Own message never unread.
        assertFalse(
            UnreadPolicy.shouldIncrementUnread(
                existing = null,
                merged = message(senderId = "u-1"),
                currentUserId = "u-1",
                conversationIsActive = false
            )
        )
        // Active open conversation doesn't increment.
        assertFalse(
            UnreadPolicy.shouldIncrementUnread(
                existing = null,
                merged = other,
                currentUserId = "u-1",
                conversationIsActive = true
            )
        )
        // History catch-up can explicitly suppress unread accounting.
        assertFalse(
            UnreadPolicy.shouldIncrementUnread(
                existing = null,
                merged = other,
                currentUserId = "u-1",
                conversationIsActive = false,
                incrementUnreadIfNew = false
            )
        )
        // Deleted messages don't increment.
        assertFalse(
            UnreadPolicy.shouldIncrementUnread(
                existing = null,
                merged = message(deletedOnServer = true),
                currentUserId = "u-1",
                conversationIsActive = false
            )
        )
        assertTrue(UnreadPolicy.isFromMe(message(senderId = "u-1"), "u-1"))
        assertFalse(UnreadPolicy.isFromMe(message(senderId = "u-2"), "u-1"))
    }

    @Test
    fun maxMessageCursorOnlyUsesAcknowledgedServerMessages() {
        assertTrue(MAX_MESSAGE_CURSOR_SQL.contains("serverId AS id"))
        assertTrue(MAX_MESSAGE_CURSOR_SQL.contains("sendStatus = 'SENT'"))
        assertTrue(MAX_MESSAGE_CURSOR_SQL.contains("serverId IS NOT NULL"))
        assertTrue(MAX_MESSAGE_CURSOR_SQL.contains("ORDER BY createdAt DESC, serverId DESC"))
        assertFalse(MAX_MESSAGE_CURSOR_SQL.contains("ORDER BY createdAt DESC, id DESC"))
        assertFalse(MAX_MESSAGE_CURSOR_SQL.contains("clientNonce"))
        assertEquals(
            "SELECT createdAt, serverId AS id FROM messages " +
                "WHERE conversationId = :conversationId " +
                "AND sendStatus = 'SENT' AND serverId IS NOT NULL " +
                "ORDER BY createdAt DESC, serverId DESC LIMIT 1",
            MAX_MESSAGE_CURSOR_SQL
        )
    }

    @Test
    fun staleSocketCallbacksAreIgnored() {
        val oldSocket = Any()
        val newSocket = Any()
        assertTrue(isActiveSocket(false, newSocket, newSocket))
        assertFalse(isActiveSocket(false, newSocket, oldSocket))
        assertFalse(isActiveSocket(false, null, oldSocket))
        assertFalse(isActiveSocket(true, newSocket, newSocket))
    }
}
