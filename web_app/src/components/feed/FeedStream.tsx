import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Bell,
  Hash,
  Plus,
  Search,
  X,
} from 'lucide-react'
import type { Attachment, FeedPost } from '../../api/types'
import { useI18n } from '../../i18n'
import { useAuthStore } from '../../stores/authStore'
import { useFeedStore } from '../../stores/feedStore'
import { useStickerStore } from '../../stores/stickerStore'
import { useUiStore } from '../../stores/uiStore'
import { FullscreenImageViewer, type ViewerImage } from '../common/FullscreenImageViewer'
import { ProfileModal } from '../chat/ProfileModal'
import { ComposePostModal } from './ComposePostModal'
import { FeedDetailView } from './FeedDetailView'
import { FeedNotificationsModal } from './FeedNotificationsModal'
import { FeedPostCard } from './FeedPostCard'

export function FeedSidebar() {
  const { t } = useI18n()
  const tagFilter = useFeedStore((state) => state.tagFilter)
  const query = useFeedStore((state) => state.query)
  const posts = useFeedStore((state) => state.posts)
  const setTagFilter = useFeedStore((state) => state.setTagFilter)
  const setQuery = useFeedStore((state) => state.setQuery)
  const tags = useMemo(() => {
    const set = new Set<string>()
    for (const post of posts) {
      for (const tag of post.tags) set.add(tag)
    }
    if (tagFilter) set.add(tagFilter)
    return Array.from(set).slice(0, 16)
  }, [posts, tagFilter])
  return (
    <div className="flex h-full min-h-0 flex-col bg-white">
      <header className="safe-top flex shrink-0 items-center gap-2 border-b border-slate-100 px-3 py-3">
        <h1 className="min-w-0 flex-1 text-lg font-bold text-slate-800">{t('feed.title')}</h1>
      </header>
      <div className="shrink-0 space-y-2 px-3 pb-2 pt-2">
        <div className="flex items-center gap-2 rounded-2xl bg-slate-100 px-3 py-2">
          <Search size={16} className="text-slate-400" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('feed.searchPlaceholder')}
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-slate-400"
          />
          {query ? (
            <button type="button" onClick={() => setQuery('')} className="text-slate-400">
              <X size={14} />
            </button>
          ) : null}
        </div>
        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            onClick={() => setTagFilter('')}
            className={`rounded-full px-2.5 py-1 text-xs ${
              !tagFilter ? 'bg-brand-500 text-white' : 'bg-slate-100 text-slate-500'
            }`}
          >
            {t('feed.allTags')}
          </button>
          {tags.map((tag) => (
            <button
              key={tag}
              type="button"
              onClick={() => setTagFilter(tag === tagFilter ? '' : tag)}
              className={`flex items-center gap-0.5 rounded-full px-2.5 py-1 text-xs ${
                tagFilter === tag ? 'bg-brand-500 text-white' : 'bg-slate-100 text-slate-500'
              }`}
            >
              <Hash size={11} /> {tag}
            </button>
          ))}
        </div>
      </div>
      <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 px-6 text-center text-xs text-slate-400">
        <Search size={22} className="text-slate-300" />
        {t('feed.searchPlaceholder')}
      </div>
    </div>
  )
}

