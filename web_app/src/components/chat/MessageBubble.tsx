import { useEffect, useRef, useState } from 'react'
import {
  Copy,
  Download,
  FileText,
  MessageSquareReply,
  MoreHorizontal,
  Pause,
  Play,
  Star,
  Trash2,
  Undo2,
} from 'lucide-react'
import type { CardPayload, Message } from '../../api/types'
import { fetchAuthorizedBlob } from '../../api/http'
import { useAuthMediaUrl } from '../../api/media'
import { useI18n } from '../../i18n'
import { CatEmojiText } from '../common/CatEmojiText'
import { AuthImage, Avatar } from '../common/AuthImage'
import { CardMessage } from './CardMessage'
import { useUiStore } from '../../stores/uiStore'

function isDeleted(message: Message): boolean {
  return Boolean(message.deleted || message.deletedOnServer)
}

function formatTime(timestamp: number): string {
  if (!timestamp) return ''
  try {
    return new Date(timestamp).toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return ''
  }
}

function fileSizeLabel(bytes?: number): string {
  const value = Number(bytes || 0)
  if (!value) return ''
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

function AudioBubble({ message }: { message: Message }) {
  const { t } = useI18n()
  const url = useAuthMediaUrl(message.attachment?.url)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const [playing, setPlaying] = useState(false)
  const [progress, setProgress] = useState(0)
  const duration = message.attachment?.durationMs || 0
  const toggle = () => {
    const audio = audioRef.current
    if (!audio) return
    if (audio.paused) {
      void audio.play()
      setPlaying(true)
    } else {
      audio.pause()
      setPlaying(false)
    }
  }
  return (
    <div className="flex min-w-[170px] items-center gap-2">
      <button
        type="button"
        onClick={toggle}
        disabled={!url}
        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand-500 text-white disabled:opacity-40"
        aria-label={playing ? 'pause audio' : 'play audio'}
      >
        {playing ? <Pause size={16} /> : <Play size={16} />}
      </button>
      <div className="flex-1">
        <div className="h-1.5 overflow-hidden rounded-full bg-black/10">
          <div
            className="h-full rounded-full bg-brand-500 transition-all"
            style={{ width: `${Math.min(100, Math.max(0, progress))}%` }}
          />
        </div>
        <div className="mt-1 flex justify-between text-[10px] opacity-70">
          <span>{t('chat.recordVoice')}</span>
          <span>{duration > 0 ? `${Math.round(duration / 1000)}s` : ''}</span>
        </div>
      </div>
      {url ? (
        <audio
          ref={audioRef}
          src={url}
          preload="metadata"
          onTimeUpdate={(event) => {
            const target = event.currentTarget
            if (target.duration > 0) {
              setProgress((target.currentTime / target.duration) * 100)
            }
          }}
          onEnded={() => {
            setPlaying(false)
            setProgress(0)
          }}
          className="hidden"
        />
      ) : null}
    </div>
  )
}

function FileBubble({ message }: { message: Message }) {
  const { t } = useI18n()
  const showToast = useUiStore((state) => state.showToast)
  const attachment = message.attachment
  const [downloading, setDownloading] = useState(false)
  const download = async () => {
    if (!attachment?.url || downloading) return
    setDownloading(true)
    try {
      const blob = await fetchAuthorizedBlob(attachment.url)
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = attachment.filename || 'catchat-file'
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1_000)
    } catch {
      showToast(t('chat.downloadFailed'), 'error')
    } finally {
      setDownloading(false)
    }
  }
  return (
    <div className="flex min-w-[190px] max-w-[260px] items-center gap-2.5">
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-brand-100 text-brand-600">
        <FileText size={19} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium">
          {attachment?.filename || t('chat.fileDownload')}
        </div>
        <div className="text-[11px] opacity-70">{fileSizeLabel(attachment?.sizeBytes)}</div>
      </div>
      <button
        type="button"
        onClick={() => {
          void download()
        }}
        disabled={downloading}
        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full hover:bg-black/10"
        aria-label={t('chat.download')}
      >
        <Download size={16} />
      </button>
    </div>
  )
}

