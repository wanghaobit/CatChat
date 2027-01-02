import { useEffect, useMemo, useState } from 'react'
import {
  CheckCheck,
  MessageCirclePlus,
  Pin,
  Plus,
  Radio,
  Search,
  Users,
} from 'lucide-react'
import { http } from '../../api/http'
import type { Conversation } from '../../api/types'
import { useI18n } from '../../i18n'
import { formatRelativeChatTime } from '../../lib/format'
import { isWorldConversationKind } from '../../lib/worldLogic'
import { useAuthStore } from '../../stores/authStore'
import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'
import { Avatar } from '../common/AuthImage'
import { CatEmojiText } from '../common/CatEmojiText'
import { Modal } from '../common/Modal'

export function ChatsList({ onOpenUser }: { onOpenUser?: () => void }) {
  const { t } = useI18n()
  const user = useAuthStore((state) => state.user)
  const conversations = useChatStore((state) => state.conversations)
  const closing = useChatStore((state) => state.closing)
  const loaded = useChatStore((state) => state.conversationsLoaded)
  const bots = useChatStore((state) => state.bots)
  const activeId = useUiStore((state) => state.activeConversationId)
  const openConversation = useUiStore((state) => state.openConversation)
  const setDrawerOpen = useUiStore((state) => state.setDrawerOpen)
  const showToast = useUiStore((state) => state.showToast)
  const [query, setQuery] = useState('')
  const [showNewGroup, setShowNewGroup] = useState(false)

  useEffect(() => {
    if (bots.length === 0) {
      void useChatStore.getState().loadDirectory()
    }
  }, [bots.length])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return conversations
    return conversations.filter((conversation) => {
      const title = conversation.title || ''
      const preview = conversation.lastMessage?.text || ''
      const names = (conversation.members || [])
        .map((member) => member.profile.displayName || '')
        .join(' ')
      return `${title} ${preview} ${names}`.toLowerCase().includes(q)
    })
  }, [conversations, query])

  const open = (conversation: Conversation) => {
    openConversation(conversation.id)
    useChatStore.getState().markRead(conversation.id)
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-white">
      <header className="safe-top flex shrink-0 items-center gap-2 border-b border-slate-100 px-3 py-2.5">
        <button
          type="button"
          onClick={() => {
            if (onOpenUser) onOpenUser()
            else setDrawerOpen(true)
          }}
          className="rounded-full"
          aria-label={t('drawer.title')}
        >
          {user ? (
            <Avatar
              source={user.avatarUrl}
              name={user.displayName || user.username || 'Me'}
              size="md"
            />
          ) : null}
        </button>
        <h1 className="min-w-0 flex-1 truncate text-lg font-bold text-slate-800">
          {t('chats.title')}
        </h1>
        <button
          type="button"
          onClick={() => setShowNewGroup(true)}
          className="flex h-9 w-9 items-center justify-center rounded-full bg-brand-500 text-white shadow-sm active:scale-95"
          aria-label={t('chats.newGroup')}
        >
          <Plus size={19} />
        </button>
      </header>
      <div className="shrink-0 px-3 pb-2 pt-2">
        <div className="flex items-center gap-2 rounded-2xl bg-slate-100 px-3 py-2">
          <Search size={16} className="text-slate-400" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('common.search')}
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-slate-400"
          />
        </div>
      </div>
      <div className="chat-scroll min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {!loaded ? (
          <div className="py-16 text-center text-xs text-slate-400">{t('chats.loading')}</div>
        ) : filtered.length === 0 ? (
          <div className="flex flex-col items-center gap-2 py-16 text-center text-xs text-slate-400">
            <MessageCirclePlus size={30} className="text-slate-300" />
            <span>{t('chats.empty')}</span>
          </div>
        ) : (
          <div className="space-y-0.5">
            {filtered.map((conversation) => {
              const isWorld = isWorldConversationKind(conversation.kind)
              const other = (conversation.members || []).find(
                (member) => !(member.type === 'user' && member.profile.id === user?.id),
              )
              const title =
                conversation.type === 'group'
                  ? conversation.title?.trim() || t('chats.groupDefault')
                  : other?.profile.displayName?.trim() ||
                    conversation.title?.trim() ||
                    t('chats.directTitle')
              const preview = conversation.lastMessage
                ? conversation.lastMessage.deleted || conversation.lastMessage.deletedOnServer
                  ? t('chat.deletedMessage')
                  : conversation.lastMessage.text?.trim() ||
                    (conversation.lastMessage.type === 'image'
                      ? `[${t('chat.image_tab')}]`
                      : conversation.lastMessage.type === 'audio'
                        ? `[${t('chat.recordVoice')}]`
                        : conversation.lastMessage.type === 'file'
                          ? `[${t('chat.file_tab')}]`
                          : `[${t('chat.unsupportedMessage')}]`)
                : conversation.draft
                  ? `[${t('common.edit')}] ${conversation.draft}`
                  : t('chats.noMessages')
              const unread = conversation.unreadCount || 0
              const isClosing = Boolean(closing[conversation.id]) || Boolean(conversation.closingAt)
              const pinned = Boolean(conversation.pinned || conversation.settings?.pinned)
              return (
                <div
                  key={conversation.id}
                  className={`group relative flex items-center gap-2.5 rounded-2xl px-2.5 py-2.5 transition ${
                    activeId === conversation.id
                      ? 'bg-brand-50/90 ring-1 ring-brand-100'
                      : 'hover:bg-slate-50'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => open(conversation)}
                    className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
                  >
                    <div className="relative">
                      <Avatar
                        source={conversation.avatarUrl || other?.profile.avatarUrl}
                        name={title}
                        size="md"
                        online={other?.profile.online}
                      />
                      {isWorld ? (
                        <span className="absolute -bottom-1 -left-1 flex h-4 w-4 items-center justify-center rounded-full bg-amber-400 text-white shadow">
                          <Radio size={10} />
                        </span>
                      ) : null}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate text-sm font-semibold text-slate-800">
                          {title}
                        </span>
                        {isWorld ? (
                          <span className="shrink-0 rounded-full bg-amber-100 px-1.5 py-0.5 text-[9px] font-semibold uppercase text-amber-700">
                            {t('chats.worldBadge')}
                          </span>
                        ) : null}
                        {pinned ? <Pin size={11} className="shrink-0 text-brand-400" /> : null}
                        <span className="ml-auto shrink-0 text-[10px] text-slate-400">
                          {formatRelativeChatTime(conversation.lastMessage?.createdAt || conversation.updatedAt, t)}
                        </span>
                      </div>
                      <div className="mt-0.5 flex items-center gap-1.5">
                        <span className="min-w-0 flex-1 truncate text-xs text-slate-500">
                          <CatEmojiText text={preview} inlineSize={16} />
                        </span>
                        {isClosing ? (
                          <span className="shrink-0 rounded-full bg-rose-50 px-1.5 py-0.5 text-[9px] text-rose-500">
                            {t('chats.closingSoon')}
                          </span>
                        ) : null}
                        {unread > 0 ? (
                          <span className="flex h-5 min-w-5 shrink-0 items-center justify-center rounded-full bg-brand-500 px-1.5 text-[10px] font-semibold text-white">
                            {unread > 99 ? '99+' : unread}
                          </span>
                        ) : null}
                      </div>
                    </div>
                  </button>
                  <div className="absolute right-2 top-1 hidden items-center gap-1 rounded-full bg-white/95 px-1 py-0.5 shadow ring-1 ring-slate-100 group-hover:flex">
                    <button
                      type="button"
                      onClick={(event) => {
                        event.stopPropagation()
                        useChatStore.getState().togglePin(conversation.id)
                      }}
                      className="rounded-full p-1 text-slate-400 hover:text-brand-500"
                      title={pinned ? t('chats.unpin') : t('chats.pin')}
                    >
                      <Pin size={12} />
                    </button>
                    <button
                      type="button"
                      onClick={(event) => {
                        event.stopPropagation()
                        useChatStore.getState().markRead(conversation.id)
                      }}
                      className="rounded-full p-1 text-slate-400 hover:text-emerald-500"
                      title={t('chats.markRead')}
                    >
                      <CheckCheck size={12} />
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>
      <NewGroupModal open={showNewGroup} onClose={() => setShowNewGroup(false)} />
    </div>
  )
}

function NewGroupModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useI18n()
  const bots = useChatStore((state) => state.bots)
  const showToast = useUiStore((state) => state.showToast)
  const [title, setTitle] = useState('')
  const [selectedBots, setSelectedBots] = useState<string[]>([])
  const [submitting, setSubmitting] = useState(false)

  const create = async () => {
    const name = title.trim()
    if (!name || submitting) return
    setSubmitting(true)
    try {
      const response = await http.post<{ conversation: Conversation }>('/api/conversations', {
        type: 'group',
        title: name,
        userIds: [],
        botIds: selectedBots,
      })
      await useChatStore.getState().refreshConversations()
      useUiStore.getState().openConversation(response.conversation.id)
      setTitle('')
      setSelectedBots([])
      onClose()
    } catch {
      showToast(t('common.error'), 'error')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title={t('chats.newGroup')}
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl px-4 py-2 text-sm text-slate-500 hover:bg-slate-100"
          >
            {t('common.cancel')}
          </button>
          <button
            type="button"
            disabled={!title.trim() || submitting}
            onClick={() => {
              void create()
            }}
            className="rounded-xl bg-brand-500 px-4 py-2 text-sm font-medium text-white disabled:opacity-40"
          >
            {submitting ? t('common.saving') : t('chats.create')}
          </button>
        </>
      }
    >
      <div className="space-y-3">
        <input
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          placeholder={t('chats.groupName')}
          className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm outline-none focus:border-brand-300"
        />
        {bots.length > 0 ? (
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5 text-xs text-slate-400">
              <Users size={14} /> {t('chats.selectBots')}
            </div>
            <div className="max-h-52 space-y-1 overflow-y-auto">
              {bots.map((bot) => {
                const checked = selectedBots.includes(bot.id)
                return (
                  <label
                    key={bot.id}
                    className={`flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-sm ${
                      checked ? 'bg-brand-50 text-brand-700' : 'hover:bg-slate-50'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={(event) => {
                        setSelectedBots((prev) =>
                          event.target.checked
                            ? [...prev, bot.id]
                            : prev.filter((id) => id !== bot.id),
                        )
                      }}
                    />
                    <Avatar source={bot.avatarUrl} name={bot.displayName} size="sm" online={bot.online} />
                    <span className="truncate">{bot.displayName || bot.accountId}</span>
                  </label>
                )
              })}
            </div>
          </div>
        ) : null}
      </div>
    </Modal>
  )
}
