package com.catchat.app.data.local

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface FeedDao {
    @Query("SELECT * FROM feed_posts ORDER BY createdAt DESC, id DESC")
    fun observeFeedPosts(): Flow<List<FeedPostEntity>>

    @Query(
        "SELECT * FROM feed_posts WHERE " +
            "(:query = '' OR content LIKE '%' || :query || '%' OR authorName LIKE '%' || :query || '%' OR tagsJson LIKE '%' || :query || '%') " +
            "AND (:tag = '' OR tagsJson LIKE '%\"' || :tag || '\"%') " +
            "ORDER BY createdAt DESC, id DESC"
    )
    fun observeFeedPostsFiltered(query: String, tag: String): Flow<List<FeedPostEntity>>

    @Query("SELECT * FROM feed_posts WHERE id = :postId LIMIT 1")
    fun observePost(postId: String): Flow<FeedPostEntity?>

    @Query("SELECT * FROM feed_posts WHERE id = :postId LIMIT 1")
    suspend fun getPost(postId: String): FeedPostEntity?

    @Query("SELECT * FROM feed_posts")
    suspend fun getAllPosts(): List<FeedPostEntity>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertPost(post: FeedPostEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertPosts(posts: List<FeedPostEntity>)

    @Query("UPDATE feed_posts SET likeCount = :likeCount WHERE id = :postId")
    suspend fun updateLikeCount(postId: String, likeCount: Int)

    @Query("UPDATE feed_posts SET likeCount = :likeCount, likedByMe = :likedByMe WHERE id = :postId")
    suspend fun updateLikeState(postId: String, likeCount: Int, likedByMe: Boolean)

    @Query("UPDATE feed_posts SET replyCount = :replyCount, lastReplyAt = :lastReplyAt WHERE id = :postId")
    suspend fun updateReplyMeta(postId: String, replyCount: Int, lastReplyAt: Long?)

    @Query("UPDATE feed_posts SET replyCount = replyCount + 1, lastReplyAt = :at WHERE id = :postId")
    suspend fun incrementReplyCount(postId: String, at: Long)

    @Query("UPDATE feed_posts SET replyCount = CASE WHEN replyCount > 0 THEN replyCount - 1 ELSE 0 END WHERE id = :postId")
    suspend fun decrementReplyCount(postId: String)

    @Query("DELETE FROM feed_posts WHERE id = :postId")
    suspend fun deletePost(postId: String)

    @Query("DELETE FROM feed_replies WHERE postId = :postId")
    suspend fun deleteRepliesForPost(postId: String)

    @Query("DELETE FROM feed_replies WHERE postId = :postId AND id NOT IN (:keepIds)")
    suspend fun deleteRepliesNotIn(postId: String, keepIds: List<String>)

    @Query("SELECT * FROM feed_replies WHERE postId = :postId ORDER BY createdAt ASC, id ASC")
    fun observeReplies(postId: String): Flow<List<FeedReplyEntity>>

    @Query("SELECT * FROM feed_replies WHERE postId = :postId ORDER BY createdAt ASC, id ASC")
    suspend fun getReplies(postId: String): List<FeedReplyEntity>

    @Query("SELECT * FROM feed_replies WHERE id = :replyId LIMIT 1")
    suspend fun getReply(replyId: String): FeedReplyEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertReply(reply: FeedReplyEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertReplies(replies: List<FeedReplyEntity>)

    @Query("DELETE FROM feed_replies WHERE id = :replyId")
    suspend fun deleteReply(replyId: String)
}
