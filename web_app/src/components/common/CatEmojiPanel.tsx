import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ImagePlus, Plus, Star } from 'lucide-react'
import { useI18n } from '../../i18n'
import {
  ALL_CAT_EMOJIS,
  CAT_EMOJI_PACKS,
  catEmojisForPack,
  deleteLastCatEmojiOrChar,
  type CatEmojiPack,
} from '../../lib/catEmojis'
import { useStickerStore, type FavoriteSticker } from '../../stores/stickerStore'
import { useUiStore } from '../../stores/uiStore'

type PanelTab = 'CATGIRL' | 'FAVORITES' | 'CREAM' | 'ORANGE' | 'INK'

const TAB_KEYS: Record<PanelTab, string> = {
  CATGIRL: 'chat.catgirl',
  FAVORITES: 'chat.favorites',
  CREAM: 'chat.cream',
  ORANGE: 'chat.orange',
  INK: 'chat.ink',
}

function FavoriteThumb({ sticker, onClick, onRemove }: {
  sticker: FavoriteSticker
  onClick: () => void
  onRemove: () => void
}) {
  const [url, setUrl] = useState<string>('')
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
      return
    }
    const objectUrl = URL.createObjectURL(sticker.blob)
    setUrl(objectUrl)
    return () => {
      URL.revokeObjectURL(objectUrl)
    }
  }, [sticker.blob])

  const startLongPress = () => {
    timer.current = setTimeout(() => {
      timer.current = null
      onRemove()
    }, 550)
  }
  const cancelLongPress = () => {
    if (timer.current) {
      clearTimeout(timer.current)
      timer.current = null
    }
  }

  return (
    <button
      type="button"
      onClick={onClick}
      onContextMenu={(event) => {
        event.preventDefault()
        onRemove()
      }}
      onPointerDown={startLongPress}
      onPointerUp={cancelLongPress}
      onPointerLeave={cancelLongPress}
      onPointerCancel={cancelLongPress}
      className="flex aspect-square items-center justify-center rounded-xl bg-white p-1.5 shadow-sm ring-1 ring-slate-200 transition active:scale-95"
      title={sticker.filename}
    >
      {url ? (
        <img src={url} alt={sticker.filename} className="h-full w-full object-contain" draggable={false} />
      ) : (
        <Star size={20} className="text-slate-300" />
      )}
    </button>
  )
}

