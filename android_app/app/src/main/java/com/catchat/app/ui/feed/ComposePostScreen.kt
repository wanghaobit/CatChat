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
import androidx.compose.material.icons.outlined.SentimentSatisfied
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
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.R
import com.catchat.app.ui.common.AuthImage
import com.catchat.app.ui.common.CatEmojiQuickPicker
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

@Composable
private fun topicSuggestions(): List<String> = listOf(
    stringResource(R.string.compose_topic_daily),
    stringResource(R.string.compose_topic_music),
    stringResource(R.string.compose_topic_tech),
    stringResource(R.string.compose_topic_movie),
    stringResource(R.string.compose_topic_food),
    stringResource(R.string.compose_topic_travel)
)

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
    var showEmojiPicker by remember { mutableStateOf(false) }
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
                    showToast(context, context.getString(R.string.drawer_image_read_failed))
                } else if (copied.size < uris.size) {
                    showToast(context, context.getString(R.string.compose_image_added, copied.size))
                }
            }
        }
    }

    fun publish() {
        if (publishing) return
        val text = content.trim()
        if (text.isEmpty() && imagePaths.isEmpty()) {
            showToast(context, context.getString(R.string.compose_empty_content))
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
                showToast(context, context.getString(R.string.compose_published))
                onPublished()
            } else {
                showToast(context, context.getString(R.string.compose_publish_failed))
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
                    title = { Text(stringResource(R.string.compose_title), fontWeight = FontWeight.SemiBold) },
                    navigationIcon = {
                        IconButton(onClick = onBack, enabled = !publishing) {
                            Icon(
                                imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                                contentDescription = stringResource(R.string.common_back)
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
                                Text(stringResource(R.string.compose_publishing))
                            } else {
                                Text(stringResource(R.string.compose_publish))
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
                        placeholder = { Text(stringResource(R.string.compose_placeholder)) },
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
                            Text(stringResource(R.string.mention_label))
                        }
                        IconButton(
                            onClick = { showEmojiPicker = !showEmojiPicker },
                            enabled = !publishing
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
                        Spacer(Modifier.weight(1f))
                        val mentionCount =
                            mentionedBotIds.size + mentionedUserIds.size
                        if (mentionCount > 0) {
                            Text(
                                text = stringResource(R.string.mention_selected_count, mentionCount),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.primary
                            )
                        }
                    }
                    if (showEmojiPicker) {
                        Spacer(Modifier.height(8.dp))
                        CatEmojiQuickPicker(
                            onEmojiSelected = { item ->
                                content += item.code
                                showEmojiPicker = false
                            }
                        )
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
                                    text = stringResource(R.string.mention_picker_title),
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(
                                        horizontal = 4.dp,
                                        vertical = 6.dp
                                    )
                                )
                                if (mentionCandidates.isEmpty()) {
                                    Text(
                                        text = stringResource(R.string.mention_empty),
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
                            text = stringResource(R.string.compose_added_topic),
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
                        text = stringResource(R.string.compose_add_topic),
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(
                            value = topicInput,
                            onValueChange = { topicInput = it },
                            modifier = Modifier.weight(1f),
                            placeholder = { Text(stringResource(R.string.compose_input_topic)) },
                            singleLine = true,
                            shape = RoundedCornerShape(12.dp),
                            enabled = !publishing
                        )
                        Spacer(Modifier.width(8.dp))
                        Button(
                            onClick = {
                                if (topicInput.isBlank()) {
                                    showToast(context, context.getString(R.string.compose_topic_empty))
                                } else {
                                    content = appendHashtag(content, topicInput)
                                    topicInput = ""
                                }
                            },
                            enabled = !publishing
                        ) {
                            Text(stringResource(R.string.compose_add))
                        }
                    }
                    Spacer(Modifier.height(10.dp))
                    Text(
                        text = stringResource(R.string.compose_quick_topics),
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
                        topicSuggestions().forEach { tag ->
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
                            text = stringResource(R.string.compose_images),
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
                            text = stringResource(R.string.compose_images_optional),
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
                                                contentDescription = stringResource(R.string.compose_pending_image),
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
                                                    contentDescription = stringResource(R.string.compose_image_remove),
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
                            Text(stringResource(R.string.compose_processing))
                        } else {
                            Icon(
                                imageVector = Icons.Filled.Image,
                                contentDescription = null,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(Modifier.width(8.dp))
                            Text(if (imagePaths.size >= 9) stringResource(R.string.compose_image_full) else stringResource(R.string.compose_image_pick))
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
                    Text(stringResource(R.string.compose_publishing))
                } else {
                    Text(stringResource(R.string.compose_title))
                }
            }
            Spacer(Modifier.height(8.dp))
        }
    }
}
