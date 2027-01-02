import { useEffect, useState } from 'react'
import {
  Bell,
  Bot,
  Globe2,
  LogOut,
  MapPin,
  Pencil,
  Settings,
  Shield,
  UserRound,
  X,
} from 'lucide-react'
import { SUPPORTED_LOCALES, errorMessage, useI18n, type Locale } from '../../i18n'
import { http } from '../../api/http'
import { useAuthStore } from '../../stores/authStore'
import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'
import { useWorldStore } from '../../stores/worldStore'
import { Avatar } from '../common/AuthImage'
import { Modal } from '../common/Modal'
import { WorldStatusSheet } from '../profile/WorldStatusSheet'
import { ProfileEditModal } from './ProfileEditModal'

const LOCALE_LABEL: Record<Locale, string> = {
  'zh-CN': '简体中文',
  'zh-TW': '繁體中文',
  en: 'English',
}

export function UserDrawer() {
  const { locale, setLocale, t } = useI18n()
  const open = useUiStore((state) => state.drawerOpen)
  const setOpen = useUiStore((state) => state.setDrawerOpen)
  const setShowGlobalAdmin = useUiStore((state) => state.setShowGlobalAdmin)
  const setShowBotAdminFor = useUiStore((state) => state.setShowBotAdminFor)
  const showToast = useUiStore((state) => state.showToast)
  const user = useAuthStore((state) => state.user)
  const logout = useAuthStore((state) => state.logout)
  const bots = useChatStore((state) => state.bots)
  const worldSupported = useWorldStore((state) => state.supported)
  const worldView = useWorldStore((state) => state.view)
  const leaveWorld = useWorldStore((state) => state.leaveWorld)
  const [confirmLogout, setConfirmLogout] = useState(false)
  const [notificationsOn, setNotificationsOn] = useState(false)
  const [showWorldSheet, setShowWorldSheet] = useState(false)
  const [showProfileEdit, setShowProfileEdit] = useState(false)
  const [worldEnabled, setWorldEnabled] = useState(false)
  const [worldToggleLoading, setWorldToggleLoading] = useState(false)

  useEffect(() => {
    try {
      setNotificationsOn(localStorage.getItem('catchat.notifications.enabled') === '1')
    } catch {
      // ignore
    }
  }, [open])

  useEffect(() => {
    if (open) setWorldEnabled(Boolean(worldView?.enabled))
  }, [open, worldView?.enabled])

  if (!open) return null
  const isAdmin = user?.role === 'admin'

  const toggleWorldState = async () => {
    if (worldToggleLoading) return
    const target = !worldEnabled
    setWorldToggleLoading(true)
    try {
      await http.put('/api/admin/runtime/global', {
        worldStateEnabled: target,
      })
      setWorldEnabled(target)
      await useWorldStore.getState().loadWorld()
      await useChatStore.getState().refreshConversations().catch(() => undefined)
      showToast(t('drawer.worldToggleSaved'), 'success')
    } catch {
      showToast(t('drawer.worldToggleFailed'), 'error')
    } finally {
      setWorldToggleLoading(false)
    }
  }

  const toggleNotifications = async () => {
    if (typeof Notification === 'undefined') {
      showToast(errorMessage(locale, 'unknown'), 'error')
      return
    }
    if (Notification.permission !== 'granted') {
      const result = await Notification.requestPermission()
      if (result !== 'granted') return
    }
    const next = !notificationsOn
    setNotificationsOn(next)
    try {
      localStorage.setItem('catchat.notifications.enabled', next ? '1' : '0')
    } catch {
      // ignore
    }
  }

  return (
    <>
      <div className="fixed inset-0 z-40 bg-slate-900/30" onClick={() => setOpen(false)} />
      <aside className="safe-top safe-bottom fixed inset-y-0 left-0 z-50 flex w-72 max-w-[86vw] flex-col bg-white shadow-panel">
        <div className="flex items-start justify-end p-2">
          <button
            type="button"
            onClick={() => setOpen(false)}
            className="rounded-full p-1.5 text-slate-400 hover:bg-slate-100"
            aria-label={t('common.close')}
          >
            <X size={18} />
          </button>
        </div>
        <div className="px-4 pb-4">
          <div className="flex items-center gap-3">
            <Avatar
              source={user?.avatarUrl}
              name={user?.displayName || user?.username || 'Me'}
              size="lg"
            />
            <div className="min-w-0 flex-1">
              <div className="truncate text-base font-semibold text-slate-800">
                {user?.displayName || user?.username}
              </div>
              <div className="flex items-center gap-1 text-xs text-slate-400">
                {isAdmin ? <Shield size={12} /> : <UserRound size={12} />}
                {isAdmin ? t('drawer.roleAdmin') : user?.username}
              </div>
            </div>
            <button
              type="button"
              onClick={() => setShowProfileEdit(true)}
              className="flex h-9 w-9 items-center justify-center rounded-full bg-slate-100 text-slate-500 hover:bg-brand-50 hover:text-brand-600"
              aria-label={t('drawer.editProfile')}
              title={t('drawer.editProfile')}
            >
              <Pencil size={15} />
            </button>
          </div>
        </div>

        <div className="chat-scroll min-h-0 flex-1 space-y-4 overflow-y-auto px-4 pb-4">
          <section>
            <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-400">
              <Globe2 size={14} /> {t('drawer.language')}
            </div>
            <div className="grid grid-cols-3 gap-1.5">
              {SUPPORTED_LOCALES.map((item) => (
                <button
                  key={item}
                  type="button"
                  onClick={() => setLocale(item)}
                  className={`rounded-xl px-2 py-2 text-xs ${
                    locale === item
                      ? 'bg-brand-500 text-white'
                      : 'bg-slate-50 text-slate-500 hover:bg-slate-100'
                  }`}
                >
                  {LOCALE_LABEL[item]}
                </button>
              ))}
            </div>
          </section>

          <section className="space-y-1">
            <button
              type="button"
              onClick={() => {
                void toggleNotifications()
              }}
              className="flex w-full items-center gap-2 rounded-xl px-2 py-2 text-left text-sm text-slate-600 hover:bg-slate-50"
            >
              <Bell size={16} className="text-slate-400" />
              <span className="flex-1">{t('drawer.notifications')}</span>
              <span
                className={`h-5 w-9 rounded-full p-0.5 transition ${
                  notificationsOn ? 'bg-brand-500' : 'bg-slate-200'
                }`}
              >
                <span
                  className={`block h-4 w-4 rounded-full bg-white transition ${
                    notificationsOn ? 'translate-x-4' : ''
                  }`}
                />
              </span>
            </button>
            {isAdmin && worldSupported ? (
              <button
                type="button"
                disabled={worldToggleLoading}
                onClick={() => {
                  void toggleWorldState()
                }}
                className="flex w-full items-center gap-2 rounded-xl px-2 py-3 text-left text-sm text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                <Globe2 size={16} className="text-emerald-500" />
                <span className="flex-1">{t('drawer.worldToggle')}</span>
                <span
                  className={`h-5 w-9 rounded-full p-0.5 transition ${
                    worldEnabled ? 'bg-brand-500' : 'bg-slate-200'
                  }`}
                >
                  <span
                    className={`block h-4 w-4 rounded-full bg-white transition ${
                      worldEnabled ? 'translate-x-4' : ''
                    }`}
                  />
                </span>
              </button>
            ) : null}
            {worldSupported && worldView?.enabled ? (
              <button
                type="button"
                onClick={() => setShowWorldSheet(true)}
                className="flex w-full items-start gap-2 rounded-xl px-2 py-3 text-left text-sm text-slate-600 hover:bg-slate-50"
              >
                <MapPin size={16} className="mt-0.5 shrink-0 text-sky-500" />
                <span className="min-w-0 flex-1">
                  <span className="block">{t('drawer.worldStatus')}</span>
                  <span className="block truncate text-[11px] text-slate-400">
                    {worldView.self?.location || worldView.location || '-'}
                  </span>
                </span>
              </button>
            ) : null}
          </section>

          {isAdmin ? (
            <section className="space-y-1 border-t border-slate-100 pt-3">
              <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-slate-400">
                <Settings size={14} /> {t('admin.title')}
              </div>
              <button
                type="button"
                onClick={() => {
                  setOpen(false)
                  setShowGlobalAdmin(true)
                }}
                className="flex w-full items-center gap-2 rounded-xl px-2 py-2 text-left text-sm text-slate-600 hover:bg-slate-50"
              >
                <Settings size={16} className="text-brand-500" />
                {t('drawer.adminGlobal')}
              </button>
              {bots.slice(0, 4).map((bot) => (
                <button
                  key={bot.id}
                  type="button"
                  onClick={() => {
                    setOpen(false)
                    setShowBotAdminFor(bot.id)
                  }}
                  className="flex w-full items-center gap-2 rounded-xl px-2 py-2 text-left text-sm text-slate-600 hover:bg-slate-50"
                >
                  <Bot size={16} className="text-slate-400" />
                  <span className="truncate">{bot.displayName}</span>
                </button>
              ))}
            </section>
          ) : null}
        </div>

        <div className="border-t border-slate-100 p-3">
          <button
            type="button"
            onClick={() => setConfirmLogout(true)}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-rose-50 py-2.5 text-sm font-medium text-rose-600"
          >
            <LogOut size={16} /> {t('drawer.logout')}
          </button>
        </div>
      </aside>

      <WorldStatusSheet
        open={showWorldSheet}
        onClose={() => setShowWorldSheet(false)}
      />

      <ProfileEditModal
        open={showProfileEdit}
        onClose={() => setShowProfileEdit(false)}
      />

      <Modal
        open={confirmLogout}
        title={t('drawer.logout')}
        onClose={() => setConfirmLogout(false)}
        footer={
          <>
            <button
              type="button"
              onClick={() => setConfirmLogout(false)}
              className="rounded-xl px-4 py-2 text-sm text-slate-500 hover:bg-slate-100"
            >
              {t('common.cancel')}
            </button>
            <button
              type="button"
              onClick={() => {
                setConfirmLogout(false)
                setOpen(false)
                logout()
              }}
              className="rounded-xl bg-rose-500 px-4 py-2 text-sm text-white"
            >
              {t('drawer.logout')}
            </button>
          </>
        }
      >
        <div className="text-sm text-slate-500">{t('drawer.logoutConfirm')}</div>
      </Modal>
    </>
  )
}
