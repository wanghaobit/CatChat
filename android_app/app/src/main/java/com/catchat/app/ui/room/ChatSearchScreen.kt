@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class
)

package com.catchat.app.ui.room
import com.catchat.app.ui.common.languageTagFor
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.FileDownload
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.data.local.MessageEntity
import com.catchat.app.data.remote.guessMimeType
import com.catchat.app.data.repo.MediaFileNames
import com.catchat.app.data.repo.openFileWithSystem
import com.catchat.app.ui.common.AuthImage
import com.catchat.app.ui.common.FullscreenImageViewerDialog
import com.catchat.app.ui.common.UserAvatar
import com.catchat.app.ui.common.ViewerImageItem
import com.catchat.app.ui.common.conversationTitle
import com.catchat.app.ui.common.formatByteSize
import com.catchat.app.ui.common.formatChatTime
import com.catchat.app.ui.common.formatDateGroupLabel
import com.catchat.app.ui.common.groupMessagesByDate
import com.catchat.app.ui.common.messagePreviewText
import com.catchat.app.ui.common.parseSingleAttachment
import com.catchat.app.ui.common.showToast
import com.catchat.app.ui.common.stickerCollectMessageRes
import java.io.File
import java.util.Locale
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private enum class HistoryTab(val label: String) {
    ALL(""),
    IMAGES(""),
    FILES("")
}

