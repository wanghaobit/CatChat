package com.catchat.app.data.remote

import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.encodeToString
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

fun isActiveSocket(
    stopped: Boolean,
    current: Any?,
    candidate: Any?
): Boolean = !stopped && current != null && current === candidate

enum class ConnectionState {
    DISCONNECTED,
    CONNECTING,
    RECONNECTING,
    CONNECTED
}

class RealtimeClient(
    private val serverUrlProvider: () -> String,
    private val tokenProvider: () -> String?,
    private val httpClient: OkHttpClient = defaultHttpClient(),
    private val pingIntervalMs: Long = 25_000L,
    private val initialReconnectDelayMs: Long = 1_000L,
    private val maxReconnectDelayMs: Long = 30_000L
) {
    constructor(serverUrl: String, token: String? = null) : this(
        { ServerUrls.normalize(serverUrl) },
        { token },
        defaultHttpClient()
    )

    companion object {
        fun defaultHttpClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .writeTimeout(15, TimeUnit.SECONDS)
            .build()
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val _events = MutableSharedFlow<WsEvent>(extraBufferCapacity = 64)
    val events: SharedFlow<WsEvent> = _events.asSharedFlow()
    private val _connectionState = MutableStateFlow(ConnectionState.DISCONNECTED)
    val connectionState: StateFlow<ConnectionState> = _connectionState.asStateFlow()
    private val _reconnectEvents = MutableSharedFlow<Unit>(extraBufferCapacity = 1)
    val reconnectEvents: SharedFlow<Unit> = _reconnectEvents.asSharedFlow()

    /** Optional callback invoked after an authenticated reconnection succeeds. */
    var onReconnected: (() -> Unit)? = null

    @Volatile
    private var stopped = true

    @Volatile
    private var webSocket: WebSocket? = null
    private var reconnectJob: Job? = null
    private var pingJob: Job? = null
    private var authTimeoutJob: Job? = null
    private var reconnectDelayMs = initialReconnectDelayMs
    private var hasConnectedOnce = false

    fun connect() {
        if (!stopped && (webSocket != null || reconnectJob?.isActive == true)) return
        stopped = false
        openSocket()
    }

    fun start() = connect()

    fun disconnect() {
        stopped = true
        reconnectJob?.cancel()
        reconnectJob = null
        pingJob?.cancel()
        pingJob = null
        authTimeoutJob?.cancel()
        authTimeoutJob = null
        val socket = webSocket
        webSocket = null
        socket?.close(1000, "logout")
        hasConnectedOnce = false
        reconnectDelayMs = initialReconnectDelayMs
        _connectionState.value = ConnectionState.DISCONNECTED
    }

    fun stop() = disconnect()

    fun reconnectNow() {
        stopped = false
        reconnectJob?.cancel()
        reconnectJob = null
        val old = webSocket
        webSocket = null
        old?.cancel()
        _connectionState.value = ConnectionState.RECONNECTING
        openSocket()
    }

    fun sendRaw(text: String): Boolean {
        val socket = webSocket ?: return false
        return socket.send(text)
    }

    private fun openSocket() {
        if (stopped) return
        _connectionState.value = if (hasConnectedOnce) {
            ConnectionState.RECONNECTING
        } else {
            ConnectionState.CONNECTING
        }
        val wsUrl = ServerUrls.webSocketUrl(serverUrlProvider())
        val httpUrl = if (wsUrl.startsWith("wss://")) {
            "https://" + wsUrl.removePrefix("wss://")
        } else {
            "http://" + wsUrl.removePrefix("ws://")
        }
        val request = Request.Builder()
            .url(httpUrl)
            .header("ngrok-skip-browser-warning", "true")
            .build()
        webSocket = httpClient.newWebSocket(request, RealtimeListener())
    }

    @Synchronized
    private fun handleDisconnect(socket: WebSocket) {
        if (!isActiveSocket(stopped, webSocket, socket)) return
        webSocket = null
        pingJob?.cancel()
        pingJob = null
        authTimeoutJob?.cancel()
        authTimeoutJob = null
        _connectionState.value = ConnectionState.RECONNECTING
        if (reconnectJob?.isActive == true) return
        val delayMs = reconnectDelayMs
        reconnectDelayMs = (reconnectDelayMs * 2).coerceAtMost(maxReconnectDelayMs)
        reconnectJob = scope.launch {
            delay(delayMs)
            if (!stopped) openSocket()
        }
    }

    private fun startPingLoop(socket: WebSocket) {
        pingJob?.cancel()
        pingJob = scope.launch {
            val ping = AppJson.encodeToString(WsPingRequest.serializer(), WsPingRequest())
            while (isActiveSocket(stopped, webSocket, socket)) {
                delay(pingIntervalMs)
                if (!isActiveSocket(stopped, webSocket, socket)) break
                if (!socket.send(ping)) break
            }
        }
    }

    private inner class RealtimeListener : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            if (!isActiveSocket(stopped, this@RealtimeClient.webSocket, webSocket)) {
                webSocket.close(1000, "stale")
                return
            }
            val token = tokenProvider() ?: ""
            val auth = AppJson.encodeToString(
                WsAuthRequest.serializer(),
                WsAuthRequest(token = token)
            )
            webSocket.send(auth)
            startPingLoop(webSocket)
            authTimeoutJob?.cancel()
            authTimeoutJob = scope.launch {
                delay(5_000L)
                if (!isActiveSocket(stopped, this@RealtimeClient.webSocket, webSocket)) {
                    return@launch
                }
                if (_connectionState.value != ConnectionState.CONNECTED) {
                    webSocket.cancel()
                }
            }
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (!isActiveSocket(stopped, this@RealtimeClient.webSocket, webSocket)) {
                return
            }
            val event = runCatching {
                AppJson.decodeFromString<WsEvent>(text)
            }.getOrNull() ?: return
            if (event.type == "auth.ok") {
                authTimeoutJob?.cancel()
                authTimeoutJob = null
                reconnectDelayMs = initialReconnectDelayMs
                _connectionState.value = ConnectionState.CONNECTED
                val wasReconnect = hasConnectedOnce
                hasConnectedOnce = true
                _events.tryEmit(event)
                if (wasReconnect) {
                    _reconnectEvents.tryEmit(Unit)
                    onReconnected?.invoke()
                }
                return
            }
            _events.tryEmit(event)
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            if (!isActiveSocket(stopped, this@RealtimeClient.webSocket, webSocket)) {
                return
            }
            webSocket.close(1000, null)
            handleDisconnect(webSocket)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            handleDisconnect(webSocket)
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            handleDisconnect(webSocket)
        }
    }
}
