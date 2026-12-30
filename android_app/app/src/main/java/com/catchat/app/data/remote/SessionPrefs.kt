package com.catchat.app.data.remote

import android.content.Context
import com.catchat.app.BuildConfig
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.encodeToString

/** Pure URL helpers so JVM unit tests can exercise them without Android. */
object ServerUrls {
    const val DEFAULT_SERVER_URL = "http://10.0.2.2:8787"
    private val HTTPS_TUNNEL_SUFFIXES = listOf(
        ".ngrok-free.dev",
        ".ngrok-free.app",
        ".ngrok.app",
        ".ngrok.dev",
        ".ngrok.io",
        ".trycloudflare.com",
        ".ts.net"
    )

    fun normalize(raw: String?): String {
        var value = raw?.trim().orEmpty()
        if (value.isEmpty()) return DEFAULT_SERVER_URL
        val lower = value.lowercase()
        if (!lower.startsWith("http://") && !lower.startsWith("https://")) {
            val hostPart = lower.substringBefore('/')
            val useHttps = HTTPS_TUNNEL_SUFFIXES.any { hostPart.endsWith(it) }
            value = (if (useHttps) "https://" else "http://") + value
        }
        val schemeEnd = value.indexOf("://")
        if (schemeEnd > 0) {
            value = value.substring(0, schemeEnd).lowercase() + value.substring(schemeEnd)
        }
        return value.trimEnd('/')
    }

    fun webSocketUrl(raw: String?): String {
        val normalized = normalize(raw)
        val wsBase = if (normalized.startsWith("https://")) {
            "wss://" + normalized.removePrefix("https://")
        } else {
            "ws://" + normalized.removePrefix("http://")
        }
        return "$wsBase/ws/client"
    }

    fun resolve(rawServerUrl: String?, pathOrUrl: String): String {
        val target = pathOrUrl.trim()
        if (target.startsWith("http://") || target.startsWith("https://")) return target
        val base = normalize(rawServerUrl)
        return if (target.startsWith("/")) base + target else "$base/$target"
    }
}

/**
 * Minimal session persistence contract used by [com.catchat.app.data.repo.AuthRepository].
 * Kept as an interface so JVM unit tests can provide an in-memory fake.
 */
interface SessionStore {
    var serverUrl: String
    var accessToken: String?
    var currentUserJson: String?
    fun currentUser(): UserProfile?
    fun saveUser(user: UserProfile)
    fun saveLogin(serverUrl: String, accessToken: String, user: UserProfile)
    fun clearToken()
    fun isLoggedIn(): Boolean
    var notificationsEnabled: Boolean
        get() = true
        set(_) {}
}

class SessionPrefs(context: Context) : SessionStore {
    private val appContext = context.applicationContext
    private val prefs = appContext.getSharedPreferences(
        PREFS_NAME,
        Context.MODE_PRIVATE
    )

    init {
        migrateLegacySessionIfNeeded()
    }

    private val _currentUserFlow = MutableStateFlow(currentUser())
    val currentUserFlow: StateFlow<UserProfile?> =
        _currentUserFlow.asStateFlow()

    private fun migrateLegacySessionIfNeeded() {
        val legacy = appContext.getSharedPreferences(
            LEGACY_PREFS_NAME,
            Context.MODE_PRIVATE
        )
        val legacyToken = legacy.getString(KEY_ACCESS_TOKEN, null)
        if (!shouldMigrateLegacySession(accessToken, legacyToken)) return
        val token = legacyToken ?: return
        val editor = prefs.edit().putString(KEY_ACCESS_TOKEN, token)
        legacy.getString(KEY_SERVER_URL, null)?.let {
            editor.putString(KEY_SERVER_URL, it)
        }
        legacy.getString(KEY_CURRENT_USER, null)?.let {
            editor.putString(KEY_CURRENT_USER, it)
        }
        editor.putBoolean(
            KEY_NOTIFICATIONS_ENABLED,
            legacy.getBoolean(KEY_NOTIFICATIONS_ENABLED, true)
        )
        editor.putBoolean(
            KEY_KEEPALIVE_ENABLED,
            legacy.getBoolean(KEY_KEEPALIVE_ENABLED, false)
        )
        editor.apply()
    }

