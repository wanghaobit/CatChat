package com.clawchat.v2.data.repo

import coil.ImageLoader
import com.clawchat.v2.data.local.ClawChatDatabase
import com.clawchat.v2.data.remote.ApiClient
import com.clawchat.v2.data.remote.HealthResponse
import com.clawchat.v2.data.remote.RealtimeClient
import com.clawchat.v2.data.remote.ServerUrls
import com.clawchat.v2.data.remote.SessionStore
import com.clawchat.v2.data.remote.UserProfile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

class AuthRepository(
    private val prefs: SessionStore,
    private val apiClient: ApiClient,
    private val realtimeClient: RealtimeClient,
    private val database: ClawChatDatabase? = null,
    private val chatRepository: ChatRepository? = null,
    private val feedRepository: FeedRepository? = null,
    private val imageLoader: ImageLoader? = null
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

        val previousServerUrl = prefs.serverUrl
        val previousUserId = prefs.currentUser()?.id
        val identityChanged = shouldResetLocalAccountData(
            previousServerUrl = previousServerUrl,
            previousUserId = previousUserId,
            newServerUrl = normalized,
            newUserId = response.user.id
        )
        if (identityChanged) {
            clearLocalAccountData()
        }
        // Always drop any old socket; MainShell mounts once after login and
        // performs the single connect() + syncAll() + refreshFeed().
        realtimeClient.disconnect()
        prefs.saveLogin(normalized, response.accessToken, response.user)
        return response.user
    }

    suspend fun refreshMe(): UserProfile {
        val user = apiClient.getMe()
        prefs.saveUser(user)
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
        return user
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
        realtimeClient.disconnect()
        prefs.clearToken()
        withContext(Dispatchers.IO) {
            clearLocalAccountDataBlocking()
        }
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
