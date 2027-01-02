import type {
  Conversation,
  LlmConfigView,
  ProviderConfigView,
  RuntimeBotConfigView,
} from '../api/types'

export interface ProviderDraftInput {
  baseUrl: string
  defaultModel: string
  apiKey: string
  apiKeyMasked?: string | null
}

export interface GlobalLlmSelection {
  provider: string
  model: string
  triageModel: string
  baseUrl: string
  apiKey: string
}

export function applyGlobalProviderSelection(
  providers: Record<string, ProviderDraftInput>,
  providerName: string,
): GlobalLlmSelection {
  const draft = providers[providerName]
  return {
    provider: providerName,
    model: draft?.defaultModel || '',
    triageModel: '',
    baseUrl: '',
    apiKey: '',
  }
}

export type ProviderBindingStatus = 'global' | 'bound' | 'unused'

export interface ProviderBindingInfo {
  provider: string
  isGlobalDefault: boolean
  boundBots: string[]
  status: ProviderBindingStatus
}

export function computeProviderBindingStatus(
  providers: Record<string, unknown> | null | undefined,
  defaultProvider: string,
  bots: RuntimeBotConfigView[] | null | undefined,
): Record<string, ProviderBindingInfo> {
  const names = Object.keys(providers || {})
  const result: Record<string, ProviderBindingInfo> = {}
  const normalizedDefault = String(defaultProvider || '').trim()
  for (const name of names) {
    const boundBots = (bots || [])
      .filter((bot) => Boolean(bot.useCustomLlm) && String(bot.llmOverride?.provider || '').trim() === name)
      .map((bot) => bot.displayName || bot.accountId || bot.id)
      .filter(Boolean)
    const isGlobalDefault = normalizedDefault === name
    const status: ProviderBindingStatus = isGlobalDefault
      ? 'global'
      : boundBots.length > 0
        ? 'bound'
        : 'unused'
    result[name] = {
      provider: name,
      isGlobalDefault,
      boundBots,
      status,
    }
  }
  return result
}

export function buildGlobalRuntimeSavePayload(input: {
  timezone: string
  providers: Record<string, ProviderDraftInput>
  defaultProvider: string
  model?: string
  triageModel?: string
  contextWindowTokens?: string | number | null
}): Record<string, unknown> {
  const providerPayload: Record<string, Record<string, unknown>> = {}
  for (const [name, draft] of Object.entries(input.providers)) {
    const entry: Record<string, unknown> = {
      baseUrl: draft.baseUrl.trim(),
      defaultModel: draft.defaultModel.trim(),
    }
    const apiKey = draft.apiKey.trim()
    if (apiKey) entry.apiKey = apiKey
    providerPayload[name] = entry
  }
  const defaultLlm: Record<string, unknown> = {
    provider: input.defaultProvider.trim(),
  }
  const model = (input.model || '').trim()
  const triageModel = (input.triageModel || '').trim()
  if (model) defaultLlm.model = model
  if (triageModel) defaultLlm.triageModel = triageModel
  const contextWindow = Number(input.contextWindowTokens || 0)
  if (Number.isFinite(contextWindow) && contextWindow > 0) {
    defaultLlm.contextWindowTokens = Math.trunc(contextWindow)
  }
  return {
    timezone: input.timezone.trim(),
    providers: providerPayload,
    defaultLlm,
  }
}

export function selectBotProvider(
  providers: Record<string, { defaultModel?: string }> | null | undefined,
  providerName: string,
): { provider: string; model: string; triageModel: string } {
  return {
    provider: providerName,
    model: String(providers?.[providerName]?.defaultModel || ''),
    triageModel: '',
  }
}

export function buildBotLlmOverride(input: {
  provider: string
  model?: string
  triageModel?: string
}): Record<string, unknown> {
  const provider = input.provider.trim()
  const model = (input.model || '').trim()
  const triageModel = (input.triageModel || '').trim()
  const override: Record<string, unknown> = { provider }
  if (model) override.model = model
  if (triageModel) override.triageModel = triageModel
  return override
}

