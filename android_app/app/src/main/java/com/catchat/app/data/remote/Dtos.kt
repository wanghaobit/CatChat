package com.catchat.app.data.remote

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
    val avatarUrl: String? = null,
    val timezone: String = ""
) {
    val isAdmin: Boolean
        get() = role.equals("admin", ignoreCase = true)
}

@Serializable
data class BotProfile(
    val id: String = "",
    val type: String = "bot",
    val accountId: String = "",
    val displayName: String = "",
    val bio: String = "",
    val enabled: Boolean = true,
    val online: Boolean = false,
    val avatarUrl: String? = null,
    val profileSource: String = "config",
    val statusEmoji: String = "",
    val statusText: String = "",
    val statusUpdatedAt: Long? = null
)

@Serializable
data class ActorRef(
    val id: String = "",
    val type: String = "user",
    val displayName: String = "",
    val avatarUrl: String? = null,
    val online: Boolean = false,
    val bio: String = "",
    val statusEmoji: String = "",
    val statusText: String = "",
    val statusUpdatedAt: Long? = null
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
    val card: CardPayload? = null,
    val clientNonce: String? = null,
    val deleted: Boolean = false,
    val deletedAt: Long? = null,
    val createdAt: Long = 0L
)

@Serializable
data class CardOption(
    val id: String = "",
    val label: String = ""
)

@Serializable
data class CardChecklistItem(
    val id: String = "",
    val text: String = "",
    val checked: Boolean = false
)

@Serializable
data class CardComparisonColumn(
    val name: String = "",
    val badge: String = "",
    val highlights: List<String> = emptyList(),
    val pros: String = "",
    val cons: String = "",
    val note: String = ""
)

@Serializable
data class CardState(
    val totalVoters: Int = 0,
    val counts: Map<String, Int> = emptyMap(),
    val mySelections: List<String> = emptyList(),
    val checkedIds: List<String> = emptyList()
)

@Serializable
data class CardPayload(
    val cardType: String = "",
    val title: String = "",
    val description: String = "",
    val subtitle: String = "",
    val multiSelect: Boolean = false,
    val options: List<CardOption> = emptyList(),
    val items: List<CardChecklistItem> = emptyList(),
    val columns: List<CardComparisonColumn> = emptyList(),
    val state: CardState? = null
)

@Serializable
data class CardActionRequest(
    val action: String? = null,
    val optionId: String? = null,
    val itemId: String? = null
)

@Serializable
data class CardActionResponse(
    val messageId: String = "",
    val conversationId: String = "",
    val card: CardPayload? = null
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
    val avatarUrl: String? = null,
    val statusEmoji: String = "",
    val statusText: String = "",
    val statusUpdatedAt: Long? = null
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
    val kind: String = "normal",
    val title: String? = null,
    val worldPlaceId: String? = null,
    val archivedAt: Long? = null,
    val closingAt: Long? = null,
    val closingReason: String? = null,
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
    val mentionedBotIds: List<String> = emptyList(),
    val mentionedUserIds: List<String> = emptyList(),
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
    val mentionedBotIds: List<String> = emptyList(),
    val mentionedUserIds: List<String> = emptyList(),
    val createdAt: Long = 0L
)

@Serializable
data class FeedNotification(
    val id: String = "",
    val kind: String = "",
    val actor: ActorRef = ActorRef(),
    val postId: String = "",
    val replyId: String? = null,
    val preview: String = "",
    val read: Boolean = false,
    val readAt: Long? = null,
    val createdAt: Long = 0L
)

@Serializable
data class FeedNotificationsResponse(
    val notifications: List<FeedNotification> = emptyList(),
    val unreadCount: Int = 0,
    val hasMore: Boolean = false
)

@Serializable
data class UnreadCountResponse(
    val unreadCount: Int = 0
)

@Serializable
data class MarkReadRequest(
    val all: Boolean = false,
    val ids: List<String> = emptyList()
)

@Serializable
data class MarkReadResponse(
    val ok: Boolean = false,
    val unreadCount: Int = 0
)

@Serializable
data class ProfileStats(
    val feedPostCount: Int = 0
)

@Serializable
data class ProfileDetail(
    val id: String = "",
    val type: String = "user",
    val username: String? = null,
    val accountId: String? = null,
    val displayName: String = "",
    val bio: String = "",
    val role: String? = null,
    val enabled: Boolean? = null,
    val online: Boolean = false,
    val avatarUrl: String? = null,
    val timezone: String = "",
    val profileSource: String = "config",
    val statusEmoji: String = "",
    val statusText: String = "",
    val statusUpdatedAt: Long? = null
)

@Serializable
data class ProfileResponse(
    val profile: ProfileDetail = ProfileDetail(),
    val stats: ProfileStats = ProfileStats(),
    val canEditProfile: Boolean = false,
    val canAdminConfigureBot: Boolean = false,
    val directConversationId: String? = null
)

