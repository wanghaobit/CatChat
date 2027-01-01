package com.catchat.app.ui.common

import android.content.Context
import com.catchat.app.R
import com.catchat.app.data.local.BotEntity
import com.catchat.app.data.local.ConversationEntity
import com.catchat.app.data.local.FeedReplyEntity
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.local.UserEntity
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.Attachment
import com.catchat.app.data.remote.CardActionRequest
import com.catchat.app.data.remote.CardChecklistItem
import com.catchat.app.data.remote.CardPayload
import com.catchat.app.data.remote.CardState
import com.catchat.app.data.remote.ConversationMember
import com.catchat.app.data.remote.ConversationSettings
import com.catchat.app.data.remote.FeedNotification
import com.catchat.app.data.remote.SlashCommandDescriptor
import com.catchat.app.data.repo.ConversationClosingState
import java.time.Instant
import java.time.ZoneId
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
    val bio: String = "",
    val statusEmoji: String = "",
    val statusText: String = "",
    val statusUpdatedAt: Long? = null
)

fun isChecklistItemChecked(
    item: CardChecklistItem,
    state: CardState?
): Boolean = if (state != null) {
    item.id in state.checkedIds
} else {
    item.checked
}

fun shouldAutoScrollToBottom(
    firstScrollDone: Boolean,
    highlightMessageId: String?,
    previousLastMessageId: String?,
    currentLastMessageId: String?,
    isAtBottom: Boolean,
    isOwnLastMessage: Boolean
): Boolean {
    if (!firstScrollDone) {
        return highlightMessageId.isNullOrBlank()
    }
    if (!highlightMessageId.isNullOrBlank()) {
        return false
    }
    if (
        currentLastMessageId == null ||
        currentLastMessageId == previousLastMessageId
    ) {
        return false
    }
    return isAtBottom || isOwnLastMessage
}

fun formatBotStatusLabel(emoji: String, text: String): String {
    val cleanText = text.trim()
    if (cleanText.isEmpty()) return ""
    val cleanEmoji = emoji.trim()
    return if (cleanEmoji.isEmpty()) cleanText else "$cleanEmoji $cleanText"
}

fun formatDraftPreview(draftText: String): String = "[草稿] $draftText"

fun parseCardPayload(json: String?): CardPayload? {
    if (json.isNullOrBlank()) return null
    return runCatching {
        AppJson.decodeFromString<CardPayload>(json)
    }.getOrNull()
}

fun cardActionForPollOption(optionId: String): CardActionRequest =
    CardActionRequest(action = "vote", optionId = optionId)

fun cardActionForChecklistItem(itemId: String): CardActionRequest =
    CardActionRequest(action = "toggle", itemId = itemId)

fun cardPollFraction(count: Int, totalVoters: Int): Float {
    if (totalVoters <= 0) return 0f
    return (count.toFloat() / totalVoters.toFloat()).coerceIn(0f, 1f)
}

fun feedNotificationActionText(
    kind: String,
    actorName: String,
    preview: String = "",
    languageTag: String? = null
): String {
    val language = languageTag?.let { AppLanguage.fromTag(it) }
    val name = actorName.trim().ifEmpty {
        when (language) {
            AppLanguage.ZH_TW -> "有人"
            AppLanguage.EN -> "Someone"
            else -> "有人"
        }
    }
    val snippet = preview.trim()
    if (language == null) {
        return when (kind) {
            "like" -> "$name 赞了你的动态"
            "reply" -> if (snippet.isNotEmpty()) {
                "$name 回复了你：$snippet"
            } else {
                "$name 回复了你"
            }
            "mention" -> if (snippet.isNotEmpty()) {
                "$name 在动态中提到了你：$snippet"
            } else {
                "$name 在动态中提到了你"
            }
            else -> "$name 与你互动"
        }
    }
    return when (language) {
        AppLanguage.ZH_TW -> when (kind) {
            "like" -> "$name 讚了你的動態"
            "reply" -> if (snippet.isNotEmpty()) {
                "$name 回覆了你：$snippet"
            } else {
                "$name 回覆了你"
            }
            "mention" -> if (snippet.isNotEmpty()) {
                "$name 在動態中提到了你：$snippet"
            } else {
                "$name 在動態中提到了你"
            }
            else -> "$name 與你互動"
        }
        AppLanguage.EN -> when (kind) {
            "like" -> "$name liked your post"
            "reply" -> if (snippet.isNotEmpty()) {
                "$name replied to you: $snippet"
            } else {
                "$name replied to you"
            }
            "mention" -> if (snippet.isNotEmpty()) {
                "$name mentioned you in a post: $snippet"
            } else {
                "$name mentioned you in a post"
            }
            else -> "$name interacted with you"
        }
        else -> when (kind) {
            "like" -> "$name 赞了你的动态"
            "reply" -> if (snippet.isNotEmpty()) {
                "$name 回复了你：$snippet"
            } else {
                "$name 回复了你"
            }
            "mention" -> if (snippet.isNotEmpty()) {
                "$name 在动态中提到了你：$snippet"
            } else {
                "$name 在动态中提到了你"
            }
            else -> "$name 与你互动"
        }
    }
}

