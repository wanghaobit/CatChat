import { create } from 'zustand'
import { ApiError, http, uploadFile } from '../api/http'
import type {
  Attachment,
  FeedNotification,
  FeedNotificationsResponse,
  FeedPost,
  FeedPostDetailResponse,
  FeedPostsResponse,
  FeedReply,
  WsEventPayload,
} from '../api/types'
import {
  buildComposePostPayload,
  buildFeedReplyPayload,
  mergePostLists,
  mergeReplyLists,
  removeReplySubtree,
} from '../lib/feedLogic'
import { useAuthStore } from './authStore'

interface FeedState {
  posts: FeedPost[]
  postsLoaded: boolean
  loading: boolean
  loadingMore: boolean
  hasMore: boolean
  tagFilter: string
  query: string
  unreadCount: number
  notifications: FeedNotification[]
  notificationsLoaded: boolean
  notificationsLoading: boolean
  repliesByPost: Record<string, FeedReply[]>
  detailLoading: Record<string, boolean>

  reset: () => void
  setTagFilter: (tag: string) => void
  setQuery: (query: string) => void
  loadPosts: (options?: { reset?: boolean }) => Promise<void>
  loadMore: () => Promise<void>
  loadPostDetail: (postId: string) => Promise<FeedPostDetailResponse | null>
  loadReplies: (postId: string) => Promise<void>
  toggleLike: (postId: string) => Promise<boolean>
  deletePost: (postId: string) => Promise<boolean>
  uploadImage: (file: File) => Promise<Attachment>
  createPost: (input: {
    content: string
    tags?: string[]
    uploadIds?: string[]
    mentionedBotIds?: string[]
  }) => Promise<FeedPost>
  createReply: (
    postId: string,
    input: {
      content: string
      parentReplyId?: string | null
      uploadIds?: string[]
      mentionedBotIds?: string[]
    },
  ) => Promise<FeedReply>
  deleteReply: (postId: string, replyId: string) => Promise<boolean>
  loadUnreadCount: () => Promise<void>
  loadNotifications: () => Promise<void>
  markNotificationsRead: (options?: { all?: boolean; ids?: string[] }) => Promise<void>
  handleWsEvent: (event: WsEventPayload) => void
}

