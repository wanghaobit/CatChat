package com.catchat.app.data.repo

import com.catchat.app.data.local.MessageEntity
import java.util.UUID

/** Pure Outbox state-machine helpers shared by ChatRepository and JVM tests. */
object OutboxState {
    const val SENDING = "SENDING"
    const val SENT = "SENT"
    const val FAILED = "FAILED"

    fun newClientNonce(): String = UUID.randomUUID().toString()

    fun ensureClientNonce(existing: String?): String =
        existing?.takeIf { it.isNotBlank() } ?: newClientNonce()

    fun markSending(message: MessageEntity): MessageEntity =
        message.copy(sendStatus = SENDING)

    fun markFailed(message: MessageEntity): MessageEntity =
        message.copy(sendStatus = FAILED)

    fun markSent(
        message: MessageEntity,
        serverId: String,
        createdAt: Long
    ): MessageEntity = message.copy(
        serverId = serverId,
        sendStatus = SENT,
        createdAt = createdAt
    )

    /** Re-queues a failed message while reusing its original clientNonce. */
    fun prepareRetry(message: MessageEntity): MessageEntity = message.copy(
        sendStatus = SENDING,
        clientNonce = ensureClientNonce(message.clientNonce)
    )

    fun previewText(message: MessageEntity): String {
        if (message.deletedOnServer) return "[消息已撤回]"
        if (message.messageType == "file") return "[文件]"
        if (message.messageType == "audio") return "[语音]"
        val text = message.text?.trim().orEmpty()
        return when {
            text.isNotEmpty() -> text
            message.messageType == "image" -> "[图片]"
            else -> ""
        }
    }
}

object UnreadPolicy {
    fun isFromMe(message: MessageEntity, currentUserId: String?): Boolean =
        message.senderType == "user" && message.senderId == currentUserId

    fun shouldIncrementUnread(
        existing: MessageEntity?,
        merged: MessageEntity,
        currentUserId: String?,
        conversationIsActive: Boolean,
        incrementUnreadIfNew: Boolean = true
    ): Boolean {
        val isFromMe = isFromMe(merged, currentUserId)
        return incrementUnreadIfNew &&
            existing == null &&
            !isFromMe &&
            !conversationIsActive &&
            !merged.deletedOnServer
    }
}