data class MentionResolution(
    val botIds: List<String>,
    val userIds: List<String>
) {
    val first: List<String> get() = botIds
    val second: List<String> get() = userIds
}

fun textMentionsDisplayName(text: String, displayName: String): Boolean {
    val name = displayName.trim()
    if (name.isEmpty()) return false
    var cursor = 0
    while (cursor < text.length) {
        val at = text.indexOf('@', cursor)
        if (at < 0) return false
        val start = at + 1
        if (text.startsWith(name, start)) {
            val next = text.getOrNull(start + name.length)
            val boundary = next == null ||
                !(next.isLetterOrDigit() || next == '_')
            if (boundary) return true
        }
        cursor = at + 1
    }
    return false
}

fun resolveMentionedIds(
    text: String,
    candidates: List<FriendItem>,
    pickedBotIds: Set<String> = emptySet(),
    pickedUserIds: Set<String> = emptySet()
): MentionResolution {
    val valid = candidates.filter {
        it.id.isNotBlank() && it.type in setOf("bot", "user")
    }
    if (valid.isEmpty()) return MentionResolution(emptyList(), emptyList())
    val names = valid
        .map { it.displayName.trim() }
        .filter { it.isNotEmpty() }
        .distinct()
        .sortedByDescending { it.length }
    if (names.isEmpty()) return MentionResolution(emptyList(), emptyList())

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
            val boundary = next == null ||
                !(next.isLetterOrDigit() || next == '_')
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

    val botIds = LinkedHashSet<String>()
    val userIds = LinkedHashSet<String>()
    for (name in matchedNames) {
        val matching = valid.filter { it.displayName.trim() == name }
        val bots = matching.filter { it.type == "bot" }
        val users = matching.filter { it.type == "user" }
        val pickedBots = bots.filter { it.id in pickedBotIds }
        val pickedUsers = users.filter { it.id in pickedUserIds }
        val chosenBots = if (pickedBots.isNotEmpty()) pickedBots else bots
        val chosenUsers = if (pickedUsers.isNotEmpty()) pickedUsers else users
        chosenBots.forEach { botIds.add(it.id) }
        chosenUsers.forEach { userIds.add(it.id) }
    }
    for (candidate in valid) {
        val name = candidate.displayName.trim()
        if (name.isEmpty() || name !in matchedNames) continue
        if (candidate.type == "bot" && candidate.id in pickedBotIds) {
            botIds.add(candidate.id)
        }
        if (candidate.type == "user" && candidate.id in pickedUserIds) {
            userIds.add(candidate.id)
        }
    }
    return MentionResolution(
        botIds = botIds.toList(),
        userIds = userIds.toList()
    )
}

fun resolveMentionedIds(
    text: String,
    bots: List<BotEntity>,
    users: List<UserEntity>,
    pickedBotIds: Set<String> = emptySet(),
    pickedUserIds: Set<String> = emptySet()
): MentionResolution = resolveMentionedIds(
    text = text,
    candidates = buildFriendItems(bots, users, currentUserId = null),
    pickedBotIds = pickedBotIds,
    pickedUserIds = pickedUserIds
)

data class UnreadJumpState(
    val initialUnreadCount: Int,
    val firstUnreadMessageId: String?,
    val unreadMentionMessageIds: List<String>
) {
    val hasMention: Boolean get() = unreadMentionMessageIds.isNotEmpty()
    val showMentionCapsule: Boolean get() = hasMention
    val showCountCapsule: Boolean
        get() = !hasMention &&
            initialUnreadCount >= 8 &&
            firstUnreadMessageId != null
    val visible: Boolean get() = showMentionCapsule || showCountCapsule
}

