import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { beforeEach, describe, expect, it } from 'vitest'
import {
  ALL_CAT_EMOJIS,
  CAT_EMOJI_BY_CODE,
  CATGIRL_EMOJI_CODES,
  catEmojisForPack,
  deleteLastCatEmojiOrChar,
  extractStandaloneCatEmojis,
  parseCatEmojiSegments,
} from '../lib/catEmojis'
import {
  clampGraceSeconds,
  createClosingState,
  filterActiveObservableEvents,
  remainingClosingSeconds,
  selectWorldLiveEvents,
} from '../lib/worldLogic'
import { ERROR_CODES, SUPPORTED_LOCALES, errorMessage, messages } from '../i18n'
import { MAX_MEDIA_CACHE_ENTRIES, MediaUrlCache } from '../api/media'
import {
  advanceDeletionCursor,
  loadDeletionCursor,
  syncOfflineDeletions,
} from '../api/ws'
import {
  currentStickerScopeKey,
  sha256HexBytes,
  useStickerStore,
} from '../stores/stickerStore'
import { mergeMessage } from '../lib/messageMerge'
import type { Message, WorldObservableEvent } from '../api/types'

const CWD = process.cwd()

function promptBuilderSource(): string {
  const candidates = [
    resolve(CWD, '../agent_runtime/prompt_builder.py'),
    resolve(CWD, '../../agent_runtime/prompt_builder.py'),
  ]
  const found = candidates.find((path) => existsSync(path))
  if (!found) throw new Error('prompt_builder.py not found')
  return readFileSync(found, 'utf8')
}

