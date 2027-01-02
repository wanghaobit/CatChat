import type { Conversation, WorldObservableEvent } from '../api/types'

export const WORLD_CLOSING_GRACE_SECONDS = 15

export function isWorldConversationKind(kind?: string | null): boolean {
  return (kind || '').trim().toLowerCase() === 'world'
}

export function filterActiveObservableEvents(
  events: WorldObservableEvent[] | null | undefined,
  nowMs: number,
): WorldObservableEvent[] {
  const now = Number.isFinite(nowMs) ? nowMs : Date.now()
  return (events || [])
    .filter((event) => {
      const expiresAt = Number(event.expiresAt || 0)
      return expiresAt <= 0 || expiresAt > now
    })
    .sort((a, b) => {
      const byTime = Number(b.createdAt || 0) - Number(a.createdAt || 0)
      if (byTime !== 0) return byTime
      return String(b.id || '').localeCompare(String(a.id || ''))
    })
}

export function selectWorldLiveEvents(
  events: WorldObservableEvent[] | null | undefined,
  nowMs: number,
  limit = 2,
): WorldObservableEvent[] {
  return filterActiveObservableEvents(events, nowMs).slice(0, Math.max(0, limit))
}

export function formatObservableEventSummary(
  event: WorldObservableEvent,
  fallbackActorName?: string | null,
): string {
  const description = String(event.description || '').trim()
  if (!description) return ''
  const actorName = String(event.actorName || fallbackActorName || '').trim()
  if (!actorName) return description
  if (description.startsWith(actorName)) return description
  return `${actorName}：${description}`
}

export function clampGraceSeconds(value?: number | null): number {
  const numeric = Number(value || 0)
  if (!Number.isFinite(numeric) || numeric <= 0) {
    return WORLD_CLOSING_GRACE_SECONDS
  }
  return Math.min(60, Math.max(1, Math.round(numeric)))
}

export interface ClosingCountdownState {
  conversationId: string
  reason: string | null
  closeAtMs: number
  graceSeconds: number
  deadlinePerfMs: number
}

export function createClosingState(
  input: {
    conversationId: string
    reason?: string | null
    closeAt?: number | null
    graceSeconds?: number | null
  },
  nowEpochMs: number = Date.now(),
  nowPerfMs: number = typeof performance !== 'undefined' ? performance.now() : Date.now(),
): ClosingCountdownState {
  const graceSeconds = clampGraceSeconds(input.graceSeconds)
  const closeAtMs = Number(input.closeAt || 0)
  let remainingMs = graceSeconds * 1000
  if (closeAtMs > 0) {
    remainingMs = Math.min(graceSeconds * 1000, Math.max(0, closeAtMs - nowEpochMs))
  }
  return {
    conversationId: input.conversationId,
    reason: input.reason ?? null,
    closeAtMs,
    graceSeconds,
    deadlinePerfMs: nowPerfMs + remainingMs,
  }
}

export function remainingClosingSeconds(
  state: ClosingCountdownState | null | undefined,
  nowPerfMs: number,
): number {
  if (!state) return 0
  const remainingMs = state.deadlinePerfMs - nowPerfMs
  if (remainingMs <= 0) return 0
  return Math.min(60, Math.ceil(remainingMs / 1000))
}

export function closingStateFromConversation(
  conversation: Conversation,
  nowEpochMs: number = Date.now(),
  nowPerfMs: number = typeof performance !== 'undefined' ? performance.now() : Date.now(),
): ClosingCountdownState | null {
  if (!isWorldConversationKind(conversation.kind)) return null
  const closeAt = Number(conversation.closingAt || 0)
  if (closeAt <= 0) return null
  return createClosingState(
    {
      conversationId: conversation.id,
      reason: conversation.closingReason,
      closeAt,
      graceSeconds: WORLD_CLOSING_GRACE_SECONDS,
    },
    nowEpochMs,
    nowPerfMs,
  )
}

export function closingReasonMessageKey(reason?: string | null): string {
  const normalized = String(reason || '').trim().toLowerCase()
  switch (normalized) {
    case 'user_left':
      return 'world.archived.userLeft'
    case 'ended':
      return 'world.archived.ended'
    case 'empty':
      return 'world.archived.empty'
    case 'disabled':
      return 'world.archived.disabled'
    default:
      return 'world.archived.unknown'
  }
}

export function conversationDisplayTitle(
  conversation: Conversation,
  currentUserId?: string | null,
): string {
  if (conversation.type === 'group') {
    return conversation.title?.trim() || ''
  }
  const other = conversation.members.find(
    (member) => !(member.type === 'user' && member.profile.id === currentUserId),
  )
  return other?.profile.displayName?.trim() || conversation.title?.trim() || ''
}

export function sortConversations(conversations: Conversation[]): Conversation[] {
  return [...conversations].sort((a, b) => {
    const aWorld = isWorldConversationKind(a.kind) ? 0 : 1
    const bWorld = isWorldConversationKind(b.kind) ? 0 : 1
    if (aWorld !== bWorld) return aWorld - bWorld
    const aPinned = a.pinned || a.settings?.pinned ? 1 : 0
    const bPinned = b.pinned || b.settings?.pinned ? 1 : 0
    if (aPinned !== bPinned) return bPinned - aPinned
    const aTime = Math.max(
      Number(a.lastMessage?.createdAt || 0),
      Number(a.updatedAt || 0),
    )
    const bTime = Math.max(
      Number(b.lastMessage?.createdAt || 0),
      Number(b.updatedAt || 0),
    )
    if (aTime !== bTime) return bTime - aTime
    return String(a.id).localeCompare(String(b.id))
  })
}
