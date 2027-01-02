import { useEffect, useMemo, useRef, useState } from 'react'
import { FileText, Image as ImageIcon, Search } from 'lucide-react'
import { http } from '../../api/http'
import type { Message } from '../../api/types'
import { useI18n } from '../../i18n'
import { useStickerStore } from '../../stores/stickerStore'
import { useUiStore } from '../../stores/uiStore'
import { AuthImage } from '../common/AuthImage'
import { FullscreenImageViewer, type ViewerImage } from '../common/FullscreenImageViewer'
import { Modal } from '../common/Modal'

function HighlightedText({ text, query }: { text: string; query: string }) {
  const q = query.trim()
  if (!q) return <>{text}</>
  const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const parts = text.split(new RegExp(`(${escaped})`, 'gi'))
  return (
    <>
      {parts.map((part, index) =>
        part.toLowerCase() === q.toLowerCase() ? (
          <mark key={index} className="rounded bg-amber-200 px-0.5 text-slate-900">
            {part}
          </mark>
        ) : (
          <span key={index}>{part}</span>
        ),
      )}
    </>
  )
}

export function ChatSearchModal({
  open,
  conversationId,
  onClose,
  onJump,
}: {
  open: boolean
  conversationId: string
  onClose: () => void
  onJump: (message: Message) => void
}) {
  const { t } = useI18n()
  const showToast = useUiStore((state) => state.showToast)
  const [query, setQuery] = useState('')
  const [tab, setTab] = useState<'all' | 'image' | 'file'>('all')
  const [results, setResults] = useState<Message[]>([])
  const [loading, setLoading] = useState(false)
  const [viewer, setViewer] = useState<{ images: ViewerImage[]; index: number; messages: Message[] } | null>(null)
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const requestIdRef = useRef(0)

  useEffect(() => {
    if (!open) return
    setQuery('')
    setTab('all')
    setResults([])
  }, [open, conversationId])

  useEffect(() => {
    if (!open) return
    if (!query.trim() && tab === 'all') {
      setResults([])
      return
    }
    if (debounceRef.current) clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => {
      const requestId = ++requestIdRef.current
      setLoading(true)
      http
        .get<{ messages: Message[] }>(
          `/api/conversations/${conversationId}/messages`,
          {
            q: query.trim() || undefined,
            type: tab === 'image' ? 'image' : tab === 'file' ? 'file' : undefined,
            limit: 100,
          },
        )
        .then((response) => {
          if (requestId !== requestIdRef.current) return
          setResults(response.messages || [])
        })
        .catch(() => {
          if (requestId === requestIdRef.current) setResults([])
        })
        .finally(() => {
          if (requestId === requestIdRef.current) setLoading(false)
        })
    }, 300)
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current)
    }
  }, [open, query, tab, conversationId])

  const imageMessages = useMemo(
    () => results.filter((message) => message.type === 'image' && !message.deleted && !message.deletedOnServer),
    [results],
  )

  const openImageAt = (message: Message) => {
    const index = imageMessages.findIndex((item) => item.id === message.id)
    if (index < 0) return
    setViewer({
      images: imageMessages.map((item) => ({
        source: item.attachment?.url || '',
        filename: item.attachment?.filename || null,
      })),
      index,
      messages: imageMessages,
    })
  }

  return (
    <Modal open={open} title={t('chat.searchTitle')} onClose={onClose} wide>
      <div className="space-y-3">
        <div className="flex items-center gap-2 rounded-2xl border border-slate-200 bg-slate-50 px-3 py-2">
          <Search size={16} className="text-slate-400" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('chat.searchPlaceholder')}
            autoFocus
            className="min-w-0 flex-1 bg-transparent text-sm outline-none"
          />
        </div>
        <div className="flex gap-1.5">
          {(['all', 'image', 'file'] as const).map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setTab(item)}
              className={`flex items-center gap-1 rounded-full px-3 py-1 text-xs ${
                tab === item ? 'bg-brand-500 text-white' : 'bg-slate-100 text-slate-500'
              }`}
            >
              {item === 'image' ? <ImageIcon size={12} /> : item === 'file' ? <FileText size={12} /> : null}
              {item === 'all'
                ? t('chat.searchAll')
                : item === 'image'
                  ? t('chat.searchImages')
                  : t('chat.searchFiles')}
            </button>
          ))}
          {loading ? (
            <span className="ml-auto text-xs text-slate-400">{t('chat.searchLoading')}</span>
          ) : results.length > 0 ? (
            <span className="ml-auto text-xs text-slate-400">
              {t('chat.searchResults', { count: results.length })}
            </span>
          ) : null}
        </div>

        {!query.trim() && tab === 'all' ? (
          <div className="py-8 text-center text-xs text-slate-400">
            {t('chat.searchPlaceholder')}
          </div>
        ) : !loading && results.length === 0 ? (
          <div className="py-8 text-center text-xs text-slate-400">
            {t('chat.searchEmpty')}
          </div>
        ) : tab === 'image' || (tab === 'all' && imageMessages.length > 0 && query.trim() === '') ? (
          <div className="grid grid-cols-3 gap-1.5">
            {imageMessages.map((message) => (
              <button
                key={message.id}
                type="button"
                onClick={() => openImageAt(message)}
                className="aspect-square overflow-hidden rounded-xl bg-slate-50 ring-1 ring-slate-100"
              >
                <AuthImage
                  source={message.attachment?.url}
                  alt={message.attachment?.filename || t('chat.image_tab')}
                  className="h-full w-full object-contain"
                  fallbackClassName="h-full w-full"
                />
              </button>
            ))}
          </div>
        ) : (
          <div className="space-y-1">
            {results.map((message) => (
              <button
                key={message.id}
                type="button"
                onClick={() => {
                  if (message.type === 'image') {
                    openImageAt(message)
                  } else {
                    onJump(message)
                    onClose()
                  }
                }}
                className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left hover:bg-slate-50"
              >
                {message.type === 'image' ? (
                  <div className="h-10 w-10 shrink-0 overflow-hidden rounded-lg bg-slate-100">
                    <AuthImage
                      source={message.attachment?.url}
                      alt={message.attachment?.filename || t('chat.image_tab')}
                      className="h-full w-full object-contain"
                      fallbackClassName="h-full w-full"
                    />
                  </div>
                ) : null}
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm text-slate-700">
                    {message.text ? (
                      <HighlightedText text={message.text} query={query} />
                    ) : (
                      message.attachment?.filename || t('chat.unsupportedMessage')
                    )}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {message.sender?.displayName || ''}
                  </div>
                </div>
              </button>
            ))}
          </div>
        )}
      </div>

      {viewer ? (
        <FullscreenImageViewer
          images={viewer.images}
          initialIndex={viewer.index}
          onClose={() => setViewer(null)}
          onLocate={(index) => {
            const message = viewer.messages[index]
            setViewer(null)
            if (message) {
              onJump(message)
              onClose()
            }
          }}
          onCollectSticker={async (index) => {
            const image = viewer.images[index]
            if (!image) return
            const result = await useStickerStore
              .getState()
              .addStickerFromSource(image.source, image.filename || undefined)
            if (result.status === 'added') showToast(t('chat.stickerAdded'), 'success')
            else if (result.status === 'exists') showToast(t('chat.stickerExists'))
            else showToast(t('chat.stickerFailed'), 'error')
          }}
        />
      ) : null}
    </Modal>
  )
}
