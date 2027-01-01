package com.catchat.app.data.local

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase
import java.io.File
import java.io.IOException

val MIGRATION_1_2_SQL: List<String> = listOf(
    "ALTER TABLE conversations ADD COLUMN draftText TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE conversations ADD COLUMN draftUpdatedAt INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE messages ADD COLUMN cardJson TEXT",
    "ALTER TABLE bots ADD COLUMN statusEmoji TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE bots ADD COLUMN statusText TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE bots ADD COLUMN statusUpdatedAt INTEGER"
)

val MIGRATION_1_2: Migration = object : Migration(1, 2) {
    override fun migrate(db: SupportSQLiteDatabase) {
        for (statement in MIGRATION_1_2_SQL) {
            db.execSQL(statement)
        }
    }
}

val MIGRATION_2_3_SQL: List<String> = listOf(
    "ALTER TABLE conversations ADD COLUMN kind TEXT NOT NULL DEFAULT 'normal'",
    "ALTER TABLE conversations ADD COLUMN worldPlaceId TEXT",
    "ALTER TABLE conversations ADD COLUMN archivedAt INTEGER"
)

val MIGRATION_2_3: Migration = object : Migration(2, 3) {
    override fun migrate(db: SupportSQLiteDatabase) {
        for (statement in MIGRATION_2_3_SQL) {
            db.execSQL(statement)
        }
    }
}

val MIGRATION_3_4_SQL: List<String> = listOf(
    "ALTER TABLE conversations ADD COLUMN syncedMinCreatedAt INTEGER",
    "ALTER TABLE conversations ADD COLUMN syncedMinMessageId TEXT",
    "ALTER TABLE conversations ADD COLUMN syncedMaxCreatedAt INTEGER",
    "ALTER TABLE conversations ADD COLUMN syncedMaxMessageId TEXT"
)

val MIGRATION_3_4: Migration = object : Migration(3, 4) {
    override fun migrate(db: SupportSQLiteDatabase) {
        for (statement in MIGRATION_3_4_SQL) {
            db.execSQL(statement)
        }
    }
}

@Database(
    entities = [
        ConversationEntity::class,
        MessageEntity::class,
        BotEntity::class,
        UserEntity::class,
        FeedPostEntity::class,
        FeedReplyEntity::class
    ],
    version = 4,
    exportSchema = false
)
abstract class CatChatDatabase : RoomDatabase() {
    abstract fun chatDao(): ChatDao
    abstract fun feedDao(): FeedDao

    companion object {
        const val DB_NAME = "catchat.db"
        const val LEGACY_DB_NAME = "clawchat_v2.db"
        const val DATABASE_VERSION = 4

        val MIGRATION_1_2: Migration = com.catchat.app.data.local.MIGRATION_1_2
        val MIGRATION_1_2_SQL: List<String> =
            com.catchat.app.data.local.MIGRATION_1_2_SQL
        val MIGRATION_2_3: Migration = com.catchat.app.data.local.MIGRATION_2_3
        val MIGRATION_2_3_SQL: List<String> =
            com.catchat.app.data.local.MIGRATION_2_3_SQL
        val MIGRATION_3_4: Migration = com.catchat.app.data.local.MIGRATION_3_4
        val MIGRATION_3_4_SQL: List<String> =
            com.catchat.app.data.local.MIGRATION_3_4_SQL

        @Volatile
        private var INSTANCE: CatChatDatabase? = null

        private fun buildDatabase(
            context: Context,
            name: String
        ): CatChatDatabase = Room.databaseBuilder(
            context,
            CatChatDatabase::class.java,
            name
        )
            .addMigrations(
                com.catchat.app.data.local.MIGRATION_1_2,
                com.catchat.app.data.local.MIGRATION_2_3,
                com.catchat.app.data.local.MIGRATION_3_4
            )
            .build()

        fun getInstance(context: Context): CatChatDatabase {
            return INSTANCE ?: synchronized(this) {
                INSTANCE ?: run {
                    val appContext = context.applicationContext
                    migrateLegacyDatabaseIfNeeded(appContext)
                    buildDatabase(appContext, DB_NAME).also { INSTANCE = it }
                }
            }
        }

        /** Test/utility hook for a named database file. */
        fun create(context: Context, name: String = DB_NAME): CatChatDatabase {
            val appContext = context.applicationContext
            if (name == DB_NAME) {
                migrateLegacyDatabaseIfNeeded(appContext)
            }
            return buildDatabase(appContext, name)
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
