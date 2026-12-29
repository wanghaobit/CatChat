@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.clawchat.v2.ui.room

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
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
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
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import com.clawchat.v2.AppContainer
import com.clawchat.v2.data.local.MessageEntity
import com.clawchat.v2.ui.common.UserAvatar
import com.clawchat.v2.ui.common.conversationTitle
import com.clawchat.v2.ui.common.formatChatTime
import com.clawchat.v2.ui.common.messagePreviewText
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun ChatSearchScreen(
    container: AppContainer,
    conversationId: String,
    onBack: () -> Unit,
    onMessageSelected: (String) -> Unit
) {
    val scope = rememberCoroutineScope()
    val conversation by remember(conversationId) {
        container.chatRepository.observeConversation(conversationId)
    }.collectAsState(initial = null)
    val currentUserId = remember { container.prefs.currentUser()?.id }
    val title = conversation?.let { conversationTitle(it, currentUserId) } ?: "聊天"

    var query by remember { mutableStateOf("") }
    var results by remember { mutableStateOf<List<MessageEntity>>(emptyList()) }
    var localSearching by remember { mutableStateOf(false) }
    var remoteSearching by remember { mutableStateOf(false) }
    var remoteSearched by remember { mutableStateOf(false) }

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
                        Text("搜索聊天记录", fontWeight = FontWeight.SemiBold)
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
                            contentDescription = "返回"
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
            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                placeholder = { Text("输入关键词搜索聊天记录") },
                leadingIcon = {
                    Icon(Icons.Filled.Search, contentDescription = null)
                },
                trailingIcon = {
                    if (query.isNotEmpty()) {
                        IconButton(onClick = { query = "" }) {
                            Icon(Icons.Filled.Close, contentDescription = "清除")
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
                        query.isBlank() -> "本地离线记录随时可查"
                        localSearching -> "正在搜索本地记录…"
                        else -> "本地匹配 ${results.size} 条"
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f)
                )
                if (query.isNotBlank()) {
                    TextButton(
                        onClick = { searchRemote() },
                        enabled = !remoteSearching
                    ) {
                        if (remoteSearching) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(14.dp),
                                strokeWidth = 2.dp
                            )
                            Spacer(Modifier.width(6.dp))
                        }
                        Text(if (remoteSearching) "搜索云端中…" else "同时搜索云端历史")
                    }
                }
            }
            if (remoteSearched && query.isNotBlank()) {
                Text(
                    text = "已完成云端历史搜索",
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
                                text = "搜索聊天记录",
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            Text(
                                text = "本地记录无需联网即可检索",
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
                                text = "本地没有找到匹配的聊天记录",
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            Text(
                                text = "可以试试“同时搜索云端历史”",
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
}

@Composable
private fun ChatSearchResultRow(
    message: MessageEntity,
    query: String,
    onClick: () -> Unit
) {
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
            displayName = message.senderName.ifBlank { "好友" },
            size = 38.dp
        )
        Spacer(Modifier.width(10.dp))
        Column(modifier = Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = message.senderName.ifBlank { "好友" },
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
                Text(
                    text = formatChatTime(message.createdAt),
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
