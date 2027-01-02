import type { CSSProperties, ImgHTMLAttributes } from 'react'
import { ImageOff } from 'lucide-react'
import { useAuthMediaUrl } from '../../api/media'

interface AuthImageProps extends Omit<ImgHTMLAttributes<HTMLImageElement>, 'src'> {
  source?: string | null
  alt: string
  fallbackClassName?: string
  containerClassName?: string
}

export function AuthImage({
  source,
  alt,
  className = '',
  fallbackClassName = '',
  containerClassName = '',
  style,
  ...rest
}: AuthImageProps) {
  const url = useAuthMediaUrl(source)
  if (!url) {
    return (
      <div
        className={`flex items-center justify-center bg-slate-100 text-slate-400 ${fallbackClassName || className} ${containerClassName}`}
        aria-label={alt}
      >
        <ImageOff size={20} />
      </div>
    )
  }
  return (
    <img
      src={url}
      alt={alt}
      className={`${className} ${containerClassName}`}
      style={style as CSSProperties | undefined}
      loading="lazy"
      draggable={false}
      {...rest}
    />
  )
}

export function Avatar({
  source,
  name,
  size = 'md',
  online,
  className = '',
}: {
  source?: string | null
  name: string
  size?: 'sm' | 'md' | 'lg' | 'xl'
  online?: boolean
  className?: string
}) {
  const sizeClass =
    size === 'sm'
      ? 'h-8 w-8 text-xs'
      : size === 'lg'
        ? 'h-12 w-12 text-base'
        : size === 'xl'
          ? 'h-20 w-20 text-2xl'
          : 'h-10 w-10 text-sm'
  const initial = (name || '?').trim().slice(0, 1).toUpperCase() || '?'
  return (
    <div className={`relative shrink-0 ${className}`}>
      <div
        className={`${sizeClass} overflow-hidden rounded-full bg-gradient-to-br from-brand-100 to-brand-300 font-semibold text-brand-800 ring-2 ring-white`}
      >
        {source ? (
          <AuthImage
            source={source}
            alt={name}
            className="h-full w-full object-cover"
            fallbackClassName="h-full w-full"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center">{initial}</div>
        )}
      </div>
      {online ? (
        <span className="absolute bottom-0 right-0 h-3 w-3 rounded-full border-2 border-white bg-emerald-500" />
      ) : null}
    </div>
  )
}
