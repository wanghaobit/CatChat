import { useEffect, useRef, useState } from 'react'
import { Camera, Loader2 } from 'lucide-react'
import { http, uploadFile } from '../../api/http'
import type { Attachment, UserProfile } from '../../api/types'
import { useI18n } from '../../i18n'
import { useAuthStore } from '../../stores/authStore'
import { useUiStore } from '../../stores/uiStore'
import { Avatar } from '../common/AuthImage'
import { Modal } from '../common/Modal'

const COMMON_TIMEZONES = [
  'Asia/Shanghai',
  'Asia/Hong_Kong',
  'Asia/Tokyo',
  'Asia/Singapore',
  'UTC',
  'Europe/London',
  'America/New_York',
  'America/Los_Angeles',
]

export function ProfileEditModal({
  open,
  onClose,
}: {
  open: boolean
  onClose: () => void
}) {
  const { t } = useI18n()
  const user = useAuthStore((state) => state.user)
  const setUser = useAuthStore((state) => state.setUser)
  const showToast = useUiStore((state) => state.showToast)
  const [displayName, setDisplayName] = useState('')
  const [bio, setBio] = useState('')
  const [timezone, setTimezone] = useState('')
  const [avatarUpload, setAvatarUpload] = useState<Attachment | null>(null)
  const [uploading, setUploading] = useState(false)
  const [saving, setSaving] = useState(false)
  const fileRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (!open || !user) return
    setDisplayName(user.displayName || '')
    setBio(user.bio || '')
    setTimezone(user.timezone || '')
    setAvatarUpload(null)
  }, [open, user])

  const uploadAvatar = async (file: File | undefined) => {
    if (!file || uploading) return
    setUploading(true)
    try {
      const attachment = await uploadFile('image', file, file.name)
      setAvatarUpload(attachment)
    } catch {
      showToast(t('drawer.profileFailed'), 'error')
    } finally {
      setUploading(false)
    }
  }

  const save = async () => {
    const name = displayName.trim()
    if (!name || saving) return
    setSaving(true)
    try {
      const payload: Record<string, unknown> = {
        displayName: name,
        bio: bio.trim(),
      }
      if (timezone.trim()) payload.timezone = timezone.trim()
      if (avatarUpload) payload.avatarUploadId = avatarUpload.id
      const response = await http.put<{ user: UserProfile }>('/api/me', payload)
      setUser(response.user)
      setAvatarUpload(null)
      showToast(t('drawer.profileSaved'), 'success')
      onClose()
    } catch {
      showToast(t('drawer.profileFailed'), 'error')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title={t('drawer.editProfile')}
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl px-4 py-2 text-sm text-slate-500 hover:bg-slate-100"
          >
            {t('common.cancel')}
          </button>
          <button
            type="button"
            disabled={!displayName.trim() || saving || uploading}
            onClick={() => {
              void save()
            }}
            className="rounded-xl bg-brand-500 px-4 py-2 text-sm font-medium text-white disabled:opacity-40"
          >
            {saving ? t('common.saving') : t('drawer.saveProfile')}
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="relative rounded-full"
            aria-label={t('drawer.uploadAvatar')}
          >
            <Avatar
              source={avatarUpload?.url || user?.avatarUrl}
              name={displayName || user?.displayName || 'Me'}
              size="xl"
            />
            <span className="absolute bottom-0 right-0 flex h-7 w-7 items-center justify-center rounded-full bg-brand-500 text-white ring-2 ring-white">
              {uploading ? <Loader2 size={14} className="animate-spin" /> : <Camera size={14} />}
            </span>
          </button>
          <div className="text-xs text-slate-400">
            {uploading ? t('admin.avatarUploading') : t('drawer.uploadAvatar')}
          </div>
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-500">
            {t('drawer.displayName')}
          </label>
          <input
            value={displayName}
            onChange={(event) => setDisplayName(event.target.value)}
            className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm outline-none focus:border-brand-300"
          />
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-500">
            {t('drawer.bio')}
          </label>
          <textarea
            value={bio}
            onChange={(event) => setBio(event.target.value)}
            rows={3}
            className="w-full resize-none rounded-xl border border-slate-200 px-3 py-2 text-sm outline-none focus:border-brand-300"
          />
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-500">
            {t('drawer.timezone')}
          </label>
          <input
            value={timezone}
            onChange={(event) => setTimezone(event.target.value)}
            placeholder={t('drawer.timezoneHint')}
            className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm outline-none focus:border-brand-300"
          />
          <div className="mt-1.5 flex flex-wrap gap-1">
            {COMMON_TIMEZONES.map((tz) => (
              <button
                key={tz}
                type="button"
                onClick={() => setTimezone(tz)}
                className={`rounded-full px-2 py-0.5 text-[10px] ${
                  timezone === tz ? 'bg-brand-500 text-white' : 'bg-slate-100 text-slate-500'
                }`}
              >
                {tz}
              </button>
            ))}
          </div>
        </div>
        <input
          ref={fileRef}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(event) => {
            void uploadAvatar(event.target.files?.[0])
            event.target.value = ''
          }}
        />
      </div>
    </Modal>
  )
}
