import type { Attachment } from '../../api/types'
import { useI18n } from '../../i18n'
import { AuthImage } from '../common/AuthImage'

export function FeedImageGrid({
  attachments,
  onOpenImage,
  className = '',
}: {
  attachments: Attachment[]
  onOpenImage: (images: Attachment[], index: number) => void
  className?: string
}) {
  const { t } = useI18n()
  const images = attachments.filter((item) => item.url).slice(0, 9)
  if (images.length === 0) return null
  if (images.length === 1) {
    const image = images[0]
    return (
      <button
        type="button"
        onClick={(event) => {
          event.stopPropagation()
          onOpenImage(images, 0)
        }}
        className={`block overflow-hidden rounded-xl bg-slate-50 ${className}`}
      >
        <AuthImage
          source={image.url}
          alt={image.filename || t('chat.image_tab')}
          className="block max-h-[320px] max-w-full cursor-zoom-in object-contain"
          fallbackClassName="h-40 w-56"
        />
      </button>
    )
  }
  return (
    <div className={`grid grid-cols-3 gap-1 ${className}`}>
      {images.map((image, index) => (
        <button
          key={image.id || index}
          type="button"
          onClick={(event) => {
            event.stopPropagation()
            onOpenImage(images, index)
          }}
          className="aspect-square overflow-hidden rounded-lg bg-slate-100"
        >
          <AuthImage
            source={image.url}
            alt={image.filename || t('chat.image_tab')}
            className="h-full w-full object-cover"
            fallbackClassName="h-full w-full"
          />
        </button>
      ))}
    </div>
  )
}
