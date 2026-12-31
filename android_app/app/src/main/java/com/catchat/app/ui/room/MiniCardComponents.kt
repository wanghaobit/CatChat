package com.catchat.app.ui.room
import com.catchat.app.R
import androidx.compose.ui.res.stringResource

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.data.remote.CardActionRequest
import com.catchat.app.data.remote.CardChecklistItem
import com.catchat.app.data.remote.CardComparisonColumn
import com.catchat.app.data.remote.CardPayload
import com.catchat.app.data.remote.CardState
import com.catchat.app.ui.common.cardActionForChecklistItem
import com.catchat.app.ui.common.cardActionForPollOption
import com.catchat.app.ui.common.cardPollFraction

fun isChecklistItemChecked(
    item: CardChecklistItem,
    state: CardState?
): Boolean = if (state != null) {
    item.id in state.checkedIds
} else {
    item.checked
}

@Composable
fun MiniCardBubble(
    card: CardPayload,
    onAction: (CardActionRequest) -> Unit,
    modifier: Modifier = Modifier
) {
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = MaterialTheme.colorScheme.surface,
        tonalElevation = 1.dp,
        border = androidx.compose.foundation.BorderStroke(
            1.dp,
            MaterialTheme.colorScheme.outlineVariant
        ),
        modifier = modifier.fillMaxWidth()
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            CardHeader(card)
            when (card.cardType.lowercase()) {
                "poll" -> PollCardBody(card, onAction)
                "checklist" -> ChecklistCardBody(card, onAction)
                "comparison" -> ComparisonCardBody(card)
                else -> {
                    if (card.description.isNotBlank()) {
                        Text(
                            text = card.description,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun CardHeader(card: CardPayload) {
    val badge = when (card.cardType.lowercase()) {
        "poll" -> if (card.multiSelect) stringResource(R.string.card_poll_multi) else stringResource(R.string.card_poll_single)
        "checklist" -> stringResource(R.string.card_generic)
        "comparison" -> stringResource(R.string.card_comparison)
        else -> stringResource(R.string.card_generic)
    }
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(
            text = badge,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.primary,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.weight(1f)
        )
        if (card.cardType.lowercase() == "poll") {
            val voters = card.state?.totalVoters ?: 0
            Text(
                text = stringResource(R.string.card_voters, voters),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
    }
    Text(
        text = card.title,
        style = MaterialTheme.typography.titleSmall,
        fontWeight = FontWeight.SemiBold,
        maxLines = 2,
        overflow = TextOverflow.Ellipsis
    )
    if (card.description.isNotBlank()) {
        Text(
            text = card.description,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
}

@Composable
private fun PollCardBody(
    card: CardPayload,
    onAction: (CardActionRequest) -> Unit
) {
    val state = card.state
    val counts = state?.counts.orEmpty()
    val selected = state?.mySelections.orEmpty().toSet()
    val total = state?.totalVoters ?: 0
    card.options.forEach { option ->
        val count = counts[option.id] ?: 0
        val isSelected = option.id in selected
        val fraction = cardPollFraction(count, total)
        Surface(
            shape = RoundedCornerShape(10.dp),
            color = if (isSelected) {
                MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.65f)
            } else {
                MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f)
            },
            border = if (isSelected) {
                androidx.compose.foundation.BorderStroke(
                    1.dp,
                    MaterialTheme.colorScheme.primary
                )
            } else {
                null
            },
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .clickable { onAction(cardActionForPollOption(option.id)) }
        ) {
            Column(modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = option.label,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = if (isSelected) FontWeight.SemiBold else FontWeight.Normal,
                        modifier = Modifier.weight(1f),
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        text = stringResource(R.string.card_votes, count),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                Spacer(Modifier.height(6.dp))
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(6.dp)
                        .clip(RoundedCornerShape(50))
                        .background(MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.45f))
                ) {
                    if (fraction > 0f) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth(fraction)
                                .height(6.dp)
                                .clip(RoundedCornerShape(50))
                                .background(MaterialTheme.colorScheme.primary)
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun ChecklistCardBody(
    card: CardPayload,
    onAction: (CardActionRequest) -> Unit
) {
    card.items.forEach { item ->
        val isChecked = isChecklistItemChecked(item, card.state)
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(8.dp))
                .clickable { onAction(cardActionForChecklistItem(item.id)) }
                .padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Checkbox(
                checked = isChecked,
                onCheckedChange = {
                    onAction(cardActionForChecklistItem(item.id))
                }
            )
            Spacer(Modifier.width(4.dp))
            Text(
                text = item.text,
                style = MaterialTheme.typography.bodyMedium,
                color = if (isChecked) {
                    MaterialTheme.colorScheme.onSurfaceVariant
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
                textDecoration = if (isChecked) {
                    TextDecoration.LineThrough
                } else {
                    null
                },
                modifier = Modifier.weight(1f)
            )
        }
    }
}

@Composable
private fun ComparisonCardBody(card: CardPayload) {
    if (card.subtitle.isNotBlank()) {
        Text(
            text = card.subtitle,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        card.columns.forEach { column ->
            ComparisonColumnCard(column)
        }
    }
}

@Composable
private fun ComparisonColumnCard(column: CardComparisonColumn) {
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
        modifier = Modifier.width(190.dp)
    ) {
        Column(
            modifier = Modifier.padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp)
        ) {
            Text(
                text = column.name,
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis
            )
            if (column.badge.isNotBlank()) {
                Surface(
                    shape = RoundedCornerShape(50),
                    color = MaterialTheme.colorScheme.primaryContainer
                ) {
                    Text(
                        text = column.badge,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onPrimaryContainer,
                        modifier = Modifier.padding(
                            horizontal = 8.dp,
                            vertical = 3.dp
                        )
                    )
                }
            }
            column.highlights.forEach { highlight ->
                Text(
                    text = "• $highlight",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurface
                )
            }
            if (column.pros.isNotBlank()) {
                Text(
                    text = stringResource(R.string.card_pros, column.pros),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.primary
                )
            }
            if (column.cons.isNotBlank()) {
                Text(
                    text = stringResource(R.string.card_cons, column.cons),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error
                )
            }
            if (column.note.isNotBlank()) {
                Text(
                    text = column.note,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }
    }
}
