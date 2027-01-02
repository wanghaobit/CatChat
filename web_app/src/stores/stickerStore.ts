import { create } from 'zustand'
import { fetchAuthorizedBlob, getWindowOrigin, normalizeServerBase } from '../api/http'

export interface FavoriteSticker {
  id: string
  key: string
  scopeKey: string
  hash: string
  filename: string
  mimeType: string
  size: number
  createdAt: number
  blob: Blob
}

export type StickerAddStatus = 'added' | 'exists' | 'error'

export interface StickerAddResult {
  status: StickerAddStatus
  sticker?: FavoriteSticker
}

export function stickerScopeKey(origin: string, userId: string): string {
  return `${normalizeServerBase(origin)}::${userId}`
}

export function currentStickerScopeKey(userId?: string | null, origin?: string): string {
  if (!userId) return ''
  return stickerScopeKey(origin || getWindowOrigin(), userId)
}

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
])

function rotr(value: number, bits: number): number {
  return (value >>> bits) | (value << (32 - bits))
}

export function sha256HexBytes(data: Uint8Array): string {
  const bitLength = data.length * 8
  const paddedLength = ((data.length + 9 + 63) >> 6) << 6
  const padded = new Uint8Array(paddedLength)
  padded.set(data)
  padded[data.length] = 0x80
  const view = new DataView(padded.buffer)
  view.setUint32(paddedLength - 8, Math.floor(bitLength / 0x100000000), false)
  view.setUint32(paddedLength - 4, bitLength >>> 0, false)
  const h = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
    0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ])
  const w = new Uint32Array(64)
  for (let offset = 0; offset < paddedLength; offset += 64) {
    for (let i = 0; i < 16; i += 1) {
      w[i] = view.getUint32(offset + i * 4, false)
    }
    for (let i = 16; i < 64; i += 1) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3)
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10)
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0
    }
    let [a, b, c, d, e, f, g, hh] = h
    for (let i = 0; i < 64; i += 1) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)
      const ch = (e & f) ^ (~e & g)
      const temp1 = (hh + S1 + ch + K[i] + w[i]) >>> 0
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)
      const maj = (a & b) ^ (a & c) ^ (b & c)
      const temp2 = (S0 + maj) >>> 0
      hh = g
      g = f
      f = e
      e = (d + temp1) >>> 0
      d = c
      c = b
      b = a
      a = (temp1 + temp2) >>> 0
    }
    h[0] = (h[0] + a) >>> 0
    h[1] = (h[1] + b) >>> 0
    h[2] = (h[2] + c) >>> 0
    h[3] = (h[3] + d) >>> 0
    h[4] = (h[4] + e) >>> 0
    h[5] = (h[5] + f) >>> 0
    h[6] = (h[6] + g) >>> 0
    h[7] = (h[7] + hh) >>> 0
  }
  return Array.from(h, (value) => value.toString(16).padStart(8, '0')).join('')
}

async function blobBytes(blob: Blob): Promise<Uint8Array> {
  if (typeof blob.arrayBuffer === 'function') {
    return new Uint8Array(await blob.arrayBuffer())
  }
  if (typeof FileReader !== 'undefined') {
    return new Promise<Uint8Array>((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => {
        const result = reader.result
        if (result instanceof ArrayBuffer) resolve(new Uint8Array(result))
        else reject(new Error('blob_read_failed'))
      }
      reader.onerror = () => reject(new Error('blob_read_failed'))
      reader.readAsArrayBuffer(blob)
    })
  }
  return new Uint8Array(await new Response(blob).arrayBuffer())
}

export async function sha256Hex(input: Blob | ArrayBuffer | Uint8Array): Promise<string> {
  let bytes: Uint8Array
  if (input instanceof Uint8Array) bytes = input
  else if (input instanceof ArrayBuffer) bytes = new Uint8Array(input)
  else bytes = await blobBytes(input)
  return sha256HexBytes(bytes)
}

const DB_NAME = 'catchat-stickers'
const DB_VERSION = 1
const STORE_NAME = 'stickers'
const memoryStore = new Map<string, FavoriteSticker>()

