package com.catchat.app

import android.app.Activity
import android.app.Application
import android.content.Context
import android.os.Bundle
import coil.Coil
import coil.ImageLoader
import coil.ImageLoaderFactory
import com.catchat.app.data.local.CatChatDatabase
import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.SessionPrefs
import com.catchat.app.data.repo.AuthRepository
import com.catchat.app.data.repo.AuthenticatedImageLoaderFactory
import com.catchat.app.data.repo.ChatRepository
import com.catchat.app.data.repo.FeedRepository
import com.catchat.app.data.repo.MediaRepository
import com.catchat.app.data.repo.StickerRepository
import com.catchat.app.data.repo.WorldRepository
import com.catchat.app.data.remote.WorldUserView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

object AppLifecycleState {
    @Volatile
    private var startedActivityCount: Int = 0

    val isInForeground: Boolean
        get() = startedActivityCount > 0

    fun onActivityStarted() {
        startedActivityCount += 1
    }

    fun onActivityStopped() {
        startedActivityCount = (startedActivityCount - 1).coerceAtLeast(0)
    }
}

class AppContainer(context: Context) {
    val appContext: Context = context.applicationContext
    val prefs: SessionPrefs = SessionPrefs(appContext)
    private val _pendingConversationId = MutableStateFlow<String?>(null)
    val pendingConversationId: StateFlow<String?> =
        _pendingConversationId.asStateFlow()
    val database: CatChatDatabase = CatChatDatabase.getInstance(appContext)
    val chatDao = database.chatDao()
    val feedDao = database.feedDao()
    val apiClient: ApiClient = ApiClient(
        baseUrlProvider = { prefs.serverUrl },
        tokenProvider = { prefs.accessToken }
    )
    val realtimeClient: RealtimeClient = RealtimeClient(
        serverUrlProvider = { prefs.serverUrl },
        tokenProvider = { prefs.accessToken }
    )
    val imageLoaderFactory: AuthenticatedImageLoaderFactory =
        AuthenticatedImageLoaderFactory(appContext) { prefs.accessToken }
    val imageLoader: ImageLoader = imageLoaderFactory.newImageLoader()
    val mediaRepository: MediaRepository = MediaRepository(
        appContext,
        prefs,
        apiClient
    )
    val applicationScope: CoroutineScope =
        CoroutineScope(SupervisorJob() + Dispatchers.IO)
    val worldRepository: WorldRepository = WorldRepository(
        apiClient = apiClient,
        realtimeClient = realtimeClient,
        scope = applicationScope
    )
    val worldView: StateFlow<WorldUserView?> = worldRepository.worldView
    val chatRepository: ChatRepository = ChatRepository(
        chatDao = chatDao,
        apiClient = apiClient,
        prefs = prefs,
        realtimeClient = realtimeClient,
        scope = applicationScope,
        cacheDir = appContext.cacheDir,
        notificationDispatcher = { message, conversationTitle ->
            if (prefs.notificationsEnabled) {
                CatChatNotificationHelper.showMessageNotification(
                    appContext,
                    message,
                    conversationTitle
                )
            }
        },
        isAppInForeground = { AppLifecycleState.isInForeground }
    )
    val feedRepository: FeedRepository = FeedRepository(
        feedDao = feedDao,
        apiClient = apiClient,
        prefs = prefs,
        realtimeClient = realtimeClient,
        scope = applicationScope,
        cacheDir = appContext.cacheDir
    )
    val stickerRepository: StickerRepository = StickerRepository(
        context = appContext,
        prefs = prefs
    )
    val authRepository: AuthRepository = AuthRepository(
        prefs = prefs,
        apiClient = apiClient,
        realtimeClient = realtimeClient,
        database = database,
        chatRepository = chatRepository,
        feedRepository = feedRepository,
        worldRepository = worldRepository,
        stickerRepository = stickerRepository,
        imageLoader = imageLoader,
        avatarCacheSaver = { url ->
            if (url.isNullOrBlank()) null else mediaRepository.cacheLoginAvatar(url)
        }
    )

    init {
        stickerRepository.reloadForCurrentUser()
        chatRepository.start()
        feedRepository.start()
        worldRepository.start()
    }

    fun requestOpenConversation(conversationId: String?) {
        _pendingConversationId.value =
            conversationId?.takeIf { it.isNotBlank() }
    }

    fun consumePendingConversation(): String? {
        val current = _pendingConversationId.value
        _pendingConversationId.value = null
        return current
    }
}

class CatChatApp : Application(), ImageLoaderFactory {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
        Coil.setImageLoader(this)
        CatChatNotificationHelper.ensureChannels(this)
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityCreated(
                activity: Activity,
                savedInstanceState: Bundle?
            ) = Unit

            override fun onActivityStarted(activity: Activity) {
                AppLifecycleState.onActivityStarted()
            }

            override fun onActivityResumed(activity: Activity) = Unit
            override fun onActivityPaused(activity: Activity) = Unit

            override fun onActivityStopped(activity: Activity) {
                AppLifecycleState.onActivityStopped()
            }

            override fun onActivitySaveInstanceState(
                activity: Activity,
                outState: Bundle
            ) = Unit

            override fun onActivityDestroyed(activity: Activity) = Unit
        })
    }

    override fun newImageLoader(): ImageLoader = container.imageLoader
}