@Composable
fun ChatSearchScreen(
    container: AppContainer,
    conversationId: String,
    onBack: () -> Unit,
    onMessageSelected: (String) -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val conversation by remember(conversationId) {
        container.chatRepository.observeConversation(conversationId)
    }.collectAsState(initial = null)
    val images by remember(conversationId) {
        container.chatRepository.observeMessagesByType(
            conversationId,
            "image"
        )
    }.collectAsState(initial = emptyList())
    val files by remember(conversationId) {
        container.chatRepository.observeMessagesByType(
            conversationId,
            "file"
        )
    }.collectAsState(initial = emptyList())
    val currentUserId = remember { container.prefs.currentUser()?.id }
    val title = conversation?.let { conversationTitle(it, currentUserId) } ?: stringResource(R.string.chat_title)

    var tab by remember { mutableStateOf(HistoryTab.ALL) }
    var showClearConfirm by remember { mutableStateOf(false) }
    var viewerImage by remember { mutableStateOf<MessageEntity?>(null) }

    var query by remember { mutableStateOf("") }
    var results by remember { mutableStateOf<List<MessageEntity>>(emptyList()) }
    var localSearching by remember { mutableStateOf(false) }
    var remoteSearching by remember { mutableStateOf(false) }
    var remoteSearched by remember { mutableStateOf(false) }

    var imageLoadingMore by remember { mutableStateOf(false) }
    var imageHasMore by remember { mutableStateOf(true) }
    var fileLoadingMore by remember { mutableStateOf(false) }
    var fileHasMore by remember { mutableStateOf(true) }

    fun loadMoreImages() {
        if (imageLoadingMore) return
        imageLoadingMore = true
        scope.launch {
            val oldest = images.lastOrNull()
            val hasMore = runCatching {
                container.chatRepository.syncTypedHistory(
                    conversationId = conversationId,
                    type = "image",
                    before = oldest?.createdAt,
                    beforeId = oldest?.let { it.serverId ?: it.id }
                )
            }.getOrDefault(false)
            imageHasMore = hasMore
            imageLoadingMore = false
        }
    }

    fun loadMoreFiles() {
        if (fileLoadingMore) return
        fileLoadingMore = true
        scope.launch {
            val oldest = files.lastOrNull()
            val hasMore = runCatching {
                container.chatRepository.syncTypedHistory(
                    conversationId = conversationId,
                    type = "file",
                    before = oldest?.createdAt,
                    beforeId = oldest?.let { it.serverId ?: it.id }
                )
            }.getOrDefault(false)
            fileHasMore = hasMore
            fileLoadingMore = false
        }
    }

    LaunchedEffect(query) {
        val keyword = query.trim()
        remoteSearched = false
        if (keyword.isEmpty()) {
            results = emptyList()
            localSearching = false
            return@LaunchedEffect
        }
        localSearching = true
        delay(150)
        results = runCatching {
            container.chatRepository.searchMessagesInConversation(
                conversationId = conversationId,
                query = keyword,
                includeRemote = false
            )
        }.getOrDefault(emptyList())
        localSearching = false
    }

    LaunchedEffect(tab) {
        when (tab) {
            HistoryTab.IMAGES -> {
                if (images.isEmpty() && !imageLoadingMore) {
                    loadMoreImages()
                }
            }
            HistoryTab.FILES -> {
                if (files.isEmpty() && !fileLoadingMore) {
                    loadMoreFiles()
                }
            }
            HistoryTab.ALL -> Unit
        }
    }

    fun searchRemote() {
        val keyword = query.trim()
        if (keyword.isEmpty() || remoteSearching) return
        remoteSearching = true
        scope.launch {
            results = runCatching {
                container.chatRepository.searchMessagesInConversation(
                    conversationId = conversationId,
                    query = keyword,
                    includeRemote = true
                )
            }.getOrDefault(results)
            remoteSearching = false
            remoteSearched = true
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
                        Text(stringResource(R.string.chat_search_title), fontWeight = FontWeight.SemiBold)
                        Text(
                            text = title,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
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
                    IconButton(onClick = { showClearConfirm = true }) {
                        Icon(
                            imageVector = Icons.Filled.Delete,
                            contentDescription = stringResource(R.string.chat_search_clear_local)
                        )
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.surface
                )
            )
        }
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
        ) {
            TabRow(selectedTabIndex = tab.ordinal) {
                HistoryTab.entries.forEach { item ->
                    Tab(
                        selected = tab == item,
                        onClick = { tab = item },
                        text = {
                                Text(
                                    stringResource(
                                        when (item) {
                                            HistoryTab.ALL -> R.string.search_all
                                            HistoryTab.IMAGES -> R.string.search_images
                                            HistoryTab.FILES -> R.string.search_files
                                        }
                                    )
                                )
                            }
                    )
                }
            }
            when (tab) {
                HistoryTab.ALL -> {
                    SearchAllTab(
                        query = query,
                        onQueryChange = { query = it },
                        results = results,
                        localSearching = localSearching,
                        remoteSearching = remoteSearching,
                        remoteSearched = remoteSearched,
                        onSearchRemote = { searchRemote() },
                        onMessageSelected = onMessageSelected
                    )
                }
                HistoryTab.IMAGES -> {
                    ImageHistoryTab(
                        images = images,
                        loadingMore = imageLoadingMore,
                        hasMore = imageHasMore,
                        onLoadMore = { loadMoreImages() },
                        onOpen = { viewerImage = it }
                    )
                }
                HistoryTab.FILES -> {
                    FileHistoryTab(
                        container = container,
                        files = files,
                        loadingMore = fileLoadingMore,
                        hasMore = fileHasMore,
                        onLoadMore = { loadMoreFiles() },
                        onLocate = { message ->
                            onMessageSelected(message.serverId ?: message.id)
                        }
                    )
                }
            }
        }
    }

    if (showClearConfirm) {
        AlertDialog(
            onDismissRequest = { showClearConfirm = false },
            title = { Text(stringResource(R.string.chat_search_clear_local)) },
            text = {
                Text(
                    stringResource(R.string.chat_search_clear_confirm)
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        showClearConfirm = false
                        scope.launch {
                            runCatching {
                                container.chatRepository
                                    .clearLocalConversationHistory(conversationId)
                            }.onSuccess {
                                showToast(context, context.getString(R.string.chat_search_cleared))
                            }.onFailure {
                                showToast(context, context.getString(R.string.chat_search_clear_failed))
                            }
                        }
                    }
                ) {
                    Text(stringResource(R.string.chat_search_clear), color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                TextButton(onClick = { showClearConfirm = false }) {
                    Text(stringResource(R.string.common_cancel))
                }
            }
        )
    }

    viewerImage?.let { message ->
        val viewerEntries = remember(images, container.prefs.serverUrl) {
            images
                .filter { !it.deletedOnServer }
                .sortedWith(
                    compareBy<MessageEntity>({ it.createdAt }, { it.id })
                )
                .mapNotNull { item ->
                    searchMessageViewerItem(container, item)?.let {
                        item to it
                    }
                }
        }
        if (viewerEntries.isNotEmpty()) {
            val initialIndex = viewerEntries
                .indexOfFirst { it.first.id == message.id }
                .coerceAtLeast(0)
            FullscreenImageViewerDialog(
                images = viewerEntries.map { it.second },
                initialIndex = initialIndex,
                mediaRepository = container.mediaRepository,
                onDismiss = { viewerImage = null },
                onLocate = { index ->
                    val target = viewerEntries.getOrNull(index)?.first
                        ?: message
                    viewerImage = null
                    onMessageSelected(target.serverId ?: target.id)
                },
                onCollectSticker = { index ->
                    val item = viewerEntries.getOrNull(index)?.second
                    if (item != null) {
                        scope.launch {
                            val result = container.stickerRepository
                                .collectFromImageSource(
                                    imageUrlOrLocalPath = item.imageUrlOrLocalPath,
                                    filename = item.filename,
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
}

@Composable
private fun SearchAllTab(
    query: String,
    onQueryChange: (String) -> Unit,
    results: List<MessageEntity>,
    localSearching: Boolean,
    remoteSearching: Boolean,
    remoteSearched: Boolean,
    onSearchRemote: () -> Unit,
    onMessageSelected: (String) -> Unit
) {
    Column(modifier = Modifier.fillMaxSize()) {
        OutlinedTextField(
            value = query,
            onValueChange = onQueryChange,
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 8.dp),
            placeholder = { Text(stringResource(R.string.chat_search_placeholder)) },
            leadingIcon = {
                Icon(Icons.Filled.Search, contentDescription = null)
            },
            trailingIcon = {
                if (query.isNotEmpty()) {
                    IconButton(onClick = { onQueryChange("") }) {
                        Icon(Icons.Filled.Close, contentDescription = stringResource(R.string.chats_clear_search))
                    }
                }
            },
            singleLine = true,
            shape = RoundedCornerShape(24.dp)
        )
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = when {
                    query.isBlank() -> stringResource(R.string.chat_search_local_hint)
                    localSearching -> stringResource(R.string.chat_search_searching_local)
                    else -> stringResource(R.string.chat_search_local_matches, results.size)
                },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f)
            )
            if (query.isNotBlank()) {
                TextButton(
                    onClick = onSearchRemote,
                    enabled = !remoteSearching
                ) {
                    if (remoteSearching) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(14.dp),
                            strokeWidth = 2.dp
                        )
                        Spacer(Modifier.width(6.dp))
                    }
                    Text(stringResource(if (remoteSearching) R.string.chat_search_searching_cloud else R.string.chat_search_search_cloud))
                }
            }
        }
        if (remoteSearched && query.isNotBlank()) {
            Text(
                text = stringResource(R.string.chat_search_cloud_done),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.primary,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 2.dp)
            )
        }
        when {
            query.isBlank() -> {
                Box(
                    modifier = Modifier.fillMaxSize(),
                    contentAlignment = Alignment.Center
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Icon(
                            imageVector = Icons.Filled.Search,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.4f),
                            modifier = Modifier.size(48.dp)
                        )
                        Spacer(Modifier.size(8.dp))
                        Text(
                            text = stringResource(R.string.chat_search_title2),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(
                            text = stringResource(R.string.chat_search_local_offline),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.75f)
                        )
                    }
                }
            }
            results.isEmpty() && !localSearching -> {
                Box(
                    modifier = Modifier.fillMaxSize(),
                    contentAlignment = Alignment.Center
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(
                            text = stringResource(R.string.chat_search_local_empty),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(
                            text = stringResource(R.string.chat_search_try_cloud),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.75f)
                        )
                    }
                }
            }
            results.isNotEmpty() -> {
                LazyColumn(
                    modifier = Modifier
                        .fillMaxSize()
                        .navigationBarsPadding(),
                    contentPadding = PaddingValues(
                        horizontal = 12.dp,
                        vertical = 6.dp
                    ),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    items(
                        items = results,
                        key = { it.clientNonce ?: it.id }
                    ) { message ->
                        ChatSearchResultRow(
                            message = message,
                            query = query.trim(),
                            onClick = {
                                onMessageSelected(message.serverId ?: message.id)
                            }
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun ImageHistoryTab(
    images: List<MessageEntity>,
    loadingMore: Boolean,
    hasMore: Boolean,
    onLoadMore: () -> Unit,
    onOpen: (MessageEntity) -> Unit
) {
    val context = LocalContext.current
    val groups = remember(images) { groupMessagesByDate(images, languageTag = languageTagFor(context)) }
    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .navigationBarsPadding(),
        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 6.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp)
    ) {
        if (images.isEmpty() && !loadingMore) {
            item(key = "empty_images") {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 48.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = stringResource(R.string.chat_search_no_images),
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
        }
        groups.forEach { (label, group) ->
            item(key = "image_header_$label") {
                Text(
                    text = label,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(horizontal = 6.dp, vertical = 6.dp)
                )
            }
            items(
                items = group.chunked(3),
                key = { row -> row.joinToString("_") { it.id } }
            ) { row ->
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    row.forEach { message ->
                        val attachment = remember(message.attachmentJson) {
                            parseSingleAttachment(message.attachmentJson)
                        }
                        val localFile = message.localMediaPath
                            ?.takeIf { it.isNotBlank() }
                            ?.let { File(it).takeIf { file -> file.isFile } }
                        val model: Any? = localFile ?: attachment?.url
                        AuthImage(
                            model = model,
                            contentDescription = stringResource(R.string.chat_search_image_history),
                            modifier = Modifier
                                .weight(1f)
                                .aspectRatio(1f),
                            shape = RoundedCornerShape(6.dp),
                            contentScale = ContentScale.Fit,
                            onClick = { onOpen(message) }
                        )
                    }
                    repeat(3 - row.size) {
                        Spacer(Modifier.weight(1f))
                    }
                }
            }
        }
        item(key = "images_load_more") {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(vertical = 8.dp),
                contentAlignment = Alignment.Center
            ) {
                TextButton(
                    onClick = onLoadMore,
                    enabled = !loadingMore && hasMore
                ) {
                    if (loadingMore) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(14.dp),
                            strokeWidth = 2.dp
                        )
                        Spacer(Modifier.width(6.dp))
                    }
                    Text(
                        when {
                            loadingMore -> stringResource(R.string.chat_search_loading_cloud_images)
                            !hasMore -> stringResource(R.string.chat_search_all_images_loaded)
                            else -> stringResource(R.string.chat_search_load_more_images)
                        }
                    )
                }
            }
        }
    }
}

