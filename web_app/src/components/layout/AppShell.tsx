import { useEffect, useState } from 'react'
import { MessageCircle, RadioTower, Settings, Users } from 'lucide-react'
import { useI18n } from '../../i18n'
import { useAuthStore } from '../../stores/authStore'
import { useUiStore, type MainTab } from '../../stores/uiStore'
import { useWorldStore } from '../../stores/worldStore'
import { AdminPlaceholderModals } from '../admin/AdminModals'
import { ChatsList } from '../chat/ChatsList'
import { ChatRoom } from '../chat/ChatRoom'
import { ContactsView } from '../chat/ContactsView'
import { FeedSidebar, FeedStream } from '../feed/FeedStream'
import { Avatar } from '../common/AuthImage'
import { ToastHost } from '../common/Toast'
import { IosInstallBanner } from '../common/IosInstallBanner'
import { UserDrawer } from './UserDrawer'

function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
    return window.matchMedia(query).matches
  })
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    const media = window.matchMedia(query)
    const listener = () => setMatches(media.matches)
    listener()
    media.addEventListener?.('change', listener)
    return () => media.removeEventListener?.('change', listener)
  }, [query])
  return matches
}

function EmptyWorkspace() {
  const { t } = useI18n()
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 bg-gradient-to-br from-brand-50/60 via-white to-sky-50 p-8 text-center">
      <img src="/icons/icon-192.png" alt="CatChat" className="h-20 w-20 rounded-3xl shadow-panel ring-4 ring-white" />
      <div className="text-lg font-bold text-slate-700">{t('app.name')}</div>
      <div className="max-w-xs text-sm text-slate-400">{t('chats.empty')}</div>
    </div>
  )
}

export function AppShell() {
  const { t } = useI18n()
  const isDesktop = useMediaQuery('(min-width: 768px)')
  const tab = useUiStore((state) => state.tab)
  const setTab = useUiStore((state) => state.setTab)
  const activeConversationId = useUiStore((state) => state.activeConversationId)
  const mobileDetailOpen = useUiStore((state) => state.mobileDetailOpen)
  const setDrawerOpen = useUiStore((state) => state.setDrawerOpen)
  const user = useAuthStore((state) => state.user)
  const worldSupported = useWorldStore((state) => state.supported)
  const view = useWorldStore((state) => state.view)

  const tabs: { id: MainTab; label: string; icon: typeof MessageCircle }[] = [
    { id: 'chats', label: t('nav.chats'), icon: MessageCircle },
    { id: 'contacts', label: t('nav.contacts'), icon: Users },
    { id: 'feed', label: t('nav.feed'), icon: RadioTower },
  ]

  const renderList = (onOpenUser?: () => void) => {
    if (tab === 'contacts') return <ContactsView />
    if (tab === 'feed') return <FeedStream embedded />
    return <ChatsList onOpenUser={onOpenUser} />
  }

  if (!isDesktop) {
    return (
      <div className="app-viewport relative flex flex-col overflow-hidden bg-white">
        <IosInstallBanner />
        <div className="min-h-0 flex-1">
          {activeConversationId && mobileDetailOpen ? (
            <ChatRoom conversationId={activeConversationId} />
          ) : (
            renderList(() => setDrawerOpen(true))
          )}
        </div>
        {!(activeConversationId && mobileDetailOpen) ? (
          <nav className="safe-bottom flex shrink-0 items-center justify-around border-t border-slate-200 bg-white/95 px-2 pb-1 pt-1 backdrop-blur">
            {tabs.map((item) => {
              const Icon = item.icon
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTab(item.id)}
                  className={`flex flex-1 flex-col items-center gap-0.5 rounded-xl py-1.5 text-[10px] ${
                    tab === item.id ? 'text-brand-600' : 'text-slate-400'
                  }`}
                >
                  <Icon size={21} strokeWidth={tab === item.id ? 2.4 : 2} />
                  <span>{item.label}</span>
                </button>
              )
            })}
          </nav>
        ) : null}
        <UserDrawer />
        <AdminPlaceholderModals />
        <ToastHost />
      </div>
    )
  }

  return (
    <div className="app-viewport flex overflow-hidden bg-white">
      <IosInstallBanner />
      <aside className="flex w-16 shrink-0 flex-col items-center gap-3 border-r border-slate-100 bg-slate-50/80 py-3">
        <button
          type="button"
          onClick={() => setDrawerOpen(true)}
          className="rounded-full"
          aria-label={t('drawer.title')}
        >
          <Avatar source={user?.avatarUrl} name={user?.displayName || 'Me'} size="md" />
        </button>
        <div className="mt-2 flex flex-1 flex-col items-center gap-2">
          {tabs.map((item) => {
            const Icon = item.icon
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                title={item.label}
                aria-label={item.label}
                className={`flex h-11 w-11 items-center justify-center rounded-2xl transition ${
                  tab === item.id
                    ? 'bg-brand-500 text-white shadow-sm'
                    : 'text-slate-400 hover:bg-white hover:text-brand-500'
                }`}
              >
                <Icon size={20} />
              </button>
            )
          })}
          {worldSupported && view?.enabled ? (
            <div
              className="mt-1 flex h-8 w-8 items-center justify-center rounded-full bg-sky-100 text-sky-500"
              title={view.self?.location || view.location || t('nav.world')}
            >
              <RadioTower size={15} />
            </div>
          ) : null}
        </div>
        <button
          type="button"
          onClick={() => setDrawerOpen(true)}
          className="flex h-11 w-11 items-center justify-center rounded-2xl text-slate-400 hover:bg-white hover:text-brand-500"
          title={t('nav.settings')}
        >
          <Settings size={20} />
        </button>
      </aside>
      {tab === 'feed' ? (
        <>
          <section className="flex w-[340px] min-w-[300px] max-w-[360px] shrink-0 flex-col border-r border-slate-100">
            <FeedSidebar />
          </section>
          <main className="relative min-w-0 flex-1">
            <FeedStream />
          </main>
        </>
      ) : (
        <>
          <section className="flex w-[340px] min-w-[300px] max-w-[360px] shrink-0 flex-col border-r border-slate-100">
            {renderList(() => setDrawerOpen(true))}
          </section>
          <main className="relative min-w-0 flex-1">
            {activeConversationId ? (
              <ChatRoom conversationId={activeConversationId} />
            ) : (
              <EmptyWorkspace />
            )}
          </main>
        </>
      )}
      <UserDrawer />
      <AdminPlaceholderModals />
      <ToastHost />
    </div>
  )
}
