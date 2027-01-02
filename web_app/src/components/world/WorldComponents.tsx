import { useEffect, useState } from 'react'
import { Clock3, MapPin, Radio, Users } from 'lucide-react'
import type {
  Conversation,
  WorldObservableEvent,
  WorldUserView,
} from '../../api/types'
import { useI18n } from '../../i18n'
import {
  filterActiveObservableEvents,
  formatObservableEventSummary,
  remainingClosingSeconds,
  selectWorldLiveEvents,
  type ClosingCountdownState,
} from '../../lib/worldLogic'
import { Modal } from '../common/Modal'
import { Avatar } from '../common/AuthImage'

function nowPerf(): number {
  return typeof performance !== 'undefined' ? performance.now() : Date.now()
}

export function WorldLiveStrip({
  view,
  receivedAtPerfMs,
}: {
  view: WorldUserView | null | undefined
  receivedAtPerfMs: number
}) {
  const { t } = useI18n()
  const [, setTick] = useState(0)
  const [showDialog, setShowDialog] = useState(false)
  useEffect(() => {
    const timer = setInterval(() => setTick((value) => value + 1), 1_000)
    return () => clearInterval(timer)
  }, [])
  if (!view?.enabled) return null
  const baseNow = Number(view.serverNow || view.nowMs || Date.now())
  const elapsed = Math.max(0, nowPerf() - (receivedAtPerfMs || nowPerf()))
  const nowMs = baseNow + elapsed
  const events = selectWorldLiveEvents(view.observableEvents || [], nowMs, 2)
  if (events.length === 0) return null
  return (
    <>
      <button
        type="button"
        onClick={() => setShowDialog(true)}
        className="mx-3 mb-1 flex max-w-full items-center gap-2 rounded-2xl bg-gradient-to-r from-sky-50 to-brand-50 px-3 py-1.5 text-left text-xs text-slate-600 shadow-sm ring-1 ring-sky-100"
      >
        <Radio size={14} className="shrink-0 animate-pulse text-sky-500" />
        <div className="min-w-0 flex-1">
          <div className="text-[10px] font-semibold uppercase tracking-wide text-sky-500">
            {t('chat.worldLiveTitle')}
          </div>
          {events.map((event) => (
            <div key={event.id} className="truncate">
              {formatObservableEventSummary(event)}
            </div>
          ))}
        </div>
      </button>
      <WorldObservableDialog
        open={showDialog}
        onClose={() => setShowDialog(false)}
        events={filterActiveObservableEvents(view.observableEvents || [], nowMs)}
      />
    </>
  )
}

export function WorldObservableDialog({
  open,
  onClose,
  events,
}: {
  open: boolean
  onClose: () => void
  events: WorldObservableEvent[]
}) {
  const { t } = useI18n()
  return (
    <Modal open={open} title={t('chat.worldObservableTitle')} onClose={onClose}>
      {events.length === 0 ? (
        <div className="py-6 text-center text-sm text-slate-400">
          {t('chat.worldObservableEmpty')}
        </div>
      ) : (
        <div className="space-y-2">
          {events.map((event) => (
            <div
              key={event.id}
              className="rounded-xl bg-slate-50 px-3 py-2 text-sm text-slate-700"
            >
              {formatObservableEventSummary(event)}
            </div>
          ))}
        </div>
      )}
    </Modal>
  )
}

export function WorldClosingBanner({
  state,
  onLeaveNow,
}: {
  state: ClosingCountdownState
  onLeaveNow: () => void
}) {
  const { t } = useI18n()
  const [, setTick] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => setTick((value) => value + 1), 250)
    return () => clearInterval(timer)
  }, [state.conversationId])
  const remaining = remainingClosingSeconds(state, nowPerf())
  return (
    <div className="flex items-center justify-between gap-2 bg-amber-50 px-3 py-2 text-xs text-amber-800 ring-1 ring-amber-100">
      <div className="flex min-w-0 items-center gap-1.5">
        <Clock3 size={14} className="shrink-0 text-amber-600" />
        <span className="truncate">
          {remaining > 0
            ? t('chat.worldClosing', { seconds: remaining })
            : t('world.archived.unknown')}
        </span>
      </div>
      <button
        type="button"
        onClick={onLeaveNow}
        className="shrink-0 rounded-full bg-amber-500 px-2.5 py-1 text-[11px] font-medium text-white"
      >
        {t('chat.worldLeaveNow')}
      </button>
    </div>
  )
}

export function WorldMembersDialog({
  open,
  onClose,
  conversation,
}: {
  open: boolean
  onClose: () => void
  conversation: Conversation
}) {
  const { t } = useI18n()
  const members = conversation.members || []
  return (
    <Modal open={open} title={t('chat.worldMembersTitle')} onClose={onClose}>
      {members.length === 0 ? (
        <div className="py-6 text-center text-sm text-slate-400">
          {t('chat.worldMembersEmpty')}
        </div>
      ) : (
        <div className="space-y-1">
          <div className="mb-2 flex items-center gap-1.5 text-xs text-slate-400">
            <Users size={14} /> {t('chat.members', { count: members.length })}
          </div>
          {members.map((member) => (
            <div
              key={`${member.type}-${member.profile.id}`}
              className="flex items-center gap-3 rounded-xl px-2 py-2"
            >
              <Avatar
                source={member.profile.avatarUrl}
                name={member.profile.displayName || '?'}
                size="sm"
                online={member.profile.online}
              />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium text-slate-700">
                  {member.profile.displayName || '?'}
                </div>
                <div className="text-[11px] text-slate-400">
                  {member.type === 'bot' ? 'Bot' : 'User'}
                </div>
              </div>
              {member.profile.online ? (
                <span className="text-[10px] text-emerald-500">{t('common.online')}</span>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </Modal>
  )
}

export function WorldLocationHint({ view }: { view: WorldUserView | null }) {
  const location = String(view?.self?.location || view?.location || '').trim()
  if (!location) return null
  return (
    <span className="inline-flex items-center gap-1 text-xs text-sky-600">
      <MapPin size={12} /> {location}
    </span>
  )
}
