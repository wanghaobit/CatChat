import { useEffect } from 'react'
import { AlertCircle, CheckCircle2, Info } from 'lucide-react'
import { useI18n } from '../../i18n'
import { useUiStore } from '../../stores/uiStore'

export function ToastHost() {
  const toast = useUiStore((state) => state.toast)
  const dismiss = useUiStore((state) => state.dismissToast)
  const { t } = useI18n()

  useEffect(() => {
    if (!toast) return
    const timer = setTimeout(() => dismiss(), 3200)
    return () => clearTimeout(timer)
  }, [toast, dismiss])

  if (!toast) return null
  const rendered = toast.message === 'UNAUTHORIZED'
    ? t('error.UNAUTHORIZED')
    : toast.message.includes('.')
      ? t(toast.message)
      : toast.message
  const icon =
    toast.tone === 'error' ? (
      <AlertCircle size={18} />
    ) : toast.tone === 'success' ? (
      <CheckCircle2 size={18} />
    ) : (
      <Info size={18} />
    )
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-24 z-[100] flex justify-center px-4 md:bottom-8">
      <button
        type="button"
        onClick={dismiss}
        className={`pointer-events-auto flex max-w-sm items-center gap-2 rounded-full px-4 py-2.5 text-sm text-white shadow-panel backdrop-blur ${
          toast.tone === 'error'
            ? 'bg-rose-600/95'
            : toast.tone === 'success'
              ? 'bg-emerald-600/95'
              : 'bg-slate-800/95'
        }`}
      >
        {icon}
        <span>{rendered}</span>
      </button>
    </div>
  )
}
