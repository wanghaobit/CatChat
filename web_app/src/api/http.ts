import type { ApiErrorPayload, HealthResponse } from './types'

export class ApiError extends Error {
  statusCode: number
  code: string
  details: unknown
  payload: unknown

  constructor(
    message: string,
    options: {
      statusCode?: number
      code?: string
      details?: unknown
      payload?: unknown
    } = {},
  ) {
    super(message)
    this.name = 'ApiError'
    this.statusCode = options.statusCode ?? 0
    this.code = options.code ?? 'UNKNOWN'
    this.details = options.details
    this.payload = options.payload
  }
}

export type QueryValue = string | number | boolean | null | undefined

export interface RequestOptions {
  method?: string
  body?: unknown
  formData?: FormData
  query?: Record<string, QueryValue>
  headers?: Record<string, string>
  signal?: AbortSignal
  auth?: boolean
  skipUnauthorizedHandler?: boolean
}

let authToken: string | null = null
let unauthorizedHandler: (() => void) | null = null

export function setAuthToken(token: string | null): void {
  authToken = token
}

export function getAuthToken(): string | null {
  return authToken
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

export function notifyUnauthorized(): void {
  unauthorizedHandler?.()
}

export function getWindowOrigin(): string {
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin
  }
  return 'http://127.0.0.1:8787'
}

export function normalizeServerBase(raw?: string | null): string {
  const value = (raw || '').trim()
  if (!value) return getWindowOrigin()
  const withScheme = /^https?:\/\//i.test(value) ? value : `http://${value}`
  return withScheme.replace(/\/+$/, '')
}

export function resolveServerUrl(pathOrUrl: string, base?: string): string {
  const value = String(pathOrUrl || '').trim()
  if (/^https?:\/\//i.test(value) || value.startsWith('blob:') || value.startsWith('data:')) {
    return value
  }
  const root = normalizeServerBase(base)
  return value.startsWith('/') ? `${root}${value}` : `${root}/${value}`
}

export function buildQueryString(query?: Record<string, QueryValue>): string {
  if (!query) return ''
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined) continue
    params.set(key, String(value))
  }
  const rendered = params.toString()
  return rendered ? `?${rendered}` : ''
}

function buildHeaders(options: RequestOptions, hasJsonBody: boolean): Record<string, string> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...(options.headers || {}),
  }
  if (options.auth !== false) {
    const token = authToken
    if (token) {
      headers.Authorization = `Bearer ${token}`
    }
  }
  if (hasJsonBody) {
    headers['Content-Type'] = 'application/json'
  }
  return headers
}

async function parseApiError(response: Response): Promise<ApiError> {
  let payload: unknown = null
  let raw = ''
  try {
    raw = await response.text()
    if (raw) {
      payload = JSON.parse(raw)
    }
  } catch {
    payload = raw ? { error: { message: raw } } : null
  }
  const detail = (payload as ApiErrorPayload | null)?.error
  return new ApiError(detail?.message || response.statusText || '请求失败', {
    statusCode: response.status,
    code: detail?.code || `HTTP_${response.status}`,
    details: detail?.details,
    payload,
  })
}

export async function apiRequest(path: string, options: RequestOptions = {}): Promise<Response> {
  const method = (options.method || 'GET').toUpperCase()
  const hasJsonBody = options.body !== undefined && options.body !== null && !options.formData
  const url = `${resolveServerUrl(path)}${buildQueryString(options.query)}`
  const headers = buildHeaders(options, hasJsonBody)
  const body = options.formData
    ? options.formData
    : hasJsonBody
      ? JSON.stringify(options.body)
      : undefined
  const response = await fetch(url, {
    method,
    headers,
    body,
    signal: options.signal,
  })
  if (!response.ok) {
    const error = await parseApiError(response)
    if (
      response.status === 401 &&
      options.auth !== false &&
      !options.skipUnauthorizedHandler
    ) {
      unauthorizedHandler?.()
    }
    throw error
  }
  return response
}

export async function requestJson<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await apiRequest(path, options)
  if (response.status === 204) return undefined as T
  const text = await response.text()
  if (!text) return {} as T
  try {
    return JSON.parse(text) as T
  } catch {
    throw new ApiError('服务器返回了无法解析的响应', {
      statusCode: response.status,
      code: 'INVALID_RESPONSE',
    })
  }
}

export async function requestBlob(path: string, options: RequestOptions = {}): Promise<Blob> {
  const response = await apiRequest(path, {
    ...options,
    headers: {
      Accept: '*/*',
      ...(options.headers || {}),
    },
  })
  return response.blob()
}

export const http = {
  get<T>(path: string, query?: Record<string, QueryValue>, options: RequestOptions = {}): Promise<T> {
    return requestJson<T>(path, { ...options, method: 'GET', query })
  },
  post<T>(path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
    return requestJson<T>(path, { ...options, method: 'POST', body })
  },
  put<T>(path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
    return requestJson<T>(path, { ...options, method: 'PUT', body })
  },
  patch<T>(path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
    return requestJson<T>(path, { ...options, method: 'PATCH', body })
  },
  delete<T>(path: string, options: RequestOptions = {}): Promise<T> {
    return requestJson<T>(path, { ...options, method: 'DELETE' })
  },
}

export async function uploadFile(
  kind: 'image' | 'file' | 'audio',
  file: Blob,
  filename?: string,
): Promise<import('./types').Attachment> {
  const form = new FormData()
  const fileWithName =
    file instanceof File
      ? file
      : new File([file], filename || `${kind}-${Date.now()}`, {
          type: file.type || 'application/octet-stream',
        })
  form.append('file', fileWithName, filename || fileWithName.name)
  const payload = await requestJson<{ upload: import('./types').Attachment }>(
    '/api/uploads',
    {
      method: 'POST',
      formData: form,
      query: { kind, filename: filename || fileWithName.name },
    },
  )
  return payload.upload
}

export async function checkHealth(base?: string): Promise<HealthResponse> {
  const root = normalizeServerBase(base)
  const response = await fetch(`${root}/health`, {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new ApiError(`健康检查失败 (${response.status})`, {
      statusCode: response.status,
      code: `HTTP_${response.status}`,
    })
  }
  return (await response.json()) as HealthResponse
}

export async function fetchAuthorizedBlob(pathOrUrl: string): Promise<Blob> {
  return requestBlob(pathOrUrl, { auth: true })
}

export const apiFetch = apiRequest
