package com.clawchat.v2

import com.clawchat.v2.data.local.BotEntity
import com.clawchat.v2.data.local.ConversationEntity
import com.clawchat.v2.data.local.UserEntity
import com.clawchat.v2.data.remote.ConversationMember
import com.clawchat.v2.data.remote.MemberProfile
import com.clawchat.v2.ui.common.ContentSegment
import com.clawchat.v2.ui.common.FeedFilter
import com.clawchat.v2.ui.common.appendHashtag
import com.clawchat.v2.ui.common.applyMentionSelection
import com.clawchat.v2.ui.common.buildFriendItems
import com.clawchat.v2.ui.common.conversationTitle
import com.clawchat.v2.ui.common.extractHashtags
import com.clawchat.v2.ui.common.formatByteSize
import com.clawchat.v2.ui.common.formatChatTime
import com.clawchat.v2.ui.common.formatRelativeTime
import com.clawchat.v2.ui.common.formatUnreadCount
import com.clawchat.v2.ui.common.otherDirectMember
import com.clawchat.v2.ui.common.parseFeedFilter
import com.clawchat.v2.ui.common.resolveMentionedBotIds
import com.clawchat.v2.ui.common.shouldOpenMentionPicker
import com.clawchat.v2.ui.common.shouldShowTimeDivider
import com.clawchat.v2.ui.common.splitContentWithHashtags
import java.time.ZoneId
import java.time.ZonedDateTime
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UiHelpersTest {
    private fun epoch(
        year: Int,
        month: Int,
        day: Int,
        hour: Int,
        minute: Int
    ): Long = ZonedDateTime.of(year, month, day, hour, minute, 0, 0, ZoneId.systemDefault())
        .toInstant()
        .toEpochMilli()

    @Test
    fun formatsRelativeAndChatTimes() {
        val now = epoch(2025, 6, 15, 12, 0)
        assertEquals("09:05", formatRelativeTime(epoch(2025, 6, 15, 9, 5), now))
        assertEquals("昨天 23:10", formatRelativeTime(epoch(2025, 6, 14, 23, 10), now))
        assertEquals("03-02 08:07", formatRelativeTime(epoch(2025, 3, 2, 8, 7), now))
        assertEquals("2024-12-31", formatRelativeTime(epoch(2024, 12, 31, 22, 0), now))
        assertEquals("01-05 00:00", formatRelativeTime(epoch(2025, 1, 5, 0, 0), now))

        assertEquals("09:05", formatChatTime(epoch(2025, 6, 15, 9, 5), now))
        assertEquals("昨天 23:10", formatChatTime(epoch(2025, 6, 14, 23, 10), now))
        assertEquals("03-02 08:07", formatChatTime(epoch(2025, 3, 2, 8, 7), now))
        assertEquals("2024-12-31 22:00", formatChatTime(epoch(2024, 12, 31, 22, 0), now))
        assertEquals("", formatRelativeTime(0L, now))
        assertEquals("", formatChatTime(-1L, now))
        assertEquals("", formatRelativeTime(0L))
        assertEquals("", formatChatTime(0L))
    }

    @Test
    fun parsesHashtagsAndContentSegments() {
        val text = "今晚吃火锅 #美食 #日常 #美食"
        assertEquals(listOf("美食", "日常"), extractHashtags(text))
        val segments = splitContentWithHashtags(text)
        assertEquals(text, segments.joinToString("") { it.text })
        assertEquals(
            listOf("美食", "日常", "美食"),
            segments.filter { it.isTag }.map { it.tag }
        )
        assertTrue(segments.first().text.contains("今晚吃火锅"))
        assertEquals(emptyList<ContentSegment>(), splitContentWithHashtags(""))
        assertTrue(extractHashtags("没有话题 # 空 #").isEmpty())
        assertEquals(
            listOf("Tech_Fun", "中文"),
            extractHashtags("hello #Tech_Fun! #中文，结束")
        )
    }

    @Test
    fun parsesFeedFiltersFromKeywordsAndTopics() {
        assertEquals(FeedFilter(query = "", tag = "音乐"), parseFeedFilter("#音乐"))
        assertEquals(FeedFilter(query = "咖啡", tag = "音乐"), parseFeedFilter("咖啡 #音乐"))
        assertEquals(FeedFilter(query = "咖啡", tag = "音乐"), parseFeedFilter("#音乐 咖啡"))
        assertEquals(FeedFilter(query = "hello world", tag = ""), parseFeedFilter("  hello   world "))
        assertEquals(FeedFilter(query = "", tag = ""), parseFeedFilter("   "))
        assertEquals(FeedFilter(query = "", tag = "周末计划"), parseFeedFilter("  #周末计划  "))
    }

    @Test
    fun appendsHashtagsWithoutDuplicatesAndHandlesMentions() {
        assertEquals("#音乐 ", appendHashtag("", "#音乐"))
        assertEquals("今天 #音乐 ", appendHashtag("今天", "音乐"))
        assertEquals("今天 #音乐", appendHashtag("今天 #音乐", "音乐"))
        assertEquals("今天 #音乐 ", appendHashtag("今天", "#音乐"))
        assertEquals("#日常 ", appendHashtag("  ", "日常"))

        assertTrue(shouldOpenMentionPicker("hi", "hi@"))
        assertFalse(shouldOpenMentionPicker("hi@", "hi@x"))
        assertFalse(shouldOpenMentionPicker("hi", "hi"))
        assertFalse(shouldOpenMentionPicker("hi", "hi@小"))

        assertEquals("hello @小禾 ", applyMentionSelection("hello @", "小禾"))
        assertEquals("hello @小禾 ", applyMentionSelection("hello @小", "小禾"))
        assertEquals("hi @小禾 ", applyMentionSelection("hi", "小禾"))
        assertEquals("@小禾 ", applyMentionSelection("", "小禾"))
        assertEquals("hello @小禾 ", applyMentionSelection("hello ", "小禾"))
    }

    @Test
    fun showsTimeDividerForFirstMessageOrGapOverFiveMinutes() {
        assertTrue(shouldShowTimeDivider(previousCreatedAt = null, currentCreatedAt = 1_000L))
        assertFalse(shouldShowTimeDivider(1_000L, 1_000L))
        assertFalse(shouldShowTimeDivider(1_000L, 1_000L + 60_000L))
        assertFalse(shouldShowTimeDivider(1_000L, 1_000L + 300_000L))
        assertTrue(shouldShowTimeDivider(1_000L, 1_000L + 300_001L))
        assertTrue(shouldShowTimeDivider(1_000L, 1_000L + 1_000L, gapMillis = 500L))
        assertFalse(shouldShowTimeDivider(2_000L, 1_000L))
    }

    @Test
    fun resolvesMentionedBotIdsFromTextAndPickedIds() {
        val members = listOf(
            botMember("bot-xiaohe", "小禾"),
            botMember("bot-azhou", "阿周")
        )
        assertEquals(
            listOf("bot-xiaohe"),
            resolveMentionedBotIds("@小禾 帮我看看", members, emptySet())
        )
        assertEquals(
            listOf("bot-xiaohe"),
            resolveMentionedBotIds("@小禾，晚上好", members, emptySet())
        )
        assertEquals(
            emptyList<String>(),
            resolveMentionedBotIds("@小禾苗 你好", members, emptySet())
        )
        // Picked bot whose @mention was deleted must not become a ghost mention.
        assertEquals(
            emptyList<String>(),
            resolveMentionedBotIds("你好", members, setOf("bot-xiaohe"))
        )
        assertEquals(
            listOf("bot-xiaohe"),
            resolveMentionedBotIds("你好 @小禾", members, setOf("bot-xiaohe"))
        )
        assertEquals(
            listOf("bot-xiaohe", "bot-azhou"),
            resolveMentionedBotIds(
                "@小禾 @阿周 @小禾 你们好",
                members,
                setOf("bot-xiaohe")
            )
        )
        assertTrue(resolveMentionedBotIds("你好", members, emptySet()).isEmpty())
        assertTrue(
            resolveMentionedBotIds("@小禾", emptyList(), setOf("bot-xiaohe")).isEmpty()
        )
    }

    @Test
    fun deduplicatesSameNameBotsWithPickedDisambiguation() {
        val members = listOf(
            botMember("bot-1", "小禾"),
            botMember("bot-2", "小禾"),
            botMember("bot-3", "阿周")
        )
        assertEquals(
            listOf("bot-1", "bot-2"),
            resolveMentionedBotIds("@小禾 你好", members, emptySet())
        )
        assertEquals(
            listOf("bot-2"),
            resolveMentionedBotIds("@小禾 你好", members, setOf("bot-2"))
        )
        assertEquals(
            listOf("bot-1", "bot-3"),
            resolveMentionedBotIds(
                "@小禾 @阿周 @小禾",
                members,
                setOf("bot-1")
            )
        )
    }

    private fun botMember(id: String, name: String): ConversationMember =
        ConversationMember(
            type = "bot",
            role = "member",
            profile = MemberProfile(
                id = id,
                type = "bot",
                displayName = name
            )
        )

    @Test
    fun formatsByteSizesAndUnreadCounts() {
        assertEquals("0 B", formatByteSize(0))
        assertEquals("0 B", formatByteSize(-1))
        assertEquals("512 B", formatByteSize(512))
        assertEquals("1.0 KB", formatByteSize(1024))
        assertEquals("1.5 KB", formatByteSize(1536))
        assertEquals("1.0 MB", formatByteSize(1024L * 1024L))
        assertEquals("1.0 GB", formatByteSize(1024L * 1024L * 1024L))
        assertEquals("0", formatUnreadCount(0))
        assertEquals("99", formatUnreadCount(99))
        assertEquals("99+", formatUnreadCount(100))
        assertEquals("0", formatUnreadCount(-3))
    }

    @Test
    fun resolvesDirectConversationTitlesAndFriendItems() {
        val directJson = """
            [
              {"type":"user","role":"member","profile":{"id":"u1","type":"user","displayName":"王同学"}},
              {"type":"bot","role":"member","profile":{"id":"b1","type":"bot","displayName":"小禾"}}
            ]
        """.trimIndent()
        val direct = ConversationEntity(
            id = "c1",
            type = "direct",
            membersJson = directJson
        )
        assertEquals("小禾", conversationTitle(direct, "u1"))
        assertEquals("小禾", otherDirectMember(direct, "u1")?.profile?.displayName)

        val group = ConversationEntity(id = "c2", type = "group", title = "深夜茶馆")
        assertEquals("深夜茶馆", conversationTitle(group, "u1"))
        assertEquals("群聊", conversationTitle(group.copy(title = null), "u1"))
        assertEquals("私聊", conversationTitle(direct.copy(membersJson = "[]"), "u1"))

        val friends = buildFriendItems(
            bots = listOf(BotEntity(id = "b1", displayName = "小禾", online = true)),
            users = listOf(
                UserEntity(id = "u1", displayName = "王同学"),
                UserEntity(id = "u2", displayName = "阿明", online = true)
            ),
            currentUserId = "u1"
        )
        assertEquals(2, friends.size)
        assertTrue(friends.any { it.id == "b1" && it.type == "bot" && it.online })
        assertTrue(friends.any { it.id == "u2" && it.type == "user" && it.online })
        assertFalse(friends.any { it.id == "u1" })
    }
}
