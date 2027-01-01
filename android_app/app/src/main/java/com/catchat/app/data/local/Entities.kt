package com.catchat.app.data.local

import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

@Entity(tableName = "conversations")
data class ConversationEntity(
    @PrimaryKey val id: String,
    val type: String,
    val title: String? = null,
    val avatarUrl: String? = null,
    val unreadCount: Int = 0,
    val isPinned: Boolean = false,
    val lastMessagePreview: String? = null,
    val lastMessageAt: Long? = null,
    val membersJson: String = "[]",
    val settingsJson: String = "{}",
    val updatedAt: Long = 0L,
    val draftText: String = "",
    val draftUpdatedAt: Long = 0L,
    val kind: String = "normal",
    val worldPlaceId: String? = null,
    val archivedAt: Long? = null,
    val syncedMinCreatedAt: Long? = null,
    val syncedMinMessageId: String? = null,
    val syncedMaxCreatedAt: Long? = null,
    val syncedMaxMessageId: String? = null
)

@Entity(
    tableName = "messages",
    indices = [
        Index(value = ["conversationId", "createdAt", "id"]),
        Index(value = ["clientNonce"]),
        Index(value = ["serverId"])
    ]
)
data class MessageEntity(
    @PrimaryKey val id: String,
    val serverId: String? = null,
    val conversationId: String = "",
    val senderType: String = "user",
    val senderId: String = "",
    val senderName: String = "",
    val senderAvatarUrl: String? = null,
    val messageType: String = "text",
    val text: String? = null,
    val attachmentJson: String? = null,
    val localMediaPath: String? = null,
    val replyToId: String? = null,
    val mentionedBotIdsJson: String = "[]",
    val clientNonce: String? = null,
    val sendStatus: String = "SENT",
    val hiddenLocally: Boolean = false,
    val deletedOnServer: Boolean = false,
    val createdAt: Long = 0L,
    val cardJson: String? = null
)

@Entity(tableName = "bots")
data class BotEntity(
    @PrimaryKey val id: String,
    val accountId: String = "",
    val displayName: String = "",
    val bio: String = "",
    val enabled: Boolean = true,
    val online: Boolean = false,
    val avatarUrl: String? = null,
    val statusEmoji: String = "",
    val statusText: String = "",
    val statusUpdatedAt: Long? = null
)

@Entity(tableName = "users")
data class UserEntity(
    @PrimaryKey val id: String,
    val username: String = "",
    val displayName: String = "",
    val bio: String = "",
    val role: String = "user",
    val online: Boolean = false,
    val avatarUrl: String? = null
)

@Entity(
    tableName = "feed_posts",
    indices = [Index(value = ["createdAt", "id"])]
)
data class FeedPostEntity(
    @PrimaryKey val id: String,
    val authorType: String = "user",
    val authorId: String = "",
    val authorName: String = "",
    val authorAvatarUrl: String? = null,
    val content: String = "",
    val tagsJson: String = "[]",
    val attachmentsJson: String = "[]",
    val likeCount: Int = 0,
    val likedByMe: Boolean = false,
    val replyCount: Int = 0,
    val lastReplyAt: Long? = null,
    val createdAt: Long = 0L
)

@Entity(
    tableName = "feed_replies",
    indices = [Index(value = ["postId", "createdAt", "id"])]
)
data class FeedReplyEntity(
    @PrimaryKey val id: String,
    val postId: String = "",
    val authorType: String = "user",
    val authorId: String = "",
    val authorName: String = "",
    val authorAvatarUrl: String? = null,
    val parentReplyId: String? = null,
    val content: String = "",
    val attachmentsJson: String = "[]",
    val createdAt: Long = 0L
)

data class MessageCursor(
    val createdAt: Long,
    val id: String
)

data class ContiguousBounds(
    val syncedMinCreatedAt: Long? = null,
    val syncedMinMessageId: String? = null,
    val syncedMaxCreatedAt: Long? = null,
    val syncedMaxMessageId: String? = null
)
