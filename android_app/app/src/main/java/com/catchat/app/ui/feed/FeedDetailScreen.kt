@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class,
    androidx.compose.foundation.layout.ExperimentalLayoutApi::class
)

package com.catchat.app.ui.feed

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Comment
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.AlternateEmail
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.outlined.SentimentSatisfied
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.R
import com.catchat.app.data.local.FeedPostEntity
import com.catchat.app.data.local.FeedReplyEntity
import com.catchat.app.data.remote.Attachment
import com.catchat.app.ui.common.CatEmojiQuickPicker
import com.catchat.app.ui.common.CatEmojiText
import com.catchat.app.ui.common.CompactInputField
import com.catchat.app.ui.common.FriendRow
import com.catchat.app.ui.common.FullscreenImageViewerDialog
import com.catchat.app.ui.common.TagChip
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.ViewerImageItem
import com.catchat.app.ui.common.applyMentionSelection
import com.catchat.app.ui.common.buildFriendItems
import com.catchat.app.ui.common.formatChatTime
import com.catchat.app.ui.common.friendKey
import com.catchat.app.ui.common.orderThreadedReplies
import com.catchat.app.ui.common.parseAttachments
import com.catchat.app.ui.common.parseTags
import com.catchat.app.ui.common.resolveMentionedIds
import com.catchat.app.ui.common.shouldOpenMentionPicker
import com.catchat.app.ui.common.showToast
import com.catchat.app.ui.common.stickerCollectMessageRes
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private fun feedAuthorDisplayName(
    context: Context,
    authorType: String,
    authorId: String,
    fallback: String,
    botMap: Map<String, com.catchat.app.data.local.BotEntity>,
    userMap: Map<String, com.catchat.app.data.local.UserEntity>
): String {
    val live = if (authorType == "bot") {
        botMap[authorId]?.displayName
    } else {
        userMap[authorId]?.displayName
    }
    return live?.takeIf { it.isNotBlank() }
        ?: fallback.ifBlank { context.getString(R.string.common_friend) }
}

