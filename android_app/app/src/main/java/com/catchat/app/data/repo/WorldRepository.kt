package com.catchat.app.data.repo

import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.UpdateUserWorldRequest
import com.catchat.app.data.remote.WorldUserView
import com.catchat.app.data.remote.WsEvent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/**
 * Lightweight account-scoped holder for the user's subjective world view.
 * All network refreshes are best-effort and never surface UI errors.
 */
class WorldRepository(
    private val apiClient: ApiClient,
    private val realtimeClient: RealtimeClient,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
) {
    private val _worldView = MutableStateFlow<WorldUserView?>(null)
    val worldView: StateFlow<WorldUserView?> = _worldView.asStateFlow()

    private var started = false

    fun start() {
        if (started) return
        started = true
        scope.launch {
            realtimeClient.events.collect { event ->
                handleRealtimeEvent(event)
            }
        }
    }

    /** Process a WS event; world.view.updated updates the state immediately. */
    suspend fun handleRealtimeEvent(event: WsEvent) {
        if (event.type != "world.view.updated") return
        val view = event.view
        if (view != null) {
            _worldView.value = view
        } else {
            refreshWorldView()
        }
    }

    /**
     * Best-effort GET /api/world/me. A disabled or missing world API is
     * represented as WorldUserView(enabled = false), never as a UI error.
     */
    suspend fun refreshWorldView(): WorldUserView? {
        return try {
            val view = apiClient.getWorldMe()
            _worldView.value = view
            view
        } catch (error: ApiException) {
            if (
                error.statusCode == 404 ||
                error.code == "WORLD_STATE_DISABLED" ||
                error.code == "NOT_FOUND"
            ) {
                val disabled = WorldUserView(enabled = false)
                _worldView.value = disabled
                disabled
            } else {
                _worldView.value
            }
        } catch (_: Exception) {
            _worldView.value
        }
    }

    suspend fun updateMyWorldPresence(
        action: String = "present",
        location: String? = null,
        activity: String? = null,
        destination: String? = null,
        ttlMinutes: Int? = null
    ): WorldUserView {
        val view = apiClient.updateWorldMe(
            UpdateUserWorldRequest(
                action = action,
                location = location,
                activity = activity,
                destination = destination,
                ttlMinutes = ttlMinutes
            )
        )
        _worldView.value = view
        return view
    }

    suspend fun updateMyWorldPresence(request: UpdateUserWorldRequest): WorldUserView =
        updateMyWorldPresence(
            action = request.action,
            location = request.location,
            activity = request.activity,
            destination = request.destination,
            ttlMinutes = request.ttlMinutes
        )

    fun applyWorldEnabled(enabled: Boolean) {
        val current = _worldView.value
        _worldView.value = if (current != null) {
            current.copy(enabled = enabled)
        } else {
            WorldUserView(enabled = enabled)
        }
    }

    fun setWorldEnabled(enabled: Boolean) = applyWorldEnabled(enabled)

    fun resetInMemoryState() {
        _worldView.value = null
    }
}
