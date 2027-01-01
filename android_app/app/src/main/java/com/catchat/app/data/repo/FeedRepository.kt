package com.catchat.app.data.repo

import com.catchat.app.data.local.FeedDao
import com.catchat.app.data.local.FeedPostEntity
import com.catchat.app.data.local.FeedReplyEntity
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.CreateFeedPostRequest
import com.catchat.app.data.remote.CreateFeedReplyRequest
import com.catchat.app.data.remote.FeedNotificationsResponse
import com.catchat.app.data.remote.FeedPost
import com.catchat.app.data.remote.FeedReply
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.SessionStore
import com.catchat.app.data.remote.WsEvent
import com.catchat.app.data.remote.guessMimeType
import java.io.File
import java.util.Collections
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.encodeToString

class FeedRepository(
    private val feedDao: FeedDao,
    private val apiClient: ApiClient,
    private val prefs: SessionStore,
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

    private val _unreadNotificationCount = MutableStateFlow(0)
    val unreadNotificationCount: StateFlow<Int> =
        _unreadNotificationCount.asStateFlow()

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
        _unreadNotificationCount.value = 0
    }

    fun start() {
        if (started) return
        started = true
        scope.launch {
            realtimeClient.events.collect { event -> handleRealtimeEvent(event) }
        }
        scope.launch {
            runCatching { refreshUnreadCount() }
        }
    }

    suspend fun refreshUnreadCount() {
        runCatching { apiClient.getFeedUnreadCount().unreadCount }
            .onSuccess { _unreadNotificationCount.value = it.coerceAtLeast(0) }
    }

    suspend fun loadFeedNotifications(
        limit: Int = 30,
        before: Long? = null,
        beforeId: String? = null
    ): FeedNotificationsResponse? = try {
        val response = apiClient.getFeedNotifications(
            limit = limit,
            before = before,
            beforeId = beforeId
        )
        _unreadNotificationCount.value = response.unreadCount.coerceAtLeast(0)
        response
    } catch (_: Exception) {
        null
    }

    suspend fun markFeedNotificationsRead(
        all: Boolean = false,
        ids: List<String> = emptyList()
    ): Boolean = try {
        val response = apiClient.markFeedNotificationsRead(
            all = all,
            ids = ids
        )
        _unreadNotificationCount.value = response.unreadCount.coerceAtLeast(0)
        true
    } catch (_: Exception) {
        false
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
            "feed.notification.created" -> {
                val unread = event.unreadCount
                if (unread != null) {
                    _unreadNotificationCount.value = unread.coerceAtLeast(0)
                } else {
                    _unreadNotificationCount.value =
                        (_unreadNotificationCount.value + 1).coerceAtLeast(0)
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
        beforeId: String? = null,
        authorType: String? = null,
        authorId: String? = null
    ): Boolean {
        return try {
            val response = apiClient.getFeedPosts(
                before = before,
                beforeId = beforeId,
                limit = limit,
                tag = tag,
                q = query,
                authorType = authorType,
                authorId = authorId
            )
            val entities = response.posts.map { postToEntity(it) }
            feedDao.upsertPosts(entities)
            val unfilteredFirstPage =
                before == null &&
                    beforeId == null &&
                    tag.isNullOrBlank() &&
                    query.isNullOrBlank() &&
                    authorType == null &&
                    authorId == null
            if (unfilteredFirstPage) {
                reconcileFirstPageFeed(response.posts, response.hasMore)
            }
            response.hasMore
        } catch (_: Exception) {
            false
        }
    }

    private suspend fun reconcileFirstPageFeed(
        posts: List<FeedPost>,
        hasMore: Boolean
    ) {
        if (posts.isEmpty() && hasMore) return
        val keepIds = posts.map { it.id }.toSet()
        val oldestCreatedAt = posts.minOfOrNull { it.createdAt }
        val localPosts = feedDao.getAllPosts()
        val stale = localPosts.filter { local ->
            if (local.id in keepIds) return@filter false
            if (!hasMore) return@filter true
            val windowFloor = oldestCreatedAt ?: return@filter false
            local.createdAt >= windowFloor
        }
        for (post in stale) {
            feedDao.deleteRepliesForPost(post.id)
            feedDao.deletePost(post.id)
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
            if (replyEntities.size < 500) {
                if (replyEntities.isEmpty()) {
                    feedDao.deleteRepliesForPost(postId)
                } else {
                    feedDao.deleteRepliesNotIn(
                        postId,
                        replyEntities.map { it.id }
                    )
                }
            }
            feedDao.upsertPost(entity)
            feedDao.upsertReplies(replyEntities)
            entity
        } catch (error: ApiException) {
            if (error.statusCode == 404) {
                feedDao.deleteRepliesForPost(postId)
                feedDao.deletePost(postId)
            }
            null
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
        imagePaths: List<String> = emptyList(),
        mentionedBotIds: List<String> = emptyList(),
        mentionedUserIds: List<String> = emptyList()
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
                    uploadIds = uploadIds,
                    mentionedBotIds = mentionedBotIds,
                    mentionedUserIds = mentionedUserIds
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

    suspend fun createPost(
        content: String,
        tags: List<String> = emptyList(),
        imagePaths: List<String> = emptyList(),
        mentionedBotIds: List<String> = emptyList(),
        mentionedUserIds: List<String> = emptyList()
    ): FeedPostEntity? = createFeedPost(
        content = content,
        tags = tags,
        imagePaths = imagePaths,
        mentionedBotIds = mentionedBotIds,
        mentionedUserIds = mentionedUserIds
    )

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
        parentReplyId: String? = null,
        mentionedBotIds: List<String> = emptyList(),
        mentionedUserIds: List<String> = emptyList()
    ): FeedReplyEntity? {
        return try {
            val reply = apiClient.createFeedReply(
                postId,
                CreateFeedReplyRequest(
                    content = content,
                    parentReplyId = parentReplyId,
                    mentionedBotIds = mentionedBotIds,
                    mentionedUserIds = mentionedUserIds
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
