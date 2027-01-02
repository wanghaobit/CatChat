import { useEffect } from 'react'
import { Bell, CheckCheck } from 'lucide-react'
import { useI18n } from '../../i18n'
import { formatRelativeChatTime } from '../../lib/format'
import { useFeedStore } from '../../stores/feedStore'
import { Avatar } from '../common/AuthImage'
import { Modal } from '../common/Modal'

export function FeedNotificationsModal({
  open,
  onClose,
  onOpenPost,
}: {
  open: boolean
  onClose: () => void
  onOpenPost: (postId: string) => void
}) {
  const { t } = useI18n()
  const notifications = useFeedStore((state) => state.notifications)
  const loading = useFeedStore((state) => state.notificationsLoading)
  const unreadCount = useFeedStore((state) => state.unreadCount)

  useEffect(() => {
    if (!open) return
    void useFeedStore.getState().loadNotifications()
  }, [open])

  return (
    <Modal
      open={open}
      title={t('feed.notifications')}
      onClose={onClose}
      footer={
        <button
          type="button"
          disabled={unreadCount <= 0}
          onClick={() => {
            void useFeedStore.getState().markNotificationsRead({ all: true })
          }}
          className="flex items-center gap-1.5 rounded-xl bg-brand-500 px-4 py-2 text-sm text-white disabled:opacity-40"
        >
          <CheckCheck size={16} /> {t('feed.markAllRead')}
        </button>
      }
    >
      {loading && notifications.length === 0 ? (
        <div className="py-8 text-center text-sm text-slate-400">{t('common.loading')}</div>
      ) : notifications.length === 0 ? (
        <div className="flex flex-col items-center gap-2 py-10 text-sm text-slate-400">
          <Bell size={24} className="text-slate-300" />
          {t('feed.notificationsEmpty')}
        </div>
      ) : (
        <div className="space-y-1">
          {notifications.map((notification) => (
            <button
              key={notification.id}
              type="button"
              onClick={() => {
                if (!notification.read) {
                  void useFeedStore.getState().markNotificationsRead({ ids: [notification.id] })
                }
                onOpenPost(notification.postId)
                onClose()
              }}
              className={`flex w-full items-start gap-2.5 rounded-xl px-2.5 py-2 text-left transition hover:bg-slate-50 ${
                notification.read ? 'opacity-70' : 'bg-brand-50/60'
              }`}
            >
              <Avatar
                source={notification.actor.avatarUrl}
                name={notification.actor.displayName || '?'}
                size="sm"
              />
              <div className="min-w-0 flex-1">
                <div className="text-xs text-slate-700">
                  <span className="font-semibold">{notification.actor.displayName}</span>{' '}
                  {notification.kind === 'like'
                    ? t('feed.like')
                    : notification.kind === 'mention'
                      ? '@'
                      : t('feed.comment')}
                </div>
                {notification.preview ? (
                  <div className="mt-0.5 truncate text-[11px] text-slate-400">
                    {notification.preview}
                  </div>
                ) : null}
                <div className="mt-0.5 text-[10px] text-slate-400">
                  {formatRelativeChatTime(notification.createdAt, t)}
                </div>
              </div>
              {!notification.read ? (
                <span className="mt-1 h-2 w-2 shrink-0 rounded-full bg-brand-500" />
              ) : null}
            </button>
          ))}
        </div>
      )}
    </Modal>
  )
}
