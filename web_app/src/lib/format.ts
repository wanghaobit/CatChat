export function formatRelativeChatTime(
  timestamp: number,
  t: (key: string, params?: Record<string, string | number>) => string,
): string {
  const value = Number(timestamp || 0)
  if (!value) return ''
  const diff = Date.now() - value
  if (diff < 60_000) return t('chat.justNow')
  if (diff < 3_600_000) return t('chat.minutesAgo', { minutes: Math.floor(diff / 60_000) })
  const date = new Date(value)
  const now = new Date()
  const sameDay = date.toDateString() === now.toDateString()
  if (sameDay) {
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  }
  const yesterday = new Date(now.getTime() - 86_400_000)
  if (date.toDateString() === yesterday.toDateString()) return t('chat.yesterday')
  return `${date.getMonth() + 1}/${date.getDate()}`
}

export function makeClientNonce(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `nonce-${Date.now()}-${Math.random().toString(16).slice(2)}`
}
