import { useEffect, useState } from 'react'
import { Share, X } from 'lucide-react'
import { useI18n } from '../../i18n'

const DISMISS_KEY = 'catchat.iosInstallBanner.dismissed'

function isIosSafariNonStandalone(): boolean {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  const isIOS = /iphone|ipad|ipod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  if (!isIOS) return false
  const isOtherBrowser = /crios|fxios|edgios|opios|chrome|android/i.test(ua)
  if (isOtherBrowser) return false
  const nav = navigator as Navigator & { standalone?: boolean }
  if (nav.standalone === true) return false
  if (typeof window.matchMedia === 'function' && window.matchMedia('(display-mode: standalone)').matches) {
    return false
  }
  return /safari/i.test(ua)
}

export function IosInstallBanner() {
  const { t } = useI18n()
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    try {
      const dismissed = localStorage.getItem(DISMISS_KEY)
      if (!dismissed && isIosSafariNonStandalone()) setVisible(true)
    } catch {
      // ignore
    }
  }, [])
  if (!visible) return null
  return (
    <div className="safe-top fixed inset-x-0 top-0 z-40 flex justify-center px-3 pt-2">
      <div className="flex w-full max-w-md items-center gap-2 rounded-2xl bg-slate-900/90 px-3 py-2 text-xs text-white shadow-panel backdrop-blur">
        <Share size={16} className="shrink-0 text-brand-300" />
        <div className="min-w-0 flex-1">
          <div className="font-semibold">{t('auth.addToHomeTitle')}</div>
          <div className="truncate text-white/70">{t('auth.addToHomeBody')}</div>
        </div>
        <button
          type="button"
          onClick={() => {
            setVisible(false)
            try {
              localStorage.setItem(DISMISS_KEY, '1')
            } catch {
              // ignore
            }
          }}
          className="shrink-0 rounded-full px-2 py-1 text-white/80 hover:bg-white/10"
        >
          {t('auth.dismiss')}
        </button>
        <button
          type="button"
          onClick={() => {
            setVisible(false)
            try {
              localStorage.setItem(DISMISS_KEY, '1')
            } catch {
              // ignore
            }
          }}
          aria-label={t('common.close')}
          className="shrink-0 rounded-full p-1 hover:bg-white/10"
        >
          <X size={14} />
        </button>
      </div>
    </div>
  )
}
