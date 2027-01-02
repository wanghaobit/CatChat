package com.catchat.app.ui.common
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.graphics.drawable.ColorDrawable
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.view.WindowManager
import android.webkit.MimeTypeMap
import android.widget.Toast
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.displayCutoutPadding
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.StarBorder
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChange
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import coil.compose.AsyncImage
import coil.request.ImageRequest
import com.catchat.app.AppContainer
import com.catchat.app.CatChatApp
import com.catchat.app.data.remote.ConversationMember
import com.catchat.app.data.remote.guessMimeType
import com.catchat.app.data.repo.MediaFileNames
import com.catchat.app.data.repo.MediaRepository
import com.catchat.app.ui.theme.OnlineGreen
import java.io.File
import java.time.Instant
import java.time.ZoneId
import java.util.Locale
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// ---------------------------------------------------------------------------
// Time formatting (pure JVM-testable helpers)
// ---------------------------------------------------------------------------
fun formatRelativeTime(epochMs: Long, nowMs: Long = System.currentTimeMillis()): String {
    if (epochMs <= 0L) return ""
    val zone = ZoneId.systemDefault()
    val dateTime = Instant.ofEpochMilli(epochMs).atZone(zone)
    val nowDateTime = Instant.ofEpochMilli(nowMs).atZone(zone)
    val date = dateTime.toLocalDate()
    val today = nowDateTime.toLocalDate()
    val hhmm = String.format(Locale.US, "%02d:%02d", dateTime.hour, dateTime.minute)
    return when {
        date == today -> hhmm
        date == today.minusDays(1) -> "昨天 $hhmm"
        date.year == today.year -> String.format(
            Locale.US,
            "%02d-%02d %s",
            dateTime.monthValue,
            dateTime.dayOfMonth,
            hhmm
        )
        else -> String.format(
            Locale.US,
            "%04d-%02d-%02d",
            dateTime.year,
            dateTime.monthValue,
            dateTime.dayOfMonth
        )
    }
}

fun formatChatTime(epochMs: Long, nowMs: Long = System.currentTimeMillis()): String {
    if (epochMs <= 0L) return ""
    val zone = ZoneId.systemDefault()
    val dateTime = Instant.ofEpochMilli(epochMs).atZone(zone)
    val nowDateTime = Instant.ofEpochMilli(nowMs).atZone(zone)
    val date = dateTime.toLocalDate()
    val today = nowDateTime.toLocalDate()
    val hhmm = String.format(Locale.US, "%02d:%02d", dateTime.hour, dateTime.minute)
    return when {
        date == today -> hhmm
        date == today.minusDays(1) -> "昨天 $hhmm"
        date.year == today.year -> String.format(
            Locale.US,
            "%02d-%02d %s",
            dateTime.monthValue,
            dateTime.dayOfMonth,
            hhmm
        )
        else -> String.format(
            Locale.US,
            "%04d-%02d-%02d %s",
            dateTime.year,
            dateTime.monthValue,
            dateTime.dayOfMonth,
            hhmm
        )
    }
}

private fun formatLocalizedRelativeTime(
    epochMs: Long,
    nowMs: Long,
    languageTag: String,
    includeTimeForOlderYears: Boolean
): String {
    if (epochMs <= 0L) return ""
    val language = AppLanguage.fromTag(languageTag)
    val zone = ZoneId.systemDefault()
    val dateTime = Instant.ofEpochMilli(epochMs).atZone(zone)
    val nowDateTime = Instant.ofEpochMilli(nowMs).atZone(zone)
    val date = dateTime.toLocalDate()
    val today = nowDateTime.toLocalDate()
    val hhmm = String.format(
        Locale.US,
        "%02d:%02d",
        dateTime.hour,
        dateTime.minute
    )
    val deltaMs = nowMs - epochMs
    if (deltaMs in 0..59_999L) {
        return when (language) {
            AppLanguage.ZH_CN -> "刚刚"
            AppLanguage.ZH_TW -> "剛剛"
            AppLanguage.EN -> "Just now"
        }
    }
    if (deltaMs in 60_000L..3_599_999L) {
        val minutes = (deltaMs / 60_000L).coerceAtLeast(1L)
        return when (language) {
            AppLanguage.ZH_CN -> "$minutes 分钟前"
            AppLanguage.ZH_TW -> "$minutes 分鐘前"
            AppLanguage.EN -> "${minutes}m ago"
        }
    }
    return when {
        date == today -> hhmm
        date == today.minusDays(1) -> when (language) {
            AppLanguage.EN -> "Yesterday $hhmm"
            else -> "昨天 $hhmm"
        }
        date.year == today.year -> String.format(
            Locale.US,
            "%02d-%02d %s",
            dateTime.monthValue,
            dateTime.dayOfMonth,
            hhmm
        )
        includeTimeForOlderYears -> String.format(
            Locale.US,
            "%04d-%02d-%02d %s",
            dateTime.year,
            dateTime.monthValue,
            dateTime.dayOfMonth,
            hhmm
        )
        else -> String.format(
            Locale.US,
            "%04d-%02d-%02d",
            dateTime.year,
            dateTime.monthValue,
            dateTime.dayOfMonth
        )
    }
}

