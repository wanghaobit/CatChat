package com.catchat.app.ui.common

import android.media.MediaPlayer
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** Singleton audio playback controller ensuring only one voice message plays. */
object AudioPlayerController {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var player: MediaPlayer? = null
    private var progressJob: Job? = null
    private val _playingId = MutableStateFlow<String?>(null)
    val playingId: StateFlow<String?> = _playingId.asStateFlow()
    private val _progress = MutableStateFlow(0f)
    val progress: StateFlow<Float> = _progress.asStateFlow()

    fun toggle(messageId: String, file: File): Boolean {
        if (_playingId.value == messageId) {
            stop()
            return true
        }
        if (!file.isFile) return false
        stop()
        return try {
            val mp = MediaPlayer()
            mp.setDataSource(file.absolutePath)
            mp.prepare()
            mp.setOnCompletionListener { stop() }
            mp.setOnErrorListener { _, _, _ ->
                stop()
                true
            }
            mp.start()
            player = mp
            _playingId.value = messageId
            _progress.value = 0f
            progressJob = scope.launch {
                while (isActive && player === mp) {
                    val duration = runCatching { mp.duration }.getOrDefault(0)
                    if (duration > 0) {
                        _progress.value = (
                            mp.currentPosition.toFloat() / duration.toFloat()
                        ).coerceIn(0f, 1f)
                    }
                    delay(100L)
                }
            }
            true
        } catch (_: Exception) {
            stop()
            false
        }
    }

    fun stopFor(messageId: String) {
        if (_playingId.value == messageId) stop()
    }

    fun stop() {
        progressJob?.cancel()
        progressJob = null
        val current = player
        player = null
        if (current != null) {
            runCatching { current.stop() }
            runCatching { current.release() }
        }
        _playingId.value = null
        _progress.value = 0f
    }
}
