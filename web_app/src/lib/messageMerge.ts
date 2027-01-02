import type { Message } from '../api/types'

export function messageMatches(existing: Message, incoming: Message): boolean {
  if (incoming.id && existing.id === incoming.id) return true
  if (incoming.id && existing.clientNonce && existing.clientNonce === incoming.id) return true
  if (incoming.id && existing.conversationId === incoming.conversationId && existing.id === incoming.id) {
    return true
  }
  if (
    incoming.clientNonce &&
    (existing.clientNonce === incoming.clientNonce || existing.id === incoming.clientNonce)
  ) {
    return true
  }
  return false
}

export function isDeletedMessage(message: Message): boolean {
  return Boolean(message.deleted || message.deletedOnServer)
}

function deletedFieldsCleared(message: Message): Message {
  return {
    ...message,
    deleted: true,
    deletedOnServer: true,
    text: null,
    attachment: null,
    card: null,
  }
}

export function mergeMessage(existing: Message | null | undefined, incoming: Message): Message {
  if (!existing) {
    return isDeletedMessage(incoming) ? deletedFieldsCleared(incoming) : { ...incoming }
  }
  const existingDeleted = isDeletedMessage(existing)
  const incomingDeleted = isDeletedMessage(incoming)
  if (existingDeleted || incomingDeleted) {
    return deletedFieldsCleared({
      ...existing,
      ...incoming,
      id: incoming.id || existing.id,
      clientNonce: existing.clientNonce ?? incoming.clientNonce ?? null,
      conversationId: incoming.conversationId || existing.conversationId,
      createdAt: incoming.createdAt || existing.createdAt,
    })
  }
  return {
    ...existing,
    ...incoming,
    id: incoming.id || existing.id,
    clientNonce: existing.clientNonce ?? incoming.clientNonce ?? null,
    conversationId: incoming.conversationId || existing.conversationId,
    createdAt: incoming.createdAt || existing.createdAt,
    attachment: incoming.attachment ?? existing.attachment ?? null,
    card: incoming.card ?? existing.card ?? null,
  }
}

export function mergeMessageLists(existing: Message[], incoming: Message[]): Message[] {
  const merged = [...existing]
  for (const message of incoming) {
    const index = merged.findIndex((item) => messageMatches(item, message))
    if (index >= 0) {
      merged[index] = mergeMessage(merged[index], message)
    } else {
      merged.push(isDeletedMessage(message) ? deletedFieldsCleared(message) : { ...message })
    }
  }
  return merged.sort((a, b) => {
    if (a.createdAt !== b.createdAt) return a.createdAt - b.createdAt
    return String(a.id).localeCompare(String(b.id))
  })
}

export function messagePreview(message: Message | null | undefined): string {
  if (!message) return ''
  if (isDeletedMessage(message)) return '[消息已撤回]'
  const text = String(message.text || '').trim()
  if (text) return text
  switch (message.type) {
    case 'image':
      return '[图片]'
    case 'audio':
      return '[语音]'
    case 'file':
      return '[文件]'
    case 'card':
      return '[卡片]'
    default:
      return '[消息]'
  }
}