fun formatRelativeTime(
    epochMs: Long,
    nowMs: Long,
    languageTag: String
): String = formatLocalizedRelativeTime(
    epochMs,
    nowMs,
    languageTag,
    includeTimeForOlderYears = false
)

fun formatRelativeTime(
    epochMs: Long,
    languageTag: String,
    nowMs: Long = System.currentTimeMillis()
): String = formatRelativeTime(epochMs, nowMs, languageTag)

fun formatRelativeTime(
    context: Context,
    epochMs: Long,
    nowMs: Long = System.currentTimeMillis()
): String = formatRelativeTime(epochMs, nowMs, languageTagFor(context))

fun formatChatTime(
    epochMs: Long,
    nowMs: Long,
    languageTag: String
): String = formatLocalizedRelativeTime(
    epochMs,
    nowMs,
    languageTag,
    includeTimeForOlderYears = true
)

fun formatChatTime(
    epochMs: Long,
    languageTag: String,
    nowMs: Long = System.currentTimeMillis()
): String = formatChatTime(epochMs, nowMs, languageTag)

fun formatChatTime(
    context: Context,
    epochMs: Long,
    nowMs: Long = System.currentTimeMillis()
): String = formatChatTime(epochMs, nowMs, languageTagFor(context))

fun showToast(context: Context, message: String) {
    Toast.makeText(context.applicationContext, message, Toast.LENGTH_SHORT).show()
}

/**
 * Copies a system PhotoPicker `content://` image into `cacheDir/outgoing/`
 * so the Outbox can keep uploading / retrying after the temporary grant ends.
 */
/** Deletes a temporary outgoing image only when it lives under cacheDir/outgoing. */
fun deleteOutgoingTempFile(context: Context, path: String?): Boolean {
    if (path.isNullOrBlank()) return false
    return try {
        val outgoing = File(context.cacheDir, "outgoing").canonicalFile
        val file = File(path).canonicalFile
        if (file.parentFile == outgoing && file.isFile) {
            file.delete()
        } else {
            false
        }
    } catch (_: Exception) {
        false
    }
}

fun copyUriToTempImageFile(context: Context, uri: Uri): File? {
    val resolver = context.contentResolver
    val mime = runCatching { resolver.getType(uri) }.getOrNull()
    val extension = when (mime) {
        "image/png" -> "png"
        "image/webp" -> "webp"
        "image/gif" -> "gif"
        else -> "jpg"
    }
    val dir = File(context.cacheDir, "outgoing")
    if (!dir.exists() && !dir.mkdirs()) return null
    val target = File(dir, "img_${UUID.randomUUID()}.$extension")
    return try {
        val input = resolver.openInputStream(uri) ?: return null
        input.use { source ->
            target.outputStream().use { sink -> source.copyTo(sink) }
        }
        if (target.length() <= 0L) {
            target.delete()
            null
        } else {
            target
        }
    } catch (_: Exception) {
        runCatching { target.delete() }
        null
    }
}

suspend fun readPickedImagePayload(
    context: Context,
    uri: Uri
): Pair<ByteArray, String>? = withContext(Dispatchers.IO) {
    val file = copyUriToTempImageFile(context, uri) ?: return@withContext null
    try {
        val bytes = runCatching { file.readBytes() }.getOrNull()
            ?: return@withContext null
        bytes to file.name
    } finally {
        runCatching { file.delete() }
    }
}

