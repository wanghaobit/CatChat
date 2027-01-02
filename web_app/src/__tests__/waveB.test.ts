import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  applyGlobalProviderSelection,
  buildBotLlmOverride,
  buildBotRuntimeSavePayload,
  buildGlobalRuntimeSavePayload,
  computeProviderBindingStatus,
  initialProviderAddFormState,
  isGroupManageable,
  mergeAddedProviderDraft,
  selectBotProvider,
  validateHeartbeatSettings,
} from '../lib/adminLogic'
import {
  buildComposePostPayload,
  buildFeedReplyPayload,
  canDeleteFeedItem,
  extractHashtags,
  mergePostLists,
  normalizePostTags,
  orderFeedReplies,
  removeReplySubtree,
} from '../lib/feedLogic'
import { useFeedStore } from '../stores/feedStore'
import { SUPPORTED_LOCALES, messages } from '../i18n'
import type {
  Conversation,
  FeedNotification,
  FeedPost,
  FeedReply,
} from '../api/types'

function makePost(overrides: Partial<FeedPost> = {}): FeedPost {
  return {
    id: 'p1',
    authorType: 'user',
    author: { id: 'u1', type: 'user', displayName: 'Alice' },
    content: 'hello #world',
    tags: ['world'],
    attachments: [],
    likeCount: 2,
    likedByMe: false,
    replyCount: 1,
    createdAt: 1000,
    ...overrides,
  }
}

function makeReply(overrides: Partial<FeedReply> = {}): FeedReply {
  return {
    id: 'r1',
    postId: 'p1',
    authorType: 'user',
    author: { id: 'u2', type: 'user', displayName: 'Bob' },
    content: 'reply',
    attachments: [],
    createdAt: 1100,
    ...overrides,
  }
}

function makeNotification(overrides: Partial<FeedNotification> = {}): FeedNotification {
  return {
    id: 'n1',
    kind: 'like',
    actor: { id: 'u2', type: 'user', displayName: 'Bob' },
    postId: 'p1',
    preview: 'liked',
    read: false,
    createdAt: 1200,
    ...overrides,
  }
}

describe('feed pure logic', () => {
  it('extracts and normalizes hashtags with dedup', () => {
    expect(extractHashtags('今天 #猫猫，和 #世界! #猫猫')).toEqual(['猫猫', '世界'])
    expect(normalizePostTags('a #one #two', ['#two', 'three', ' one '])).toEqual([
      'one',
      'two',
      'three',
    ])
  })

  it('merges posts sorted newest-first without mutating inputs', () => {
    const oldList = [makePost({ id: 'a', createdAt: 100 })]
    const next = mergePostLists(oldList, [
      makePost({ id: 'b', createdAt: 300 }),
      makePost({ id: 'a', createdAt: 100, content: 'updated' }),
    ])
    expect(next.map((post) => post.id)).toEqual(['b', 'a'])
    expect(next[1].content).toBe('updated')
    expect(oldList[0].content).toBe('hello #world')
  })

  it('orders threaded replies depth-first and removes subtrees', () => {
    const replies = [
      makeReply({ id: 'r3', createdAt: 300 }),
      makeReply({ id: 'r2', parentReplyId: 'r1', createdAt: 200 }),
      makeReply({ id: 'r4', parentReplyId: 'r2', createdAt: 250 }),
      makeReply({ id: 'r1', createdAt: 100 }),
      makeReply({ id: 'orphan', parentReplyId: 'missing', createdAt: 400 }),
    ]
    expect(orderFeedReplies(replies).map((reply) => reply.id)).toEqual([
      'r1',
      'r2',
      'r4',
      'r3',
      'orphan',
    ])
    expect(removeReplySubtree(replies, 'r1').map((reply) => reply.id)).toEqual([
      'r3',
      'orphan',
    ])
  })

  it('builds post/reply payloads and guards deletion by author/admin', () => {
    const compose = buildComposePostPayload({
      content: 'hi #tag',
      tags: ['extra'],
      uploadIds: ['up1'],
      mentionedBotIds: ['bot1'],
    })
    expect(compose).toEqual({
      content: 'hi #tag',
      tags: ['tag', 'extra'],
      uploadIds: ['up1'],
      mentionedBotIds: ['bot1'],
      mentionedUserIds: [],
    })
    expect(
      buildFeedReplyPayload({ content: 'reply', parentReplyId: 'r1' }),
    ).toMatchObject({ content: 'reply', parentReplyId: 'r1' })
    expect(
      buildFeedReplyPayload({ content: 'reply', parentReplyId: null }),
    ).not.toHaveProperty('parentReplyId')
    expect(canDeleteFeedItem({ authorType: 'user', authorId: 'u1' }, 'u1', 'user')).toBe(true)
    expect(canDeleteFeedItem({ authorType: 'user', authorId: 'u2' }, 'u1', 'user')).toBe(false)
    expect(canDeleteFeedItem({ authorType: 'user', authorId: 'u2' }, 'u1', 'admin')).toBe(true)
    expect(canDeleteFeedItem({ authorType: 'bot', authorId: 'b1' }, 'u1', 'user')).toBe(false)
  })
})

