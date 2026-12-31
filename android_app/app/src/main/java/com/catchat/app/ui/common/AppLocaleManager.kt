package com.catchat.app.ui.common

import android.content.Context
import android.content.ContextWrapper
import android.content.res.AssetManager
import android.content.res.Configuration
import android.content.res.Resources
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

fun localizedConfiguration(
    baseConfiguration: Configuration,
    languageTag: String
): Configuration {
    val language = AppLanguage.fromTag(languageTag)
    val locale = Locale.forLanguageTag(language.tag)
    return Configuration(baseConfiguration).apply {
        setLocale(locale)
        setLayoutDirection(locale)
    }
}

fun localeOverrideConfiguration(languageTag: String): Configuration {
    val language = AppLanguage.fromTag(languageTag)
    val locale = Locale.forLanguageTag(language.tag)
    return Configuration().apply {
        setLocale(locale)
        setLayoutDirection(locale)
    }
}

/**
 * Wraps an Activity [Context] so that [getResources] and [getAssets] resolve
 * strings in the chosen locale while keeping [getBaseContext] pointing to the
 * hosting Activity. This preserves [ContextWrapper] unwrapping for Compose
 * `BackHandler`, `rememberLauncherForActivityResult`, Navigation, and dialogs.
 */
class LocalizedActivityContext(
    activityContext: Context,
    private val localizedResourcesContext: Context
) : ContextWrapper(activityContext) {
    override fun getResources(): Resources = localizedResourcesContext.resources
    override fun getAssets(): AssetManager = localizedResourcesContext.assets
}

fun wrapContext(base: Context, languageTag: String): Context {
    val configuration = localizedConfiguration(
        base.resources.configuration,
        languageTag
    )
    return base.createConfigurationContext(configuration)
}

fun wrapActivityContext(
    activityContext: Context,
    baseConfiguration: Configuration,
    languageTag: String
): Pair<Configuration, Context> {
    val configuration = localizedConfiguration(baseConfiguration, languageTag)
    val localizedResourcesContext =
        activityContext.createConfigurationContext(configuration)
    return configuration to LocalizedActivityContext(
        activityContext = activityContext,
        localizedResourcesContext = localizedResourcesContext
    )
}

fun localizedContext(appContext: Context, languageTag: String): Context =
    wrapContext(appContext, languageTag)

fun languageTagFor(context: Context): String = runCatching {
    val locales = context.resources.configuration.locales
    val locale = if (locales.isEmpty) Locale.getDefault() else locales[0]
    resolveDefaultLanguage(locale).tag
}.getOrDefault(resolveDefaultLanguage().tag)
