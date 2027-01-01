@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.common

import android.os.SystemClock
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.R
import com.catchat.app.data.remote.WorldNearbyActor
import com.catchat.app.data.remote.WorldNearbyScene
import com.catchat.app.data.remote.WorldObservableEvent
import com.catchat.app.data.remote.WorldSceneMember
import com.catchat.app.data.remote.WorldUserView
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private fun cleanWorldText(value: String?): String {
    val text = value?.trim().orEmpty()
    if (
        text.isEmpty() ||
        text.lowercase() in setOf(
            "unknown",
            "none",
            "null",
            "n/a",
            "未知"
        )
    ) {
        return ""
    }
    return text
}

fun worldEffectiveLocation(view: WorldUserView?): String =
    cleanWorldText(view?.self?.location).ifEmpty {
        cleanWorldText(view?.location)
    }

fun worldEffectiveActivity(view: WorldUserView?): String =
    cleanWorldText(view?.self?.activity).ifEmpty {
        cleanWorldText(view?.activity)
    }

fun worldDestinationLocation(view: WorldUserView?): String =
    cleanWorldText(view?.destinationLocation).ifEmpty {
        cleanWorldText(view?.self?.destinationLocation)
    }

fun worldIsEnRoute(view: WorldUserView?): Boolean {
    val state = cleanWorldText(view?.self?.movementState).ifEmpty {
        cleanWorldText(view?.movementState)
    }
    return state.equals("en_route", ignoreCase = true)
}

private fun memberDisplayName(member: WorldSceneMember): String =
    cleanWorldText(member.displayName).ifEmpty {
        cleanWorldText(member.actorId)
    }

fun worldCompanionNames(view: WorldUserView?): List<String> {
    if (view == null) return emptyList()
    val names = LinkedHashSet<String>()
    for (member in view.physicalCompanions) {
        memberDisplayName(member).takeIf { it.isNotEmpty() }?.let(names::add)
    }
    for (member in view.virtualCompanions) {
        memberDisplayName(member).takeIf { it.isNotEmpty() }?.let(names::add)
    }
    for (member in view.physicalScene?.companions.orEmpty()) {
        memberDisplayName(member).takeIf { it.isNotEmpty() }?.let(names::add)
    }
    for (member in view.virtualScene?.companions.orEmpty()) {
        memberDisplayName(member).takeIf { it.isNotEmpty() }?.let(names::add)
    }
    return names.toList()
}

fun worldSceneMemberNames(scene: WorldNearbyScene): List<String> =
    scene.members.mapNotNull { member ->
        memberDisplayName(member).takeIf { it.isNotEmpty() }
    }.distinct()

fun worldNearbyNames(view: WorldUserView?): List<String> {
    if (view == null) return emptyList()
    val names = LinkedHashSet<String>()
    for (scene in view.nearbyScenes) {
        worldSceneMemberNames(scene).forEach(names::add)
    }
    for (actor in view.nearbyActors) {
        cleanWorldText(actor.displayName)
            .ifEmpty { cleanWorldText(actor.actorId) }
            .takeIf { it.isNotEmpty() }
            ?.let(names::add)
    }
    return names.toList()
}

fun worldNearbyCount(view: WorldUserView?): Int {
    if (view == null) return 0
    val companions = worldCompanionNames(view).toSet()
    return worldNearbyNames(view).count { it !in companions }
}

private fun hasMeaningfulNearbyActors(view: WorldUserView): Boolean =
    view.nearbyActors.any { actor ->
        cleanWorldText(actor.displayName).isNotEmpty() ||
            cleanWorldText(actor.actorId).isNotEmpty() ||
            cleanWorldText(actor.activity).isNotEmpty() ||
            cleanWorldText(actor.sceneActivity).isNotEmpty()
    }

private fun hasMeaningfulNearbyScenes(view: WorldUserView): Boolean =
    view.nearbyScenes.any { scene ->
        cleanWorldText(scene.id).isNotEmpty() ||
            cleanWorldText(scene.activity).isNotEmpty() ||
            worldSceneMemberNames(scene).isNotEmpty()
    }

