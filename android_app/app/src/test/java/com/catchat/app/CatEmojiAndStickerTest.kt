package com.catchat.app

import com.catchat.app.data.repo.CollectStickerResult
import com.catchat.app.data.repo.StickerRepository
import com.catchat.app.ui.common.ALL_CAT_EMOJIS
import com.catchat.app.ui.common.CAT_EMOJI_BY_CODE
import com.catchat.app.ui.common.CatEmojiPack
import com.catchat.app.ui.common.CatEmojiSegment
import com.catchat.app.ui.common.catEmojisForPack
import com.catchat.app.ui.common.deleteLastCatEmojiOrChar
import com.catchat.app.ui.common.extractStandaloneCatEmojis
import com.catchat.app.ui.common.parseCatEmojiSegments
import java.io.File
import java.nio.file.Files
import javax.xml.parsers.DocumentBuilderFactory
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

class CatEmojiAndStickerTest {
    private fun source(path: String): String = sequenceOf(
        File(path),
        File("../$path"),
        File("../../$path")
    ).first { it.isFile }.readText()

    private fun strings(suffix: String): Map<String, String> {
        val file = sequenceOf(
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

    @Test
    fun registers47UniqueEmojisWithRealDrawableFiles() {
        assertEquals(47, ALL_CAT_EMOJIS.size)
        assertEquals(47, CAT_EMOJI_BY_CODE.size)
        assertEquals(47, ALL_CAT_EMOJIS.map { it.code }.toSet().size)
        assertEquals(20, catEmojisForPack(CatEmojiPack.CATGIRL).size)
        assertEquals(9, catEmojisForPack(CatEmojiPack.CREAM).size)
        assertEquals(9, catEmojisForPack(CatEmojiPack.ORANGE).size)
        assertEquals(9, catEmojisForPack(CatEmojiPack.INK).size)

        val drawableDir = sequenceOf(
            File("src/main/res/drawable-nodpi"),
            File("app/src/main/res/drawable-nodpi")
        ).first { it.isDirectory }
        val webpFiles = drawableDir.listFiles().orEmpty()
            .filter {
                it.isFile && it.name.startsWith("cat_emoji_") &&
                    it.name.endsWith(".webp")
            }
        assertEquals(47, webpFiles.size)
        val rFields = R.drawable::class.java.fields
            .filter { it.name.startsWith("cat_emoji_") }
            .associate { it.name to it.getInt(null) }
        assertEquals(47, rFields.size)
        for (item in ALL_CAT_EMOJIS) {
            val name = rFields.entries.firstOrNull { it.value == item.drawableRes }?.key
            assertNotNull("drawable not found for ${item.code}", name)
            assertTrue(File(drawableDir, "$name.webp").isFile)
            assertTrue(item.labelRes != 0)
        }
    }

    @Test
    fun catgirlCodesMatchRuntimePromptBuilderOrder() {
        val promptSource = source("agent_runtime/prompt_builder.py")
        val block = promptSource.substringAfter("CATGIRL_EMOJI_CODES")
            .substringBefore(")")
        val pythonCodes = Regex("\"(\\[[^\"\\]]+\\])\"").findAll(block)
            .map { it.groupValues[1] }
            .toList()
        val androidCodes = catEmojisForPack(CatEmojiPack.CATGIRL).map { it.code }
        assertEquals(20, androidCodes.size)
        assertEquals(20, pythonCodes.size)
        assertEquals(pythonCodes, androidCodes)
    }

    @Test
    fun parsesSegmentsStandaloneAndBackspaceDeletion() {
        val cat = "[猫娘笑哭]"
        val cream = "[白猫开心]"
        val unknown = "[不存在]"
        val segments = parseCatEmojiSegments("你好${cat}世界$unknown$cream!")
        assertEquals(5, segments.size)
        assertTrue(segments[0] is CatEmojiSegment.Text)
        assertTrue(segments[1] is CatEmojiSegment.Emoji)
        assertEquals(cat, (segments[1] as CatEmojiSegment.Emoji).item.code)
        assertEquals("世界$unknown", (segments[2] as CatEmojiSegment.Text).text)
        assertEquals(cream, (segments[3] as CatEmojiSegment.Emoji).item.code)

        assertEquals(1, extractStandaloneCatEmojis(cat)?.size)
        assertEquals(
            listOf(cat, cream),
            extractStandaloneCatEmojis(" $cat  $cream\n")?.map { it.code }
        )
        assertEquals(3, extractStandaloneCatEmojis("$cat$cream[橘猫开心]")?.size)
        assertNull(extractStandaloneCatEmojis("$cat$cream[橘猫开心][线猫开心]"))
        assertNull(extractStandaloneCatEmojis("你好$cat"))
        assertNull(extractStandaloneCatEmojis("[不存在]"))
        assertNull(extractStandaloneCatEmojis(""))

        assertEquals("你好", deleteLastCatEmojiOrChar("你好$cat"))
        assertEquals("", deleteLastCatEmojiOrChar(cat))
        assertEquals("你好", deleteLastCatEmojiOrChar("你好😀"))
        assertEquals("a", deleteLastCatEmojiOrChar("a猫"))
    }

    @Test
    fun stickerRepositoryAddsDedupsDeletesPersistsAndIsolatesAccounts() =
        runBlocking {
            val root = Files.createTempDirectory("cat-stickers").toFile()
            var scope = "https://server-a|user-1"
            val repo = StickerRepository(
                rootDir = root,
                scopeKeyProvider = { scope }
            )
            val sourceA = File(root, "source-a.png").apply {
                writeBytes(byteArrayOf(1, 2, 3, 4, 5))
            }
            val added = repo.collectFromLocalFile(
                sourceA,
                remoteUrl = "https://server-a/api/uploads/a",
                filename = "cat.png"
            )
            assertTrue(added is CollectStickerResult.Added)
            val sticker = (added as CollectStickerResult.Added).sticker
            assertEquals("cat.png", sticker.filename)
            assertEquals(64, sticker.contentHash.length)
            assertTrue(File(sticker.localPath).isFile)
            assertEquals(1, repo.favorites.value.size)
            val renamed = File(root, "renamed.png").apply {
                writeBytes(sourceA.readBytes())
            }
            val duplicate = repo.collectFromLocalFile(
                renamed,
                filename = "renamed.png"
            )
            assertEquals(CollectStickerResult.AlreadyExists, duplicate)
            assertEquals(1, repo.favorites.value.size)

            val sourceB = File(root, "source-b.png").apply {
                writeBytes(byteArrayOf(9, 8, 7))
            }
            assertTrue(
                repo.collectFromLocalFile(sourceB, filename = "b.png")
                    is CollectStickerResult.Added
            )
            assertEquals(2, repo.favorites.value.size)

            val reloaded = StickerRepository(
                rootDir = root,
                scopeKeyProvider = { scope }
            )
            assertEquals(2, reloaded.favorites.value.size)
            assertTrue(
                reloaded.favorites.value.any {
                    it.contentHash == sticker.contentHash
                }
            )

            scope = "https://server-a|user-2"
            reloaded.reloadForCurrentUser()
            assertTrue(reloaded.favorites.value.isEmpty())
            assertTrue(
                reloaded.collectFromLocalFile(sourceB, filename = "b2.png")
                    is CollectStickerResult.Added
            )
            assertEquals(1, reloaded.favorites.value.size)

            scope = "https://server-a|user-1"
            reloaded.reloadForCurrentUser()
            assertEquals(2, reloaded.favorites.value.size)
            val toRemove = reloaded.favorites.value.first()
            val localFile = File(toRemove.localPath)
            reloaded.removeFavorite(toRemove.id)
            assertEquals(1, reloaded.favorites.value.size)
            assertFalse(localFile.exists())
            val reloadedAgain = StickerRepository(
                rootDir = root,
                scopeKeyProvider = { scope }
            )
            assertEquals(1, reloadedAgain.favorites.value.size)
            scope = ""
            reloadedAgain.reloadForCurrentUser()
            assertTrue(reloadedAgain.favorites.value.isEmpty())
        }

    @Test
    fun roomDatabaseVersionRemainsFour() {
        val dbSource = source(
            "android_app/app/src/main/java/com/catchat/app/data/local/CatChatDatabase.kt"
        )
        assertTrue(dbSource.contains("version = 4"))
        assertFalse(dbSource.contains("version = 5"))
    }

    @Test
    fun newCatEmojiStringsAlignAcrossThreeLocales() {
        val zh = strings("")
        val tw = strings("-zh-rTW")
        val en = strings("-en")
        assertEquals(zh.keys, tw.keys)
        assertEquals(zh.keys, en.keys)
        val labelKeys = R.string::class.java.fields
            .filter { it.name.startsWith("cat_emoji_label_") }
            .map { it.name }
        assertEquals(47, labelKeys.size)
        for (key in labelKeys) {
            assertTrue("missing $key in zh", zh.containsKey(key))
            assertTrue("missing $key in tw", tw.containsKey(key))
            assertTrue("missing $key in en", en.containsKey(key))
            assertTrue(zh.getValue(key).isNotBlank())
            assertTrue(tw.getValue(key).isNotBlank())
            assertTrue(en.getValue(key).isNotBlank())
        }
        val uiKeys = listOf(
            "cat_emoji_tab_catgirl",
            "cat_emoji_tab_favorites",
            "cat_emoji_tab_cream",
            "cat_emoji_tab_orange",
            "cat_emoji_tab_ink",
            "cat_emoji_open_panel",
            "cat_emoji_close_panel",
            "cat_emoji_backspace",
            "cat_emoji_add_favorite",
            "cat_emoji_favorite_added",
            "cat_emoji_favorite_exists",
            "cat_emoji_favorite_failed",
            "cat_emoji_favorite_removed",
            "cat_emoji_favorite_delete_title",
            "cat_emoji_favorite_delete_confirm",
            "cat_emoji_collect_action",
            "cat_emoji_favorite_send_failed",
            "cat_emoji_quick_pick",
            "cat_emoji_quick_pick_title"
        )
        for (key in uiKeys) {
            assertTrue("missing $key in zh", zh.containsKey(key))
            assertTrue("missing $key in tw", tw.containsKey(key))
            assertTrue("missing $key in en", en.containsKey(key))
        }
    }
}
