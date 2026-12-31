package com.catchat.app.ui.room
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.FileDownload
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.remote.guessMimeType
import com.catchat.app.data.repo.MediaFileNames
import com.catchat.app.data.repo.openFileWithSystem
import com.catchat.app.ui.common.AudioPlayerController
import com.catchat.app.ui.common.currentAppContainer
import com.catchat.app.ui.common.formatByteSize
import com.catchat.app.ui.common.parseSingleAttachment
import com.catchat.app.ui.common.showToast
import java.io.File
import java.util.Locale
import kotlinx.coroutines.launch

private fun formatAudioDuration(durationMs: Long): String {
    val totalSeconds = (durationMs / 1000L).coerceAtLeast(1L)
    val minutes = totalSeconds / 60L
    val seconds = totalSeconds % 60L
    return String.format(Locale.US, "%d:%02d", minutes, seconds)
}

@Composable
fun FileMessageCard(
    message: MessageEntity,
    contentColor: Color
) {
    val context = LocalContext.current
    val container = currentAppContainer()
    val scope = rememberCoroutineScope()
    val attachment = remember(message.attachmentJson) {
        parseSingleAttachment(message.attachmentJson)
    }
    val fileName = attachment?.filename?.takeIf { it.isNotBlank() }
        ?: context.getString(R.string.media_file)
    val sizeBytes = attachment?.sizeBytes ?: 0L
    val mimeType = attachment?.mimeType?.takeIf { it.isNotBlank() }
        ?: guessMimeType(fileName)
    val extension = MediaFileNames.extensionOf(fileName)
        .ifBlank { "FILE" }
        .uppercase(Locale.getDefault())
        .take(4)
    var downloading by remember(message.id) { mutableStateOf(false) }

    fun openFile() {
        if (downloading) return
        scope.launch {
            val localPath = message.localMediaPath
                ?.takeIf { it.isNotBlank() }
                ?.let { File(it).takeIf { file -> file.isFile } }
            if (localPath != null) {
                openFileWithSystem(context, localPath, mimeType, container.prefs)
                return@launch
            }
            val uploadId = attachment?.id.orEmpty()
            if (uploadId.isBlank()) {
                showToast(context, context.getString(R.string.media_file_not_ready))
                return@launch
            }
            downloading = true
            val file = container.mediaRepository.downloadFileToCache(
                uploadId,
                fileName
            )
            downloading = false
            if (file != null) {
                openFileWithSystem(context, file, mimeType, container.prefs)
            } else {
                showToast(context, context.getString(R.string.media_file_failed))
            }
        }
    }

    Row(
        modifier = Modifier
            .clip(RoundedCornerShape(10.dp))
            .background(
                if (contentColor == Color.White) {
                    Color.White.copy(alpha = 0.14f)
                } else {
                    MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f)
                }
            )
            .clickable { openFile() }
            .width(230.dp)
            .padding(8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Box(
            modifier = Modifier
                .size(40.dp)
                .clip(RoundedCornerShape(9.dp))
                .background(contentColor.copy(alpha = 0.18f)),
            contentAlignment = Alignment.Center
        ) {
            Text(
                text = extension,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.Bold,
                color = contentColor
            )
        }
        Spacer(Modifier.width(10.dp))
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = fileName,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
                color = contentColor,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Text(
                text = formatByteSize(sizeBytes),
                style = MaterialTheme.typography.labelSmall,
                color = contentColor.copy(alpha = 0.75f)
            )
        }
        Spacer(Modifier.width(8.dp))
        if (downloading) {
            CircularProgressIndicator(
                modifier = Modifier.size(18.dp),
                strokeWidth = 2.dp,
                color = contentColor
            )
        } else {
            Icon(
                imageVector = Icons.Filled.FileDownload,
                contentDescription = context.getString(R.string.media_download_open),
                tint = contentColor.copy(alpha = 0.85f),
                modifier = Modifier.size(20.dp)
            )
        }
    }
}

@Composable
fun AudioMessageBubble(
    message: MessageEntity,
    contentColor: Color
) {
    val context = LocalContext.current
    val container = currentAppContainer()
    val scope = rememberCoroutineScope()
    val attachment = remember(message.attachmentJson) {
        parseSingleAttachment(message.attachmentJson)
    }
    val durationMs = message.text?.trim()?.toLongOrNull() ?: 0L
    val playingId by AudioPlayerController.playingId.collectAsState()
    val progress by AudioPlayerController.progress.collectAsState()
    val isPlaying = playingId == message.id
    var downloading by remember(message.id) { mutableStateOf(false) }
    var localPath by remember(message.id, message.localMediaPath) {
        mutableStateOf(
            message.localMediaPath
                ?.takeIf { it.isNotBlank() }
                ?.takeIf { File(it).isFile }
        )
    }

    DisposableEffect(message.id) {
        onDispose {
            AudioPlayerController.stopFor(message.id)
        }
    }

    fun togglePlayback() {
        if (downloading) return
        scope.launch {
            var path = localPath
            if (path == null) {
                val uploadId = attachment?.id.orEmpty()
                if (uploadId.isBlank()) {
                    showToast(context, context.getString(R.string.media_voice_not_ready))
                    return@launch
                }
                downloading = true
                val file = container.mediaRepository.downloadFileToCache(
                    uploadId,
                    attachment?.filename?.ifBlank { "voice_$uploadId.m4a" }
                        ?: "voice_$uploadId.m4a"
                )
                downloading = false
                if (file == null) {
                    showToast(context, context.getString(R.string.media_voice_failed))
                    return@launch
                }
                localPath = file.absolutePath
                path = file.absolutePath
            }
            val ok = AudioPlayerController.toggle(message.id, File(path!!))
            if (!ok) {
                showToast(context, context.getString(R.string.media_voice_play_failed))
            }
        }
    }

    Column(modifier = Modifier.width(210.dp)) {
        Row(
            modifier = Modifier
                .clip(RoundedCornerShape(10.dp))
                .clickable { togglePlayback() }
                .padding(vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(
                modifier = Modifier
                    .size(34.dp)
                    .clip(RoundedCornerShape(50))
                    .background(contentColor.copy(alpha = 0.18f)),
                contentAlignment = Alignment.Center
            ) {
                if (downloading) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(16.dp),
                        strokeWidth = 2.dp,
                        color = contentColor
                    )
                } else {
                    Icon(
                        imageVector = if (isPlaying) {
                            Icons.Filled.Pause
                        } else {
                            Icons.Filled.PlayArrow
                        },
                        contentDescription = stringResource(if (isPlaying) R.string.media_voice_pause else R.string.media_voice_play),
                        tint = contentColor,
                        modifier = Modifier.size(20.dp)
                    )
                }
            }
            Spacer(Modifier.width(8.dp))
            Icon(
                imageVector = Icons.Filled.GraphicEq,
                contentDescription = null,
                tint = contentColor.copy(alpha = 0.8f),
                modifier = Modifier.size(22.dp)
            )
            Spacer(Modifier.width(8.dp))
            Text(
                text = formatAudioDuration(durationMs),
                style = MaterialTheme.typography.bodyMedium,
                color = contentColor,
                modifier = Modifier.weight(1f)
            )
        }
        LinearProgressIndicator(
            progress = { if (isPlaying) progress else 0f },
            modifier = Modifier
                .width(200.dp)
                .clip(RoundedCornerShape(50)),
            color = contentColor,
            trackColor = contentColor.copy(alpha = 0.2f)
        )
    }
}
