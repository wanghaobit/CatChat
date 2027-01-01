package com.catchat.app.data.remote

import android.content.Context
import com.catchat.app.BuildConfig
import com.catchat.app.ui.common.AppLanguage
import com.catchat.app.ui.common.resolveDefaultLanguage
import java.io.File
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

    var appLanguage: String
        get() = AppLanguage.ZH_CN.tag
        set(_) {}

    val appLanguageFlow: StateFlow<String>
        get() = MutableStateFlow(appLanguage)

    var lastLoginAvatarPath: String?
        get() = null
        set(_) {}

    var lastLoginAvatarUrl: String?
        get() = null
        set(_) {}

    /** Last server URL whose local Room database is currently cached on disk. */
    var lastSyncedServerUrl: String?
        get() = null
        set(_) {}

    /** Last user ID whose local Room database is currently cached on disk. */
    var lastSyncedUserId: String?
        get() = null
        set(_) {}

    fun clearLastLoginAvatarCache() {}

    var deletionCursorTs: Long
        get() = 0L
        set(_) {}

    var deletionCursorId: String
        get() = ""
        set(_) {}

    fun clearDeletionCursor() {}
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

    private val _appLanguageFlow = MutableStateFlow(readAppLanguage())
    override val appLanguageFlow: StateFlow<String> =
        _appLanguageFlow.asStateFlow()

    private fun readAppLanguage(): String {
        val stored = prefs.getString(KEY_APP_LANGUAGE, null)
            ?.takeIf { it.isNotBlank() }
        return if (stored != null) {
            AppLanguage.fromTag(stored).tag
        } else {
            resolveDefaultLanguage().tag
        }
    }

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
        get() {
            val stored = prefs.getString(KEY_SERVER_URL, null)
            if (stored != null) {
                return if (stored.isBlank()) "" else ServerUrls.normalize(stored)
            }
            val buildDefault = BuildConfig.DEFAULT_SERVER_URL.trim()
            return if (buildDefault.isEmpty()) {
                ""
            } else {
                ServerUrls.normalize(buildDefault)
            }
        }
        set(value) {
            val normalized = if (value.isBlank()) "" else ServerUrls.normalize(value)
            prefs.edit().putString(KEY_SERVER_URL, normalized).apply()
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
        val previousScope = deletionCursorScopeKey()
        this.serverUrl = serverUrl
        this.accessToken = accessToken
        this.lastSyncedServerUrl = ServerUrls.normalize(serverUrl)
        this.lastSyncedUserId = user.id
        saveUser(user)
        if (previousScope != deletionCursorScopeKey()) {
            clearDeletionCursor()
        }
    }

    override fun clearToken() {
        prefs.edit()
            .remove(KEY_ACCESS_TOKEN)
            .remove(KEY_CURRENT_USER)
            .apply()
        clearDeletionCursor()
        currentUserJson = null
        _currentUserFlow.value = null
    }

    private fun deletionCursorScopeKey(): String? {
        val userId = currentUser()?.id?.takeIf { it.isNotBlank() } ?: return null
        val normalizedServer = ServerUrls.normalize(serverUrl)
        return "$normalizedServer|$userId"
    }

    private fun deletionCursorKey(field: String): String? =
        deletionCursorScopeKey()?.let {
            "${KEY_DELETION_CURSOR_PREFIX}${it}_$field"
        }

    override var deletionCursorTs: Long
        get() = deletionCursorKey("ts")?.let {
            prefs.getLong(it, 0L)
        } ?: 0L
        set(value) {
            val key = deletionCursorKey("ts") ?: return
            prefs.edit().putLong(key, value.coerceAtLeast(0L)).apply()
        }

    override var deletionCursorId: String
        get() = deletionCursorKey("id")?.let {
            prefs.getString(it, "").orEmpty()
        } ?: ""
        set(value) {
            val key = deletionCursorKey("id") ?: return
            prefs.edit().putString(key, value).apply()
        }

    override fun clearDeletionCursor() {
        val keys = prefs.all.keys.filter {
            it.startsWith(KEY_DELETION_CURSOR_PREFIX)
        }
        if (keys.isEmpty()) return
        val editor = prefs.edit()
        keys.forEach { editor.remove(it) }
        editor.apply()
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

    override var appLanguage: String
        get() = readAppLanguage()
        set(value) {
            val normalized = AppLanguage.fromTag(value).tag
            prefs.edit().putString(KEY_APP_LANGUAGE, normalized).apply()
            _appLanguageFlow.value = normalized
        }

    override var lastLoginAvatarPath: String?
        get() = prefs.getString(KEY_LAST_LOGIN_AVATAR_PATH, null)
            ?.takeIf { it.isNotBlank() }
        set(value) {
            if (value.isNullOrBlank()) {
                prefs.edit().remove(KEY_LAST_LOGIN_AVATAR_PATH).apply()
            } else {
                prefs.edit().putString(KEY_LAST_LOGIN_AVATAR_PATH, value).apply()
            }
        }

    override var lastLoginAvatarUrl: String?
        get() = prefs.getString(KEY_LAST_LOGIN_AVATAR_URL, null)
            ?.takeIf { it.isNotBlank() }
        set(value) {
            if (value.isNullOrBlank()) {
                prefs.edit().remove(KEY_LAST_LOGIN_AVATAR_URL).apply()
            } else {
                prefs.edit().putString(KEY_LAST_LOGIN_AVATAR_URL, value).apply()
            }
        }

    override var lastSyncedServerUrl: String?
        get() = prefs.getString(KEY_LAST_SYNCED_SERVER_URL, null)
            ?.takeIf { it.isNotBlank() }
        set(value) {
            if (value.isNullOrBlank()) {
                prefs.edit().remove(KEY_LAST_SYNCED_SERVER_URL).apply()
            } else {
                prefs.edit().putString(KEY_LAST_SYNCED_SERVER_URL, value).apply()
            }
        }

    override var lastSyncedUserId: String?
        get() = prefs.getString(KEY_LAST_SYNCED_USER_ID, null)
            ?.takeIf { it.isNotBlank() }
        set(value) {
            if (value.isNullOrBlank()) {
                prefs.edit().remove(KEY_LAST_SYNCED_USER_ID).apply()
            } else {
                prefs.edit().putString(KEY_LAST_SYNCED_USER_ID, value).apply()
            }
        }

    fun lastLoginAvatarFile(): File = File(
        appContext.filesDir,
        LAST_LOGIN_AVATAR_FILENAME
    )

    override fun clearLastLoginAvatarCache() {
        lastLoginAvatarPath = null
        lastLoginAvatarUrl = null
        runCatching {
            val file = lastLoginAvatarFile()
            if (file.isFile) file.delete()
        }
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
        const val KEY_APP_LANGUAGE = "app_language"
        const val KEY_LAST_LOGIN_AVATAR_PATH = "last_login_avatar_path"
        const val KEY_LAST_LOGIN_AVATAR_URL = "last_login_avatar_url"
        const val KEY_LAST_SYNCED_SERVER_URL = "last_synced_server_url"
        const val KEY_LAST_SYNCED_USER_ID = "last_synced_user_id"
        private const val KEY_DELETION_CURSOR_PREFIX = "deletion_cursor_"
        const val LAST_LOGIN_AVATAR_FILENAME = "last_login_avatar.img"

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