export function MessageBubble({
  message,
  conversationId,
  currentUserId,
  activeImageList,
  highlighted = false,
  onReply,
  onRecall,
  onDeleteLocal,
  onCollectSticker,
  onOpenImage,
  onCardAction,
}: {
  message: Message
  conversationId: string
  currentUserId?: string | null
  activeImageList: Message[]
  highlighted?: boolean
  onReply: (message: Message) => void
  onRecall: (message: Message) => void
  onDeleteLocal: (message: Message) => void
  onCollectSticker: (message: Message) => void
  onOpenImage: (images: Message[], index: number) => void
  onCardAction: (message: Message, action: string, options?: { optionId?: string; itemId?: string }) => void
}) {
  const { t } = useI18n()
  const showToast = useUiStore((state) => state.showToast)
  const [menuOpen, setMenuOpen] = useState(false)
  const longPressTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mine =
    message.senderType === 'user' &&
    Boolean(currentUserId) &&
    (message.senderId || message.sender?.id) === currentUserId
  const deleted = isDeleted(message)
  const attachment = message.attachment
  const imageUrl = attachment?.url
  const senderName =
    message.sender?.displayName || (mine ? t('chat.you') : '')
  const imageIndex = activeImageList.findIndex(
    (item) => item.id === message.id || (message.clientNonce && item.clientNonce === message.clientNonce),
  )
  const openImage = () => {
    if (deleted || imageIndex < 0) return
    onOpenImage(activeImageList, imageIndex)
  }
  const clearLongPress = () => {
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current)
      longPressTimer.current = null
    }
  }
  const startLongPress = () => {
    clearLongPress()
    longPressTimer.current = setTimeout(() => setMenuOpen(true), 500)
  }
  const copyText = async () => {
    try {
      await navigator.clipboard.writeText(message.text || '')
      showToast(t('common.copied'), 'success')
    } catch {
      showToast(t('common.error'), 'error')
    }
    setMenuOpen(false)
  }

  useEffect(() => {
    if (!menuOpen) return
    const close = () => setMenuOpen(false)
    window.addEventListener('click', close)
    return () => window.removeEventListener('click', close)
  }, [menuOpen])

  if (deleted) {
    return (
      <div className={`flex w-full ${mine ? 'justify-end' : 'justify-start'}`}>
        <div className="my-0.5 rounded-full bg-slate-200/70 px-3 py-1 text-xs text-slate-500">
          {t('chat.deletedMessage')}
        </div>
      </div>
    )
  }

  const bubbleTone = mine
    ? 'bg-brand-500 text-white'
    : 'bg-white text-slate-800 ring-1 ring-slate-100'
  const mutedTone = mine ? 'text-white/70' : 'text-slate-500'

  return (
    <div
      data-message-id={message.id}
      className={`group flex w-full items-end gap-2 rounded-2xl transition ${
        highlighted ? 'bg-amber-100/80 ring-2 ring-amber-300' : ''
      } ${mine ? 'flex-row-reverse' : ''}`}
      onContextMenu={(event) => {
        event.preventDefault()
        setMenuOpen(true)
      }}
      onTouchStart={startLongPress}
      onTouchEnd={clearLongPress}
      onTouchCancel={clearLongPress}
    >
      {!mine ? (
        <Avatar
          source={message.sender?.avatarUrl}
          name={senderName || '?'}
          size="sm"
          className="mb-4"
        />
      ) : null}
      <div className={`relative flex max-w-[82%] flex-col ${mine ? 'items-end' : 'items-start'}`}>
        {!mine ? (
          <div className="mb-0.5 px-1 text-[11px] text-slate-500">{senderName}</div>
        ) : null}
        <div className="relative">
          <div
            className={`rounded-2xl px-3 py-2 text-[15px] leading-relaxed shadow-sm ${bubbleTone} ${
              mine ? 'rounded-br-md' : 'rounded-bl-md'
            }`}
          >
            {message.replyToId ? (
              <div
                className={`mb-1.5 border-l-2 pl-2 text-xs ${
                  mine ? 'border-white/50 text-white/80' : 'border-brand-300 text-slate-500'
                }`}
              >
                <CatEmojiText
                  text={
                    message.replyTo?.text
                      ? `${message.replyTo.senderType === 'bot' ? 'Bot' : ''} ${message.replyTo.text}`.trim()
                      : t('chat.quoteReply')
                  }
                  allowStandaloneLarge={false}
                  inlineSize={16}
                />
              </div>
            ) : null}

            {message.type === 'image' ? (
              <div className="flex flex-col gap-1.5">
                <button type="button" onClick={openImage} className="block overflow-hidden rounded-xl bg-black/5">
                  <AuthImage
                    source={imageUrl}
                    alt={attachment?.filename || t('chat.uploadImage')}
                    className="block max-h-[260px] max-w-[220px] cursor-zoom-in object-contain"
                    fallbackClassName="h-28 w-36"
                  />
                </button>
                {message.text ? (
                  <CatEmojiText
                    text={message.text}
                    allowStandaloneLarge={false}
                    className="whitespace-pre-wrap break-words"
                  />
                ) : null}
              </div>
            ) : message.type === 'audio' ? (
              <AudioBubble message={message} />
            ) : message.type === 'file' ? (
              <FileBubble message={message} />
            ) : message.type === 'card' && message.card ? (
              <CardMessage
                card={message.card as CardPayload}
                onAction={(action, options) =>
                  onCardAction(message, action, options)
                }
              />
            ) : (
              <CatEmojiText
                text={message.text || ''}
                allowStandaloneLarge
                className="whitespace-pre-wrap break-words"
              />
            )}
            {mine && message.sendStatus === 'SENDING' ? (
              <div className={`mt-1 text-right text-[10px] ${mutedTone}`}>···</div>
            ) : null}
            {mine && message.sendStatus === 'FAILED' ? (
              <div className="mt-1 text-right text-[10px] text-rose-200">!</div>
            ) : null}
          </div>
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation()
              setMenuOpen((open) => !open)
            }}
            className={`absolute top-1/2 hidden h-7 w-7 -translate-y-1/2 items-center justify-center rounded-full bg-white text-slate-400 shadow ring-1 ring-slate-200 group-hover:flex ${
              mine ? '-left-9' : '-right-9'
            }`}
            aria-label={t('chat.messageActions')}
          >
            <MoreHorizontal size={15} />
          </button>
          {menuOpen ? (
            <div
              className={`absolute top-8 z-30 w-40 overflow-hidden rounded-xl bg-white py-1 text-xs text-slate-700 shadow-panel ring-1 ring-slate-100 ${
                mine ? 'right-0' : 'left-0'
              }`}
              onClick={(event) => event.stopPropagation()}
            >
              <button
                type="button"
                onClick={() => {
                  onReply(message)
                  setMenuOpen(false)
                }}
                className="flex w-full items-center gap-2 px-3 py-2 hover:bg-slate-50"
              >
                <MessageSquareReply size={14} /> {t('chat.quoteReply')}
              </button>
              {message.text ? (
                <button
                  type="button"
                  onClick={() => {
                    void copyText()
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2 hover:bg-slate-50"
                >
                  <Copy size={14} /> {t('common.copy')}
                </button>
              ) : null}
              {message.type === 'image' ? (
                <button
                  type="button"
                  onClick={() => {
                    onCollectSticker(message)
                    setMenuOpen(false)
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2 hover:bg-slate-50"
                >
                  <Star size={14} /> {t('chat.collectSticker')}
                </button>
              ) : null}
              {mine && !String(message.id).startsWith('local-') ? (
                <button
                  type="button"
                  onClick={() => {
                    onRecall(message)
                    setMenuOpen(false)
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2 text-amber-600 hover:bg-amber-50"
                >
                  <Undo2 size={14} /> {t('chat.recall')}
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => {
                  onDeleteLocal(message)
                  setMenuOpen(false)
                }}
                className="flex w-full items-center gap-2 px-3 py-2 text-rose-600 hover:bg-rose-50"
              >
                <Trash2 size={14} /> {t('chat.deleteLocal')}
              </button>
            </div>
          ) : null}
        </div>
        <div className={`mt-0.5 px-1 text-[10px] ${mutedTone}`}>
          {formatTime(message.createdAt)} · {conversationId.slice(0, 0)}
        </div>
      </div>
    </div>
  )
}