export const useFeedStore = create<FeedState>((set, get) => ({
  posts: [],
  postsLoaded: false,
  loading: false,
  loadingMore: false,
  hasMore: false,
  tagFilter: '',
  query: '',
  unreadCount: 0,
  notifications: [],
  notificationsLoaded: false,
  notificationsLoading: false,
  repliesByPost: {},
  detailLoading: {},

  reset: () =>
    set({
      posts: [],
      postsLoaded: false,
      loading: false,
      loadingMore: false,
      hasMore: false,
      tagFilter: '',
      query: '',
      unreadCount: 0,
      notifications: [],
      notificationsLoaded: false,
      notificationsLoading: false,
      repliesByPost: {},
      detailLoading: {},
    }),

  setTagFilter: (tagFilter) => set({ tagFilter }),
  setQuery: (query) => set({ query }),

  loadPosts: async (options = {}) => {
    const reset = options.reset !== false
    if (reset && get().loading) return
    if (!reset && (get().loadingMore || !get().hasMore)) return
    set(reset ? { loading: true } : { loadingMore: true })
    try {
      const state = get()
      const oldest = state.posts[state.posts.length - 1]
      const response = await http.get<FeedPostsResponse>('/api/feed/posts', {
        limit: 20,
        tag: state.tagFilter.trim() || undefined,
        q: state.query.trim() || undefined,
        before: reset ? undefined : oldest?.createdAt,
        beforeId: reset ? undefined : oldest?.id,
      })
      const incoming = response.posts || []
      set({
        posts: reset ? mergePostLists([], incoming) : mergePostLists(get().posts, incoming),
        hasMore: Boolean(response.hasMore),
        postsLoaded: true,
        loading: false,
        loadingMore: false,
      })
    } catch (error) {
      set({ loading: false, loadingMore: false })
      throw error
    }
  },

  loadMore: async () => {
    await get().loadPosts({ reset: false })
  },

  loadPostDetail: async (postId) => {
    set({ detailLoading: { ...get().detailLoading, [postId]: true } })
    try {
      const response = await http.get<FeedPostDetailResponse>(
        `/api/feed/posts/${postId}`,
      )
      set({
        posts: mergePostLists(get().posts, [response.post]),
        repliesByPost: {
          ...get().repliesByPost,
          [postId]: mergeReplyLists([], response.replies || []),
        },
        detailLoading: { ...get().detailLoading, [postId]: false },
      })
      return response
    } catch (error) {
      set({ detailLoading: { ...get().detailLoading, [postId]: false } })
      if (error instanceof ApiError && error.statusCode === 404) {
        get().handleWsEvent({ type: 'feed.item.deleted', itemType: 'post', postId })
        return null
      }
      throw error
    }
  },

  loadReplies: async (postId) => {
    const response = await http.get<{ replies: FeedReply[] }>(
      `/api/feed/posts/${postId}/replies`,
      { limit: 200 },
    )
    set({
      repliesByPost: {
        ...get().repliesByPost,
        [postId]: mergeReplyLists([], response.replies || []),
      },
    })
  },

  toggleLike: async (postId) => {
    const target = get().posts.find((post) => post.id === postId)
    if (!target) return false
    const liked = Boolean(target.likedByMe)
    const previous = { ...target }
    set({
      posts: get().posts.map((post) =>
        post.id === postId
          ? {
              ...post,
              likedByMe: !liked,
              likeCount: Math.max(0, post.likeCount + (liked ? -1 : 1)),
            }
          : post,
      ),
    })
    try {
      const response = liked
        ? await http.delete<{ postId: string; likeCount: number; likedByMe: boolean }>(
            `/api/feed/posts/${postId}/like`,
          )
        : await http.post<{ postId: string; likeCount: number; likedByMe: boolean }>(
            `/api/feed/posts/${postId}/like`,
          )
      set({
        posts: get().posts.map((post) =>
          post.id === postId
            ? { ...post, likeCount: response.likeCount, likedByMe: response.likedByMe }
            : post,
        ),
      })
      return true
    } catch {
      set({ posts: get().posts.map((post) => (post.id === postId ? previous : post)) })
      return false
    }
  },

  deletePost: async (postId) => {
    try {
      await http.delete(`/api/feed/posts/${postId}`)
      const nextReplies = { ...get().repliesByPost }
      delete nextReplies[postId]
      set({
        posts: get().posts.filter((post) => post.id !== postId),
        repliesByPost: nextReplies,
      })
      return true
    } catch {
      return false
    }
  },

  uploadImage: async (file) => uploadFile('image', file, file.name),

  createPost: async (input) => {
    const payload = buildComposePostPayload(input)
    const response = await http.post<{ post: FeedPost }>('/api/feed/posts', payload)
    set({ posts: mergePostLists(get().posts, [response.post]) })
    return response.post
  },

  createReply: async (postId, input) => {
    const payload = buildFeedReplyPayload(input)
    const response = await http.post<{ reply: FeedReply }>(
      `/api/feed/posts/${postId}/replies`,
      payload,
    )
    const currentReplies = get().repliesByPost[postId] || []
    const mergedReplies = mergeReplyLists(currentReplies, [response.reply])
    const added = !currentReplies.some((reply) => reply.id === response.reply.id)
    set({
      repliesByPost: { ...get().repliesByPost, [postId]: mergedReplies },
      posts: get().posts.map((post) =>
        post.id === postId
          ? {
              ...post,
              replyCount: post.replyCount + (added ? 1 : 0),
              lastReplyAt: Math.max(post.lastReplyAt || 0, response.reply.createdAt),
            }
          : post,
      ),
    })
    return response.reply
  },

  deleteReply: async (postId, replyId) => {
    try {
      await http.delete(`/api/feed/replies/${replyId}`)
      const currentReplies = get().repliesByPost[postId] || []
      const remaining = removeReplySubtree(currentReplies, replyId)
      const removedCount = Math.max(1, currentReplies.length - remaining.length)
      set({
        repliesByPost: { ...get().repliesByPost, [postId]: remaining },
        posts: get().posts.map((post) =>
          post.id === postId
            ? { ...post, replyCount: Math.max(0, post.replyCount - removedCount) }
            : post,
        ),
      })
      return true
    } catch {
      return false
    }
  },

  loadUnreadCount: async () => {
    try {
      const response = await http.get<{ unreadCount: number }>(
        '/api/feed/notifications/unread-count',
      )
      set({ unreadCount: response.unreadCount || 0 })
    } catch {
      // best effort
    }
  },

  loadNotifications: async () => {
    set({ notificationsLoading: true })
    try {
      const response = await http.get<FeedNotificationsResponse>(
        '/api/feed/notifications',
        { limit: 50 },
      )
      const existingIds = new Set(get().notifications.map((item) => item.id))
      const merged = [
        ...(response.notifications || []),
        ...get().notifications.filter((item) => !existingIds.has(item.id)),
      ]
      set({
        notifications: merged,
        unreadCount: response.unreadCount || 0,
        notificationsLoaded: true,
        notificationsLoading: false,
      })
    } catch {
      set({ notificationsLoading: false })
    }
  },

  markNotificationsRead: async (options = {}) => {
    const all = options.all !== false
    const ids = options.ids || []
    try {
      const response = await http.post<{ ok: boolean; unreadCount: number }>(
        '/api/feed/notifications/mark-read',
        { all, ids },
      )
      set({
        notifications: get().notifications.map((item) =>
          all || ids.includes(item.id)
            ? { ...item, read: true, readAt: Date.now() }
            : item,
        ),
        unreadCount: response.unreadCount || 0,
      })
    } catch {
      // keep current state
    }
  },

  handleWsEvent: (event) => {
    if (!event || typeof event.type !== 'string') return
    switch (event.type) {
      case 'feed.post.created':
      case 'feed.post.updated': {
        if (event.post) {
          set({ posts: mergePostLists(get().posts, [event.post]) })
        }
        break
      }
      case 'feed.reply.created': {
        const reply = event.reply
        if (!reply) break
        const postId = reply.postId || event.postId || ''
        if (!postId) break
        const currentReplies = get().repliesByPost[postId] || []
        const added = !currentReplies.some((item) => item.id === reply.id)
        set({
          repliesByPost: {
            ...get().repliesByPost,
            [postId]: mergeReplyLists(currentReplies, [reply]),
          },
          posts: event.post
            ? mergePostLists(get().posts, [event.post])
            : get().posts.map((post) =>
                post.id === postId
                  ? {
                      ...post,
                      replyCount: post.replyCount + (added ? 1 : 0),
                      lastReplyAt: Math.max(post.lastReplyAt || 0, reply.createdAt),
                    }
                  : post,
              ),
        })
        break
      }
      case 'feed.like.updated': {
        const postId = String(event.postId || '')
        if (!postId) break
        const actorId = String(event.actorId || '')
        const currentUserId = useAuthStore.getState().user?.id
        set({
          posts: get().posts.map((post) =>
            post.id === postId
              ? {
                  ...post,
                  likeCount: Number(event.likeCount ?? post.likeCount),
                  likedByMe:
                    actorId && actorId === currentUserId
                      ? Boolean(event.liked)
                      : post.likedByMe,
                }
              : post,
          ),
        })
        break
      }
      case 'feed.item.deleted':
      case 'feed.post.deleted':
      case 'feed.reply.deleted': {
        const itemType =
          event.itemType ||
          (event.type === 'feed.reply.deleted' ? 'reply' : 'post')
        const postId = String(event.postId || '')
        if (itemType === 'reply') {
          const replyId = String(event.replyId || '')
          if (!postId || !replyId) break
          const currentReplies = get().repliesByPost[postId] || []
          const remaining = removeReplySubtree(currentReplies, replyId)
          const removedCount = Math.max(0, currentReplies.length - remaining.length)
          set({
            repliesByPost: { ...get().repliesByPost, [postId]: remaining },
            posts: get().posts.map((post) =>
              post.id === postId
                ? { ...post, replyCount: Math.max(0, post.replyCount - removedCount) }
                : post,
            ),
          })
        } else if (postId) {
          const nextReplies = { ...get().repliesByPost }
          delete nextReplies[postId]
          set({
            posts: get().posts.filter((post) => post.id !== postId),
            repliesByPost: nextReplies,
          })
        }
        break
      }
      case 'feed.notification.created': {
        const notification = event.notification
        if (!notification) break
        const existing = get().notifications.some((item) => item.id === notification.id)
        set({
          notifications: existing
            ? get().notifications.map((item) =>
                item.id === notification.id ? notification : item,
              )
            : [notification, ...get().notifications],
          unreadCount: Number(event.unreadCount ?? get().unreadCount + (existing ? 0 : 1)),
        })
        break
      }
      default:
        break
    }
  },
}))
