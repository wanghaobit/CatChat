import { useEffect, useRef } from 'react'
import { advanceDeletionCursor, ChatWebSocketClient, syncOfflineDeletions } from './api/ws'
import { getWindowOrigin } from './api/http'
import { useLocaleStore, translate } from './i18n'
import { closingReasonMessageKey } from './lib/worldLogic'
import { AppShell } from './components/layout/AppShell'
import { LoginScreen } from './components/LoginScreen'
import { useAuthStore } from './stores/authStore'
import { useChatStore } from './stores/chatStore'
import { useFeedStore } from './stores/feedStore'
import { currentStickerScopeKey, useStickerStore } from './stores/stickerStore'
import { useUiStore } from './stores/uiStore'
import { useWorldStore } from './stores/worldStore'

export default function App() {
  const token = useAuthStore((state) => state.token)
  const user = useAuthStore((state) => state.user)
  const initializing = useAuthStore((state) => state.initializing)
  const hydrate = useAuthStore((state) => state.hydrate)
  const wsRef = useRef<ChatWebSocketClient | null>(null)

  useEffect(() => {
    void hydrate()
  }, [hydrate])

  useEffect(() => {
    if (!token || !user?.id) {
      wsRef.current?.disconnect()
      wsRef.current = null
      useChatStore.getState().reset()
      useFeedStore.getState().reset()
      useWorldStore.getState().reset()
      useStickerStore.getState().clear()
      return
    }
    const origin = getWindowOrigin()
    const userId = user.id
    void useStickerStore.getState().loadForScope(currentStickerScopeKey(userId, origin))
    void useChatStore.getState().loadDirectory()
    void useChatStore.getState().refreshConversations().catch(() => undefined)
    void useWorldStore.getState().loadWorld()
    void useFeedStore.getState().loadUnreadCount()

    const refreshAfterReconnect = async () => {
      try {
        await useChatStore.getState().refreshConversations()
      } catch {
        // best effort
      }
      void useChatStore.getState().loadDirectory()
      try {
        await syncOfflineDeletions({
          origin,
          userId,
          onDeletion: (item) => {
            useChatStore
              .getState()
              .applyDeletion(item.messageId, item.conversationId, item.deletedAt)
          },
        })
      } catch {
        // offline deletion sync is best effort
      }
      const activeId = useUiStore.getState().activeConversationId
      if (activeId) {
        void useChatStore.getState().loadMessages(activeId).catch(() => undefined)
      }
      void useWorldStore.getState().loadWorld()
      void useFeedStore.getState().loadPosts({ reset: true }).catch(() => undefined)
      void useFeedStore.getState().loadUnreadCount()
    }

    const handleEvent = (event: Parameters<typeof storeHandleEvent>[0]) => {
      const chatStore = useChatStore.getState()
      const previousWorldEnabled = useWorldStore.getState().view?.enabled
      chatStore.handleWsEvent(event)
      if (event.type.startsWith('feed.')) {
        useFeedStore.getState().handleWsEvent(event)
      }
      if (event.type === 'message.deleted' && event.messageId) {
        advanceDeletionCursor(origin, userId, event.deletedAt, event.messageId)
      } else if (event.type === 'world.view.updated') {
        useWorldStore.getState().applyWorldView(event.view || null)
        if (previousWorldEnabled !== event.view?.enabled) {
          void useChatStore.getState().refreshConversations().catch(() => undefined)
        }
      } else if (event.type === 'conversation.archived' && event.conversationId) {
        const convId = String(event.conversationId)
        if (useUiStore.getState().activeConversationId === convId) {
          useUiStore.getState().closeConversation()
        }
        const locale = useLocaleStore.getState().locale
        useUiStore.getState().showToast(
          translate(locale, closingReasonMessageKey(event.reason)),
          'info',
        )
      } else if (event.type === 'message.created' && event.message) {
        if (
          typeof document !== 'undefined' &&
          document.hidden &&
          typeof Notification !== 'undefined' &&
          Notification.permission === 'granted'
        ) {
          try {
            const enabled = localStorage.getItem('catchat.notifications.enabled') === '1'
            const isMine =
              event.message.senderType === 'user' &&
              (event.message.senderId || event.message.sender?.id) === userId
            if (enabled && !isMine) {
              new Notification('CatChat', {
                body: event.message.text || '[消息]',
                icon: '/icons/icon-192.png',
              })
            }
          } catch {
            // ignore notification failures
          }
        }
      }
    }

    const client = new ChatWebSocketClient({
      token: () => useAuthStore.getState().token,
      onEvent: handleEvent,
      onAuthenticated: () => {
        void refreshAfterReconnect()
      },
    })
    wsRef.current = client
    client.connect()

    return () => {
      client.disconnect()
      if (wsRef.current === client) wsRef.current = null
    }
  }, [token, user?.id])

  if (initializing && !user) {
    return (
      <div className="app-viewport flex items-center justify-center bg-brand-50 text-sm text-slate-400">
        CatChat · loading…
      </div>
    )
  }

  return token && user ? <AppShell /> : <LoginScreen />
}

// Type-only helper reference keeps event typing aligned without importing internals twice.
declare function storeHandleEvent(event: import('./api/types').WsEventPayload): void
