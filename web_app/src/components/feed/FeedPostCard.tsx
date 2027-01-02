import { useState } from 'react'
import { Heart, MessageCircle, MoreHorizontal, Trash2 } from 'lucide-react'
import type { Attachment, FeedPost } from '../../api/types'
import { useI18n } from '../../i18n'
import { canDeleteFeedItem } from '../../lib/feedLogic'
import { formatRelativeChatTime } from '../../lib/format'
import { Avatar } from '../common/AuthImage'
import { CatEmojiText } from '../common/CatEmojiText'
import { FeedImageGrid } from './FeedImageGrid'

export function FeedPostCard({
  post,
  currentUserId,
  currentRole,
  onOpenDetail,
  onOpenImages,
  onToggleLike,
  onDelete,
  onTagClick,
  onOpenProfile,
}: {
  post: FeedPost
  currentUserId?: string | null
  currentRole?: string | null
  onOpenDetail: () => void
  onOpenImages: (images: Attachment[], index: number) => void
  onToggleLike: () => void
  onDelete: () => void
  onTagClick: (tag: string) => void
  onOpenProfile: (actorType: string, actorId: string) => void
}) {
  const { t } = useI18n()
  const [menuOpen, setMenuOpen] = useState(false)
  const canDelete = canDeleteFeedItem(
    { authorType: post.authorType, authorId: post.author.id },
    currentUserId,
    currentRole,
  )
  const authorName = post.author.displayName || '?'
  return (
    <article
      className="relative rounded-3xl bg-white p-3.5 shadow-sm ring-1 ring-slate-100 transition hover:shadow-panel"
      onClick={onOpenDetail}
    >
      <div className="flex items-center gap-2.5">
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation()
            onOpenProfile(post.authorType, post.author.id)
          }}
          className="rounded-full"
        >
          <Avatar
            source={post.author.avatarUrl}
            name={authorName}
            size="md"
            online={post.author.online}
          />
        </button>
        <div className="min-w-0 flex-1">
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation()
              onOpenProfile(post.authorType, post.author.id)
            }}
            className="block max-w-full truncate text-left text-sm font-semibold text-slate-800"
          >
            {authorName}
          </button>
          <div className="text-[11px] text-slate-400">
            {formatRelativeChatTime(post.createdAt, t)}
          </div>
        </div>
        {canDelete ? (
          <div className="relative">
            <button
              type="button"
              onClick={(event) => {
                event.stopPropagation()
                setMenuOpen((open) => !open)
              }}
              className="rounded-full p-1.5 text-slate-400 hover:bg-slate-100"
              aria-label={t('feed.deletePost')}
            >
              <MoreHorizontal size={17} />
            </button>
            {menuOpen ? (
              <div
                className="absolute right-0 top-8 z-20 w-36 rounded-xl bg-white py-1 shadow-panel ring-1 ring-slate-100"
                onClick={(event) => event.stopPropagation()}
              >
                <button
                  type="button"
                  onClick={() => {
                    setMenuOpen(false)
                    onDelete()
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2 text-xs text-rose-600 hover:bg-rose-50"
                >
                  <Trash2 size={14} /> {t('feed.deletePost')}
                </button>
              </div>
            ) : null}
          </div>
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
            <button
              key={tag}
              type="button"
              onClick={(event) => {
                event.stopPropagation()
                onTagClick(tag)
              }}
              className="rounded-full bg-brand-50 px-2 py-0.5 text-xs text-brand-600"
            >
              #{tag}
            </button>
          ))}
        </div>
      ) : null}

      {post.attachments.length > 0 ? (
        <div className="mt-2.5">
          <FeedImageGrid attachments={post.attachments} onOpenImage={onOpenImages} />
        </div>
      ) : null}

      <div className="mt-3 flex items-center gap-4 border-t border-slate-100 pt-2.5 text-xs text-slate-500">
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation()
            onToggleLike()
          }}
          className={`flex items-center gap-1 rounded-full px-2 py-1 transition ${
            post.likedByMe ? 'text-rose-500' : 'hover:bg-slate-50'
          }`}
        >
          <Heart size={15} fill={post.likedByMe ? 'currentColor' : 'none'} />
          <span>{post.likeCount}</span>
        </button>
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation()
            onOpenDetail()
          }}
          className="flex items-center gap-1 rounded-full px-2 py-1 hover:bg-slate-50"
        >
          <MessageCircle size={15} />
          <span>{t('feed.comments', { count: post.replyCount })}</span>
        </button>
      </div>
    </article>
  )
}