@Composable
private fun FileHistoryTab(
    container: AppContainer,
    files: List<MessageEntity>,
    loadingMore: Boolean,
    hasMore: Boolean,
    onLoadMore: () -> Unit,
    onLocate: (MessageEntity) -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val sortedFiles = remember(files) {
        files.sortedWith(
            compareByDescending<MessageEntity> { it.createdAt }
                .thenByDescending { it.id }
        )
    }
    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .navigationBarsPadding(),
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        if (sortedFiles.isEmpty() && !loadingMore) {
            item(key = "empty_files") {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 48.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = stringResource(R.string.chat_search_no_files),
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
        }
        items(
            items = sortedFiles,
            key = { it.clientNonce ?: it.id }
        ) { message ->
            FileHistoryCard(
                container = container,
                message = message,
                onClick = {
                    val attachment = parseSingleAttachment(message.attachmentJson)
                    val fileName = attachment?.filename?.takeIf { it.isNotBlank() }
                        ?: context.getString(R.string.media_file)
                    val mime = attachment?.mimeType?.takeIf { it.isNotBlank() }
                        ?: guessMimeType(fileName)
                    val localPath = message.localMediaPath
                        ?.takeIf { it.isNotBlank() }
                        ?.let { File(it).takeIf { file -> file.isFile } }
                    if (localPath != null) {
                        openFileWithSystem(context, localPath, mime, container.prefs)
                    } else {
                        val uploadId = attachment?.id.orEmpty()
                        if (uploadId.isBlank()) {
                            showToast(context, context.getString(R.string.media_file_not_ready))
                        } else {
                            scope.launch {
                                val file = container.mediaRepository
                                    .downloadFileToCache(uploadId, fileName)
                                if (file != null) {
                                    openFileWithSystem(context, file, mime, container.prefs)
                                } else {
                                    showToast(context, context.getString(R.string.media_file_failed))
                                }
                            }
                        }
                    }
                },
                onLongClick = { onLocate(message) }
            )
        }
        item(key = "files_load_more") {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(vertical = 8.dp),
                contentAlignment = Alignment.Center
            ) {
                TextButton(
                    onClick = onLoadMore,
                    enabled = !loadingMore && hasMore
                ) {
                    if (loadingMore) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(14.dp),
                            strokeWidth = 2.dp
                        )
                        Spacer(Modifier.width(6.dp))
                    }
                    Text(
                        when {
                            loadingMore -> stringResource(R.string.chat_search_loading_cloud_files)
                            !hasMore -> stringResource(R.string.chat_search_all_files_loaded)
                            else -> stringResource(R.string.chat_search_load_more_files)
                        }
                    )
                }
            }
        }
    }
}