fun computeUnreadJumpState(
    messages: List<MessageEntity>,
    initialUnreadCount: Int,
    currentUserId: String?,
    currentUserDisplayName: String?
): UnreadJumpState {
    if (initialUnreadCount <= 0 || messages.isEmpty()) {
        return UnreadJumpState(
            initialUnreadCount = initialUnreadCount.coerceAtLeast(0),
            firstUnreadMessageId = null,
            unreadMentionMessageIds = emptyList()
        )
    }
    val slice = messages.takeLast(
        initialUnreadCount.coerceAtMost(messages.size)
    )
    val firstUnread = slice.firstOrNull { !isOwnMessage(it, currentUserId) }
        ?: slice.firstOrNull()
    val name = currentUserDisplayName?.trim().orEmpty()
    val mentionIds = if (name.isEmpty()) {
        emptyList()
    } else {
        slice
            .filter { !isOwnMessage(it, currentUserId) }
            .filter { textMentionsDisplayName(it.text.orEmpty(), name) }
            .map { it.id }
            .distinct()
    }
    return UnreadJumpState(
        initialUnreadCount = initialUnreadCount.coerceAtLeast(0),
        firstUnreadMessageId = firstUnread?.id,
        unreadMentionMessageIds = mentionIds
    )
}

val BUILTIN_SLASH_COMMAND_DESCRIPTORS: List<SlashCommandDescriptor> = listOf(
    SlashCommandDescriptor(
        command = "/status",
        title = "查看状态",
        description = "查看当前会话、模型与缓存命中率",
        usage = "/status",
        source = "builtin"
    ),
    SlashCommandDescriptor(
        command = "/model",
        title = "切换模型",
        description = "查看或切换当前 Bot 使用的模型",
        usage = "/model [default|<provider>/<model>]",
        source = "builtin"
    ),
    SlashCommandDescriptor(
        command = "/skills",
        title = "技能列表",
        description = "查看当前 Bot 的活跃技能",
        usage = "/skills [list|show <slug>]",
        source = "builtin"
    ),
    SlashCommandDescriptor(
        command = "/reminders",
        title = "定时提醒",
        description = "查看或取消定时提醒",
        usage = "/reminders [cancel <id>]",
        source = "builtin"
    ),
    SlashCommandDescriptor(
        command = "/jobs",
        title = "后台任务",
        description = "查看或取消后台任务",
        usage = "/jobs [cancel <job_id>]",
        source = "builtin"
    ),
    SlashCommandDescriptor(
        command = "/curate",
        title = "整理记忆",
        description = "手动触发一次今日记忆整理",
        usage = "/curate [YYYY-MM-DD]",
        source = "builtin"
    ),
    SlashCommandDescriptor(
        command = "/reset",
        title = "重置上下文",
        description = "重置当前会话上下文（需确认）",
        usage = "/reset [confirm <code>]",
        source = "builtin",
        adminOnly = true,
        requiresConfirm = true
    )
)

private val BUILTIN_SLASH_TEXT_RESOURCES: Map<String, Pair<Int, Int>> = mapOf(
    "/status" to (
        R.string.slash_status_title to R.string.slash_status_desc
        ),
    "/model" to (
        R.string.slash_model_title to R.string.slash_model_desc
        ),
    "/skills" to (
        R.string.slash_skills_title to R.string.slash_skills_desc
        ),
    "/reminders" to (
        R.string.slash_reminders_title to R.string.slash_reminders_desc
        ),
    "/jobs" to (
        R.string.slash_jobs_title to R.string.slash_jobs_desc
        ),
    "/curate" to (
        R.string.slash_curate_title to R.string.slash_curate_desc
        ),
    "/reset" to (
        R.string.slash_reset_title to R.string.slash_reset_desc
        )
)

private fun localizeBuiltinSlashDescriptor(
    context: Context,
    descriptor: SlashCommandDescriptor
): SlashCommandDescriptor {
    val resources = BUILTIN_SLASH_TEXT_RESOURCES[
        descriptor.command.trim().lowercase()
    ] ?: return descriptor
    return descriptor.copy(
        title = context.getString(resources.first),
        description = context.getString(resources.second)
    )
}

/**
 * Localized built-in slash command list for the current UI language.
 * Existing [BUILTIN_SLASH_COMMAND_DESCRIPTORS] remains unchanged for
 * compatibility with older tests/callers.
 */
