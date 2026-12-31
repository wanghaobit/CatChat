@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.feed
import com.catchat.app.R
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.platform.LocalContext

import androidx.compose.foundation.background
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.data.remote.FeedNotification
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.feedNotificationActionText
import com.catchat.app.ui.common.languageTagFor
import com.catchat.app.ui.common.formatRelativeTime
import com.catchat.app.ui.common.showToast
import kotlinx.coroutines.launch

@Composable
fun FeedNotificationsScreen(
    container: AppContainer,
    onBack: () -> Unit,
    onOpenPost: (String, String?) -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val unreadCount by container.feedRepository.unreadNotificationCount
        .collectAsState(initial = 0)
    var notifications by remember { mutableStateOf<List<FeedNotification>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var loadingMore by remember { mutableStateOf(false) }
    var hasMore by remember { mutableStateOf(false) }
    var errorText by remember { mutableStateOf<String?>(null) }

    suspend fun loadInitial() {
        loading = true
        errorText = null
        val response = container.feedRepository.loadFeedNotifications(limit = 30)
        if (response != null) {
            notifications = response.notifications
            hasMore = response.hasMore
        } else {
            errorText = context.getString(R.string.notif_load_failed)
        }
        loading = false
    }

    LaunchedEffect(Unit) {
        loadInitial()
    }

    fun markAllRead() {
        if (unreadCount <= 0 && notifications.none { !it.read }) return
        scope.launch {
            val ok = container.feedRepository.markFeedNotificationsRead(all = true)
            if (ok) {
                notifications = notifications.map { it.copy(read = true) }
            } else {
                showToast(context, context.getString(R.string.notif_mark_failed))
            }
        }
    }

    fun openNotification(notification: FeedNotification) {
        if (!notification.read) {
            notifications = notifications.map {
                if (it.id == notification.id) it.copy(read = true) else it
            }
            scope.launch {
                container.feedRepository.markFeedNotificationsRead(
                    all = false,
                    ids = listOf(notification.id)
                )
            }
        }
        if (notification.postId.isNotBlank()) {
            onOpenPost(notification.postId, notification.replyId)
        }
    }

    fun loadMore() {
        if (loadingMore || !hasMore) return
        val last = notifications.lastOrNull() ?: return
        loadingMore = true
        scope.launch {
            val response = container.feedRepository.loadFeedNotifications(
                limit = 30,
                before = last.createdAt,
                beforeId = last.id
            )
            if (response != null) {
                val existing = notifications.map { it.id }.toSet()
                notifications = notifications +
                    response.notifications.filterNot { it.id in existing }
                hasMore = response.hasMore
            }
            loadingMore = false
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
                        text = stringResource(R.string.notif_title),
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
                    TextButton(
                        onClick = { markAllRead() },
                        enabled = unreadCount > 0 || notifications.any { !it.read }
                    ) {
                        Text(stringResource(R.string.notif_mark_all))
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.surface
                )
            )
        }
    ) { innerPadding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            when {
                loading && notifications.isEmpty() -> {
                    CircularProgressIndicator(
                        modifier = Modifier.align(Alignment.Center)
                    )
                }
                errorText != null && notifications.isEmpty() -> {
                    Column(
                        modifier = Modifier.align(Alignment.Center),
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Text(
                            text = errorText ?: stringResource(R.string.profile_load_failed),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Spacer(Modifier.height(8.dp))
                        TextButton(onClick = { scope.launch { loadInitial() } }) {
                            Text(stringResource(R.string.common_retry))
                        }
                    }
                }
                notifications.isEmpty() -> {
                    Column(
                        modifier = Modifier.align(Alignment.Center),
                        horizontalAlignment = Alignment.CenterHorizontally
                    ) {
                        Text(
                            text = stringResource(R.string.notif_empty),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(
                            text = stringResource(R.string.notif_empty_hint),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(
                                alpha = 0.75f
                            )
                        )
                    }
                }
                else -> {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        contentPadding = PaddingValues(
                            horizontal = 12.dp,
                            vertical = 8.dp
                        ),
                        verticalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        items(
                            items = notifications,
                            key = { it.id }
                        ) { notification ->
                            NotificationRow(
                                notification = notification,
                                onClick = { openNotification(notification) }
                            )
                        }
                        if (hasMore) {
                            item(key = "notifications_more") {
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 8.dp),
                                    contentAlignment = Alignment.Center
                                ) {
                                    if (loadingMore) {
                                        CircularProgressIndicator(
                                            modifier = Modifier.size(20.dp),
                                            strokeWidth = 2.dp
                                        )
                                    } else {
                                        TextButton(onClick = { loadMore() }) {
                                            Text(stringResource(R.string.feed_load_more))
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun NotificationRow(
    notification: FeedNotification,
    onClick: () -> Unit
) {
    val context = LocalContext.current
    val unread = !notification.read
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = if (unread) {
            MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.35f)
        } else {
            MaterialTheme.colorScheme.surface
        },
        modifier = Modifier
            .fillMaxWidth()
            .clickable { onClick() }
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            UserAvatar(
                url = notification.actor.avatarUrl,
                displayName = notification.actor.displayName.ifBlank { stringResource(R.string.feed_friend) },
                size = 42.dp,
                online = notification.actor.online
            )
            Spacer(Modifier.width(10.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = feedNotificationActionText(
                        kind = notification.kind,
                        actorName = notification.actor.displayName,
                        preview = notification.preview,
                        languageTag = languageTagFor(context)
                    ),
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = if (unread) FontWeight.SemiBold else FontWeight.Normal,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis
                )
                Spacer(Modifier.height(3.dp))
                Text(
                    text = formatRelativeTime(context, notification.createdAt),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            if (unread) {
                Spacer(Modifier.width(8.dp))
                Box(
                    modifier = Modifier
                        .size(9.dp)
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.error)
                )
            }
        }
    }
}