/**
 * Legacy pure utility retained for callers/tests. ChatsScreen no longer renders
 * any top world banner.
 */
fun shouldShowWorldBanner(view: WorldUserView?): Boolean {
    if (view == null || !view.enabled) return false
    val location = worldEffectiveLocation(view)
    val destination = worldDestinationLocation(view)
    val moving = worldIsEnRoute(view)
    val companions = worldCompanionNames(view)
    val nearby = worldNearbyNames(view)
    return location.isNotEmpty() ||
        (moving && destination.isNotEmpty()) ||
        companions.isNotEmpty() ||
        nearby.isNotEmpty() ||
        hasMeaningfulNearbyActors(view) ||
        hasMeaningfulNearbyScenes(view)
}

fun worldObservableEventsForPlace(
    view: WorldUserView?,
    placeId: String? = null
): List<WorldObservableEvent> {
    if (view == null || !view.enabled) return emptyList()
    val expectedPlaceId = cleanWorldText(placeId)
    val sorted = view.observableEvents
        .filter { event ->
            cleanWorldText(event.description).isNotEmpty() &&
                (
                    expectedPlaceId.isEmpty() ||
                        cleanWorldText(event.placeId) == expectedPlaceId
                    )
        }
        .sortedWith(
            compareByDescending<WorldObservableEvent> { it.createdAt }
                .thenByDescending { it.expiresAt }
        )
    val seenActors = mutableSetOf<String>()
    return sorted.filter { event ->
        val actorId = cleanWorldText(event.actorId)
        if (actorId.isEmpty()) {
            true
        } else {
            val actorKey = "${event.actorType.trim().lowercase()}:$actorId"
            seenActors.add(actorKey)
        }
    }
}

fun filterActiveObservableEvents(
    events: List<WorldObservableEvent>,
    serverNowMs: Long
): List<WorldObservableEvent> = events.filter { event ->
    event.expiresAt <= 0L || event.expiresAt > serverNowMs
}

fun formatObservableEventSummary(
    event: WorldObservableEvent,
    fallbackActorName: String? = null
): String {
    val description = cleanWorldText(event.description)
    if (description.isEmpty()) return ""
    val actorName = cleanWorldText(event.actorName).ifEmpty {
        cleanWorldText(fallbackActorName)
    }
    if (actorName.isEmpty()) return description
    return if (description.startsWith(actorName)) {
        description
    } else {
        "$actorName：$description"
    }
}

fun worldHasPerceivedState(view: WorldUserView?): Boolean {
    if (view == null || !view.enabled) return false
    return worldEffectiveLocation(view).isNotEmpty() ||
        worldEffectiveActivity(view).isNotEmpty() ||
        (worldIsEnRoute(view) && worldDestinationLocation(view).isNotEmpty()) ||
        worldCompanionNames(view).isNotEmpty() ||
        worldNearbyNames(view).isNotEmpty() ||
        hasMeaningfulNearbyActors(view) ||
        hasMeaningfulNearbyScenes(view) ||
        worldObservableEventsForPlace(view).isNotEmpty()
}

fun shouldShowWorldLeaveAction(view: WorldUserView?): Boolean {
    if (view == null || !view.enabled) return false
    val location = worldEffectiveLocation(view)
    val destination = worldDestinationLocation(view)
    val placeId = cleanWorldText(view.placeId).ifEmpty {
        cleanWorldText(view.self?.placeId)
    }
    return location.isNotEmpty() ||
        placeId.isNotEmpty() ||
        (worldIsEnRoute(view) && destination.isNotEmpty())
}

