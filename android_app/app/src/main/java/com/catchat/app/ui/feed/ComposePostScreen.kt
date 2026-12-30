@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.ExperimentalFoundationApi::class
)

package com.catchat.app.ui.feed

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.AlternateEmail
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Image
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.ui.common.AuthImage
import com.catchat.app.ui.common.FriendRow
import com.catchat.app.ui.common.TagChip
import com.catchat.app.ui.common.appendHashtag
import com.catchat.app.ui.common.applyMentionSelection
import com.catchat.app.ui.common.buildFriendItems
import com.catchat.app.ui.common.copyUriToTempImageFile
import com.catchat.app.ui.common.deleteOutgoingTempFile
import com.catchat.app.ui.common.extractHashtags
import com.catchat.app.ui.common.friendKey
import com.catchat.app.ui.common.resolveMentionedIds
import com.catchat.app.ui.common.shouldOpenMentionPicker
import com.catchat.app.ui.common.showToast
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private val TOPIC_SUGGESTIONS = listOf("日常", "音乐", "技术", "电影", "美食", "旅行")

@Composable
fun ComposePostScreen(
    container: AppContainer,
    onBack: () -> Unit,
    onPublished: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val bots by container.chatRepository.bots.collectAsState(initial = emptyList())
    val users by container.chatRepository.users.collectAsState(initial = emptyList())
    val currentUserId = remember { container.prefs.currentUser()?.id }
    val mentionCandidates = remember(bots, users, currentUserId) {
        buildFriendItems(bots, users, currentUserId)
    }
    var content by remember { mutableStateOf("") }
    var topicInput by remember { mutableStateOf("") }
    var imagePaths by remember { mutableStateOf<List<String>>(emptyList()) }
    var copyingImages by remember { mutableStateOf(false) }
    var publishing by remember { mutableStateOf(false) }
    var showMentionPicker by remember { mutableStateOf(false) }
    var mentionedBotIds by remember { mutableStateOf(setOf<String>()) }
    var mentionedUserIds by remember { mutableStateOf(setOf<String>()) }
    val parsedTags = remember(content) { extractHashtags(content) }

    val imagePickerLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.PickMultipleVisualMedia(9)
    ) { uris ->
        if (uris.isNotEmpty()) {
            copyingImages = true
            scope.launch {
                val remaining = (9 - imagePaths.size).coerceAtLeast(0)
                val copied = withContext(Dispatchers.IO) {
                    uris.take(remaining).mapNotNull { uri ->
                        copyUriToTempImageFile(context, uri)?.absolutePath
                    }
                }
                imagePaths = (imagePaths + copied).distinct().take(9)
                copyingImages = false
                if (copied.isEmpty()) {
                    showToast(context, "读取图片失败")
                } else if (copied.size < uris.size) {
                    showToast(context, "已添加 ${copied.size} 张图片（最多 9 张）")
                }
            }
        }
    }

    fun publish() {
        if (publishing) return
        val text = content.trim()
        if (text.isEmpty() && imagePaths.isEmpty()) {
            showToast(context, "写点内容或选几张图片吧")
            return
        }
        publishing = true
        val mentions = resolveMentionedIds(
            text = text,
            candidates = mentionCandidates,
            pickedBotIds = mentionedBotIds,
            pickedUserIds = mentionedUserIds
        )
        scope.launch {
            val post = container.feedRepository.createFeedPost(
                content = text,
                tags = extractHashtags(text),
                imagePaths = imagePaths,
                mentionedBotIds = mentions.botIds,
                mentionedUserIds = mentions.userIds
            )
            publishing = false
            if (post != null) {
                mentionedBotIds = emptySet()
                mentionedUserIds = emptySet()
                showMentionPicker = false
                showToast(context, "发布成功")
                onPublished()
            } else {
                showToast(context, "发布失败，请检查网络后重试")
            }
        }
    }

    val canPublish = (content.isNotBlank() || imagePaths.isNotEmpty()) &&
        !publishing &&
        !copyingImages

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = androidx.compose.foundation.layout.WindowInsets(0, 0, 0, 0),
        topBar = {
            Column(
                modifier = Modifier.background(MaterialTheme.colorScheme.surface)
            ) {
                TopAppBar(
                    title = { Text("发布动态", fontWeight = FontWeight.SemiBold) },
                    navigationIcon = {
                        IconButton(onClick = onBack, enabled = !publishing) {
                            Icon(
                                imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                                contentDescription = "返回"
                            )
                        }
                    },
                    actions = {
                        TextButton(
                            onClick = { publish() },
                            enabled = canPublish
                        ) {
                            if (publishing) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(16.dp),
                                    strokeWidth = 2.dp
                                )
                                Spacer(Modifier.width(6.dp))
                                Text("发布中…")
                            } else {
                                Text("发布")
                            }
                        }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(
                        containerColor = MaterialTheme.colorScheme.surface
                    )
                )
                if (publishing) {
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
            }
        }
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .navigationBarsPadding()
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Surface(
                shape = RoundedCornerShape(16.dp),
                color = MaterialTheme.colorScheme.surface,
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.padding(12.dp)) {
                    OutlinedTextField(
                        value = content,
                        onValueChange = { newValue ->
                            val opensMention = shouldOpenMentionPicker(
                                content,
                                newValue
                            )
                            content = newValue
                            if (opensMention) showMentionPicker = true
                        },
                        modifier = Modifier.fillMaxWidth(),
                        placeholder = { Text("分享此刻的想法… 可以用 #话题 标记") },
                        minLines = 5,
                        maxLines = 12,
                        shape = RoundedCornerShape(12.dp),
                        enabled = !publishing
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        TextButton(
                            onClick = {
                                showMentionPicker = !showMentionPicker
                            },
                            enabled = !publishing
                        ) {
                            Icon(
                                imageVector = Icons.Filled.AlternateEmail,
                                contentDescription = null,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(4.dp))
                            Text("@ 提及好友或 Bot")
                        }
                        Spacer(Modifier.weight(1f))
                        val mentionCount =
                            mentionedBotIds.size + mentionedUserIds.size
                        if (mentionCount > 0) {
                            Text(
                                text = "已选 $mentionCount 人",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.primary
                            )
                        }
                    }
                    if (showMentionPicker) {
                        Surface(
                            shape = RoundedCornerShape(12.dp),
                            color = MaterialTheme.colorScheme.surfaceVariant
                                .copy(alpha = 0.45f),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Column(
                                modifier = Modifier.padding(horizontal = 8.dp)
                            ) {
                                Text(
                                    text = "选择要 @ 的好友或 Bot",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(
                                        horizontal = 4.dp,
                                        vertical = 6.dp
                                    )
                                )
                                if (mentionCandidates.isEmpty()) {
                                    Text(
                                        text = "还没有可提及的好友",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.padding(8.dp)
                                    )
                                } else {
                                    LazyColumn(
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .heightIn(max = 220.dp)
                                    ) {
                                        items(
                                            items = mentionCandidates,
                                            key = { friendKey(it) }
                                        ) { friend ->
                                            FriendRow(
                                                friend = friend,
                                                onClick = {
                                                    content = applyMentionSelection(
                                                        content,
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
                    if (parsedTags.isNotEmpty()) {
                        Spacer(Modifier.height(10.dp))
                        Text(
                            text = "已添加话题",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Spacer(Modifier.height(6.dp))
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(6.dp)
                        ) {
                            parsedTags.forEach { tag ->
                                TagChip(text = "#$tag", selected = true)
                            }
                        }
                    }
                }
            }

            Surface(
                shape = RoundedCornerShape(16.dp),
                color = MaterialTheme.colorScheme.surface,
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.padding(12.dp)) {
                    Text(
                        text = "添加话题",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(
                            value = topicInput,
                            onValueChange = { topicInput = it },
                            modifier = Modifier.weight(1f),
                            placeholder = { Text("输入话题词，如 音乐") },
                            singleLine = true,
                            shape = RoundedCornerShape(12.dp),
                            enabled = !publishing
                        )
                        Spacer(Modifier.width(8.dp))
                        Button(
                            onClick = {
                                if (topicInput.isBlank()) {
                                    showToast(context, "请输入话题词")
                                } else {
                                    content = appendHashtag(content, topicInput)
                                    topicInput = ""
                                }
                            },
                            enabled = !publishing
                        ) {
                            Text("添加")
                        }
                    }
                    Spacer(Modifier.height(10.dp))
                    Text(
                        text = "快捷选择",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    Spacer(Modifier.height(6.dp))
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        TOPIC_SUGGESTIONS.forEach { tag ->
                            TagChip(
                                text = "#$tag",
                                onClick = { content = appendHashtag(content, tag) }
                            )
                        }
                    }
                }
            }

            Surface(
                shape = RoundedCornerShape(16.dp),
                color = MaterialTheme.colorScheme.surface,
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.padding(12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            text = "图片",
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.weight(1f)
                        )
                        Text(
                            text = "${imagePaths.size}/9",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    if (imagePaths.isEmpty()) {
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = "可选，最多 9 张图片",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    } else {
                        Spacer(Modifier.height(8.dp))
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            imagePaths.chunked(3).forEach { rowPaths ->
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                                ) {
                                    rowPaths.forEach { path ->
                                        Box(
                                            modifier = Modifier
                                                .weight(1f)
                                                .aspectRatio(1f)
                                        ) {
                                            AuthImage(
                                                model = path,
                                                contentDescription = "待发布图片",
                                                modifier = Modifier.fillMaxSize(),
                                                shape = RoundedCornerShape(10.dp),
                                                contentScale = ContentScale.Crop
                                            )
                                            IconButton(
                                                onClick = {
                                                    imagePaths = imagePaths - path
                                                    scope.launch(Dispatchers.IO) {
                                                        deleteOutgoingTempFile(context, path)
                                                    }
                                                },
                                                enabled = !publishing,
                                                modifier = Modifier
                                                    .align(Alignment.TopEnd)
                                                    .padding(3.dp)
                                                    .size(24.dp)
                                                    .clip(CircleShape)
                                                    .background(Color.Black.copy(alpha = 0.55f))
                                            ) {
                                                Icon(
                                                    imageVector = Icons.Filled.Close,
                                                    contentDescription = "移除图片",
                                                    tint = Color.White,
                                                    modifier = Modifier.size(14.dp)
                                                )
                                            }
                                        }
                                    }
                                    repeat(3 - rowPaths.size) {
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
                    Spacer(Modifier.height(10.dp))
                    OutlinedButton(
                        onClick = {
                            imagePickerLauncher.launch(
                                PickVisualMediaRequest(
                                    ActivityResultContracts.PickVisualMedia.ImageOnly
                                )
                            )
                        },
                        enabled = !publishing && !copyingImages && imagePaths.size < 9,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(12.dp)
                    ) {
                        if (copyingImages) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(16.dp),
                                strokeWidth = 2.dp
                            )
                            Spacer(Modifier.width(8.dp))
                            Text("处理图片中…")
                        } else {
                            Icon(
                                imageVector = Icons.Filled.Image,
                                contentDescription = null,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(8.dp))
                            Text(if (imagePaths.size >= 9) "已选满 9 张" else "选择图片")
                        }
                    }
                }
            }

            Button(
                onClick = { publish() },
                enabled = canPublish,
                modifier = Modifier
                    .fillMaxWidth()
                    .height(48.dp),
                shape = RoundedCornerShape(14.dp)
            ) {
                if (publishing) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(18.dp),
                        strokeWidth = 2.dp,
                        color = MaterialTheme.colorScheme.onPrimary
                    )
                    Spacer(Modifier.width(8.dp))
                    Text("发布中…")
                } else {
                    Text("发布动态")
                }
            }
            Spacer(Modifier.height(8.dp))
        }
    }
}
