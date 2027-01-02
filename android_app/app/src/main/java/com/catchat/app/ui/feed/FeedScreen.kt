@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class,
    androidx.compose.foundation.layout.ExperimentalLayoutApi::class
)

package com.catchat.app.ui.feed
import com.catchat.app.R
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.platform.LocalContext

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Comment
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Explore
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Badge
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.data.local.FeedPostEntity
import com.catchat.app.data.remote.Attachment
import com.catchat.app.ui.common.AuthImage
import com.catchat.app.ui.common.CatEmojiText
import com.catchat.app.ui.common.CompactInputField
import com.catchat.app.ui.common.FullscreenImageViewerDialog
import com.catchat.app.ui.common.TagChip
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.ViewerImageItem
import com.catchat.app.ui.common.computeImageThumbnailDp
import com.catchat.app.ui.common.extractHashtags
import com.catchat.app.ui.common.formatRelativeTime
import com.catchat.app.ui.common.formatUnreadCount
import com.catchat.app.ui.common.parseAttachments
import com.catchat.app.ui.common.parseFeedFilter
import com.catchat.app.ui.common.parseTags
import com.catchat.app.ui.common.showToast
import com.catchat.app.ui.common.splitContentWithHashtags
import com.catchat.app.ui.common.stickerCollectMessageRes
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun FeedScreen(
    container: AppContainer,
    onOpenPost: (String) -> Unit,
    onComposePost: () -> Unit,
    onOpenNotifications: () -> Unit = {},
    onOpenProfile: (String, String) -> Unit = { _, _ -> }
) {
    val context = LocalContext.current
    val focusManager = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    val unreadNotifications by container.feedRepository
        .unreadNotificationCount.collectAsState(initial = 0)
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val botMap = remember(bots) { bots.associateBy { it.id } }
    val userMap = remember(users) { users.associateBy { it.id } }

    var searchText by remember { mutableStateOf("") }
    val filter = remember(searchText) { parseFeedFilter(searchText) }
    val postsFlow = remember(filter.query, filter.tag) {
        container.feedRepository.observeFeed(filter.query, filter.tag)
    }
    val posts by postsFlow.collectAsState(initial = emptyList())

    val listState = rememberLazyListState()
    var refreshing by remember { mutableStateOf(false) }
    var loadingInitial by remember { mutableStateOf(true) }
    var loadingMore by remember { mutableStateOf(false) }
    var hasMore by remember { mutableStateOf(true) }
    var viewerImages by remember { mutableStateOf<List<Attachment>>(emptyList()) }
    var viewerIndex by remember { mutableStateOf(0) }

    LaunchedEffect(filter.query, filter.tag) {
        loadingInitial = true
        hasMore = true
        loadingMore = false
        if (listState.firstVisibleItemIndex > 0) {
            listState.scrollToItem(0)
        }
        delay(180)
        val more = container.feedRepository.refreshFeed(
            before = null,
            limit = 20,
            tag = filter.tag.takeIf { it.isNotBlank() },
            query = filter.query.takeIf { it.isNotBlank() }
        )
        hasMore = more
        loadingInitial = false
    }

    fun refresh() {
        if (refreshing) return
        refreshing = true
        scope.launch {
            val more = container.feedRepository.refreshFeed(
                before = null,
                limit = 20,
                tag = filter.tag.takeIf { it.isNotBlank() },
                query = filter.query.takeIf { it.isNotBlank() }
            )
            hasMore = more
            refreshing = false
        }
    }

    fun loadMore() {
        if (loadingMore || !hasMore) return
        val last = posts.lastOrNull() ?: return
        loadingMore = true
        scope.launch {
            val more = container.feedRepository.refreshFeed(
                before = last.createdAt,
                beforeId = last.id,
                limit = 20,
                tag = filter.tag.takeIf { it.isNotBlank() },
                query = filter.query.takeIf { it.isNotBlank() }
            )
            hasMore = more
            loadingMore = false
        }
    }

    val shouldLoadMore by remember {
        derivedStateOf {
            val info = listState.layoutInfo
            val lastVisible = info.visibleItemsInfo.lastOrNull()?.index ?: -1
            info.totalItemsCount > 0 && lastVisible >= info.totalItemsCount - 2
        }
    }

    LaunchedEffect(shouldLoadMore, loadingInitial) {
        if (shouldLoadMore && !loadingInitial) {
            loadMore()
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text(stringResource(R.string.feed_title), fontWeight = FontWeight.Bold)
                        Text(
                            text = stringResource(R.string.feed_subtitle),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                },
                actions = {
                    Box(
                        modifier = Modifier.size(40.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        IconButton(
                            onClick = onOpenNotifications,
                            modifier = Modifier.size(38.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Filled.Notifications,
                                contentDescription = stringResource(R.string.feed_notifications)
                            )
                        }
                        if (unreadNotifications > 0) {
                            Badge(
                                modifier = Modifier
                                    .align(Alignment.TopEnd)
                                    .offset(x = 2.dp, y = (-1).dp)
                            ) {
                                Text(
                                    formatUnreadCount(unreadNotifications),
                                    maxLines = 1
                                )
                            }
                        }
                    }
                    IconButton(
                        onClick = onComposePost,
                        modifier = Modifier.size(40.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Filled.Add,
                            contentDescription = stringResource(R.string.feed_compose)
                        )
                    }
                    Spacer(Modifier.width(4.dp))
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.background
                )
            )
        }
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            CompactInputField(
                value = searchText,
                onValueChange = { searchText = it },
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                placeholder = stringResource(R.string.feed_search_placeholder),
                leadingIcon = {
                    Icon(
                        imageVector = Icons.Filled.Search,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(18.dp)
                    )
                },
                trailingIcon = {
                    if (searchText.isNotEmpty()) {
                        Box(
                            modifier = Modifier
                                .size(22.dp)
                                .clip(RoundedCornerShape(50))
                                .clickable { searchText = "" },
                            contentAlignment = Alignment.Center
                        ) {
                            Icon(
                                imageVector = Icons.Filled.Close,
                                contentDescription = stringResource(R.string.feed_clear_filter),
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(16.dp)
                            )
                        }
                    }
                },
                singleLine = true,
                maxLines = 1,
                keyboardOptions = KeyboardOptions(
                    imeAction = ImeAction.Search
                ),
                keyboardActions = KeyboardActions(
                    onSearch = { focusManager.clearFocus() }
                )
            )
            if (filter.tag.isNotBlank() || filter.query.isNotBlank()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 16.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    if (filter.tag.isNotBlank()) {
                        TagChip(text = "#${filter.tag}", selected = true)
                        Spacer(Modifier.width(8.dp))
                    }
                    if (filter.query.isNotBlank()) {
                        Text(
                            text = stringResource(R.string.feed_keyword, filter.query),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f)
                        )
                    } else {
                        Spacer(Modifier.weight(1f))
                    }
                    TextButton(onClick = { searchText = "" }) {
                        Text(stringResource(R.string.feed_clear_filter))
                    }
                }
            }

            PullToRefreshBox(
                isRefreshing = refreshing,
                onRefresh = { refresh() },
                modifier = Modifier.fillMaxSize()
            ) {
                LazyColumn(
                    state = listState,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    if (loadingInitial && posts.isEmpty()) {
                        item(key = "loading") {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 80.dp),
                                contentAlignment = Alignment.Center
                            ) {
                                CircularProgressIndicator()
                            }
                        }
                    } else if (posts.isEmpty()) {
                        item(key = "empty") {
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 80.dp),
                                horizontalAlignment = Alignment.CenterHorizontally
                            ) {
                                Icon(
                                    imageVector = Icons.Filled.Explore,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.45f),
                                    modifier = Modifier.size(56.dp)
                                )
                                Spacer(Modifier.height(10.dp))
                                Text(
                                    text = if (filter.tag.isNotBlank() || filter.query.isNotBlank()) {
                                        stringResource(R.string.feed_empty_search)
                                    } else {
                                        stringResource(R.string.feed_empty)
                                    },
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                if (filter.tag.isBlank() && filter.query.isBlank()) {
                                    Text(
                                        text = stringResource(R.string.feed_empty_hint),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.8f)
                                    )
                                }
                            }
                        }
                    } else {
                        items(
                            items = posts,
                            key = { it.id }
                        ) { post ->
                            val liveBot = if (post.authorType == "bot") {
                                botMap[post.authorId]
                            } else {
                                null
                            }
                            val liveUser = if (post.authorType != "bot") {
                                userMap[post.authorId]
                            } else {
                                null
                            }
                            FeedPostCard(
                                post = post,
                                displayName = liveBot?.displayName?.takeIf { it.isNotBlank() }
                                    ?: liveUser?.displayName?.takeIf { it.isNotBlank() }
                                    ?: post.authorName.ifBlank { stringResource(R.string.feed_friend) },
                                avatarUrl = liveBot?.avatarUrl
                                    ?: liveUser?.avatarUrl
                                    ?: post.authorAvatarUrl,
                                authorOnline = liveBot?.online ?: liveUser?.online ?: false,
                                onOpenDetail = { onOpenPost(post.id) },
                                onOpenAuthorProfile = {
                                    onOpenProfile(
                                        post.authorType,
                                        post.authorId
                                    )
                                },
                                onTagClick = { tag -> searchText = "#$tag" },
                                onToggleLike = {
                                    scope.launch {
                                        container.feedRepository.toggleLike(post.id)
                                    }
                                },
                                onOpenImage = { images, index ->
                                    viewerImages = images
                                    viewerIndex = index
                                }
                            )
                        }
                        item(key = "footer") {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 12.dp),
                                contentAlignment = Alignment.Center
                            ) {
                                when {
                                    loadingMore -> CircularProgressIndicator(
                                        modifier = Modifier.size(22.dp),
                                        strokeWidth = 2.dp
                                    )
                                    hasMore -> TextButton(onClick = { loadMore() }) {
                                        Text(stringResource(R.string.feed_load_more))
                                    }
                                    else -> Text(
                                        text = stringResource(R.string.feed_no_more),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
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
private fun FeedPostCard(
    post: FeedPostEntity,
    displayName: String,
    avatarUrl: String?,
    authorOnline: Boolean,
    onOpenDetail: () -> Unit,
    onOpenAuthorProfile: () -> Unit,
    onTagClick: (String) -> Unit,
    onToggleLike: () -> Unit,
    onOpenImage: (List<Attachment>, Int) -> Unit
) {
    val attachments = remember(post.attachmentsJson) {
        parseAttachments(post.attachmentsJson).filter { it.url.isNotBlank() }
    }
    val tags = remember(post.tagsJson) { parseTags(post.tagsJson) }
    val segments = remember(post.content) { splitContentWithHashtags(post.content) }
    val tagsInContent = remember(post.content) { extractHashtags(post.content) }
    val extraTags = tags.filterNot { it in tagsInContent }
    val primaryColor = MaterialTheme.colorScheme.primary
    val contentAnnotated = remember(post.content, primaryColor) {
        buildAnnotatedString {
            for (segment in segments) {
                if (segment.isTag) {
                    val tag = segment.tag
                    withLink(
                        LinkAnnotation.Clickable(
                            tag = "TAG",
                            linkInteractionListener = { onTagClick(tag) }
                        )
                    ) {
                        withStyle(
                            SpanStyle(
                                color = primaryColor,
                                fontWeight = FontWeight.SemiBold
                            )
                        ) {
                            append(segment.text)
                        }
                    }
                } else {
                    withLink(
                        LinkAnnotation.Clickable(
                            tag = "OPEN",
                            linkInteractionListener = { onOpenDetail() }
                        )
                    ) {
                        append(segment.text)
                    }
                }
            }
        }
    }

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.surface,
        modifier = Modifier
            .fillMaxWidth()
            .clickable { onOpenDetail() }
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    modifier = Modifier
                        .clickable { onOpenAuthorProfile() }
                ) {
                    UserAvatar(
                        url = avatarUrl,
                        displayName = displayName,
                        size = 42.dp,
                        online = authorOnline
                    )
                }
                Spacer(Modifier.width(10.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = displayName,
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.clickable {
                            onOpenAuthorProfile()
                        }
                    )
                    Spacer(Modifier.height(1.dp))
                    Text(
                        text = formatRelativeTime(LocalContext.current, post.createdAt),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
            if (post.content.isNotBlank()) {
                Spacer(Modifier.height(10.dp))
                CatEmojiText(
                    text = post.content,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurface,
                    allowStandaloneLarge = false
                )
            }
            if (extraTags.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    extraTags.forEach { tag ->
                        TagChip(
                            text = "#$tag",
                            onClick = { onTagClick(tag) }
                        )
                    }
                }
            }
            if (attachments.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                FeedImageGrid(
                    attachments = attachments,
                    onImageClick = onOpenImage
                )
            }
            Spacer(Modifier.height(8.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Row(
                    modifier = Modifier
                        .clickable { onToggleLike() }
                        .padding(horizontal = 6.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Icon(
                        imageVector = if (post.likedByMe) {
                            Icons.Filled.Favorite
                        } else {
                            Icons.Filled.FavoriteBorder
                        },
                        contentDescription = stringResource(if (post.likedByMe) R.string.feed_unlike else R.string.feed_like),
                        tint = if (post.likedByMe) {
                            Color(0xFFFF4D6D)
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                        modifier = Modifier.size(20.dp)
                    )
                    Spacer(Modifier.width(4.dp))
                    Text(
                        text = post.likeCount.toString(),
                        style = MaterialTheme.typography.labelMedium,
                        color = if (post.likedByMe) {
                            Color(0xFFFF4D6D)
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        }
                    )
                }
                Spacer(Modifier.width(12.dp))
                Row(
                    modifier = Modifier
                        .clickable { onOpenDetail() }
                        .padding(horizontal = 6.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Icon(
                        imageVector = Icons.AutoMirrored.Filled.Comment,
                        contentDescription = stringResource(R.string.feed_comment),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(20.dp)
                    )
                    Spacer(Modifier.width(4.dp))
                    Text(
                        text = post.replyCount.toString(),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
        }
    }
}

@Composable
fun FeedImageGrid(
    attachments: List<Attachment>,
    onImageClick: (List<Attachment>, Int) -> Unit,
    modifier: Modifier = Modifier
) {
    val images = attachments.filter { it.url.isNotBlank() }.take(9)
    if (images.isEmpty()) return
    if (images.size == 1) {
        val attachment = images.first()
        val hasMetadata =
            (attachment.width ?: 0) > 0 && (attachment.height ?: 0) > 0
        val (thumbW, thumbH) = computeImageThumbnailDp(
            attachment.width,
            attachment.height
        )
        val thumbnailModifier = if (hasMetadata) {
            Modifier
                .width(thumbW.dp)
                .height(thumbH.dp)
        } else {
            Modifier
                .widthIn(min = 100.dp, max = 220.dp)
                .heightIn(min = 80.dp, max = 260.dp)
        }
        AuthImage(
            model = attachment.url,
            contentDescription = attachment.filename.ifBlank {
                stringResource(R.string.feed_image_desc)
            },
            modifier = thumbnailModifier,
            shape = RoundedCornerShape(12.dp),
            contentScale = ContentScale.Fit,
            onClick = { onImageClick(images, 0) }
        )
    } else {
        val columns = if (images.size <= 4) 2 else 3
        Column(
            modifier = modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(4.dp)
        ) {
            images.chunked(columns).forEach { rowItems ->
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    rowItems.forEach { attachment ->
                        val imageIndex = images.indexOf(attachment)
                        AuthImage(
                            model = attachment.url,
                            contentDescription = attachment.filename.ifBlank {
                                stringResource(R.string.feed_image_desc)
                            },
                            modifier = Modifier
                                .weight(1f)
                                .aspectRatio(1f),
                            shape = RoundedCornerShape(8.dp),
                            contentScale = ContentScale.Crop,
                            onClick = { onImageClick(images, imageIndex) }
                        )
                    }
                    repeat(columns - rowItems.size) {
                        Spacer(
                            modifier = Modifier
                                .weight(1f)
                                .aspectRatio(1f)
                        )
                    }
                }
            }
        }
    }
}
