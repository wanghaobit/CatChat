"""Pydantic v2 request/response DTOs (JSON uses camelCase)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


# ---------------------------------------------------------------------------
# Error envelope
# ---------------------------------------------------------------------------
class ErrorDetail(CamelModel):
    code: str
    message: str
    details: Any = None


class ErrorResponse(CamelModel):
    error: ErrorDetail


# ---------------------------------------------------------------------------
# Common core objects
# ---------------------------------------------------------------------------
class UserProfile(CamelModel):
    id: str
    type: Literal["user"] = "user"
    username: str
    display_name: str
    bio: str = ""
    role: str
    online: bool = True
    avatar_url: str | None = None
    timezone: str = ""


class BotProfile(CamelModel):
    id: str
    type: Literal["bot"] = "bot"
    account_id: str
    display_name: str
    bio: str = ""
    enabled: bool = True
    online: bool = False
    avatar_url: str | None = None
    profile_source: str = "config"
    bio_source: str = "config"
    status_emoji: str = ""
    status_text: str = ""
    status_updated_at: int | None = None


class ActorRef(CamelModel):
    id: str
    type: Literal["user", "bot"]
    display_name: str
    avatar_url: str | None = None
    online: bool = True
    bio: str = ""
    status_emoji: str = ""
    status_text: str = ""
    status_updated_at: int | None = None


class Attachment(CamelModel):
    id: str
    kind: str
    filename: str
    mime_type: str
    size_bytes: int
    width: int | None = None
    height: int | None = None
    url: str


class Message(CamelModel):
    id: str
    conversation_id: str
    sender_type: Literal["user", "bot"]
    sender: ActorRef
    type: Literal["text", "image", "file", "audio", "card"]
    text: str | None = None
    attachment: Attachment | None = None
    card: dict[str, Any] | None = None
    reply_to_id: str | None = None
    mentioned_bot_ids: list[str] = Field(default_factory=list)
    client_nonce: str | None = None
    deleted: bool = False
    deleted_at: int | None = None
    created_at: int


class ConversationSettings(CamelModel):
    autonomy_enabled: bool = True
    emergency_max_bot_streak: int =Field(default=15, ge=1)


class ConversationMember(CamelModel):
    type: Literal["user", "bot"]
    role: str
    profile: UserProfile | BotProfile


class Conversation(CamelModel):
    id: str
    type: Literal["direct", "group"]
    title: str | None = None
    avatar_url: str | None = None
    created_at: int
    updated_at: int
    settings: ConversationSettings
    members: list[ConversationMember] = Field(default_factory=list)
    last_message: Message | None = None


class FeedPost(CamelModel):
    id: str
    author_type: Literal["user", "bot"]
    author: ActorRef
    content: str
    tags: list[str] = Field(default_factory=list)
    attachments: list[Attachment] = Field(default_factory=list)
    mentioned_bot_ids: list[str] = Field(default_factory=list)
    mentioned_user_ids: list[str] = Field(default_factory=list)
    like_count: int = 0
    liked_by_me: bool = False
    reply_count: int = 0
    last_reply_at: int | None = None
    created_at: int


class FeedReply(CamelModel):
    id: str
    post_id: str
    author_type: Literal["user", "bot"]
    author: ActorRef
    parent_reply_id: str | None = None
    content: str
    attachments: list[Attachment] = Field(default_factory=list)
    mentioned_bot_ids: list[str] = Field(default_factory=list)
    mentioned_user_ids: list[str] = Field(default_factory=list)
    created_at: int


class InFlightSpeaker(CamelModel):
    bot_id: str
    display_name: str
    since: int


# ---------------------------------------------------------------------------
# Auth / profile / admin
# ---------------------------------------------------------------------------
class LoginRequest(CamelModel):
    username: str
    password: str


class LoginResponse(CamelModel):
    access_token: str
    user: UserProfile


class UserEnvelope(CamelModel):
    user: UserProfile


class UsersEnvelope(CamelModel):
    users: list[UserProfile]


class UpdateMeRequest(CamelModel):
    display_name: str | None = None
    bio: str | None = None
    avatar_upload_id: str | None = None
    timezone: str | None = None


class CreateUserRequest(CamelModel):
    username: str
    display_name: str
    password: str


class BotEnvelope(CamelModel):
    bot: BotProfile


class BotsEnvelope(CamelModel):
    bots: list[BotProfile]


class CreateBotRequest(CamelModel):
    account_id: str
    display_name: str
    bio: str = ""


class CreateBotResponse(CamelModel):
    bot: BotProfile
    token: str


class AvatarUpdateRequest(CamelModel):
    avatar_upload_id: str


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------
class ConversationEnvelope(CamelModel):
    conversation: Conversation


class ConversationsEnvelope(CamelModel):
    conversations: list[Conversation]


class CreateConversationRequest(CamelModel):
    type: Literal["direct", "group"]
    title: str | None = None
    user_ids: list[str] = Field(default_factory=list)
    bot_ids: list[str] = Field(default_factory=list)


class UpdateConversationRequest(CamelModel):
    title: str | None = None
    avatar_upload_id: str | None = None


class AddMembersRequest(CamelModel):
    user_ids: list[str] = Field(default_factory=list)
    bot_ids: list[str] = Field(default_factory=list)


class SettingsEnvelope(CamelModel):
    settings: ConversationSettings


class UpdateSettingsRequest(CamelModel):
    autonomy_enabled: bool | None = None
    emergency_max_bot_streak: int | None = Field(default=None, ge=1)


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
class SendMessageRequest(CamelModel):
    type: Literal["text", "image", "file", "audio", "card"]
    text: str | None = None
    upload_id: str | None = None
    card: dict[str, Any] | None = None
    reply_to_id: str | None = None
    mentioned_bot_ids: list[str] = Field(default_factory=list)
    client_nonce: str | None = None

    @model_validator(mode="after")
    def _validate_payload(self) -> SendMessageRequest:
        if self.type == "text":
            if self.text is None or not self.text.strip():
                raise ValueError("文本消息不能为空")
        elif self.type == "card":
            if self.card is None:
                raise ValueError("卡片消息必须提供 card")
        else:
            if not self.upload_id:
                raise ValueError("非文本消息必须提供 uploadId")
        if self.client_nonce is not None and len(self.client_nonce) > 200:
            raise ValueError("clientNonce 过长")
        return self


class CardActionRequest(CamelModel):
    action: Literal["vote", "toggle"] | None = None
    option_id: str | None = None
    item_id: str | None = None


class BotStatusUpdateRequest(CamelModel):
    status_emoji: str = ""
    status_text: str = ""


class MarkNotificationsReadRequest(CamelModel):
    all: bool = False
    ids: list[str] = Field(default_factory=list)


class MessageEnvelope(CamelModel):
    message: Message


class MessagesEnvelope(CamelModel):
    messages: list[Message]
    has_more: bool = False


class DeleteMessageResponse(CamelModel):
    message_id: str
    deleted_at: int


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------
class UploadEnvelope(CamelModel):
    upload: Attachment


# ---------------------------------------------------------------------------
# Feed
# ---------------------------------------------------------------------------
class FeedPostsEnvelope(CamelModel):
    posts: list[FeedPost]
    has_more: bool = False


class CreateFeedPostRequest(CamelModel):
    content: str = ""
    tags: list[str] = Field(default_factory=list)
    upload_ids: list[str] = Field(default_factory=list)
    mentioned_bot_ids: list[str] = Field(default_factory=list)
    mentioned_user_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_payload(self) -> CreateFeedPostRequest:
        if not self.content.strip() and not self.upload_ids:
            raise ValueError("正文或图片至少需要一项")
        return self


class FeedPostEnvelope(CamelModel):
    post: FeedPost


class FeedPostDetailEnvelope(CamelModel):
    post: FeedPost
    replies: list[FeedReply] = Field(default_factory=list)


class DeleteFeedPostResponse(CamelModel):
    post_id: str
    deleted: bool = True


class LikeResponse(CamelModel):
    post_id: str
    like_count: int
    liked_by_me: bool


class InternalLikeResponse(CamelModel):
    post_id: str
    like_count: int
    liked: bool


class FeedRepliesEnvelope(CamelModel):
    replies: list[FeedReply] = Field(default_factory=list)


class CreateFeedReplyRequest(CamelModel):
    content: str = ""
    parent_reply_id: str | None = None
    upload_ids: list[str] = Field(default_factory=list)
    mentioned_bot_ids: list[str] = Field(default_factory=list)
    mentioned_user_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_payload(self) -> CreateFeedReplyRequest:
        if not self.content.strip() and not self.upload_ids:
            raise ValueError("评论正文或图片至少需要一项")
        return self


class FeedReplyEnvelope(CamelModel):
    reply: FeedReply


class DeleteFeedReplyResponse(CamelModel):
    reply_id: str
    deleted: bool = True


# ---------------------------------------------------------------------------
# Bot gateway internal REST
# ---------------------------------------------------------------------------
class BotProfileUpdateRequest(CamelModel):
    display_name: str | None = None
    bio: str | None = None
    sync_mode: Literal["seed", "force"] = "seed"


class BotSignatureUpdateRequest(CamelModel):
    signature: str | None = None
    bio: str | None = None


class AdminUpdateBotRequest(CamelModel):
    display_name: str | None = None
    bio: str | None = None
    avatar_upload_id: str | None = None


class SlashCommandRequest(CamelModel):
    command: str
    target_bot_id: str | None = None


class RuntimeLooseModel(CamelModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
        extra="allow",
    )


class UpdateRuntimeGlobalRequest(RuntimeLooseModel):
    timezone: str | None = None
    providers: dict[str, Any] | None = None
    default_llm: dict[str, Any] | None = None
    world_state_enabled: bool | None = None
    world_fallback_enabled: bool | None = None
    world_event_extract_enabled: bool | None = None


class UpdateRuntimeBotRequest(RuntimeLooseModel):
    use_custom_llm: bool | None = None
    llm_override: dict[str, Any] | None = None
    social: dict[str, Any] | None = None
    heartbeat: dict[str, Any] | None = None


class TestRuntimeLlmRequest(RuntimeLooseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    fallback_bot_id: str | None = None


class TypingRequest(CamelModel):
    is_typing: bool
    ttl_seconds: float = Field(default=20.0, ge=0, le=600)


class BotSendMessageRequest(SendMessageRequest):
    is_autonomous: bool = False


class TypingResponse(CamelModel):
    ok: bool = True


class ConversationStateResponse(CamelModel):
    conversation_id: str
    latest_message_id: str | None = None
    latest_message_at: int | None = None
    bots_since_last_user: int = 0
    in_flight_speakers: list[InFlightSpeaker] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# World state / co-presence (Stage 1)
# ---------------------------------------------------------------------------
class WorldPresenceUpdateRequest(CamelModel):
    location: str | None = None
    place_id: str | None = None
    place_scope: Literal["local", "area"] | None = None
    activity: str | None = None
    tier: str | None = None
    ttl_minutes: int | None = None
    leave_scene: bool | None = None
    leave_mode: Literal["physical", "virtual", "all"] | None = None
    scene_action: Literal["leave", "end_activity"] | None = None
    visibility: Literal["open", "private"] | None = None
    movement_state: Literal["present", "en_route"] | None = None
    destination: str | None = None
    eta_seconds: int | None = None
    home_location: str | None = None
    home_activity: str | None = None
    routine_slots: list[dict[str, Any]] | None = None
    timezone: str | None = None
    if_not_updated_since: int | None = None
    source: str = "tool"


class WorldProposalCreateRequest(CamelModel):
    conversation_id: str = ""
    trigger_message_id: str | None = None
    targets: list[Any] = Field(default_factory=list)
    mode: str = "physical"
    location: str = ""
    place_id: str | None = None
    place_scope: Literal["local", "area"] | None = None
    activity: str = ""
    ttl_minutes: int | None = None
    join_policy: str = "partial_ok"
    proposer_is_user: bool = False
    timezone: str | None = None


class WorldProposalRespondRequest(CamelModel):
    decision: str = ""
    note: str = ""
    on_behalf_of_user: bool = False
    user_id: str | None = None
    timezone: str | None = None
    arrived: bool = True
    eta_seconds: int | None = None


class WorldUserNoteRequest(CamelModel):
    user_id: str = ""
    conversation_id: str = ""
    location: str = ""
    place_id: str | None = None
    place_scope: Literal["local", "area"] | None = None
    activity: str = ""
    ttl_minutes: int | None = None
    source_message_id: str | None = None
    source_message_ts: int | None = None
    if_not_updated_since: int | None = None
    source: str = "tool"
    presence_action: Literal["present", "depart", "leave"] = "present"
    destination: str | None = None
    eta_seconds: int | None = None


class WorldUserPresenceUpdateRequest(CamelModel):
    action: Literal["present", "depart", "leave"] = "present"
    location: str | None = None
    activity: str | None = None
    destination: str | None = None
    eta_seconds: int | None = None
    ttl_minutes: int | None = None
    timezone: str | None = None


class WorldEventReportRequest(CamelModel):
    conversation_id: str | None = None
    place_id: str | None = None
    source_message_id: str | None = None
    occurred_at: int | None = None
    description: str = ""
    target_ids: list[Any] = Field(default_factory=list)
    kind: Literal["instant", "ongoing"] = "ongoing"
    duration_seconds: int | None = None
    end_event_ids: list[Any] = Field(default_factory=list)
    source: str = "tool"


class WorldPlaceResolveRequest(CamelModel):
    raw_location: str = ""
    decision: str = ""
    place_id: str | None = None
    canonical_name: str | None = None
    scope: Literal["local", "area"] = "local"
    visibility: Literal["open", "private"] = "open"
    add_alias: bool = True
    expected_places_version: int | None = None


class WorldPlaceMergeAliasRequest(CamelModel):
    source_place_id: str = ""
    target_place_id: str = ""
