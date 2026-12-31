@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.common
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

@Composable
fun FriendRow(
    friend: FriendItem,
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null,
    trailing: (@Composable () -> Unit)? = null
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .then(
                if (onClick != null) Modifier.clickable { onClick() } else Modifier
            )
            .padding(horizontal = 4.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        UserAvatar(
            url = friend.avatarUrl,
            displayName = friend.displayName,
            size = 42.dp,
            online = friend.online
        )
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(
                text = friend.displayName,
                style = MaterialTheme.typography.bodyLarge,
                fontWeight = FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            if (friend.bio.isNotBlank()) {
                Text(
                    text = friend.bio,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
        }
        if (trailing != null) {
            Spacer(Modifier.width(8.dp))
            trailing()
        }
    }
}

@Composable
fun SingleFriendPickerDialog(
    title: String,
    friends: List<FriendItem>,
    emptyHint: String = stringResource(R.string.ui_no_friends),
    onDismiss: () -> Unit,
    onSelect: (FriendItem) -> Unit
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            if (friends.isEmpty()) {
                Text(
                    text = emptyHint,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            } else {
                LazyColumn(Modifier.heightIn(max = 360.dp)) {
                    items(friends, key = { friendKey(it) }) { friend ->
                        FriendRow(friend = friend, onClick = { onSelect(friend) })
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text(stringResource(R.string.common_cancel)) }
        }
    )
}

@Composable
fun MultiFriendSelectionList(
    friends: List<FriendItem>,
    selectedKeys: Set<String>,
    onToggle: (FriendItem) -> Unit,
    modifier: Modifier = Modifier
) {
    if (friends.isEmpty()) {
        Text(
            text = stringResource(R.string.ui_no_selectable_friends),
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = modifier.padding(8.dp)
        )
    } else {
        LazyColumn(modifier = modifier.heightIn(max = 320.dp)) {
            items(friends, key = { friendKey(it) }) { friend ->
                val key = friendKey(friend)
                val checked = key in selectedKeys
                FriendRow(
                    friend = friend,
                    onClick = { onToggle(friend) },
                    trailing = {
                        Checkbox(
                            checked = checked,
                            onCheckedChange = { onToggle(friend) }
                        )
                    }
                )
            }
        }
    }
}