export function CatEmojiPanel({
  onSelectCode,
  onBackspace,
  onSendSticker,
  onAddStickerFile,
}: {
  onSelectCode: (code: string) => void
  onBackspace: () => void
  onSendSticker: (sticker: FavoriteSticker) => void
  onAddStickerFile: (file: File) => void
}) {
  const { t } = useI18n()
  const [tab, setTab] = useState<PanelTab>('CATGIRL')
  const favorites = useStickerStore((state) => state.favorites)
  const removeSticker = useStickerStore((state) => state.removeSticker)
  const addSticker = useStickerStore((state) => state.addSticker)
  const showToast = useUiStore((state) => state.showToast)
  const fileRef = useRef<HTMLInputElement | null>(null)
  const [pendingDelete, setPendingDelete] = useState<FavoriteSticker | null>(null)

  const items =
    tab === 'FAVORITES' || tab === 'CATGIRL'
      ? tab === 'CATGIRL'
        ? catEmojisForPack('CATGIRL')
        : []
      : catEmojisForPack(tab as CatEmojiPack)

  const handleFile = async (file: File | undefined) => {
    if (!file) return
    onAddStickerFile(file)
    const result = await addSticker(file, file.name)
    if (result.status === 'added') showToast(t('chat.stickerAdded'), 'success')
    else if (result.status === 'exists') showToast(t('chat.stickerExists'))
    else showToast(t('chat.stickerFailed'), 'error')
  }

  return (
    <div className="flex h-[272px] flex-col border-t border-slate-200 bg-slate-50/95">
      <div className="flex items-center gap-1 border-b border-slate-200 px-2 py-1.5">
        <div className="no-scrollbar flex flex-1 items-center gap-1 overflow-x-auto">
          {(['CATGIRL', 'FAVORITES', 'CREAM', 'ORANGE', 'INK'] as PanelTab[]).map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setTab(item)}
              className={`shrink-0 rounded-full px-3 py-1.5 text-xs font-medium transition ${
                tab === item
                  ? 'bg-brand-500 text-white shadow-sm'
                  : 'text-slate-500 hover:bg-white'
              }`}
            >
              {t(TAB_KEYS[item])}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={onBackspace}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-white"
          aria-label={t('chat.backspace')}
          title={t('chat.backspace')}
        >
          <ArrowLeft size={17} />
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {tab === 'FAVORITES' ? (
          favorites.length === 0 ? (
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              className="flex h-full w-full flex-col items-center justify-center gap-1 text-sm text-slate-400"
            >
              <ImagePlus size={22} />
              <span>{t('chat.noFavorites')}</span>
            </button>
          ) : (
            <div className="grid grid-cols-4 gap-1.5">
              <button
                type="button"
                onClick={() => fileRef.current?.click()}
                className="flex aspect-square flex-col items-center justify-center gap-0.5 rounded-xl bg-white text-brand-500 ring-1 ring-dashed ring-brand-300"
              >
                <Plus size={20} />
                <span className="text-[10px]">{t('chat.addSticker')}</span>
              </button>
              {favorites.map((sticker) => (
                <FavoriteThumb
                  key={sticker.id}
                  sticker={sticker}
                  onClick={() => onSendSticker(sticker)}
                  onRemove={() => setPendingDelete(sticker)}
                />
              ))}
            </div>
          )
        ) : (
          <div className="grid grid-cols-5 gap-1.5">
            {items.map((item) => (
              <button
                key={item.code}
                type="button"
                onClick={() => onSelectCode(item.code)}
                className="flex aspect-square items-center justify-center rounded-xl bg-white p-1.5 shadow-sm ring-1 ring-slate-200 transition active:scale-95"
                title={item.code}
              >
                <img
                  src={item.file}
                  alt={item.label}
                  className="h-full w-full object-contain"
                  draggable={false}
                />
              </button>
            ))}
          </div>
        )}
      </div>

      <input
        ref={fileRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(event) => {
          void handleFile(event.target.files?.[0])
          event.target.value = ''
        }}
      />

      {pendingDelete ? (
        <div className="absolute inset-0 z-50 flex items-center justify-center bg-slate-900/30 p-4">
          <div className="w-full max-w-xs rounded-2xl bg-white p-4 shadow-panel">
            <div className="text-sm font-semibold">{t('chat.deleteStickerTitle')}</div>
            <div className="mt-1 text-xs text-slate-500">{t('chat.deleteStickerConfirm')}</div>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setPendingDelete(null)}
                className="rounded-lg px-3 py-1.5 text-sm text-slate-500 hover:bg-slate-100"
              >
                {t('common.cancel')}
              </button>
              <button
                type="button"
                onClick={() => {
                  const target = pendingDelete
                  setPendingDelete(null)
                  void removeSticker(target.id)
                  showToast(t('chat.stickerRemoved'))
                }}
                className="rounded-lg bg-rose-500 px-3 py-1.5 text-sm text-white hover:bg-rose-600"
              >
                {t('common.delete')}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
}

export function appendCodeAndTrim(text: string, code: string): string {
  return `${text}${code}`
}

export function backspaceEmojiAware(text: string): string {
  return deleteLastCatEmojiOrChar(text)
}

export function allEmojiCount(): number {
  return ALL_CAT_EMOJIS.length
}

export function packList(): readonly CatEmojiPack[] {
  return CAT_EMOJI_PACKS
}
