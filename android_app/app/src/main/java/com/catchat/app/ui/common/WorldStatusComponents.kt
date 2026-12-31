@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.layout.ExperimentalLayoutApi::class
)

package com.catchat.app.ui.common

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.catchat.app.AppContainer
import com.catchat.app.R
import com.catchat.app.data.remote.WorldNearbyScene
import com.catchat.app.data.remote.WorldSceneMember
import com.catchat.app.data.remote.WorldUserView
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
 * Zero-intrusion gate for the top environment capsule: disabled or empty
 * worlds must render nothing at all (0dp).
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

private fun nearbyActorActivity(actor: com.catchat.app.data.remote.WorldNearbyActor): String =
    cleanWorldText(actor.activity).ifEmpty {
        cleanWorldText(actor.sceneActivity)
    }

@Composable
fun WorldStatusBanner(
    view: WorldUserView?,
    onClick: () -> Unit,
    modifier: Modifier = Modifier
) {
    if (!shouldShowWorldBanner(view)) return
    val context = LocalContext.current
    val location = worldEffectiveLocation(view)
    val destination = worldDestinationLocation(view)
    val moving = worldIsEnRoute(view) && destination.isNotEmpty()
    val companions = worldCompanionNames(view)
    val companionSet = companions.toSet()
    val nearby = worldNearbyNames(view).filterNot { it in companionSet }
    val heading = if (moving) {
        context.getString(R.string.world_banner_heading_to, destination)
    } else {
        location.ifEmpty {
            context.getString(R.string.world_banner_nearby_placeholder)
        }
    }
    val parts = mutableListOf(
        "${if (moving) "🚶" else "📍"} $heading"
    )
    if (companions.isNotEmpty()) {
        parts.add(
            context.getString(
                R.string.world_banner_company,
                companions.joinToString("、")
            )
        )
    }
    if (nearby.isNotEmpty()) {
        parts.add(
            context.getString(
                R.string.world_banner_nearby,
                nearby.joinToString("、")
            )
        )
    }
    val summary = parts.joinToString(" · ")
    Surface(
        modifier = modifier
            .padding(horizontal = 12.dp)
            .padding(bottom = 4.dp)
            .clip(RoundedCornerShape(999.dp))
            .clickable(onClick = onClick),
        shape = RoundedCornerShape(999.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.7f),
        tonalElevation = 0.dp
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 7.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = summary,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
        }
    }
}

@Composable
fun WorldStatusDialog(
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
    var locationInput by remember {
        mutableStateOf(worldEffectiveLocation(currentView))
    }
    var activityInput by remember {
        mutableStateOf(worldEffectiveActivity(currentView))
    }
    var submitting by remember { mutableStateOf(false) }

    fun submitPresent(locationValue: String, activityValue: String?) {
        val location = locationValue.trim()
        if (submitting || location.isEmpty()) return
        submitting = true
        scope.launch {
            val succeeded = try {
                container.worldRepository.updateMyWorldPresence(
                    action = "present",
                    location = location,
                    activity = activityValue?.trim()?.takeIf { it.isNotEmpty() }
                )
                showToast(context, context.getString(R.string.world_dialog_saved))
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

    fun submitLeave() {
        if (submitting) return
        submitting = true
        scope.launch {
            val succeeded = try {
                container.worldRepository.updateMyWorldPresence(action = "leave")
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
        title = { Text(stringResource(R.string.world_dialog_title)) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                if (currentView != null && currentView.enabled) {
                    val location = worldEffectiveLocation(currentView)
                    val activity = worldEffectiveActivity(currentView)
                    val destination = worldDestinationLocation(currentView)
                    if (worldIsEnRoute(currentView) && destination.isNotEmpty()) {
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
                            text = stringResource(R.string.world_dialog_current_location),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(text = location)
                    }
                    if (activity.isNotEmpty()) {
                        Text(
                            text = stringResource(R.string.world_dialog_current_activity),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(text = activity)
                    }
                    val companions = worldCompanionNames(currentView)
                    if (companions.isNotEmpty()) {
                        Text(
                            text = stringResource(R.string.world_dialog_companions),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Text(text = companions.joinToString("、"))
                    }
                    val scenes = currentView.nearbyScenes.filter {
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
                    val independentActors = currentView.nearbyActors.filter { actor ->
                        val id = cleanWorldText(actor.actorId)
                        val name = cleanWorldText(actor.displayName)
                        id !in sceneMemberIds &&
                            name !in sceneMemberNames &&
                            cleanWorldText(actor.sceneId).isEmpty() &&
                            (name.isNotEmpty() || id.isNotEmpty())
                    }
                    if (scenes.isNotEmpty()) {
                        Text(
                            text = stringResource(R.string.world_dialog_nearby_scenes),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        scenes.forEach { scene ->
                            val names = worldSceneMemberNames(scene)
                                .joinToString("、")
                                .ifEmpty {
                                    stringResource(R.string.world_banner_nearby_placeholder)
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
                            text = stringResource(R.string.world_dialog_nearby_people),
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        independentActors.forEach { actor ->
                            val name = cleanWorldText(actor.displayName)
                                .ifEmpty { cleanWorldText(actor.actorId) }
                                .ifEmpty { stringResource(R.string.world_banner_nearby_placeholder) }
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
                    if (
                        companions.isEmpty() &&
                        scenes.isEmpty() &&
                        independentActors.isEmpty()
                    ) {
                        Text(
                            text = stringResource(R.string.world_dialog_empty_nearby),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                }

                if (currentView?.recentPlaces?.isNotEmpty() == true) {
                    HorizontalDivider(
                        color = MaterialTheme.colorScheme.outlineVariant
                    )
                    Text(
                        text = stringResource(R.string.world_dialog_recent_places),
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(2.dp)
                    ) {
                        currentView?.recentPlaces.orEmpty().forEach { place ->
                            FilterChip(
                                selected = locationInput == place,
                                enabled = !submitting,
                                onClick = {
                                    locationInput = place
                                    submitPresent(
                                        place,
                                        activityInput.takeIf { it.isNotBlank() }
                                    )
                                },
                                label = { Text(place) }
                            )
                        }
                    }
                }

                HorizontalDivider(
                    color = MaterialTheme.colorScheme.outlineVariant
                )
                OutlinedTextField(
                    value = locationInput,
                    onValueChange = { locationInput = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = {
                        Text(stringResource(R.string.world_dialog_location_label))
                    },
                    placeholder = {
                        Text(
                            stringResource(
                                R.string.world_dialog_location_placeholder
                            )
                        )
                    },
                    enabled = !submitting,
                    singleLine = true
                )
                OutlinedTextField(
                    value = activityInput,
                    onValueChange = { activityInput = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = {
                        Text(stringResource(R.string.world_dialog_activity_label))
                    },
                    placeholder = {
                        Text(
                            stringResource(
                                R.string.world_dialog_activity_placeholder
                            )
                        )
                    },
                    enabled = !submitting,
                    singleLine = true
                )
                OutlinedButton(
                    onClick = { submitLeave() },
                    enabled = !submitting,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text(stringResource(R.string.world_dialog_leave))
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = !submitting && locationInput.trim().isNotEmpty(),
                onClick = {
                    submitPresent(
                        locationInput,
                        activityInput.takeIf { it.isNotBlank() }
                    )
                }
            ) {
                if (submitting) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(16.dp),
                        strokeWidth = 2.dp
                    )
                    Spacer(Modifier.width(6.dp))
                }
                Text(stringResource(R.string.world_dialog_set_present))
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
