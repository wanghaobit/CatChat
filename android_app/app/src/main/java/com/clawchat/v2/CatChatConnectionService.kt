package com.clawchat.v2

import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import com.clawchat.v2.data.remote.SessionPrefs

class CatChatConnectionService : Service() {
    override fun onCreate() {
        super.onCreate()
        CatChatNotificationHelper.ensureChannels(this)
    }

    override fun onStartCommand(
        intent: Intent?,
        flags: Int,
        startId: Int
    ): Int {
        val notification = CatChatNotificationHelper.buildKeepaliveNotification(this)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                CatChatNotificationHelper.KEEPALIVE_NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            )
        } else {
            startForeground(
                CatChatNotificationHelper.KEEPALIVE_NOTIFICATION_ID,
                notification
            )
        }
        val prefs = SessionPrefs(this)
        if (!prefs.isLoggedIn() || !prefs.keepaliveEnabled) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        fun start(context: Context) {
            val appContext = context.applicationContext
            runCatching {
                CatChatNotificationHelper.ensureChannels(appContext)
                appContext.startForegroundService(
                    Intent(appContext, CatChatConnectionService::class.java)
                )
            }
        }

        fun stop(context: Context) {
            val appContext = context.applicationContext
            appContext.stopService(
                Intent(appContext, CatChatConnectionService::class.java)
            )
        }
    }
}
