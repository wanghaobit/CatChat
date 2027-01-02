import { useEffect, useState } from 'react'
import { MessageCircle, Settings } from 'lucide-react'
import { http } from '../../api/http'
import type { FeedPost, ProfileResponse } from '../../api/types'
import { useI18n } from '../../i18n'
import { formatRelativeChatTime } from '../../lib/format'
import { useAuthStore } from '../../stores/authStore'
import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'
import { Avatar } from '../common/AuthImage'
import { CatEmojiText } from '../common/CatEmojiText'
import { Modal } from '../common/Modal'

export function ProfileModal({
  open,
  actorType,
  actorId,
  onClose,
}: {
  open: boolean
  actorType: 'user' | 'bot' | string
  actorId: string
  onClose: () => void
}) {
  const { t } = useI18n()
  const currentUser = useAuthStore((state) => state.user)
  const showToast = useUiStore((state) => state.showToast)
  const setShowBotAdminFor = useUiStore((state) => state.setShowBotAdminFor)
  const openConversation = useUiStore((state) => state.openConversation)
  const [loading, setLoading] = useState(false)
  const [data, setData] = useState<ProfileResponse | null>(null)
  const [recentPosts, setRecentPosts] = useState<FeedPost[]>([])
  const [startingChat, setStartingChat] = useState(false)

  useEffect(() => {
    if (!open || !actorId) return
    let active = true
    setLoading(true)
    setData(null)
    setRecentPosts([])
    Promise.allSettled([
      http.get<ProfileResponse>(`/api/profiles/${actorType}/${actorId}`),
      http.get<{ posts: FeedPost[] }>('/api/feed/posts', {
        authorType: actorType,
        authorId: actorId,
        limit: 5,
      }),
    ])
      .then(([profileResult, postsResult]) => {
        if (!active) return
        if (profileResult.status === 'fulfilled') {
          setData(profileResult.value)
        } else {
          showToast(t('profile.loadFailed'), 'error')
        }
        if (postsResult.status === 'fulfilled') {
          setRecentPosts(postsResult.value.posts || [])
        }
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [open, actorType, actorId, showToast, t])

  const startChat = async () => {
    if (startingChat) return
    setStartingChat(true)
    try {
      let conversationId = data?.directConversationId || ''
      if (!conversationId) {
        const payload =
          actorType === 'user'
            ? { type: 'direct', userIds: [actorId] }
            : { type: 'direct', botIds: [actorId] }
        const response = await http.post<{ conversation: { id: string } }>(
          '/api/conversations',
          payload,
        )
        conversationId = response.conversation.id
      }
      await useChatStore.getState().refreshConversations()
      openConversation(conversationId)
      onClose()
    } catch {
      showToast(t('common.error'), 'error')
    } finally {
      setStartingChat(false)
    }
  }

  const profile = data?.profile
  const isAdmin = currentUser?.role === 'admin'
  const stats = data?.stats
  return (
    <Modal open={open} title={t('profile.title')} onClose={onClose}>
      {loading ? (
        <div className="py-10 text-center text-sm text-slate-400">{t('profile.loading')}</div>
      ) : !profile ? (
        <div className="py-10 text-center text-sm text-slate-400">{t('profile.loadFailed')}</div>
      ) : (
        <div className="space-y-4">
          <div className="flex items-center gap-3">
            <Avatar
              source={profile.avatarUrl}
              name={profile.displayName || ('username' in profile ? profile.username || '' : '') || '?'}
              size="xl"
              online={profile.online}
            />
            <div className="min-w-0 flex-1">
              <div className="truncate text-lg font-semibold text-slate-800">
                {profile.displayName}
              </div>
              <div className="text-xs text-slate-400">
                {actorType === 'bot' ? 'Bot' : `@${'username' in profile ? profile.username || profile.id : profile.id}`}
                {profile.online ? ` · ${t('common.online')}` : ''}
              </div>
              {'statusText' in profile && profile.statusText ? (
                <div className="mt-1 truncate text-xs text-slate-500">
                  {('statusEmoji' in profile && profile.statusEmoji) || ''} {profile.statusText}
                </div>
              ) : null}
              {stats ? (
                <div className="mt-1 text-[11px] text-slate-400">
                  {stats.feedPostCount ?? 0} · {t('profile.recentPosts')}
                </div>
              ) : null}
            </div>
          </div>
          {profile.bio ? (
            <div className="rounded-2xl bg-slate-50 p-3 text-sm text-slate-600">
              <div className="mb-1 text-[11px] font-medium text-slate-400">{t('profile.bio')}</div>
              <div className="whitespace-pre-wrap break-words">{profile.bio}</div>
            </div>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={startingChat}
              onClick={() => {
                void startChat()
              }}
              className="flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-brand-500 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              <MessageCircle size={16} /> {t('profile.startChat')}
            </button>
            {actorType === 'bot' && isAdmin ? (
              <button
                type="button"
                onClick={() => {
                  onClose()
                  setShowBotAdminFor(actorId)
                }}
                className="flex items-center justify-center gap-1.5 rounded-xl bg-slate-100 px-3 py-2 text-sm text-slate-600"
              >
                <Settings size={16} /> {t('profile.adminConfig')}
              </button>
            ) : null}
          </div>
          <div>
            <div className="mb-1.5 text-xs font-medium text-slate-400">
              {t('profile.recentPosts')}
            </div>
            {recentPosts.length === 0 ? (
              <div className="rounded-2xl bg-slate-50 py-5 text-center text-xs text-slate-400">
                {t('profile.noRecentPosts')}
              </div>
            ) : (
              <div className="space-y-2">
                {recentPosts.slice(0, 5).map((post) => (
                  <div key={post.id} className="rounded-xl bg-slate-50 p-2.5 text-sm text-slate-600">
                    <div className="flex items-center justify-between text-[10px] text-slate-400">
                      <span>{formatRelativeChatTime(post.createdAt, t)}</span>
                      <span>{t('feed.comments', { count: post.replyCount })}</span>
                    </div>
                    <CatEmojiText text={post.content} inlineSize={16} className="mt-1 block" />
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </Modal>
  )
}
