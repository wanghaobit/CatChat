import { useEffect, useState } from 'react'
import { MapPin, Radio, Users } from 'lucide-react'
import { useI18n } from '../../i18n'
import {
  filterActiveObservableEvents,
  formatObservableEventSummary,
} from '../../lib/worldLogic'
import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'
import { useWorldStore } from '../../stores/worldStore'
import { Modal } from '../common/Modal'

function nowPerf(): number {
  return typeof performance !== 'undefined' ? performance.now() : Date.now()
}

export function WorldStatusSheet({
  open,
  onClose,
}: {
  open: boolean
  onClose: () => void
}) {
  const { t } = useI18n()
  const view = useWorldStore((state) => state.view)
  const receivedAtPerfMs = useWorldStore((state) => state.receivedAtPerfMs)
  const loadWorld = useWorldStore((state) => state.loadWorld)
  const leaveWorld = useWorldStore((state) => state.leaveWorld)
  const showToast = useUiStore((state) => state.showToast)
  const [leaving, setLeaving] = useState(false)
  const [, setTick] = useState(0)

  useEffect(() => {
    if (!open) return
    void loadWorld()
    const timer = setInterval(() => setTick((value) => value + 1), 1_000)
    return () => clearInterval(timer)
  }, [open, loadWorld])

  const baseNow = Number(view?.serverNow || view?.nowMs || Date.now())
  const elapsed = Math.max(0, nowPerf() - (receivedAtPerfMs || nowPerf()))
  const nowMs = baseNow + elapsed
  const activeEvents = filterActiveObservableEvents(view?.observableEvents || [], nowMs)
  const companions = [
    ...(view?.physicalCompanions || []),
    ...(view?.virtualCompanions || []),
  ]
  const location = view?.self?.location || view?.location || '-'
  const activity = view?.self?.activity || view?.activity || ''

  const leave = async () => {
    if (leaving) return
    setLeaving(true)
    try {
      const ok = await leaveWorld()
      if (ok) {
        await loadWorld()
        await useChatStore.getState().refreshConversations().catch(() => undefined)
        onClose()
      } else {
        showToast(t('drawer.worldLeaveFailed'), 'error')
      }
    } finally {
      setLeaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title={t('drawer.worldSheet')}
      onClose={onClose}
      footer={
        view?.enabled ? (
          <button
            type="button"
            disabled={leaving}
            onClick={() => {
              void leave()
            }}
            className="rounded-xl bg-slate-800 px-4 py-2 text-sm text-white disabled:opacity-50"
          >
            {t('drawer.worldLeave')}
          </button>
        ) : null
      }
    >
      <div className="space-y-4 text-sm">
        <div className="space-y-2 rounded-2xl bg-sky-50/70 p-3 ring-1 ring-sky-100">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-sky-600">
            <MapPin size={14} /> {t('drawer.worldCurrentLocation')}
          </div>
          <div className="text-base font-semibold text-slate-800">{location}</div>
          <div className="text-xs text-slate-500">{activity}</div>
        </div>

        <div>
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-400">
            <Users size={14} /> {t('drawer.worldCompanions')}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {companions.length ? (
              companions.map((member, index) => (
                <span
                  key={`${member.actorId || member.displayName}-${index}`}
                  className="rounded-full bg-slate-100 px-2.5 py-1 text-xs text-slate-600"
                >
                  {member.displayName}
                </span>
              ))
            ) : (
              <span className="text-xs text-slate-400">—</span>
            )}
          </div>
        </div>

        <div>
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-400">
            <Radio size={14} /> {t('drawer.worldNearby')}
          </div>
          <div className="space-y-1">
            {(view?.nearbyActors || []).slice(0, 12).map((actor, index) => (
              <div
                key={`${actor.actorId || actor.displayName}-${index}`}
                className="flex items-center justify-between rounded-xl bg-slate-50 px-2.5 py-1.5 text-xs"
              >
                <span className="truncate text-slate-700">
                  {actor.displayName}
                  {actor.activity ? ` · ${actor.activity}` : ''}
                </span>
                <span className="shrink-0 text-[10px] text-slate-400">
                  {actor.sceneActivity || ''}
                </span>
              </div>
            ))}
            {!(view?.nearbyActors || []).length ? (
              <div className="text-xs text-slate-400">—</div>
            ) : null}
          </div>
        </div>

        <div>
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-slate-400">
            <Radio size={14} /> {t('drawer.worldObservable')}
          </div>
          {activeEvents.length === 0 ? (
            <div className="text-xs text-slate-400">{t('chat.worldObservableEmpty')}</div>
          ) : (
            <div className="space-y-1">
              {activeEvents.slice(0, 10).map((event) => (
                <div
                  key={event.id}
                  className="rounded-xl bg-slate-50 px-2.5 py-1.5 text-xs text-slate-600"
                >
                  {formatObservableEventSummary(event)}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </Modal>
  )
}
