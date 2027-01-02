package com.catchat.app.ui.common

import com.catchat.app.R
import com.catchat.app.data.repo.CollectStickerResult

enum class CatEmojiPack {
    CATGIRL,
    CREAM,
    ORANGE,
    INK
}

data class CatEmojiItem(
    val code: String,
    val pack: CatEmojiPack,
    val drawableRes: Int,
    val labelRes: Int
)

val ALL_CAT_EMOJIS: List<CatEmojiItem> = listOf(
    CatEmojiItem(code = "[猫娘撒娇]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_01_cute, labelRes = R.string.cat_emoji_label_gm_01_cute),
    CatEmojiItem(code = "[猫娘开心]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_02_smile, labelRes = R.string.cat_emoji_label_gm_02_smile),
    CatEmojiItem(code = "[猫娘星星眼]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_03_star, labelRes = R.string.cat_emoji_label_gm_03_star),
    CatEmojiItem(code = "[猫娘心动]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_04_love, labelRes = R.string.cat_emoji_label_gm_04_love),
    CatEmojiItem(code = "[猫娘笑哭]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_05_laughcry, labelRes = R.string.cat_emoji_label_gm_05_laughcry),
    CatEmojiItem(code = "[猫娘得意]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_06_smug, labelRes = R.string.cat_emoji_label_gm_06_smug),
    CatEmojiItem(code = "[猫娘害羞]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_07_shy, labelRes = R.string.cat_emoji_label_gm_07_shy),
    CatEmojiItem(code = "[猫娘调皮]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_08_wink, labelRes = R.string.cat_emoji_label_gm_08_wink),
    CatEmojiItem(code = "[猫娘贴贴]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_09_snuggle, labelRes = R.string.cat_emoji_label_gm_09_snuggle),
    CatEmojiItem(code = "[猫娘点赞]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_10_thumbsup, labelRes = R.string.cat_emoji_label_gm_10_thumbsup),
    CatEmojiItem(code = "[猫娘委屈]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_11_teary, labelRes = R.string.cat_emoji_label_gm_11_teary),
    CatEmojiItem(code = "[猫娘大哭]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_12_cry, labelRes = R.string.cat_emoji_label_gm_12_cry),
    CatEmojiItem(code = "[猫娘生气]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_13_angry, labelRes = R.string.cat_emoji_label_gm_13_angry),
    CatEmojiItem(code = "[猫娘震惊]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_14_shock, labelRes = R.string.cat_emoji_label_gm_14_shock),
    CatEmojiItem(code = "[猫娘流汗]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_15_sweat, labelRes = R.string.cat_emoji_label_gm_15_sweat),
    CatEmojiItem(code = "[猫娘疑惑]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_16_confused, labelRes = R.string.cat_emoji_label_gm_16_confused),
    CatEmojiItem(code = "[猫娘晕了]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_17_dizzy, labelRes = R.string.cat_emoji_label_gm_17_dizzy),
    CatEmojiItem(code = "[猫娘困了]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_18_sleepy, labelRes = R.string.cat_emoji_label_gm_18_sleepy),
    CatEmojiItem(code = "[猫娘酷]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_19_cool, labelRes = R.string.cat_emoji_label_gm_19_cool),
    CatEmojiItem(code = "[猫娘馋了]", pack = CatEmojiPack.CATGIRL, drawableRes = R.drawable.cat_emoji_gm_20_drool, labelRes = R.string.cat_emoji_label_gm_20_drool),
    CatEmojiItem(code = "[白猫开心]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_01_happy, labelRes = R.string.cat_emoji_label_cr_01_happy),
    CatEmojiItem(code = "[白猫得意]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_02_smug, labelRes = R.string.cat_emoji_label_cr_02_smug),
    CatEmojiItem(code = "[白猫心动]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_03_love, labelRes = R.string.cat_emoji_label_cr_03_love),
    CatEmojiItem(code = "[白猫惊喜]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_04_star, labelRes = R.string.cat_emoji_label_cr_04_star),
    CatEmojiItem(code = "[白猫无语]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_05_blank, labelRes = R.string.cat_emoji_label_cr_05_blank),
    CatEmojiItem(code = "[白猫委屈]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_06_cry, labelRes = R.string.cat_emoji_label_cr_06_cry),
    CatEmojiItem(code = "[白猫困了]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_07_sleep, labelRes = R.string.cat_emoji_label_cr_07_sleep),
    CatEmojiItem(code = "[白猫疑惑]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_08_confused, labelRes = R.string.cat_emoji_label_cr_08_confused),
    CatEmojiItem(code = "[白猫点赞]", pack = CatEmojiPack.CREAM, drawableRes = R.drawable.cat_emoji_cr_09_thumbsup, labelRes = R.string.cat_emoji_label_cr_09_thumbsup),
    CatEmojiItem(code = "[橘猫开心]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_01_happy, labelRes = R.string.cat_emoji_label_or_01_happy),
    CatEmojiItem(code = "[橘猫得意]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_02_smug, labelRes = R.string.cat_emoji_label_or_02_smug),
    CatEmojiItem(code = "[橘猫抱心]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_03_heart, labelRes = R.string.cat_emoji_label_or_03_heart),
    CatEmojiItem(code = "[橘猫惊讶]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_04_shock, labelRes = R.string.cat_emoji_label_or_04_shock),
    CatEmojiItem(code = "[橘猫流汗]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_05_sweat, labelRes = R.string.cat_emoji_label_or_05_sweat),
    CatEmojiItem(code = "[橘猫委屈]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_06_cry, labelRes = R.string.cat_emoji_label_or_06_cry),
    CatEmojiItem(code = "[橘猫睡觉]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_07_sleep, labelRes = R.string.cat_emoji_label_or_07_sleep),
    CatEmojiItem(code = "[橘猫疑惑]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_08_confused, labelRes = R.string.cat_emoji_label_or_08_confused),
    CatEmojiItem(code = "[橘猫点赞]", pack = CatEmojiPack.ORANGE, drawableRes = R.drawable.cat_emoji_or_09_thumbsup, labelRes = R.string.cat_emoji_label_or_09_thumbsup),
    CatEmojiItem(code = "[线猫开心]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_01_happy, labelRes = R.string.cat_emoji_label_ink_01_happy),
    CatEmojiItem(code = "[线猫得意]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_02_smug, labelRes = R.string.cat_emoji_label_ink_02_smug),
    CatEmojiItem(code = "[线猫心动]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_03_love, labelRes = R.string.cat_emoji_label_ink_03_love),
    CatEmojiItem(code = "[线猫惊讶]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_04_shock, labelRes = R.string.cat_emoji_label_ink_04_shock),
    CatEmojiItem(code = "[线猫无语]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_05_blank, labelRes = R.string.cat_emoji_label_ink_05_blank),
    CatEmojiItem(code = "[线猫委屈]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_06_cry, labelRes = R.string.cat_emoji_label_ink_06_cry),
    CatEmojiItem(code = "[线猫闭眼]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_07_sleep, labelRes = R.string.cat_emoji_label_ink_07_sleep),
    CatEmojiItem(code = "[线猫疑惑]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_08_confused, labelRes = R.string.cat_emoji_label_ink_08_confused),
    CatEmojiItem(code = "[线猫招手]", pack = CatEmojiPack.INK, drawableRes = R.drawable.cat_emoji_ink_09_wave, labelRes = R.string.cat_emoji_label_ink_09_wave),
)

val CAT_EMOJI_BY_CODE: Map<String, CatEmojiItem> =
    ALL_CAT_EMOJIS.associateBy { it.code }

fun catEmojisForPack(pack: CatEmojiPack): List<CatEmojiItem> =
    ALL_CAT_EMOJIS.filter { it.pack == pack }

sealed interface CatEmojiSegment {
    data class Text(val text: String) : CatEmojiSegment
    data class Emoji(val item: CatEmojiItem) : CatEmojiSegment
}

fun parseCatEmojiSegments(text: String): List<CatEmojiSegment> {
    if (text.isEmpty()) return emptyList()
    val result = mutableListOf<CatEmojiSegment>()
    val buffer = StringBuilder()
    var index = 0
    while (index < text.length) {
        if (text[index] == '[') {
            val close = text.indexOf(']', index + 1)
            if (close > index) {
                val candidate = text.substring(index, close + 1)
                val item = CAT_EMOJI_BY_CODE[candidate]
                if (item != null) {
                    if (buffer.isNotEmpty()) {
                        result.add(CatEmojiSegment.Text(buffer.toString()))
                        buffer.clear()
                    }
                    result.add(CatEmojiSegment.Emoji(item))
                    index = close + 1
                    continue
                }
            }
        }
        buffer.append(text[index])
        index += 1
    }
    if (buffer.isNotEmpty()) {
        result.add(CatEmojiSegment.Text(buffer.toString()))
    }
    return result
}

fun extractStandaloneCatEmojis(text: String): List<CatEmojiItem>? {
    val compact = text.filterNot { it.isWhitespace() }
    if (compact.isEmpty()) return null
    val items = mutableListOf<CatEmojiItem>()
    var index = 0
    while (index < compact.length) {
        if (compact[index] != '[') return null
        val close = compact.indexOf(']', index + 1)
        if (close < 0) return null
        val item = CAT_EMOJI_BY_CODE[compact.substring(index, close + 1)]
            ?: return null
        items.add(item)
        if (items.size > 3) return null
        index = close + 1
    }
    return if (items.size in 1..3) items else null
}

private val CAT_EMOJI_CODES_LONGEST_FIRST: List<String> =
    CAT_EMOJI_BY_CODE.keys.sortedByDescending { it.length }

fun deleteLastCatEmojiOrChar(text: String): String {
    if (text.isEmpty()) return text
    for (code in CAT_EMOJI_CODES_LONGEST_FIRST) {
        if (text.endsWith(code)) {
            return text.dropLast(code.length)
        }
    }
    val codePoint = text.codePointBefore(text.length)
    return text.dropLast(Character.charCount(codePoint))
}

fun stickerCollectMessageRes(result: CollectStickerResult): Int = when (result) {
    is CollectStickerResult.Added -> R.string.cat_emoji_favorite_added
    CollectStickerResult.AlreadyExists -> R.string.cat_emoji_favorite_exists
    is CollectStickerResult.Failed -> R.string.cat_emoji_favorite_failed
}