@Composable
private fun FileHistoryCard(
    container: AppContainer,
    message: MessageEntity,
    onClick: () -> Unit,
    onLongClick: () -> Unit
) {
    val context = LocalContext.current
    val attachment = remember(message.attachmentJson) {
        parseSingleAttachment(message.attachmentJson)
    }
    val fileName = attachment?.filename?.takeIf { it.isNotBlank() } ?: context.getString(R.string.media_file)
    val extension = MediaFileNames.extensionOf(fileName)
        .ifBlank { "FILE" }
        .uppercase(Locale.getDefault())
        .take(4)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MaterialTheme.colorScheme.surface)
            .combinedClickable(
                onClick = onClick,
                onLongClick = onLongClick
            )
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Box(
            modifier = Modifier
                .size(40.dp)
                .clip(RoundedCornerShape(10.dp))
                .background(MaterialTheme.colorScheme.primaryContainer),
            contentAlignment = Alignment.Center
        ) {
            Text(
                text = extension,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onPrimaryContainer
            )
        }
        Spacer(Modifier.width(10.dp))
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = fileName,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Spacer(Modifier.size(2.dp))
            Text(
                text = "${message.senderName.ifBlank { stringResource(R.string.ui_friend) }} · ${
                    formatByteSize(attachment?.sizeBytes ?: 0L)
                } · ${formatChatTime(context, message.createdAt)}",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Text(
                text = formatDateGroupLabel(context, message.createdAt),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.75f)
            )
        }
        Spacer(Modifier.width(8.dp))
        Icon(
            imageVector = Icons.Filled.FileDownload,
            contentDescription = stringResource(R.string.media_download_open),
            tint = MaterialTheme.colorScheme.primary,
            modifier = Modifier.size(22.dp)
        )
    }
}

