import { useEffect, useMemo, useRef, useState } from 'react'
import { Camera, Check, Loader2 } from 'lucide-react'
import { ApiError, http, uploadFile } from '../../api/http'
import type {
  BotProfile,
  RuntimeBotConfigView,
  RuntimeConfigView,
} from '../../api/types'
import { useI18n } from '../../i18n'
import {
  buildBotRuntimeSavePayload,
  resolveProviderDraftMap,
  selectBotProvider,
  validateHeartbeatSettings,
  type ProviderDraftInput,
} from '../../lib/adminLogic'
import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'
import { Avatar } from '../common/AuthImage'
import { Modal } from '../common/Modal'

interface LlmTestResult {
  ok?: boolean
  latencyMs?: number
  model?: string
  message?: string
}

function clampSlider(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.min(100, Math.max(0, Math.round(value)))
}

export function AdminBotConfigModal({
  open,
  botId,
  onClose,
}: {
  open: boolean
  botId: string | null
  onClose: () => void
}) {
  const { t } = useI18n()
  const showToast = useUiStore((state) => state.showToast)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [uploadingAvatar, setUploadingAvatar] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [runtimeOffline, setRuntimeOffline] = useState(false)
  const [serverBot, setServerBot] = useState<BotProfile | null>(null)
  const [runtimeConfig, setRuntimeConfig] = useState<RuntimeConfigView | null>(null)
  const [runtimeBot, setRuntimeBot] = useState<RuntimeBotConfigView | null>(null)
  const [displayName, setDisplayName] = useState('')
  const [enableShell, setEnableShell] = useState(false)
  const [enableWeb, setEnableWeb] = useState(true)
  const [useCustomLlm, setUseCustomLlm] = useState(false)
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [triageModel, setTriageModel] = useState('')
  const [groupThreshold, setGroupThreshold] = useState(55)
  const [feedThreshold, setFeedThreshold] = useState(60)
  const [continuationDrive, setContinuationDrive] = useState(25)
  const [proactivePostDrive, setProactivePostDrive] = useState(25)
  const [proactiveDmDrive, setProactiveDmDrive] = useState(15)
  const [heartbeatEnabled, setHeartbeatEnabled] = useState(false)
  const [minInterval, setMinInterval] = useState('60')
  const [maxInterval, setMaxInterval] = useState('240')
  const [quietStart, setQuietStart] = useState('')
  const [quietEnd, setQuietEnd] = useState('')
  const [maxDailyPosts, setMaxDailyPosts] = useState('3')
  const [maxDailyDms, setMaxDailyDms] = useState('1')
  const [testing, setTesting] = useState(false)
  const [testMessage, setTestMessage] = useState<string | null>(null)
  const [testOk, setTestOk] = useState<boolean | null>(null)
  const [formError, setFormError] = useState<string | null>(null)
  const avatarInputRef = useRef<HTMLInputElement | null>(null)

  const providers: Record<string, ProviderDraftInput> = useMemo(
    () => resolveProviderDraftMap(runtimeConfig?.providers),
    [runtimeConfig?.providers],
  )

  const applyRuntimeBot = (bot: RuntimeBotConfigView | null, profile: BotProfile | null) => {
    setDisplayName(profile?.displayName || bot?.displayName || '')
    setEnableShell(Boolean(bot?.enableShell))
    setEnableWeb(bot?.enableWeb ?? true)
    setUseCustomLlm(Boolean(bot?.useCustomLlm))
    setProvider(bot?.llmOverride?.provider || '')
    setModel(bot?.llmOverride?.model || '')
    setTriageModel(bot?.llmOverride?.triageModel || '')
    setGroupThreshold(clampSlider(bot?.social?.groupReplyThreshold ?? 55))
    setFeedThreshold(clampSlider(bot?.social?.feedReplyThreshold ?? 60))
    setContinuationDrive(clampSlider(bot?.social?.turnContinuationDrive ?? 25))
    setProactivePostDrive(clampSlider(bot?.social?.proactiveFeedPostDrive ?? 25))
    setProactiveDmDrive(clampSlider(bot?.social?.proactiveDmDrive ?? 15))
    setHeartbeatEnabled(Boolean(bot?.heartbeat?.enabled))
    setMinInterval(String(bot?.heartbeat?.minIntervalMinutes ?? 60))
    setMaxInterval(String(bot?.heartbeat?.maxIntervalMinutes ?? 240))
    setQuietStart(bot?.heartbeat?.quietHoursStart || '')
    setQuietEnd(bot?.heartbeat?.quietHoursEnd || '')
    setMaxDailyPosts(String(bot?.heartbeat?.maxDailyProactivePosts ?? 3))
    setMaxDailyDms(String(bot?.heartbeat?.maxDailyProactiveDms ?? 1))
    setTestMessage(null)
    setTestOk(null)
    setFormError(null)
  }

  const loadConfig = async () => {
    if (!botId) return
    setLoading(true)
    setLoadError(null)
    setRuntimeOffline(false)
    try {
      const [botsResult, runtimeResult] = await Promise.allSettled([
        http.get<{ bots: BotProfile[] }>('/api/bots'),
        http.get<RuntimeConfigView>('/api/admin/runtime/config'),
      ])
      const bots =
        botsResult.status === 'fulfilled' ? botsResult.value.bots || [] : []
      const profile = bots.find((bot) => bot.id === botId) || null
      if (!profile) {
        setLoadError(t('admin.loadFailed'))
        setServerBot(null)
        setRuntimeBot(null)
        return
      }
      let config: RuntimeConfigView | null = null
      if (runtimeResult.status === 'fulfilled') {
        config = runtimeResult.value
      } else {
        setRuntimeOffline(true)
      }
      setServerBot(profile)
      setRuntimeConfig(config)
      const matched =
        config?.bots?.find(
          (bot) =>
            bot.id === botId ||
            bot.accountId === profile.accountId ||
            (profile.accountId && bot.accountId === profile.accountId),
        ) || null
      setRuntimeBot(matched)
      applyRuntimeBot(matched, profile)
      if (config && !matched) setRuntimeOffline(true)
    } catch (err) {
      setLoadError(err instanceof ApiError ? err.message : t('admin.loadFailed'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (!open || !botId) return
    void loadConfig()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, botId])

  const uploadAvatar = async (file: File | undefined) => {
    if (!file || !botId || uploadingAvatar) return
    setUploadingAvatar(true)
    try {
      const attachment = await uploadFile('image', file, file.name)
      const response = await http.put<{ bot?: BotProfile }>(
        `/api/admin/bots/${botId}/avatar`,
        { avatarUploadId: attachment.id },
      )
      if (response.bot) {
        setServerBot(response.bot)
      } else {
        setServerBot((prev) =>
          prev ? { ...prev, avatarUrl: attachment.url } : prev,
        )
      }
      showToast(t('admin.avatarUpdated'), 'success')
    } catch {
      showToast(t('admin.avatarFailed'), 'error')
    } finally {
      setUploadingAvatar(false)
    }
  }

  const selectProvider = (name: string) => {
    const selection = selectBotProvider(runtimeConfig?.providers, name)
    setProvider(selection.provider)
    setModel(selection.model)
    setTriageModel(selection.triageModel)
    setTestMessage(null)
    setTestOk(null)
  }

  const testConnection = async () => {
    if (testing) return
    setTesting(true)
    setTestMessage(null)
    setTestOk(null)
    try {
      const draft = runtimeConfig?.providers?.[provider]
      const response = await http.post<LlmTestResult>(
        '/api/admin/runtime/llm/test',
        {
          provider: provider || undefined,
          baseUrl: draft?.baseUrl || undefined,
          apiKey: providers[provider]?.apiKey?.trim() || undefined,
          model: model.trim() || draft?.defaultModel || undefined,
          fallbackBotId: runtimeBot?.accountId || serverBot?.accountId || undefined,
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
    if (saving || !botId) return
    const name = displayName.trim()
    if (!name) {
      setFormError(t('admin.displayName'))
      return
    }
    const parsedMin = Number(minInterval)
    const parsedMax = Number(maxInterval)
    const parsedPosts = Number(maxDailyPosts)
    const parsedDms = Number(maxDailyDms)
    if (runtimeConfig && runtimeBot) {
      const heartbeatError = validateHeartbeatSettings({
        enabled: heartbeatEnabled,
        minIntervalMinutes: parsedMin,
        maxIntervalMinutes: parsedMax,
        maxDailyProactivePosts: parsedPosts,
        maxDailyProactiveDms: parsedDms,
      })
      if (heartbeatError === 'min_interval') {
        setFormError(t('admin.errMinInterval'))
        return
      }
      if (heartbeatError === 'max_interval') {
        setFormError(t('admin.errMaxInterval'))
        return
      }
      if (heartbeatError === 'max_posts') {
        setFormError(t('admin.errDailyPosts'))
        return
      }
      if (heartbeatError === 'max_dms') {
        setFormError(t('admin.errDailyDms'))
        return
      }
      if (useCustomLlm && !provider.trim()) {
        setFormError(t('admin.selectProviderFirst'))
        return
      }
    }
    setSaving(true)
    setFormError(null)
    try {
      const updatedProfile = await http.patch<{ bot?: BotProfile }>(
        `/api/admin/bots/${botId}`,
        { displayName: name },
      )
      if (updatedProfile.bot) setServerBot(updatedProfile.bot)
      if (runtimeConfig && runtimeBot) {
        try {
          const payload = buildBotRuntimeSavePayload({
            useCustomLlm,
            provider,
            model,
            triageModel,
            enableShell,
            enableWeb,
            social: {
              groupReplyThreshold: groupThreshold,
              feedReplyThreshold: feedThreshold,
              turnContinuationDrive: continuationDrive,
              proactiveFeedPostDrive: proactivePostDrive,
              proactiveDmDrive: proactiveDmDrive,
            },
            heartbeat: {
              enabled: heartbeatEnabled,
              minIntervalMinutes: parsedMin,
              maxIntervalMinutes: parsedMax,
              quietHoursStart: quietStart.trim(),
              quietHoursEnd: quietEnd.trim(),
              maxDailyProactivePosts: parsedPosts,
              maxDailyProactiveDms: parsedDms,
            },
          })
          const accountId = runtimeBot.accountId || serverBot?.accountId || botId
          await http.put(
            `/api/admin/runtime/bots/${encodeURIComponent(accountId)}`,
            payload,
          )
          showToast(t('admin.botSaved'), 'success')
        } catch (err) {
          if (err instanceof ApiError && err.code === 'RUNTIME_OFFLINE') {
            showToast(t('admin.offlineProfileSaved'), 'success')
          } else {
            throw err
          }
        }
      } else {
        showToast(t('admin.offlineProfileSaved'), 'success')
      }
      await useChatStore.getState().loadDirectory()
      await useChatStore.getState().refreshConversations().catch(() => undefined)
      onClose()
    } catch (err) {
      const message = err instanceof ApiError ? err.message : t('admin.saveFailed')
      setFormError(message)
      showToast(message, 'error')
    } finally {
      setSaving(false)
    }
  }

  const socialSliders = [
    { label: t('admin.groupReplyThreshold'), value: groupThreshold, set: setGroupThreshold },
    { label: t('admin.feedReplyThreshold'), value: feedThreshold, set: setFeedThreshold },
    { label: t('admin.turnContinuationDrive'), value: continuationDrive, set: setContinuationDrive },
    { label: t('admin.proactiveFeedPost'), value: proactivePostDrive, set: setProactivePostDrive },
    { label: t('admin.proactiveDm'), value: proactiveDmDrive, set: setProactiveDmDrive },
  ]

  return (
    <Modal open={open} title={t('admin.botConfig')} onClose={onClose} wide>
      {loading ? (
        <div className="py-12 text-center text-sm text-slate-400">{t('admin.loading')}</div>
      ) : loadError ? (
        <div className="space-y-3 py-8 text-center text-sm text-rose-500">
          <div>{loadError}</div>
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
      ) : !serverBot ? (
        <div className="py-8 text-center text-sm text-slate-400">{t('admin.loadFailed')}</div>
      ) : (
        <div className="space-y-4">
          {runtimeOffline ? (
            <div className="rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-700 ring-1 ring-amber-100">
              {t('admin.runtimeOffline')}
            </div>
          ) : null}

          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">
              {t('admin.baseProfile')}
            </div>
            <div className="flex items-center gap-3">
              <button
                type="button"
                onClick={() => avatarInputRef.current?.click()}
                className="relative rounded-full"
                aria-label={t('admin.avatarUpload')}
              >
                <Avatar
                  source={serverBot.avatarUrl}
                  name={displayName || serverBot.displayName}
                  size="xl"
                  online={serverBot.online}
                />
                <span className="absolute bottom-0 right-0 flex h-7 w-7 items-center justify-center rounded-full bg-brand-500 text-white ring-2 ring-white">
                  {uploadingAvatar ? (
                    <Loader2 size={14} className="animate-spin" />
                  ) : (
                    <Camera size={14} />
                  )}
                </span>
              </button>
              <div className="min-w-0 flex-1 space-y-1.5">
                <input
                  value={displayName}
                  onChange={(event) => setDisplayName(event.target.value)}
                  placeholder={t('admin.displayName')}
                  className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-brand-300"
                />
                <div className="text-[11px] text-slate-400">
                  {serverBot.bio || t('admin.bioReadonly')}
                </div>
              </div>
            </div>
            <input
              ref={avatarInputRef}
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(event) => {
                void uploadAvatar(event.target.files?.[0])
                event.target.value = ''
              }}
            />
          </section>

          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">{t('admin.social')}</div>
            <div className="space-y-3">
              {socialSliders.map((slider) => (
                <div key={slider.label}>
                  <div className="mb-1 flex items-center justify-between text-xs text-slate-500">
                    <span>{slider.label}</span>
                    <span className="font-mono text-slate-400">{slider.value}</span>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={100}
                    step={1}
                    value={slider.value}
                    disabled={runtimeOffline || !runtimeBot}
                    onChange={(event) => slider.set(clampSlider(Number(event.target.value)))}
                    className="w-full accent-brand-500 disabled:opacity-40"
                  />
                </div>
              ))}
            </div>
          </section>

          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">
              {t('admin.heartbeat')}
            </div>
            <label className="mb-2 flex items-center gap-2 text-xs text-slate-600">
              <input
                type="checkbox"
                checked={heartbeatEnabled}
                disabled={runtimeOffline || !runtimeBot}
                onChange={(event) => setHeartbeatEnabled(event.target.checked)}
              />
              {t('admin.heartbeatEnabled')}
            </label>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <input
                value={minInterval}
                onChange={(event) => setMinInterval(event.target.value.replace(/[^0-9]/g, ''))}
                placeholder={t('admin.minInterval')}
                inputMode="numeric"
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
              />
              <input
                value={maxInterval}
                onChange={(event) => setMaxInterval(event.target.value.replace(/[^0-9]/g, ''))}
                placeholder={t('admin.maxInterval')}
                inputMode="numeric"
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
              />
              <input
                value={quietStart}
                onChange={(event) => setQuietStart(event.target.value)}
                placeholder={t('admin.quietStart')}
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
              />
              <input
                value={quietEnd}
                onChange={(event) => setQuietEnd(event.target.value)}
                placeholder={t('admin.quietEnd')}
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
              />
              <input
                value={maxDailyPosts}
                onChange={(event) => setMaxDailyPosts(event.target.value.replace(/[^0-9]/g, ''))}
                placeholder={t('admin.maxDailyPosts')}
                inputMode="numeric"
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
              />
              <input
                value={maxDailyDms}
                onChange={(event) => setMaxDailyDms(event.target.value.replace(/[^0-9]/g, ''))}
                placeholder={t('admin.maxDailyDms')}
                inputMode="numeric"
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
              />
            </div>
          </section>

          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">{t('admin.tools')}</div>
            <div className="flex flex-wrap gap-4 text-xs text-slate-600">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={enableShell}
                  disabled={runtimeOffline || !runtimeBot}
                  onChange={(event) => setEnableShell(event.target.checked)}
                />
                {t('admin.enableShell')}
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={enableWeb}
                  disabled={runtimeOffline || !runtimeBot}
                  onChange={(event) => setEnableWeb(event.target.checked)}
                />
                {t('admin.enableWeb')}
              </label>
            </div>
          </section>

          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">
              {t('admin.personalLlm')}
            </div>
            <label className="mb-2 flex items-center gap-2 text-xs text-slate-600">
              <input
                type="checkbox"
                checked={useCustomLlm}
                disabled={runtimeOffline || !runtimeBot}
                onChange={(event) => {
                  const enabled = event.target.checked
                  setUseCustomLlm(enabled)
                  if (enabled && !provider.trim() && Object.keys(providers).length > 0) {
                    selectProvider(Object.keys(providers)[0])
                  }
                }}
              />
              {t('admin.usePersonalLlm')}
            </label>
            {!useCustomLlm ? (
              <div className="rounded-xl bg-white p-2.5 text-xs text-slate-500 ring-1 ring-slate-100">
                {t('admin.followGlobalLlm', {
                  provider:
                    runtimeBot?.resolvedLlm?.provider || runtimeConfig?.defaultLlm?.provider || '-',
                  model:
                    runtimeBot?.resolvedLlm?.model || runtimeConfig?.defaultLlm?.model || '-',
                })}
              </div>
            ) : Object.keys(providers).length === 0 ? (
              <div className="rounded-xl bg-white p-2.5 text-xs text-slate-400 ring-1 ring-slate-100">
                {t('admin.botProviderEmpty')}
              </div>
            ) : (
              <div className="space-y-2">
                <div className="text-[11px] text-slate-400">{t('admin.botProviderHint')}</div>
                {Object.entries(providers).map(([name, draft]) => {
                  const selected = provider.trim() === name
                  return (
                    <button
                      key={name}
                      type="button"
                      disabled={runtimeOffline || !runtimeBot}
                      onClick={() => selectProvider(name)}
                      className={`flex w-full items-center gap-2 rounded-xl bg-white px-2.5 py-2 text-left text-xs ring-1 transition disabled:opacity-40 ${
                        selected ? 'ring-brand-300' : 'ring-slate-100 hover:bg-slate-50'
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
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <input
                    value={model}
                    onChange={(event) => setModel(event.target.value)}
                    placeholder={t('admin.primaryModelOptional')}
                    className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                  />
                  <input
                    value={triageModel}
                    onChange={(event) => setTriageModel(event.target.value)}
                    placeholder={t('admin.triageModelOptional')}
                    className="rounded-xl border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-brand-300"
                  />
                </div>
                <button
                  type="button"
                  disabled={testing}
                  onClick={() => {
                    void testConnection()
                  }}
                  className="w-full rounded-xl bg-slate-800 px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
                >
                  {testing ? t('admin.testing') : t('admin.testConnection')}
                </button>
                {testMessage ? (
                  <div className={`text-xs ${testOk ? 'text-emerald-600' : 'text-rose-500'}`}>
                    {testMessage}
                  </div>
                ) : null}
              </div>
            )}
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