data class PickedOutgoingFile(
    val file: File,
    val displayName: String,
    val mimeType: String
)

fun queryDisplayName(context: Context, uri: Uri): String? {
    val resolver = context.contentResolver
    return runCatching {
        resolver.query(
            uri,
            arrayOf(OpenableColumns.DISPLAY_NAME),
            null,
            null,
            null
        )?.use { cursor ->
            if (!cursor.moveToFirst()) return@use null
            val index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            if (index >= 0) cursor.getString(index) else null
        }
    }.getOrNull()
}

fun copyUriToOutgoingFile(
    context: Context,
    uri: Uri,
    prefix: String = "file"
): PickedOutgoingFile? {
    val resolver = context.contentResolver
    val displayName = queryDisplayName(context, uri)
        ?.takeIf { it.isNotBlank() }
        ?: "attachment_${System.currentTimeMillis()}"
    val mime = runCatching { resolver.getType(uri) }.getOrNull()
        ?.takeIf { it.isNotBlank() }
        ?: guessMimeType(displayName)
    val baseName = MediaFileNames.sanitizeFilename(displayName)
    val extension = MediaFileNames.extensionOf(baseName)
    val finalName = if (extension.isNotBlank()) {
        baseName
    } else {
        val ext = MimeTypeMap.getSingleton()
            .getExtensionFromMimeType(mime)
            ?.takeIf { it.isNotBlank() }
        if (ext != null) "$baseName.$ext" else baseName
    }
    val dir = File(context.cacheDir, "outgoing")
    if (!dir.exists() && !dir.mkdirs()) return null
    val target = File(dir, "${prefix}_${UUID.randomUUID()}_$finalName")
    return try {
        val input = resolver.openInputStream(uri) ?: return null
        input.use { source ->
            target.outputStream().use { sink -> source.copyTo(sink) }
        }
        if (target.length() <= 0L) {
            target.delete()
            null
        } else {
            PickedOutgoingFile(
                file = target,
                displayName = finalName,
                mimeType = mime
            )
        }
    } catch (_: Exception) {
        runCatching { target.delete() }
        null
    }
}

// ---------------------------------------------------------------------------
// Container / image helpers
// ---------------------------------------------------------------------------
@Composable
fun currentAppContainer(): AppContainer {
    val context = LocalContext.current
    return remember(context) {
        (context.applicationContext as CatChatApp).container
    }
}

fun resolveImageModel(container: AppContainer, model: Any?): Any? {
    return when (model) {
        null -> null
        is File -> model
        is String -> {
            val trimmed = model.trim()
            if (trimmed.isEmpty()) {
                null
            } else if (
                trimmed.startsWith("http://") ||
                trimmed.startsWith("https://") ||
                trimmed.startsWith("content://")
            ) {
                trimmed
            } else {
                val file = File(trimmed)
                if (file.isFile) file else container.prefs.resolveUrl(trimmed)
            }
        }
        else -> model
    }
}

// ---------------------------------------------------------------------------
// Avatars / images / chips
// ---------------------------------------------------------------------------
private val AVATAR_COLORS = listOf(
    Color(0xFF6FB1FC),
    Color(0xFF7BC8A4),
    Color(0xFFF7A072),
    Color(0xFFB39DDB),
    Color(0xFFF48FB1),
    Color(0xFF80CBC4),
    Color(0xFF90A4AE),
    Color(0xFFFFB74D),
    Color(0xFF9575CD),
    Color(0xFF4DB6AC)
)

private fun avatarColorFor(displayName: String): Color {
    val normalized = displayName.trim().ifEmpty { "?" }
    val index = ((normalized.hashCode() % AVATAR_COLORS.size) + AVATAR_COLORS.size) %
        AVATAR_COLORS.size
    return AVATAR_COLORS[index]
}

