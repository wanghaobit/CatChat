package com.catchat.app.data.repo

import coil.ImageLoader
import com.catchat.app.data.local.CatChatDatabase
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.HealthResponse
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.ServerUrls
import com.catchat.app.data.remote.SessionStore
import com.catchat.app.data.remote.UserProfile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

class AuthRepository(
    private val prefs: SessionStore,
    private val apiClient: ApiClient,
    private val realtimeClient: RealtimeClient,
    private val database: CatChatDatabase? = null,
    private val chatRepository: ChatRepository? = null,
    private val feedRepository: FeedRepository? = null,
    private val worldRepository: WorldRepository? = null,
    private val stickerRepository: StickerRepository? = null,
    private val imageLoader: ImageLoader? = null,
    private val avatarCacheSaver: (suspend (String?) -> String?)? = null
) {
    suspend fun healthCheck(serverUrl: String): HealthResponse =
        ApiClient(serverUrl, prefs.accessToken).health()

    suspend fun isServerReachable(serverUrl: String): Boolean =
        runCatching { healthCheck(serverUrl).ok }.getOrDefault(false)

    suspend fun login(
        serverUrl: String,
        username: String,
        password: String
    ): UserProfile {
        val normalized = ServerUrls.normalize(serverUrl)
        // Validate against the candidate server using a temporary client first.
        // The persisted server URL is only updated after a successful login.
        val response = ApiClient(normalized, null).login(username, password)

        val previousServerUrl = prefs.lastSyncedServerUrl ?: prefs.serverUrl
        val previousUserId = prefs.lastSyncedUserId ?: prefs.currentUser()?.id
        val identityChanged = shouldResetLocalAccountData(
            previousServerUrl = previousServerUrl,
            previousUserId = previousUserId,
            newServerUrl = normalized,
            newUserId = response.user.id
        )
        if (
            previousServerUrl.isNotBlank() &&
            previousServerUrl != normalized
        ) {
            prefs.clearLastLoginAvatarCache()
        }
        if (identityChanged) {
            clearLocalAccountData()
        }
        // Always drop any old socket; MainShell mounts once after login and
        // performs the single connect() + syncAll() + refreshFeed().
        realtimeClient.disconnect()
        prefs.saveLogin(normalized, response.accessToken, response.user)
        stickerRepository?.reloadForCurrentUser()
        cacheLoginAvatarFor(response.user)
        return response.user
    }

    suspend fun refreshMe(): UserProfile {
        val user = apiClient.getMe()
        prefs.saveUser(user)
        cacheLoginAvatarFor(user)
        return user
    }

    suspend fun updateProfile(
        displayName: String? = null,
        bio: String? = null,
        avatarUploadId: String? = null,
        timezone: String? = null
    ): UserProfile {
        val user = apiClient.updateMe(
            displayName = displayName,
            bio = bio,
            avatarUploadId = avatarUploadId,
            timezone = timezone
        )
        prefs.saveUser(user)
        cacheLoginAvatarFor(user)
        return user
    }

    private suspend fun cacheLoginAvatarFor(user: UserProfile) {
        val url = user.avatarUrl?.trim().orEmpty()
        if (url.isEmpty()) {
            prefs.lastLoginAvatarPath = null
            prefs.lastLoginAvatarUrl = null
            return
        }
        val existingPath = prefs.lastLoginAvatarPath
        if (
            prefs.lastLoginAvatarUrl == url &&
            !existingPath.isNullOrBlank() &&
            runCatching { java.io.File(existingPath).isFile }.getOrDefault(false)
        ) {
            return
        }
        val savedPath = runCatching { avatarCacheSaver?.invoke(url) }.getOrNull()
        if (!savedPath.isNullOrBlank()) {
            prefs.lastLoginAvatarPath = savedPath
        }
        prefs.lastLoginAvatarUrl = url
    }

    suspend fun updateMeAvatar(avatarUploadId: String): UserProfile =
        updateProfile(avatarUploadId = avatarUploadId)

    suspend fun uploadAndUpdateAvatar(
        bytes: ByteArray,
        filename: String = "avatar.jpg",
        mimeType: String? = null
    ): UserProfile {
        val attachment = apiClient.upload(
            kind = "image",
            filename = filename,
            bytes = bytes,
            contentType = mimeType
        )
        return updateProfile(avatarUploadId = attachment.id)
    }

    suspend fun logout() {
        val currentServer = prefs.serverUrl
        val currentUid = prefs.currentUser()?.id
        if (currentServer.isNotBlank() && !currentUid.isNullOrBlank()) {
            prefs.lastSyncedServerUrl = currentServer
            prefs.lastSyncedUserId = currentUid
        }
        realtimeClient.disconnect()
        prefs.clearToken()
        // Keep local Room database on disk so re-logging into the same account
        // on the same server reuses cached history without re-downloading.
        // Switching to a different user or server clears the DB in login().
        chatRepository?.resetInMemoryState()
        feedRepository?.resetInMemoryState()
        worldRepository?.resetInMemoryState()
        stickerRepository?.reloadForCurrentUser()
    }

    fun currentUser(): UserProfile? = prefs.currentUser()

    fun isLoggedIn(): Boolean = prefs.isLoggedIn()

    private suspend fun clearLocalAccountData() {
        withContext(Dispatchers.IO) {
            clearLocalAccountDataBlocking()
        }
    }

    private fun clearLocalAccountDataBlocking() {
        runCatching { database?.clearAllTables() }
        chatRepository?.resetInMemoryState()
        feedRepository?.resetInMemoryState()
        worldRepository?.resetInMemoryState()
        runCatching { imageLoader?.memoryCache?.clear() }
    }

    companion object {
        /** Switching server or account must never leak previously cached local data. */
        fun shouldResetLocalAccountData(
            previousServerUrl: String,
            previousUserId: String?,
            newServerUrl: String,
            newUserId: String
        ): Boolean =
            previousServerUrl != newServerUrl || previousUserId != newUserId
    }
}