fun localizedBuiltinSlashCommands(
    context: Context,
    isAdmin: Boolean
): List<SlashCommandDescriptor> =
    BUILTIN_SLASH_COMMAND_DESCRIPTORS
        .filter { isAdmin || !it.adminOnly }
        .map { localizeBuiltinSlashDescriptor(context, it) }

/** Re-localize server-returned built-ins by command name; skills stay intact. */
fun localizeSlashCommands(
    context: Context,
    commands: List<SlashCommandDescriptor>
): List<SlashCommandDescriptor> =
    commands.map { localizeBuiltinSlashDescriptor(context, it) }

fun filterSlashCommands(
    commands: List<SlashCommandDescriptor>,
    input: String
): List<SlashCommandDescriptor> {
    val trimmed = input.trimStart()
    if (!trimmed.startsWith("/")) return emptyList()
    if (trimmed.any { it.isWhitespace() }) return emptyList()
    return commands.filter {
        it.command.startsWith(trimmed, ignoreCase = true)
    }
}

fun builtinSlashCommands(
    commands: List<SlashCommandDescriptor>
): List<SlashCommandDescriptor> =
    commands.filter { it.source == "builtin" }

fun skillSlashCommands(
    commands: List<SlashCommandDescriptor>
): List<SlashCommandDescriptor> =
    commands.filter { it.source == "skill" }

fun slashCommandFillText(command: String): String =
    when {
        command.startsWith("/skill:") -> "$command "
        command == "/model" || command == "/skills" -> "$command "
        else -> command
    }

fun feedNotificationActorName(notification: FeedNotification): String =
    notification.actor.displayName.trim().ifEmpty { "有人" }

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

const val WORLD_CONVERSATION_KIND = "world"

fun isWorldConversationKind(kind: String?): Boolean =
    kind?.trim()?.lowercase() == WORLD_CONVERSATION_KIND

fun isWorldConversation(conversation: ConversationEntity?): Boolean =
    conversation != null && isWorldConversationKind(conversation.kind)

fun shouldShowGroupManageButton(
    conversationType: String?,
    conversationKind: String?
): Boolean = conversationType == "group" && !isWorldConversationKind(conversationKind)

fun isReadOnlyWorldMembersMode(kind: String?): Boolean =
    isWorldConversationKind(kind)

fun shouldExitArchivedWorldConversation(
    currentConversationId: String,
    archivedConversationId: String,
    conversationKind: String?
): Boolean =
    currentConversationId == archivedConversationId &&
        isWorldConversationKind(conversationKind)

fun remainingClosingSeconds(
    state: ConversationClosingState?,
    nowElapsedMs: Long
): Int {
    if (state == null) return 0
    val remainingMs = state.deadlineElapsedMs - nowElapsedMs
    if (remainingMs <= 0L) return 0
    val seconds = ((remainingMs + 999L) / 1000L).toInt()
    return seconds.coerceIn(0, 60)
}

fun worldChatArchiveMessageRes(reason: String?): Int =
    when (reason?.trim()?.lowercase()) {
        "user_left" -> R.string.world_chat_archived_user_left
        "ended" -> R.string.world_chat_archived_ended
        "empty" -> R.string.world_chat_archived_empty
        "disabled" -> R.string.world_chat_archived_disabled
        else -> R.string.world_chat_archived_unknown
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
            bio = it.bio,
            statusEmoji = it.statusEmoji,
            statusText = it.statusText,
            statusUpdatedAt = it.statusUpdatedAt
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
        "card" -> "[卡片]"
        else -> "[消息]"
    }
}

private val PREVIEW_TOKEN_TRANSLATIONS: Map<String, Triple<String, String, String>> =
    mapOf(
        "[图片]" to Triple("[图片]", "[圖片]", "[Image]"),
        "[语音]" to Triple("[语音]", "[語音]", "[Voice]"),
        "[文件]" to Triple("[文件]", "[檔案]", "[File]"),
        "[卡片]" to Triple("[卡片]", "[卡片]", "[Card]"),
        "[消息已撤回]" to Triple("[消息已撤回]", "[訊息已收回]", "[Message recalled]"),
        "[草稿]" to Triple("[草稿]", "[草稿]", "[Draft]"),
        "[消息]" to Triple("[消息]", "[訊息]", "[Message]")
    )

