package com.catchat.app.data.local

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase
import java.io.File
import java.io.IOException

@Database(
    entities = [
        ConversationEntity::class,
        MessageEntity::class,
        BotEntity::class,
        UserEntity::class,
        FeedPostEntity::class,
        FeedReplyEntity::class
    ],
    version = 1,
    exportSchema = false
)
abstract class CatChatDatabase : RoomDatabase() {
    abstract fun chatDao(): ChatDao
    abstract fun feedDao(): FeedDao

    companion object {
        const val DB_NAME = "catchat.db"
        const val LEGACY_DB_NAME = "clawchat_v2.db"

        @Volatile
        private var INSTANCE: CatChatDatabase? = null

        fun getInstance(context: Context): CatChatDatabase {
            return INSTANCE ?: synchronized(this) {
                INSTANCE ?: run {
                    val appContext = context.applicationContext
                    migrateLegacyDatabaseIfNeeded(appContext)
                    Room.databaseBuilder(
                        appContext,
                        CatChatDatabase::class.java,
                        DB_NAME
                    ).build().also { INSTANCE = it }
                }
            }
        }

        /** Test/utility hook for a named database file. */
        fun create(context: Context, name: String = DB_NAME): CatChatDatabase {
            val appContext = context.applicationContext
            if (name == DB_NAME) {
                migrateLegacyDatabaseIfNeeded(appContext)
            }
            return Room.databaseBuilder(
                appContext,
                CatChatDatabase::class.java,
                name
            ).build()
        }

        private fun migrateLegacyDatabaseIfNeeded(context: Context) {
            val target = context.getDatabasePath(DB_NAME)
            if (target.exists()) return
            val legacy = context.getDatabasePath(LEGACY_DB_NAME)
            if (!legacy.exists()) return
            target.parentFile?.mkdirs()
            val suffixes = listOf("", "-wal", "-shm")
            try {
                for (suffix in suffixes) {
                    val source = if (suffix.isEmpty()) {
                        legacy
                    } else {
                        File(legacy.path + suffix)
                    }
                    if (!source.isFile) continue
                    val destination = if (suffix.isEmpty()) {
                        target
                    } else {
                        File(target.path + suffix)
                    }
                    source.copyTo(destination, overwrite = true)
                }
            } catch (_: IOException) {
                for (suffix in suffixes) {
                    val destination = if (suffix.isEmpty()) {
                        target
                    } else {
                        File(target.path + suffix)
                    }
                    if (destination.exists()) {
                        destination.delete()
                    }
                }
            }
        }
    }
}
