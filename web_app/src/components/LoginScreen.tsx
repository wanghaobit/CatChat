import { useState, type FormEvent } from 'react'
import { CheckCircle2, Globe2, LogIn, WifiOff } from 'lucide-react'
import { checkHealth, getWindowOrigin } from '../api/http'
import { SUPPORTED_LOCALES, errorMessage, useI18n, type Locale } from '../i18n'
import { useAuthStore } from '../stores/authStore'

const LOCALE_LABEL: Record<Locale, string> = {
  'zh-CN': '简体中文',
  'zh-TW': '繁體中文',
  en: 'English',
}

export function LoginScreen() {
  const { locale, setLocale, t } = useI18n()
  const login = useAuthStore((state) => state.login)
  const loading = useAuthStore((state) => state.loading)
  const error = useAuthStore((state) => state.error)
  const clearError = useAuthStore((state) => state.clearError)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [healthState, setHealthState] = useState<'idle' | 'checking' | 'ok' | 'fail'>('idle')
  const serverOrigin = getWindowOrigin()

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!username.trim() || !password || loading) return
    await login(username, password)
  }

  const testConnection = async () => {
    if (healthState === 'checking') return
    setHealthState('checking')
    try {
      await checkHealth(serverOrigin)
      setHealthState('ok')
    } catch {
      setHealthState('fail')
    }
  }

  const errorText = error
    ? error === 'INVALID_CREDENTIALS' || error === 'network'
      ? errorMessage(locale, error)
      : errorMessage(locale, 'unknown', error)
    : ''

  return (
    <div className="app-viewport safe-top relative flex flex-col overflow-y-auto bg-gradient-to-b from-brand-50 via-white to-sky-50 px-4 py-8">
      <div className="mx-auto flex w-full max-w-sm flex-1 flex-col justify-center">
        <div className="mb-5 flex justify-end">
          <div className="inline-flex items-center gap-1 rounded-full bg-white p-1 shadow-sm ring-1 ring-slate-100">
            <Globe2 size={14} className="ml-1.5 text-slate-400" />
            {SUPPORTED_LOCALES.map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => setLocale(item)}
                className={`rounded-full px-2.5 py-1 text-[11px] font-medium transition ${
                  locale === item ? 'bg-brand-500 text-white' : 'text-slate-500 hover:bg-slate-50'
                }`}
              >
                {LOCALE_LABEL[item]}
              </button>
            ))}
          </div>
        </div>

        <div className="mb-6 text-center">
          <img
            src="/icons/icon-192.png"
            alt="CatChat"
            className="mx-auto mb-3 h-20 w-20 rounded-3xl shadow-panel ring-4 ring-white"
          />
          <h1 className="text-2xl font-bold text-slate-800">{t('auth.title')}</h1>
          <p className="mt-1 text-sm text-slate-400">{t('auth.subtitle')}</p>
        </div>

        <form
          onSubmit={(event) => {
            void submit(event)
          }}
          className="space-y-3 rounded-3xl bg-white p-4 shadow-panel ring-1 ring-slate-100"
        >
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-500">
              {t('auth.username')}
            </label>
            <input
              value={username}
              autoComplete="username"
              onChange={(event) => {
                setUsername(event.target.value)
                if (error) clearError()
              }}
              className="w-full rounded-2xl border border-slate-200 bg-slate-50 px-3 py-2.5 text-[15px] outline-none focus:border-brand-300 focus:bg-white"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-500">
              {t('auth.password')}
            </label>
            <input
              value={password}
              type="password"
              autoComplete="current-password"
              onChange={(event) => {
                setPassword(event.target.value)
                if (error) clearError()
              }}
              className="w-full rounded-2xl border border-slate-200 bg-slate-50 px-3 py-2.5 text-[15px] outline-none focus:border-brand-300 focus:bg-white"
            />
          </div>
          {errorText ? (
            <div className="rounded-xl bg-rose-50 px-3 py-2 text-xs text-rose-600">{errorText}</div>
          ) : null}
          <button
            type="submit"
            disabled={loading || !username.trim() || !password}
            className="flex w-full items-center justify-center gap-2 rounded-2xl bg-brand-500 py-3 text-sm font-semibold text-white shadow-sm transition active:scale-[0.99] disabled:opacity-50"
          >
            <LogIn size={17} />
            {loading ? t('auth.loggingIn') : t('auth.login')}
          </button>
        </form>

        <div className="mt-4 rounded-2xl bg-white/70 px-3 py-2.5 text-xs ring-1 ring-slate-100">
          <div className="flex items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-slate-400">{serverOrigin}</span>
            <button
              type="button"
              onClick={() => {
                void testConnection()
              }}
              className="shrink-0 rounded-full bg-slate-100 px-2.5 py-1 text-slate-600 hover:bg-slate-200"
            >
              {t('auth.testConnection')}
            </button>
          </div>
          {healthState === 'ok' ? (
            <div className="mt-1.5 flex items-center gap-1 text-emerald-600">
              <CheckCircle2 size={13} /> {t('auth.healthOk')}
            </div>
          ) : healthState === 'fail' ? (
            <div className="mt-1.5 flex items-center gap-1 text-rose-500">
              <WifiOff size={13} /> {t('auth.healthFail')}
            </div>
          ) : healthState === 'checking' ? (
            <div className="mt-1.5 text-slate-400">{t('common.loading')}</div>
          ) : null}
        </div>
      </div>
    </div>
  )
}
