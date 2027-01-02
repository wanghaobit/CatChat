import { ApiError, getWindowOrigin, http } from './http'
import type {
  MessageDeletionItem,
  MessageDeletionsResponse,
  WsEventPayload,
} from './types'

export const PING_INTERVAL_MS = 25_000
export const PONG_TIMEOUT_MS = 10_000
export const RECONNECT_DELAYS_MS = [1_000, 2_000, 4_000, 8_000, 15_000] as const

export type WsConnectionStatus =
  | 'disconnected'
  | 'connecting'
  | 'authenticating'
  | 'connected'
  | 'reconnecting'

export interface ChatWebSocketOptions {
  url?: string
  token: () => string | null
  onEvent: (event: WsEventPayload) => void
  onStatus?: (status: WsConnectionStatus) => void
  onAuthenticated?: () => void | Promise<void>
  WebSocketImpl?: typeof WebSocket
  pingIntervalMs?: number
  pongTimeoutMs?: number
  reconnectDelaysMs?: readonly number[]
}

export function buildClientWsUrl(origin?: string): string {
  const raw = (origin || getWindowOrigin()).trim()
  const httpBase = raw.startsWith('http://') || raw.startsWith('https://')
    ? raw
    : `http://${raw}`
  const wsBase = httpBase.startsWith('https://')
    ? `wss://${httpBase.slice('https://'.length)}`
    : `ws://${httpBase.slice('http://'.length)}`
  return `${wsBase.replace(/\/+$/, '')}/ws/client`
}

