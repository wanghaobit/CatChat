package com.catchat.app.ui.common

import android.content.Context
import android.content.res.Configuration
import java.util.Locale

enum class AppLanguage(val tag: String, val nativeLabel: String) {
    ZH_CN("zh-CN", "中文"),
    ZH_TW("zh-TW", "繁體中文"),
    EN("en", "English");

    companion object {
        fun fromTag(tag: String?): AppLanguage {
            val raw = tag?.trim()?.lowercase().orEmpty()
            return when {
                raw == "zh-tw" || raw == "zh-hk" || raw == "zh-mo" ||
                    raw == "zh_hant" || raw.startsWith("zh-hant") ->
                    ZH_TW
                raw == "en" || raw.startsWith("en-") || raw.startsWith("en_") -> EN
                else -> ZH_CN
            }
        }
    }
}

fun resolveDefaultLanguage(locale: Locale = Locale.getDefault()): AppLanguage {
    val language = locale.language.lowercase(Locale.ROOT)
    val country = locale.country.uppercase(Locale.ROOT)
    val script = locale.script.lowercase(Locale.ROOT)
    val languageTag = locale.toLanguageTag().lowercase(Locale.ROOT)
    if (
        script == "hant" ||
        languageTag.startsWith("zh-hant") ||
        (language == "zh" && country in setOf("TW", "HK", "MO"))
    ) {
        return AppLanguage.ZH_TW
    }
    if (language == "en") return AppLanguage.EN
    return AppLanguage.ZH_CN
}

fun wrapContext(base: Context, languageTag: String): Context {
    val language = AppLanguage.fromTag(languageTag)
    val locale = Locale.forLanguageTag(language.tag)
    val configuration = Configuration(base.resources.configuration)
    configuration.setLocale(locale)
    configuration.setLayoutDirection(locale)
    return base.createConfigurationContext(configuration)
}

fun localizedContext(appContext: Context, languageTag: String): Context =
    wrapContext(appContext, languageTag)

fun languageTagFor(context: Context): String = runCatching {
    val locales = context.resources.configuration.locales
    val locale = if (locales.isEmpty) Locale.getDefault() else locales[0]
    resolveDefaultLanguage(locale).tag
}.getOrDefault(resolveDefaultLanguage().tag)