fun worldIndependentNearbyActors(
    view: WorldUserView?
): List<WorldNearbyActor> {
    if (view == null) return emptyList()
    val scenes = view.nearbyScenes.filter {
        worldSceneMemberNames(it).isNotEmpty() ||
            cleanWorldText(it.activity).isNotEmpty()
    }
    val sceneMemberIds = scenes.flatMap { scene ->
        scene.members.mapNotNull { member ->
            cleanWorldText(member.actorId).takeIf { it.isNotEmpty() }
                ?: cleanWorldText(member.displayName).takeIf { it.isNotEmpty() }
        }
    }.toSet()
    val sceneMemberNames = scenes.flatMap { worldSceneMemberNames(it) }.toSet()
    return view.nearbyActors.filter { actor ->
        val id = cleanWorldText(actor.actorId)
        val name = cleanWorldText(actor.displayName)
        id !in sceneMemberIds &&
            name !in sceneMemberNames &&
            cleanWorldText(actor.sceneId).isEmpty() &&
            (name.isNotEmpty() || id.isNotEmpty())
    }
}

private fun nearbyActorActivity(actor: WorldNearbyActor): String =
    cleanWorldText(actor.activity).ifEmpty {
        cleanWorldText(actor.sceneActivity)
    }

@Composable
fun WorldStatusSheet(
    container: AppContainer,
    view: WorldUserView?,
    onDismiss: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val liveView by container.worldRepository.worldView.collectAsState(
        initial = view
    )
    val currentView = liveView ?: view
    var submitting by remember { mutableStateOf(false) }
    var observableClockTick by remember { mutableStateOf(0L) }
    val rawObservableEvents = remember(currentView) {
        worldObservableEventsForPlace(currentView)
    }
    val serverBaseNowMs = currentView?.nowMs ?: 0L
    val receivedAtElapsed = remember(liveView) {
        SystemClock.elapsedRealtime()
    }
    val activeObservableEvents = remember(
        rawObservableEvents,
        serverBaseNowMs,
        receivedAtElapsed,
        observableClockTick
    ) {
        val serverNow = if (serverBaseNowMs > 0L) {
            serverBaseNowMs +
                (SystemClock.elapsedRealtime() - receivedAtElapsed)
        } else {
            System.currentTimeMillis()
        }
        filterActiveObservableEvents(rawObservableEvents, serverNow)
    }
    LaunchedEffect(Unit) {
        runCatching {
            container.worldRepository.refreshWorldView()
        }
    }
    LaunchedEffect(activeObservableEvents, serverBaseNowMs, receivedAtElapsed) {
        val nextExpiry = activeObservableEvents
            .mapNotNull { event -> event.expiresAt.takeIf { it > 0L } }
            .minOrNull() ?: return@LaunchedEffect
        val serverNow = if (serverBaseNowMs > 0L) {
            serverBaseNowMs +
                (SystemClock.elapsedRealtime() - receivedAtElapsed)
        } else {
            System.currentTimeMillis()
        }
        val waitMs = nextExpiry - serverNow
        if (waitMs > 0L) {
            delay(waitMs + 100L)
        }
        observableClockTick += 1L
    }

    fun submitLeave() {
        if (submitting) return
        submitting = true
        scope.launch {
            val succeeded = try {
                container.worldRepository.updateMyWorldPresence(action = "leave")
                runCatching {
                    container.chatRepository.refreshConversations()
                }
                showToast(context, context.getString(R.string.world_dialog_left))
                true
            } catch (error: Exception) {
                showToast(
                    context,
                    context.getString(
                        R.string.world_dialog_update_failed,
                        localizedApiErrorMessage(context, error)
                    )
                )
                false
            }
            submitting = false
            if (succeeded) onDismiss()
        }
    }

    AlertDialog(
        onDismissRequest = { if (!submitting) onDismiss() },
        title = { Text(stringResource(R.string.world_sheet_title)) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                val displayedView = currentView
                if (
                    displayedView == null ||
                    !worldHasPerceivedState(
                        displayedView.copy(
                            observableEvents = activeObservableEvents
                        )
                    )
                ) {
                    Text(
                        text = stringResource(R.string.world_sheet_empty),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                } else {
                    val activeView = displayedView
                    val location = worldEffectiveLocation(activeView)
                    val activity = worldEffectiveActivity(activeView)
                    val destination = worldDestinationLocation(activeView)
                    if (
                        worldIsEnRoute(activeView) &&
                        destination.isNotEmpty()
                    ) {
                        Text(
                            text = "🚶 " + context.getString(
                                R.string.world_banner_heading_to,
                                destination
                            ),
                            fontWeight = FontWeight.Medium
                        )
                    }
                    if (location.isNotEmpty()) {
                        Text(
                            text = stringResource(
                                R.string.world_dialog_current_location
                            ),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(text = location)
                    }
                    if (activity.isNotEmpty()) {
                        Text(
                            text = stringResource(
                                R.string.world_dialog_current_activity
                            ),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(text = activity)
                    }
                    val companions = worldCompanionNames(activeView)
                    if (companions.isNotEmpty()) {
                        Text(
                            text = stringResource(
                                R.string.world_dialog_companions
                            ),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(text = companions.joinToString("、"))
                    }
                    val scenes = activeView.nearbyScenes.filter {
                        worldSceneMemberNames(it).isNotEmpty() ||
                            cleanWorldText(it.activity).isNotEmpty()
                    }
                    val independentActors = worldIndependentNearbyActors(activeView)
                    if (scenes.isNotEmpty()) {
                        Text(
                            text = stringResource(
                                R.string.world_dialog_nearby_scenes
                            ),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        scenes.forEach { scene ->
                            val names = worldSceneMemberNames(scene)
                                .joinToString("、")
                                .ifEmpty {
                                    stringResource(
                                        R.string.world_banner_nearby_placeholder
                                    )
                                }
                            val sceneActivity = cleanWorldText(scene.activity)
                            val line = if (sceneActivity.isNotEmpty()) {
                                context.getString(
                                    R.string.world_dialog_scene_line,
                                    names,
                                    sceneActivity
                                )
                            } else {
                                names
                            }
                            Text(text = "• $line")
                        }
                    }
                    if (independentActors.isNotEmpty()) {
                        Text(
                            text = stringResource(
                                R.string.world_dialog_nearby_people
                            ),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        independentActors.forEach { actor ->
                            val name = cleanWorldText(actor.displayName)
                                .ifEmpty { cleanWorldText(actor.actorId) }
                                .ifEmpty {
                                    stringResource(
                                        R.string.world_banner_nearby_placeholder
                                    )
                                }
                            val actorActivity = nearbyActorActivity(actor)
                            val line = if (actorActivity.isNotEmpty()) {
                                context.getString(
                                    R.string.world_dialog_actor_activity,
                                    name,
                                    actorActivity
                                )
                            } else {
                                name
                            }
                            Text(text = "• $line")
                        }
                    }
                    val observableEvents = activeObservableEvents
                    if (observableEvents.isNotEmpty()) {
                        HorizontalDivider(
                            color = MaterialTheme.colorScheme.outlineVariant
                        )
                        Text(
                            text = stringResource(
                                R.string.world_observable_title
                            ),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        observableEvents.forEach { event ->
                            val line = formatObservableEventSummary(event)
                            if (line.isNotEmpty()) {
                                Text(text = "• $line")
                            }
                        }
                    }
                    if (
                        companions.isEmpty() &&
                        scenes.isEmpty() &&
                        independentActors.isEmpty() &&
                        observableEvents.isEmpty()
                    ) {
                        Text(
                            text = stringResource(
                                R.string.world_dialog_empty_nearby
                            ),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }
            }
        },
        confirmButton = {
            if (shouldShowWorldLeaveAction(currentView)) {
                TextButton(
                    enabled = !submitting,
                    onClick = { submitLeave() }
                ) {
                    if (submitting) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(16.dp),
                            strokeWidth = 2.dp
                        )
                        Spacer(Modifier.width(6.dp))
                    }
                    Text(stringResource(R.string.world_sheet_leave))
                }
            }
        },
        dismissButton = {
            TextButton(
                enabled = !submitting,
                onClick = onDismiss
            ) {
                Text(stringResource(R.string.common_close))
            }
        }
    )
}

@Composable
fun WorldStatusDialog(
    container: AppContainer,
    view: WorldUserView?,
    onDismiss: () -> Unit
) {
    WorldStatusSheet(
        container = container,
        view = view,
        onDismiss = onDismiss
    )
}
