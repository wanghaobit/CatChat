package com.clawchat.v2.data.remote

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement

val AppJson: Json = Json {
    ignoreUnknownKeys = true
    encodeDefaults = true
    explicitNulls = false
    coerceInputValues = true
    isLenient = true
}

// ---------------------------------------------------------------------------
// Common core objects
// ---------------------------------------------------------------------------
@Serializable
data class ErrorDetail(
    val code: String = "UNKNOWN",
    val message: String = "",
    val details: JsonElement? = null
)

@Serializable
data class ErrorResponse(
    val error: ErrorDetail = ErrorDetail()
)

@Serializable
data class HealthResponse(
    val ok: Boolean = false,
    val service: String = "",
    val version: String = "",
    val time: Long = 0L
)

@Serializable
data class LoginRequest(
    val username: String,
    val password: String
)

@Serializable
data class UserProfile(
    val id: String = "",
    val type: String = "user",
    val username: String? = null,
    val displayName: String = "",
    val bio: String = "",
    val role: String = "user",
    val online: Boolean = false,
    val avatarUrl: String? = null
)

@Serializable
data class BotProfile(
    val id: String = "",
    val type: String = "bot",
    val accountId: String = "",
    val displayName: String = "",
    val bio: String = "",
    val enabled: Boolean = true,
    val online: Boolean = false,
    val avatarUrl: String? = null
)

@Serializable
data class ActorRef(
    val id: String = "",
    val type: String = "user",
    val displayName: String = "",
    val avatarUrl: String? = null,
    val online: Boolean = false,
    val bio: String = ""
)

@Serializable
data class Attachment(
    val id: String = "",
    val kind: String = "file",
    val filename: String = "",
    val mimeType: String = "",
    val sizeBytes: Long = 0L,
    val width: Int? = null,
    val height: Int? = null,
    val url: String = ""
)

@Serializable
data class Message(
    val id: String = "",
    val conversationId: String = "",
    val senderType: String = "user",
    val sender: ActorRef = ActorRef(),
    val type: String = "text",
    val text: String? = null,
    val attachment: Attachment? = null,
    val replyToId: String? = null,
    val mentionedBotIds: List<String> = emptyList(),
    val clientNonce: String? = null,
    val deleted: Boolean = false,
    val deletedAt: Long? = null,
    val createdAt: Long = 0L
)

@Serializable
data class ConversationSettings(
    val autonomyEnabled: Boolean = true,
    val emergencyMaxBotStreak: Int = 15
)

@Serializable
data class MemberProfile(
    val id: String = "",
    val type: String = "user",
    val username: String? = null,
    val displayName: String = "",
    val bio: String = "",
    val role: String? = null,
    val accountId: String? = null,
    val enabled: Boolean? = null,
    val online: Boolean = false,
    val avatarUrl: String? = null
)

@Serializable
data class ConversationMember(
    val type: String = "user",
    val role: String = "member",
    val profile: MemberProfile = MemberProfile()
)

@Serializable
data class Conversation(
    val id: String = "",
    val type: String = "direct",
    val title: String? = null,
    val avatarUrl: String? = null,
    val createdAt: Long = 0L,
    val updatedAt: Long = 0L,
    val settings: ConversationSettings = ConversationSettings(),
    val members: List<ConversationMember> = emptyList(),
    val lastMessage: Message? = null
)

@Serializable
data class FeedPost(
    val id: String = "",
    val authorType: String = "user",
    val author: ActorRef = ActorRef(),
    val content: String = "",
    val tags: List<String> = emptyList(),
    val attachments: List<Attachment> = emptyList(),
    val likeCount: Int = 0,
    val likedByMe: Boolean = false,
    val replyCount: Int = 0,
    val lastReplyAt: Long? = null,
    val createdAt: Long = 0L
)

@Serializable
data class FeedReply(
    val id: String = "",
    val postId: String = "",
    val authorType: String = "user",
    val author: ActorRef = ActorRef(),
    val parentReplyId: String? = null,
    val content: String = "",
    val attachments: List<Attachment> = emptyList(),
    val createdAt: Long = 0L
)

// ---------------------------------------------------------------------------
// REST request / response envelopes
// ---------------------------------------------------------------------------
@Serializable
data class LoginResponse(
    val accessToken: String = "",
    val user: UserProfile = UserProfile()
)

@Serializable
data class UserEnvelope(
    val user: UserProfile = UserProfile()
)

@Serializable
data class UsersEnvelope(
    val users: List<UserProfile> = emptyList()
)

@Serializable
data class BotEnvelope(
    val bot: BotProfile = BotProfile()
)

