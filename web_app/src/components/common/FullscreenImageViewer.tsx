import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ChevronLeft,
  ChevronRight,
  Download,
  ImageOff,
  MapPin,
  Star,
  X,
} from 'lucide-react'
import { fetchAuthorizedBlob } from '../../api/http'
import { useAuthMediaUrl } from '../../api/media'
import { useI18n } from '../../i18n'
import { useUiStore } from '../../stores/uiStore'

export interface ViewerImage {
  source: string
  filename?: string | null
}

function sanitizeFilename(name: string | null | undefined, fallback: string): string {
  const value = String(name || fallback).split('?')[0].split('/').pop() || fallback
  return value.replace(/[\\/:*?"<>|]+/g, '_') || fallback
}

async function downloadViewerImage(image: ViewerImage): Promise<void> {
  const source = String(image.source || '').trim()
  if (!source) throw new Error('empty_source')
  let blob: Blob
  if (source.startsWith('blob:') || source.startsWith('data:')) {
    blob = await (await fetch(source)).blob()
  } else if (source.startsWith('/api/') || source.startsWith('/api/media/')) {
    blob = await fetchAuthorizedBlob(source)
  } else if (/^https?:\/\//i.test(source) && !source.includes('/api/')) {
    blob = await (await fetch(source)).blob()
  } else {
    blob = await fetchAuthorizedBlob(source)
  }
  const objectUrl = URL.createObjectURL(blob)
  try {
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = sanitizeFilename(image.filename, 'catchat-image.png')
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
  } finally {
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1_000)
  }
}

function RoundActionButton({
  label,
  onClick,
  children,
}: {
  label: string
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      title={label}
      className="flex h-11 w-11 items-center justify-center rounded-full bg-black/45 text-white backdrop-blur transition active:scale-95 hover:bg-black/65"
    >
      {children}
    </button>
  )
}

export function FullscreenImageViewer({
  images,
  initialIndex = 0,
  onClose,
  onLocate,
  onCollectSticker,
  onDownload,
}: {
  images: ViewerImage[]
  initialIndex?: number
  onClose: () => void
  onLocate?: (index: number) => void
  onCollectSticker?: (index: number) => void
  onDownload?: (index: number) => void
}) {
  const { t } = useI18n()
  const showToast = useUiStore((state) => state.showToast)
  const safeInitial = Math.min(
    Math.max(0, initialIndex),
    Math.max(0, images.length - 1),
  )
  const [index, setIndex] = useState(safeInitial)
  const [scale, setScale] = useState(1)
  const [offset, setOffset] = useState({ x: 0, y: 0 })
  const [downloading, setDownloading] = useState(false)
  const dragRef = useRef<{ x: number; y: number; ox: number; oy: number } | null>(null)
  const pinchRef = useRef<{ distance: number; scale: number } | null>(null)
  const current = images[index]
  const resolved = useAuthMediaUrl(current?.source)

  const resetZoom = useCallback(() => {
    setScale(1)
    setOffset({ x: 0, y: 0 })
  }, [])

  const go = useCallback(
    (delta: number) => {
      if (images.length <= 1) return
      setIndex((prev) => (prev + delta + images.length) % images.length)
      resetZoom()
    },
    [images.length, resetZoom],
  )

  useEffect(() => {
    resetZoom()
  }, [index, resetZoom])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
      else if (event.key === 'ArrowLeft') go(-1)
      else if (event.key === 'ArrowRight') go(1)
      else if (event.key === '+' || event.key === '=') {
        setScale((prev) => Math.min(5, prev + 0.5))
      } else if (event.key === '-') {
        setScale((prev) => {
          const next = Math.max(1, prev - 0.5)
          if (next <= 1) setOffset({ x: 0, y: 0 })
          return next
        })
      } else if (event.key === '0') resetZoom()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [go, onClose, resetZoom])

  if (!current) return null

  const handleDownload = async () => {
    if (downloading) return
    if (onDownload) {
      onDownload(index)
      return
    }
    setDownloading(true)
    try {
      await downloadViewerImage(current)
      showToast(t('chat.savedGallery'), 'success')
    } catch {
      showToast(t('chat.downloadFailed'), 'error')
    } finally {
      setDownloading(false)
    }
  }

  const handleDoubleClick = () => {
    if (scale <= 1.05) {
      setScale(2.5)
    } else {
      resetZoom()
    }
  }

  const handleWheel = (event: React.WheelEvent) => {
    event.preventDefault()
    const next = Math.min(5, Math.max(1, scale + (event.deltaY < 0 ? 0.25 : -0.25)))
    setScale(next)
    if (next <= 1.02) setOffset({ x: 0, y: 0 })
  }

  const handlePointerDown = (event: React.PointerEvent) => {
    if (scale <= 1.02) return
    ;(event.target as Element).setPointerCapture?.(event.pointerId)
    dragRef.current = {
      x: event.clientX,
      y: event.clientY,
      ox: offset.x,
      oy: offset.y,
    }
  }
  const handlePointerMove = (event: React.PointerEvent) => {
    const drag = dragRef.current
    if (!drag) return
    setOffset({
      x: drag.ox + (event.clientX - drag.x),
      y: drag.oy + (event.clientY - drag.y),
    })
  }
  const handlePointerUp = () => {
    dragRef.current = null
  }
  const handleTouchStart = (event: React.TouchEvent) => {
    if (event.touches.length === 2) {
      const [a, b] = Array.from(event.touches)
      const distance = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY)
      pinchRef.current = { distance, scale }
    }
  }
  const handleTouchMove = (event: React.TouchEvent) => {
    if (event.touches.length === 2 && pinchRef.current) {
      const [a, b] = Array.from(event.touches)
      const distance = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY)
      const ratio = distance / Math.max(1, pinchRef.current.distance)
      const next = Math.min(5, Math.max(1, pinchRef.current.scale * ratio))
      setScale(next)
      if (next <= 1.02) setOffset({ x: 0, y: 0 })
    }
  }
  const handleTouchEnd = () => {
    pinchRef.current = null
  }

  return (
    <div
      className="fixed inset-0 z-[90] flex flex-col bg-black text-white"
      role="dialog"
      aria-modal="true"
    >
      <div className="safe-top relative z-20 flex items-center justify-center px-4 py-3">
        {images.length > 1 ? (
          <span className="rounded-full bg-black/45 px-3 py-1 text-xs font-medium backdrop-blur">
            {t('viewer.page', { current: index + 1, total: images.length })}
          </span>
        ) : null}
        <button
          type="button"
          onClick={onClose}
          className="absolute right-3 top-3 flex h-11 w-11 items-center justify-center rounded-full bg-black/45 backdrop-blur safe-top"
          aria-label={t('viewer.close')}
        >
          <X size={22} />
        </button>
      </div>

      <div
        className="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden"
        onDoubleClick={handleDoubleClick}
        onWheel={handleWheel}
      >
        {images.length > 1 ? (
          <>
            <button
              type="button"
              onClick={() => go(-1)}
              className="absolute left-2 z-20 flex h-10 w-10 items-center justify-center rounded-full bg-black/35 text-white backdrop-blur"
              aria-label="previous image"
            >
              <ChevronLeft size={24} />
            </button>
            <button
              type="button"
              onClick={() => go(1)}
              className="absolute right-2 z-20 flex h-10 w-10 items-center justify-center rounded-full bg-black/35 text-white backdrop-blur"
              aria-label="next image"
            >
              <ChevronRight size={24} />
            </button>
          </>
        ) : null}
        {resolved ? (
          <img
            src={resolved}
            alt={current.filename || 'image'}
            draggable={false}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerCancel={handlePointerUp}
            onTouchStart={handleTouchStart}
            onTouchMove={handleTouchMove}
            onTouchEnd={handleTouchEnd}
            className="max-h-full max-w-full touch-none select-none object-contain"
            style={{
              transform: `translate(${offset.x}px, ${offset.y}px) scale(${scale})`,
              transition: dragRef.current ? 'none' : 'transform 120ms ease-out',
            }}
          />
        ) : (
          <div className="flex flex-col items-center gap-2 text-white/70">
            <ImageOff size={32} />
            <span className="text-xs">{t('chat.unsupportedMessage')}</span>
          </div>
        )}
      </div>

      <div className="safe-bottom absolute bottom-0 right-0 z-20 flex items-center gap-3 p-5 pb-6">
        {onLocate ? (
          <RoundActionButton label={t('viewer.locate')} onClick={() => onLocate(index)}>
            <MapPin size={21} />
          </RoundActionButton>
        ) : null}
        {onCollectSticker ? (
          <RoundActionButton
            label={t('viewer.collect')}
            onClick={() => onCollectSticker(index)}
          >
            <Star size={21} />
          </RoundActionButton>
        ) : null}
        <RoundActionButton
          label={downloading ? t('viewer.saving') : t('viewer.save')}
          onClick={() => {
            void handleDownload()
          }}
        >
          <Download size={21} />
        </RoundActionButton>
      </div>
    </div>
  )
}