@Serializable
data class SlashCommandDescriptor(
    val command: String = "",
    val title: String = "",
    val description: String = "",
    val usage: String = "",
    val source: String = "builtin",
    val adminOnly: Boolean = false,
    val requiresConfirm: Boolean = false,
    val skillSlug: String? = null
)

@Serializable
data class SlashCommandsResponse(
    val botId: String = "",
    val botDisplayName: String = "",
    val fallback: Boolean = false,
    val commands: List<SlashCommandDescriptor> = emptyList()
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
    val avatarUploadId: String? = null,
    val timezone: String? = null
)

@Serializable
data class UpdateMeRequest(
    val displayName: String? = null,
    val bio: String? = null,
    val avatarUploadId: String? = null,
    val timezone: String? = null
)

@Serializable
data class UpdateAvatarRequest(
    val avatarUploadId: String
)

@Serializable
data class AdminUpdateBotRequest(
    val displayName: String? = null,
    val bio: String? = null,
    val avatarUploadId: String? = null
)

@Serializable
data class SlashCommandRequest(
    val command: String,
    val targetBotId: String? = null
)

@Serializable
data class SlashCommandReceipt(
    val ok: Boolean = false,
    val ephemeral: Boolean = true,
    val botId: String = "",
    val botAccountId: String = "",
    val botDisplayName: String = "",
    val command: String = "",
    val title: String = "",
    val message: String = "",
    val requiresConfirmation: Boolean = false,
    val confirmCommand: String? = null,
    val confirmToken: String? = null,
    val expiresInSeconds: Int = 0,
    val data: JsonElement? = null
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
data class MessageDeletionItem(
    val messageId: String = "",
    val conversationId: String = "",
    val deletedAt: Long = 0L,
    val deletedByType: String? = null,
    val deletedById: String? = null
)

@Serializable
data class MessageDeletionsResponse(
    val serverNow: Long = 0L,
    val deletions: List<MessageDeletionItem> = emptyList(),
    val hasMore: Boolean = false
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
    val uploadIds: List<String> = emptyList(),
    val mentionedBotIds: List<String> = emptyList(),
    val mentionedUserIds: List<String> = emptyList()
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
    val uploadIds: List<String> = emptyList(),
    val mentionedBotIds: List<String> = emptyList(),
    val mentionedUserIds: List<String> = emptyList()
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
// Runtime configuration / admin LLM DTOs
// ---------------------------------------------------------------------------
@Serializable
data class ProviderConfigView(
    val baseUrl: String = "",
    val defaultModel: String = "",
    val apiKeyConfigured: Boolean = false,
    val apiKeyMasked: String? = null
)

@Serializable
data class LlmConfigView(
    val provider: String = "",
    val baseUrl: String = "",
    val model: String = "",
    val triageModel: String = "",
    val contextWindowTokens: Int? = null,
    val highWatermarkRatio: Double? = null,
    val lowWatermarkRatio: Double? = null,
    val maxToolIterations: Int? = null,
    val apiKeyConfigured: Boolean = false,
    val apiKeyMasked: String? = null
)

@Serializable
data class SocialDriveView(
    val groupReplyThreshold: Int = 0,
    val feedReplyThreshold: Int = 0,
    val turnContinuationDrive: Int = 0,
    val proactiveFeedPostDrive: Int = 0,
    val proactiveDmDrive: Int = 0
)

@Serializable
data class HeartbeatConfigView(
    val enabled: Boolean = false,
    val minIntervalMinutes: Int = 60,
    val maxIntervalMinutes: Int = 240,
    val quietHoursStart: String = "",
    val quietHoursEnd: String = "",
    val maxDailyProactivePosts: Int = 0,
    val maxDailyProactiveDms: Int = 0
)

@Serializable
data class RuntimeBotConfigView(
    val id: String = "",
    val accountId: String = "",
    val displayName: String = "",
    val enableShell: Boolean = false,
    val enableWeb: Boolean = true,
    val useCustomLlm: Boolean = false,
    val resolvedLlm: LlmConfigView = LlmConfigView(),
    val llmOverride: LlmConfigView = LlmConfigView(),
    val social: SocialDriveView = SocialDriveView(),
    val heartbeat: HeartbeatConfigView = HeartbeatConfigView()
)

@Serializable
data class RuntimeGlobalConfigDto(
    val timezone: String = "",
    val worldStateEnabled: Boolean? = null,
    val worldFallbackEnabled: Boolean? = null,
    val worldEventExtractEnabled: Boolean? = null
)

@Serializable
data class RuntimeConfigView(
    val timezone: String = "",
    val global: RuntimeGlobalConfigDto = RuntimeGlobalConfigDto(),
    val providers: Map<String, ProviderConfigView> = emptyMap(),
    val defaultLlm: LlmConfigView = LlmConfigView(),
    val bots: List<RuntimeBotConfigView> = emptyList()
)

@Serializable
data class TestLlmResponse(
    val ok: Boolean = false,
    val latencyMs: Long = 0L,
    val model: String = "",
    val message: String = ""
)

@Serializable
data class ProviderConfigUpdate(
    val baseUrl: String? = null,
    val defaultModel: String? = null,
    val apiKey: String? = null
)

@Serializable
data class LlmConfigUpdate(
    val provider: String? = null,
    val baseUrl: String? = null,
    val apiKey: String? = null,
    val model: String? = null,
    val triageModel: String? = null,
    val contextWindowTokens: Int? = null,
    val highWatermarkRatio: Double? = null,
    val lowWatermarkRatio: Double? = null,
    val maxToolIterations: Int? = null
)

@Serializable
data class UpdateGlobalRuntimeRequest(
    val timezone: String? = null,
    val providers: Map<String, ProviderConfigUpdate>? = null,
    val defaultLlm: LlmConfigUpdate? = null,
    val worldStateEnabled: Boolean? = null,
    val worldFallbackEnabled: Boolean? = null,
    val worldEventExtractEnabled: Boolean? = null
)

@Serializable
data class UpdateBotRuntimeRequest(
    val useCustomLlm: Boolean? = null,
    val llmOverride: LlmConfigUpdate? = null,
    val social: SocialDriveView? = null,
    val heartbeat: HeartbeatConfigView? = null,
    val enableShell: Boolean? = null,
    val enableWeb: Boolean? = null,
    val timezone: String? = null
)

@Serializable
data class TestLlmRequest(
    val provider: String? = null,
    val baseUrl: String? = null,
    val apiKey: String? = null,
    val model: String? = null,
    val fallbackBotId: String? = null
)

// ---------------------------------------------------------------------------
// WebSocket frames
// ---------------------------------------------------------------------------
@Serializable
data class WorldNearbyActor(
    val actorType: String = "",
    val actorId: String = "",
    val displayName: String = "",
    val activity: String = "",
    val sceneId: String? = null,
    val sceneActivity: String? = null,
    val confidence: String = ""
)

@Serializable
data class WorldSceneMember(
    val actorType: String = "",
    val actorId: String = "",
    val displayName: String = ""
)

@Serializable
data class WorldNearbyScene(
    val id: String = "",
    val activity: String = "",
    val members: List<WorldSceneMember> = emptyList()
)

@Serializable
data class WorldSceneView(
    val id: String = "",
    val mode: String = "physical",
    val location: String = "",
    val activity: String = "",
    val tier: String = "activity",
    val companions: List<WorldSceneMember> = emptyList()
)

@Serializable
data class WorldSelfState(
    val location: String = "",
    val activity: String = "",
    val placeId: String? = null,
    val movementState: String = "unknown",
    val destinationLocation: String? = null
)

@Serializable
data class WorldObservableEvent(
    val id: String = "",
    val placeId: String = "",
    val actorType: String = "bot",
    val actorId: String = "",
    val actorName: String = "",
    val targets: List<WorldSceneMember> = emptyList(),
    val description: String = "",
    val kind: String = "ongoing",
    val createdAt: Long = 0L,
    val expiresAt: Long = 0L
)

@Serializable
data class WorldUserView(
    val enabled: Boolean = false,
    val self: WorldSelfState? = null,
    val location: String = "",
    val placeId: String? = null,
    val activity: String = "",
    val movementState: String = "unknown",
    val destinationLocation: String? = null,
    val physicalScene: WorldSceneView? = null,
    val virtualScene: WorldSceneView? = null,
    val physicalCompanions: List<WorldSceneMember> = emptyList(),
    val virtualCompanions: List<WorldSceneMember> = emptyList(),
    val nearbyActors: List<WorldNearbyActor> = emptyList(),
    val nearbyScenes: List<WorldNearbyScene> = emptyList(),
    val observableEvents: List<WorldObservableEvent> = emptyList(),
    val recentPlaces: List<String> = emptyList(),
    val nowMs: Long = 0L,
    val destinationPlaceId: String? = null,
    val scene: WorldSceneView? = null
)

@Serializable
data class UpdateUserWorldRequest(
    val action: String = "present",
    val location: String? = null,
    val activity: String? = null,
    val destination: String? = null,
    val ttlMinutes: Int? = null
)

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
    val user: UserProfile? = null,
    val time: Long? = null,
    val message: Message? = null,
    val conversation: Conversation? = null,
    val conversationId: String? = null,
    val reason: String? = null,
    val archivedAt: Long? = null,
    val closeAt: Long? = null,
    val graceSeconds: Int? = null,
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
    val replyId: String? = null,
    val card: CardPayload? = null,
    val actor: ActorRef? = null,
    val notification: FeedNotification? = null,
    val unreadCount: Int? = null,
    val statusSource: String? = null,
    val view: WorldUserView? = null
)

@Serializable
data class BotUpdated(val bot: BotProfile = BotProfile())

@Serializable
data class UserUpdated(val user: UserProfile = UserProfile())