function openStickerDb(): Promise<IDBDatabase | null> {
  if (typeof indexedDB === 'undefined') return Promise.resolve(null)
  return new Promise((resolve) => {
    try {
      const request = indexedDB.open(DB_NAME, DB_VERSION)
      request.onupgradeneeded = () => {
        const db = request.result
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          const store = db.createObjectStore(STORE_NAME, { keyPath: 'key' })
          store.createIndex('scopeKey', 'scopeKey', { unique: false })
        }
      }
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
}

async function idbGetAllForScope(scopeKey: string): Promise<FavoriteSticker[]> {
  const db = await openStickerDb()
  if (!db) {
    return Array.from(memoryStore.values()).filter((item) => item.scopeKey === scopeKey)
  }
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, 'readonly')
      const store = tx.objectStore(STORE_NAME)
      const request = store.getAll()
      request.onsuccess = () => {
        const records = (request.result as FavoriteSticker[]).filter(
          (item) => item.scopeKey === scopeKey,
        )
        resolve(records)
      }
      request.onerror = () => resolve([])
    } catch {
      resolve([])
    }
  })
}

async function idbPut(record: FavoriteSticker): Promise<void> {
  const db = await openStickerDb()
  if (!db) {
    memoryStore.set(record.key, record)
    return
  }
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, 'readwrite')
      tx.objectStore(STORE_NAME).put(record)
      tx.oncomplete = () => resolve()
      tx.onerror = () => resolve()
    } catch {
      resolve()
    }
  })
}

async function idbDelete(key: string): Promise<void> {
  const db = await openStickerDb()
  if (!db) {
    memoryStore.delete(key)
    return
  }
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, 'readwrite')
      tx.objectStore(STORE_NAME).delete(key)
      tx.oncomplete = () => resolve()
      tx.onerror = () => resolve()
    } catch {
      resolve()
    }
  })
}

interface StickerState {
  scopeKey: string
  favorites: FavoriteSticker[]
  loading: boolean
  loadForScope: (scopeKey: string) => Promise<void>
  addSticker: (blob: Blob, filename?: string) => Promise<StickerAddResult>
  addStickerFromSource: (source: string, filename?: string) => Promise<StickerAddResult>
  removeSticker: (id: string) => Promise<void>
  clear: () => void
}

export const useStickerStore = create<StickerState>((set, get) => ({
  scopeKey: '',
  favorites: [],
  loading: false,

  loadForScope: async (scopeKey) => {
    const normalized = String(scopeKey || '')
    if (!normalized) {
      set({ scopeKey: '', favorites: [], loading: false })
      return
    }
    set({ scopeKey: normalized, loading: true })
    const records = await idbGetAllForScope(normalized)
    if (get().scopeKey !== normalized) return
    records.sort((a, b) => b.createdAt - a.createdAt)
    set({ favorites: records, loading: false })
  },

  addSticker: async (blob, filename) => {
    const scopeKey = get().scopeKey
    if (!scopeKey) return { status: 'error' }
    try {
      const hash = await sha256Hex(blob)
      const existing = get().favorites.find((item) => item.hash === hash)
      if (existing) return { status: 'exists', sticker: existing }
      const key = `${scopeKey}::${hash}`
      const record: FavoriteSticker = {
        id: key,
        key,
        scopeKey,
        hash,
        filename: filename?.trim() || `sticker-${hash.slice(0, 8)}.png`,
        mimeType: blob.type || 'image/png',
        size: blob.size,
        createdAt: Date.now(),
        blob,
      }
      await idbPut(record)
      if (get().scopeKey === scopeKey) {
        set({ favorites: [record, ...get().favorites] })
      }
      return { status: 'added', sticker: record }
    } catch {
      return { status: 'error' }
    }
  },

  addStickerFromSource: async (source, filename) => {
    try {
      const blob =
        source.startsWith('blob:') || source.startsWith('data:')
          ? await (await fetch(source)).blob()
          : await fetchAuthorizedBlob(source)
      return await get().addSticker(blob, filename)
    } catch {
      return { status: 'error' }
    }
  },

  removeSticker: async (id) => {
    const target = get().favorites.find((item) => item.id === id)
    if (!target) return
    await idbDelete(target.key)
    set({ favorites: get().favorites.filter((item) => item.id !== id) })
  },

  clear: () => set({ scopeKey: '', favorites: [], loading: false }),
}))
