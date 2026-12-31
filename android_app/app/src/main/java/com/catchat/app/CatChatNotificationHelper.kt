package com.catchat.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import com.catchat.app.data.local.MessageEntity

object CatChatNotificationHelper {
    const val CHANNEL_MESSAGES = "catchat_messages"
    const val CHANNEL_KEEPALIVE = "catchat_keepalive"
    const val EXTRA_CONVERSATION_ID = "conversationId"
    const val KEEPALIVE_NOTIFICATION_ID = 1001

    fun notificationIdForConversation(conversationId: String): Int =
        2000 + (conversationId.hashCode() and 0x0fffffff)

    fun cancelForConversation(
        context: Context,
        conversationId: String
    ) {
        val manager = context.getSystemService(NotificationManager::class.java)
            ?: return
        manager.cancel(notificationIdForConversation(conversationId))
    }

    fun ensureChannels(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
            ?: return
        val messages = NotificationChannel(
            CHANNEL_MESSAGES,
            context.getString(R.string.notif_channel_messages_name),
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = context.getString(R.string.notif_channel_messages_desc)
        }
        val keepalive = NotificationChannel(
            CHANNEL_KEEPALIVE,
            context.getString(R.string.notif_channel_keepalive_name),
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = context.getString(R.string.notif_channel_keepalive_desc)
            setSound(null, null)
            enableVibration(false)
        }
        manager.createNotificationChannel(messages)
        manager.createNotificationChannel(keepalive)
    }

    private fun previewFor(context: Context, message: MessageEntity): String {
        val text = message.text?.trim().orEmpty()
        return when (message.messageType) {
            "image" -> if (text.isNotEmpty()) text else context.getString(R.string.notif_preview_image)
            "file" -> context.getString(R.string.notif_preview_file)
            "audio" -> context.getString(R.string.notif_preview_audio)
            else -> text.ifEmpty { context.getString(R.string.notif_preview_new) }
        }
    }

    fun showMessageNotification(
        context: Context,
        message: MessageEntity,
        conversationTitle: String?
    ): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return false
        }
        if (message.deletedOnServer) return false
        ensureChannels(context)
        val senderName = message.senderName.ifBlank { context.getString(R.string.notif_sender_friend) }
        val title = conversationTitle
            ?.takeIf { it.isNotBlank() && it != senderName }
            ?: senderName
        val preview = previewFor(context, message)
        val contentText = if (title == senderName) {
            preview
        } else {
            "$senderName: $preview"
        }
        val intent = Intent(context, MainActivity::class.java).apply {
            putExtra(EXTRA_CONVERSATION_ID, message.conversationId)
            addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        }
        val pendingIntent = PendingIntent.getActivity(
            context,
            message.conversationId.hashCode(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notification = Notification.Builder(context, CHANNEL_MESSAGES)
            .setSmallIcon(R.drawable.ic_stat_catchat)
            .setContentTitle(title)
            .setContentText(contentText)
            .setStyle(Notification.BigTextStyle().bigText(contentText))
            .setAutoCancel(true)
            .setContentIntent(pendingIntent)
            .build()
        val manager = context.getSystemService(NotificationManager::class.java)
            ?: return false
        val notificationId = notificationIdForConversation(
            message.conversationId.ifBlank { message.id }
        )
        manager.notify(notificationId, notification)
        return true
    }

    fun buildKeepaliveNotification(context: Context): Notification {
        ensureChannels(context)
        val intent = Intent(context, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        }
        val pendingIntent = PendingIntent.getActivity(
            context,
            0,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(context, CHANNEL_KEEPALIVE)
            .setSmallIcon(R.drawable.ic_stat_catchat)
            .setContentTitle(context.getString(R.string.notif_keepalive_title))
            .setContentText(context.getString(R.string.notif_keepalive_text))
            .setOngoing(true)
            .setContentIntent(pendingIntent)
            .build()
    }

    fun keepaliveNotificationId(): Int = KEEPALIVE_NOTIFICATION_ID
}

fun notificationIdForConversation(conversationId: String): Int =
    CatChatNotificationHelper.notificationIdForConversation(conversationId)
