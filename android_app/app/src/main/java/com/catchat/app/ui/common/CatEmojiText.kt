@file:OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package com.catchat.app.ui.common

import com.catchat.app.R

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.foundation.text.appendInlineContent
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.Placeholder
import androidx.compose.ui.text.PlaceholderVerticalAlign
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun CatEmojiText(
    text: String,
    style: TextStyle = LocalTextStyle.current,
    color: Color = Color.Unspecified,
    modifier: Modifier = Modifier,
    maxLines: Int = Int.MAX_VALUE,
    overflow: TextOverflow = TextOverflow.Clip,
    inlineEmojiSize: TextUnit = 22.sp,
    allowStandaloneLarge: Boolean = false
) {
    if (allowStandaloneLarge) {
        val standalone = remember(text) { extractStandaloneCatEmojis(text) }
        if (!standalone.isNullOrEmpty()) {
            Row(
                modifier = modifier,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                standalone.forEach { item ->
                    Image(
                        painter = painterResource(item.drawableRes),
                        contentDescription = stringResource(item.labelRes),
                        modifier = Modifier.size(52.dp),
                        contentScale = ContentScale.Fit
                    )
                }
            }
            return
        }
    }
    val segments = remember(text) { parseCatEmojiSegments(text) }
    val hasEmoji = segments.any { it is CatEmojiSegment.Emoji }
    if (!hasEmoji) {
        Text(
            text = text,
            style = style,
            color = color,
            modifier = modifier,
            maxLines = maxLines,
            overflow = overflow
        )
        return
    }
    val annotated = remember(segments) {
        buildAnnotatedString {
            segments.forEach { segment ->
                when (segment) {
                    is CatEmojiSegment.Text -> append(segment.text)
                    is CatEmojiSegment.Emoji ->
                        appendInlineContent(segment.item.code, segment.item.code)
                }
            }
        }
    }
    val inlineContent = remember(segments, inlineEmojiSize) {
        segments
            .filterIsInstance<CatEmojiSegment.Emoji>()
            .associate { segment ->
                segment.item.code to InlineTextContent(
                    Placeholder(
                        width = inlineEmojiSize,
                        height = inlineEmojiSize,
                        placeholderVerticalAlign = PlaceholderVerticalAlign.Center
                    )
                ) {
                    Image(
                        painter = painterResource(segment.item.drawableRes),
                        contentDescription = null,
                        modifier = Modifier.fillMaxSize(),
                        contentScale = ContentScale.Fit
                    )
                }
            }
    }
    Text(
        text = annotated,
        style = style,
        color = color,
        modifier = modifier,
        maxLines = maxLines,
        overflow = overflow,
        inlineContent = inlineContent
    )
}

@Composable
fun CatEmojiQuickPicker(
    onEmojiSelected: (CatEmojiItem) -> Unit,
    modifier: Modifier = Modifier
) {
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
        modifier = modifier.fillMaxWidth()
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(max = 220.dp)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 8.dp, vertical = 6.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            CatEmojiPack.entries.forEach { pack ->
                val titleRes = when (pack) {
                    CatEmojiPack.CATGIRL -> R.string.cat_emoji_tab_catgirl
                    CatEmojiPack.CREAM -> R.string.cat_emoji_tab_cream
                    CatEmojiPack.ORANGE -> R.string.cat_emoji_tab_orange
                    CatEmojiPack.INK -> R.string.cat_emoji_tab_ink
                }
                Text(
                    text = stringResource(titleRes),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    catEmojisForPack(pack).forEach { item ->
                        Image(
                            painter = painterResource(item.drawableRes),
                            contentDescription = stringResource(item.labelRes),
                            modifier = Modifier
                                .size(40.dp)
                                .background(
                                    MaterialTheme.colorScheme.surface,
                                    RoundedCornerShape(8.dp)
                                )
                                .clickable { onEmojiSelected(item) }
                                .padding(4.dp),
                            contentScale = ContentScale.Fit
                        )
                    }
                }
            }
        }
    }
}