    override var serverUrl: String
        get() = ServerUrls.normalize(
            prefs.getString(KEY_SERVER_URL, BuildConfig.DEFAULT_SERVER_URL)
        )
        set(value) {
            prefs.edit().putString(KEY_SERVER_URL, ServerUrls.normalize(value)).apply()
        }

    override var accessToken: String?
        get() = prefs.getString(KEY_ACCESS_TOKEN, null)
        set(value) {
            if (value == null) {
                prefs.edit().remove(KEY_ACCESS_TOKEN).apply()
            } else {
                prefs.edit().putString(KEY_ACCESS_TOKEN, value).apply()
            }
        }

    override var currentUserJson: String?
        get() = prefs.getString(KEY_CURRENT_USER, null)
        set(value) {
            if (value == null) {
                prefs.edit().remove(KEY_CURRENT_USER).apply()
            } else {
                prefs.edit().putString(KEY_CURRENT_USER, value).apply()
            }
        }

    override fun currentUser(): UserProfile? {
        val raw = currentUserJson ?: return null
        return runCatching { AppJson.decodeFromString<UserProfile>(raw) }.getOrNull()
    }

    override fun saveUser(user: UserProfile) {
        currentUserJson = AppJson.encodeToString(user)
        _currentUserFlow.value = user
    }

    override fun saveLogin(serverUrl: String, accessToken: String, user: UserProfile) {
        this.serverUrl = serverUrl
        this.accessToken = accessToken
        saveUser(user)
    }

    override fun clearToken() {
        prefs.edit()
            .remove(KEY_ACCESS_TOKEN)
            .remove(KEY_CURRENT_USER)
            .apply()
        currentUserJson = null
        _currentUserFlow.value = null
    }

    override fun isLoggedIn(): Boolean = !accessToken.isNullOrBlank()

    override var notificationsEnabled: Boolean
        get() = prefs.getBoolean(KEY_NOTIFICATIONS_ENABLED, true)
        set(value) {
            prefs.edit().putBoolean(KEY_NOTIFICATIONS_ENABLED, value).apply()
        }

    var keepaliveEnabled: Boolean
        get() = prefs.getBoolean(KEY_KEEPALIVE_ENABLED, false)
        set(value) {
            prefs.edit().putBoolean(KEY_KEEPALIVE_ENABLED, value).apply()
        }

    fun webSocketUrl(): String = ServerUrls.webSocketUrl(serverUrl)

    fun resolveUrl(pathOrUrl: String): String =
        ServerUrls.resolve(serverUrl, pathOrUrl)

    companion object {
        const val PREFS_NAME = "catchat_session"
        const val LEGACY_PREFS_NAME = "clawchat_session"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_ACCESS_TOKEN = "access_token"
        private const val KEY_CURRENT_USER = "current_user_json"
        private const val KEY_NOTIFICATIONS_ENABLED = "notifications_enabled"
        private const val KEY_KEEPALIVE_ENABLED = "keepalive_enabled"

        fun shouldMigrateLegacySession(
            newAccessToken: String?,
            legacyAccessToken: String?
        ): Boolean =
            newAccessToken.isNullOrBlank() && !legacyAccessToken.isNullOrBlank()

        fun normalizeServerUrl(raw: String?): String = ServerUrls.normalize(raw)

        fun webSocketUrlFor(raw: String?): String = ServerUrls.webSocketUrl(raw)

        fun resolveUrl(serverUrl: String?, pathOrUrl: String): String =
            ServerUrls.resolve(serverUrl, pathOrUrl)
    }
}