export function FeedStream({ embedded = false }: { embedded?: boolean } = {}) {
  const { t } = useI18n()
  const user = useAuthStore((state) => state.user)
  const showToast = useUiStore((state) => state.showToast)
  const posts = useFeedStore((state) => state.posts)
  const loading = useFeedStore((state) => state.loading)
  const loadingMore = useFeedStore((state) => state.loadingMore)
  const hasMore = useFeedStore((state) => state.hasMore)
  const postsLoaded = useFeedStore((state) => state.postsLoaded)
  const tagFilter = useFeedStore((state) => state.tagFilter)
  const query = useFeedStore((state) => state.query)
  const unreadCount = useFeedStore((state) => state.unreadCount)
  const setTagFilter = useFeedStore((state) => state.setTagFilter)
  const setQuery = useFeedStore((state) => state.setQuery)

  const showCompose = useUiStore((state) => state.feedComposeOpen)
  const setShowCompose = useUiStore((state) => state.setFeedComposeOpen)
  const showNotifications = useUiStore((state) => state.feedNotificationsOpen)
  const setShowNotifications = useUiStore((state) => state.setFeedNotificationsOpen)
  const [detailPostId, setDetailPostId] = useState<string | null>(null)
  const [viewer, setViewer] = useState<{ images: ViewerImage[]; index: number } | null>(null)
  const [profile, setProfile] = useState<{ type: string; id: string } | null>(null)
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const firstLoadRef = useRef(true)

  useEffect(() => {
    if (firstLoadRef.current) {
      firstLoadRef.current = false
      void useFeedStore.getState().loadPosts({ reset: true }).catch(() => {
        showToast(t('common.error'), 'error')
      })
      void useFeedStore.getState().loadUnreadCount()
      return
    }
    if (debounceRef.current) clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => {
      void useFeedStore.getState().loadPosts({ reset: true }).catch(() => {
        showToast(t('common.error'), 'error')
      })
    }, 280)
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current)
    }
  }, [tagFilter, query, showToast, t])

  const tags = useMemo(() => {
    const set = new Set<string>()
    for (const post of posts) {
      for (const tag of post.tags) set.add(tag)
    }
    if (tagFilter) set.add(tagFilter)
    return Array.from(set).slice(0, 16)
  }, [posts, tagFilter])

  const openImages = (attachments: Attachment[], index: number) => {
    setViewer({
      images: attachments.filter((item) => item.url).map((item) => ({
        source: item.url || '',
        filename: item.filename || null,
      })),
      index,
    })
  }

  const openProfile = (actorType: string, actorId: string) => {
    setProfile({ type: actorType, id: actorId })
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-[#fdf7fa]">
      <header className="safe-top flex shrink-0 items-center gap-2 border-b border-slate-100 bg-white/95 px-3 py-2.5 backdrop-blur">
        <h1 className="min-w-0 flex-1 text-lg font-bold text-slate-800">{t('feed.title')}</h1>
        <div className="relative flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setShowNotifications(true)}
            className="relative flex h-10 w-10 items-center justify-center overflow-visible rounded-full text-slate-500 hover:bg-slate-100"
            aria-label={t('feed.notifications')}
          >
            <Bell size={20} />
            {unreadCount > 0 ? (
              <span className="pointer-events-none absolute -right-0.5 -top-0.5 flex h-5 min-w-5 items-center justify-center rounded-full bg-rose-500 px-1 text-[10px] font-bold leading-none text-white ring-2 ring-white">
                {unreadCount > 99 ? '99+' : unreadCount}
              </span>
            ) : null}
          </button>
          <button
            type="button"
            onClick={() => setShowCompose(true)}
            className="flex h-9 w-9 items-center justify-center rounded-full bg-brand-500 text-white shadow-sm active:scale-95"
            aria-label={t('feed.compose')}
          >
            <Plus size={19} />
          </button>
        </div>
      </header>

      {!embedded ? (
      <div className="shrink-0 space-y-2 bg-white px-3 pb-2 pt-2">
        <div className="flex items-center gap-2 rounded-2xl bg-slate-100 px-3 py-2">
          <Search size={16} className="text-slate-400" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('feed.searchPlaceholder')}
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-slate-400"
          />
          {query ? (
            <button type="button" onClick={() => setQuery('')} className="text-slate-400">
              <X size={14} />
            </button>
          ) : null}
        </div>
        <div className="no-scrollbar flex gap-1.5 overflow-x-auto pb-0.5">
          <button
            type="button"
            onClick={() => setTagFilter('')}
            className={`shrink-0 rounded-full px-2.5 py-1 text-xs ${
              !tagFilter ? 'bg-brand-500 text-white' : 'bg-slate-100 text-slate-500'
            }`}
          >
            {t('feed.allTags')}
          </button>
          {tags.map((tag) => (
            <button
              key={tag}
              type="button"
              onClick={() => setTagFilter(tag === tagFilter ? '' : tag)}
              className={`flex shrink-0 items-center gap-0.5 rounded-full px-2.5 py-1 text-xs ${
                tagFilter === tag ? 'bg-brand-500 text-white' : 'bg-slate-100 text-slate-500'
              }`}
            >
              <Hash size={11} /> {tag}
            </button>
          ))}
        </div>
      </div>

      ) : null}

      <div
        className="chat-scroll min-h-0 flex-1 overflow-y-auto px-3 py-3"
        onScroll={(event) => {
          const el = event.currentTarget
          if (
            hasMore &&
            !loadingMore &&
            el.scrollHeight - el.scrollTop - el.clientHeight < 180
          ) {
            void useFeedStore.getState().loadMore().catch(() => undefined)
          }
        }}
      >
        {loading && posts.length === 0 ? (
          <div className="py-16 text-center text-xs text-slate-400">{t('feed.loading')}</div>
        ) : !postsLoaded ? (
          <div className="py-16 text-center text-xs text-slate-400">{t('feed.loading')}</div>
        ) : posts.length === 0 ? (
          <div className="py-16 text-center text-xs text-slate-400">{t('feed.empty')}</div>
        ) : (
          <div className="space-y-3">
            {posts.map((post: FeedPost) => (
              <FeedPostCard
                key={post.id}
                post={post}
                currentUserId={user?.id}
                currentRole={user?.role}
                onOpenDetail={() => setDetailPostId(post.id)}
                onOpenImages={openImages}
                onToggleLike={() => {
                  void useFeedStore.getState().toggleLike(post.id)
                }}
                onDelete={() => {
                  if (window.confirm(t('feed.deletePostConfirm'))) {
                    void useFeedStore.getState().deletePost(post.id).then((ok) => {
                      showToast(t(ok ? 'feed.deleted' : 'common.error'), ok ? 'success' : 'error')
                    })
                  }
                }}
                onTagClick={(tag) => setTagFilter(tag)}
                onOpenProfile={openProfile}
              />
            ))}
            {hasMore ? (
              <div className="flex justify-center py-2">
                <button
                  type="button"
                  disabled={loadingMore}
                  onClick={() => {
                    void useFeedStore.getState().loadMore().catch(() => {
                      showToast(t('common.error'), 'error')
                    })
                  }}
                  className="rounded-full bg-white px-4 py-1.5 text-xs text-slate-500 shadow-sm ring-1 ring-slate-200 disabled:opacity-50"
                >
                  {loadingMore ? t('feed.loading') : t('feed.loadMore')}
                </button>
              </div>
            ) : null}
          </div>
        )}
      </div>

      <ComposePostModal open={showCompose} onClose={() => setShowCompose(false)} />
      <FeedNotificationsModal
        open={showNotifications}
        onClose={() => setShowNotifications(false)}
        onOpenPost={(postId) => {
          setDetailPostId(postId)
        }}
      />
      <FeedDetailView
        open={Boolean(detailPostId)}
        postId={detailPostId}
        onClose={() => setDetailPostId(null)}
        onOpenImages={openImages}
        onOpenProfile={openProfile}
      />
      {viewer ? (
        <FullscreenImageViewer
          images={viewer.images}
          initialIndex={viewer.index}
          onClose={() => setViewer(null)}
          onCollectSticker={async (index) => {
            const image = viewer.images[index]
            if (!image) return
            const result = await useStickerStore
              .getState()
              .addStickerFromSource(image.source, image.filename || undefined)
            if (result.status === 'added') showToast(t('chat.stickerAdded'), 'success')
            else if (result.status === 'exists') showToast(t('chat.stickerExists'))
            else showToast(t('chat.stickerFailed'), 'error')
          }}
        />
      ) : null}
      <ProfileModal
        open={Boolean(profile)}
        actorType={profile?.type || ''}
        actorId={profile?.id || ''}
        onClose={() => setProfile(null)}
      />
    </div>
  )
}
