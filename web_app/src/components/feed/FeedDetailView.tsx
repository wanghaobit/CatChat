import { useEffect, useMemo, useState } from 'react'
import { MessageCircle, Reply, Smile, Trash2, X } from 'lucide-react'
import type { FeedReply } from '../../api/types'
import { useI18n } from '../../i18n'
import { canDeleteFeedItem, orderFeedReplies } from '../../lib/feedLogic'
import { formatRelativeChatTime } from '../../lib/format'
import { useAuthStore } from '../../stores/authStore'
import { useFeedStore } from '../../stores/feedStore'
import { useUiStore } from '../../stores/uiStore'
import { Avatar } from '../common/AuthImage'
import { CatEmojiText } from '../common/CatEmojiText'
import { CatEmojiQuickPicker } from '../common/CatEmojiQuickPicker'
import { FeedImageGrid } from './FeedImageGrid'
import { Modal } from '../common/Modal'
import type { Attachment } from '../../api/types'

export function FeedDetailView({
  open,
  postId,
  onClose,
  onOpenImages,
  onOpenProfile,
}: {
  open: boolean
  postId: string | null
  onClose: () => void
  onOpenImages: (images: Attachment[], index: number) => void
  onOpenProfile: (actorType: string, actorId: string) => void
}) {
  const { t } = useI18n()
  const user = useAuthStore((state) => state.user)
  const showToast = useUiStore((state) => state.showToast)
  const posts = useFeedStore((state) => state.posts)
  const repliesMap = useFeedStore((state) => state.repliesByPost)
  const detailLoading = useFeedStore((state) => state.detailLoading[postId || ''] || false)
  const post = posts.find((item) => item.id === postId) || null
  const replies = useMemo(() => repliesMap[postId || ''] || [], [repliesMap, postId])
  const orderedReplies = useMemo(() => orderFeedReplies(replies), [replies])
  const [commentText, setCommentText] = useState('')
  const [replyTarget, setReplyTarget] = useState<FeedReply | null>(null)
  const [showEmojiPicker, setShowEmojiPicker] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [pendingDeleteReply, setPendingDeleteReply] = useState<FeedReply | null>(null)

  useEffect(() => {
    if (!open || !postId) return
    setCommentText('')
    setReplyTarget(null)
    setShowEmojiPicker(false)
    void useFeedStore.getState().loadPostDetail(postId).catch(() => {
      showToast(t('common.error'), 'error')
    })
  }, [open, postId, showToast, t])

  const depthById = useMemo(() => {
    const map = new Map<string, number>()
    const byId = new Map(replies.map((reply) => [reply.id, reply]))
    for (const reply of replies) {
      let depth = 0
      let current: FeedReply | undefined = reply
      const seen = new Set<string>()
      while (current?.parentReplyId && byId.has(current.parentReplyId)) {
        if (seen.has(current.id)) break
        seen.add(current.id)
        depth += 1
        current = byId.get(current.parentReplyId)
      }
      map.set(reply.id, Math.min(4, depth))
    }
    return map
  }, [replies])

  const sendReply = async () => {
    const content = commentText.trim()
    if (!postId || !content || submitting) return
    setSubmitting(true)
    try {
      await useFeedStore.getState().createReply(postId, {
        content,
        parentReplyId: replyTarget?.id || null,
      })
      setCommentText('')
      setReplyTarget(null)
      setShowEmojiPicker(false)
      showToast(t('feed.replyPosted'), 'success')
    } catch {
      showToast(t('feed.replyFailed'), 'error')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title={t('feed.detailTitle')}
      onClose={onClose}
      wide
      footer={
        <div className="w-full space-y-1.5">
          {replyTarget ? (
            <div className="flex items-center gap-2 rounded-xl bg-slate-50 px-2.5 py-1.5 text-xs text-slate-500">
              <span className="min-w-0 flex-1 truncate">
                {t('feed.replyTo', { name: replyTarget.author.displayName || '?' })} ·{' '}
                {replyTarget.content.slice(0, 50)}
              </span>
              <button
                type="button"
                onClick={() => setReplyTarget(null)}
                className="rounded-full p-0.5 hover:bg-slate-200"
                aria-label={t('feed.cancelReply')}
              >
                <X size={13} />
              </button>
            </div>
          ) : null}
          {showEmojiPicker ? (
            <CatEmojiQuickPicker
              onSelect={(code) => {
                setCommentText((prev) => `${prev}${code}`)
                setShowEmojiPicker(false)
              }}
            />
          ) : null}
          <div className="flex items-end gap-1.5">
            <button
              type="button"
              onClick={() => setShowEmojiPicker((open) => !open)}
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-slate-100"
              aria-label={t('feed.quickEmoji')}
            >
              <Smile size={20} />
            </button>
            <textarea
              value={commentText}
              onChange={(event) => setCommentText(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault()
                  void sendReply()
                }
              }}
              rows={1}
              placeholder={t('feed.replyPlaceholder')}
              className="max-h-24 min-h-[40px] flex-1 resize-none rounded-2xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm outline-none focus:border-brand-300 focus:bg-white"
            />
            <button
              type="button"
              disabled={!commentText.trim() || submitting}
              onClick={() => {
                void sendReply()
              }}
              className="flex h-10 shrink-0 items-center gap-1 rounded-full bg-brand-500 px-3 text-xs font-medium text-white disabled:opacity-40"
            >
              <Reply size={15} /> {t('feed.reply')}
            </button>
          </div>
        </div>
      }
    >
      {!post ? (
        <div className="py-10 text-center text-sm text-slate-400">
          {detailLoading ? t('feed.loading') : t('feed.empty')}
        </div>
      ) : (
        <div className="space-y-4">
          <div className="rounded-2xl bg-slate-50 p-3">
            <div className="flex items-center gap-2.5">
              <button
                type="button"
                onClick={() => onOpenProfile(post.authorType, post.author.id)}
                className="rounded-full"
              >
                <Avatar
                  source={post.author.avatarUrl}
                  name={post.author.displayName || '?'}
                  size="md"
                  online={post.author.online}
                />
              </button>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-semibold text-slate-800">
                  {post.author.displayName}
                </div>
                <div className="text-[11px] text-slate-400">
                  {formatRelativeChatTime(post.createdAt, t)}
                </div>
              </div>
              {canDeleteFeedItem(
                { authorType: post.authorType, authorId: post.author.id },
                user?.id,
                user?.role,
              ) ? (
                <button
                  type="button"
                  onClick={() => {
                    if (window.confirm(t('feed.deletePostConfirm'))) {
                      void useFeedStore.getState().deletePost(post.id).then((ok) => {
                        if (ok) {
                          showToast(t('feed.deleted'), 'success')
                          onClose()
                        } else {
                          showToast(t('common.error'), 'error')
                        }
                      })
                    }
                  }}
                  className="rounded-full p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-500"
                  aria-label={t('feed.deletePost')}
                >
                  <Trash2 size={16} />
                </button>
              ) : null}
            </div>
            {post.content ? (
              <CatEmojiText
                text={post.content}
                className="mt-2.5 block whitespace-pre-wrap break-words text-[15px] leading-relaxed text-slate-700"
              />
            ) : null}
            {post.tags.length > 0 ? (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {post.tags.map((tag) => (
                  <span key={tag} className="rounded-full bg-brand-50 px-2 py-0.5 text-xs text-brand-600">
                    #{tag}
                  </span>
                ))}
              </div>
            ) : null}
            {post.attachments.length > 0 ? (
              <div className="mt-2.5">
                <FeedImageGrid attachments={post.attachments} onOpenImage={onOpenImages} />
              </div>
            ) : null}
            <div className="mt-3 flex items-center gap-4 border-t border-slate-200/70 pt-2.5 text-xs text-slate-500">
              <button
                type="button"
                onClick={() => {
                  void useFeedStore.getState().toggleLike(post.id)
                }}
                className={`rounded-full px-2 py-1 ${post.likedByMe ? 'text-rose-500' : 'hover:bg-white'}`}
              >
                ♥ {post.likeCount}
              </button>
              <span className="flex items-center gap-1">
                <MessageCircle size={14} /> {t('feed.comments', { count: post.replyCount })}
              </span>
            </div>
          </div>

          <div>
            <div className="mb-2 text-xs font-medium text-slate-400">
              {t('feed.comments', { count: orderedReplies.length })}
            </div>
            {orderedReplies.length === 0 ? (
              <div className="rounded-2xl bg-slate-50 py-6 text-center text-xs text-slate-400">
                {t('feed.notificationsEmpty')}
              </div>
            ) : (
              <div className="space-y-2">
                {orderedReplies.map((reply) => {
                  const depth = depthById.get(reply.id) || 0
                  const canDelete = canDeleteFeedItem(
                    { authorType: reply.authorType, authorId: reply.author.id },
                    user?.id,
                    user?.role,
                  )
                  return (
                    <div
                      key={reply.id}
                      style={{ marginLeft: `${depth * 18}px` }}
                      className="rounded-2xl bg-white p-2.5 ring-1 ring-slate-100"
                    >
                      <div className="flex items-center gap-2">
                        <Avatar
                          source={reply.author.avatarUrl}
                          name={reply.author.displayName || '?'}
                          size="sm"
                          online={reply.author.online}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-xs font-semibold text-slate-700">
                            {reply.author.displayName}
                          </div>
                          <div className="text-[10px] text-slate-400">
                            {formatRelativeChatTime(reply.createdAt, t)}
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => setReplyTarget(reply)}
                          className="rounded-full p-1 text-slate-400 hover:bg-slate-100 hover:text-brand-500"
                          aria-label={t('feed.replyTo', { name: reply.author.displayName || '' })}
                        >
                          <Reply size={14} />
                        </button>
                        {canDelete ? (
                          <button
                            type="button"
                            onClick={() => setPendingDeleteReply(reply)}
                            className="rounded-full p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-500"
                            aria-label={t('feed.deleteReply')}
                          >
                            <Trash2 size={14} />
                          </button>
                        ) : null}
                      </div>
                      <CatEmojiText
                        text={reply.content}
                        className="mt-1.5 block whitespace-pre-wrap break-words text-sm text-slate-600"
                      />
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      )}

      <Modal
        open={Boolean(pendingDeleteReply)}
        title={t('feed.deleteReply')}
        onClose={() => setPendingDeleteReply(null)}
        footer={
          <>
            <button
              type="button"
              onClick={() => setPendingDeleteReply(null)}
              className="rounded-xl px-4 py-2 text-sm text-slate-500 hover:bg-slate-100"
            >
              {t('common.cancel')}
            </button>
            <button
              type="button"
              onClick={() => {
                const target = pendingDeleteReply
                setPendingDeleteReply(null)
                if (target && postId) {
                  void useFeedStore.getState().deleteReply(postId, target.id)
                }
              }}
              className="rounded-xl bg-rose-500 px-4 py-2 text-sm text-white"
            >
              {t('common.delete')}
            </button>
          </>
        }
      >
        <div className="text-sm text-slate-500">{t('feed.deleteReplyConfirm')}</div>
      </Modal>
    </Modal>
  )
}
