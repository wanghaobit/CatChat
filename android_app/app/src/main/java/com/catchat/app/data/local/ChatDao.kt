package com.catchat.app.data.local

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

const val MAX_MESSAGE_CURSOR_SQL =
    "SELECT createdAt, serverId AS id FROM messages " +
        "WHERE conversationId = :conversationId " +
        "AND sendStatus = 'SENT' AND serverId IS NOT NULL " +
        "ORDER BY createdAt DESC, serverId DESC LIMIT 1"

const val MIN_MESSAGE_CURSOR_SQL =
    "SELECT createdAt, serverId AS id FROM messages " +
        "WHERE conversationId = :conversationId " +
        "AND sendStatus = 'SENT' AND serverId IS NOT NULL " +
        "ORDER BY createdAt ASC, serverId ASC LIMIT 1"

const val CONVERSATION_ORDER_BY_SQL =
    "CASE WHEN kind = 'world' THEN 0 ELSE 1 END ASC, " +
        "isPinned DESC, " +
        "MAX(COALESCE(lastMessageAt, 0), draftUpdatedAt, updatedAt) DESC"

const val OBSERVE_CONVERSATIONS_SQL =
    "SELECT * FROM conversations ORDER BY $CONVERSATION_ORDER_BY_SQL"

const val LOCAL_WORLD_CONVERSATION_IDS_SQL =
    "SELECT id FROM conversations WHERE kind = 'world'"

const val DELETE_ARCHIVED_WORLD_CONVERSATIONS_SQL =
    "DELETE FROM conversations WHERE kind = 'world' AND archivedAt IS NOT NULL"

const val MARK_FAILED_MESSAGE_SQL =
    "UPDATE messages SET sendStatus = 'FAILED' WHERE id = :localId " +
        "AND sendStatus = 'SENDING' AND serverId IS NULL"

const val RECOVER_STUCK_SENDING_MESSAGES_SQL =
    "UPDATE messages SET sendStatus = 'FAILED' " +
        "WHERE sendStatus = 'SENDING' AND serverId IS NULL"

@Dao
interface ChatDao {
    companion object {
        const val CONVERSATION_ORDER_BY_SQL =
            com.catchat.app.data.local.CONVERSATION_ORDER_BY_SQL
        const val OBSERVE_CONVERSATIONS_SQL =
            com.catchat.app.data.local.OBSERVE_CONVERSATIONS_SQL
        const val LOCAL_WORLD_CONVERSATION_IDS_SQL =
            com.catchat.app.data.local.LOCAL_WORLD_CONVERSATION_IDS_SQL
        const val DELETE_ARCHIVED_WORLD_CONVERSATIONS_SQL =
            com.catchat.app.data.local.DELETE_ARCHIVED_WORLD_CONVERSATIONS_SQL
    }

    // ------------------------------------------------------------------
    // Conversations
    // ------------------------------------------------------------------
    @Query(OBSERVE_CONVERSATIONS_SQL)
    fun observeConversations(): Flow<List<ConversationEntity>>

    @Query("SELECT * FROM conversations WHERE id = :conversationId LIMIT 1")
    fun observeConversation(conversationId: String): Flow<ConversationEntity?>

    @Query("SELECT * FROM conversations WHERE id = :conversationId LIMIT 1")
    suspend fun getConversation(conversationId: String): ConversationEntity?

    @Query("SELECT * FROM conversations")
    suspend fun getAllConversations(): List<ConversationEntity>

    @Query(
        "SELECT syncedMinCreatedAt, syncedMinMessageId, " +
            "syncedMaxCreatedAt, syncedMaxMessageId FROM conversations " +
            "WHERE id = :conversationId LIMIT 1"
    )
    suspend fun getContiguousBounds(
        conversationId: String
    ): ContiguousBounds?