/**
 * Localize only known generic placeholder preview tokens. Normal user/Bot
 * message text is returned byte-for-byte untouched.
 */
fun localizePreviewToken(
    rawPreview: String,
    languageTag: String
): String {
    val translations = PREVIEW_TOKEN_TRANSLATIONS[rawPreview]
    if (translations != null) {
        return when (AppLanguage.fromTag(languageTag)) {
            AppLanguage.ZH_TW -> translations.second
            AppLanguage.EN -> translations.third
            AppLanguage.ZH_CN -> translations.first
        }
    }
    if (rawPreview.startsWith("[草稿] ")) {
        val localizedDraft = localizePreviewToken("[草稿]", languageTag)
        return "$localizedDraft ${rawPreview.removePrefix("[草稿] ")}"
    }
    return rawPreview
}

fun localizePreviewToken(
    context: Context,
    rawPreview: String
): String = localizePreviewToken(rawPreview, languageTagFor(context))

/**
 * Localized quoted-message preview. Normal text content is never rewritten;
 * only missing/deleted/token previews are localized.
 */
fun localizedMessagePreviewText(
    message: MessageEntity?,
    languageTag: String
): String {
    val language = AppLanguage.fromTag(languageTag)
    if (message == null) {
        return when (language) {
            AppLanguage.ZH_TW -> "引用訊息"
            AppLanguage.EN -> "Quoted message"
            AppLanguage.ZH_CN -> "引用消息"
        }
    }
    if (message.deletedOnServer) {
        return localizePreviewToken("[消息已撤回]", languageTag)
    }
    val text = message.text?.trim().orEmpty()
    if (text.isNotEmpty()) return text
    val token = when (message.messageType) {
        "image" -> "[图片]"
        "audio" -> "[语音]"
        "file" -> "[文件]"
        "card" -> "[卡片]"
        else -> "[消息]"
    }
    return localizePreviewToken(token, languageTag)
}

fun localizedMessagePreviewText(
    context: Context,
    message: MessageEntity?
): String = localizedMessagePreviewText(message, languageTagFor(context))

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

/**
 * Adaptive image thumbnail dimensions in dp. Missing/non-positive metadata
 * falls back to 180x180; aspect ratio is clamped to 0.55..1.8 with width in
 * 120..220dp and height in 100..260dp.
 */
fun computeImageThumbnailDp(width: Int?, height: Int?): Pair<Float, Float> {
    if (width == null || height == null || width <= 0 || height <= 0) {
        return 180f to 180f
    }
    val ratio = (width.toFloat() / height.toFloat()).coerceIn(0.55f, 1.8f)
    var w = 180f
    var h = 180f / ratio
    if (w < 120f) {
        w = 120f
        h = w / ratio
    } else if (w > 220f) {
        w = 220f
        h = w / ratio
    }
    if (h < 100f) {
        h = 100f
        w = h * ratio
    } else if (h > 260f) {
        h = 260f
        w = h * ratio
    }
    return w.coerceIn(120f, 220f) to h.coerceIn(100f, 260f)
}

private fun compareReplyOrder(
    first: FeedReplyEntity,
    second: FeedReplyEntity
): Int {
    val byTime = first.createdAt.compareTo(second.createdAt)
    return if (byTime != 0) byTime else first.id.compareTo(second.id)
}

/**
 * Flattens a feed comment tree into roots (sorted by createdAt/id) each
 * immediately followed by all descendants belonging to that root.
 * Orphan children become roots; cycles are broken deterministically.
 */