export function buildBotRuntimeSavePayload(input: {
  useCustomLlm: boolean
  provider: string
  model?: string
  triageModel?: string
  enableShell: boolean
  enableWeb: boolean
  social: {
    groupReplyThreshold: number
    feedReplyThreshold: number
    turnContinuationDrive: number
    proactiveFeedPostDrive: number
    proactiveDmDrive: number
  }
  heartbeat: {
    enabled: boolean
    minIntervalMinutes: number
    maxIntervalMinutes: number
    quietHoursStart: string
    quietHoursEnd: string
    maxDailyProactivePosts: number
    maxDailyProactiveDms: number
  }
}): Record<string, unknown> {
  return {
    useCustomLlm: input.useCustomLlm,
    llmOverride: input.useCustomLlm
      ? buildBotLlmOverride({
          provider: input.provider,
          model: input.model,
          triageModel: input.triageModel,
        })
      : undefined,
    social: { ...input.social },
    heartbeat: { ...input.heartbeat },
    enableShell: input.enableShell,
    enableWeb: input.enableWeb,
  }
}

export function isGroupManageable(conversation: Conversation | null | undefined): boolean {
  if (!conversation) return false
  if (conversation.type !== 'group') return false
  if ((conversation.kind || 'normal').trim().toLowerCase() === 'world') return false
  return !conversation.archivedAt
}

export function resolveProviderDraftMap(
  providers: Record<string, ProviderConfigView> | null | undefined,
): Record<string, ProviderDraftInput> {
  const result: Record<string, ProviderDraftInput> = {}
  for (const [name, view] of Object.entries(providers || {})) {
    result[name] = {
      baseUrl: view.baseUrl || '',
      defaultModel: view.defaultModel || '',
      apiKey: '',
      apiKeyMasked: view.apiKeyMasked || null,
    }
  }
  return result
}

export function defaultLlmFromConfig(llm: LlmConfigView | null | undefined): {
  provider: string
  model: string
  triageModel: string
  contextWindowTokens: string
} {
  return {
    provider: llm?.provider || '',
    model: llm?.model || '',
    triageModel: llm?.triageModel || '',
    contextWindowTokens: llm?.contextWindowTokens ? String(llm.contextWindowTokens) : '',
  }
}

export interface ProviderAddFormState {
  open: boolean
  name: string
  baseUrl: string
  defaultModel: string
  apiKey: string
}

export function initialProviderAddFormState(): ProviderAddFormState {
  return { open: false, name: '', baseUrl: '', defaultModel: '', apiKey: '' }
}

export function mergeAddedProviderDraft(
  providers: Record<string, ProviderDraftInput>,
  form: ProviderAddFormState,
): Record<string, ProviderDraftInput> {
  const name = form.name.trim()
  if (!name || !form.baseUrl.trim()) return providers
  return {
    ...providers,
    [name]: {
      baseUrl: form.baseUrl.trim(),
      defaultModel: form.defaultModel.trim(),
      apiKey: form.apiKey.trim(),
      apiKeyMasked: null,
    },
  }
}

export function validateHeartbeatSettings(input: {
  enabled: boolean
  minIntervalMinutes: number
  maxIntervalMinutes: number
  maxDailyProactivePosts: number
  maxDailyProactiveDms: number
}): string | null {
  if (!Number.isFinite(input.minIntervalMinutes) || input.minIntervalMinutes < 1) {
    return 'min_interval'
  }
  if (
    !Number.isFinite(input.maxIntervalMinutes) ||
    input.maxIntervalMinutes < input.minIntervalMinutes
  ) {
    return 'max_interval'
  }
  if (!Number.isFinite(input.maxDailyProactivePosts) || input.maxDailyProactivePosts < 0) {
    return 'max_posts'
  }
  if (!Number.isFinite(input.maxDailyProactiveDms) || input.maxDailyProactiveDms < 0) {
    return 'max_dms'
  }
  return null
}
