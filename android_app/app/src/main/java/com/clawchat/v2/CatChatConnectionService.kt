package com.clawchat.v2

import android.app.Service
import android.content.Context
import android.content.Intent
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
        startForeground(
            CatChatNotificationHelper.keepaliveNotificationId(),
            CatChatNotificationHelper.buildKeepaliveNotification(this)
        )
        val prefs = SessionPrefs(this)
        if (!prefs.isLoggedIn() || !prefs.keepaliveEnabled) {
            stopSelf()
            return START_NOT_STICKY
        }
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        fun start(context: Context) {
            val appContext = context.applicationContext
            CatChatNotificationHelper.ensureChannels(appContext)
            appContext.startForegroundService(
                Intent(appContext, CatChatConnectionService::class.java)
            )
        }

        fun stop(context: Context) {
            val appContext = context.applicationContext
            appContext.stopService(
                Intent(appContext, CatChatConnectionService::class.java)
            )
        }
    }
}
