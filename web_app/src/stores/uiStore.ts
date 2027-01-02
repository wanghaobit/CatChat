import { create } from 'zustand'

export type MainTab = 'chats' | 'contacts' | 'feed'

export interface ToastItem {
  id: number
  message: string
  tone?: 'info' | 'error' | 'success'
}

interface UiState {
  tab: MainTab
  activeConversationId: string | null
  mobileDetailOpen: boolean
  drawerOpen: boolean
  showGlobalAdmin: boolean
  showBotAdminFor: string | null
  feedComposeOpen: boolean
  feedNotificationsOpen: boolean
  toast: ToastItem | null
  setTab: (tab: MainTab) => void
  openConversation: (id: string | null) => void
  closeConversation: () => void
  setDrawerOpen: (open: boolean) => void
  setShowGlobalAdmin: (open: boolean) => void
  setShowBotAdminFor: (botId: string | null) => void
  setFeedComposeOpen: (open: boolean) => void
  setFeedNotificationsOpen: (open: boolean) => void
  showToast: (message: string, tone?: ToastItem['tone']) => void
  dismissToast: () => void
  reset: () => void
}

let toastSequence = 0

export const useUiStore = create<UiState>((set) => ({
  tab: 'chats',
  activeConversationId: null,
  mobileDetailOpen: false,
  drawerOpen: false,
  showGlobalAdmin: false,
  showBotAdminFor: null,
  feedComposeOpen: false,
  feedNotificationsOpen: false,
  toast: null,
  setTab: (tab) => set({ tab }),
  openConversation: (id) =>
    set({
      activeConversationId: id,
      mobileDetailOpen: Boolean(id),
      tab: 'chats',
    }),
  closeConversation: () =>
    set({ activeConversationId: null, mobileDetailOpen: false }),
  setDrawerOpen: (drawerOpen) => set({ drawerOpen }),
  setShowGlobalAdmin: (showGlobalAdmin) => set({ showGlobalAdmin }),
  setShowBotAdminFor: (showBotAdminFor) => set({ showBotAdminFor }),
  setFeedComposeOpen: (feedComposeOpen) => set({ feedComposeOpen }),
  setFeedNotificationsOpen: (feedNotificationsOpen) => set({ feedNotificationsOpen }),
  showToast: (message, tone = 'info') =>
    set({
      toast: { id: ++toastSequence, message, tone },
    }),
  dismissToast: () => set({ toast: null }),
  reset: () =>
    set({
      tab: 'chats',
      activeConversationId: null,
      mobileDetailOpen: false,
      drawerOpen: false,
      showGlobalAdmin: false,
      showBotAdminFor: null,
      feedComposeOpen: false,
      feedNotificationsOpen: false,
      toast: null,
    }),
}))