@Composable
fun FeedDetailScreen(
    container: AppContainer,
    postId: String,
    onBack: () -> Unit,
    highlightReplyId: String? = null,
    onOpenProfile: (String, String) -> Unit = { _, _ -> }
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()
    val post by remember(postId) {
        container.feedRepository.observePost(postId)
    }.collectAsState(initial = null)
    val replies by remember(postId) {
        container.feedRepository.observeReplies(postId)
    }.collectAsState(initial = emptyList())
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val botMap = remember(bots) { bots.associateBy { it.id } }
    val userMap = remember(users) { users.associateBy { it.id } }
    val currentUser = remember { container.prefs.currentUser() }
    val currentUserId = currentUser?.id
    val isAdmin = currentUser?.role == "admin"
    val repliesById = remember(replies) { replies.associateBy { it.id } }
    val orderedReplies = remember(replies) { orderThreadedReplies(replies) }
    val mentionCandidates = remember(bots, users, currentUserId) {
        buildFriendItems(bots, users, currentUserId)
    }

    var loaded by remember(postId) { mutableStateOf(false) }
    var commentText by remember(postId) { mutableStateOf("") }
    var showEmojiPicker by remember(postId) { mutableStateOf(false) }
    var replyTarget by remember(postId) { mutableStateOf<FeedReplyEntity?>(null) }
    var sendingReply by remember { mutableStateOf(false) }
    var showMentionPicker by remember(postId) { mutableStateOf(false) }
    var mentionedBotIds by remember(postId) { mutableStateOf(setOf<String>()) }
    var mentionedUserIds by remember(postId) { mutableStateOf(setOf<String>()) }
    var highlightedReply by remember(postId) { mutableStateOf<String?>(null) }
    var showDeletePostConfirm by remember { mutableStateOf(false) }
    var deletingPost by remember { mutableStateOf(false) }
    var deleteReplyTarget by remember { mutableStateOf<FeedReplyEntity?>(null) }
    var deletingReply by remember { mutableStateOf(false) }
    var viewerImages by remember { mutableStateOf<List<Attachment>>(emptyList()) }
    var viewerIndex by remember { mutableStateOf(0) }
    val replyTargetDisplayName = replyTarget?.let { target ->
        feedAuthorDisplayName(
            context,
            target.authorType,
            target.authorId,
            target.authorName,
            botMap,
            userMap
        )
    }

    LaunchedEffect(postId) {
        runCatching { container.feedRepository.loadPostDetail(postId) }
        loaded = true
    }

    LaunchedEffect(replies, replyTarget) {
        val target = replyTarget
        if (target != null && replies.none { it.id == target.id }) {
            replyTarget = null
        }
    }

    LaunchedEffect(highlightReplyId, orderedReplies) {
        val targetId = highlightReplyId
        if (targetId.isNullOrBlank()) return@LaunchedEffect
        val index = orderedReplies.indexOfFirst { it.id == targetId }
        if (index >= 0) {
            highlightedReply = targetId
            listState.animateScrollToItem(index + 2)
            delay(1_800L)
            if (highlightedReply == targetId) {
                highlightedReply = null
            }
        }
    }

    fun sendReply() {
        val content = commentText.trim()
        if (content.isEmpty() || sendingReply) return
        val parentId = replyTarget?.id
        val mentions = resolveMentionedIds(
            text = content,
            candidates = mentionCandidates,
            pickedBotIds = mentionedBotIds,
            pickedUserIds = mentionedUserIds
        )
        sendingReply = true
        scope.launch {
            val result = container.feedRepository.addReply(
                postId = postId,
                content = content,
                parentReplyId = parentId,
                mentionedBotIds = mentions.botIds,
                mentionedUserIds = mentions.userIds
            )
            if (result != null) {
                commentText = ""
                replyTarget = null
                mentionedBotIds = emptySet()
                mentionedUserIds = emptySet()
                showMentionPicker = false
                showToast(context, context.getString(R.string.feeddetail_comment_posted))
            } else {
                showToast(context, context.getString(R.string.feeddetail_comment_failed))
            }
            sendingReply = false
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = { Text(stringResource(R.string.feeddetail_title), fontWeight = FontWeight.SemiBold) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = stringResource(R.string.common_back)
                        )
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.surface
                )
            )
        },
        bottomBar = {
            if (post != null) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MaterialTheme.colorScheme.surface)
                        .navigationBarsPadding()
                        .imePadding()
                ) {
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    if (replyTarget != null) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .background(
                                    MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f)
                                )
                                .padding(horizontal = 12.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = stringResource(R.string.mention_reply_to, replyTargetDisplayName ?: stringResource(R.string.ui_friend)),
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.primary,
                                modifier = Modifier.weight(1f),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                            IconButton(
                                onClick = { replyTarget = null },
                                modifier = Modifier.size(28.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Filled.Close,
                                    contentDescription = stringResource(R.string.mention_remove_reply)
                                )
                            }
                        }
                    }
                    if (showMentionPicker) {
                        Surface(
                            color = MaterialTheme.colorScheme.surfaceVariant
                                .copy(alpha = 0.45f)
                        ) {
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(horizontal = 10.dp)
                            ) {
                                Text(
                                    text = stringResource(R.string.mention_picker_title),
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(
                                        vertical = 6.dp
                                    )
                                )
                                if (mentionCandidates.isEmpty()) {
                                    Text(
                                        text = stringResource(R.string.mention_empty),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.padding(
                                            vertical = 6.dp
                                        )
                                    )
                                } else {
                                    LazyColumn(
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .heightIn(max = 190.dp)
                                    ) {
                                        items(
                                            items = mentionCandidates,
                                            key = { friendKey(it) }
                                        ) { friend ->
                                            FriendRow(
                                                friend = friend,
                                                onClick = {
                                                    commentText =
                                                        applyMentionSelection(
                                                            commentText,
                                                            friend.displayName
                                                        )
                                                    if (friend.type == "bot") {
                                                        mentionedBotIds =
                                                            mentionedBotIds + friend.id
                                                    } else {
                                                        mentionedUserIds =
                                                            mentionedUserIds + friend.id
                                                    }
                                                    showMentionPicker = false
                                                }
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                    if (showEmojiPicker) {
                        CatEmojiQuickPicker(
                            onEmojiSelected = { item ->
                                commentText += item.code
                                showEmojiPicker = false
                            },
                            modifier = Modifier.padding(
                                horizontal = 8.dp,
                                vertical = 4.dp
                            )
                        )
                    }
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 8.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.Bottom
                    ) {
                        IconButton(
                            onClick = {
                                showEmojiPicker = !showEmojiPicker
                            },
                            enabled = !sendingReply,
                            modifier = Modifier.size(40.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Outlined.SentimentSatisfied,
                                contentDescription = stringResource(
                                    R.string.cat_emoji_quick_pick
                                ),
                                tint = if (showEmojiPicker) {
                                    MaterialTheme.colorScheme.primary
                                } else {
                                    MaterialTheme.colorScheme.onSurfaceVariant
                                }
                            )
                        }
                        IconButton(
                            onClick = {
                                showMentionPicker = !showMentionPicker
                            },
                            enabled = !sendingReply,
                            modifier = Modifier.size(40.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Filled.AlternateEmail,
                                contentDescription = stringResource(R.string.mention_label),
                                tint = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        CompactInputField(
                            value = commentText,
                            onValueChange = { newValue ->
                                val opensMention = shouldOpenMentionPicker(
                                    commentText,
                                    newValue
                                )
                                commentText = newValue
                                if (opensMention) {
                                    showMentionPicker = true
                                }
                            },
                            modifier = Modifier.weight(1f),
                            placeholder = replyTarget?.let {
                                stringResource(
                                    R.string.mention_reply_placeholder,
                                    replyTargetDisplayName
                                        ?: stringResource(R.string.ui_friend)
                                )
                            },
                            singleLine = false,
                            minLines = 1,
                            maxLines = 3
                        )
                        IconButton(
                            onClick = { sendReply() },
                            enabled = commentText.isNotBlank() && !sendingReply,
                            modifier = Modifier.size(40.dp)
                        ) {
                            if (sendingReply) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(18.dp),
                                    strokeWidth = 2.dp
                                )
                            } else {
                                Icon(
                                    imageVector = Icons.AutoMirrored.Filled.Send,
                                    contentDescription = stringResource(R.string.fd_send_comment),
                                    tint = if (commentText.isNotBlank()) {
                                        MaterialTheme.colorScheme.primary
                                    } else {
                                        MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.4f)
                                    }
                                )
                            }
                        }
                    }
                }
            }
        }
    ) { innerPadding ->
        val currentPost = post
        if (currentPost == null) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(innerPadding),
                contentAlignment = Alignment.Center
            ) {
                if (loaded) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.Comment,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.4f),
                            modifier = Modifier.size(48.dp)
                        )
                        Spacer(Modifier.size(8.dp))
                        Text(
                            text = stringResource(R.string.fd_missing),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                } else {
                    CircularProgressIndicator()
                }
            }
        } else {
            val isPostAuthor = currentPost.authorType == "user" &&
                currentPost.authorId == currentUserId
            val canDeletePost = isPostAuthor || isAdmin
            val liveBot = if (currentPost.authorType == "bot") {
                botMap[currentPost.authorId]
            } else {
                null
            }
            val liveUser = if (currentPost.authorType != "user") {
                null
            } else {
                userMap[currentPost.authorId]
            }
            val authorName = liveBot?.displayName?.takeIf { it.isNotBlank() }
                ?: liveUser?.displayName?.takeIf { it.isNotBlank() }
                ?: currentPost.authorName.ifBlank { stringResource(R.string.ui_friend) }
            val authorAvatar = liveBot?.avatarUrl
                ?: liveUser?.avatarUrl
                ?: currentPost.authorAvatarUrl
            val authorOnline = liveBot?.online ?: liveUser?.online ?: false

            LazyColumn(
                state = listState,
                modifier = Modifier
                    .fillMaxSize()
                    .padding(innerPadding),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                item(key = "post_detail") {
                    PostDetailCard(
                        post = currentPost,
                        replyCount = replies.size,
                        authorName = authorName,
                        authorAvatar = authorAvatar,
                        authorOnline = authorOnline,
                        canDeletePost = canDeletePost,
                        onToggleLike = {
                            scope.launch {
                                container.feedRepository.toggleLike(currentPost.id)
                            }
                        },
                        onDeletePost = { showDeletePostConfirm = true },
                        onOpenImage = { images, index ->
                            viewerImages = images
                            viewerIndex = index
                        },
                        onOpenAuthorProfile = {
                            onOpenProfile(
                                currentPost.authorType,
                                currentPost.authorId
                            )
                        }
                    )
                }

                item(key = "comments_header") {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 4.dp, vertical = 2.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = stringResource(R.string.feeddetail_comment_count, replies.size),
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.weight(1f)
                        )
                        Text(
                            text = stringResource(R.string.fd_tap_comment_reply),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }

                if (replies.isEmpty()) {
                    item(key = "empty_comments") {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(vertical = 28.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = stringResource(R.string.fd_no_comments),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                    }
                } else {
                    items(
                        items = orderedReplies,
                        key = { it.id }
                    ) { reply ->
                        val parentReply = reply.parentReplyId?.let { repliesById[it] }
                        val parentDisplayName = parentReply?.let { parent ->
                            feedAuthorDisplayName(
                                context,
                                parent.authorType,
                                parent.authorId,
                                parent.authorName,
                                botMap,
                                userMap
                            )
                        }
                        val isReplyAuthor = reply.authorType == "user" &&
                            reply.authorId == currentUserId
                        val canDeleteReply = isReplyAuthor || isAdmin
                        val selected = replyTarget?.id == reply.id
                        val replyLiveBot = if (reply.authorType == "bot") {
                            botMap[reply.authorId]
                        } else {
                            null
                        }
                        val replyLiveUser = if (reply.authorType == "user") {
                            userMap[reply.authorId]
                        } else {
                            null
                        }
                        FeedReplyRow(
                            reply = reply,
                            displayName = replyLiveBot?.displayName?.takeIf { it.isNotBlank() }
                                ?: replyLiveUser?.displayName?.takeIf { it.isNotBlank() }
                                ?: reply.authorName.ifBlank { stringResource(R.string.ui_friend) },
                            avatarUrl = replyLiveBot?.avatarUrl
                                ?: replyLiveUser?.avatarUrl
                                ?: reply.authorAvatarUrl,
                            online = replyLiveBot?.online ?: replyLiveUser?.online ?: false,
                            parentDisplayName = parentDisplayName,
                            canDelete = canDeleteReply,
                            selected = selected || highlightedReply == reply.id,
                            onClick = { replyTarget = reply },
                            onDelete = { deleteReplyTarget = reply },
                            onOpenImage = { images, index ->
                                viewerImages = images
                                viewerIndex = index
                            },
                            onOpenProfile = {
                                onOpenProfile(
                                    reply.authorType,
                                    reply.authorId
                                )
                            }
                        )
                    }
                }
            }
        }
    }

    if (showDeletePostConfirm) {
        AlertDialog(
            onDismissRequest = { if (!deletingPost) showDeletePostConfirm = false },
            title = { Text(stringResource(R.string.feeddetail_delete_post)) },
            text = { Text(stringResource(R.string.fd_delete_post_confirm)) },
            confirmButton = {
                TextButton(
                    enabled = !deletingPost,
                    onClick = {
                        deletingPost = true
                        scope.launch {
                            val ok = container.feedRepository.deletePost(postId)
                            deletingPost = false
                            showDeletePostConfirm = false
                            if (ok) {
                                showToast(context, context.getString(R.string.fd_post_deleted))
                                onBack()
                            } else {
                                showToast(context, context.getString(R.string.fd_delete_failed))
                            }
                        }
                    }
                ) {
                    if (deletingPost) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text(stringResource(R.string.common_delete), color = MaterialTheme.colorScheme.error)
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !deletingPost,
                    onClick = { showDeletePostConfirm = false }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    deleteReplyTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { if (!deletingReply) deleteReplyTarget = null },
            title = { Text(stringResource(R.string.feeddetail_delete_comment)) },
            text = { Text(stringResource(R.string.fd_delete_comment_confirm)) },
            confirmButton = {
                TextButton(
                    enabled = !deletingReply,
                    onClick = {
                        deletingReply = true
                        scope.launch {
                            val ok = container.feedRepository.deleteReply(target.id, postId)
                            deletingReply = false
                            deleteReplyTarget = null
                            if (ok) {
                                if (replyTarget?.id == target.id) {
                                    replyTarget = null
                                }
                                showToast(context, context.getString(R.string.fd_comment_deleted))
                            } else {
                                showToast(context, context.getString(R.string.fd_delete_failed))
                            }
                        }
                    }
                ) {
                    if (deletingReply) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text(stringResource(R.string.common_delete), color = MaterialTheme.colorScheme.error)
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !deletingReply,
                    onClick = { deleteReplyTarget = null }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    if (viewerImages.isNotEmpty()) {
        val safeIndex = viewerIndex.coerceIn(0, viewerImages.lastIndex)
        FullscreenImageViewerDialog(
            images = viewerImages.map {
                ViewerImageItem(it.url, it.filename)
            },
            initialIndex = safeIndex,
            mediaRepository = container.mediaRepository,
            onDismiss = {
                viewerImages = emptyList()
                viewerIndex = 0
            },
            onCollectSticker = { index ->
                val attachment = viewerImages.getOrNull(index)
                if (attachment != null) {
                    scope.launch {
                        val result = container.stickerRepository
                            .collectFromImageSource(
                                imageUrlOrLocalPath = attachment.url,
                                filename = attachment.filename,
                                mediaRepository = container.mediaRepository
                            )
                        showToast(
                            context,
                            context.getString(
                                stickerCollectMessageRes(result)
                            )
                        )
                    }
                }
            }
        )
    }
}

@Composable
private fun PostDetailCard(
    post: FeedPostEntity,
    replyCount: Int,
    authorName: String,
    authorAvatar: String?,
    authorOnline: Boolean,
    canDeletePost: Boolean,
    onToggleLike: () -> Unit,
    onDeletePost: () -> Unit,
    onOpenImage: (List<Attachment>, Int) -> Unit,
    onOpenAuthorProfile: () -> Unit
) {
    val context = LocalContext.current
    val attachments = remember(post.attachmentsJson) {
        parseAttachments(post.attachmentsJson).filter { it.url.isNotBlank() }
    }
    val tags = remember(post.tagsJson) { parseTags(post.tagsJson) }
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.surface,
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    modifier = Modifier.clickable { onOpenAuthorProfile() }
                ) {
                    UserAvatar(
                        url = authorAvatar,
                        displayName = authorName,
                        size = 46.dp,
                        online = authorOnline
                    )
                }
                Spacer(Modifier.width(10.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = authorName,
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.clickable {
                            onOpenAuthorProfile()
                        }
                    )
                    Spacer(Modifier.size(2.dp))
                    Text(
                        text = formatChatTime(context, post.createdAt),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
            if (post.content.isNotBlank()) {
                Spacer(Modifier.size(12.dp))
                CatEmojiText(
                    text = post.content,
                    style = MaterialTheme.typography.bodyLarge,
                    color = MaterialTheme.colorScheme.onSurface,
                    allowStandaloneLarge = false
                )
            }
            if (tags.isNotEmpty()) {
                Spacer(Modifier.size(8.dp))
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    tags.forEach { tag ->
                        TagChip(text = "#$tag")
                    }
                }
            }
            if (attachments.isNotEmpty()) {
                Spacer(Modifier.size(10.dp))
                // Single post images render via FeedImageGrid with ContentScale.Fit.
                FeedImageGrid(
                    attachments = attachments,
                    onImageClick = onOpenImage
                )
            }
            Spacer(Modifier.size(10.dp))
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Spacer(Modifier.size(6.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Row(
                    modifier = Modifier
                        .clickable { onToggleLike() }
                        .padding(horizontal = 8.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Icon(
                        imageVector = if (post.likedByMe) {
                            Icons.Filled.Favorite
                        } else {
                            Icons.Filled.FavoriteBorder
                        },
                        contentDescription = stringResource(if (post.likedByMe) R.string.feeddetail_unlike_button else R.string.feeddetail_like_button),
                        tint = if (post.likedByMe) {
                            Color(0xFFFF4D6D)
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                        modifier = Modifier.size(20.dp)
                    )
                    Spacer(Modifier.width(4.dp))
                    Text(
                        text = stringResource(if (post.likedByMe) R.string.feeddetail_liked else R.string.feeddetail_like, post.likeCount),
                        style = MaterialTheme.typography.labelMedium,
                        color = if (post.likedByMe) {
                            Color(0xFFFF4D6D)
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        }
                    )
                }
                Spacer(Modifier.width(8.dp))
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 6.dp)
                ) {
                    Icon(
                        imageVector = Icons.AutoMirrored.Filled.Comment,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(20.dp)
                    )
                    Spacer(Modifier.width(4.dp))
                    Text(
                        text = replyCount.toString(),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                Spacer(Modifier.weight(1f))
                if (canDeletePost) {
                    TextButton(onClick = onDeletePost) {
                        Icon(
                            imageVector = Icons.Filled.Delete,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.error,
                            modifier = Modifier.size(18.dp)
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(
                            text = stringResource(R.string.feeddetail_delete_post),
                            color = MaterialTheme.colorScheme.error
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun FeedReplyRow(
    reply: FeedReplyEntity,
    displayName: String,
    avatarUrl: String?,
    online: Boolean,
    parentDisplayName: String?,
    canDelete: Boolean,
    selected: Boolean,
    onClick: () -> Unit,
    onDelete: () -> Unit,
    onOpenImage: (List<Attachment>, Int) -> Unit,
    onOpenProfile: () -> Unit
) {
    val context = LocalContext.current
    val isChild = reply.parentReplyId != null
    val attachments = remember(reply.attachmentsJson) {
        parseAttachments(reply.attachmentsJson).filter { it.url.isNotBlank() }
    }
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = if (selected) {
            MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.35f)
        } else {
            MaterialTheme.colorScheme.surface
        },
        modifier = Modifier
            .fillMaxWidth()
            .padding(start = if (isChild) 28.dp else 0.dp)
            .clickable { onClick() }
    ) {
        Column(modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top
            ) {
                Box(
                    modifier = Modifier.clickable { onOpenProfile() }
                ) {
                    UserAvatar(
                        url = avatarUrl,
                        displayName = displayName,
                        size = if (isChild) 30.dp else 34.dp,
                        online = online
                    )
                }
                Spacer(Modifier.width(8.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Row(
                            modifier = Modifier.weight(1f),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = displayName,
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.Medium,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f, fill = false)
                            )
                            if (isChild) {
                                Spacer(Modifier.width(4.dp))
                                Text(
                                    text = stringResource(R.string.mention_reply_to, parentDisplayName ?: stringResource(R.string.ui_friend)),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.primary,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f, fill = false)
                                )
                            }
                            Spacer(Modifier.weight(1f))
                        }
                        if (canDelete) {
                            IconButton(
                                onClick = onDelete,
                                modifier = Modifier.size(28.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Filled.Delete,
                                    contentDescription = stringResource(R.string.feeddetail_delete_comment),
                                    tint = MaterialTheme.colorScheme.error
                                        .copy(alpha = 0.8f),
                                    modifier = Modifier.size(15.dp)
                                )
                            }
                        }
                    }
                    Spacer(Modifier.size(4.dp))
                    CatEmojiText(
                        text = reply.content,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                        allowStandaloneLarge = false
                    )
                    if (attachments.isNotEmpty()) {
                        Spacer(Modifier.size(6.dp))
                        FeedImageGrid(
                            attachments = attachments,
                            onImageClick = onOpenImage
                        )
                    }
                    Spacer(Modifier.size(4.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.End
                    ) {
                        Text(
                            text = formatChatTime(context, reply.createdAt),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                                .copy(alpha = 0.75f)
                        )
                    }
                }
            }
        }
    }
}