    @Query(
        "UPDATE conversations SET syncedMinCreatedAt = :minCreatedAt, " +
            "syncedMinMessageId = :minId, " +
            "syncedMaxCreatedAt = :maxCreatedAt, " +
            "syncedMaxMessageId = :maxId WHERE id = :conversationId"
    )
    suspend fun updateContiguousBounds(
        conversationId: String,
        minCreatedAt: Long?,
        minId: String?,
        maxCreatedAt: Long?,
        maxId: String?
    )

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertConversation(conversation: ConversationEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertConversations(conversations: List<ConversationEntity>)

    @Query("UPDATE conversations SET unreadCount = unreadCount + :delta WHERE id = :conversationId")
    suspend fun incrementUnread(conversationId: String, delta: Int)

    @Query("UPDATE conversations SET unreadCount = 0 WHERE id = :conversationId")
    suspend fun clearUnread(conversationId: String)

    @Query("UPDATE conversations SET isPinned = :pinned WHERE id = :conversationId")
    suspend fun setPinned(conversationId: String, pinned: Boolean)

    @Query("UPDATE conversations SET isPinned = CASE WHEN isPinned = 1 THEN 0 ELSE 1 END WHERE id = :conversationId")
    suspend fun togglePinned(conversationId: String)

    @Query("UPDATE conversations SET lastMessagePreview = :preview, lastMessageAt = :at, updatedAt = :at WHERE id = :conversationId")
    suspend fun updateConversationPreview(conversationId: String, preview: String?, at: Long)

    @Query("UPDATE conversations SET lastMessagePreview = :preview WHERE id = :conversationId")
    suspend fun updateConversationPreviewText(conversationId: String, preview: String?)

    @Query("UPDATE conversations SET draftText = :draftText, draftUpdatedAt = :draftUpdatedAt WHERE id = :conversationId")
    suspend fun updateDraft(conversationId: String, draftText: String, draftUpdatedAt: Long)

    @Query("DELETE FROM conversations WHERE id = :conversationId")
    suspend fun deleteConversation(conversationId: String)

    @Query(LOCAL_WORLD_CONVERSATION_IDS_SQL)
    suspend fun getWorldConversationIds(): List<String>

    @Query("DELETE FROM conversations WHERE id = :conversationId AND kind = 'world'")
    suspend fun deleteWorldConversation(conversationId: String)

    @Query(DELETE_ARCHIVED_WORLD_CONVERSATIONS_SQL)
    suspend fun deleteArchivedWorldConversations(): Int

    @Query("DELETE FROM messages WHERE conversationId = :conversationId")
    suspend fun deleteMessagesForConversation(conversationId: String)

    // ------------------------------------------------------------------
    // Messages
    // ------------------------------------------------------------------
    @Query("SELECT * FROM messages WHERE conversationId = :conversationId AND hiddenLocally = 0 ORDER BY createdAt ASC, id ASC")
    fun observeMessages(conversationId: String): Flow<List<MessageEntity>>

    @Query("SELECT * FROM messages WHERE conversationId = :conversationId AND hiddenLocally = 0 ORDER BY createdAt ASC, id ASC")
    suspend fun getMessages(conversationId: String): List<MessageEntity>

    @Query(
        "SELECT * FROM messages WHERE conversationId = :conversationId " +
            "AND hiddenLocally = 0 AND deletedOnServer = 0 " +
            "AND messageType = :messageType " +
            "ORDER BY createdAt DESC, id DESC"
    )
    fun observeMessagesByType(
        conversationId: String,
        messageType: String
    ): Flow<List<MessageEntity>>

    @Query("UPDATE messages SET hiddenLocally = 1 WHERE conversationId = :conversationId")
    suspend fun clearLocalConversationHistory(conversationId: String): Int

    @Query("SELECT * FROM messages WHERE id = :id LIMIT 1")
    suspend fun getMessage(id: String): MessageEntity?

    @Query("SELECT * FROM messages WHERE clientNonce = :clientNonce LIMIT 1")
    suspend fun findByClientNonce(clientNonce: String): MessageEntity?

    @Query("SELECT * FROM messages WHERE serverId = :serverId LIMIT 1")
    suspend fun findByServerId(serverId: String): MessageEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertMessage(message: MessageEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertMessages(messages: List<MessageEntity>)

    @Query("UPDATE messages SET serverId = :serverId, sendStatus = :sendStatus, createdAt = :createdAt WHERE clientNonce = :clientNonce")
    suspend fun backfillServerInfoByClientNonce(
        clientNonce: String,
        serverId: String?,
        sendStatus: String,
        createdAt: Long
    )

    @Query("UPDATE messages SET sendStatus = :status WHERE id = :localId")
    suspend fun updateSendStatus(localId: String, status: String)

    @Query(MARK_FAILED_MESSAGE_SQL)
    suspend fun markFailed(localId: String)

    @Query(RECOVER_STUCK_SENDING_MESSAGES_SQL)
    suspend fun recoverStuckSendingMessages(): Int

    @Query("UPDATE messages SET hiddenLocally = 1 WHERE id = :id")
    suspend fun markHiddenLocally(id: String)

    @Query("UPDATE messages SET localMediaPath = NULL WHERE id = :id")
    suspend fun clearLocalMediaPath(id: String)

    @Query(
        "UPDATE messages SET senderName = :displayName, senderAvatarUrl = :avatarUrl " +
            "WHERE senderType = :senderType AND senderId = :senderId"
    )
    suspend fun updateMessageSender(
        senderType: String,
        senderId: String,
        displayName: String,
        avatarUrl: String?
    ): Int

    @Query("UPDATE messages SET deletedOnServer = 1, text = NULL, attachmentJson = NULL, cardJson = NULL WHERE serverId = :serverId OR id = :serverId")
    suspend fun markDeletedOnServer(serverId: String)

    @Query("UPDATE messages SET cardJson = :cardJson WHERE serverId = :serverId OR id = :serverId")
    suspend fun updateMessageCardJson(serverId: String, cardJson: String)

    @Query("SELECT * FROM messages WHERE conversationId = :conversationId ORDER BY createdAt DESC, id DESC LIMIT 1")
    suspend fun getLatestMessage(conversationId: String): MessageEntity?

    @Query("SELECT * FROM messages WHERE conversationId = :conversationId AND hiddenLocally = 0 ORDER BY createdAt DESC, id DESC LIMIT 1")
    suspend fun getLatestVisibleMessage(conversationId: String): MessageEntity?

    @Query(
        "SELECT DISTINCT localMediaPath FROM messages " +
            "WHERE localMediaPath IS NOT NULL AND localMediaPath != '' " +
            "AND sendStatus IN ('SENDING', 'FAILED')"
    )
    suspend fun getPendingLocalMediaPaths(): List<String>

    @Query(
        "SELECT createdAt, serverId AS id FROM messages " +
            "WHERE conversationId = :conversationId " +
            "AND sendStatus = 'SENT' AND serverId IS NOT NULL " +
            "ORDER BY createdAt DESC, serverId DESC LIMIT 1"
    )
    suspend fun getMaxMessageCursor(conversationId: String): MessageCursor?

    @Query(
        "SELECT createdAt, serverId AS id FROM messages " +
            "WHERE conversationId = :conversationId " +
            "AND sendStatus = 'SENT' AND serverId IS NOT NULL " +
            "ORDER BY createdAt ASC, serverId ASC LIMIT 1"
    )
    suspend fun getMinMessageCursor(conversationId: String): MessageCursor?

    @Query(
        "SELECT COUNT(*) FROM messages " +
            "WHERE conversationId = :conversationId " +
            "AND sendStatus = 'SENT' AND serverId IS NOT NULL"
    )
    suspend fun countSyncedMessages(conversationId: String): Int

    @Query(
        "SELECT * FROM messages WHERE conversationId = :conversationId " +
            "AND hiddenLocally = 0 AND deletedOnServer = 0 " +
            "AND (text LIKE '%' || :query || '%' OR senderName LIKE '%' || :query || '%') " +
            "ORDER BY createdAt DESC, id DESC"
    )
    suspend fun searchMessagesInConversation(
        conversationId: String,
        query: String
    ): List<MessageEntity>

    @Query(
        "SELECT * FROM messages WHERE hiddenLocally = 0 AND deletedOnServer = 0 " +
            "AND (text LIKE '%' || :query || '%' OR senderName LIKE '%' || :query || '%') " +
            "ORDER BY createdAt DESC, id DESC"
    )
    suspend fun searchMessagesGlobal(query: String): List<MessageEntity>

    // ------------------------------------------------------------------
    // Bots / Users
    // ------------------------------------------------------------------
    @Query("SELECT * FROM bots ORDER BY displayName ASC")
    fun observeBots(): Flow<List<BotEntity>>

    @Query("SELECT * FROM bots")
    suspend fun getBots(): List<BotEntity>

    @Query("SELECT * FROM bots WHERE id = :botId LIMIT 1")
    suspend fun getBot(botId: String): BotEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertBot(bot: BotEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertBots(bots: List<BotEntity>)

    @Query("UPDATE bots SET online = :online WHERE id = :botId")
    suspend fun updateBotOnline(botId: String, online: Boolean)

    @Query("SELECT * FROM users ORDER BY displayName ASC")
    fun observeUsers(): Flow<List<UserEntity>>

    @Query("SELECT * FROM users")
    suspend fun getUsers(): List<UserEntity>

    @Query("SELECT * FROM users WHERE id = :userId LIMIT 1")
    suspend fun getUser(userId: String): UserEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertUser(user: UserEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertUsers(users: List<UserEntity>)

    @Query("UPDATE users SET online = :online WHERE id = :userId")
    suspend fun updateUserOnline(userId: String, online: Boolean)
}
