package com.clawchat.v2

import android.app.Application
import android.content.Context
import coil.Coil
import coil.ImageLoader
import coil.ImageLoaderFactory
import com.clawchat.v2.data.local.ClawChatDatabase
import com.clawchat.v2.data.remote.ApiClient
import com.clawchat.v2.data.remote.RealtimeClient
import com.clawchat.v2.data.remote.SessionPrefs
import com.clawchat.v2.data.repo.AuthRepository
import com.clawchat.v2.data.repo.AuthenticatedImageLoaderFactory
import com.clawchat.v2.data.repo.ChatRepository
import com.clawchat.v2.data.repo.FeedRepository
import com.clawchat.v2.data.repo.MediaRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

class AppContainer(context: Context) {
    val appContext: Context = context.applicationContext
    val prefs: SessionPrefs = SessionPrefs(appContext)
    val database: ClawChatDatabase = ClawChatDatabase.getInstance(appContext)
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
    val chatRepository: ChatRepository = ChatRepository(
        chatDao = chatDao,
        apiClient = apiClient,
        prefs = prefs,
        realtimeClient = realtimeClient,
        scope = applicationScope,
        cacheDir = appContext.cacheDir
    )
    val feedRepository: FeedRepository = FeedRepository(
        feedDao = feedDao,
        apiClient = apiClient,
        prefs = prefs,
        realtimeClient = realtimeClient,
        scope = applicationScope,
        cacheDir = appContext.cacheDir
    )
    val authRepository: AuthRepository = AuthRepository(
        prefs = prefs,
        apiClient = apiClient,
        realtimeClient = realtimeClient,
        database = database,
        chatRepository = chatRepository,
        feedRepository = feedRepository,
        imageLoader = imageLoader
    )

    init {
        chatRepository.start()
        feedRepository.start()
    }
}

class ClawChatApp : Application(), ImageLoaderFactory {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
        Coil.setImageLoader(this)
    }

    override fun newImageLoader(): ImageLoader = container.imageLoader
}