export class ChatWebSocketClient {
  private readonly url: string
  private readonly tokenProvider: () => string | null
  private readonly onEvent: (event: WsEventPayload) => void
  private readonly onStatus?: (status: WsConnectionStatus) => void
  private readonly onAuthenticated?: () => void | Promise<void>
  private readonly WebSocketImpl: typeof WebSocket
  private readonly pingIntervalMs: number
  private readonly pongTimeoutMs: number
  private readonly reconnectDelaysMs: readonly number[]
  private socket: WebSocket | null = null
  private status: WsConnectionStatus = 'disconnected'
  private manualClose = false
  private retryIndex = 0
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private pingTimer: ReturnType<typeof setInterval> | null = null
  private pongTimer: ReturnType<typeof setTimeout> | null = null
  private readonly handleOnline = () => this.immediateReconnect()
  private readonly handleVisibility = () => {
    if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
      this.immediateReconnect()
    }
  }

  constructor(options: ChatWebSocketOptions) {
    this.url = options.url || buildClientWsUrl()
    this.tokenProvider = options.token
    this.onEvent = options.onEvent
    this.onStatus = options.onStatus
    this.onAuthenticated = options.onAuthenticated
    this.WebSocketImpl =
      options.WebSocketImpl ??
      (typeof WebSocket !== 'undefined' ? WebSocket : (undefined as unknown as typeof WebSocket))
    this.pingIntervalMs = options.pingIntervalMs ?? PING_INTERVAL_MS
    this.pongTimeoutMs = options.pongTimeoutMs ?? PONG_TIMEOUT_MS
    this.reconnectDelaysMs = options.reconnectDelaysMs ?? RECONNECT_DELAYS_MS
  }

  get connectionStatus(): WsConnectionStatus {
    return this.status
  }

  get isConnected(): boolean {
    return this.status === 'connected'
  }

  private setStatus(next: WsConnectionStatus): void {
    if (this.status === next) return
    this.status = next
    this.onStatus?.(next)
  }

  connect(): void {
    this.manualClose = false
    if (
      this.socket &&
      (this.socket.readyState === 0 || this.socket.readyState === 1)
    ) {
      return
    }
    this.attachBrowserListeners()
    this.openSocket()
  }

  private attachBrowserListeners(): void {
    if (typeof window !== 'undefined') {
      window.addEventListener('online', this.handleOnline)
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', this.handleVisibility)
    }
  }

  private detachBrowserListeners(): void {
    if (typeof window !== 'undefined') {
      window.removeEventListener('online', this.handleOnline)
    }
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', this.handleVisibility)
    }
  }

  private clearTimers(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.pingTimer) {
      clearInterval(this.pingTimer)
      this.pingTimer = null
    }
    if (this.pongTimer) {
      clearTimeout(this.pongTimer)
      this.pongTimer = null
    }
  }

  private openSocket(): void {
    const token = this.tokenProvider()
    if (!token) {
      this.setStatus('disconnected')
      return
    }
    this.setStatus(this.retryIndex > 0 ? 'reconnecting' : 'connecting')
    let socket: WebSocket
    try {
      socket = new this.WebSocketImpl(this.url)
    } catch {
      this.scheduleReconnect()
      return
    }
    this.socket = socket
    socket.onopen = () => {
      if (this.socket !== socket) return
      this.setStatus('authenticating')
      socket.send(JSON.stringify({ type: 'auth', token }))
    }
    socket.onmessage = (event) => {
      if (this.socket !== socket) return
      this.handleMessage(event.data)
    }
    socket.onerror = () => {
      if (this.socket === socket) {
        try {
          socket.close()
        } catch {
          // ignore
        }
      }
    }
    socket.onclose = () => {
      if (this.socket !== socket) return
      this.socket = null
      this.stopPing()
      if (this.manualClose) {
        this.setStatus('disconnected')
        return
      }
      this.scheduleReconnect()
    }
  }

  private handleMessage(raw: unknown): void {
    let payload: WsEventPayload
    try {
      const text = typeof raw === 'string' ? raw : String(raw)
      payload = JSON.parse(text) as WsEventPayload
    } catch {
      return
    }
    if (!payload || typeof payload !== 'object') return
    if (payload.type === 'auth.ok') {
      this.retryIndex = 0
      this.setStatus('connected')
      this.startPing()
      void this.onAuthenticated?.()
      return
    }
    if (payload.type === 'pong') {
      this.clearPongTimeout()
      return
    }
    this.onEvent(payload)
  }

  private startPing(): void {
    this.stopPing()
    this.pingTimer = setInterval(() => {
      const socket = this.socket
      if (!socket || socket.readyState !== 1) return
      try {
        socket.send(JSON.stringify({ type: 'ping' }))
      } catch {
        return
      }
      this.clearPongTimeout()
      this.pongTimer = setTimeout(() => {
        if (this.socket === socket) {
          try {
            socket.close()
          } catch {
            // ignore
          }
        }
      }, this.pongTimeoutMs)
    }, this.pingIntervalMs)
  }

  private stopPing(): void {
    if (this.pingTimer) {
      clearInterval(this.pingTimer)
      this.pingTimer = null
    }
    this.clearPongTimeout()
  }

  private clearPongTimeout(): void {
    if (this.pongTimer) {
      clearTimeout(this.pongTimer)
      this.pongTimer = null
    }
  }

  private scheduleReconnect(): void {
    if (this.manualClose) {
      this.setStatus('disconnected')
      return
    }
    this.setStatus('reconnecting')
    const delay =
      this.reconnectDelaysMs[
        Math.min(this.retryIndex, this.reconnectDelaysMs.length - 1)
      ] ?? 15_000
    this.retryIndex += 1
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer)
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      if (!this.manualClose) this.openSocket()
    }, delay)
  }

  private immediateReconnect(): void {
    if (this.manualClose) return
    if (this.socket && this.socket.readyState === 1) return
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.socket) {
      try {
        this.socket.close()
      } catch {
        // ignore
      }
      this.socket = null
    }
    this.openSocket()
  }

  send(payload: Record<string, unknown>): boolean {
    const socket = this.socket
    if (!socket || socket.readyState !== 1) return false
    try {
      socket.send(JSON.stringify(payload))
      return true
    } catch {
      return false
    }
  }

  disconnect(): void {
    this.manualClose = true
    this.clearTimers()
    this.detachBrowserListeners()
    const socket = this.socket
    this.socket = null
    this.retryIndex = 0
    if (socket) {
      try {
        socket.close()
      } catch {
        // ignore
      }
    }
    this.setStatus('disconnected')
  }
}

// ---------------------------------------------------------------------------
// Offline deletion cursor + sync (isolated by origin + userId)
// ---------------------------------------------------------------------------
export const DELETION_CURSOR_PREFIX = 'catchat.deletionCursor.'

export interface DeletionCursor {
  ts: number
  id: string
}