@Composable
private fun ChatSearchResultRow(
    message: MessageEntity,
    query: String,
    onClick: () -> Unit
) {
    val context = LocalContext.current
    val fullText = messagePreviewText(message)
    val snippet = snippetAroundMatch(fullText, query)
    val highlighted = remember(snippet, query) {
        highlightMatches(
            text = snippet,
            query = query,
            highlightColor = Color(0xFF0099FF)
        )
    }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MaterialTheme.colorScheme.surface)
            .clickable { onClick() }
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.Top
    ) {
        UserAvatar(
            url = message.senderAvatarUrl,
            displayName = message.senderName.ifBlank { stringResource(R.string.ui_friend) },
            size = 38.dp
        )
        Spacer(Modifier.width(10.dp))
        Column(modifier = Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = message.senderName.ifBlank { stringResource(R.string.ui_friend) },
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
                Text(
                    text = formatChatTime(context, message.createdAt),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            Spacer(Modifier.size(4.dp))
            Text(
                text = highlighted,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 4,
                overflow = TextOverflow.Ellipsis
            )
        }
    }
}

private fun snippetAroundMatch(
    text: String,
    query: String,
    maxLength: Int = 160
): String {
    if (text.length <= maxLength) return text
    if (query.isBlank()) return text.take(maxLength) + "…"
    val index = text.indexOf(query, ignoreCase = true)
    if (index < 0) return text.take(maxLength) + "…"
    val start = (index - 36).coerceAtLeast(0)
    val end = (start + maxLength).coerceAtMost(text.length)
    val prefix = if (start > 0) "…" else ""
    val suffix = if (end < text.length) "…" else ""
    return prefix + text.substring(start, end) + suffix
}

private fun highlightMatches(
    text: String,
    query: String,
    highlightColor: Color
): AnnotatedString {
    if (query.isEmpty()) return AnnotatedString(text)
    return buildAnnotatedString {
        var cursor = 0
        while (cursor < text.length) {
            val index = text.indexOf(query, cursor, ignoreCase = true)
            if (index < 0) {
                append(text.substring(cursor))
                break
            }
            if (index > cursor) {
                append(text.substring(cursor, index))
            }
            withStyle(
                SpanStyle(
                    color = highlightColor,
                    fontWeight = FontWeight.Bold
                )
            ) {
                append(text.substring(index, index + query.length))
            }
            cursor = index + query.length
        }
    }
}

private fun searchMessageViewerItem(
    container: AppContainer,
    message: MessageEntity
): ViewerImageItem? {
    if (message.messageType != "image" || message.deletedOnServer) {
        return null
    }
    val attachment = parseSingleAttachment(message.attachmentJson)
    val localFile = message.localMediaPath
        ?.takeIf { it.isNotBlank() }
        ?.let { File(it).takeIf { file -> file.isFile } }
    val source = localFile?.absolutePath
        ?: attachment?.url?.takeIf { it.isNotBlank() }
            ?.let { container.prefs.resolveUrl(it) }
        ?: ""
    if (source.isBlank()) return null
    return ViewerImageItem(
        imageUrlOrLocalPath = source,
        filename = attachment?.filename
    )
}
