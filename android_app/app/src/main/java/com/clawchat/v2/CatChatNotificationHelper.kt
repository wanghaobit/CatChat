package com.clawchat.v2

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import com.clawchat.v2.data.local.MessageEntity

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
            "CatChat 消息通知",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "收到好友或 Bot 新消息时的系统通知"
        }
        val keepalive = NotificationChannel(
            CHANNEL_KEEPALIVE,
            "CatChat 后台保活",
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = "后台常驻连接保活通知"
            setSound(null, null)
            enableVibration(false)
        }
        manager.createNotificationChannel(messages)
        manager.createNotificationChannel(keepalive)
    }

    private fun previewFor(message: MessageEntity): String {
        val text = message.text?.trim().orEmpty()
        return when (message.messageType) {
            "image" -> if (text.isNotEmpty()) text else "[图片]"
            "file" -> "[文件]"
            "audio" -> "[语音]"
            else -> text.ifEmpty { "[新消息]" }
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
        val senderName = message.senderName.ifBlank { "好友" }
        val title = conversationTitle
            ?.takeIf { it.isNotBlank() && it != senderName }
            ?: senderName
        val preview = previewFor(message)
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
            .setContentTitle("CatChat 后台保持连接")
            .setContentText("保持与好友和 Bot 的实时消息连接")
            .setOngoing(true)
            .setContentIntent(pendingIntent)
            .build()
    }

    fun keepaliveNotificationId(): Int = KEEPALIVE_NOTIFICATION_ID
}

fun notificationIdForConversation(conversationId: String): Int =
    CatChatNotificationHelper.notificationIdForConversation(conversationId)
