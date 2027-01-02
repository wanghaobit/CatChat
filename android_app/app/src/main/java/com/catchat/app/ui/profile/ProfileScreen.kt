@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.profile
import com.catchat.app.ui.common.localizedApiErrorMessage
import com.catchat.app.R
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.platform.LocalContext

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.FeedPost
import com.catchat.app.data.remote.ProfileDetail
import com.catchat.app.data.remote.ProfileStats
import com.catchat.app.ui.common.BotStatusPill
import com.catchat.app.ui.common.FullscreenImageViewerDialog
import com.catchat.app.ui.common.TagChip
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.formatBotStatusLabel
import com.catchat.app.ui.common.formatRelativeTime
import com.catchat.app.ui.common.showToast
import com.catchat.app.ui.feed.FeedImageGrid
import kotlinx.coroutines.launch

@Composable
fun ProfileScreen(
    container: AppContainer,
    actorType: String,
    actorId: String,
    onBack: () -> Unit,
    onOpenChat: (String) -> Unit,
    onOpenAdminBot: (String) -> Unit = {},
    onOpenPost: (String) -> Unit = {}
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val currentUser = remember { container.prefs.currentUser() }
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())

    var profile by remember(actorType, actorId) {
        mutableStateOf<ProfileDetail?>(null)
    }
    var stats by remember(actorType, actorId) { mutableStateOf(ProfileStats()) }
    var canAdminConfigureBot by remember(actorType, actorId) {
        mutableStateOf(false)
    }
    var loading by remember(actorType, actorId) { mutableStateOf(true) }
    var errorText by remember(actorType, actorId) { mutableStateOf<String?>(null) }
    var posts by remember(actorType, actorId) {
        mutableStateOf<List<FeedPost>>(emptyList())
    }
    var postsHasMore by remember(actorType, actorId) { mutableStateOf(false) }
    var loadingPosts by remember(actorType, actorId) { mutableStateOf(false) }
    var openingDirect by remember { mutableStateOf(false) }
    var viewerImageUrl by remember { mutableStateOf<String?>(null) }
    var showEditProfile by remember { mutableStateOf(false) }
    var editDisplayName by remember { mutableStateOf("") }
    var editBio by remember { mutableStateOf("") }
    var savingProfile by remember { mutableStateOf(false) }

    suspend fun fetchProfile() {
        loading = true
        errorText = null
        try {
            val response = container.apiClient.getProfile(actorType, actorId)
            profile = response.profile
            stats = response.stats
            canAdminConfigureBot = response.canAdminConfigureBot
            val realId = response.profile.id.ifBlank { actorId }
            val feed = container.apiClient.getFeedPosts(
                limit = 20,
                authorType = actorType,
                authorId = realId
            )
            posts = feed.posts
            postsHasMore = feed.hasMore
        } catch (error: Exception) {
            errorText = (error as? ApiException)?.message
                ?: error.message
                ?: context.getString(R.string.profile_load_failed)
        } finally {
            loading = false
        }
    }

    LaunchedEffect(actorType, actorId) {
        fetchProfile()
    }

    val liveBot = if (actorType == "bot") {
        bots.firstOrNull {
            it.id == actorId ||
                it.id == profile?.id ||
                it.accountId == actorId
        }
    } else {
        null
    }
    val liveUser = if (actorType == "user") {
        users.firstOrNull { it.id == profile?.id || it.id == actorId }
    } else {
        null
    }
    val displayName = liveBot?.displayName?.takeIf { it.isNotBlank() }
        ?: liveUser?.displayName?.takeIf { it.isNotBlank() }
        ?: profile?.displayName?.takeIf { it.isNotBlank() }
        ?: actorId.ifBlank { context.getString(R.string.profile_user_fallback) }
    val bio = when {
        liveBot != null -> liveBot.bio
        liveUser != null -> liveUser.bio
        else -> profile?.bio.orEmpty()
    }
    val avatarUrl = liveBot?.avatarUrl
        ?: liveUser?.avatarUrl
        ?: profile?.avatarUrl
    val online = liveBot?.online ?: liveUser?.online ?: profile?.online ?: false
    val statusEmoji = liveBot?.statusEmoji ?: profile?.statusEmoji.orEmpty()
    val statusText = liveBot?.statusText ?: profile?.statusText.orEmpty()
    val statusLabel = formatBotStatusLabel(statusEmoji, statusText)
    val realActorId = profile?.id?.takeIf { it.isNotBlank() } ?: actorId
    val isSelf = actorType == "user" && currentUser?.id == realActorId
    val isAdmin = currentUser?.role == "admin"

    fun loadMorePosts() {
        if (loadingPosts || !postsHasMore) return
        loadingPosts = true
        scope.launch {
            try {
                val last = posts.lastOrNull()
                val response = container.apiClient.getFeedPosts(
                    before = last?.createdAt,
                    beforeId = last?.id,
                    limit = 20,
                    authorType = actorType,
                    authorId = realActorId
                )
                val existing = posts.map { it.id }.toSet()
                posts = posts + response.posts.filterNot { it.id in existing }
                postsHasMore = response.hasMore
            } catch (error: Exception) {
                showToast(
                    context,
                    context.getString(
                        R.string.profile_load_posts_failed,
                        localizedApiErrorMessage(context, error)
                    )
                )
            } finally {
                loadingPosts = false
            }
        }
    }

    fun openDirectChat() {
        if (openingDirect) return
        openingDirect = true
        scope.launch {
            try {
                val conversation = container.chatRepository.openDirectConversation(
                    userId = realActorId.takeIf { actorType == "user" },
                    botId = realActorId.takeIf { actorType == "bot" }
                )
                onOpenChat(conversation.id)
            } catch (error: Exception) {
                showToast(
                    context,
                    context.getString(
                        R.string.profile_open_chat_failed,
                        localizedApiErrorMessage(context, error)
                    )
                )
            } finally {
                openingDirect = false
            }
        }
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            TopAppBar(
                title = {
                    Text(
                        text = stringResource(R.string.profile_title),
                        fontWeight = FontWeight.SemiBold
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = stringResource(R.string.common_back)
                        )
                    }
                },
                actions = {
                    if (isAdmin && actorType == "bot" && canAdminConfigureBot) {
                        TextButton(
                            onClick = { onOpenAdminBot(realActorId) }
                        ) {
                            Text(stringResource(R.string.profile_edit_config))
                        }
                    } else if (isSelf) {
                        TextButton(
                            onClick = {
                                editDisplayName = profile?.displayName.orEmpty()
                                editBio = profile?.bio.orEmpty()
                                showEditProfile = true
                            }
                        ) {
                            Text(stringResource(R.string.common_edit))
                        }
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.background
                )
            )
        }
    ) { innerPadding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            if (loading && profile == null) {
                CircularProgressIndicator(
                    modifier = Modifier.align(Alignment.Center)
                )
            } else if (errorText != null && profile == null) {
                Column(
                    modifier = Modifier.align(Alignment.Center),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    Text(
                        text = errorText ?: stringResource(R.string.profile_load_failed),
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    Spacer(Modifier.height(8.dp))
                    TextButton(onClick = { scope.launch { fetchProfile() } }) {
                        Text(stringResource(R.string.common_retry))
                    }
                }
            } else {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(
                        horizontal = 14.dp,
                        vertical = 10.dp
                    ),
                    verticalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    item(key = "profile_header") {
                        Surface(
                            shape = RoundedCornerShape(18.dp),
                            color = MaterialTheme.colorScheme.surface,
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(18.dp),
                                horizontalAlignment = Alignment.CenterHorizontally
                            ) {
                                Box(
                                    modifier = Modifier.then(
                                        if (!avatarUrl.isNullOrBlank()) {
                                            Modifier.clickable {
                                                viewerImageUrl = avatarUrl
                                            }
                                        } else {
                                            Modifier
                                        }
                                    )
                                ) {
                                    UserAvatar(
                                        url = avatarUrl,
                                        displayName = displayName,
                                        size = 96.dp,
                                        online = online
                                    )
                                }
                                Spacer(Modifier.height(10.dp))
                                Text(
                                    text = displayName,
                                    style = MaterialTheme.typography.titleLarge,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                if (statusLabel.isNotBlank()) {
                                    Spacer(Modifier.height(6.dp))
                                    BotStatusPill(
                                        emoji = statusEmoji,
                                        text = statusText
                                    )
                                }
                                Spacer(Modifier.height(8.dp))
                                Text(
                                    text = if (bio.isNotBlank()) {
                                        bio
                                    } else {
                                        stringResource(R.string.profile_no_bio)
                                    },
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = if (bio.isNotBlank()) {
                                        MaterialTheme.colorScheme.onSurface
                                    } else {
                                        MaterialTheme.colorScheme.onSurfaceVariant.copy(
                                            alpha = 0.72f
                                        )
                                    }
                                )
                                Spacer(Modifier.height(14.dp))
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                                ) {
                                    if (!isSelf) {
                                        Button(
                                            onClick = { openDirectChat() },
                                            enabled = !openingDirect,
                                            modifier = Modifier.weight(1f)
                                        ) {
                                            if (openingDirect) {
                                                CircularProgressIndicator(
                                                    modifier = Modifier.size(16.dp),
                                                    strokeWidth = 2.dp,
                                                    color = MaterialTheme.colorScheme.onPrimary
                                                )
                                                Spacer(Modifier.width(6.dp))
                                            }
                                            Text(stringResource(R.string.profile_send_dm))
                                        }
                                    }
                                    if (isSelf) {
                                        OutlinedButton(
                                            onClick = {
                                                editDisplayName = profile?.displayName.orEmpty()
                                                editBio = profile?.bio.orEmpty()
                                                showEditProfile = true
                                            },
                                            modifier = Modifier.weight(1f)
                                        ) {
                                            Text(stringResource(R.string.common_edit))
                                        }
                                    }
                                    if (isAdmin && actorType == "bot") {
                                        OutlinedButton(
                                            onClick = { onOpenAdminBot(realActorId) },
                                            modifier = Modifier.weight(1f)
                                        ) {
                                            Text(stringResource(R.string.profile_edit_config))
                                        }
                                    }
                                }
                            }
                        }
                    }

                    item(key = "profile_stats") {
                        Text(
                            text = stringResource(R.string.profile_posts_title, maxOf(stats.feedPostCount, posts.size)),
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.padding(horizontal = 4.dp)
                        )
                    }

                    if (posts.isEmpty() && !loading) {
                        item(key = "profile_posts_empty") {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 30.dp),
                                contentAlignment = Alignment.Center
                            ) {
                                Text(
                                    text = stringResource(R.string.profile_no_posts),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }
                        }
                    } else {
                        items(
                            items = posts,
                            key = { it.id }
                        ) { post ->
                            ProfilePostCard(
                                post = post,
                                onClick = { onOpenPost(post.id) },
                                onOpenImage = { url -> viewerImageUrl = url }
                            )
                        }
                    }

                    if (postsHasMore) {
                        item(key = "profile_posts_more") {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 8.dp),
                                contentAlignment = Alignment.Center
                            ) {
                                if (loadingPosts) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(22.dp),
                                        strokeWidth = 2.dp
                                    )
                                } else {
                                    TextButton(onClick = { loadMorePosts() }) {
                                        Text(stringResource(R.string.profile_load_more_posts))
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    viewerImageUrl?.let { url ->
        if (url.isNotBlank()) {
            FullscreenImageViewerDialog(
                imageUrlOrLocalPath = url,
                filename = null,
                mediaRepository = container.mediaRepository,
                onDismiss = { viewerImageUrl = null }
            )
        }
    }

    if (showEditProfile) {
        AlertDialog(
            onDismissRequest = {
                if (!savingProfile) showEditProfile = false
            },
            title = { Text(stringResource(R.string.common_edit)) },
            text = {
                Column {
                    OutlinedTextField(
                        value = editDisplayName,
                        onValueChange = { editDisplayName = it },
                        label = { Text(stringResource(R.string.profile_nickname)) },
                        singleLine = true,
                        enabled = !savingProfile,
                        modifier = Modifier.fillMaxWidth()
                    )
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = editBio,
                        onValueChange = { editBio = it },
                        label = { Text(stringResource(R.string.profile_bio)) },
                        enabled = !savingProfile,
                        modifier = Modifier.fillMaxWidth()
                    )
                }
            },
            confirmButton = {
                TextButton(
                    enabled = !savingProfile && editDisplayName.isNotBlank(),
                    onClick = {
                        savingProfile = true
                        scope.launch {
                            try {
                                container.apiClient.updateMe(
                                    displayName = editDisplayName.trim(),
                                    bio = editBio.trim()
                                )
                                container.authRepository.refreshMe()
                                showEditProfile = false
                                fetchProfile()
                            } catch (error: Exception) {
                                showToast(
                                    context,
                                    context.getString(
                                        R.string.common_save_failed,
                                        localizedApiErrorMessage(context, error)
                                    )
                                )
                            } finally {
                                savingProfile = false
                            }
                        }
                    }
                ) {
                    if (savingProfile) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                    } else {
                        Text(stringResource(R.string.common_save))
                    }
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !savingProfile,
                    onClick = { showEditProfile = false }
                ) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }
}

@Composable
private fun ProfilePostCard(
    post: FeedPost,
    onClick: () -> Unit,
    onOpenImage: (String) -> Unit
) {
    val context = LocalContext.current
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.surface,
        modifier = Modifier
            .fillMaxWidth()
            .clickable { onClick() }
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = formatRelativeTime(context, post.createdAt),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f)
                )
                Text(
                    text = stringResource(R.string.profile_likes_comments, post.likeCount, post.replyCount),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            if (post.content.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                Text(
                    text = post.content,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurface
                )
            }
            if (post.tags.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                Row(
                    horizontalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    post.tags.take(4).forEach { tag ->
                        TagChip(text = "#$tag")
                    }
                }
            }
            val images = post.attachments.filter { it.url.isNotBlank() }
            if (images.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                FeedImageGrid(
                    attachments = images,
                    onImageClick = { gridImages, index ->
                        val target = gridImages.getOrNull(index)
                        if (target != null) {
                            onOpenImage(target.url)
                        }
                    }
                )
            }
        }
    }
}
