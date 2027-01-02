import { useEffect, useMemo, useState } from 'react'
import { MessageCircle, Search, Users } from 'lucide-react'
import { http } from '../../api/http'
import type { BotProfile, UserProfile } from '../../api/types'
import { useI18n } from '../../i18n'
import { useAuthStore } from '../../stores/authStore'
import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'
import { Avatar } from '../common/AuthImage'
import { ProfileModal } from './ProfileModal'

export function ContactsView() {
  const { t } = useI18n()
  const user = useAuthStore((state) => state.user)
  const bots = useChatStore((state) => state.bots)
  const users = useChatStore((state) => state.users)
  const showToast = useUiStore((state) => state.showToast)
  const openConversation = useUiStore((state) => state.openConversation)
  const [query, setQuery] = useState('')
  const [profile, setProfile] = useState<{ type: 'user' | 'bot'; id: string } | null>(null)
  const [startingId, setStartingId] = useState<string | null>(null)

  useEffect(() => {
    void useChatStore.getState().loadDirectory()
  }, [])

  const filteredBots = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return bots
    return bots.filter((bot) =>
      `${bot.displayName} ${bot.accountId || ''} ${bot.bio || ''}`.toLowerCase().includes(q),
    )
  }, [bots, query])
  const filteredUsers = useMemo(() => {
    const q = query.trim().toLowerCase()
    return users
      .filter((item) => item.id !== user?.id)
      .filter((item) =>
        !q ? true : `${item.displayName} ${item.username || ''} ${item.bio || ''}`.toLowerCase().includes(q),
      )
  }, [users, query, user?.id])

  const startDirect = async (type: 'user' | 'bot', id: string) => {
    if (startingId) return
    setStartingId(id)
    try {
      const payload =
        type === 'user'
          ? { type: 'direct', userIds: [id] }
          : { type: 'direct', botIds: [id] }
      const response = await http.post<{ conversation: { id: string } }>(
        '/api/conversations',
        payload,
      )
      await useChatStore.getState().refreshConversations()
      openConversation(response.conversation.id)
    } catch {
      showToast(t('common.error'), 'error')
    } finally {
      setStartingId(null)
    }
  }

  const renderBot = (bot: BotProfile) => (
    <div key={`bot-${bot.id}`} className="group flex items-center gap-3 rounded-2xl px-2 py-2.5 hover:bg-slate-50">
      <button type="button" onClick={() => setProfile({ type: 'bot', id: bot.id })} className="shrink-0 rounded-full">
        <Avatar source={bot.avatarUrl} name={bot.displayName} size="md" online={bot.online} />
      </button>
      <button
        type="button"
        onClick={() => setProfile({ type: 'bot', id: bot.id })}
        className="min-w-0 flex-1 text-left"
      >
        <div className="flex items-center gap-1.5">
          <span className="truncate text-sm font-medium text-slate-700">
            {bot.displayName || bot.accountId}
          </span>
          {bot.statusEmoji || bot.statusText ? (
            <span className="truncate text-[11px] text-slate-400">
              {bot.statusEmoji} {bot.statusText}
            </span>
          ) : null}
        </div>
        <div className="truncate text-xs text-slate-400">{bot.bio || bot.accountId}</div>
      </button>
      <button
        type="button"
        disabled={startingId === bot.id}
        onClick={() => {
          void startDirect('bot', bot.id)
        }}
        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand-50 text-brand-600 opacity-100 transition hover:bg-brand-100 md:opacity-70 md:group-hover:opacity-100"
        aria-label={t('contacts.startChat')}
      >
        <MessageCircle size={17} />
      </button>
    </div>
  )

  const renderUser = (item: UserProfile) => (
    <div key={`user-${item.id}`} className="group flex items-center gap-3 rounded-2xl px-2 py-2.5 hover:bg-slate-50">
      <button type="button" onClick={() => setProfile({ type: 'user', id: item.id })} className="shrink-0 rounded-full">
        <Avatar source={item.avatarUrl} name={item.displayName} size="md" online={item.online} />
      </button>
      <button
        type="button"
        onClick={() => setProfile({ type: 'user', id: item.id })}
        className="min-w-0 flex-1 text-left"
      >
        <div className="truncate text-sm font-medium text-slate-700">{item.displayName}</div>
        <div className="truncate text-xs text-slate-400">{item.bio || item.username}</div>
      </button>
      <button
        type="button"
        disabled={startingId === item.id}
        onClick={() => {
          void startDirect('user', item.id)
        }}
        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand-50 text-brand-600 transition hover:bg-brand-100"
        aria-label={t('contacts.startChat')}
      >
        <MessageCircle size={17} />
      </button>
    </div>
  )

  return (
    <div className="flex h-full min-h-0 flex-col bg-white">
      <header className="safe-top shrink-0 border-b border-slate-100 px-4 py-3">
        <h1 className="text-lg font-bold text-slate-800">{t('contacts.title')}</h1>
        <p className="mt-0.5 text-xs text-slate-400">{t('contacts.subtitle')}</p>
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
      <div className="chat-scroll min-h-0 flex-1 overflow-y-auto px-2 pb-4">
        <div className="mb-1.5 mt-1 flex items-center gap-1.5 px-2 text-xs text-slate-400">
          <Users size={14} /> Bots · {filteredBots.length}
        </div>
        <div className="space-y-0.5">{filteredBots.map(renderBot)}</div>
        <div className="mb-1.5 mt-4 flex items-center gap-1.5 px-2 text-xs text-slate-400">
          <Users size={14} /> {t('nav.contacts')} · {filteredUsers.length}
        </div>
        <div className="space-y-0.5">{filteredUsers.map(renderUser)}</div>
      </div>
      <ProfileModal
        open={Boolean(profile)}
        actorType={profile?.type || ''}
        actorId={profile?.id || ''}
        onClose={() => setProfile(null)}
      />
    </div>
  )
}
