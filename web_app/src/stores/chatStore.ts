import { create } from 'zustand'
import { ApiError, http, uploadFile } from '../api/http'
import type {
  BotProfile,
  CardPayload,
  Conversation,
  Message,
  MessagesResponse,
  SlashCommandDescriptor,
  SlashCommandsResponse,
  SlashReceipt,
  UserProfile,
  WsEventPayload,
} from '../api/types'
import {
  mergeMessage as mergeMessageState,
  mergeMessageLists,
  messagePreview,
} from '../lib/messageMerge'
import {
  closingStateFromConversation,
  createClosingState,
  isWorldConversationKind,
  sortConversations,
  type ClosingCountdownState,
} from '../lib/worldLogic'
import { useAuthStore } from './authStore'
import { useUiStore } from './uiStore'

export interface TypingActor {
  actorType: string
  actorId: string
  displayName: string
  updatedAt: number
}

export type SendMediaKind = 'image' | 'file' | 'audio'

interface ChatState {
  conversations: Conversation[]
  conversationsLoaded: boolean
  messages: Record<string, Message[]>
  hasMore: Record<string, boolean>
  loadingOlder: Record<string, boolean>
  loadingMessages: Record<string, boolean>
  typing: Record<string, TypingActor[]>
  closing: Record<string, ClosingCountdownState>
  receipts: Record<string, SlashReceipt[]>
  slashCommands: Record<string, SlashCommandDescriptor[]>
  bots: BotProfile[]
  users: UserProfile[]

  reset: () => void
  loadDirectory: () => Promise<void>
  refreshConversations: () => Promise<void>
  upsertConversation: (conversation: Conversation) => void
  removeConversation: (conversationId: string) => void
  loadMessages: (conversationId: string) => Promise<void>
  loadOlder: (conversationId: string) => Promise<void>
  mergeIncomingMessage: (conversationId: string, message: Message, options?: { unread?: boolean }) => void
  sendText: (
    conversationId: string,
    text: string,
    options?: { replyToId?: string | null; mentionedBotIds?: string[] },
  ) => Promise<Message | null>
  sendMedia: (
    conversationId: string,
    kind: SendMediaKind,
    blob: Blob,
    filename?: string,
    options?: { text?: string | null; replyToId?: string | null; mentionedBotIds?: string[] },
  ) => Promise<Message>
  sendFavoriteSticker: (
    conversationId: string,
    blob: Blob,
    filename?: string,
    options?: { replyToId?: string | null },
  ) => Promise<Message>
  recallMessage: (conversationId: string, messageId: string) => Promise<boolean>
  deleteLocalMessage: (conversationId: string, messageId: string) => void
  applyDeletion: (messageId: string, conversationId?: string | null, deletedAt?: number | null) => void
  loadSlashCommands: (conversationId: string) => Promise<void>
  executeSlashCommand: (conversationId: string, command: string) => Promise<SlashReceipt>
  dismissReceipt: (conversationId: string, index: number) => void
  sendCardAction: (
    messageId: string,
    conversationId: string,
    action: string,
    options?: { optionId?: string; itemId?: string },
  ) => Promise<CardPayload | null>
  setDraft: (conversationId: string, text: string) => void
  markRead: (conversationId: string) => void
  togglePin: (conversationId: string) => void
  setClosingState: (conversationId: string, state: ClosingCountdownState) => void
  clearClosing: (conversationId: string) => void
  pruneTyping: (nowMs?: number) => void
  handleWsEvent: (event: WsEventPayload) => void
}