describe('cat emoji registry (47 codes)', () => {
  it('registers 47 unique codes with existing webp assets and packs', () => {
    expect(ALL_CAT_EMOJIS).toHaveLength(47)
    expect(new Set(ALL_CAT_EMOJIS.map((item) => item.code)).size).toBe(47)
    expect(Object.keys(CAT_EMOJI_BY_CODE)).toHaveLength(47)
    expect(catEmojisForPack('CATGIRL')).toHaveLength(20)
    expect(catEmojisForPack('CREAM')).toHaveLength(9)
    expect(catEmojisForPack('ORANGE')).toHaveLength(9)
    expect(catEmojisForPack('INK')).toHaveLength(9)
    const files = readdirSync(resolve(CWD, 'public/cat-emojis')).filter((name) =>
      name.endsWith('.webp'),
    )
    expect(files).toHaveLength(47)
    for (const item of ALL_CAT_EMOJIS) {
      expect(item.file.startsWith('/cat-emojis/cat_emoji_')).toBe(true)
      expect(item.file.endsWith('.webp')).toBe(true)
      const asset = resolve(CWD, 'public', item.file.replace(/^\//, ''))
      expect(existsSync(asset)).toBe(true)
    }
  })

  it('matches CATGIRL_EMOJI_CODES order/content in prompt_builder.py', () => {
    const source = promptBuilderSource()
    const block = source.slice(
      source.indexOf('CATGIRL_EMOJI_CODES'),
      source.indexOf(')', source.indexOf('CATGIRL_EMOJI_CODES')),
    )
    const pythonCodes = Array.from(block.matchAll(/"(\[[^\]]+\])"/g)).map(
      (match) => match[1],
    )
    expect(pythonCodes).toHaveLength(20)
    expect(Array.from(CATGIRL_EMOJI_CODES)).toEqual(pythonCodes)
  })

  it('parses segments while preserving unknown bracket codes as text', () => {
    const segments = parseCatEmojiSegments('你好[猫娘笑哭]世界[不存在][白猫开心]!')
    expect(segments.map((segment) => segment.type)).toEqual([
      'text',
      'emoji',
      'text',
      'emoji',
      'text',
    ])
    expect(segments[0]).toEqual({ type: 'text', text: '你好' })
    expect(segments[1].type === 'emoji' && segments[1].item.code).toBe('[猫娘笑哭]')
    expect(segments[2]).toEqual({ type: 'text', text: '世界[不存在]' })
    expect(segments[3].type === 'emoji' && segments[3].item.code).toBe('[白猫开心]')
    expect(parseCatEmojiSegments('plain text')).toEqual([
      { type: 'text', text: 'plain text' },
    ])
    expect(parseCatEmojiSegments('')).toEqual([])
  })

  it('detects standalone 1-3 emojis and rejects 4 or mixed content', () => {
    expect(extractStandaloneCatEmojis('[猫娘撒娇]')?.map((item) => item.code)).toEqual([
      '[猫娘撒娇]',
    ])
    expect(
      extractStandaloneCatEmojis(' [猫娘开心]  [白猫开心]\n')?.map((item) => item.code),
    ).toEqual(['[猫娘开心]', '[白猫开心]'])
    expect(
      extractStandaloneCatEmojis('[猫娘开心][白猫开心][橘猫开心]'),
    ).toHaveLength(3)
    expect(
      extractStandaloneCatEmojis('[猫娘开心][白猫开心][橘猫开心][线猫开心]'),
    ).toBeNull()
    expect(extractStandaloneCatEmojis('你好[猫娘开心]')).toBeNull()
    expect(extractStandaloneCatEmojis('[不存在]')).toBeNull()
    expect(extractStandaloneCatEmojis('')).toBeNull()
  })

  it('removes a whole trailing code or one Unicode code point', () => {
    expect(deleteLastCatEmojiOrChar('你好[猫娘笑哭]')).toBe('你好')
    expect(deleteLastCatEmojiOrChar('[猫娘笑哭]')).toBe('')
    expect(deleteLastCatEmojiOrChar('你好😀')).toBe('你好')
    expect(deleteLastCatEmojiOrChar('abc')).toBe('ab')
    expect(deleteLastCatEmojiOrChar('')).toBe('')
  })
})

describe('world logic', () => {
  const now = 10_000
  const events: WorldObservableEvent[] = [
    { id: 'expired', description: 'old', createdAt: 1, expiresAt: 9_000 },
    { id: 'active-1', description: 'a', actorName: '苏禾', createdAt: 5, expiresAt: 12_000 },
    { id: 'active-2', description: 'b', createdAt: 6, expiresAt: 0 },
    { id: 'active-3', description: 'c', createdAt: 7, expiresAt: 20_000 },
  ]

  it('filters expired events and sorts newest first, limiting live strip to 2', () => {
    const active = filterActiveObservableEvents(events, now)
    expect(active.map((event) => event.id)).toEqual([
      'active-3',
      'active-2',
      'active-1',
    ])
    expect(selectWorldLiveEvents(events, now, 2).map((event) => event.id)).toEqual([
      'active-3',
      'active-2',
    ])
  })

  it('clamps grace and calculates monotonic countdown seconds', () => {
    expect(clampGraceSeconds(undefined)).toBe(15)
    expect(clampGraceSeconds(0)).toBe(15)
    expect(clampGraceSeconds(999)).toBe(60)
    expect(clampGraceSeconds(0.2)).toBe(1)
    const state = createClosingState(
      { conversationId: 'c1', reason: 'user_left', closeAt: 12_000, graceSeconds: 15 },
      10_000,
      1_000,
    )
    expect(state.deadlinePerfMs).toBe(3_000)
    expect(remainingClosingSeconds(state, 1_000)).toBe(2)
    expect(remainingClosingSeconds(state, 2_500)).toBe(1)
    expect(remainingClosingSeconds(state, 3_500)).toBe(0)
    expect(remainingClosingSeconds(null, 1_000)).toBe(0)
  })
})

describe('i18n dictionaries', () => {
  it('keeps all three locale keys and placeholders 100% aligned', () => {
    const baseKeys = Object.keys(messages['zh-CN']).sort()
    for (const locale of SUPPORTED_LOCALES) {
      expect(Object.keys(messages[locale]).sort()).toEqual(baseKeys)
    }
    const placeholders = (value: string) =>
      Array.from(value.matchAll(/\{[a-zA-Z0-9_]+\}/g))
        .map((match) => match[0])
        .sort()
    for (const key of baseKeys) {
      const zh = (messages['zh-CN'] as Record<string, string>)[key]
      expect(zh.trim().length).toBeGreaterThan(0)
      for (const locale of SUPPORTED_LOCALES) {
        const value = (messages[locale] as Record<string, string>)[key]
        expect(value.trim().length).toBeGreaterThan(0)
        expect(placeholders(value)).toEqual(placeholders(zh))
      }
    }
    for (const code of ERROR_CODES) {
      const key = `error.${code}`
      for (const locale of SUPPORTED_LOCALES) {
        expect((messages[locale] as Record<string, string>)[key]).toBeTruthy()
      }
      expect(errorMessage('zh-CN', code)).toBeTruthy()
    }
  })
})

describe('secure media LRU cache', () => {
  it('caps entries at 120 and revokes evicted object URLs', async () => {
    expect(MAX_MEDIA_CACHE_ENTRIES).toBe(120)
    const revoked: string[] = []
    let counter = 0
    const cache = new MediaUrlCache({
      maxEntries: 2,
      fetcher: async () => new Blob(['x']),
      createObjectURL: () => `blob:test-${++counter}`,
      revokeObjectURL: (url) => {
        revoked.push(url)
      },
    })
    await cache.get('/api/media/a')
    await cache.get('/api/media/b')
    expect(cache.size).toBe(2)
    await cache.get('/api/media/c')
    expect(cache.size).toBe(2)
    expect(revoked).toEqual(['blob:test-1'])
    expect(cache.peek('/api/media/a')).toBeNull()
    await cache.get('/api/media/a')
    expect(cache.size).toBe(2)
    expect(revoked).toContain('blob:test-2')
    cache.clear()
    expect(cache.size).toBe(0)
    expect(revoked).toHaveLength(4)
  })
})

describe('offline deletion cursor sync', () => {
  it('isolates cursors by origin + user and advances monotonically', async () => {
    const storage = new Map<string, string>()
    const fakeStorage = {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => {
        storage.set(key, value)
      },
      removeItem: (key: string) => {
        storage.delete(key)
      },
      clear: () => storage.clear(),
      key: () => null,
      length: 0,
    } as unknown as Storage
    expect(advanceDeletionCursor('https://a', 'u1', 200, 'm2', fakeStorage)).toBe(true)
    expect(loadDeletionCursor('https://a', 'u1', fakeStorage)).toEqual({ ts: 200, id: 'm2' })
    expect(loadDeletionCursor('https://a', 'u2', fakeStorage)).toBeNull()
    expect(loadDeletionCursor('https://b', 'u1', fakeStorage)).toBeNull()
    expect(advanceDeletionCursor('https://a', 'u1', 100, 'm1', fakeStorage)).toBe(false)
    expect(loadDeletionCursor('https://a', 'u1', fakeStorage)).toEqual({ ts: 200, id: 'm2' })

    const deleted: string[] = []
    const result = await syncOfflineDeletions({
      origin: 'https://a',
      userId: 'u1',
      storage: fakeStorage,
      maxPages: 2,
      fetcher: async (params) => {
        expect(params.sinceTs).toBe(200)
        expect(params.sinceId).toBe('m2')
        return {
          serverNow: 500,
          deletions: [
            { messageId: 'm3', conversationId: 'c1', deletedAt: 300 },
          ],
          hasMore: false,
        }
      },
      onDeletion: (item) => deleted.push(item.messageId),
    })
    expect(result.map((item) => item.messageId)).toEqual(['m3'])
    expect(deleted).toEqual(['m3'])
    expect(loadDeletionCursor('https://a', 'u1', fakeStorage)).toEqual({
      ts: 300,
      id: 'm3',
    })

    const empty = await syncOfflineDeletions({
      origin: 'https://a',
      userId: 'u9',
      storage: fakeStorage,
      fetcher: async (params) => {
        expect(params.sinceTs).toBe(0)
        return { serverNow: 999, deletions: [], hasMore: false }
      },
    })
    expect(empty).toEqual([])
    expect(loadDeletionCursor('https://a', 'u9', fakeStorage)).toEqual({ ts: 999, id: '' })
  })
})

describe('sticker store and irreversible deletion merge', () => {
  beforeEach(() => {
    useStickerStore.getState().clear()
  })

  it('computes SHA-256 and deduplicates/isolates favorites', async () => {
    expect(sha256HexBytes(new TextEncoder().encode('abc'))).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    )
    const scopeA = currentStickerScopeKey('user-a', 'https://chat.example')
    const scopeB = currentStickerScopeKey('user-b', 'https://chat.example')
    expect(scopeA).not.toBe(scopeB)
    await useStickerStore.getState().loadForScope(scopeA)
    const blob = new Blob([new Uint8Array([1, 2, 3, 4])], { type: 'image/png' })
    const first = await useStickerStore.getState().addSticker(blob, 'a.png')
    expect(first.status).toBe('added')
    const duplicate = await useStickerStore.getState().addSticker(blob, 'renamed.png')
    expect(duplicate.status).toBe('exists')
    expect(useStickerStore.getState().favorites).toHaveLength(1)
    await useStickerStore.getState().loadForScope(scopeB)
    expect(useStickerStore.getState().favorites).toHaveLength(0)
    await useStickerStore.getState().loadForScope(scopeA)
    expect(useStickerStore.getState().favorites).toHaveLength(1)
    const sticker = useStickerStore.getState().favorites[0]
    await useStickerStore.getState().removeSticker(sticker.id)
    expect(useStickerStore.getState().favorites).toHaveLength(0)
  })

  it('keeps deletedOnServer irreversible when stale message arrives later', () => {
    const existing: Message = {
      id: 'm1',
      conversationId: 'c1',
      senderType: 'user',
      sender: { id: 'u1', type: 'user' },
      type: 'image',
      text: null,
      attachment: null,
      card: null,
      deletedOnServer: true,
      deleted: true,
      createdAt: 1000,
    }
    const stale: Message = {
      id: 'm1',
      conversationId: 'c1',
      senderType: 'user',
      sender: { id: 'u1', type: 'user' },
      type: 'image',
      text: 'revived text',
      attachment: { id: 'up1', kind: 'image', url: '/api/media/up1' },
      card: { cardType: 'poll', title: 'poll' },
      deleted: false,
      createdAt: 1000,
    }
    const merged = mergeMessage(existing, stale)
    expect(merged.deletedOnServer).toBe(true)
    expect(merged.deleted).toBe(true)
    expect(merged.text).toBeNull()
    expect(merged.attachment).toBeNull()
    expect(merged.card).toBeNull()
  })
})