export interface DeletionSyncOptions {
  origin?: string
  userId: string
  storage?: Storage
  onDeletion?: (item: MessageDeletionItem) => void
  limit?: number
  maxPages?: number
  fetcher?: (params: {
    sinceTs: number
    sinceId: string
    limit: number
  }) => Promise<MessageDeletionsResponse>
}

export function deletionCursorStorageKey(origin: string, userId: string): string {
  return `${DELETION_CURSOR_PREFIX}${origin}::${userId}`
}

function defaultStorage(): Storage | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

export function loadDeletionCursor(
  origin: string,
  userId: string,
  storage?: Storage,
): DeletionCursor | null {
  const store = storage ?? defaultStorage()
  if (!store) return null
  try {
    const raw = store.getItem(deletionCursorStorageKey(origin, userId))
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<DeletionCursor>
    const ts = Number(parsed.ts)
    if (!Number.isFinite(ts) || ts <= 0) return null
    return { ts, id: String(parsed.id || '') }
  } catch {
    return null
  }
}

export function saveDeletionCursor(
  origin: string,
  userId: string,
  cursor: DeletionCursor,
  storage?: Storage,
): void {
  const store = storage ?? defaultStorage()
  if (!store) return
  try {
    store.setItem(
      deletionCursorStorageKey(origin, userId),
      JSON.stringify({ ts: Math.trunc(cursor.ts), id: cursor.id || '' }),
    )
  } catch {
    // storage best effort
  }
}

export function advanceDeletionCursor(
  origin: string,
  userId: string,
  deletedAt: number | null | undefined,
  messageId: string | null | undefined,
  storage?: Storage,
): boolean {
  const ts = Number(deletedAt || 0)
  const id = String(messageId || '').trim()
  if (!Number.isFinite(ts) || ts <= 0 || !id) return false
  const current = loadDeletionCursor(origin, userId, storage) ?? { ts: 0, id: '' }
  if (ts < current.ts || (ts === current.ts && id <= current.id)) {
    return false
  }
  saveDeletionCursor(origin, userId, { ts, id }, storage)
  return true
}

export async function syncOfflineDeletions(
  options: DeletionSyncOptions,
): Promise<MessageDeletionItem[]> {
  const origin = options.origin || getWindowOrigin()
  const limit = Math.min(500, Math.max(1, options.limit ?? 200))
  const maxPages = Math.max(1, options.maxPages ?? 5)
  const storage = options.storage ?? defaultStorage() ?? undefined
  const fetcher =
    options.fetcher ??
    (async (params) =>
      http.get<MessageDeletionsResponse>('/api/messages/deletions', {
        sinceTs: params.sinceTs,
        sinceId: params.sinceId,
        limit: params.limit,
      }))
  let cursor = loadDeletionCursor(origin, options.userId, storage)
  let baselineNeeded = !cursor
  let sinceTs = cursor?.ts ?? 0
  let sinceId = cursor?.id ?? ''
  const collected: MessageDeletionItem[] = []
  for (let page = 0; page < maxPages; page += 1) {
    let response: MessageDeletionsResponse
    try {
      response = await fetcher({ sinceTs, sinceId, limit })
    } catch (error) {
      if (error instanceof ApiError && error.statusCode === 404) return collected
      throw error
    }
    const items = response.deletions || []
    let advanced = false
    for (const item of items) {
      collected.push(item)
      options.onDeletion?.(item)
      if (
        advanceDeletionCursor(
          origin,
          options.userId,
          item.deletedAt,
          item.messageId,
          storage,
        )
      ) {
        advanced = true
      }
    }
    const updated = loadDeletionCursor(origin, options.userId, storage)
    if (updated) {
      sinceTs = updated.ts
      sinceId = updated.id
    }
    if (items.length === 0) {
      if (baselineNeeded) {
        saveDeletionCursor(
          origin,
          options.userId,
          { ts: response.serverNow || Date.now(), id: '' },
          storage,
        )
      }
      break
    }
    baselineNeeded = false
    if (!response.hasMore || !advanced) break
  }
  return collected
}

export const WsClient = ChatWebSocketClient
export const deletionCursorKey = deletionCursorStorageKey
export default ChatWebSocketClient
