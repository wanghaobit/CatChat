import { Fragment, type CSSProperties } from 'react'
import {
  extractStandaloneCatEmojis,
  parseCatEmojiSegments,
} from '../../lib/catEmojis'

export function CatEmojiText({
  text,
  className = '',
  allowStandaloneLarge = false,
  inlineSize,
}: {
  text: string
  className?: string
  allowStandaloneLarge?: boolean
  inlineSize?: number
}) {
  const content = text ?? ''
  if (allowStandaloneLarge) {
    const standalone = extractStandaloneCatEmojis(content)
    if (standalone && standalone.length > 0) {
      return (
        <span className={`inline-flex flex-wrap items-center gap-1.5 ${className}`}>
          {standalone.map((item, index) => (
            <img
              key={`${item.code}-${index}`}
              src={item.file}
              alt={item.label}
              title={item.label}
              className="h-[52px] w-[52px] select-none object-contain"
              draggable={false}
            />
          ))}
        </span>
      )
    }
  }
  const segments = parseCatEmojiSegments(content)
  const hasEmoji = segments.some((segment) => segment.type === 'emoji')
  if (!hasEmoji) {
    return <span className={className}>{content}</span>
  }
  const style: CSSProperties | undefined = inlineSize
    ? ({ width: `${inlineSize}px`, height: `${inlineSize}px` } as CSSProperties)
    : undefined
  return (
    <span className={className}>
      {segments.map((segment, index) =>
        segment.type === 'text' ? (
          <Fragment key={`t-${index}`}>{segment.text}</Fragment>
        ) : (
          <img
            key={`e-${index}-${segment.item.code}`}
            src={segment.item.file}
            alt={segment.item.label}
            title={segment.item.label}
            className="emoji-inline select-none"
            style={style}
            draggable={false}
          />
        ),
      )}
    </span>
  )
}
