import type { FeedPost, FeedReply } from '../api/types'

export function extractHashtags(content: string): string[] {
  const tags: string[] = []
  const regex = /#([^\s#，,。.!！?？:：;；、]+)/g
  let match: RegExpExecArray | null
  while ((match = regex.exec(content || '')) !== null) {
    const tag = match[1].replace(/[，,。.!！?？:：;；]+$/g, '').trim()
    if (tag && !tags.includes(tag)) tags.push(tag)
  }
  return tags
}

export function normalizePostTags(content: string, explicitTags: string[] = []): string[] {
  const result: string[] = []
  for (const raw of [...extractHashtags(content), ...explicitTags]) {
    const tag = String(raw || '').trim().replace(/^#+/, '')
    if (tag && !result.includes(tag)) result.push(tag)
  }
  return result
}

export function mergePostLists(existing: FeedPost[], incoming: FeedPost[]): FeedPost[] {
  const map = new Map(existing.map((post) => [post.id, post]))
  for (const post of incoming) {
    const prev = map.get(post.id)
    map.set(post.id, prev ? { ...prev, ...post } : post)
  }
  return Array.from(map.values()).sort((a, b) => {
    if (b.createdAt !== a.createdAt) return b.createdAt - a.createdAt
    return String(b.id).localeCompare(String(a.id))
  })
}

export function mergeReplyLists(existing: FeedReply[], incoming: FeedReply[]): FeedReply[] {
  const map = new Map(existing.map((reply) => [reply.id, reply]))
  for (const reply of incoming) {
    const prev = map.get(reply.id)
    map.set(reply.id, prev ? { ...prev, ...reply } : reply)
  }
  return sortReplies(Array.from(map.values()))
}

export function sortReplies(replies: FeedReply[]): FeedReply[] {
  return [...replies].sort((a, b) => {
    if (a.createdAt !== b.createdAt) return a.createdAt - b.createdAt
    return String(a.id).localeCompare(String(b.id))
  })
}

export function replyDescendantIds(replies: FeedReply[], rootId: string): string[] {
  const ids = new Set<string>([rootId])
  let changed = true
  while (changed) {
    changed = false
    for (const reply of replies) {
      if (reply.parentReplyId && ids.has(reply.parentReplyId) && !ids.has(reply.id)) {
        ids.add(reply.id)
        changed = true
      }
    }
  }
  return Array.from(ids)
}

export function removeReplySubtree(replies: FeedReply[], rootId: string): FeedReply[] {
  const removed = new Set(replyDescendantIds(replies, rootId))
  return replies.filter((reply) => !removed.has(reply.id))
}

export function orderFeedReplies(replies: FeedReply[]): FeedReply[] {
  if (replies.length === 0) return []
  const sorted = sortReplies(replies)
  const byId = new Map(sorted.map((reply) => [reply.id, reply]))
  const children = new Map<string | null, FeedReply[]>()
  for (const reply of sorted) {
    const parent =
      reply.parentReplyId && byId.has(reply.parentReplyId)
        ? reply.parentReplyId
        : null
    const list = children.get(parent) || []
    list.push(reply)
    children.set(parent, list)
  }
  const result: FeedReply[] = []
  const visited = new Set<string>()
  const visit = (reply: FeedReply) => {
    if (visited.has(reply.id)) return
    visited.add(reply.id)
    result.push(reply)
    for (const child of children.get(reply.id) || []) {
      visit(child)
    }
  }
  for (const root of children.get(null) || []) {
    visit(root)
  }
  for (const reply of sorted) {
    if (!visited.has(reply.id)) visit(reply)
  }
  return result
}

export function buildComposePostPayload(input: {
  content: string
  tags?: string[]
  uploadIds?: string[]
  mentionedBotIds?: string[]
  mentionedUserIds?: string[]
}): Record<string, unknown> {
  const content = input.content.trim()
  return {
    content,
    tags: normalizePostTags(content, input.tags || []),
    uploadIds: input.uploadIds || [],
    mentionedBotIds: input.mentionedBotIds || [],
    mentionedUserIds: input.mentionedUserIds || [],
  }
}

export function buildFeedReplyPayload(input: {
  content: string
  parentReplyId?: string | null
  uploadIds?: string[]
  mentionedBotIds?: string[]
  mentionedUserIds?: string[]
}): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    content: input.content.trim(),
    uploadIds: input.uploadIds || [],
    mentionedBotIds: input.mentionedBotIds || [],
    mentionedUserIds: input.mentionedUserIds || [],
  }
  if (input.parentReplyId) payload.parentReplyId = input.parentReplyId
  return payload
}

export function canDeleteFeedItem(
  item: { authorType?: string; author?: { id?: string; type?: string }; authorId?: string },
  currentUserId: string | null | undefined,
  currentRole: string | null | undefined,
): boolean {
  if (currentRole === 'admin') return true
  const authorType = item.authorType || item.author?.type || ''
  const authorId = item.authorId || item.author?.id || ''
  return authorType === 'user' && Boolean(currentUserId) && authorId === currentUserId
}
