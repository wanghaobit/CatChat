package com.clawchat.v2.data.repo

import java.io.File

/** Pure filename/media helpers shared by MediaRepository and JVM unit tests. */
object MediaFileNames {
    private val ILLEGAL = Regex("[\\\\/:*?\"<>|\\u0000-\\u001F]")
    private const val FALLBACK_BASE = "clawchat_image"
    private const val MAX_NAME_LENGTH = 120

    fun sanitizeFilename(raw: String?, fallbackExtension: String = "jpg"): String {
        val ext = fallbackExtension.trim().trim('.').lowercase().ifBlank { "jpg" }
        val leaf = raw
            ?.substringAfterLast('/')
            ?.substringAfterLast('\\')
            ?.trim()
            .orEmpty()
        var cleaned = ILLEGAL.replace(leaf, "_")
            .replace(Regex("\\s+"), " ")
            .trim('.', ' ')
        if (cleaned.isEmpty()) {
            return "$FALLBACK_BASE.$ext"
        }
        if (!cleaned.contains('.')) {
            cleaned = "$cleaned.$ext"
        }
        if (cleaned.length > MAX_NAME_LENGTH) {
            val dot = cleaned.lastIndexOf('.')
            val extension = if (dot > 0) cleaned.substring(dot) else ".$ext"
            val baseLimit = (MAX_NAME_LENGTH - extension.length).coerceAtLeast(1)
            val base = cleaned.substring(0, dot.coerceAtLeast(0)).take(baseLimit)
            cleaned = base.trimEnd('.', ' ') + extension
        }
        return cleaned
    }

    fun extensionOf(filename: String): String {
        val dot = filename.lastIndexOf('.')
        if (dot <= 0 || dot == filename.length - 1) return "jpg"
        return filename.substring(dot + 1).lowercase()
    }

    fun mimeTypeFor(filename: String): String {
        return when (extensionOf(filename)) {
            "png" -> "image/png"
            "webp" -> "image/webp"
            "gif" -> "image/gif"
            "jpg", "jpeg" -> "image/jpeg"
            else -> "image/jpeg"
        }
    }

    fun cacheFilenameFor(source: String, fallbackExtension: String = "jpg"): String {
        val leaf = source.substringBefore('?').substringAfterLast('/')
        if (leaf.contains('.')) return sanitizeFilename(leaf, fallbackExtension)
        val digest = source.hashCode().toUInt().toString(16)
        return sanitizeFilename("$FALLBACK_BASE-$digest.$fallbackExtension")
    }

    fun fileFromLocalPath(path: String?): File? {
        if (path.isNullOrBlank()) return null
        val file = File(path)
        return if (file.isFile) file else null
    }
}
