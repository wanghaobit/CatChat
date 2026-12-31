package com.catchat.app.data.repo

import com.catchat.app.ui.common.localizedContext
import com.catchat.app.ui.common.languageTagFor
import com.catchat.app.R
import android.content.ActivityNotFoundException
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.widget.Toast
import androidx.core.content.FileProvider
import coil.ImageLoader
import coil.ImageLoaderFactory
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.ServerUrls
import com.catchat.app.data.remote.SessionPrefs
import java.io.File
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request

class AuthenticatedImageLoaderFactory(
    private val context: Context,
    private val tokenProvider: () -> String?
) : ImageLoaderFactory {
    private val authClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .addInterceptor { chain ->
                val original = chain.request()
                val token = tokenProvider()
                val builder = original.newBuilder()
                    .header("ngrok-skip-browser-warning", "true")
                if (!token.isNullOrBlank() && original.header("Authorization") == null) {
                    builder.header("Authorization", "Bearer $token")
                }
                chain.proceed(builder.build())
            }
            .build()
    }

    override fun newImageLoader(): ImageLoader =
        ImageLoader.Builder(context.applicationContext)
            .callFactory { authClient }
            .crossfade(true)
            .build()
}

class MediaRepository(
    private val context: Context,
    private val prefs: SessionPrefs,
    private val apiClient: ApiClient
) {
    private val authClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .addInterceptor { chain ->
                val original = chain.request()
                val token = prefs.accessToken
                val builder = original.newBuilder()
                    .header("ngrok-skip-browser-warning", "true")
                if (!token.isNullOrBlank() && original.header("Authorization") == null) {
                    builder.header("Authorization", "Bearer $token")
                }
                chain.proceed(builder.build())
            }
            .build()
    }

    private val mediaCacheDir: File
        get() = File(context.cacheDir, "media").apply { mkdirs() }

    private val coilDiskCacheDir: File
        get() = File(context.cacheDir, "image_cache")

    private val outgoingDir: File
        get() = File(context.cacheDir, "outgoing")

    private fun directorySize(dir: File): Long {
        if (!dir.exists()) return 0L
        return runCatching {
            dir.walkTopDown().filter { it.isFile }.sumOf { it.length() }
        }.getOrDefault(0L)
    }

    /**
     * Total size of local media cache, Coil disk cache (`cacheDir/image_cache`)
     * and outgoing image temp files (`cacheDir/outgoing`).
     */
    suspend fun computeCacheSizeBytes(): Long = withContext(Dispatchers.IO) {
        directorySize(File(context.cacheDir, "media")) +
            directorySize(coilDiskCacheDir) +
            directorySize(outgoingDir)
    }

    /**
     * Clears `cacheDir/media`, `cacheDir/image_cache` and orphan files under
     * `cacheDir/outgoing`. Temporary images referenced by pending / failed
     * messages in [keepOutgoingPaths] are preserved so Outbox retry still works.
     */
    suspend fun clearMediaCache(keepOutgoingPaths: Set<String> = emptySet()) {
        withContext(Dispatchers.IO) {
            val keep = keepOutgoingPaths.mapNotNull { path ->
                runCatching { File(path).canonicalPath }.getOrNull()
            }.toSet()

            deleteChildren(File(context.cacheDir, "media"))
            deleteChildren(coilDiskCacheDir)

            val outgoing = outgoingDir
            val children = outgoing.listFiles()
            if (children != null) {
                for (child in children) {
                    val canonical = runCatching { child.canonicalPath }.getOrNull()
                    if (canonical == null || canonical !in keep) {
                        runCatching { child.deleteRecursively() }
                    }
                }
            }
        }
    }

    private fun deleteChildren(dir: File) {
        if (!dir.exists()) return
        dir.listFiles()?.forEach { child ->
            runCatching { child.deleteRecursively() }
        }
    }

    fun imageLoaderFactory(): ImageLoaderFactory =
        AuthenticatedImageLoaderFactory(context) { prefs.accessToken }

    /** Downloads/copies the logged-in user's avatar into filesDir/last_login_avatar.img. */
    suspend fun cacheLoginAvatar(imageUrlOrLocalPath: String?): String? =
        withContext(Dispatchers.IO) {
            val trimmed = imageUrlOrLocalPath?.trim().orEmpty()
            if (trimmed.isEmpty()) return@withContext null
            val target = File(context.filesDir, SessionPrefs.LAST_LOGIN_AVATAR_FILENAME)
            val bytes = try {
                val resolved = when {
                    trimmed.startsWith("http://") ||
                        trimmed.startsWith("https://") -> trimmed
                    trimmed.startsWith("content://") -> null
                    else -> prefs.resolveUrl(trimmed)
                } ?: return@withContext null
                val request = Request.Builder().url(resolved).build()
                authClient.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) {
                        throw IOException("HTTP ${response.code} downloading avatar")
                    }
                    response.body?.bytes() ?: ByteArray(0)
                }
            } catch (_: Exception) {
                return@withContext null
            }
            if (bytes.isEmpty()) return@withContext null
            val tmp = File(target.parentFile, ".last_login_avatar.tmp")
            runCatching {
                target.parentFile?.mkdirs()
                tmp.writeBytes(bytes)
                if (target.exists()) target.delete()
                if (!tmp.renameTo(target)) {
                    target.writeBytes(bytes)
                    tmp.delete()
                }
            }.getOrDefault(false)
            if (target.isFile && target.length() > 0L) {
                target.absolutePath
            } else {
                runCatching { tmp.delete() }
                null
            }
        }

    fun createImageLoader(): ImageLoader = imageLoaderFactory().newImageLoader()

    fun cachedMediaFile(source: String): File {
        val name = MediaFileNames.cacheFilenameFor(source)
        return File(mediaCacheDir, name)
    }

    /**
     * Downloads an authenticated remote media/avatar URL (or copies a local
     * file) into ``cacheDir/media/`` and returns the cached file.
     */
    suspend fun cacheMedia(
        imageUrlOrLocalPath: String,
        filename: String? = null
    ): File? = withContext(Dispatchers.IO) {
        MediaFileNames.fileFromLocalPath(imageUrlOrLocalPath)?.let { return@withContext it }
        val trimmed = imageUrlOrLocalPath.trim()
        if (trimmed.isEmpty()) return@withContext null
        val targetName = if (filename != null) {
            MediaFileNames.sanitizeFilename(filename)
        } else {
            MediaFileNames.cacheFilenameFor(trimmed)
        }
        val target = File(mediaCacheDir, targetName)
        try {
            val bytes = if (trimmed.startsWith("/api/media/") || trimmed.startsWith("/api/avatars/")) {
                val resolved = prefs.resolveUrl(trimmed)
                val request = Request.Builder().url(resolved).build()
                authClient.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) {
                        throw IOException("HTTP ${response.code} downloading media")
                    }
                    response.body?.bytes() ?: ByteArray(0)
                }
            } else if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
                val request = Request.Builder().url(trimmed).build()
                authClient.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) {
                        throw IOException("HTTP ${response.code} downloading media")
                    }
                    response.body?.bytes() ?: ByteArray(0)
                }
            } else {
                val resolved = prefs.resolveUrl(trimmed)
                val request = Request.Builder().url(resolved).build()
                authClient.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) {
                        throw IOException("HTTP ${response.code} downloading media")
                    }
                    response.body?.bytes() ?: ByteArray(0)
                }
            }
            target.writeBytes(bytes)
            target
        } catch (_: Exception) {
            null
        }
    }

    /**
     * Downloads a server upload into `cacheDir/files/` so it can be shared
     * through the configured FileProvider.
     */
    suspend fun downloadFileToCache(
        uploadId: String,
        fileName: String
    ): File? = withContext(Dispatchers.IO) {
        if (uploadId.isBlank()) return@withContext null
        val safeName = MediaFileNames.sanitizeFilename(
            fileName.ifBlank { uploadId }
        )
        val targetDir = File(context.cacheDir, "files").apply { mkdirs() }
        val target = File(targetDir, safeName)
        try {
            val bytes = apiClient.downloadMedia(uploadId)
            if (bytes.isEmpty()) return@withContext null
            target.writeBytes(bytes)
            target
        } catch (_: Exception) {
            null
        }
    }

    /**
     * Saves an image (local path or authenticated server URL) into the system
     * gallery under ``Pictures/CatChat``.
     *
     * API 29+ uses MediaStore + RELATIVE_PATH + IS_PENDING; API 26-28 writes
     * directly to the public Pictures directory and runs MediaScanner.
     */
    suspend fun saveImageToGallery(
        imageUrlOrLocalPath: String,
        filename: String? = null
    ): Uri? = withContext(Dispatchers.IO) {
        val bytes = readImageBytes(imageUrlOrLocalPath) ?: return@withContext null
        val suggested = filename ?: imageUrlOrLocalPath.substringBefore('?').substringAfterLast('/')
        val safeName = MediaFileNames.sanitizeFilename(suggested)
        val mime = MediaFileNames.mimeTypeFor(safeName)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            saveWithMediaStore(bytes, safeName, mime)
        } else {
            saveLegacy(bytes, safeName, mime)
        }
    }

    private fun readImageBytes(imageUrlOrLocalPath: String): ByteArray? {
        MediaFileNames.fileFromLocalPath(imageUrlOrLocalPath)?.let { file ->
            return runCatching { file.readBytes() }.getOrNull()
        }
        val trimmed = imageUrlOrLocalPath.trim()
        if (trimmed.isEmpty()) return null
        val url = when {
            trimmed.startsWith("http://") || trimmed.startsWith("https://") -> trimmed
            else -> prefs.resolveUrl(trimmed)
        }
        return runCatching {
            val request = Request.Builder().url(url).build()
            authClient.newCall(request).execute().use { response ->
                if (!response.isSuccessful) return@use null
                response.body?.bytes()
            }
        }.getOrNull()
    }

    private fun saveWithMediaStore(
        bytes: ByteArray,
        filename: String,
        mimeType: String
    ): Uri? {
        val resolver = context.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, filename)
            put(MediaStore.Images.Media.MIME_TYPE, mimeType)
            put(MediaStore.Images.Media.RELATIVE_PATH, "${Environment.DIRECTORY_PICTURES}/CatChat")
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
            ?: return null
        try {
            resolver.openOutputStream(uri)?.use { output ->
                output.write(bytes)
            } ?: run {
                resolver.delete(uri, null, null)
                return null
            }
            val done = ContentValues().apply {
                put(MediaStore.Images.Media.IS_PENDING, 0)
            }
            resolver.update(uri, done, null, null)
            return uri
        } catch (_: Exception) {
            runCatching { resolver.delete(uri, null, null) }
            return null
        }
    }

    @Suppress("DEPRECATION")
    private fun saveLegacy(
        bytes: ByteArray,
        filename: String,
        mimeType: String
    ): Uri? {
        return try {
            val picturesDir = Environment.getExternalStoragePublicDirectory(
                Environment.DIRECTORY_PICTURES
            )
            val targetDir = File(picturesDir, "CatChat")
            if (!targetDir.exists()) targetDir.mkdirs()
            val target = File(targetDir, filename)
            target.writeBytes(bytes)
            MediaScannerConnection.scanFile(
                context,
                arrayOf(target.absolutePath),
                arrayOf(mimeType),
                null
            )
            Uri.fromFile(target)
        } catch (_: Exception) {
            null
        }
    }
}

fun openFileWithSystem(context: Context, file: File, mimeType: String) {
    openFileWithSystem(context, file, mimeType, null)
}

fun openFileWithSystem(
    context: Context,
    file: File,
    mimeType: String,
    prefs: SessionPrefs?
) {
    val localized = if (prefs != null) {
        localizedContext(context, prefs.appLanguage)
    } else {
        localizedContext(context, languageTagFor(context))
    }
    try {
        val uri = FileProvider.getUriForFile(
            context,
            "${context.packageName}.fileprovider",
            file
        )
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, mimeType.ifBlank { "*/*" })
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(intent)
    } catch (_: ActivityNotFoundException) {
        Toast.makeText(
            context.applicationContext,
            localized.getString(R.string.media_open_no_app),
            Toast.LENGTH_SHORT
        ).show()
    } catch (_: Exception) {
        Toast.makeText(
            context.applicationContext,
            localized.getString(R.string.media_open_failed),
            Toast.LENGTH_SHORT
        ).show()
    }
}
