export type ActorType = 'user' | 'bot'
export type MessageType = 'text' | 'image' | 'file' | 'audio' | 'card'

export interface UserProfile {
  id: string
  type?: ActorType
  username?: string | null
  displayName: string
  bio?: string
  role?: string
  online?: boolean
  avatarUrl?: string | null
  timezone?: string
  isAdmin?: boolean
}

export interface BotProfile {
  id: string
  type?: 'bot'
  accountId?: string
  displayName: string
  bio?: string
  enabled?: boolean
  online?: boolean
  avatarUrl?: string | null
  profileSource?: string
  statusEmoji?: string
  statusText?: string
  statusUpdatedAt?: number | null
}

export interface ActorRef {
  id: string
  type: ActorType | string
  displayName?: string
  avatarUrl?: string | null
  online?: boolean
  bio?: string
  statusEmoji?: string
  statusText?: string
  statusUpdatedAt?: number | null
}

export interface Attachment {
  id: string
  kind: string
  filename?: string
  mimeType?: string
  sizeBytes?: number
  width?: number | null
  height?: number | null
  durationMs?: number | null
  url?: string
}

export interface CardOption {
  id: string
  label: string
}

export interface CardChecklistItem {
  id: string
  text: string
  checked?: boolean
}

export interface CardComparisonColumn {
  name: string
  badge?: string
  highlights?: string[]
  pros?: string
  cons?: string
  note?: string
}

export interface CardState {
  totalVoters?: number
  counts?: Record<string, number>
  mySelections?: string[]
  checkedIds?: string[]
}

export interface CardPayload {
  cardType: string
  title: string
  description?: string
  subtitle?: string
  multiSelect?: boolean
  options?: CardOption[]
  items?: CardChecklistItem[]
  columns?: CardComparisonColumn[]
  state?: CardState | null
}

export interface Message {
  id: string
  conversationId: string
  senderType: ActorType | string
  senderId?: string
  sender: ActorRef
  type: MessageType | string
  text?: string | null
  attachment?: Attachment | null
  replyToId?: string | null
  replyTo?: {
    id?: string
    senderType?: string
    senderId?: string
    text?: string | null
    deleted?: boolean
  } | null
  mentionedBotIds?: string[]
  card?: CardPayload | null
  clientNonce?: string | null
  deleted?: boolean
  deletedAt?: number | null
  createdAt: number
  sendStatus?: 'SENDING' | 'FAILED' | 'SENT'
  localPreviewUrl?: string | null
  hiddenLocally?: boolean
  deletedOnServer?: boolean
}

export interface ConversationSettings {
  autonomyEnabled?: boolean
  emergencyMaxBotStreak?: number
  pinned?: boolean
  muted?: boolean
  readUpToMessageId?: string | null
}

export interface ConversationMember {
  type: ActorType | string
  role?: string
  profile: UserProfile | BotProfile
}

export interface Conversation {
  id: string
  type: 'direct' | 'group' | string
  kind?: string
  title?: string | null
  worldPlaceId?: string | null
  archivedAt?: number | null
  closingAt?: number | null
  closingReason?: string | null
  avatarUrl?: string | null
  createdAt: number
  updatedAt: number
  settings?: ConversationSettings
  members: ConversationMember[]
  lastMessage?: Message | null
  pinned?: boolean
  unreadCount?: number
  draft?: string
}

export interface MessageDeletionItem {
  messageId: string
  conversationId: string
  deletedAt: number
  deletedByType?: string | null
  deletedById?: string | null
}

export interface MessageDeletionsResponse {
  serverNow: number
  deletions: MessageDeletionItem[]
  hasMore: boolean
}

export interface MessagesResponse {
  messages: Message[]
  hasMore: boolean
}

export interface SlashCommandDescriptor {
  command: string
  title?: string
  description?: string
  usage?: string
  source?: string
  adminOnly?: boolean
  requiresConfirm?: boolean
  skillSlug?: string | null
}

export interface SlashCommandsResponse {
  botId?: string
  botDisplayName?: string
  fallback?: boolean
  commands: SlashCommandDescriptor[]
}

export interface SlashReceipt {
  ok?: boolean
  ephemeral?: boolean
  botId?: string
  botAccountId?: string
  botDisplayName?: string
  command?: string
  title?: string
  message?: string
  requiresConfirmation?: boolean
  confirmCommand?: string | null
  expiresInSeconds?: number
  data?: unknown
}

export interface FeedPost {
  id: string
  authorType: string
  author: ActorRef
  content: string
  tags: string[]
  attachments: Attachment[]
  mentionedBotIds?: string[]
  mentionedUserIds?: string[]
  likeCount: number
  likedByMe: boolean
  replyCount: number
  lastReplyAt?: number | null
  createdAt: number
}

