import { useEffect, useState } from 'react'
import { fetchAuthorizedBlob } from './http'

export const MAX_MEDIA_CACHE_ENTRIES = 120

export interface MediaUrlCacheOptions {
  maxEntries?: number
  fetcher?: (source: string) => Promise<Blob>
  createObjectURL?: (blob: Blob) => string
  revokeObjectURL?: (url: string) => void
}

export class MediaUrlCache {
  readonly maxEntries: number
  private readonly fetcher: (source: string) => Promise<Blob>
  private readonly createObjectURL: (blob: Blob) => string
  private readonly revokeObjectURL: (url: string) => void
  private readonly entries = new Map<string, string>()
  private readonly inflight = new Map<string, Promise<string | null>>()

  constructor(options: MediaUrlCacheOptions = {}) {
    this.maxEntries = Math.max(1, options.maxEntries ?? MAX_MEDIA_CACHE_ENTRIES)
    this.fetcher = options.fetcher ?? fetchAuthorizedBlob
    this.createObjectURL =
      options.createObjectURL ??
      ((blob) => URL.createObjectURL(blob))
    this.revokeObjectURL =
      options.revokeObjectURL ??
      ((url) => URL.revokeObjectURL(url))
  }

  get size(): number {
    return this.entries.size
  }

  peek(source: string): string | null {
    return this.entries.get(source) ?? null
  }

  async get(source: string): Promise<string | null> {
    const normalized = String(source || '').trim()
    if (!normalized) return null
    const cached = this.entries.get(normalized)
    if (cached) {
      this.entries.delete(normalized)
      this.entries.set(normalized, cached)
      return cached
    }
    const pending = this.inflight.get(normalized)
    if (pending) return pending
    const task = (async () => {
      try {
        const blob = await this.fetcher(normalized)
        const url = this.createObjectURL(blob)
        this.put(normalized, url)
        return url
      } catch {
        return null
      } finally {
        this.inflight.delete(normalized)
      }
    })()
    this.inflight.set(normalized, task)
    return task
  }

  put(source: string, url: string): void {
    const normalized = String(source || '').trim()
    if (!normalized || !url) return
    const existing = this.entries.get(normalized)
    if (existing && existing !== url) {
      this.revokeObjectURL(existing)
    }
    if (existing) this.entries.delete(normalized)
    this.entries.set(normalized, url)
    while (this.entries.size > this.maxEntries) {
      const oldestKey = this.entries.keys().next().value as string | undefined
      if (!oldestKey) break
      const oldestUrl = this.entries.get(oldestKey)
      this.entries.delete(oldestKey)
      if (oldestUrl) this.revokeObjectURL(oldestUrl)
    }
  }

  async resolve(source?: string | null): Promise<string | null> {
    if (!source) return null
    return this.get(source)
  }

  clear(): void {
    for (const url of this.entries.values()) {
      this.revokeObjectURL(url)
    }
    this.entries.clear()
    this.inflight.clear()
  }
}

export const mediaUrlCache = new MediaUrlCache()

export function getAuthMediaUrl(source?: string | null): Promise<string | null> {
  if (!source) return Promise.resolve(null)
  return mediaUrlCache.get(source)
}

export function clearMediaUrlCache(): void {
  mediaUrlCache.clear()
}

export function useAuthMediaUrl(source?: string | null): string | null {
  const [url, setUrl] = useState<string | null>(() =>
    source ? mediaUrlCache.peek(source) : null,
  )
  useEffect(() => {
    let active = true
    if (!source) {
      setUrl(null)
      return
    }
    const cached = mediaUrlCache.peek(source)
    if (cached) {
      setUrl(cached)
      return
    }
    setUrl(null)
    getAuthMediaUrl(source).then((resolved) => {
      if (active) setUrl(resolved)
    })
    return () => {
      active = false
    }
  }, [source])
  return url
}

export const MEDIA_CACHE_LIMIT = MAX_MEDIA_CACHE_ENTRIES
export const getMediaUrl = getAuthMediaUrl
export const clearMediaCache = clearMediaUrlCache
