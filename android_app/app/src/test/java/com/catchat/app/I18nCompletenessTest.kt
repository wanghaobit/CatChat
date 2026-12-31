package com.catchat.app

import com.catchat.app.data.remote.ApiException
import com.catchat.app.ui.common.AppLanguage
import com.catchat.app.ui.common.formatChatTime
import com.catchat.app.ui.common.formatRelativeTime
import com.catchat.app.ui.common.localizePreviewToken
import com.catchat.app.ui.common.localizedApiErrorMessage
import com.catchat.app.ui.common.resolveDefaultLanguage
import java.io.File
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

class I18nCompletenessTest {
    private fun resourceDir(suffix: String): File {
        val candidates = listOf(
            File("src/main/res/values$suffix/strings.xml"),
            File("app/src/main/res/values$suffix/strings.xml")
        )
        return candidates.firstOrNull { it.isFile }
            ?: error("strings.xml not found for values$suffix")
    }

    private fun parseStrings(suffix: String): Map<String, String> {
        val file = resourceDir(suffix)
        val factory = DocumentBuilderFactory.newInstance()
        val document = factory.newDocumentBuilder().parse(file)
        val nodes = document.getElementsByTagName("string")
        val result = linkedMapOf<String, String>()
        for (index in 0 until nodes.length) {
            val element = nodes.item(index) as Element
            result[element.getAttribute("name")] = element.textContent.orEmpty()
        }
        return result
    }

    private fun placeholders(value: String): List<String> =
        Regex("%(?:\\d+\\$)?[sd]").findAll(value)
            .map { it.value }
            .sorted()
            .toList()

    @Test
    fun threeLocaleStringResourcesAreKeyAndPlaceholderAligned() {
        val zh = parseStrings("")
        val tw = parseStrings("-zh-rTW")
        val en = parseStrings("-en")
        assertTrue(zh.isNotEmpty())
        assertEquals(zh.keys, tw.keys)
        assertEquals(zh.keys, en.keys)
        for ((key, value) in zh) {
            assertTrue("zh empty: $key", value.isNotBlank())
            assertFalse("tw missing: $key", tw[key].isNullOrBlank())
            assertFalse("en missing: $key", en[key].isNullOrBlank())
            assertEquals(
                "zh placeholders mismatch: $key",
                placeholders(value),
                placeholders(tw.getValue(key))
            )
            assertEquals(
                "en placeholders mismatch: $key",
                placeholders(value),
                placeholders(en.getValue(key))
            )
        }
        assertEquals("提及好友", zh["mention_label"])
        assertEquals("提及好友", tw["mention_label"])
        assertEquals("Mention", en["mention_label"])
        assertFalse(zh.getValue("mention_label").contains("@"))
        assertFalse(zh.getValue("mention_label").contains("Bot"))
    }

    @Test
    fun previewTokensLocalizeForAllThreeLanguagesWithoutTouchingNormalText() {
        val expected = mapOf(
            "[图片]" to Triple("[图片]", "[圖片]", "[Image]"),
            "[语音]" to Triple("[语音]", "[語音]", "[Voice]"),
            "[文件]" to Triple("[文件]", "[檔案]", "[File]"),
            "[卡片]" to Triple("[卡片]", "[卡片]", "[Card]"),
            "[消息已撤回]" to Triple(
                "[消息已撤回]",
                "[訊息已收回]",
                "[Message recalled]"
            ),
            "[草稿]" to Triple("[草稿]", "[草稿]", "[Draft]")
        )
        for ((token, labels) in expected) {
            assertEquals(labels.first, localizePreviewToken(token, "zh-CN"))
            assertEquals(labels.second, localizePreviewToken(token, "zh-TW"))
            assertEquals(labels.third, localizePreviewToken(token, "en"))
        }
        assertEquals("你好，世界", localizePreviewToken("你好，世界", "en"))
        assertEquals(
            "我们发了一张[图片]哦",
            localizePreviewToken("我们发了一张[图片]哦", "en")
        )
        assertEquals(
            "[Image]",
            localizePreviewToken("[图片]", "en-US")
        )
        assertEquals(
            "[Draft] 还没写完",
            localizePreviewToken("[草稿] 还没写完", "en")
        )
        assertEquals(
            "[草稿] 还没写完",
            localizePreviewToken("[草稿] 还没写完", "zh-TW")
        )
    }

