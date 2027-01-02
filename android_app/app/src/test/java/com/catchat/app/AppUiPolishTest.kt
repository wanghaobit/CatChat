package com.catchat.app

import com.catchat.app.ui.common.computeImageThumbnailDp
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

class AppUiPolishTest {
    private fun source(path: String): String = listOf(
        File("src/main/java/com/catchat/app/$path"),
        File("app/src/main/java/com/catchat/app/$path")
    ).first { it.isFile }.readText()

    private fun strings(suffix: String): Map<String, String> {
        val file = listOf(
            File("src/main/res/values$suffix/strings.xml"),
            File("app/src/main/res/values$suffix/strings.xml")
        ).first { it.isFile }
        val document = DocumentBuilderFactory.newInstance()
            .newDocumentBuilder()
            .parse(file)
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
    fun imageThumbnailsPreserveAspectRatioWithoutCropping() {
        assertEquals(180f to 180f, computeImageThumbnailDp(null, null))
        assertEquals(180f to 180f, computeImageThumbnailDp(0, 100))
        assertEquals(180f to 180f, computeImageThumbnailDp(100, -1))

        val square = computeImageThumbnailDp(400, 400)
        assertEquals(180f, square.first, 0.01f)
        assertEquals(180f, square.second, 0.01f)

        val landscape = computeImageThumbnailDp(800, 450)
        assertTrue(landscape.first > landscape.second)
        assertTrue(landscape.first <= 220f)
        assertTrue(landscape.second <= 260f)
        assertEquals(800f / 450f, landscape.first / landscape.second, 0.01f)

        val portrait = computeImageThumbnailDp(450, 800)
        assertTrue(portrait.second > portrait.first)
        assertTrue(portrait.first <= 220f)
        assertTrue(portrait.second <= 260f)
        assertEquals(450f / 800f, portrait.first / portrait.second, 0.01f)

        val extremeLandscape = computeImageThumbnailDp(4000, 500)
        assertTrue(extremeLandscape.first <= 220f)
        assertTrue(extremeLandscape.second <= 260f)
        assertEquals(8f, extremeLandscape.first / extremeLandscape.second, 0.01f)

        val extremePortrait = computeImageThumbnailDp(500, 4000)
        assertTrue(extremePortrait.first <= 220f)
        assertTrue(extremePortrait.second <= 260f)
        assertEquals(0.125f, extremePortrait.first / extremePortrait.second, 0.01f)

        val chatRoom = source("ui/room/ChatRoomScreen.kt")
        assertTrue(chatRoom.contains("contentScale = ContentScale.Fit"))
        assertFalse(chatRoom.contains("contentScale = ContentScale.Crop"))
        assertTrue(chatRoom.contains("widthIn(min = 100.dp, max = 220.dp)"))
        assertTrue(chatRoom.contains("heightIn(min = 80.dp, max = 260.dp)"))

        val feed = source("ui/feed/FeedScreen.kt")
        assertTrue(feed.contains("contentScale = ContentScale.Fit"))
        assertTrue(feed.contains("onImageClick(images, 0)"))
        val search = source("ui/room/ChatSearchScreen.kt")
        assertTrue(search.contains("contentScale = ContentScale.Fit"))
    }

    @Test
    fun fullscreenViewerSupportsGalleryPagerDoubleTapAndCircularActions() {
        val components = source("ui/common/Components.kt")
        assertTrue(
            components.contains(
                "data class ViewerImageItem(\n    val imageUrlOrLocalPath: String,\n    val filename: String? = null\n)"
            )
        )
        assertTrue(components.contains("images: List<ViewerImageItem>"))
        assertTrue(components.contains("initialIndex: Int = 0"))
        assertTrue(components.contains("onLocate: ((Int) -> Unit)? = null"))
        assertTrue(components.contains("HorizontalPager("))
        assertTrue(components.contains("rememberPagerState("))
        assertTrue(components.contains("userScrollEnabled = scale <= 1.02f"))
        assertTrue(components.contains("detectTapGestures("))
        assertTrue(components.contains("onDoubleTap ="))
        assertTrue(components.contains("scale <= 1.05f"))
        assertTrue(components.contains("scale = 2.5f"))
        assertTrue(components.contains("Alignment.BottomEnd"))
        assertTrue(
            components.contains(
                ".navigationBarsPadding()\n                    .padding(end = 20.dp, bottom = 36.dp)"
            )
        )
        assertTrue(components.contains("WindowInsetsCompat.Type.statusBars()"))
        assertTrue(components.contains("WindowManager.LayoutParams.MATCH_PARENT"))
        assertTrue(components.contains("displayCutoutPadding()"))
        assertTrue(components.contains("CircleShape"))
        assertTrue(components.contains("Icons.Filled.Download"))
        assertTrue(components.contains("onLocate(pagerState.currentPage)"))
        assertTrue(components.contains("Alignment.TopCenter"))
        assertTrue(components.contains("statusBarsPadding()"))
        assertTrue(components.contains("\" / \""))
        assertFalse(components.contains("ui_pinch_zoom"))
        assertFalse(components.contains("component_zoom_hint"))
        assertFalse(components.contains("双指缩放"))

        val chatRoom = source("ui/room/ChatRoomScreen.kt")
        assertTrue(chatRoom.contains("images = viewerEntries.map { it.second }"))
        assertTrue(chatRoom.contains("initialIndex = initialIndex"))
        val feed = source("ui/feed/FeedScreen.kt")
        assertTrue(feed.contains("images = viewerImages.map"))
        assertTrue(feed.contains("initialIndex = safeIndex"))
        assertFalse(feed.contains("BadgedBox("))
        assertTrue(feed.contains(".align(Alignment.TopEnd)"))
        val detail = source("ui/feed/FeedDetailScreen.kt")
        assertTrue(detail.contains("images = viewerImages.map"))
        assertTrue(detail.contains("initialIndex = safeIndex"))
        val search = source("ui/room/ChatSearchScreen.kt")
        assertTrue(search.contains("images = viewerEntries.map { it.second }"))
        assertTrue(search.contains("onLocate = { index ->"))
        val profile = source("ui/profile/ProfileScreen.kt")
        assertTrue(profile.contains("imageUrlOrLocalPath ="))
    }

    @Test
    fun settingsDrawerKeepsBreathingRoomBeforeControlsAndWiderRowGap() {
        val drawer = source("ui/profile/UserSettingsDrawer.kt")
        assertTrue(drawer.contains("Spacer(Modifier.width(14.dp))"))
        assertTrue(
            Regex("Spacer\\(Modifier\\.width\\(14\\.dp\\)\\)")
                .findAll(drawer)
                .count() >= 4
        )
        assertTrue(drawer.contains("Spacer(Modifier.size(12.dp))"))
        val settingsBlock = drawer.substringAfter(
            "R.string.drawer_notifications_title"
        ).substringBefore("R.string.drawer_enter")
        assertTrue(
            Regex("Spacer\\(Modifier\\.width\\(14\\.dp\\)\\)")
                .findAll(settingsBlock)
                .count() >= 4
        )
        val notificationToKeepalive = drawer.substringAfter(
            "R.string.drawer_notifications_title"
        ).substringBefore("R.string.drawer_keepalive_title")
        assertTrue(
            notificationToKeepalive.contains("Spacer(Modifier.size(12.dp))")
        )
    }

    @Test
    fun adminGlobalSettingsOrderAndProviderPoolInteractions() {
        val admin = source("ui/admin/AdminConfigScreens.kt")
        val globalStart = admin.indexOf("fun AdminGlobalLlmScreen(")
        assertTrue(globalStart >= 0)
        val global = admin.substring(globalStart)
        val defaultIndex = global.indexOf("R.string.admin_global_default_llm")
        val poolIndex = global.indexOf("R.string.admin_provider_pool")
        assertTrue("global default LLM section must exist", defaultIndex >= 0)
        assertTrue("provider pool section must exist", poolIndex >= 0)
        assertTrue(
            "global default LLM must be placed before provider pool",
            defaultIndex < poolIndex
        )
        assertTrue(
            global.contains(
                "var showAddProviderForm by remember { mutableStateOf(false) }"
            )
        )
        assertTrue(global.contains("if (showAddProviderForm)"))
        assertTrue(global.contains("showAddProviderForm = true"))
        assertTrue(global.contains("showAddProviderForm = false"))
        assertTrue(global.contains("llmProvider = name"))
        assertTrue(global.contains("llmModel = draft.defaultModel"))
        assertTrue(global.contains("llmBaseUrl = \"\""))
        assertTrue(global.contains("llmApiKey = \"\""))
        assertTrue(global.contains("R.string.admin_global_provider_empty_hint"))
        assertTrue(global.contains("R.string.admin_provider_global_default_badge"))
        assertTrue(global.contains("R.string.admin_provider_bound_bots"))
        assertTrue(global.contains("ProviderPoolOption("))
        assertTrue(global.contains("R.string.admin_primary_model_pool_optional"))

        val bot = admin.substring(0, globalStart)
        assertTrue(bot.contains("fun AdminBotConfigScreen("))
        assertTrue(bot.contains("runtimeConfig?.providers.orEmpty()"))
        assertTrue(bot.contains("ProviderPoolOption("))
        assertTrue(bot.contains("R.string.admin_bot_provider_select_hint"))
        assertTrue(bot.contains("R.string.admin_bot_provider_empty_hint"))
        assertTrue(bot.contains("R.string.admin_primary_model_optional"))
        assertFalse(bot.contains("R.string.admin_api_key_label"))
        assertFalse(bot.contains("label = { Text(\"Base URL\") }"))
        assertFalse(bot.contains("value = baseUrl"))
        assertFalse(bot.contains("value = apiKey"))
        val overrideBlock = bot.substringAfter("val llmOverride = if (useCustomLlm)")
            .substringBefore("} else {\n                            null")
        assertTrue(overrideBlock.contains("provider = provider.trim()"))
        assertTrue(overrideBlock.contains("model = model.trim()"))
        assertTrue(overrideBlock.contains("triageModel = triageModel.trim()"))
        assertFalse(overrideBlock.contains("baseUrl ="))
        assertFalse(overrideBlock.contains("apiKey ="))
    }

    @Test
    fun threeLocaleStringsAlignForNewProviderUiKeys() {
        val zh = strings("")
        val tw = strings("-zh-rTW")
        val en = strings("-en")
        assertEquals(zh.keys, tw.keys)
        assertEquals(zh.keys, en.keys)
        val newKeys = listOf(
            "admin_global_provider_empty_hint",
            "admin_provider_pool_empty_hint",
            "admin_provider_pool_select_hint",
            "admin_provider_global_default_badge",
            "admin_provider_bound_bots",
            "admin_provider_unused",
            "admin_primary_model_pool_optional",
            "admin_primary_model_optional",
            "admin_bot_provider_select_hint",
            "admin_bot_provider_empty_hint",
            "admin_follow_global_llm",
            "admin_select_provider_required"
        )
        for (key in newKeys) {
            assertNotNull("missing zh key: $key", zh[key])
            assertNotNull("missing tw key: $key", tw[key])
            assertNotNull("missing en key: $key", en[key])
            assertTrue("empty zh: $key", zh.getValue(key).isNotBlank())
            assertTrue("empty tw: $key", tw.getValue(key).isNotBlank())
            assertTrue("empty en: $key", en.getValue(key).isNotBlank())
            assertEquals(
                "zh/tw placeholder mismatch: $key",
                placeholders(zh.getValue(key)),
                placeholders(tw.getValue(key))
            )
            assertEquals(
                "zh/en placeholder mismatch: $key",
                placeholders(zh.getValue(key)),
                placeholders(en.getValue(key))
            )
        }
    }
}