@Serializable
data class BotsEnvelope(
    val bots: List<BotProfile> = emptyList()
)

@Serializable
data class CreateUserRequest(
    val username: String,
    val displayName: String,
    val password: String
)

@Serializable
data class CreateBotRequest(
    val accountId: String,
    val displayName: String,
    val bio: String = ""
)

@Serializable
data class CreateBotResponse(
    val bot: BotProfile = BotProfile(),
    val token: String = ""
)

@Serializable
data class UpdateProfileRequest(
    val displayName: String? = null,
    val bio: String? = null,
    val avatarUploadId: String? = null
)

@Serializable
data class UpdateAvatarRequest(
    val avatarUploadId: String
)

@Serializable
data class CreateConversationRequest(
    val type: String,
    val title: String? = null,
    val userIds: List<String>? = null,
    val botIds: List<String> = emptyList()
)

@Serializable
data class ConversationEnvelope(
    val conversation: Conversation = Conversation()
)

@Serializable
data class ConversationsEnvelope(
    val conversations: List<Conversation> = emptyList()
)

@Serializable
data class UpdateConversationRequest(
    val title: String? = null,
    val avatarUploadId: String? = null
)

@Serializable
data class AddMembersRequest(
    val userIds: List<String>? = null,
    val botIds: List<String>? = null
)

@Serializable
data class ConversationSettingsEnvelope(
    val settings: ConversationSettings = ConversationSettings()
)

@Serializable
data class UpdateConversationSettingsRequest(
    val autonomyEnabled: Boolean? = null,
    val emergencyMaxBotStreak: Int? = null
)

@Serializable
data class SendMessageRequest(
    val type: String = "text",
    val text: String? = null,
    val uploadId: String? = null,
    val replyToId: String? = null,
    val mentionedBotIds: List<String> = emptyList(),
    val clientNonce: String? = null
)

@Serializable
data class MessageEnvelope(
    val message: Message = Message()
)

@Serializable
data class MessagesEnvelope(
    val messages: List<Message> = emptyList(),
    val hasMore: Boolean = false
)

@Serializable
data class DeleteMessageResponse(
    val messageId: String = "",
    val deletedAt: Long = 0L
)

@Serializable
data class UploadEnvelope(
    val upload: Attachment = Attachment()
)

@Serializable
data class FeedPostEnvelope(
    val post: FeedPost = FeedPost()
)

@Serializable
data class FeedPostsEnvelope(
    val posts: List<FeedPost> = emptyList(),
    val hasMore: Boolean = false
)

@Serializable
data class FeedPostDetailEnvelope(
    val post: FeedPost = FeedPost(),
    val replies: List<FeedReply> = emptyList()
)

@Serializable
data class CreateFeedPostRequest(
    val content: String = "",
    val tags: List<String> = emptyList(),
    val uploadIds: List<String> = emptyList()
)

@Serializable
data class DeleteFeedPostResponse(
    val postId: String = "",
    val deleted: Boolean = true
)

@Serializable
data class LikeResponse(
    val postId: String = "",
    val likeCount: Int = 0,
    val likedByMe: Boolean = false
)

@Serializable
data class CreateFeedReplyRequest(
    val content: String = "",
    val parentReplyId: String? = null,
    val uploadIds: List<String> = emptyList()
)

@Serializable
data class FeedReplyEnvelope(
    val reply: FeedReply = FeedReply()
)

@Serializable
data class FeedRepliesEnvelope(
    val replies: List<FeedReply> = emptyList()
)

@Serializable
data class DeleteFeedReplyResponse(
    val replyId: String = "",
    val deleted: Boolean = true
)

// ---------------------------------------------------------------------------
// WebSocket frames
// ---------------------------------------------------------------------------
@Serializable
data class WsAuthRequest(
    val type: String = "auth",
    val token: String = ""
)

@Serializable
data class WsPingRequest(
    val type: String = "ping"
)

@Serializable
data class WsEvent(
    val type: String = "",
    val token: String? = null,
    val userId: String? = null,
    val bot: BotProfile? = null,
    val time: Long? = null,
    val message: Message? = null,
    val conversation: Conversation? = null,
    val conversationId: String? = null,
    val messageId: String? = null,
    val deletedAt: Long? = null,
    val actorType: String? = null,
    val actorId: String? = null,
    val displayName: String? = null,
    val isTyping: Boolean? = null,
    val botId: String? = null,
    val online: Boolean? = null,
    val post: FeedPost? = null,
    val postId: String? = null,
    val reply: FeedReply? = null,
    val likeCount: Int? = null,
    val liked: Boolean? = null,
    val itemType: String? = null,
    val replyId: String? = null
)