describe('feed store realtime events and notifications', () => {
  beforeEach(() => {
    useFeedStore.getState().reset()
  })

  it('applies post/reply/like/delete/notification realtime events consistently', () => {
    useFeedStore.setState({
      posts: [makePost()],
      repliesByPost: { p1: [makeReply()] },
      notifications: [],
      unreadCount: 0,
    })
    const store = useFeedStore.getState()

    store.handleWsEvent({
      type: 'feed.post.created',
      post: makePost({ id: 'p2', createdAt: 2000 }),
    })
    expect(useFeedStore.getState().posts.map((post) => post.id)).toEqual(['p2', 'p1'])

    store.handleWsEvent({
      type: 'feed.reply.created',
      postId: 'p1',
      reply: makeReply({ id: 'r2', parentReplyId: 'r1', createdAt: 1300 }),
    })
    expect(useFeedStore.getState().repliesByPost.p1.map((reply) => reply.id)).toEqual([
      'r1',
      'r2',
    ])
    expect(useFeedStore.getState().posts.find((post) => post.id === 'p1')?.replyCount).toBe(2)

    // Duplicate realtime reply must not double count.
    store.handleWsEvent({
      type: 'feed.reply.created',
      postId: 'p1',
      reply: makeReply({ id: 'r2', parentReplyId: 'r1', createdAt: 1300 }),
    })
    expect(useFeedStore.getState().posts.find((post) => post.id === 'p1')?.replyCount).toBe(2)

    store.handleWsEvent({
      type: 'feed.like.updated',
      postId: 'p1',
      likeCount: 9,
      actorType: 'user',
      actorId: 'someone',
      liked: true,
    })
    expect(useFeedStore.getState().posts.find((post) => post.id === 'p1')?.likeCount).toBe(9)

    store.handleWsEvent({
      type: 'feed.notification.created',
      notification: makeNotification(),
      unreadCount: 1,
    })
    store.handleWsEvent({
      type: 'feed.notification.created',
      notification: makeNotification(),
      unreadCount: 1,
    })
    expect(useFeedStore.getState().notifications).toHaveLength(1)
    expect(useFeedStore.getState().unreadCount).toBe(1)

    store.handleWsEvent({
      type: 'feed.item.deleted',
      itemType: 'reply',
      postId: 'p1',
      replyId: 'r1',
    })
    expect(useFeedStore.getState().repliesByPost.p1).toEqual([])
    expect(useFeedStore.getState().posts.find((post) => post.id === 'p1')?.replyCount).toBe(0)

    store.handleWsEvent({
      type: 'feed.item.deleted',
      itemType: 'post',
      postId: 'p2',
    })
    expect(useFeedStore.getState().posts.map((post) => post.id)).toEqual(['p1'])
  })

  it('loads feed posts with tag/query pagination params and marks notifications read', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/feed/posts')) {
        return new Response(
          JSON.stringify({
            posts: [makePost({ id: 'loaded', createdAt: 5000 })],
            hasMore: true,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes('/api/feed/notifications/mark-read')) {
        return new Response(JSON.stringify({ ok: true, unreadCount: 0 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response(JSON.stringify({ notifications: [], unreadCount: 0 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)
    try {
      useFeedStore.setState({
        tagFilter: '猫猫',
        query: 'hello',
        notifications: [makeNotification()],
        unreadCount: 1,
      })
      await useFeedStore.getState().loadPosts({ reset: true })
      const postUrl = String(fetchMock.mock.calls[0]?.[0] || '')
      expect(postUrl).toContain('/api/feed/posts')
      expect(postUrl).toContain('tag=')
      expect(postUrl).toContain('q=hello')
      expect(useFeedStore.getState().posts[0].id).toBe('loaded')
      expect(useFeedStore.getState().hasMore).toBe(true)

      await useFeedStore.getState().markNotificationsRead({ all: true })
      expect(useFeedStore.getState().unreadCount).toBe(0)
      expect(useFeedStore.getState().notifications[0].read).toBe(true)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe('group manage guard and admin LLM pure logic', () => {
  const baseConversation = (overrides: Partial<Conversation> = {}): Conversation =>
    ({
      id: 'c1',
      type: 'group',
      kind: 'normal',
      title: 'G',
      members: [],
      settings: {},
      createdAt: 1,
      updatedAt: 1,
      ...overrides,
    }) as Conversation

  it('allows only active normal groups to be managed', () => {
    expect(isGroupManageable(baseConversation())).toBe(true)
    expect(isGroupManageable(baseConversation({ kind: 'world' }))).toBe(false)
    expect(isGroupManageable(baseConversation({ type: 'direct', kind: 'normal' }))).toBe(false)
    expect(isGroupManageable(baseConversation({ archivedAt: 123 }))).toBe(false)
    expect(isGroupManageable(null)).toBe(false)
  })

  it('clears old global LLM fields when switching global provider', () => {
    const providers = {
      deepseek: { baseUrl: 'https://a', defaultModel: 'deepseek-chat', apiKey: 'sk-a' },
      openai: { baseUrl: 'https://b', defaultModel: 'gpt-x', apiKey: '' },
    }
    const selection = applyGlobalProviderSelection(providers, 'openai')
    expect(selection).toEqual({
      provider: 'openai',
      model: 'gpt-x',
      triageModel: '',
      baseUrl: '',
      apiKey: '',
    })
    const payload = buildGlobalRuntimeSavePayload({
      timezone: 'Asia/Shanghai',
      providers: {
        deepseek: { ...providers.deepseek },
        openai: { ...providers.openai },
      },
      defaultProvider: 'openai',
      model: 'gpt-x',
      triageModel: '',
      contextWindowTokens: '128000',
    })
    const defaultLlm = payload.defaultLlm as Record<string, unknown>
    expect(defaultLlm).toEqual({
      provider: 'openai',
      model: 'gpt-x',
      contextWindowTokens: 128000,
    })
    expect(defaultLlm).not.toHaveProperty('baseUrl')
    expect(defaultLlm).not.toHaveProperty('apiKey')
    expect(defaultLlm).not.toHaveProperty('triageModel')
    expect(JSON.stringify(payload)).not.toContain('old-triage')
    const providerPayload = payload.providers as Record<string, Record<string, unknown>>
    expect(providerPayload.deepseek.apiKey).toBe('sk-a')
    expect(providerPayload.openai.apiKey).toBeUndefined()
  })

  it('keeps provider add form collapsed by default and computes binding status', () => {
    const initial = initialProviderAddFormState()
    expect(initial.open).toBe(false)
    expect(initial.name).toBe('')
    const providers = { deepseek: { baseUrl: 'https://a', defaultModel: 'd', apiKey: '' } }
    const added = mergeAddedProviderDraft(providers, {
      ...initial,
      open: true,
      name: ' openai ',
      baseUrl: ' https://b ',
      defaultModel: ' gpt ',
    })
    expect(Object.keys(added)).toEqual(['deepseek', 'openai'])
    expect(added.openai).toMatchObject({
      baseUrl: 'https://b',
      defaultModel: 'gpt',
      apiKeyMasked: null,
    })
    expect(mergeAddedProviderDraft(providers, initial)).toBe(providers)

    const binding = computeProviderBindingStatus(
      { deepseek: {}, openai: {}, other: {} },
      'deepseek',
      [
        {
          id: 'b1',
          accountId: 'acc1',
          displayName: 'Bot One',
          useCustomLlm: true,
          llmOverride: { provider: 'openai' },
        },
        {
          id: 'b2',
          accountId: 'acc2',
          displayName: 'Bot Two',
          useCustomLlm: false,
          llmOverride: { provider: 'openai' },
        },
      ],
    )
    expect(binding.deepseek).toMatchObject({ status: 'global', isGlobalDefault: true })
    expect(binding.openai).toMatchObject({
      status: 'bound',
      boundBots: ['Bot One'],
    })
    expect(binding.other).toMatchObject({ status: 'unused', boundBots: [] })
  })

  it('selects bot provider from pool without redundant baseUrl/apiKey payload', () => {
    const selection = selectBotProvider(
      { openai: { defaultModel: 'gpt-x' }, deepseek: { defaultModel: 'ds' } },
      'openai',
    )
    expect(selection).toEqual({ provider: 'openai', model: 'gpt-x', triageModel: '' })
    const override = buildBotLlmOverride({
      provider: 'openai',
      model: 'gpt-x',
      triageModel: '',
    })
    expect(override).toEqual({ provider: 'openai', model: 'gpt-x' })
    expect(override).not.toHaveProperty('baseUrl')
    expect(override).not.toHaveProperty('apiKey')
    const payload = buildBotRuntimeSavePayload({
      useCustomLlm: true,
      provider: 'openai',
      model: 'gpt-x',
      triageModel: '',
      enableShell: true,
      enableWeb: false,
      social: {
        groupReplyThreshold: 55,
        feedReplyThreshold: 60,
        turnContinuationDrive: 25,
        proactiveFeedPostDrive: 25,
        proactiveDmDrive: 15,
      },
      heartbeat: {
        enabled: true,
        minIntervalMinutes: 60,
        maxIntervalMinutes: 240,
        quietHoursStart: '23:00',
        quietHoursEnd: '07:00',
        maxDailyProactivePosts: 3,
        maxDailyProactiveDms: 1,
      },
    })
    expect(payload.llmOverride).toEqual({ provider: 'openai', model: 'gpt-x' })
    expect(JSON.stringify(payload)).not.toContain('baseUrl')
    expect(JSON.stringify(payload)).not.toContain('apiKey')
    expect(payload.enableShell).toBe(true)
    expect(payload.enableWeb).toBe(false)
    const followGlobal = buildBotRuntimeSavePayload({
      useCustomLlm: false,
      provider: 'openai',
      model: 'gpt-x',
      enableShell: false,
      enableWeb: true,
      social: {
        groupReplyThreshold: 55,
        feedReplyThreshold: 60,
        turnContinuationDrive: 25,
        proactiveFeedPostDrive: 25,
        proactiveDmDrive: 15,
      },
      heartbeat: {
        enabled: false,
        minIntervalMinutes: 60,
        maxIntervalMinutes: 240,
        quietHoursStart: '',
        quietHoursEnd: '',
        maxDailyProactivePosts: 3,
        maxDailyProactiveDms: 1,
      },
    })
    expect(followGlobal.llmOverride).toBeUndefined()
  })

  it('validates heartbeat bounds independently of enabled switch', () => {
    const valid = {
      enabled: false,
      minIntervalMinutes: 60,
      maxIntervalMinutes: 240,
      maxDailyProactivePosts: 3,
      maxDailyProactiveDms: 1,
    }
    expect(validateHeartbeatSettings(valid)).toBeNull()
    expect(validateHeartbeatSettings({ ...valid, minIntervalMinutes: 0 })).toBe(
      'min_interval',
    )
    expect(
      validateHeartbeatSettings({ ...valid, minIntervalMinutes: 120, maxIntervalMinutes: 60 }),
    ).toBe('max_interval')
    expect(validateHeartbeatSettings({ ...valid, maxDailyProactivePosts: -1 })).toBe(
      'max_posts',
    )
    expect(validateHeartbeatSettings({ ...valid, maxDailyProactiveDms: -1 })).toBe(
      'max_dms',
    )
  })
})

describe('extended Wave B i18n dictionaries', () => {
  it('keeps Wave B keys present and aligned across zh-CN / zh-TW / en', () => {
    const waveBKeys = [
      'feed.composeTitle',
      'feed.notifications',
      'feed.comments',
      'feed.replyTo',
      'profile.adminConfig',
      'group.dissolveConfirm',
      'group.onlyNormalGroup',
      'drawer.worldSheet',
      'drawer.worldToggle',
      'admin.globalTitle',
      'admin.defaultLlm',
      'admin.providerPool',
      'admin.saveHot',
      'admin.testSuccess',
      'admin.botConfig',
      'admin.usePersonalLlm',
      'chat.searchResults',
      'chat.searchImages',
    ]
    for (const key of waveBKeys) {
      for (const locale of SUPPORTED_LOCALES) {
        const value = (messages[locale] as Record<string, string>)[key]
        expect(value, `${locale}:${key}`).toBeTruthy()
      }
    }
    const baseKeys = Object.keys(messages['zh-CN']).sort()
    for (const locale of SUPPORTED_LOCALES) {
      expect(Object.keys(messages[locale]).sort()).toEqual(baseKeys)
    }
    const placeholders = (value: string) =>
      Array.from(value.matchAll(/\{[a-zA-Z0-9_]+\}/g))
        .map((match) => match[0])
        .sort()
    for (const key of baseKeys) {
      const base = (messages['zh-CN'] as Record<string, string>)[key]
      for (const locale of SUPPORTED_LOCALES) {
        const value = (messages[locale] as Record<string, string>)[key]
        expect(placeholders(value), `${locale}:${key}`).toEqual(placeholders(base))
      }
    }
  })
})