@Composable
fun UserAvatar(
    url: String?,
    displayName: String,
    size: Dp = 44.dp,
    online: Boolean = false,
    modifier: Modifier = Modifier
) {
    val container = currentAppContainer()
    val context = LocalContext.current
    val trimmedUrl = url?.trim().orEmpty()
    var failed by remember(trimmedUrl) { mutableStateOf(false) }
    val backgroundColor = remember(displayName) { avatarColorFor(displayName) }
    val initial = remember(displayName) {
        displayName.trim().take(1).uppercase(Locale.getDefault()).ifEmpty { "?" }
    }
    Box(modifier = modifier.size(size), contentAlignment = Alignment.Center) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .clip(CircleShape)
                .background(backgroundColor),
            contentAlignment = Alignment.Center
        ) {
            Text(
                text = initial,
                color = Color.White,
                fontWeight = FontWeight.SemiBold,
                fontSize = (size.value * 0.42f).sp,
                maxLines = 1
            )
            if (trimmedUrl.isNotEmpty() && !failed) {
                val model = resolveImageModel(container, trimmedUrl)
                if (model != null) {
                    AsyncImage(
                        model = ImageRequest.Builder(context)
                            .data(model)
                            .crossfade(true)
                            .build(),
                        imageLoader = container.imageLoader,
                        contentDescription = displayName,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier
                            .fillMaxSize()
                            .clip(CircleShape),
                        onError = { failed = true }
                    )
                }
            }
        }
        if (online) {
            val dotSize = (size * 0.28f).coerceIn(9.dp, 18.dp)
            val dotInset = if (size >= 72.dp) 3.dp else 0.dp
            Box(
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .padding(end = dotInset, bottom = dotInset)
                    .size(dotSize)
                    .clip(CircleShape)
                    .background(OnlineGreen)
                    .border(
                        width = maxOf(1.5.dp, dotSize * 0.14f),
                        color = MaterialTheme.colorScheme.surface,
                        shape = CircleShape
                    )
            )
        }
    }
}

@Composable
fun GroupAvatar(
    members: List<ConversationMember>,
    title: String,
    size: Dp = 48.dp,
    modifier: Modifier = Modifier
) {
    val shown = members.take(4)
    Box(
        modifier = modifier
            .size(size)
            .clip(CircleShape)
            .background(MaterialTheme.colorScheme.surfaceVariant),
        contentAlignment = Alignment.Center
    ) {
        if (shown.isEmpty()) {
            Text(
                text = title.trim().take(1).ifEmpty { stringResource(R.string.component_group) },
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                fontWeight = FontWeight.SemiBold,
                fontSize = (size.value * 0.4f).sp
            )
        } else if (shown.size == 1) {
            val only = shown.first()
            UserAvatar(
                url = only.profile.avatarUrl,
                displayName = only.profile.displayName.ifBlank { title },
                size = size
            )
        } else {
            val cellSize = size / 2
            Column(modifier = Modifier.fillMaxSize()) {
                Row(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    GroupAvatarCell(shown.getOrNull(0), cellSize, title)
                    GroupAvatarCell(shown.getOrNull(1), cellSize, title)
                }
                Row(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    GroupAvatarCell(shown.getOrNull(2), cellSize, title)
                    GroupAvatarCell(shown.getOrNull(3), cellSize, title)
                }
            }
        }
    }
}

@Composable
private fun androidx.compose.foundation.layout.RowScope.GroupAvatarCell(
    member: ConversationMember?,
    cellSize: Dp,
    fallbackTitle: String
) {
    Box(
        modifier = Modifier
            .weight(1f)
            .fillMaxHeight(),
        contentAlignment = Alignment.Center
    ) {
        if (member != null) {
            UserAvatar(
                url = member.profile.avatarUrl,
                displayName = member.profile.displayName.ifBlank { fallbackTitle },
                size = cellSize
            )
        }
    }
}

