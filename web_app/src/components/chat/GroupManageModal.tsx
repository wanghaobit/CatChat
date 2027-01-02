import { useEffect, useMemo, useState } from 'react'
import { Crown, UserMinus, UserPlus, Users } from 'lucide-react'
import { http } from '../../api/http'
import { useI18n } from '../../i18n'
import { isGroupManageable } from '../../lib/adminLogic'
import { useAuthStore } from '../../stores/authStore'
import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'
import { Avatar } from '../common/AuthImage'
import { Modal } from '../common/Modal'

export function GroupManageModal({
  open,
  conversationId,
  onClose,
}: {
  open: boolean
  conversationId: string
  onClose: () => void
}) {
  const { t } = useI18n()
  const user = useAuthStore((state) => state.user)
  const conversation = useChatStore((state) =>
    state.conversations.find((item) => item.id === conversationId),
  )
  const bots = useChatStore((state) => state.bots)
  const users = useChatStore((state) => state.users)
  const showToast = useUiStore((state) => state.showToast)
  const closeConversation = useUiStore((state) => state.closeConversation)
  const [title, setTitle] = useState('')
  const [savingTitle, setSavingTitle] = useState(false)
  const [addType, setAddType] = useState<'bot' | 'user'>('bot')
  const [addId, setAddId] = useState('')
  const [adding, setAdding] = useState(false)
  const [dissolving, setDissolving] = useState(false)
  const [confirmDissolve, setConfirmDissolve] = useState(false)
  const [removingKey, setRemovingKey] = useState<string | null>(null)
  const manageable = isGroupManageable(conversation)

  useEffect(() => {
    if (!open || !conversation) return
    setTitle(conversation.title || '')
    setAddType('bot')
    setAddId('')
    setConfirmDissolve(false)
    void useChatStore.getState().loadDirectory()
  }, [open, conversation?.id])

  const memberIds = useMemo(() => {
    const botIds = new Set<string>()
    const userIds = new Set<string>()
    for (const member of conversation?.members || []) {
      if (member.type === 'bot') botIds.add(member.profile.id)
      else userIds.add(member.profile.id)
    }
    return { botIds, userIds }
  }, [conversation?.members])

  const availableBots = bots.filter((bot) => !memberIds.botIds.has(bot.id))
  const availableUsers = users.filter(
    (item) => item.id !== user?.id && !memberIds.userIds.has(item.id),
  )

  const saveTitle = async () => {
    if (!conversation || !title.trim() || savingTitle) return
    setSavingTitle(true)
    try {
      await http.patch(`/api/conversations/${conversation.id}`, {
        title: title.trim(),
      })
      await useChatStore.getState().refreshConversations()
      showToast(t('group.saved'), 'success')
    } catch {
      showToast(t('group.failed'), 'error')
    } finally {
      setSavingTitle(false)
    }
  }

  const addMember = async () => {
    if (!conversation || !addId || adding) return
    setAdding(true)
    try {
      await http.post(`/api/conversations/${conversation.id}/members`, {
        botIds: addType === 'bot' ? [addId] : [],
        userIds: addType === 'user' ? [addId] : [],
      })
      await useChatStore.getState().refreshConversations()
      setAddId('')
      showToast(t('group.saved'), 'success')
    } catch {
      showToast(t('group.failed'), 'error')
    } finally {
      setAdding(false)
    }
  }

  const removeMember = async (type: string, id: string) => {
    if (!conversation) return
    const key = `${type}-${id}`
    if (removingKey) return
    setRemovingKey(key)
    try {
      await http.delete(
        `/api/conversations/${conversation.id}/members/${type}/${id}`,
      )
      await useChatStore.getState().refreshConversations()
      showToast(t('group.saved'), 'success')
    } catch {
      showToast(t('group.failed'), 'error')
    } finally {
      setRemovingKey(null)
    }
  }

  const dissolve = async () => {
    if (!conversation || dissolving) return
    setDissolving(true)
    try {
      await http.delete(`/api/conversations/${conversation.id}`)
      useChatStore.getState().removeConversation(conversation.id)
      if (useUiStore.getState().activeConversationId === conversation.id) {
        closeConversation()
      }
      await useChatStore.getState().refreshConversations().catch(() => undefined)
      setConfirmDissolve(false)
      onClose()
    } catch {
      showToast(t('group.failed'), 'error')
    } finally {
      setDissolving(false)
    }
  }

  const candidates = addType === 'bot' ? availableBots : availableUsers

  return (
    <Modal open={open} title={t('group.manageTitle')} onClose={onClose} wide>
      {!conversation || !manageable ? (
        <div className="py-8 text-center text-sm text-slate-400">
          {conversation?.kind === 'world'
            ? t('group.worldManaged')
            : t('group.onlyNormalGroup')}
        </div>
      ) : (
        <div className="space-y-4">
          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-1.5 text-xs font-semibold text-slate-500">
              {t('group.name')}
            </div>
            <div className="flex gap-2">
              <input
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                className="min-w-0 flex-1 rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-brand-300"
              />
              <button
                type="button"
                disabled={!title.trim() || savingTitle}
                onClick={() => {
                  void saveTitle()
                }}
                className="shrink-0 rounded-xl bg-brand-500 px-3 py-2 text-xs font-medium text-white disabled:opacity-40"
              >
                {savingTitle ? t('common.saving') : t('group.saveName')}
              </button>
            </div>
          </section>

          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-slate-500">
              <Users size={14} /> {t('group.members')} ·{' '}
              {conversation.members?.length || 0}
            </div>
            <div className="space-y-1">
              {(conversation.members || []).map((member) => {
                const key = `${member.type}-${member.profile.id}`
                const isOwner = member.role === 'owner'
                return (
                  <div
                    key={key}
                    className="flex items-center gap-2 rounded-xl bg-white px-2.5 py-2 ring-1 ring-slate-100"
                  >
                    <Avatar
                      source={member.profile.avatarUrl}
                      name={member.profile.displayName || '?'}
                      size="sm"
                      online={member.profile.online}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1 truncate text-sm text-slate-700">
                        {member.profile.displayName}
                        {isOwner ? <Crown size={12} className="text-amber-500" /> : null}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {member.type === 'bot' ? 'Bot' : 'User'}
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={removingKey === key}
                      onClick={() => {
                        if (window.confirm(t('group.removeConfirm'))) {
                          void removeMember(member.type, member.profile.id)
                        }
                      }}
                      className="rounded-full p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-500 disabled:opacity-40"
                      aria-label={t('group.remove')}
                    >
                      <UserMinus size={15} />
                    </button>
                  </div>
                )
              })}
            </div>
          </section>

          <section className="rounded-2xl bg-slate-50 p-3">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-slate-500">
              <UserPlus size={14} /> {t('group.addMembers')}
            </div>
            <div className="flex flex-wrap gap-2">
              <select
                value={addType}
                onChange={(event) => {
                  setAddType(event.target.value as 'bot' | 'user')
                  setAddId('')
                }}
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-2 text-xs outline-none"
              >
                <option value="bot">{t('group.addBots')}</option>
                <option value="user">{t('group.addUsers')}</option>
              </select>
              <select
                value={addId}
                onChange={(event) => setAddId(event.target.value)}
                className="min-w-0 flex-1 rounded-xl border border-slate-200 bg-white px-2.5 py-2 text-xs outline-none"
              >
                <option value="">—</option>
                {candidates.map((item) => (
                  <option key={item.id} value={item.id}>
                    {'accountId' in item
                      ? `${item.displayName} (${item.accountId || ''})`
                      : item.displayName}
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={!addId || adding}
                onClick={() => {
                  void addMember()
                }}
                className="rounded-xl bg-brand-500 px-3 py-2 text-xs font-medium text-white disabled:opacity-40"
              >
                {t('common.add')}
              </button>
            </div>
          </section>

          <section className="rounded-2xl border border-rose-100 bg-rose-50/60 p-3">
            {confirmDissolve ? (
              <div className="space-y-2">
                <div className="text-xs text-rose-600">{t('group.dissolveConfirm')}</div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => setConfirmDissolve(false)}
                    className="flex-1 rounded-xl bg-white px-3 py-2 text-xs text-slate-500"
                  >
                    {t('common.cancel')}
                  </button>
                  <button
                    type="button"
                    disabled={dissolving}
                    onClick={() => {
                      void dissolve()
                    }}
                    className="flex-1 rounded-xl bg-rose-500 px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
                  >
                    {t('group.dissolve')}
                  </button>
                </div>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmDissolve(true)}
                className="w-full rounded-xl bg-rose-500 px-3 py-2 text-xs font-medium text-white"
              >
                {t('group.dissolve')}
              </button>
            )}
          </section>
        </div>
      )}
    </Modal>
  )
}