fun orderThreadedReplies(
    replies: List<FeedReplyEntity>
): List<FeedReplyEntity> {
    if (replies.isEmpty()) return emptyList()
    val byId = replies.associateBy { it.id }
    val rootIdByReplyId = HashMap<String, String>(replies.size)
    for (reply in replies) {
        val visited = LinkedHashSet<String>()
        var current = reply
        while (true) {
            if (!visited.add(current.id)) {
                val cycleRoot = visited
                    .mapNotNull { byId[it] }
                    .minWithOrNull(
                        Comparator { a, b -> compareReplyOrder(a, b) }
                    )
                rootIdByReplyId[reply.id] = cycleRoot?.id ?: reply.id
                break
            }
            val parentId = current.parentReplyId
            if (parentId.isNullOrBlank()) {
                rootIdByReplyId[reply.id] = current.id
                break
            }
            val parent = byId[parentId]
            if (parent == null) {
                rootIdByReplyId[reply.id] = current.id
                break
            }
            current = parent
        }
    }
    val roots = replies
        .filter { it.id == rootIdByReplyId[it.id] }
        .sortedWith { a, b -> compareReplyOrder(a, b) }
    val childrenByRoot = HashMap<String, MutableList<FeedReplyEntity>>()
    for (reply in replies) {
        val rootId = rootIdByReplyId[reply.id] ?: reply.id
        if (rootId == reply.id && reply.id in roots.map { it.id }) {
            continue
        }
        childrenByRoot.getOrPut(rootId) { mutableListOf() }.add(reply)
    }
    val result = ArrayList<FeedReplyEntity>(replies.size)
    for (root in roots) {
        result.add(root)
        val children = childrenByRoot[root.id].orEmpty()
            .sortedWith { a, b -> compareReplyOrder(a, b) }
        result.addAll(children)
    }
    // Append any unvisited replies (defensive fallback for malformed data).
    if (result.size < replies.size) {
        val seen = result.map { it.id }.toHashSet()
        result.addAll(
            replies.filterNot { it.id in seen }
                .sortedWith { a, b -> compareReplyOrder(a, b) }
        )
    }
    return result
}

fun formatDateGroupLabel(
    epochMs: Long,
    nowMs: Long = System.currentTimeMillis(),
    languageTag: String
): String {
    val language = AppLanguage.fromTag(languageTag)
    if (epochMs <= 0L) {
        return when (language) {
            AppLanguage.ZH_TW -> "未知時間"
            AppLanguage.EN -> "Unknown time"
            else -> "未知时间"
        }
    }
    val zone = ZoneId.systemDefault()
    val date = Instant.ofEpochMilli(epochMs).atZone(zone).toLocalDate()
    val today = Instant.ofEpochMilli(nowMs).atZone(zone).toLocalDate()
    return when {
        date == today -> when (language) {
            AppLanguage.EN -> "Today"
            else -> "今天"
        }
        date == today.minusDays(1) -> when (language) {
            AppLanguage.EN -> "Yesterday"
            else -> "昨天"
        }
        else -> when (language) {
            AppLanguage.EN -> String.format(
                Locale.US,
                "%04d-%02d",
                date.year,
                date.monthValue
            )
            else -> "${date.year}年${date.monthValue}月"
        }
    }
}

fun formatDateGroupLabel(
    context: Context,
    epochMs: Long,
    nowMs: Long = System.currentTimeMillis()
): String = formatDateGroupLabel(epochMs, nowMs, languageTagFor(context))

fun formatDateGroupLabel(
    epochMs: Long,
    nowMs: Long = System.currentTimeMillis()
): String {
    if (epochMs <= 0L) return "未知时间"
    val zone = ZoneId.systemDefault()
    val date = Instant.ofEpochMilli(epochMs).atZone(zone).toLocalDate()
    val today = Instant.ofEpochMilli(nowMs).atZone(zone).toLocalDate()
    return when {
        date == today -> "今天"
        date == today.minusDays(1) -> "昨天"
        else -> "${date.year}年${date.monthValue}月"
    }
}

fun formatDateGroupTitle(
    epochMs: Long,
    nowMs: Long = System.currentTimeMillis()
): String = formatDateGroupLabel(epochMs, nowMs)

fun dateGroupLabel(
    epochMs: Long,
    nowMs: Long = System.currentTimeMillis()
): String = formatDateGroupLabel(epochMs, nowMs)

fun groupMessagesByDate(
    messages: List<MessageEntity>,
    nowMs: Long = System.currentTimeMillis(),
    languageTag: String? = null
): List<Pair<String, List<MessageEntity>>> {
    val grouped = LinkedHashMap<String, MutableList<MessageEntity>>()
    for (message in messages) {
        val label = if (languageTag == null) {
            formatDateGroupLabel(message.createdAt, nowMs)
        } else {
            formatDateGroupLabel(message.createdAt, nowMs, languageTag)
        }
        grouped.getOrPut(label) { mutableListOf() }.add(message)
    }
    return grouped.map { it.key to it.value.toList() }
}

val SLASH_COMMAND_SUGGESTIONS = listOf(
    "/help",
    "/status",
    "/model",
    "/compact",
    "/skills",
    "/jobs",
    "/reminders",
    "/reset"
)