@Composable
fun AuthImage(
    model: Any?,
    contentDescription: String?,
    modifier: Modifier = Modifier,
    contentScale: ContentScale = ContentScale.Crop,
    shape: Shape = RoundedCornerShape(8.dp),
    onClick: (() -> Unit)? = null
) {
    val container = currentAppContainer()
    val context = LocalContext.current
    val resolved = remember(model, container.prefs.serverUrl) {
        resolveImageModel(container, model)
    }
    var failed by remember(resolved) { mutableStateOf(false) }
    val clickModifier = if (onClick != null) Modifier.clickable { onClick() } else Modifier
    Box(
        modifier = modifier
            .clip(shape)
            .then(clickModifier)
            .background(MaterialTheme.colorScheme.surfaceVariant),
        contentAlignment = Alignment.Center
    ) {
        if (resolved != null && !failed) {
            AsyncImage(
                model = ImageRequest.Builder(context)
                    .data(resolved)
                    .crossfade(true)
                    .build(),
                imageLoader = container.imageLoader,
                contentDescription = contentDescription,
                contentScale = contentScale,
                modifier = Modifier.fillMaxSize(),
                onError = { failed = true }
            )
        } else {
            Icon(
                imageVector = Icons.Filled.Image,
                contentDescription = contentDescription,
                tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.55f),
                modifier = Modifier.size(28.dp)
            )
        }
    }
}

@Composable
fun TagChip(
    text: String,
    modifier: Modifier = Modifier,
    selected: Boolean = false,
    onClick: (() -> Unit)? = null
) {
    val containerColor = if (selected) {
        MaterialTheme.colorScheme.primary
    } else {
        MaterialTheme.colorScheme.surfaceVariant
    }
    val contentColor = if (selected) {
        MaterialTheme.colorScheme.onPrimary
    } else {
        MaterialTheme.colorScheme.onSurfaceVariant
    }
    Surface(
        shape = RoundedCornerShape(50),
        color = containerColor,
        modifier = modifier
    ) {
        Box(
            modifier = Modifier
                .then(if (onClick != null) Modifier.clickable { onClick() } else Modifier)
                .padding(horizontal = 10.dp, vertical = 4.dp),
            contentAlignment = Alignment.Center
        ) {
            Text(
                text = text,
                style = MaterialTheme.typography.labelMedium,
                color = contentColor,
                maxLines = 1
            )
        }
    }
}

@Composable
fun BotStatusPill(
    emoji: String,
    text: String,
    modifier: Modifier = Modifier
) {
    val label = formatBotStatusLabel(emoji, text)
    if (label.isBlank()) return
    Surface(
        shape = RoundedCornerShape(50),
        color = MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.75f),
        modifier = modifier
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onPrimaryContainer,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp)
        )
    }
}

