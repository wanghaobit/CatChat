import {
  ArrowLeft,
  AtSign,
  FilePlus2,
  ImagePlus,
  Keyboard,
  Mic,
  Search,
  Send,
  Settings,
  Smile,
  Square,
  Trash2,
  X,
} from 'lucide-react'
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
} from 'react'
import type { Conversation, Message, SlashCommandDescriptor, SlashReceipt } from '../../api/types'
import { useI18n } from '../../i18n'
import { deleteLastCatEmojiOrChar } from '../../lib/catEmojis'
import { VoiceRecorder } from '../../lib/audioRecorder'
import { isWorldConversationKind } from '../../lib/worldLogic'
import { useAuthStore } from '../../stores/authStore'
import { useChatStore, type TypingActor } from '../../stores/chatStore'
import { useStickerStore, type FavoriteSticker } from '../../stores/stickerStore'
import { useUiStore } from '../../stores/uiStore'
import { useWorldStore } from '../../stores/worldStore'
import { Avatar } from '../common/AuthImage'
import { CatEmojiPanel } from '../common/CatEmojiPanel'
import { FullscreenImageViewer, type ViewerImage } from '../common/FullscreenImageViewer'
import { Modal } from '../common/Modal'
import { MessageBubble } from './MessageBubble'
import { GroupManageModal } from './GroupManageModal'
import { ChatSearchModal } from './ChatSearchModal'
import {
  WorldClosingBanner,
  WorldLiveStrip,
  WorldMembersDialog,
  WorldObservableDialog,
} from '../world/WorldComponents'
import { filterActiveObservableEvents } from '../../lib/worldLogic'

function TypingLabel({ actors }: { actors: TypingActor[] }) {
  const { t } = useI18n()
  if (!actors.length) return null
  return (
    <span className="truncate text-[11px] text-brand-500">
      {t('chat.typing', { name: actors[0].displayName || '...' })}
    </span>
  )
}

function ReceiptCard({
  receipt,
  onDismiss,
  onConfirm,
}: {
  receipt: SlashReceipt
  onDismiss: () => void
  onConfirm: (command: string) => void
}) {
  const { t } = useI18n()
  const output =
    receipt.message ||
    (receipt.data && typeof receipt.data === 'object' && 'output' in (receipt.data as Record<string, unknown>)
      ? String((receipt.data as Record<string, unknown>).output || '')
      : '') ||
    (typeof receipt.data === 'string' ? receipt.data : '')
  return (
    <div className="rounded-2xl border border-brand-100 bg-brand-50/80 px-3 py-2 text-xs text-slate-700">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="font-semibold text-brand-700">
            {receipt.title || t('chat.slashReceipt')}
          </div>
          {receipt.command ? (
            <div className="mt-0.5 font-mono text-[10px] text-slate-400">{receipt.command}</div>
          ) : null}
          {output ? <div className="mt-1 whitespace-pre-wrap break-words">{output}</div> : null}
          {receipt.confirmCommand ? (
            <button
              type="button"
              onClick={() => onConfirm(receipt.confirmCommand || '')}
              className="mt-1.5 rounded-lg bg-brand-500 px-2.5 py-1 text-[11px] text-white"
            >
              {t('common.confirm')}
            </button>
          ) : null}
        </div>
        <button
          type="button"
          onClick={onDismiss}
          className="rounded-full p-1 text-slate-400 hover:bg-white"
          aria-label={t('common.close')}
        >
          <X size={14} />
        </button>
      </div>
    </div>
  )
}

