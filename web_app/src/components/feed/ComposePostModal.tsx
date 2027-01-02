import { useRef, useState } from 'react'
import { AtSign, ImagePlus, Smile, X } from 'lucide-react'
import type { Attachment } from '../../api/types'
import { useI18n } from '../../i18n'
import { extractHashtags, normalizePostTags } from '../../lib/feedLogic'
import { useChatStore } from '../../stores/chatStore'
import { useFeedStore } from '../../stores/feedStore'
import { useUiStore } from '../../stores/uiStore'
import { AuthImage } from '../common/AuthImage'
import { CatEmojiQuickPicker } from '../common/CatEmojiQuickPicker'
import { Modal } from '../common/Modal'

export function ComposePostModal({
  open,
  onClose,
}: {
  open: boolean
  onClose: () => void
}) {
  const { t } = useI18n()
  const bots = useChatStore((state) => state.bots)
  const showToast = useUiStore((state) => state.showToast)
  const [content, setContent] = useState('')
  const [tagsInput, setTagsInput] = useState('')
  const [selectedBotIds, setSelectedBotIds] = useState<string[]>([])
  const [showEmojiPicker, setShowEmojiPicker] = useState(false)
  const [showMentions, setShowMentions] = useState(false)
  const [uploads, setUploads] = useState<Attachment[]>([])
  const [uploading, setUploading] = useState(false)
  const [publishing, setPublishing] = useState(false)
  const fileRef = useRef<HTMLInputElement | null>(null)

  const reset = () => {
    setContent('')
    setTagsInput('')
    setSelectedBotIds([])
    setShowEmojiPicker(false)
    setShowMentions(false)
    setUploads([])
    setUploading(false)
  }

  const handleImages = async (files: File[]) => {
    if (files.length === 0) return
    const remaining = Math.max(0, 9 - uploads.length)
    if (remaining <= 0) {
      showToast(t('feed.imageLimit'), 'error')
      return
    }
    const selected = files.slice(0, remaining)
    if (files.length > remaining) showToast(t('feed.imageLimit'))
    setUploading(true)
    const added: Attachment[] = []
    try {
      for (const file of selected) {
        const attachment = await useFeedStore.getState().uploadImage(file)
        added.push(attachment)
      }
    } catch {
      showToast(t('common.error'), 'error')
    } finally {
      setUploads((prev) => [...prev, ...added].slice(0, 9))
      setUploading(false)
    }
  }

  const publish = async () => {
    if (publishing) return
    if (!content.trim() && uploads.length === 0) return
    setPublishing(true)
    try {
      const explicitTags = tagsInput
        .split(/[,，\s]+/)
        .map((tag) => tag.trim().replace(/^#+/, ''))
        .filter(Boolean)
      await useFeedStore.getState().createPost({
        content,
        tags: normalizePostTags(content, explicitTags),
        uploadIds: uploads.map((item) => item.id),
        mentionedBotIds: selectedBotIds,
      })
      showToast(t('feed.posted'), 'success')
      reset()
      onClose()
    } catch {
      showToast(t('feed.publishFailed'), 'error')
    } finally {
      setPublishing(false)
    }
  }

  const detectedTags = extractHashtags(content)
  const canPublish = Boolean(content.trim() || uploads.length > 0) && !publishing && !uploading

  return (
    <Modal
      open={open}
      title={t('feed.composeTitle')}
      onClose={onClose}
      wide
      footer={
        <>
          <button
            type="button"
            onClick={() => {
              reset()
              onClose()
            }}
            className="rounded-xl px-4 py-2 text-sm text-slate-500 hover:bg-slate-100"
          >
            {t('common.cancel')}
          </button>
          <button
            type="button"
            disabled={!canPublish}
            onClick={() => {
              void publish()
            }}
            className="rounded-xl bg-brand-500 px-5 py-2 text-sm font-medium text-white disabled:opacity-40"
          >
            {publishing ? t('feed.publishing') : t('feed.publish')}
          </button>
        </>
      }
    >
      <div className="space-y-3">
        <textarea
          value={content}
          onChange={(event) => setContent(event.target.value)}
          rows={4}
          placeholder={t('feed.contentPlaceholder')}
          className="w-full resize-none rounded-2xl border border-slate-200 bg-slate-50 px-3 py-2.5 text-[15px] leading-relaxed outline-none focus:border-brand-300 focus:bg-white"
        />
        {detectedTags.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {detectedTags.map((tag) => (
              <span key={tag} className="rounded-full bg-brand-50 px-2 py-0.5 text-xs text-brand-600">
                #{tag}
              </span>
            ))}
          </div>
        ) : null}

        {uploads.length > 0 ? (
          <div className="grid grid-cols-3 gap-1.5">
            {uploads.map((attachment, index) => (
              <div key={attachment.id || index} className="relative aspect-square overflow-hidden rounded-xl bg-slate-100">
                <AuthImage
                  source={attachment.url}
                  alt={attachment.filename || `image-${index}`}
                  className="h-full w-full object-cover"
                  fallbackClassName="h-full w-full"
                />
                <button
                  type="button"
                  onClick={() => setUploads((prev) => prev.filter((item) => item.id !== attachment.id))}
                  className="absolute right-1 top-1 flex h-6 w-6 items-center justify-center rounded-full bg-black/55 text-white"
                  aria-label={t('common.delete')}
                >
                  <X size={13} />
                </button>
              </div>
            ))}
          </div>
        ) : null}

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={uploading || uploads.length >= 9}
            onClick={() => fileRef.current?.click()}
            className="flex items-center gap-1 rounded-full bg-slate-100 px-2.5 py-1.5 text-xs text-slate-600 disabled:opacity-40"
          >
            <ImagePlus size={15} /> {uploading ? t('common.loading') : t('feed.addImages')}
          </button>
          <button
            type="button"
            onClick={() => {
              setShowEmojiPicker((open) => !open)
              setShowMentions(false)
            }}
            className={`flex items-center gap-1 rounded-full px-2.5 py-1.5 text-xs ${
              showEmojiPicker ? 'bg-brand-500 text-white' : 'bg-slate-100 text-slate-600'
            }`}
          >
            <Smile size={15} /> {t('feed.quickEmoji')}
          </button>
          <button
            type="button"
            onClick={() => {
              setShowMentions((open) => !open)
              setShowEmojiPicker(false)
            }}
            className={`flex items-center gap-1 rounded-full px-2.5 py-1.5 text-xs ${
              showMentions || selectedBotIds.length > 0
                ? 'bg-brand-500 text-white'
                : 'bg-slate-100 text-slate-600'
            }`}
          >
            <AtSign size={15} /> {t('feed.mentions')}
            {selectedBotIds.length > 0 ? ` (${selectedBotIds.length})` : ''}
          </button>
          <span className="ml-auto text-[11px] text-slate-400">
            {uploads.length}/9
          </span>
        </div>

        {showEmojiPicker ? (
          <CatEmojiQuickPicker
            onSelect={(code) => {
              setContent((prev) => `${prev}${code}`)
              setShowEmojiPicker(false)
            }}
          />
        ) : null}

        {showMentions ? (
          <div className="max-h-40 space-y-1 overflow-y-auto rounded-2xl bg-slate-50 p-2">
            {bots.map((bot) => {
              const checked = selectedBotIds.includes(bot.id)
              return (
                <label
                  key={bot.id}
                  className={`flex cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-xs ${
                    checked ? 'bg-brand-50 text-brand-700' : 'hover:bg-white'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(event) =>
                      setSelectedBotIds((prev) =>
                        event.target.checked
                          ? [...prev, bot.id]
                          : prev.filter((id) => id !== bot.id),
                      )
                    }
                  />
                  <span className="truncate">{bot.displayName}</span>
                </label>
              )
            })}
          </div>
        ) : null}

        <input
          value={tagsInput}
          onChange={(event) => setTagsInput(event.target.value)}
          placeholder={t('feed.tagsPlaceholder')}
          className="w-full rounded-xl border border-slate-200 px-3 py-2 text-xs outline-none focus:border-brand-300"
        />
        <input
          ref={fileRef}
          type="file"
          accept="image/*"
          multiple
          className="hidden"
          onChange={(event) => {
            const files = Array.from(event.target.files || [])
            event.target.value = ''
            void handleImages(files)
          }}
        />
      </div>
    </Modal>
  )
}
