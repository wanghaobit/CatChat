package com.clawchat.v2.data.local

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase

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
abstract class ClawChatDatabase : RoomDatabase() {
    abstract fun chatDao(): ChatDao
    abstract fun feedDao(): FeedDao

    companion object {
        private const val DB_NAME = "clawchat_v2.db"

        @Volatile
        private var INSTANCE: ClawChatDatabase? = null

        fun getInstance(context: Context): ClawChatDatabase {
            return INSTANCE ?: synchronized(this) {
                INSTANCE ?: Room.databaseBuilder(
                    context.applicationContext,
                    ClawChatDatabase::class.java,
                    DB_NAME
                ).build().also { INSTANCE = it }
            }
        }

        /** Test/utility hook for a named database file. */
        fun create(context: Context, name: String = DB_NAME): ClawChatDatabase {
            return Room.databaseBuilder(
                context.applicationContext,
                ClawChatDatabase::class.java,
                name
            ).build()
        }
    }
}
