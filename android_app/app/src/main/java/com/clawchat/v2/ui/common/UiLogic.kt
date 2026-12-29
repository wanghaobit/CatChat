package com.clawchat.v2.ui.common

import com.clawchat.v2.data.local.BotEntity
import com.clawchat.v2.data.local.ConversationEntity
import com.clawchat.v2.data.local.MessageEntity
import com.clawchat.v2.data.local.UserEntity
import com.clawchat.v2.data.remote.AppJson
import com.clawchat.v2.data.remote.Attachment
import com.clawchat.v2.data.remote.ConversationMember
import com.clawchat.v2.data.remote.ConversationSettings
import java.util.Locale
import kotlinx.serialization.decodeFromString

/** Pure UI helpers shared by Compose screens and JVM unit tests. */

data class FeedFilter(val query: String, val tag: String)

data class ContentSegment(
    val text: String,
    val isTag: Boolean,
    val tag: String = ""
)

data class FriendItem(
    val id: String,
    val type: String,
    val displayName: String,
    val avatarUrl: String? = null,
    val online: Boolean = false,
    val bio: String = ""
)

private val HASHTAG_REGEX = Regex("#([^\\s#，。！？,!?;；:：、]+)")

fun friendKey(friend: FriendItem): String = "${friend.type}:${friend.id}"

fun normalizeTag(raw: String): String = raw.trim().trimStart('#').trim()

fun parseMembers(json: String): List<ConversationMember> =
    runCatching { AppJson.decodeFromString<List<ConversationMember>>(json) }
        .getOrDefault(emptyList())

fun parseConversationSettings(json: String): ConversationSettings =
    runCatching { AppJson.decodeFromString<ConversationSettings>(json) }
        .getOrDefault(ConversationSettings())

fun parseAttachments(json: String): List<Attachment> =
    runCatching { AppJson.decodeFromString<List<Attachment>>(json) }
        .getOrDefault(emptyList())

fun parseTags(json: String): List<String> =
    runCatching { AppJson.decodeFromString<List<String>>(json) }
        .getOrDefault(emptyList())

fun parseSingleAttachment(json: String?): Attachment? {
    if (json.isNullOrBlank()) return null
    return runCatching { AppJson.decodeFromString<Attachment>(json) }.getOrNull()
}

fun otherDirectMember(
    conversation: ConversationEntity,
    currentUserId: String?
): ConversationMember? {
    val members = parseMembers(conversation.membersJson)
    if (members.isEmpty()) return null
    val others = members.filterNot {
        it.type == "user" && currentUserId != null && it.profile.id == currentUserId
    }
    return others.firstOrNull { it.type == "bot" && it.profile.id != currentUserId }
        ?: others.firstOrNull { it.profile.id != currentUserId }
        ?: others.firstOrNull()
}

fun conversationTitle(
    conversation: ConversationEntity,
    currentUserId: String?
): String {
    if (conversation.type == "group") {
        return conversation.title?.takeIf { it.isNotBlank() } ?: "群聊"
    }
    val other = otherDirectMember(conversation, currentUserId)
    return other?.profile?.displayName?.takeIf { it.isNotBlank() }
        ?: conversation.title?.takeIf { it.isNotBlank() }
        ?: "私聊"
}

fun buildFriendItems(
    bots: List<BotEntity>,
    users: List<UserEntity>,
    currentUserId: String?
): List<FriendItem> {
    val botItems = bots.map {
        FriendItem(
            id = it.id,
            type = "bot",
            displayName = it.displayName.ifBlank { it.accountId.ifBlank { "伙伴" } },
            avatarUrl = it.avatarUrl,
            online = it.online,
            bio = it.bio
        )
    }
    val userItems = users.filter { it.id != currentUserId }.map {
        FriendItem(
            id = it.id,
            type = "user",
            displayName = it.displayName.ifBlank { it.username.ifBlank { "好友" } },
            avatarUrl = it.avatarUrl,
            online = it.online,
            bio = it.bio
        )
    }
    return (botItems + userItems).sortedBy { it.displayName }
}

fun isOwnMessage(message: MessageEntity, currentUserId: String?): Boolean =
    message.senderType == "user" &&
        !currentUserId.isNullOrBlank() &&
        message.senderId == currentUserId

fun messagePreviewText(message: MessageEntity?): String {
    if (message == null) return "引用消息"
    if (message.deletedOnServer) return "已撤回消息"
    val text = message.text?.trim().orEmpty()
    if (text.isNotEmpty()) return text
    return when (message.messageType) {
        "image" -> "[图片]"
        "audio" -> "[语音]"
        "file" -> "[文件]"
        else -> "[消息]"
    }
}

fun extractHashtags(text: String): List<String> =
    HASHTAG_REGEX.findAll(text)
        .map { normalizeTag(it.groupValues[1]) }
        .filter { it.isNotBlank() }
        .distinct()
        .toList()

fun appendHashtag(content: String, rawTag: String): String {
    val tag = normalizeTag(rawTag)
    if (tag.isBlank()) return content
    if (extractHashtags(content).any { it.equals(tag, ignoreCase = true) }) {
        return content
    }
    val base = content.trimEnd()
    return if (base.isEmpty()) "#$tag " else "$base #$tag "
}

