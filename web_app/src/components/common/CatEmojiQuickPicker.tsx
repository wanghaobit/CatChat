import { CAT_EMOJI_PACKS, catEmojisForPack, type CatEmojiPack } from '../../lib/catEmojis'
import { useI18n } from '../../i18n'

const PACK_LABEL_KEYS: Record<CatEmojiPack, string> = {
  CATGIRL: 'chat.catgirl',
  CREAM: 'chat.cream',
  ORANGE: 'chat.orange',
  INK: 'chat.ink',
}

export function CatEmojiQuickPicker({
  onSelect,
  className = '',
}: {
  onSelect: (code: string) => void
  className?: string
}) {
  const { t } = useI18n()
  return (
    <div
      className={`max-h-56 space-y-2 overflow-y-auto rounded-2xl bg-slate-50 p-2 ring-1 ring-slate-100 ${className}`}
    >
      {CAT_EMOJI_PACKS.map((pack) => (
        <div key={pack}>
          <div className="mb-1 px-0.5 text-[10px] font-medium text-slate-400">
            {t(PACK_LABEL_KEYS[pack])}
          </div>
          <div className="flex flex-wrap gap-1">
            {catEmojisForPack(pack).map((item) => (
              <button
                key={item.code}
                type="button"
                onClick={() => onSelect(item.code)}
                title={item.code}
                className="flex h-9 w-9 items-center justify-center rounded-lg bg-white p-1 shadow-sm ring-1 ring-slate-100 transition active:scale-95"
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
        </div>
      ))}
    </div>
  )
}
