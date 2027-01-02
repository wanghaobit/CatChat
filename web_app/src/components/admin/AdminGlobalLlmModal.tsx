import { useEffect, useMemo, useState } from 'react'
import { Check, Globe2, Plus, Trash2 } from 'lucide-react'
import { ApiError, http } from '../../api/http'
import type { RuntimeConfigView } from '../../api/types'
import { useI18n } from '../../i18n'
import {
  applyGlobalProviderSelection,
  buildGlobalRuntimeSavePayload,
  computeProviderBindingStatus,
  defaultLlmFromConfig,
  mergeAddedProviderDraft,
  resolveProviderDraftMap,
  type ProviderDraftInput,
} from '../../lib/adminLogic'
import { useUiStore } from '../../stores/uiStore'
import { Modal } from '../common/Modal'

const TIMEZONES = [
  'Asia/Shanghai',
  'Asia/Hong_Kong',
  'Asia/Tokyo',
  'Asia/Singapore',
  'UTC',
  'Europe/London',
  'America/New_York',
  'America/Los_Angeles',
]

interface LlmTestResult {
  ok?: boolean
  latencyMs?: number
  model?: string
  message?: string
}

export function AdminGlobalLlmModal({
  open,
  onClose,
}: {
  open: boolean
  onClose: () => void
}) {
  const { t } = useI18n()
  const showToast = useUiStore((state) => state.showToast)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [config, setConfig] = useState<RuntimeConfigView | null>(null)
  const [timezone, setTimezone] = useState('')
  const [providers, setProviders] = useState<Record<string, ProviderDraftInput>>({})
  const [defaultProvider, setDefaultProvider] = useState('')
  const [model, setModel] = useState('')
  const [triageModel, setTriageModel] = useState('')
  const [contextWindowTokens, setContextWindowTokens] = useState('')
  const [showAddProviderForm, setShowAddProviderForm] = useState(false)
  const [newName, setNewName] = useState('')
  const [newBaseUrl, setNewBaseUrl] = useState('')
  const [newDefaultModel, setNewDefaultModel] = useState('')
  const [newApiKey, setNewApiKey] = useState('')
  const [testMessage, setTestMessage] = useState<string | null>(null)
  const [testOk, setTestOk] = useState<boolean | null>(null)
  const [formError, setFormError] = useState<string | null>(null)

  const applyLoadedConfig = (loaded: RuntimeConfigView) => {
    setConfig(loaded)
    setTimezone(loaded.timezone || loaded.global?.timezone || '')
    const drafts = resolveProviderDraftMap(loaded.providers)
    setProviders(drafts)
    const llm = defaultLlmFromConfig(loaded.defaultLlm)
    setDefaultProvider(llm.provider)
    setModel(llm.model)
    setTriageModel(llm.triageModel)
    setContextWindowTokens(llm.contextWindowTokens)
    setTestMessage(null)
    setTestOk(null)
    setFormError(null)
  }

  const loadConfig = async () => {
    setLoading(true)
    setError(null)
    try {
      const loaded = await http.get<RuntimeConfigView>('/api/admin/runtime/config')
      applyLoadedConfig(loaded)
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : t('admin.loadFailed'),
      )
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!open) return
    setShowAddProviderForm(false)
    setNewName('')
    setNewBaseUrl('')
    setNewDefaultModel('')
    setNewApiKey('')
    void loadConfig()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const bindings = useMemo(
    () => computeProviderBindingStatus(providers, defaultProvider, config?.bots),
    [providers, defaultProvider, config?.bots],
  )

  const selectProvider = (name: string) => {
    const selection = applyGlobalProviderSelection(providers, name)
    setDefaultProvider(selection.provider)
    setModel(selection.model)
    setTriageModel(selection.triageModel)
    setTestMessage(null)
    setTestOk(null)
    setFormError(null)
  }

  const resetNewProviderForm = () => {
    setNewName('')
    setNewBaseUrl('')
    setNewDefaultModel('')
    setNewApiKey('')
  }

  const addProvider = () => {
    const name = newName.trim()
    const baseUrl = newBaseUrl.trim()
    if (!name) {
      setFormError(t('admin.providerName'))
      return
    }
    if (!baseUrl) {
      setFormError(t('admin.providerBaseUrl'))
      return
    }
    const next = mergeAddedProviderDraft(providers, {
      open: true,
      name,
      baseUrl,
      defaultModel: newDefaultModel,
      apiKey: newApiKey,
    })
    setProviders(next)
    if (!defaultProvider) {
      const selection = applyGlobalProviderSelection(next, name)
      setDefaultProvider(selection.provider)
      setModel(selection.model)
      setTriageModel(selection.triageModel)
    }
    resetNewProviderForm()
    setShowAddProviderForm(false)
    setFormError(null)
  }

  const updateProvider = (name: string, patch: Partial<ProviderDraftInput>) => {
    setProviders((prev) => ({
      ...prev,
      [name]: {
        ...(prev[name] || { baseUrl: '', defaultModel: '', apiKey: '' }),
        ...patch,
      },
    }))
  }

  const testConnection = async () => {
    if (testing) return
    setTesting(true)
    setTestMessage(null)
    setTestOk(null)
    try {
      const draft = providers[defaultProvider]
      const response = await http.post<LlmTestResult>(
        '/api/admin/runtime/llm/test',
        {
          provider: defaultProvider || undefined,
          baseUrl: draft?.baseUrl?.trim() || undefined,
          apiKey: draft?.apiKey?.trim() || undefined,
          model: model.trim() || draft?.defaultModel?.trim() || undefined,
          fallbackBotId:
            config?.bots?.[0]?.accountId || config?.bots?.[0]?.id || undefined,
        },
      )
      const ok = response.ok !== false
      setTestOk(ok)
      setTestMessage(
        ok
          ? t('admin.testSuccess', {
              latency: response.latencyMs ?? 0,
              model: response.model || model || 'default',
            })
          : t('admin.testFailed', { message: response.message || '' }),
      )
    } catch (err) {
      setTestOk(false)
      setTestMessage(
        t('admin.testFailed', {
          message: err instanceof Error ? err.message : '',
        }),
      )
    } finally {
      setTesting(false)
    }
  }

  const save = async () => {
    if (saving) return
    if (Object.keys(providers).length > 0 && !providers[defaultProvider.trim()]) {
      setFormError(t('admin.selectProviderFirst'))
      return
    }
    setSaving(true)
    setFormError(null)
    try {
      const payload = buildGlobalRuntimeSavePayload({
        timezone,
        providers,
        defaultProvider,
        model,
        triageModel,
        contextWindowTokens,
      })
      await http.put('/api/admin/runtime/global', payload)
      showToast(t('admin.saved'), 'success')
      await loadConfig()
      onClose()
    } catch (err) {
      const message = err instanceof ApiError ? err.message : t('admin.saveFailed')
      setFormError(message)
      showToast(message, 'error')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open={open} title={t('admin.globalTitle')} onClose={onClose} wide>
      {loading && !config ? (
        <div className="py-12 text-center text-sm text-slate-400">{t('admin.loading')}</div>
      ) : error && !config ? (
        <div className="space-y-3 py-8 text-center text-sm text-rose-500">
          <div>{error}</div>
          <button
            type="button"
            onClick={() => {
              void loadConfig()
            }}
            className="rounded-xl bg-slate-100 px-4 py-1.5 text-slate-600"
          >
            {t('common.retry')}
          </button>
        </div>
      ) : (
        <div className="space-y-4">
          {/* 1. Global timezone */}
          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-slate-500">
              <Globe2 size={14} /> {t('admin.timezone')}
            </div>
            <input
              value={timezone}
              onChange={(event) => setTimezone(event.target.value)}
              placeholder="Asia/Shanghai"
              className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-brand-300"
            />
            <div className="mt-2 flex flex-wrap gap-1">
              {TIMEZONES.map((tz) => (
                <button
                  key={tz}
                  type="button"
                  onClick={() => setTimezone(tz)}
                  className={`rounded-full px-2 py-0.5 text-[10px] ${
                    timezone === tz ? 'bg-brand-500 text-white' : 'bg-white text-slate-500 ring-1 ring-slate-200'
                  }`}
                >
                  {tz}
                </button>
              ))}
            </div>
          </section>

          {/* 2. Global default LLM */}
          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">
              {t('admin.defaultLlm')}
            </div>
            {Object.keys(providers).length === 0 ? (
              <div className="rounded-xl bg-white p-3 text-xs text-slate-400 ring-1 ring-slate-100">
                {t('admin.defaultLlmEmpty')}
              </div>
            ) : (
              <>
                <div className="mb-1.5 text-[11px] text-slate-400">
                  {t('admin.providerSelectHint')}
                </div>
                <div className="space-y-1.5">
                  {Object.entries(providers).map(([name, draft]) => {
                    const selected = defaultProvider.trim() === name
                    return (
                      <button
                        key={name}
                        type="button"
                        onClick={() => selectProvider(name)}
                        className={`flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs ring-1 transition ${
                          selected
                            ? 'bg-brand-50 ring-brand-300'
                            : 'bg-white ring-slate-100 hover:bg-slate-50'
                        }`}
                      >
                        <span
                          className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${
                            selected
                              ? 'border-brand-500 bg-brand-500 text-white'
                              : 'border-slate-300'
                          }`}
                        >
                          {selected ? <Check size={11} /> : null}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate font-semibold text-slate-700">{name}</span>
                          <span className="block truncate text-[10px] text-slate-400">
                            {draft.baseUrl} · {draft.defaultModel || '-'}
                          </span>
                        </span>
                      </button>
                    )
                  })}
                </div>
              </>
            )}
            <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <input
                value={model}
                onChange={(event) => setModel(event.target.value)}
                placeholder={t('admin.primaryModelPoolOptional')}
                className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs outline-none focus:border-brand-300"
              />
              <input
                value={triageModel}
                onChange={(event) => setTriageModel(event.target.value)}
                placeholder={t('admin.triageModelOptional')}
                className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs outline-none focus:border-brand-300"
              />
              <input
                value={contextWindowTokens}
                onChange={(event) => setContextWindowTokens(event.target.value.replace(/[^0-9]/g, ''))}
                placeholder={t('admin.contextWindow')}
                inputMode="numeric"
                className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs outline-none focus:border-brand-300"
              />
              <button
                type="button"
                disabled={testing}
                onClick={() => {
                  void testConnection()
                }}
                className="rounded-xl bg-slate-800 px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
              >
                {testing ? t('admin.testing') : t('admin.testConnection')}
              </button>
            </div>
            {testMessage ? (
              <div
                className={`mt-2 text-xs ${
                  testOk ? 'text-emerald-600' : 'text-rose-500'
                }`}
              >
                {testMessage}
              </div>
            ) : null}
          </section>

          {/* 3. Provider pool */}
          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">
              {t('admin.providerPool')}
            </div>
            <div className="space-y-2">
              {Object.entries(providers).map(([name, draft]) => {
                const binding = bindings[name]
                return (
                  <div key={name} className="rounded-2xl bg-white p-3 ring-1 ring-slate-100">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-semibold text-slate-700">{name}</span>
                      {binding?.isGlobalDefault ? (
                        <span className="rounded-full bg-brand-100 px-2 py-0.5 text-[10px] font-medium text-brand-700">
                          {t('admin.globalDefaultBadge')}
                        </span>
                      ) : null}
                      {binding && binding.boundBots.length > 0 ? (
                        <span className="rounded-full bg-sky-100 px-2 py-0.5 text-[10px] text-sky-700">
                          {t('admin.boundBots', { names: binding.boundBots.join(', ') })}
                        </span>
                      ) : null}
                      {binding?.status === 'unused' ? (
                        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] text-slate-400">
                          {t('admin.unusedProvider')}
                        </span>
                      ) : null}
                    </div>
                    {draft.apiKeyMasked ? (
                      <div className="mt-1 text-[10px] text-slate-400">
                        {t('admin.providerApiKeyMasked', { masked: draft.apiKeyMasked })}
                      </div>
                    ) : null}
                    <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3">
                      <input
                        value={draft.baseUrl}
                        onChange={(event) => updateProvider(name, { baseUrl: event.target.value })}
                        placeholder={t('admin.providerBaseUrl')}
                        className="rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                      />
                      <input
                        value={draft.defaultModel}
                        onChange={(event) => updateProvider(name, { defaultModel: event.target.value })}
                        placeholder={t('admin.providerDefaultModel')}
                        className="rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                      />
                      <input
                        value={draft.apiKey}
                        onChange={(event) => updateProvider(name, { apiKey: event.target.value })}
                        placeholder={t('admin.providerApiKeyOptional')}
                        type="password"
                        className="rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                      />
                    </div>
                  </div>
                )
              })}
            </div>
            <button
              type="button"
              onClick={() => setShowAddProviderForm((open) => !open)}
              className="mt-2 flex w-full items-center justify-center gap-1.5 rounded-xl bg-white px-3 py-2 text-xs font-medium text-brand-600 ring-1 ring-brand-200 hover:bg-brand-50"
            >
              <Plus size={14} /> {t('admin.addProvider')}
            </button>
            {showAddProviderForm ? (
              <div className="mt-2 space-y-2 rounded-2xl bg-white p-3 ring-1 ring-brand-100">
                <div className="text-xs font-semibold text-slate-600">{t('admin.newProvider')}</div>
                <input
                  value={newName}
                  onChange={(event) => setNewName(event.target.value)}
                  placeholder={t('admin.providerName')}
                  className="w-full rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                />
                <input
                  value={newBaseUrl}
                  onChange={(event) => setNewBaseUrl(event.target.value)}
                  placeholder={t('admin.providerBaseUrl')}
                  className="w-full rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                />
                <input
                  value={newDefaultModel}
                  onChange={(event) => setNewDefaultModel(event.target.value)}
                  placeholder={t('admin.providerDefaultModel')}
                  className="w-full rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                />
                <input
                  value={newApiKey}
                  onChange={(event) => setNewApiKey(event.target.value)}
                  placeholder={t('admin.providerApiKey')}
                  type="password"
                  className="w-full rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                />
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      resetNewProviderForm()
                      setShowAddProviderForm(false)
                      setFormError(null)
                    }}
                    className="flex-1 rounded-xl bg-slate-100 px-3 py-2 text-xs text-slate-500"
                  >
                    {t('common.cancel')}
                  </button>
                  <button
                    type="button"
                    onClick={addProvider}
                    className="flex-1 rounded-xl bg-brand-500 px-3 py-2 text-xs font-medium text-white"
                  >
                    {t('admin.confirmAdd')}
                  </button>
                </div>
              </div>
            ) : null}
          </section>

          {formError ? (
            <div className="rounded-xl bg-rose-50 px-3 py-2 text-xs text-rose-600">{formError}</div>
          ) : null}

          <button
            type="button"
            disabled={saving}
            onClick={() => {
              void save()
            }}
            className="flex w-full items-center justify-center gap-2 rounded-2xl bg-brand-500 py-3 text-sm font-semibold text-white shadow-sm disabled:opacity-50"
          >
            {saving ? t('admin.saving') : t('admin.saveHot')}
          </button>
        </div>
      )}
    </Modal>
  )
}
