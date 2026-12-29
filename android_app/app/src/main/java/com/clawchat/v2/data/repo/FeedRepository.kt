package com.clawchat.v2.data.repo

import com.clawchat.v2.data.local.FeedDao
import com.clawchat.v2.data.local.FeedPostEntity
import com.clawchat.v2.data.local.FeedReplyEntity
import com.clawchat.v2.data.remote.ApiClient
import com.clawchat.v2.data.remote.AppJson
import com.clawchat.v2.data.remote.CreateFeedPostRequest
import com.clawchat.v2.data.remote.CreateFeedReplyRequest
import com.clawchat.v2.data.remote.FeedPost
import com.clawchat.v2.data.remote.FeedReply
import com.clawchat.v2.data.remote.RealtimeClient
import com.clawchat.v2.data.remote.SessionPrefs
import com.clawchat.v2.data.remote.WsEvent
import com.clawchat.v2.data.remote.guessMimeType
import java.io.File
import java.util.Collections
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.launch
import kotlinx.serialization.encodeToString

class FeedRepository(
    private val feedDao: FeedDao,
    private val apiClient: ApiClient,
    private val prefs: SessionPrefs,
    private val realtimeClient: RealtimeClient,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val cacheDir: File? = null
) {
    private var started = false

    /**
     * Reply IDs deleted by this client. The matching WS `feed.item.deleted`
     * echo must not decrement the reply counter a second time.
     */
    private val locallyDeletedReplyIds: MutableSet<String> =
        Collections.synchronizedSet(mutableSetOf())

    val feedPosts: Flow<List<FeedPostEntity>> = feedDao.observeFeedPosts()

    fun observeFeed(query: String = "", tag: String = ""): Flow<List<FeedPostEntity>> =
        if (query.isBlank() && tag.isBlank()) {
            feedDao.observeFeedPosts()
        } else {
            feedDao.observeFeedPostsFiltered(query.trim(), tag.trim())
        }

    fun observePost(postId: String): Flow<FeedPostEntity?> =
        feedDao.observePost(postId)

    fun observeReplies(postId: String): Flow<List<FeedReplyEntity>> =
        feedDao.observeReplies(postId)

    /** Clears account-scoped in-memory state when logging out or switching accounts. */
    fun resetInMemoryState() {
        locallyDeletedReplyIds.clear()
    }

    fun start() {
        if (started) return
        started = true
        scope.launch {
            realtimeClient.events.collect { event -> handleRealtimeEvent(event) }
        }
    }

    private fun postToEntity(post: FeedPost): FeedPostEntity = FeedPostEntity(
        id = post.id,
        authorType = post.authorType,
        authorId = post.author.id,
        authorName = post.author.displayName,
        authorAvatarUrl = post.author.avatarUrl,
        content = post.content,
        tagsJson = AppJson.encodeToString(post.tags),
        attachmentsJson = AppJson.encodeToString(post.attachments),
        likeCount = post.likeCount,
        likedByMe = post.likedByMe,
        replyCount = post.replyCount,
        lastReplyAt = post.lastReplyAt,
        createdAt = post.createdAt
    )

    private fun replyToEntity(reply: FeedReply): FeedReplyEntity = FeedReplyEntity(
        id = reply.id,
        postId = reply.postId,
        authorType = reply.authorType,
        authorId = reply.author.id,
        authorName = reply.author.displayName,
        authorAvatarUrl = reply.author.avatarUrl,
        parentReplyId = reply.parentReplyId,
        content = reply.content,
        attachmentsJson = AppJson.encodeToString(reply.attachments),
        createdAt = reply.createdAt
    )

    private suspend fun handleRealtimeEvent(event: WsEvent) {
        when (event.type) {
            "feed.post.created" -> {
                event.post?.let { feedDao.upsertPost(postToEntity(it)) }
            }
            "feed.reply.created" -> {
                val post = event.post
                val reply = event.reply
                if (post != null) feedDao.upsertPost(postToEntity(post))
                if (reply != null) {
                    val existed = feedDao.getReply(reply.id)
                    feedDao.upsertReply(replyToEntity(reply))
                    if (existed == null) {
                        if (post != null) {
                            feedDao.updateReplyMeta(post.id, post.replyCount, post.lastReplyAt)
                        } else {
                            val postId = event.postId ?: reply.postId
                            if (postId.isNotBlank()) {
                                feedDao.incrementReplyCount(postId, reply.createdAt)
                            }
                        }
                    }
                } else if (post != null) {
                    feedDao.updateReplyMeta(post.id, post.replyCount, post.lastReplyAt)
                }
            }
            "feed.like.updated" -> {
                val postId = event.postId ?: return
                val count = event.likeCount ?: return
                val currentUserId = prefs.currentUser()?.id
                if (event.actorType == "user" && currentUserId != null && event.actorId == currentUserId) {
                    feedDao.updateLikeState(postId, count, event.liked ?: false)
                } else {
                    feedDao.updateLikeCount(postId, count)
                }
            }
            "feed.item.deleted" -> {
                val postId = event.postId
                when (event.itemType) {
                    "post" -> {
                        if (!postId.isNullOrBlank()) {
                            feedDao.deleteRepliesForPost(postId)
                            feedDao.deletePost(postId)
                        }
                    }
                    "reply" -> {
                        val replyId = event.replyId
                        if (!replyId.isNullOrBlank()) {
                            val handledLocally = locallyDeletedReplyIds.remove(replyId)
                            if (!handledLocally) {
                                val existing = feedDao.getReply(replyId)
                                feedDao.deleteReply(replyId)
                                val targetPost = postId?.takeIf { it.isNotBlank() } ?: existing?.postId
                                if (!targetPost.isNullOrBlank()) {
                                    feedDao.decrementReplyCount(targetPost)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Loading / posting
    // ------------------------------------------------------------------
    suspend fun refreshFeed(
        before: Long? = null,
        limit: Int = 20,
        tag: String? = null,
        query: String? = null,
        beforeId: String? = null
    ): Boolean {
        return try {
            val response = apiClient.getFeedPosts(
                before = before,
                beforeId = beforeId,
                limit = limit,
                tag = tag,
                q = query
            )
            feedDao.upsertPosts(response.posts.map { postToEntity(it) })
            response.hasMore
        } catch (_: Exception) {
            false
        }
    }

    suspend fun loadPostDetail(postId: String): FeedPostEntity? {
        return try {
            val detail = apiClient.getFeedPost(postId)
            val replyEntities = detail.replies.map { replyToEntity(it) }
            val rawEntity = postToEntity(detail.post)
            val entity = if (
                rawEntity.replyCount != replyEntities.size
            ) {
                rawEntity.copy(replyCount = replyEntities.size)
            } else {
                rawEntity
            }
            feedDao.upsertPost(entity)
            feedDao.upsertReplies(replyEntities)
            entity
        } catch (_: Exception) {
            null
        }
    }

    suspend fun loadReplies(
        postId: String,
        after: Long? = null,
        limit: Int = 100
    ): List<FeedReplyEntity> {
        return try {
            val replies = apiClient.getFeedReplies(postId, after, limit)
            val entities = replies.map { replyToEntity(it) }
            feedDao.upsertReplies(entities)
            entities
        } catch (_: Exception) {
            emptyList()
        }
    }

    suspend fun createFeedPost(
        content: String,
        tags: List<String> = emptyList(),
        imagePaths: List<String> = emptyList()
    ): FeedPostEntity? {
        return try {
            val uploadIds = mutableListOf<String>()
            for (path in imagePaths) {
                val file = File(path)
                if (!file.isFile) continue
                val attachment = apiClient.upload(
                    kind = "image",
                    filename = file.name,
                    bytes = file.readBytes(),
                    contentType = guessMimeType(file.name)
                )
                uploadIds.add(attachment.id)
            }
            val post = apiClient.createFeedPost(
                CreateFeedPostRequest(
                    content = content,
                    tags = tags,
                    uploadIds = uploadIds
                )
            )
            val entity = postToEntity(post)
            feedDao.upsertPost(entity)
            cleanupOutgoingImages(imagePaths)
            entity
        } catch (_: Exception) {
            null
        }
    }

    /** Deletes temporary copies created for this post in `cacheDir/outgoing/`. */
    private fun cleanupOutgoingImages(paths: List<String>) {
        val cache = cacheDir ?: return
        val outgoingDir = runCatching { File(cache, "outgoing").canonicalFile }.getOrNull()
            ?: return
        for (path in paths) {
            runCatching {
                val file = File(path).canonicalFile
                if (file.parentFile == outgoingDir && file.isFile) {
                    file.delete()
                }
            }
        }
    }

    suspend fun setPostLiked(postId: String, liked: Boolean): Boolean {
        val existing = feedDao.getPost(postId) ?: return false
        val previousCount = existing.likeCount
        val previousLiked = existing.likedByMe
        val optimisticCount = (existing.likeCount + if (liked) 1 else -1).coerceAtLeast(0)
        feedDao.updateLikeState(postId, optimisticCount, liked)
        return try {
            val response = if (liked) {
                apiClient.likeFeedPost(postId)
            } else {
                apiClient.unlikeFeedPost(postId)
            }
            feedDao.updateLikeState(postId, response.likeCount, response.likedByMe)
            true
        } catch (_: Exception) {
            feedDao.updateLikeState(postId, previousCount, previousLiked)
            false
        }
    }

    suspend fun toggleLike(postId: String): Boolean {
        val existing = feedDao.getPost(postId) ?: return false
        return setPostLiked(postId, !existing.likedByMe)
    }

    suspend fun addReply(
        postId: String,
        content: String,
        parentReplyId: String? = null
    ): FeedReplyEntity? {
        return try {
            val reply = apiClient.createFeedReply(
                postId,
                CreateFeedReplyRequest(
                    content = content,
                    parentReplyId = parentReplyId
                )
            )
            val entity = replyToEntity(reply)
            val existed = feedDao.getReply(reply.id)
            feedDao.upsertReply(entity)
            if (existed == null) {
                feedDao.incrementReplyCount(postId, reply.createdAt)
            }
            entity
        } catch (_: Exception) {
            null
        }
    }

    suspend fun deletePost(postId: String): Boolean {
        return try {
            apiClient.deleteFeedPost(postId)
            feedDao.deleteRepliesForPost(postId)
            feedDao.deletePost(postId)
            true
        } catch (_: Exception) {
            false
        }
    }

    suspend fun deleteReply(replyId: String, postId: String? = null): Boolean {
        locallyDeletedReplyIds.add(replyId)
        return try {
            val existing = feedDao.getReply(replyId)
            apiClient.deleteFeedReply(replyId)
            feedDao.deleteReply(replyId)
            val targetPost = postId?.takeIf { it.isNotBlank() } ?: existing?.postId
            if (!targetPost.isNullOrBlank()) {
                feedDao.decrementReplyCount(targetPost)
            }
            scope.launch {
                delay(10_000L)
                locallyDeletedReplyIds.remove(replyId)
            }
            true
        } catch (_: Exception) {
            locallyDeletedReplyIds.remove(replyId)
            false
        }
    }
}
