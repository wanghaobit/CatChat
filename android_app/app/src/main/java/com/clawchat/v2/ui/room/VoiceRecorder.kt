package com.clawchat.v2.ui.room

import android.content.Context
import android.media.MediaRecorder
import android.os.Build
import android.os.SystemClock
import java.io.File
import java.util.UUID

class VoiceRecorder(context: Context) {
    private val appContext = context.applicationContext
    private var recorder: MediaRecorder? = null
    private var outputFile: File? = null
    private var startedAt: Long = 0L

    @Suppress("DEPRECATION")
    private fun newRecorder(): MediaRecorder =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            MediaRecorder(appContext)
        } else {
            MediaRecorder()
        }

    fun start(): File? {
        cancel()
        val dir = File(appContext.cacheDir, "outgoing")
        if (!dir.exists() && !dir.mkdirs()) return null
        val file = File(dir, "voice_${UUID.randomUUID()}.m4a")
        val rec = newRecorder()
        return try {
            rec.setAudioSource(MediaRecorder.AudioSource.MIC)
            rec.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            rec.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            rec.setAudioEncodingBitRate(64_000)
            rec.setAudioSamplingRate(44_100)
            rec.setOutputFile(file.absolutePath)
            rec.prepare()
            rec.start()
            recorder = rec
            outputFile = file
            startedAt = SystemClock.elapsedRealtime()
            file
        } catch (_: Exception) {
            runCatching { rec.release() }
            runCatching { file.delete() }
            recorder = null
            outputFile = null
            null
        }
    }

    fun stop(): Pair<File, Long>? {
        val rec = recorder ?: return null
        val file = outputFile
        val elapsed = SystemClock.elapsedRealtime() - startedAt
        return try {
            rec.stop()
            rec.release()
            recorder = null
            outputFile = null
            if (file != null && file.exists() && file.length() > 0L) {
                file to elapsed
            } else {
                runCatching { file?.delete() }
                null
            }
        } catch (_: Exception) {
            runCatching { rec.release() }
            recorder = null
            outputFile = null
            runCatching { file?.delete() }
            null
        }
    }

    fun cancel() {
        val rec = recorder
        recorder = null
        val file = outputFile
        outputFile = null
        if (rec != null) {
            runCatching { rec.stop() }
            runCatching { rec.release() }
        }
        runCatching { file?.delete() }
    }
}