fun splitContentWithHashtags(content: String): List<ContentSegment> {
    if (content.isEmpty()) return emptyList()
    val segments = mutableListOf<ContentSegment>()
    var cursor = 0
    for (match in HASHTAG_REGEX.findAll(content)) {
        if (match.range.first > cursor) {
            segments.add(ContentSegment(content.substring(cursor, match.range.first), false))
        }
        val tag = normalizeTag(match.groupValues[1])
        segments.add(ContentSegment(match.value, true, tag))
        cursor = match.range.last + 1
    }
    if (cursor < content.length) {
        segments.add(ContentSegment(content.substring(cursor), false))
    }
    return segments
}

fun parseFeedFilter(raw: String): FeedFilter {
    val text = raw.trim()
    if (text.isEmpty()) return FeedFilter(query = "", tag = "")
    val segments = splitContentWithHashtags(text)
    val tag = segments.firstOrNull { it.isTag }?.tag.orEmpty()
    val query = segments
        .filterNot { it.isTag }
        .joinToString(" ") { it.text }
        .replace(Regex("\\s+"), " ")
        .trim()
    return FeedFilter(query = query, tag = tag)
}

fun shouldOpenMentionPicker(previousText: String, newText: String): Boolean =
    newText.length > previousText.length && newText.endsWith("@")

fun shouldShowTimeDivider(
    previousCreatedAt: Long?,
    currentCreatedAt: Long,
    gapMillis: Long = 300_000L
): Boolean {
    if (previousCreatedAt == null) return true
    return currentCreatedAt - previousCreatedAt > gapMillis
}

/**
 * Resolves which bot members should be mentioned for an outgoing group message.
 *
 * - Manual `@昵称` text matches bots without opening the picker.
 * - Picked bot IDs whose `@昵称` was deleted from the text are discarded
 *   (ghost mentions never get sent).
 * - Multiple mentions / same-name bots are de-duplicated deterministically.
 */
fun resolveMentionedBotIds(
    text: String,
    members: List<ConversationMember>,
    pickedBotIds: Set<String>
): List<String> {
    val botMembers = members.filter {
        it.type == "bot" && it.profile.id.isNotBlank()
    }
    if (botMembers.isEmpty()) return emptyList()

    val names = botMembers
        .map { it.profile.displayName.trim() }
        .filter { it.isNotEmpty() }
        .distinct()
        .sortedByDescending { it.length }
    if (names.isEmpty()) return emptyList()

    val matchedNames = LinkedHashSet<String>()
    var cursor = 0
    while (cursor < text.length) {
        val at = text.indexOf('@', cursor)
        if (at < 0) break
        var matchedName: String? = null
        for (name in names) {
            val start = at + 1
            if (!text.startsWith(name, start)) continue
            val next = text.getOrNull(start + name.length)
            val boundary = next == null || !(next.isLetterOrDigit() || next == '_')
            if (boundary) {
                matchedName = name
                break
            }
        }
        if (matchedName != null) {
            matchedNames.add(matchedName)
            cursor = at + 1 + matchedName.length
        } else {
            cursor = at + 1
        }
    }

    val result = LinkedHashSet<String>()
    for (name in matchedNames) {
        val matchingBots = botMembers.filter { it.profile.displayName.trim() == name }
        val pickedMatching = matchingBots.filter { it.profile.id in pickedBotIds }
        val chosen = if (pickedMatching.isNotEmpty()) pickedMatching else matchingBots
        chosen.forEach { result.add(it.profile.id) }
    }
    // Picked IDs whose @name no longer appears in the text are ghost mentions.
    // Only picked bots still backed by a matched text mention are retained.
    for (bot in botMembers) {
        if (bot.profile.id !in pickedBotIds) continue
        val name = bot.profile.displayName.trim()
        if (name.isNotEmpty() && name in matchedNames) {
            result.add(bot.profile.id)
        }
    }
    return result.toList()
}

fun applyMentionSelection(currentText: String, displayName: String): String {
    val name = displayName.trim().ifEmpty { "成员" }
    val atIndex = currentText.lastIndexOf('@')
    val hasActiveMention = atIndex >= 0 &&
        currentText.substring(atIndex).none { it.isWhitespace() }
    return if (hasActiveMention) {
        currentText.substring(0, atIndex) + "@$name "
    } else {
        val prefix = if (currentText.isEmpty() || currentText.endsWith(" ")) {
            currentText
        } else {
            "$currentText "
        }
        "$prefix@$name "
    }
}

fun formatByteSize(bytes: Long): String {
    if (bytes <= 0L) return "0 B"
    val units = arrayOf("B", "KB", "MB", "GB")
    var value = bytes.toDouble()
    var unitIndex = 0
    while (value >= 1024.0 && unitIndex < units.lastIndex) {
        value /= 1024.0
        unitIndex++
    }
    return if (unitIndex == 0) {
        "${bytes} B"
    } else {
        String.format(Locale.US, "%.1f %s", value, units[unitIndex])
    }
}

fun formatUnreadCount(count: Int): String =
    if (count > 99) "99+" else count.coerceAtLeast(0).toString()
