import { CheckSquare, ListChecks, Square, Vote } from 'lucide-react'
import type { CardPayload } from '../../api/types'
import { useI18n } from '../../i18n'

export function CardMessage({
  card,
  onAction,
}: {
  card: CardPayload
  onAction: (action: string, options?: { optionId?: string; itemId?: string }) => void
}) {
  const { t } = useI18n()
  const state = card.state || {}
  const counts = state.counts || {}
  const totalVoters = Number(state.totalVoters || 0)
  const mySelections = state.mySelections || []
  const checkedIds = state.checkedIds || []
  const type = (card.cardType || '').toLowerCase()

  if (type === 'poll') {
    const options = card.options || []
    const maxCount = Math.max(1, ...options.map((option) => counts[option.id] || 0))
    return (
      <div className="min-w-[220px] max-w-[300px] rounded-2xl bg-white p-3 text-slate-800 shadow-sm ring-1 ring-brand-100">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-brand-600">
          <Vote size={15} />
          <span>{t('card.vote')}</span>
        </div>
        <div className="mt-1 text-sm font-semibold">{card.title}</div>
        {card.description ? (
          <div className="mt-1 text-xs text-slate-500">{card.description}</div>
        ) : null}
        <div className="mt-2 space-y-1.5">
          {options.map((option) => {
            const count = counts[option.id] || 0
            const selected = mySelections.includes(option.id)
            const width = Math.round((count / maxCount) * 100)
            return (
              <button
                key={option.id}
                type="button"
                onClick={() => onAction('vote', { optionId: option.id })}
                className={`relative w-full overflow-hidden rounded-xl px-2.5 py-2 text-left text-sm transition ${
                  selected
                    ? 'bg-brand-50 text-brand-700 ring-1 ring-brand-300'
                    : 'bg-slate-50 hover:bg-brand-50/60'
                }`}
              >
                <span
                  className="absolute inset-y-0 left-0 bg-brand-100/70"
                  style={{ width: `${width}%` }}
                />
                <span className="relative flex items-center justify-between gap-2">
                  <span className="truncate">{option.label}</span>
                  <span className="shrink-0 text-xs text-slate-500">{count}</span>
                </span>
              </button>
            )
          })}
        </div>
        <div className="mt-2 text-[11px] text-slate-400">
          {t('card.votes', { count: totalVoters })}
        </div>
      </div>
    )
  }

  if (type === 'checklist') {
    const items = card.items || []
    return (
      <div className="min-w-[220px] max-w-[300px] rounded-2xl bg-white p-3 text-slate-800 shadow-sm ring-1 ring-brand-100">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-brand-600">
          <ListChecks size={15} />
          <span>{t('card.checklist')}</span>
        </div>
        <div className="mt-1 text-sm font-semibold">{card.title}</div>
        {card.description ? (
          <div className="mt-1 text-xs text-slate-500">{card.description}</div>
        ) : null}
        <div className="mt-2 space-y-1">
          {items.map((item) => {
            const checked = checkedIds.includes(item.id) || Boolean(item.checked)
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onAction('toggle', { itemId: item.id })}
                className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-slate-50"
              >
                {checked ? (
                  <CheckSquare size={17} className="shrink-0 text-brand-500" />
                ) : (
                  <Square size={17} className="shrink-0 text-slate-300" />
                )}
                <span className={checked ? 'text-slate-400 line-through' : ''}>
                  {item.text}
                </span>
              </button>
            )
          })}
        </div>
      </div>
    )
  }

  if (type === 'comparison') {
    const columns = card.columns || []
    return (
      <div className="min-w-[230px] max-w-[320px] rounded-2xl bg-white p-3 text-slate-800 shadow-sm ring-1 ring-brand-100">
        <div className="text-xs font-semibold text-brand-600">{t('card.compare')}</div>
        <div className="mt-1 text-sm font-semibold">{card.title}</div>
        <div className="mt-2 grid grid-cols-2 gap-2">
          {columns.map((column, index) => (
            <div key={`${column.name}-${index}`} className="rounded-xl bg-slate-50 p-2">
              <div className="text-xs font-semibold">{column.name}</div>
              {column.badge ? (
                <div className="mt-0.5 text-[10px] text-brand-500">{column.badge}</div>
              ) : null}
              {column.highlights?.length ? (
                <ul className="mt-1 space-y-0.5 text-[11px] text-slate-500">
                  {column.highlights.map((line, i) => (
                    <li key={i}>· {line}</li>
                  ))}
                </ul>
              ) : null}
              {column.note ? (
                <div className="mt-1 text-[11px] text-slate-400">{column.note}</div>
              ) : null}
            </div>
          ))}
        </div>
      </div>
    )
  }

  return (
    <div className="rounded-2xl bg-white p-3 text-sm text-slate-700 shadow-sm ring-1 ring-slate-100">
      <div className="font-semibold">{card.title || 'Card'}</div>
      {card.description ? <div className="text-xs text-slate-500">{card.description}</div> : null}
    </div>
  )
}