export interface FeedReply {
  id: string
  postId: string
  authorType: string
  author: ActorRef
  parentReplyId?: string | null
  content: string
  attachments: Attachment[]
  createdAt: number
}

export interface FeedNotification {
  id: string
  kind: string
  actor: ActorRef
  postId: string
  replyId?: string | null
  preview: string
  read: boolean
  readAt?: number | null
  createdAt: number
}

export interface FeedNotificationsResponse {
  notifications: FeedNotification[]
  unreadCount: number
  hasMore: boolean
}

export interface FeedPostsResponse {
  posts: FeedPost[]
  hasMore: boolean
}

export interface FeedPostDetailResponse {
  post: FeedPost
  replies: FeedReply[]
}

export interface WorldObservableEvent {
  id: string
  placeId?: string
  actorType?: string
  actorId?: string
  actorName?: string
  targets?: unknown[]
  description: string
  kind?: string
  createdAt: number
  expiresAt: number
}

export interface WorldNearbyActor {
  actorType?: string
  actorId?: string
  displayName?: string
  activity?: string
  sceneId?: string | null
  sceneActivity?: string | null
  confidence?: string
}

export interface WorldSceneMember {
  actorType?: string
  actorId?: string
  displayName?: string
}

export interface WorldSceneView {
  id?: string
  mode?: string
  location?: string
  activity?: string
  tier?: string
  companions?: WorldSceneMember[]
}

export interface WorldSelfState {
  location?: string
  activity?: string
  placeId?: string | null
  movementState?: string
  destinationLocation?: string | null
}

export interface WorldUserView {
  enabled: boolean
  serverNow?: number
  nowMs?: number
  self?: WorldSelfState | null
  location?: string
  placeId?: string | null
  activity?: string
  movementState?: string
  destinationLocation?: string | null
  physicalScene?: WorldSceneView | null
  virtualScene?: WorldSceneView | null
  physicalCompanions?: WorldSceneMember[]
  virtualCompanions?: WorldSceneMember[]
  nearbyActors?: WorldNearbyActor[]
  nearbyScenes?: unknown[]
  observableEvents?: WorldObservableEvent[]
  recentPlaces?: string[]
  destinationPlaceId?: string | null
  scene?: WorldSceneView | null
}

export interface ProviderConfigView {
  baseUrl: string
  defaultModel: string
  apiKeyConfigured?: boolean
  apiKeyMasked?: string | null
}

export interface LlmConfigView {
  provider?: string
  baseUrl?: string
  model?: string
  triageModel?: string
  contextWindowTokens?: number | null
  apiKeyConfigured?: boolean
  apiKeyMasked?: string | null
}

export interface RuntimeBotConfigView {
  id: string
  accountId: string
  displayName: string
  enableShell?: boolean
  enableWeb?: boolean
  useCustomLlm?: boolean
  resolvedLlm?: LlmConfigView
  llmOverride?: LlmConfigView
  social?: {
    groupReplyThreshold?: number
    feedReplyThreshold?: number
    turnContinuationDrive?: number
    proactiveFeedPostDrive?: number
    proactiveDmDrive?: number
  }
  heartbeat?: {
    enabled?: boolean
    minIntervalMinutes?: number
    maxIntervalMinutes?: number
    quietHoursStart?: string
    quietHoursEnd?: string
    maxDailyProactivePosts?: number
    maxDailyProactiveDms?: number
  }
}

export interface RuntimeConfigView {
  timezone?: string
  global?: {
    timezone?: string
    worldStateEnabled?: boolean | null
  }
  providers: Record<string, ProviderConfigView>
  defaultLlm: LlmConfigView
  bots: RuntimeBotConfigView[]
}

export interface WsEventPayload {
  type: string
  [key: string]: unknown
  message?: Message
  conversation?: Conversation
  conversationId?: string
  messageId?: string
  deletedAt?: number
  reason?: string | null
  archivedAt?: number
  closeAt?: number
  graceSeconds?: number
  actorType?: string
  actorId?: string
  displayName?: string
  isTyping?: boolean
  botId?: string
  bot?: BotProfile
  online?: boolean
  user?: UserProfile
  card?: CardPayload
  view?: WorldUserView
  post?: FeedPost
  reply?: FeedReply
  notification?: FeedNotification
  postId?: string
  replyId?: string | null
  itemType?: string
  likeCount?: number
  liked?: boolean
  unreadCount?: number
  time?: number
}

export interface ApiErrorPayload {
  error?: {
    code?: string
    message?: string
    details?: unknown
  }
}

export interface HealthResponse {
  ok: boolean
  service?: string
  version?: string
  time?: number
}

export interface ProfileResponse {
  profile: UserProfile | BotProfile
  recentPosts?: FeedPost[]
  stats?: { feedPostCount?: number }
  canEditProfile?: boolean
  canAdminConfigureBot?: boolean
  directConversationId?: string | null
}