    @Test
    fun appLanguageLabelsAndDefaultResolution() {
        assertEquals(
            listOf("zh-CN", "zh-TW", "en"),
            AppLanguage.values().map { it.tag }
        )
        assertEquals(
            listOf("中文", "繁體中文", "English"),
            AppLanguage.values().map { it.nativeLabel }
        )
        assertEquals(
            AppLanguage.ZH_TW,
            resolveDefaultLanguage(Locale.forLanguageTag("zh-TW"))
        )
        assertEquals(
            AppLanguage.ZH_TW,
            resolveDefaultLanguage(Locale.forLanguageTag("zh-HK"))
        )
        assertEquals(
            AppLanguage.ZH_TW,
            resolveDefaultLanguage(Locale.forLanguageTag("zh-Hant"))
        )
        assertEquals(
            AppLanguage.EN,
            resolveDefaultLanguage(Locale.forLanguageTag("en-US"))
        )
        assertEquals(
            AppLanguage.ZH_CN,
            resolveDefaultLanguage(Locale.forLanguageTag("zh-CN"))
        )
        assertEquals(
            AppLanguage.ZH_CN,
            resolveDefaultLanguage(Locale.forLanguageTag("fr-FR"))
        )
    }

    @Test
    fun localizedApiErrorCodesAndNetworkErrors() {
        val codes = listOf(
            "INVALID_CREDENTIALS",
            "UNAUTHORIZED",
            "FORBIDDEN",
            "NOT_FOUND",
            "CONFLICT",
            "VALIDATION_ERROR",
            "RATE_LIMITED",
            "EMERGENCY_BREAKER",
            "RUNTIME_OFFLINE",
            "AMBIGUOUS_TARGET"
        )
        for (code in codes) {
            val zh = localizedApiErrorMessage(
                "zh-CN",
                ApiException(400, code, "server message")
            )
            val tw = localizedApiErrorMessage(
                "zh-TW",
                ApiException(400, code, "server message")
            )
            val en = localizedApiErrorMessage(
                "en",
                ApiException(400, code, "server message")
            )
            assertTrue(zh.isNotBlank())
            assertTrue(tw.isNotBlank())
            assertTrue(en.isNotBlank())
            assertNotNull(zh)
        }
        assertEquals(
            "用户名或密码错误",
            localizedApiErrorMessage(
                "zh-CN",
                ApiException(401, "INVALID_CREDENTIALS", "bad")
            )
        )
        assertEquals(
            "使用者名稱或密碼錯誤",
            localizedApiErrorMessage(
                "zh-TW",
                ApiException(401, "INVALID_CREDENTIALS", "bad")
            )
        )
        assertEquals(
            "Incorrect username or password",
            localizedApiErrorMessage(
                "en",
                ApiException(401, "INVALID_CREDENTIALS", "bad")
            )
        )
        val timeout = localizedApiErrorMessage(
            "en",
            java.net.SocketTimeoutException("timeout")
        )
        assertTrue(timeout.contains("timed out", ignoreCase = true))
        val network = localizedApiErrorMessage(
            "zh-TW",
            java.io.IOException("network failed")
        )
        assertTrue(network.contains("網路"))
    }

    @Test
    fun localizedTimeHelpersAndDefaultServerUrl() {
        val now = 1_780_000_060_000L
        assertEquals("刚刚", formatRelativeTime(now - 10_000L, now, "zh-CN"))
        assertEquals("剛剛", formatRelativeTime(now - 10_000L, now, "zh-TW"))
        assertEquals("Just now", formatRelativeTime(now - 10_000L, now, "en"))
        assertEquals("3 分钟前", formatRelativeTime(now - 180_000L, now, "zh-CN"))
        assertEquals("3 分鐘前", formatRelativeTime(now - 180_000L, now, "zh-TW"))
        assertEquals("3m ago", formatRelativeTime(now - 180_000L, now, "en"))
        val yesterday = now - 24 * 60 * 60 * 1000L
        val zhYesterday = formatRelativeTime(yesterday, now, "zh-CN")
        assertTrue(zhYesterday.startsWith("昨天 "))
        assertTrue(
            formatRelativeTime(yesterday, now, "en")
                .startsWith("Yesterday ")
        )
        assertTrue(
            formatChatTime(yesterday, now, "zh-CN")
                .startsWith("昨天 ")
        )
        assertTrue(
            formatChatTime(yesterday, now, "en")
                .startsWith("Yesterday ")
        )
        assertEquals("", BuildConfig.DEFAULT_SERVER_URL)
    }
}