export function ChatRoom({ conversationId }: { conversationId: string }) {
  const { t } = useI18n()
  const user = useAuthStore((state) => state.user)
  const conversations = useChatStore((state) => state.conversations)
  const messagesMap = useChatStore((state) => state.messages)
  const hasMore = useChatStore((state) => state.hasMore[conversationId])
  const loadingOlder = useChatStore((state) => state.loadingOlder[conversationId])
  const loadingMessages = useChatStore((state) => state.loadingMessages[conversationId])
  const closing = useChatStore((state) => state.closing[conversationId])
  const receipts = useChatStore((state) => state.receipts[conversationId] || [])
  const slashCommands = useChatStore((state) => state.slashCommands[conversationId] || [])
  const typingActors = useChatStore((state) => state.typing[conversationId] || [])
  const bots = useChatStore((state) => state.bots)
  const worldView = useWorldStore((state) => state.view)
  const worldReceivedAt = useWorldStore((state) => state.receivedAtPerfMs)
  const showToast = useUiStore((state) => state.showToast)
  const closeConversation = useUiStore((state) => state.closeConversation)

  const conversation = conversations.find((item) => item.id === conversationId)
  const isWorld = isWorldConversationKind(conversation?.kind)
  const messages = messagesMap[conversationId] || []
  const visibleMessages = useMemo(
    () => messages.filter((message) => !message.hiddenLocally),
    [messages],
  )
  const imageMessages = useMemo(
    () =>
      visibleMessages.filter(
        (message) =>
          message.type === 'image' &&
          !message.deleted &&
          !message.deletedOnServer &&
          Boolean(message.attachment?.url),
      ),
    [visibleMessages],
  )
  const otherMembers = useMemo(
    () =>
      (conversation?.members || []).filter(
        (member) => !(member.type === 'user' && member.profile.id === user?.id),
      ),
    [conversation?.members, user?.id],
  )

  const store = useChatStore
  const [inputText, setInputText] = useState(() => conversation?.draft || '')
  const [replyTarget, setReplyTarget] = useState<Message | null>(null)
  const [mentionedBotIds, setMentionedBotIds] = useState<string[]>([])
  const [showMentionPicker, setShowMentionPicker] = useState(false)
  const [showEmojiPanel, setShowEmojiPanel] = useState(false)
  const [showMembersDialog, setShowMembersDialog] = useState(false)
  const [showObservableDialog, setShowObservableDialog] = useState(false)
  const [showSettingsDialog, setShowSettingsDialog] = useState(false)
  const [showSearchModal, setShowSearchModal] = useState(false)
  const [highlightedMessageId, setHighlightedMessageId] = useState<string | null>(null)
  const [viewerState, setViewerState] = useState<{ images: ViewerImage[]; index: number; messageIds: string[] } | null>(null)
  const [recording, setRecording] = useState(false)
  const [recordSeconds, setRecordSeconds] = useState(0)
  const [uploading, setUploading] = useState(false)
  const recorderRef = useRef<VoiceRecorder | null>(null)
  const recordTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const listRef = useRef<HTMLDivElement | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const imageInputRef = useRef<HTMLInputElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    setInputText(conversation?.draft || '')
    setReplyTarget(null)
    setMentionedBotIds([])
    setShowMentionPicker(false)
    setShowEmojiPanel(false)
    setRecording(false)
    recorderRef.current?.cancel()
    recorderRef.current = null
    setUploading(false)
    if (recordTimerRef.current) {
      clearInterval(recordTimerRef.current)
      recordTimerRef.current = null
    }
  }, [conversationId])

  useEffect(() => {
    if (!conversationId) return
    void store.getState().loadMessages(conversationId).catch(() => {
      showToast(t('common.error'), 'error')
    })
    void store.getState().loadSlashCommands(conversationId).catch(() => undefined)
    store.getState().markRead(conversationId)
  }, [conversationId, showToast, store, t])

  useEffect(() => {
    if (!listRef.current) return
    listRef.current.scrollTop = listRef.current.scrollHeight
  }, [conversationId, visibleMessages.length])

  useEffect(() => {
    return () => {
      recorderRef.current?.cancel()
      if (recordTimerRef.current) clearInterval(recordTimerRef.current)
    }
  }, [])

  const isGroup = conversation?.type === 'group'
  const botMembers = otherMembers.filter((member) => member.type === 'bot')



  const sendInput = async () => {
    const text = inputText.trim()
    if (!text && replyTarget == null) return
    if (!text) return
    if (recording) return
    if (text.startsWith('/')) {
      try {
        await store.getState().executeSlashCommand(conversationId, text)
        setInputText('')
        store.getState().setDraft(conversationId, '')
        setShowMentionPicker(false)
      } catch {
        showToast(t('common.error'), 'error')
      }
      return
    }
    try {
      await store.getState().sendText(conversationId, text, {
        replyToId: replyTarget?.id || null,
        mentionedBotIds: mentionedBotIds.length ? mentionedBotIds : undefined,
      })
      setInputText('')
      setReplyTarget(null)
      setMentionedBotIds([])
      setShowMentionPicker(false)
      setShowEmojiPanel(false)
      store.getState().setDraft(conversationId, '')
      requestAnimationFrame(() => {
        if (listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight
      })
    } catch {
      showToast(t('common.error'), 'error')
    }
  }

  const updateInput = (value: string) => {
    setInputText(value)
    store.getState().setDraft(conversationId, value)
    if (!isGroup) setShowMentionPicker(false)
  }

  const sendMediaBlob = async (
    kind: 'image' | 'file' | 'audio',
    blob: Blob,
    filename?: string,
  ) => {
    if (uploading) return
    setUploading(true)
    try {
      await store.getState().sendMedia(conversationId, kind, blob, filename, {
        replyToId: replyTarget?.id || null,
        text: kind === 'image' && inputText.trim() ? inputText.trim() : undefined,
      })
      if (kind === 'image' && inputText.trim()) {
        setInputText('')
        store.getState().setDraft(conversationId, '')
      }
      setReplyTarget(null)
      setShowEmojiPanel(false)
    } catch {
      showToast(t('common.error'), 'error')
    } finally {
      setUploading(false)
    }
  }

  const onPickFile = async (event: ChangeEvent<HTMLInputElement>, kind: 'image' | 'file') => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    await sendMediaBlob(kind, file, file.name)
  }

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const items = event.clipboardData?.items
    if (!items) return
    for (const item of Array.from(items)) {
      if (item.type.startsWith('image/')) {
        const file = item.getAsFile()
        if (file) {
          event.preventDefault()
          void sendMediaBlob('image', file, file.name || `paste-${Date.now()}.png`)
          return
        }
      }
    }
  }

  const startRecording = async () => {
    if (recording || uploading) return
    try {
      const recorder = new VoiceRecorder()
      await recorder.start()
      recorderRef.current = recorder
      setRecording(true)
      setRecordSeconds(0)
      recordTimerRef.current = setInterval(() => {
        setRecordSeconds((seconds) => seconds + 1)
      }, 1000)
    } catch (error) {
      const message = error instanceof Error ? error.message : ''
      showToast(t(message === 'media_recorder_unavailable' ? 'chat.recordingFailed' : 'chat.micDenied'), 'error')
    }
  }

  const stopRecording = async (cancel: boolean) => {
    const recorder = recorderRef.current
    recorderRef.current = null
    if (recordTimerRef.current) {
      clearInterval(recordTimerRef.current)
      recordTimerRef.current = null
    }
    setRecording(false)
    setRecordSeconds(0)
    if (!recorder) return
    if (cancel) {
      recorder.cancel()
      return
    }
    try {
      const recorded = await recorder.stop()
      if (!recorded) {
        showToast(t('chat.recordingFailed'), 'error')
        return
      }
      await sendMediaBlob('audio', recorded.blob, `voice-${Date.now()}.webm`)
    } catch {
      showToast(t('chat.recordingFailed'), 'error')
    }
  }

  const collectStickerFromMessage = async (message: Message) => {
    const source = message.attachment?.url
    if (!source) return
    const result = await useStickerStore
      .getState()
      .addStickerFromSource(source, message.attachment?.filename || undefined)
    if (result.status === 'added') showToast(t('chat.stickerAdded'), 'success')
    else if (result.status === 'exists') showToast(t('chat.stickerExists'))
    else showToast(t('chat.stickerFailed'), 'error')
  }

  const openViewerForImages = (images: Message[], initialIndex: number) => {
    setViewerState({
      images: images.map((message) => ({
        source: message.attachment?.url || '',
        filename: message.attachment?.filename || null,
      })),
      index: initialIndex,
      messageIds: images.map((message) => message.id),
    })
  }

  const handleCardAction = async (
    message: Message,
    action: string,
    options?: { optionId?: string; itemId?: string },
  ) => {
    try {
      await store.getState().sendCardAction(message.id, conversationId, action, options)
    } catch {
      showToast(t('card.actionFailed'), 'error')
    }
  }

  const mentionCandidates = otherMembers.filter((member) => member.profile.id)
  const slashMenuVisible = inputText.startsWith('/') && !inputText.includes(' ')
  const filteredSlashCommands = useMemo(() => {
    if (!slashMenuVisible) return []
    const lower = inputText.toLowerCase()
    return slashCommands.filter((command) => {
      const value = (command.command || '').toLowerCase()
      const title = (command.title || '').toLowerCase()
      return value.startsWith(lower) || title.includes(lower.slice(1))
    }).slice(0, 8)
  }, [slashCommands, slashMenuVisible, inputText])

  const insertMention = (member: (typeof otherMembers)[number]) => {
    const name = member.profile.displayName || '成员'
    const next = `${inputText}${inputText.endsWith('@') ? '' : '@'}${name} `
    updateInput(next)
    if (member.type === 'bot' && !mentionedBotIds.includes(member.profile.id)) {
      setMentionedBotIds([...mentionedBotIds, member.profile.id])
    }
    setShowMentionPicker(false)
    textareaRef.current?.focus()
  }

  const insertSlashCommand = (command: SlashCommandDescriptor) => {
    updateInput(`${command.command} `)
    textareaRef.current?.focus()
  }

  const selectEmojiCode = (code: string) => {
    updateInput(`${inputText}${code}`)
  }

  const backspaceInput = () => {
    updateInput(deleteLastCatEmojiOrChar(inputText))
  }

  const sendFavoriteSticker = async (sticker: FavoriteSticker) => {
    try {
      await store.getState().sendFavoriteSticker(conversationId, sticker.blob, sticker.filename, {
        replyToId: replyTarget?.id || null,
      })
      setShowEmojiPanel(false)
      setReplyTarget(null)
    } catch {
      showToast(t('chat.stickerFailed'), 'error')
    }
  }

  if (!conversation) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 bg-slate-50 p-6 text-sm text-slate-400">
        <span>{t('chat.closed')}</span>
        <button
          type="button"
          onClick={() => closeConversation()}
          className="rounded-full bg-white px-4 py-1.5 text-slate-600 shadow ring-1 ring-slate-200"
        >
          {t('common.back')}
        </button>
      </div>
    )
  }

  const title =
    conversation.type === 'group'
      ? conversation.title?.trim() || t('chats.groupDefault')
      : otherMembers[0]?.profile.displayName?.trim() ||
        conversation.title?.trim() ||
        t('chats.directTitle')
  const online =
    otherMembers.length === 1 ? Boolean(otherMembers[0]?.profile.online) : undefined

  return (
    <div className="flex h-full min-h-0 flex-col bg-[#fdf7fa]">
      <header className="safe-top flex shrink-0 items-center gap-2 border-b border-slate-200/80 bg-white/95 px-3 py-2 backdrop-blur">
        <button
          type="button"
          onClick={() => closeConversation()}
          className="rounded-full p-1.5 text-slate-500 hover:bg-slate-100 md:hidden"
          aria-label={t('common.back')}
        >
          <ArrowLeft size={20} />
        </button>
        <Avatar
          source={conversation.avatarUrl || otherMembers[0]?.profile.avatarUrl}
          name={title}
          size="sm"
          online={online}
        />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <h2 className="truncate text-sm font-semibold text-slate-800">{title}</h2>
            {isWorld ? (
              <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-700">
                {t('chats.onsite')}
              </span>
            ) : null}
          </div>
          {typingActors.length > 0 ? (
            <TypingLabel actors={typingActors} />
          ) : (
            <div className="truncate text-[11px] text-slate-400">
              {online === true
                ? t('common.online')
                : isGroup
                  ? t('chat.members', { count: conversation.members?.length || 0 })
                  : t('chats.directTitle')}
            </div>
          )}
        </div>
        <button
          type="button"
          onClick={() => setShowSearchModal(true)}
          className="rounded-full p-2 text-slate-500 hover:bg-slate-100"
          aria-label={t('chat.search')}
        >
          <Search size={18} />
        </button>
        {conversation.type === 'group' ? (
          <button
            type="button"
            onClick={() => (isWorld ? setShowMembersDialog(true) : setShowSettingsDialog(true))}
            className="rounded-full p-2 text-slate-500 hover:bg-slate-100"
            aria-label={isWorld ? t('chat.worldMembersTitle') : t('chat.settings')}
          >
            <Settings size={18} />
          </button>
        ) : null}
      </header>

      {isWorld && closing ? (
        <WorldClosingBanner
          state={closing}
          onLeaveNow={() => {
            setShowMembersDialog(false)
            setShowObservableDialog(false)
            closeConversation()
          }}
        />
      ) : null}
      {isWorld ? (
        <div className="shrink-0 pt-2">
          <WorldLiveStrip view={worldView} receivedAtPerfMs={worldReceivedAt} />
        </div>
      ) : null}

      <div
        ref={listRef}
        className="chat-scroll min-h-0 flex-1 space-y-2.5 overflow-y-auto px-3 py-3"
        onClick={() => {
          if (showEmojiPanel) setShowEmojiPanel(false)
          if (showMentionPicker) setShowMentionPicker(false)
        }}
      >
        {hasMore !== false ? (
          <div className="flex justify-center py-1">
            <button
              type="button"
              disabled={Boolean(loadingOlder)}
              onClick={() => {
                void store.getState().loadOlder(conversationId).catch(() => undefined)
              }}
              className="rounded-full bg-white px-3 py-1 text-xs text-slate-500 shadow-sm ring-1 ring-slate-200 disabled:opacity-50"
            >
              {loadingOlder ? t('chat.loadingOlder') : t('chat.loadOlder')}
            </button>
          </div>
        ) : null}
        {loadingMessages && visibleMessages.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-400">{t('common.loading')}</div>
        ) : null}
        {visibleMessages.map((message) => (
          <MessageBubble
            key={message.id || message.clientNonce}
            message={message}
            conversationId={conversationId}
            currentUserId={user?.id}
            activeImageList={imageMessages}
            highlighted={message.id === highlightedMessageId}
            onReply={(target) => {
              setReplyTarget(target)
              textareaRef.current?.focus()
            }}
            onRecall={(target) => {
              void store.getState().recallMessage(conversationId, target.id).then((ok) => {
                if (!ok) showToast(t('chat.recallFailed'), 'error')
              })
            }}
            onDeleteLocal={(target) => {
              store.getState().deleteLocalMessage(conversationId, target.id)
            }}
            onCollectSticker={(target) => {
              void collectStickerFromMessage(target)
            }}
            onOpenImage={openViewerForImages}
            onCardAction={(target, action, options) => {
              void handleCardAction(target, action, options)
            }}
          />
        ))}
        {!loadingMessages && visibleMessages.length === 0 ? (
          <div className="py-12 text-center text-xs text-slate-400">{t('chats.noMessages')}</div>
        ) : null}
      </div>

      {receipts.length > 0 ? (
        <div className="max-h-40 shrink-0 space-y-1.5 overflow-y-auto border-t border-slate-100 bg-white/90 px-3 py-2">
          {receipts.map((receipt, index) => (
            <ReceiptCard
              key={`${receipt.command || 'receipt'}-${index}`}
              receipt={receipt}
              onDismiss={() => store.getState().dismissReceipt(conversationId, index)}
              onConfirm={(command) => {
                void store.getState().executeSlashCommand(conversationId, command)
                store.getState().dismissReceipt(conversationId, index)
              }}
            />
          ))}
        </div>
      ) : null}

      <div className="safe-bottom shrink-0 border-t border-slate-200 bg-white/95 backdrop-blur">
        {replyTarget ? (
          <div className="flex items-center gap-2 border-b border-slate-100 px-3 py-1.5 text-xs text-slate-500">
            <div className="min-w-0 flex-1 truncate border-l-2 border-brand-300 pl-2">
              {t('chat.reply', {
                name: replyTarget.sender?.displayName || t('chat.you'),
              })}{' '}
              · {(replyTarget.text || '').slice(0, 60)}
            </div>
            <button
              type="button"
              onClick={() => setReplyTarget(null)}
              className="rounded-full p-1 hover:bg-slate-100"
              aria-label={t('chat.cancelReply')}
            >
              <X size={14} />
            </button>
          </div>
        ) : null}

        {showEmojiPanel ? (
          <div className="relative">
            <CatEmojiPanel
              onSelectCode={selectEmojiCode}
              onBackspace={backspaceInput}
              onSendSticker={(sticker) => {
                void sendFavoriteSticker(sticker)
              }}
              onAddStickerFile={() => undefined}
            />
          </div>
        ) : null}

        {showMentionPicker && isGroup ? (
          <div className="max-h-44 overflow-y-auto border-t border-slate-100 px-2 py-1.5">
            <div className="px-2 pb-1 text-[11px] text-slate-400">{t('chat.mentionTitle')}</div>
            {mentionCandidates.map((member) => (
              <button
                key={`${member.type}-${member.profile.id}`}
                type="button"
                onClick={() => insertMention(member)}
                className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs hover:bg-slate-50"
              >
                <Avatar
                  source={member.profile.avatarUrl}
                  name={member.profile.displayName || '?'}
                  size="sm"
                />
                <span className="truncate">{member.profile.displayName}</span>
                <span className="ml-auto text-[10px] text-slate-400">
                  {member.type === 'bot' ? 'Bot' : ''}
                </span>
              </button>
            ))}
          </div>
        ) : null}

        {slashMenuVisible && filteredSlashCommands.length > 0 ? (
          <div className="max-h-48 overflow-y-auto border-t border-slate-100 px-2 py-1.5">
            <div className="px-2 pb-1 text-[11px] text-slate-400">
              {t('chat.slashCommands')}
            </div>
            {filteredSlashCommands.map((command) => (
              <button
                key={command.command}
                type="button"
                onClick={() => insertSlashCommand(command)}
                className="flex w-full flex-col rounded-lg px-2 py-1.5 text-left hover:bg-slate-50"
              >
                <span className="font-mono text-xs text-brand-600">{command.command}</span>
                {command.title || command.description ? (
                  <span className="text-[11px] text-slate-400">
                    {command.title} {command.description ? `· ${command.description}` : ''}
                  </span>
                ) : null}
              </button>
            ))}
          </div>
        ) : null}

        {recording ? (
          <div className="flex items-center gap-2 px-3 py-2">
            <span className="flex h-2.5 w-2.5 animate-pulse rounded-full bg-rose-500" />
            <span className="flex-1 text-sm text-slate-600">
              {t('chat.recording', { seconds: recordSeconds })}
            </span>
            <button
              type="button"
              onClick={() => {
                void stopRecording(true)
              }}
              className="rounded-full px-3 py-1.5 text-xs text-slate-500 hover:bg-slate-100"
            >
              {t('chat.cancelRecording')}
            </button>
            <button
              type="button"
              onClick={() => {
                void stopRecording(false)
              }}
              className="flex items-center gap-1 rounded-full bg-brand-500 px-3 py-1.5 text-xs text-white"
            >
              <Square size={13} /> {t('chat.stopRecording')}
            </button>
          </div>
        ) : (
          <div className="flex items-end gap-1 px-2 py-1.5">
            <button
              type="button"
              onClick={() => {
                setShowEmojiPanel((open) => !open)
                setShowMentionPicker(false)
              }}
              className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full ${
                showEmojiPanel ? 'bg-brand-50 text-brand-600' : 'text-slate-500 hover:bg-slate-100'
              }`}
              aria-label={showEmojiPanel ? t('chat.keyboard') : t('chat.emoji')}
            >
              {showEmojiPanel ? <Keyboard size={21} /> : <Smile size={21} />}
            </button>
            <button
              type="button"
              onClick={() => imageInputRef.current?.click()}
              disabled={uploading}
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-slate-100 disabled:opacity-40"
              aria-label={t('chat.uploadImage')}
            >
              <ImagePlus size={20} />
            </button>
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={uploading}
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-slate-100 disabled:opacity-40"
              aria-label={t('chat.uploadFile')}
            >
              <FilePlus2 size={20} />
            </button>
            <button
              type="button"
              onClick={() => {
                if (isGroup) {
                  setShowMentionPicker((open) => !open)
                  setShowEmojiPanel(false)
                } else {
                  updateInput(`${inputText}@`)
                }
              }}
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-slate-100"
              aria-label={t('chat.mentionTitle')}
            >
              <AtSign size={20} />
            </button>
            <textarea
              ref={textareaRef}
              value={inputText}
              onChange={(event) => updateInput(event.target.value)}
              onPaste={onPaste}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault()
                  void sendInput()
                }
              }}
              rows={1}
              placeholder={uploading ? t('chat.uploading') : t('chat.placeholder')}
              className="max-h-28 min-h-[40px] flex-1 resize-none rounded-2xl border border-slate-200 bg-slate-50 px-3 py-2 text-[15px] leading-5 outline-none focus:border-brand-300 focus:bg-white"
            />
            {inputText.trim().length === 0 ? (
              <button
                type="button"
                onClick={() => {
                  void startRecording()
                }}
                disabled={uploading}
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-slate-100 disabled:opacity-40"
                aria-label={t('chat.recordVoice')}
              >
                <Mic size={20} />
              </button>
            ) : (
              <button
                type="button"
                onClick={() => {
                  void sendInput()
                }}
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-brand-500 text-white shadow-sm active:scale-95"
                aria-label={t('chat.send')}
              >
                <Send size={18} />
              </button>
            )}
          </div>
        )}

        <input
          ref={imageInputRef}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(event) => {
            void onPickFile(event, 'image')
          }}
        />
        <input
          ref={fileInputRef}
          type="file"
          className="hidden"
          onChange={(event) => {
            void onPickFile(event, 'file')
          }}
        />
      </div>

      {viewerState ? (
        <FullscreenImageViewer
          images={viewerState.images}
          initialIndex={viewerState.index}
          onClose={() => setViewerState(null)}
          onLocate={(index) => {
            const targetId = viewerState.messageIds[index]
            setViewerState(null)
            if (targetId) {
              requestAnimationFrame(() => {
                listRef.current
                  ?.querySelector(`[data-message-id="${targetId}"]`)
                  ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
              })
            }
          }}
          onCollectSticker={async (index) => {
            const image = viewerState.images[index]
            if (!image) return
            const result = await useStickerStore
              .getState()
              .addStickerFromSource(image.source, image.filename || undefined)
            if (result.status === 'added') showToast(t('chat.stickerAdded'), 'success')
            else if (result.status === 'exists') showToast(t('chat.stickerExists'))
            else showToast(t('chat.stickerFailed'), 'error')
          }}
        />
      ) : null}

      {showMembersDialog ? (
        <WorldMembersDialog
          open={showMembersDialog}
          onClose={() => setShowMembersDialog(false)}
          conversation={conversation}
        />
      ) : null}
      {showObservableDialog ? (
        <WorldObservableDialog
          open={showObservableDialog}
          onClose={() => setShowObservableDialog(false)}
          events={filterActiveObservableEvents(
            worldView?.observableEvents || [],
            Number(worldView?.nowMs || worldView?.serverNow || Date.now()),
          )}
        />
      ) : null}
      <GroupManageModal
        open={showSettingsDialog}
        conversationId={conversationId}
        onClose={() => setShowSettingsDialog(false)}
      />
      {showSearchModal ? (
        <ChatSearchModal
          open={showSearchModal}
          conversationId={conversationId}
          onClose={() => setShowSearchModal(false)}
          onJump={(target) => {
            setShowSearchModal(false)
            const currentList = useChatStore.getState().messages[conversationId] || []
            if (!currentList.some((item) => item.id === target.id)) {
              useChatStore.getState().mergeIncomingMessage(conversationId, target, {
                unread: false,
              })
            }
            setHighlightedMessageId(target.id)
            window.setTimeout(() => {
              setHighlightedMessageId((current) =>
                current === target.id ? null : current,
              )
            }, 2400)
            window.setTimeout(() => {
              listRef.current
                ?.querySelector(`[data-message-id="${target.id}"]`)
                ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
            }, 80)
          }}
        />
      ) : null}
    </div>
  )
}