@Composable
fun CompactInputField(
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    placeholder: String? = null,
    leadingIcon: (@Composable () -> Unit)? = null,
    trailingIcon: (@Composable () -> Unit)? = null,
    singleLine: Boolean = true,
    minLines: Int = 1,
    maxLines: Int = if (singleLine) 1 else 4,
    enabled: Boolean = true,
    keyboardOptions: KeyboardOptions = KeyboardOptions.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    textStyle: TextStyle? = null,
    onFocus: (() -> Unit)? = null
) {
    var focused by remember { mutableStateOf(false) }
    val resolvedTextStyle = (
        textStyle ?: MaterialTheme.typography.bodyMedium
    ).copy(color = MaterialTheme.colorScheme.onSurface)
    val borderColor = if (focused) {
        MaterialTheme.colorScheme.primary
    } else {
        MaterialTheme.colorScheme.outlineVariant
    }
    val safeMinLines = minLines.coerceAtLeast(1)
    val safeMaxLines = maxLines.coerceAtLeast(safeMinLines)
    Surface(
        shape = RoundedCornerShape(20.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
        border = BorderStroke(1.dp, borderColor),
        modifier = modifier
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 40.dp)
                .padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            if (leadingIcon != null) {
                leadingIcon()
                Spacer(Modifier.width(6.dp))
            }
            Box(
                modifier = Modifier.weight(1f),
                contentAlignment = Alignment.CenterStart
            ) {
                if (value.isEmpty() && !placeholder.isNullOrEmpty()) {
                    Text(
                        text = placeholder,
                        style = resolvedTextStyle.copy(
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        ),
                        maxLines = 1
                    )
                }
                BasicTextField(
                    value = value,
                    onValueChange = onValueChange,
                    modifier = Modifier
                        .fillMaxWidth()
                        .onFocusChanged {
                            focused = it.isFocused
                            if (it.isFocused) onFocus?.invoke()
                        },
                    enabled = enabled,
                    textStyle = resolvedTextStyle,
                    keyboardOptions = keyboardOptions,
                    keyboardActions = keyboardActions,
                    singleLine = singleLine,
                    minLines = if (singleLine) 1 else safeMinLines,
                    maxLines = if (singleLine) 1 else safeMaxLines,
                    cursorBrush = SolidColor(MaterialTheme.colorScheme.primary)
                )
            }
            if (trailingIcon != null) {
                Spacer(Modifier.width(6.dp))
                trailingIcon()
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Fullscreen image viewer with multi-image pager / pinch zoom / pan + save
// ---------------------------------------------------------------------------
data class ViewerImageItem(
    val imageUrlOrLocalPath: String,
    val filename: String? = null
)

@Composable
fun FullscreenImageViewerDialog(
    imageUrlOrLocalPath: String,
    filename: String?,
    mediaRepository: MediaRepository,
    onDismiss: () -> Unit,
    onLocate: (() -> Unit)? = null,
    onCollectSticker: ((Int) -> Unit)? = null
) {
    FullscreenImageViewerDialog(
        images = listOf(ViewerImageItem(imageUrlOrLocalPath, filename)),
        initialIndex = 0,
        mediaRepository = mediaRepository,
        onDismiss = onDismiss,
        onLocate = onLocate?.let { callback -> { _: Int -> callback() } },
        onCollectSticker = onCollectSticker
    )
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun FullscreenImageViewerDialog(
    images: List<ViewerImageItem>,
    initialIndex: Int = 0,
    mediaRepository: MediaRepository,
    onDismiss: () -> Unit,
    onLocate: ((Int) -> Unit)? = null,
    onCollectSticker: ((Int) -> Unit)? = null
) {
    if (images.isEmpty()) return
    val container = currentAppContainer()
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val safeInitialIndex = initialIndex.coerceIn(0, images.lastIndex)
    val pagerState = rememberPagerState(
        initialPage = safeInitialIndex,
        pageCount = { images.size }
    )
    var scale by remember { mutableStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    var containerSize by remember { mutableStateOf(IntSize.Zero) }
    var saving by remember { mutableStateOf(false) }

    LaunchedEffect(pagerState.currentPage) {
        scale = 1f
        offset = Offset.Zero
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(
            usePlatformDefaultWidth = false,
            decorFitsSystemWindows = false
        )
    ) {
        val view = LocalView.current
        val dialogWindow = (view.parent as? DialogWindowProvider)?.window
        val activityWindow = remember(context) { context.findActivity()?.window }
        DisposableEffect(dialogWindow, activityWindow) {
            if (dialogWindow != null) {
                WindowCompat.setDecorFitsSystemWindows(dialogWindow, false)
                dialogWindow.setLayout(
                    WindowManager.LayoutParams.MATCH_PARENT,
                    WindowManager.LayoutParams.MATCH_PARENT
                )
                dialogWindow.setBackgroundDrawable(
                    ColorDrawable(android.graphics.Color.BLACK)
                )
                dialogWindow.setDimAmount(0f)
                dialogWindow.addFlags(
                    WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS
                )
                @Suppress("DEPRECATION")
                dialogWindow.clearFlags(
                    WindowManager.LayoutParams.FLAG_TRANSLUCENT_STATUS or
                        WindowManager.LayoutParams.FLAG_TRANSLUCENT_NAVIGATION
                )
                @Suppress("DEPRECATION")
                dialogWindow.statusBarColor = android.graphics.Color.TRANSPARENT
                @Suppress("DEPRECATION")
                dialogWindow.navigationBarColor = android.graphics.Color.TRANSPARENT
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    val lp = dialogWindow.attributes
                    lp.layoutInDisplayCutoutMode =
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                            WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS
                        } else {
                            WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                        }
                    dialogWindow.attributes = lp
                }
                val dialogController = WindowCompat.getInsetsController(
                    dialogWindow,
                    dialogWindow.decorView
                )
                dialogController.systemBarsBehavior =
                    WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                dialogController.hide(WindowInsetsCompat.Type.statusBars())
                dialogController.isAppearanceLightStatusBars = false
                dialogController.isAppearanceLightNavigationBars = false
            }
            if (activityWindow != null) {
                val activityController = WindowCompat.getInsetsController(
                    activityWindow,
                    activityWindow.decorView
                )
                activityController.systemBarsBehavior =
                    WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                activityController.hide(WindowInsetsCompat.Type.statusBars())
            }
            onDispose {
                if (dialogWindow != null) {
                    WindowCompat.getInsetsController(
                        dialogWindow,
                        dialogWindow.decorView
                    ).show(WindowInsetsCompat.Type.statusBars())
                }
                if (activityWindow != null) {
                    WindowCompat.getInsetsController(
                        activityWindow,
                        activityWindow.decorView
                    ).show(WindowInsetsCompat.Type.statusBars())
                }
            }
        }
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(Color.Black)
                .onSizeChanged { containerSize = it }
        ) {
            HorizontalPager(
                state = pagerState,
                userScrollEnabled = scale <= 1.02f,
                modifier = Modifier.fillMaxSize()
            ) { page ->
                val item = images.getOrNull(page) ?: return@HorizontalPager
                val resolved = remember(
                    item.imageUrlOrLocalPath,
                    container.prefs.serverUrl
                ) {
                    resolveImageModel(container, item.imageUrlOrLocalPath)
                }
                var failed by remember(item.imageUrlOrLocalPath) {
                    mutableStateOf(false)
                }
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .pointerInput(page) {
                            detectTapGestures(
                                onDoubleTap = {
                                    if (scale <= 1.05f) {
                                        scale = 2.5f
                                    } else {
                                        scale = 1f
                                    }
                                    offset = Offset.Zero
                                }
                            )
                        }
                        .pointerInput(page) {
                            awaitEachGesture {
                                awaitFirstDown(requireUnconsumed = false)
                                var hadMultiplePointers = false
                                while (true) {
                                    val event = awaitPointerEvent()
                                    if (event.changes.none { it.pressed }) break
                                    val pressedCount = event.changes.count {
                                        it.pressed
                                    }
                                    if (pressedCount >= 2) {
                                        hadMultiplePointers = true
                                        val zoom = event.calculateZoom()
                                        val pan = event.calculatePan()
                                        val newScale = (scale * zoom).coerceIn(1f, 5f)
                                        scale = newScale
                                        if (newScale <= 1f) {
                                            offset = Offset.Zero
                                        } else {
                                            val maxX =
                                                (containerSize.width * (newScale - 1f)) / 2f
                                            val maxY =
                                                (containerSize.height * (newScale - 1f)) / 2f
                                            offset = Offset(
                                                x = (offset.x + pan.x)
                                                    .coerceIn(-maxX, maxX),
                                                y = (offset.y + pan.y)
                                                    .coerceIn(-maxY, maxY)
                                            )
                                        }
                                        event.changes.forEach { change ->
                                            if (change.positionChanged()) {
                                                change.consume()
                                            }
                                        }
                                    } else if (
                                        hadMultiplePointers || scale > 1.02f
                                    ) {
                                        val change = event.changes.firstOrNull {
                                            it.pressed
                                        }
                                        if (change != null) {
                                            val delta = change.positionChange()
                                            val maxX =
                                                (containerSize.width * (scale - 1f)) / 2f
                                            val maxY =
                                                (containerSize.height * (scale - 1f)) / 2f
                                            offset = Offset(
                                                x = (offset.x + delta.x)
                                                    .coerceIn(-maxX, maxX),
                                                y = (offset.y + delta.y)
                                                    .coerceIn(-maxY, maxY)
                                            )
                                            if (
                                                scale > 1.02f &&
                                                delta != Offset.Zero
                                            ) {
                                                change.consume()
                                            }
                                        }
                                    }
                                }
                            }
                        },
                    contentAlignment = Alignment.Center
                ) {
                    if (resolved != null && !failed) {
                        AsyncImage(
                            model = ImageRequest.Builder(context)
                                .data(resolved)
                                .crossfade(true)
                                .build(),
                            imageLoader = container.imageLoader,
                            contentDescription = item.filename
                                ?: stringResource(R.string.component_fullscreen_image),
                            contentScale = ContentScale.Fit,
                            modifier = Modifier
                                .fillMaxSize()
                                .graphicsLayer {
                                    scaleX = scale
                                    scaleY = scale
                                    translationX = offset.x
                                    translationY = offset.y
                                },
                            onError = { failed = true }
                        )
                    } else {
                        Text(
                            text = stringResource(
                                if (failed) R.string.ui_image_load_failed
                                else R.string.ui_no_image
                            ),
                            color = Color.White.copy(alpha = 0.8f),
                            style = MaterialTheme.typography.bodyLarge
                        )
                    }
                }
            }

            IconButton(
                onClick = onDismiss,
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .displayCutoutPadding()
                    .statusBarsPadding()
                    .padding(top = 16.dp, end = 16.dp)
                    .clip(CircleShape)
                    .background(Color.Black.copy(alpha = 0.45f))
            ) {
                Icon(
                    imageVector = Icons.Filled.Close,
                    contentDescription = stringResource(R.string.common_close),
                    tint = Color.White
                )
            }

            if (images.size > 1) {
                Surface(
                    shape = RoundedCornerShape(50),
                    color = Color.Black.copy(alpha = 0.45f),
                    modifier = Modifier
                        .align(Alignment.TopCenter)
                        .displayCutoutPadding()
                        .statusBarsPadding()
                        .padding(top = 20.dp)
                ) {
                    Text(
                        text = (pagerState.currentPage + 1).toString() +
                            " / " +
                            images.size.toString(),
                        color = Color.White,
                        style = MaterialTheme.typography.labelMedium,
                        modifier = Modifier.padding(
                            horizontal = 12.dp,
                            vertical = 5.dp
                        )
                    )
                }
            }

            Row(
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .navigationBarsPadding()
                    .padding(end = 20.dp, bottom = 36.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                if (onLocate != null) {
                    Box(
                        modifier = Modifier
                            .size(44.dp)
                            .clip(CircleShape)
                            .background(Color.Black.copy(alpha = 0.45f))
                            .clickable {
                                onLocate(pagerState.currentPage)
                            },
                        contentAlignment = Alignment.Center
                    ) {
                        Icon(
                            imageVector = Icons.Filled.Search,
                            contentDescription = stringResource(
                                R.string.component_locate_chat
                            ),
                            tint = Color.White,
                            modifier = Modifier.size(22.dp)
                        )
                    }
                }
                if (onCollectSticker != null) {
                    Box(
                        modifier = Modifier
                            .size(44.dp)
                            .clip(CircleShape)
                            .background(Color.Black.copy(alpha = 0.45f))
                            .clickable {
                                onCollectSticker(pagerState.currentPage)
                            },
                        contentAlignment = Alignment.Center
                    ) {
                        Icon(
                            imageVector = Icons.Filled.StarBorder,
                            contentDescription = stringResource(
                                R.string.cat_emoji_collect_action
                            ),
                            tint = Color.White,
                            modifier = Modifier.size(22.dp)
                        )
                    }
                }
                Box(
                    modifier = Modifier
                        .size(44.dp)
                        .clip(CircleShape)
                        .background(Color.Black.copy(alpha = 0.45f))
                        .clickable(enabled = !saving) {
                            if (saving) return@clickable
                            val item = images.getOrNull(
                                pagerState.currentPage.coerceIn(
                                    0,
                                    images.lastIndex
                                )
                            ) ?: return@clickable
                            saving = true
                            scope.launch {
                                val saved = withContext(Dispatchers.IO) {
                                    mediaRepository.saveImageToGallery(
                                        item.imageUrlOrLocalPath,
                                        item.filename
                                    )
                                }
                                saving = false
                                if (saved != null) {
                                    showToast(
                                        context,
                                        context.getString(
                                            R.string.ui_saved_gallery
                                        )
                                    )
                                } else {
                                    showToast(
                                        context,
                                        context.getString(
                                            R.string.ui_save_failed
                                        )
                                    )
                                }
                            }
                        },
                    contentAlignment = Alignment.Center
                ) {
                    if (saving) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(22.dp),
                            strokeWidth = 2.dp,
                            color = Color.White
                        )
                    } else {
                        Icon(
                            imageVector = Icons.Filled.Download,
                            contentDescription = stringResource(
                                R.string.ui_save_gallery
                            ),
                            tint = Color.White,
                            modifier = Modifier.size(22.dp)
                        )
                    }
                }
            }
        }
    }
}

private tailrec fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}