function makeNonce(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `local-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

function latestMessagePreview(messages: Message[]): Message | null {
  let latest: Message | null = null
  for (const message of messages) {
    if (message.hiddenLocally) continue
    if (!latest || message.createdAt >= latest.createdAt) latest = message
  }
  return latest
}

function findMessageConversation(
  messages: Record<string, Message[]>,
  messageId: string,
  conversationId?: string | null,
): string | null {
  if (conversationId && messages[conversationId]) return conversationId
  for (const [convId, list] of Object.entries(messages)) {
    if (list.some((item) => item.id === messageId)) return convId
  }
  return null
}

function mergeUpdatedConversation(
  existing: Conversation | undefined,
  incoming: Conversation,
): Conversation {
  return {
    ...(existing || {}),
    ...incoming,
    members: incoming.members || existing?.members || [],
    settings: incoming.settings || existing?.settings || {},
    pinned: existing?.pinned,
    unreadCount: existing?.unreadCount,
    draft: existing?.draft,
  }
}

export const useChatStore = create<ChatState>((set, get) => ({
  conversations: [],
  conversationsLoaded: false,
  messages: {},
  hasMore: {},
  loadingOlder: {},
  loadingMessages: {},
  typing: {},
  closing: {},
  receipts: {},
  slashCommands: {},
  bots: [],
  users: [],

  reset: () =>
    set({
      conversations: [],
      conversationsLoaded: false,
      messages: {},
      hasMore: {},
      loadingOlder: {},
      loadingMessages: {},
      typing: {},
      closing: {},
      receipts: {},
      slashCommands: {},
      bots: [],
      users: [],
    }),

  loadDirectory: async () => {
    const [botsResult, usersResult] = await Promise.allSettled([
      http.get<{ bots: BotProfile[] }>('/api/bots'),
      http.get<{ users: UserProfile[] }>('/api/users'),
    ])
    if (botsResult.status === 'fulfilled') {
      set({ bots: botsResult.value.bots || [] })
    }
    if (usersResult.status === 'fulfilled') {
      set({ users: usersResult.value.users || [] })
    }
  },

  refreshConversations: async () => {
    const response = await http.get<{ conversations: Conversation[] }>('/api/conversations')
    const current = get()
    const existingById = new Map(current.conversations.map((item) => [item.id, item]))
    const closing: Record<string, ClosingCountdownState> = {}
    const conversations = (response.conversations || []).map((conversation) => {
      const merged = mergeUpdatedConversation(existingById.get(conversation.id), conversation)
      const closingState = closingStateFromConversation(merged)
      if (closingState) closing[conversation.id] = closingState
      return merged
    })
    set({
      conversations: sortConversations(conversations),
      conversationsLoaded: true,
      closing,
    })
  },

  upsertConversation: (conversation) => {
    const current = get()
    const existing = current.conversations.find((item) => item.id === conversation.id)
    const merged = mergeUpdatedConversation(existing, conversation)
    const next = sortConversations([
      ...current.conversations.filter((item) => item.id !== conversation.id),
      merged,
    ])
    const closing = { ...current.closing }
    const closingState = closingStateFromConversation(merged)
    if (closingState) closing[conversation.id] = closingState
    else delete closing[conversation.id]
    set({ conversations: next, closing })
  },

  removeConversation: (conversationId) => {
    const current = get()
    const nextClosing = { ...current.closing }
    delete nextClosing[conversationId]
    set({
      conversations: current.conversations.filter((item) => item.id !== conversationId),
      closing: nextClosing,
    })
  },

  loadMessages: async (conversationId) => {
    if (!conversationId) return
    if (get().loadingMessages[conversationId]) return
    set({
      loadingMessages: { ...get().loadingMessages, [conversationId]: true },
    })
    try {
      const response = await http.get<MessagesResponse>(
        `/api/conversations/${conversationId}/messages`,
        { limit: 80 },
      )
      const current = get()
      const existing = current.messages[conversationId] || []
      const merged = mergeMessageLists(existing, response.messages || [])
      const latest = latestMessagePreview(response.messages || [])
      const nextConversations = latest
        ? sortConversations(
            current.conversations.map((conv) => {
              if (conv.id !== conversationId) return conv
              const currentLast = conv.lastMessage
              if (currentLast && currentLast.createdAt > (latest.createdAt || 0)) {
                return conv
              }
              return { ...conv, lastMessage: latest, updatedAt: latest.createdAt || conv.updatedAt }
            }),
          )
        : current.conversations
      set({
        messages: { ...current.messages, [conversationId]: merged },
        hasMore: { ...current.hasMore, [conversationId]: Boolean(response.hasMore) },
        conversations: nextConversations,
        loadingMessages: { ...current.loadingMessages, [conversationId]: false },
      })
    } catch (error) {
      set({
        loadingMessages: { ...get().loadingMessages, [conversationId]: false },
      })
      throw error
    }
  },

  loadOlder: async (conversationId) => {
    const current = get()
    if (current.loadingOlder[conversationId]) return
    if (current.hasMore[conversationId] === false) return
    const list = current.messages[conversationId] || []
    const oldest = list.find((item) => !item.id.startsWith('local-') && item.createdAt > 0)
    if (!oldest) return
    set({
      loadingOlder: { ...current.loadingOlder, [conversationId]: true },
    })
    try {
      const response = await http.get<MessagesResponse>(
        `/api/conversations/${conversationId}/messages`,
        {
          limit: 60,
          before: oldest.createdAt,
          beforeId: oldest.id,
        },
      )
      const state = get()
      const merged = mergeMessageLists(state.messages[conversationId] || [], response.messages || [])
      set({
        messages: { ...state.messages, [conversationId]: merged },
        hasMore: { ...state.hasMore, [conversationId]: Boolean(response.hasMore) },
        loadingOlder: { ...state.loadingOlder, [conversationId]: false },
      })
    } catch (error) {
      set({
        loadingOlder: { ...get().loadingOlder, [conversationId]: false },
      })
      throw error
    }
  },

  mergeIncomingMessage: (conversationId, message, options = {}) => {
    const current = get()
    const convId = conversationId || message.conversationId
    const list = current.messages[convId] || []
    const existingIndex = list.findIndex(
      (item) =>
        item.id === message.id ||
        (message.id && item.clientNonce === message.id) ||
        (message.clientNonce && item.clientNonce === message.clientNonce) ||
        (message.clientNonce && item.id === message.clientNonce),
    )
    let mergedList: Message[]
    let existing: Message | null = null
    if (existingIndex >= 0) {
      existing = list[existingIndex]
      const merged = mergeMessageState(existing, message)
      mergedList = [...list]
      mergedList[existingIndex] = merged
    } else {
      mergedList = mergeMessageLists(list, [message])
    }
    mergedList.sort((a, b) => {
      if (a.createdAt !== b.createdAt) return a.createdAt - b.createdAt
      return String(a.id).localeCompare(String(b.id))
    })
    const conv = current.conversations.find((item) => item.id === convId)
    let nextConversations = current.conversations
    if (conv) {
      const lastTime = conv.lastMessage?.createdAt || 0
      const shouldUpdatePreview =
        !conv.lastMessage || message.createdAt >= lastTime || existing != null
      const activeId = useUiStore.getState().activeConversationId
      const userId = useAuthStore.getState().user?.id
      const isMine =
        message.senderType === 'user' &&
        userId &&
        (message.senderId || message.sender?.id) === userId
      const shouldUnread =
        options.unread !== false &&
        existing == null &&
        !isMine &&
        activeId !== convId &&
        !message.deletedOnServer &&
        !message.deleted
      const updatedConv: Conversation = {
        ...conv,
        lastMessage: shouldUpdatePreview ? message : conv.lastMessage,
        updatedAt: shouldUpdatePreview
          ? Math.max(conv.updatedAt || 0, message.createdAt || 0)
          : conv.updatedAt,
        unreadCount: shouldUnread ? (conv.unreadCount || 0) + 1 : conv.unreadCount,
      }
      nextConversations = sortConversations(
        current.conversations.map((item) => (item.id === convId ? updatedConv : item)),
      )
    }
    set({
      messages: { ...current.messages, [convId]: mergedList },
      conversations: nextConversations,
    })
    if (!conv && convId) {
      void get().refreshConversations().catch(() => undefined)
    }
  },

  sendText: async (conversationId, text, options = {}) => {
    const trimmed = text.trim()
    if (!trimmed) return null
    const user = useAuthStore.getState().user
    const nonce = makeNonce()
    const optimistic: Message = {
      id: `local-${nonce}`,
      conversationId,
      senderType: 'user',
      sender: {
        id: user?.id || 'me',
        type: 'user',
        displayName: user?.displayName || '我',
        avatarUrl: user?.avatarUrl,
      },
      type: 'text',
      text: trimmed,
      clientNonce: nonce,
      createdAt: Date.now(),
      sendStatus: 'SENDING',
      mentionedBotIds: options.mentionedBotIds || [],
      replyToId: options.replyToId || null,
    }
    get().mergeIncomingMessage(conversationId, optimistic, { unread: false })
    try {
      const response = await http.post<{ message: Message }>(
        `/api/conversations/${conversationId}/messages`,
        {
          type: 'text',
          text: trimmed,
          replyToId: options.replyToId || undefined,
          mentionedBotIds: options.mentionedBotIds || undefined,
          clientNonce: nonce,
        },
      )
      get().mergeIncomingMessage(conversationId, response.message, { unread: false })
      return response.message
    } catch (error) {
      const state = get()
      const list = (state.messages[conversationId] || []).map((item) =>
        item.clientNonce === nonce ? { ...item, sendStatus: 'FAILED' as const } : item,
      )
      set({ messages: { ...state.messages, [conversationId]: list } })
      throw error
    }
  },

  sendMedia: async (conversationId, kind, blob, filename, options = {}) => {
    const upload = await uploadFile(kind, blob, filename)
    const user = useAuthStore.getState().user
    const nonce = makeNonce()
    const response = await http.post<{ message: Message }>(
      `/api/conversations/${conversationId}/messages`,
      {
        type: kind,
        text: options.text || undefined,
        uploadId: upload.id,
        replyToId: options.replyToId || undefined,
        mentionedBotIds: options.mentionedBotIds || undefined,
        clientNonce: nonce,
      },
    )
    const incoming = response.message
    if (!incoming.sender && user) {
      incoming.sender = {
        id: user.id,
        type: 'user',
        displayName: user.displayName,
        avatarUrl: user.avatarUrl,
      }
    }
    get().mergeIncomingMessage(conversationId, incoming, { unread: false })
    return incoming
  },

  sendFavoriteSticker: async (conversationId, blob, filename, options = {}) => {
    return get().sendMedia(conversationId, 'image', blob, filename || 'sticker.png', {
      replyToId: options.replyToId || null,
    })
  },

  recallMessage: async (conversationId, messageId) => {
    try {
      const response = await http.delete<{ deleted?: boolean; deletedAt?: number }>(
        `/api/conversations/${conversationId}/messages/${messageId}`,
      )
      get().applyDeletion(messageId, conversationId, response.deletedAt)
      return true
    } catch {
      return false
    }
  },

  deleteLocalMessage: (conversationId, messageId) => {
    const state = get()
    const list = (state.messages[conversationId] || []).map((item) =>
      item.id === messageId || item.clientNonce === messageId
        ? { ...item, hiddenLocally: true }
        : item,
    )
    set({ messages: { ...state.messages, [conversationId]: list } })
  },

  applyDeletion: (messageId, conversationId, deletedAt) => {
    const state = get()
    const convId = findMessageConversation(state.messages, messageId, conversationId)
    if (!convId) return
    const list = (state.messages[convId] || []).map((item) => {
      if (item.id !== messageId && item.clientNonce !== messageId) return item
      return {
        ...item,
        deleted: true,
        deletedOnServer: true,
        deletedAt: deletedAt || item.deletedAt || Date.now(),
        text: null,
        attachment: null,
        card: null,
      }
    })
    const latest = latestMessagePreview(list)
    const conversations = state.conversations.map((conv) =>
      conv.id === convId && conv.lastMessage?.id === messageId
        ? {
            ...conv,
            lastMessage: {
              ...conv.lastMessage,
              deleted: true,
              deletedOnServer: true,
              text: null,
              attachment: null,
              card: null,
            },
          }
        : conv.lastMessage?.id === messageId && latest
          ? { ...conv, lastMessage: latest }
          : conv,
    )
    set({
      messages: { ...state.messages, [convId]: list },
      conversations: sortConversations(conversations),
    })
  },

  loadSlashCommands: async (conversationId) => {
    const response = await http.get<SlashCommandsResponse>(
      `/api/conversations/${conversationId}/slash-commands`,
    )
    set({
      slashCommands: {
        ...get().slashCommands,
        [conversationId]: response.commands || [],
      },
    })
  },

  executeSlashCommand: async (conversationId, command) => {
    const receipt = await http.post<SlashReceipt>(
      `/api/conversations/${conversationId}/command`,
      { command },
    )
    const current = get()
    set({
      receipts: {
        ...current.receipts,
        [conversationId]: [...(current.receipts[conversationId] || []), receipt],
      },
    })
    return receipt
  },

  dismissReceipt: (conversationId, index) => {
    const current = get()
    const list = [...(current.receipts[conversationId] || [])]
    list.splice(index, 1)
    set({ receipts: { ...current.receipts, [conversationId]: list } })
  },

  sendCardAction: async (messageId, conversationId, action, options = {}) => {
    const response = await http.post<{
      messageId?: string
      conversationId?: string
      card?: CardPayload
      message?: Message
    }>(`/api/messages/${messageId}/card-action`, {
      action,
      optionId: options.optionId,
      itemId: options.itemId,
    })
    const state = get()
    const convId = response.conversationId || conversationId
    if (response.message) {
      get().mergeIncomingMessage(convId, response.message, { unread: false })
      return response.message.card || response.card || null
    }
    const card = response.card || null
    const targetId = response.messageId || messageId
    if (card) {
      const list = (state.messages[convId] || []).map((item) =>
        item.id === targetId ? { ...item, card } : item,
      )
      set({ messages: { ...state.messages, [convId]: list } })
    }
    return card
  },

  setDraft: (conversationId, text) => {
    const state = get()
    set({
      conversations: state.conversations.map((conv) =>
        conv.id === conversationId ? { ...conv, draft: text } : conv,
      ),
    })
  },

  markRead: (conversationId) => {
    const state = get()
    set({
      conversations: state.conversations.map((conv) =>
        conv.id === conversationId ? { ...conv, unreadCount: 0 } : conv,
      ),
    })
  },

  togglePin: (conversationId) => {
    const state = get()
    set({
      conversations: sortConversations(
        state.conversations.map((conv) =>
          conv.id === conversationId
            ? { ...conv, pinned: !(conv.pinned || conv.settings?.pinned) }
            : conv,
        ),
      ),
    })
  },

  setClosingState: (conversationId, state) => {
    set({ closing: { ...get().closing, [conversationId]: state } })
  },

  clearClosing: (conversationId) => {
    const next = { ...get().closing }
    delete next[conversationId]
    set({ closing: next })
  },

  pruneTyping: (nowMs = Date.now()) => {
    const state = get()
    let changed = false
    const next: Record<string, TypingActor[]> = {}
    for (const [convId, actors] of Object.entries(state.typing)) {
      const active = actors.filter((actor) => nowMs - actor.updatedAt < 6_000)
      if (active.length !== actors.length) changed = true
      if (active.length > 0) next[convId] = active
    }
    if (changed) set({ typing: next })
  },

  handleWsEvent: (event) => {
    if (!event || typeof event.type !== 'string') return
    switch (event.type) {
      case 'message.created':
      case 'message.updated': {
        if (event.message) {
          get().mergeIncomingMessage(event.message.conversationId, event.message, {
            unread: event.type === 'message.created',
          })
        }
        break
      }
      case 'message.deleted': {
        if (event.messageId) {
          get().applyDeletion(event.messageId, event.conversationId, event.deletedAt)
        }
        break
      }
      case 'message.card.updated': {
        if (event.messageId && event.card) {
          const state = get()
          const convId = event.conversationId || findMessageConversation(state.messages, event.messageId)
          if (convId) {
            const list = (state.messages[convId] || []).map((item) =>
              item.id === event.messageId ? { ...item, card: event.card as CardPayload } : item,
            )
            set({ messages: { ...state.messages, [convId]: list } })
          }
        }
        break
      }
      case 'conversation.created':
      case 'conversation.updated': {
        if (event.conversation) {
          get().upsertConversation(event.conversation)
          if (event.conversation.archivedAt) {
            get().removeConversation(event.conversation.id)
          }
        }
        break
      }
      case 'conversation.closing': {
        const convId = String(event.conversationId || '')
        if (!convId) break
        const state = createClosingState({
          conversationId: convId,
          reason: event.reason,
          closeAt: event.closeAt,
          graceSeconds: event.graceSeconds,
        })
        get().setClosingState(convId, state)
        const current = get()
        set({
          conversations: current.conversations.map((conv) =>
            conv.id === convId
              ? {
                  ...conv,
                  closingAt: event.closeAt,
                  closingReason: event.reason ?? null,
                }
              : conv,
          ),
        })
        break
      }
      case 'conversation.archived': {
        const convId = String(event.conversationId || '')
        if (convId) {
          get().clearClosing(convId)
          get().removeConversation(convId)
        }
        break
      }
      case 'typing.status': {
        const convId = String(event.conversationId || '')
        const actorId = String(event.actorId || '')
        if (!convId || !actorId) break
        const current = get()
        const list = [...(current.typing[convId] || [])]
        const index = list.findIndex((item) => item.actorId === actorId)
        if (event.isTyping === false) {
          if (index >= 0) list.splice(index, 1)
        } else {
          const actor: TypingActor = {
            actorType: String(event.actorType || 'user'),
            actorId,
            displayName: String(event.displayName || ''),
            updatedAt: Date.now(),
          }
          if (index >= 0) list[index] = actor
          else list.push(actor)
        }
        set({ typing: { ...current.typing, [convId]: list } })
        break
      }
      case 'bot.presence': {
        if (!event.botId) break
        const state = get()
        set({
          bots: state.bots.map((bot) =>
            bot.id === event.botId ? { ...bot, online: Boolean(event.online) } : bot,
          ),
        })
        break
      }
      case 'bot.updated': {
        if (!event.bot) break
        const state = get()
        const index = state.bots.findIndex((bot) => bot.id === event.bot?.id)
        set({
          bots:
            index >= 0
              ? state.bots.map((bot, idx) => (idx === index ? event.bot as BotProfile : bot))
              : [...state.bots, event.bot as BotProfile],
        })
        break
      }
      case 'user.updated': {
        if (!event.user) break
        const state = get()
        set({
          users: state.users.some((user) => user.id === event.user?.id)
            ? state.users.map((user) =>
                user.id === event.user?.id ? (event.user as UserProfile) : user,
              )
            : [...state.users, event.user as UserProfile],
        })
        break
      }
      default:
        break
    }
  },
}))

export function conversationTitleFor(
  conversation: Conversation,
  currentUserId?: string | null,
): string {
  if (conversation.type === 'group') {
    return conversation.title?.trim() || '群聊'
  }
  if (isWorldConversationKind(conversation.kind)) {
    return conversation.title?.trim() || '现场'
  }
  const other = conversation.members.find(
    (member) => !(member.type === 'user' && member.profile.id === currentUserId),
  )
  return other?.profile.displayName?.trim() || conversation.title?.trim() || '私聊'
}

export function isApiNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.statusCode === 404
}

export { messagePreview }
