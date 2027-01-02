package com.catchat.app.data.repo

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.ServerUrls
import com.catchat.app.data.remote.SessionStore
import java.io.File
import java.security.MessageDigest
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString

@Serializable
data class FavoriteSticker(
    val id: String,
    val localPath: String,
    val remoteUrl: String? = null,
    val filename: String? = null,
    val contentHash: String,
    val createdAt: Long
)

sealed interface CollectStickerResult {
    data class Added(val sticker: FavoriteSticker) : CollectStickerResult
    data object AlreadyExists : CollectStickerResult
    data class Failed(val reason: String) : CollectStickerResult
}

@Serializable
private data class StickerManifest(
    val version: Int = 1,
    val items: List<FavoriteSticker> = emptyList()
)

class StickerRepository(
    private val rootDir: File,
    private val scopeKeyProvider: () -> String?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO
) {
    constructor(context: Context, prefs: SessionStore) : this(
        rootDir = File(
            context.applicationContext.filesDir,
            FAVORITE_STICKERS_DIR
        ),
        scopeKeyProvider = { stickerScopeKey(prefs) }
    )

    private val mutex = Mutex()
    private val _favorites = MutableStateFlow<List<FavoriteSticker>>(emptyList())
    val favorites: StateFlow<List<FavoriteSticker>> = _favorites.asStateFlow()

    init {
        reloadForCurrentUser()
    }

    fun reloadForCurrentUser() {
        val scopeKey = currentScopeKey()
        if (scopeKey == null) {
            _favorites.value = emptyList()
            return
        }
        _favorites.value = readManifest(scopeDir(scopeKey))
    }

    suspend fun collectFromLocalFile(
        file: File,
        remoteUrl: String? = null,
        filename: String? = null
    ): CollectStickerResult = withContext(ioDispatcher) {
        if (!file.isFile) {
            return@withContext CollectStickerResult.Failed("file_not_found")
        }
        val bytes = runCatching { file.readBytes() }.getOrNull()
            ?: return@withContext CollectStickerResult.Failed("read_failed")
        collectBytes(
            bytes = bytes,
            filename = filename?.takeIf { it.isNotBlank() } ?: file.name,
            remoteUrl = remoteUrl
        )
    }

    suspend fun collectFromImageSource(
        imageUrlOrLocalPath: String,
        filename: String?,
        mediaRepository: MediaRepository
    ): CollectStickerResult {
        val trimmed = imageUrlOrLocalPath.trim()
        if (trimmed.isEmpty()) {
            return CollectStickerResult.Failed("empty_source")
        }
        val direct = File(trimmed).takeIf { it.isFile }
        if (direct != null) {
            return collectFromLocalFile(
                file = direct,
                remoteUrl = null,
                filename = filename?.takeIf { it.isNotBlank() } ?: direct.name
            )
        }
        val cached = mediaRepository.cacheMedia(
            trimmed,
            filename?.takeIf { it.isNotBlank() }
        ) ?: return CollectStickerResult.Failed("download_failed")
        return collectFromLocalFile(
            file = cached,
            remoteUrl = trimmed,
            filename = filename?.takeIf { it.isNotBlank() } ?: cached.name
        )
    }

    suspend fun collectFromUri(
        context: Context,
        uri: Uri
    ): CollectStickerResult = withContext(ioDispatcher) {
        val resolver = context.contentResolver
        val displayName = runCatching {
            resolver.query(
                uri,
                arrayOf(OpenableColumns.DISPLAY_NAME),
                null,
                null,
                null
            )?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (index >= 0) cursor.getString(index) else null
                } else {
                    null
                }
            }
        }.getOrNull()?.takeIf { it.isNotBlank() }
            ?: uri.lastPathSegment
            ?: "sticker.img"
        val bytes = runCatching {
            resolver.openInputStream(uri)?.use { it.readBytes() }
        }.getOrNull() ?: return@withContext CollectStickerResult.Failed("read_failed")
        collectBytes(bytes, displayName, null)
    }

    suspend fun removeFavorite(id: String) {
        withContext(ioDispatcher) {
            mutex.withLock {
                val scopeKey = currentScopeKey() ?: return@withLock
                val dir = scopeDir(scopeKey)
                val current = readManifest(dir)
                val target = current.firstOrNull { it.id == id } ?: return@withLock
                val file = File(target.localPath)
                if (file.isFile) {
                    runCatching { file.delete() }
                }
                val updated = current.filterNot { it.id == id }
                writeManifest(dir, updated)
                if (isCurrentScope(scopeKey)) {
                    _favorites.value = updated
                }
            }
        }
    }

    private suspend fun collectBytes(
        bytes: ByteArray,
        filename: String?,
        remoteUrl: String?
    ): CollectStickerResult = withContext(ioDispatcher) {
        val scopeKey = currentScopeKey()
            ?: return@withContext CollectStickerResult.Failed("not_logged_in")
        if (bytes.isEmpty()) {
            return@withContext CollectStickerResult.Failed("empty_file")
        }
        val hash = sha256Hex(bytes)
        mutex.withLock {
            val dir = scopeDir(scopeKey)
            val current = readManifest(dir)
            if (current.any { it.contentHash == hash || it.id == hash }) {
                if (isCurrentScope(scopeKey)) {
                    _favorites.value = current
                }
                return@withLock CollectStickerResult.AlreadyExists
            }
            dir.mkdirs()
            val extension = extensionFor(filename)
            val target = File(
                dir,
                if (extension.isEmpty()) hash else "$hash.$extension"
            )
            if (!target.isFile) {
                runCatching { target.writeBytes(bytes) }.getOrNull()
                    ?: return@withLock CollectStickerResult.Failed("write_failed")
            }
            val sticker = FavoriteSticker(
                id = hash,
                localPath = target.absolutePath,
                remoteUrl = remoteUrl,
                filename = filename,
                contentHash = hash,
                createdAt = System.currentTimeMillis()
            )
            val updated = current + sticker
            writeManifest(dir, updated)
            if (isCurrentScope(scopeKey)) {
                _favorites.value = updated
            }
            CollectStickerResult.Added(sticker)
        }
    }

    private fun currentScopeKey(): String? =
        scopeKeyProvider()?.trim()?.takeIf { it.isNotEmpty() }

    private fun isCurrentScope(scopeKey: String): Boolean =
        currentScopeKey() == scopeKey

    private fun scopeDir(scopeKey: String): File {
        val safe = scopeKey.replace(Regex("[^A-Za-z0-9._-]"), "_")
            .take(96)
            .ifEmpty { "default" }
        return File(rootDir, safe)
    }

    private fun readManifest(dir: File): List<FavoriteSticker> {
        val file = File(dir, MANIFEST_NAME)
        if (!file.isFile) return emptyList()
        return runCatching {
            AppJson.decodeFromString<StickerManifest>(
                file.readText()
            ).items
        }.getOrDefault(emptyList())
    }

    private fun writeManifest(dir: File, items: List<FavoriteSticker>) {
        runCatching {
            dir.mkdirs()
            val manifestFile = File(dir, MANIFEST_NAME)
            val tempFile = File(dir, "$MANIFEST_NAME.tmp")
            tempFile.writeText(
                AppJson.encodeToString(StickerManifest(items = items))
            )
            if (!tempFile.renameTo(manifestFile)) {
                manifestFile.writeText(tempFile.readText())
                tempFile.delete()
            }
        }
    }

    private fun extensionFor(filename: String?): String {
        val raw = filename?.substringAfterLast('.', "")
            ?.lowercase()
            ?.filter { it.isLetterOrDigit() }
            ?.take(8)
            .orEmpty()
        return raw
    }

    private fun sha256Hex(bytes: ByteArray): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
        return digest.joinToString("") { "%02x".format(it) }
    }

    companion object {
        const val FAVORITE_STICKERS_DIR = "favorite_stickers"
        private const val MANIFEST_NAME = "manifest.json"

        fun stickerScopeKey(prefs: SessionStore): String? {
            if (!prefs.isLoggedIn()) return null
            val userId = prefs.currentUser()?.id?.takeIf { it.isNotBlank() }
                ?: return null
            val normalizedServer = ServerUrls.normalize(prefs.serverUrl)
            return "$normalizedServer|$userId"
        }
    }
}
