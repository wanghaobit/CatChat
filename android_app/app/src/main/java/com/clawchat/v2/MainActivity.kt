@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.clawchat.v2

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.filled.ChatBubbleOutline
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.material.icons.filled.Explore
import androidx.compose.material.icons.filled.People
import androidx.compose.material.icons.outlined.Explore
import androidx.compose.material.icons.outlined.People
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.clawchat.v2.data.remote.ConnectionState
import com.clawchat.v2.ui.admin.AdminBotConfigScreen
import com.clawchat.v2.ui.admin.AdminGlobalLlmScreen
import com.clawchat.v2.ui.chats.ChatsScreen
import com.clawchat.v2.ui.common.formatUnreadCount
import com.clawchat.v2.ui.contacts.ContactsScreen
import com.clawchat.v2.ui.feed.ComposePostScreen
import com.clawchat.v2.ui.feed.FeedDetailScreen
import com.clawchat.v2.ui.feed.FeedScreen
import com.clawchat.v2.ui.login.LoginScreen
import com.clawchat.v2.ui.profile.UserSettingsDrawer
import com.clawchat.v2.ui.room.ChatRoomScreen
import com.clawchat.v2.ui.room.ChatSearchScreen
import com.clawchat.v2.ui.room.GroupManageScreen
import com.clawchat.v2.ui.theme.ClawChatTheme
import kotlinx.coroutines.launch

private object Routes {
    const val CHATS = "chats"
    const val FEED = "feed"
    const val CONTACTS = "contacts"
    const val COMPOSE_POST = "composePost"
    const val ROOM = "room/{conversationId}"
    const val CHAT_SEARCH = "chatSearch/{conversationId}"
    const val GROUP_MANAGE = "groupManage/{conversationId}"
    const val FEED_DETAIL = "feedDetail/{postId}"
    const val ADMIN_BOT = "adminBot/{botId}"
    const val ADMIN_GLOBAL_LLM = "adminGlobalLlm"
    const val HIGHLIGHT_MESSAGE_ID = "highlightMessageId"

    fun room(conversationId: String): String = "room/$conversationId"
    fun chatSearch(conversationId: String): String = "chatSearch/$conversationId"
    fun groupManage(conversationId: String): String = "groupManage/$conversationId"
    fun feedDetail(postId: String): String = "feedDetail/$postId"
    fun adminBot(botId: String): String = "adminBot/$botId"
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val container = (application as ClawChatApp).container
        handleNotificationIntent(intent, container)
        if (container.prefs.isLoggedIn() && container.prefs.keepaliveEnabled) {
            runCatching { CatChatConnectionService.start(this) }
        }
        setContent {
            ClawChatTheme {
                ClawChatAppRoot(container)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val container = (application as ClawChatApp).container
        handleNotificationIntent(intent, container)
    }

    private fun handleNotificationIntent(
        intent: Intent?,
        container: AppContainer
    ) {
        val conversationId = intent?.getStringExtra(
            CatChatNotificationHelper.EXTRA_CONVERSATION_ID
        )
        if (!conversationId.isNullOrBlank()) {
            container.requestOpenConversation(conversationId)
        }
    }
}

@Composable
fun ClawChatAppRoot(container: AppContainer) {
    var loggedIn by remember { mutableStateOf(container.prefs.isLoggedIn()) }
    Surface(
        modifier = Modifier.fillMaxSize(),
        color = MaterialTheme.colorScheme.background
    ) {
        if (loggedIn) {
            MainShell(
                container = container,
                onLoggedOut = { loggedIn = false }
            )
        } else {
            LoginScreen(
                container = container,
                onLoggedIn = { loggedIn = true }
            )
        }
    }
}

@Composable
private fun MainShell(
    container: AppContainer,
    onLoggedOut: () -> Unit
) {
    val navController = rememberNavController()
    val backStackEntry by navController.currentBackStackEntryAsState()
    val currentRoute = backStackEntry?.destination?.route
    val bottomRoutes = remember { setOf(Routes.CHATS, Routes.FEED, Routes.CONTACTS) }
    val showBottomBar = currentRoute == null || currentRoute in bottomRoutes
    val conversations by container.chatRepository.conversations.collectAsState(
        initial = emptyList()
    )
    val totalUnread = conversations.sumOf { it.unreadCount }
    val connectionState by container.realtimeClient.connectionState.collectAsState()
    val currentUser by container.prefs.currentUserFlow.collectAsState(
        initial = container.prefs.currentUser()
    )
    val drawerState = rememberDrawerState(initialValue = DrawerValue.Closed)
    val drawerScope = rememberCoroutineScope()

    val pendingConversationId by container.pendingConversationId.collectAsState()

    LaunchedEffect(Unit) {
        container.realtimeClient.connect()
        container.chatRepository.start()
        container.feedRepository.start()
        runCatching { container.chatRepository.syncAll() }
        runCatching { container.feedRepository.refreshFeed() }
        runCatching { container.authRepository.refreshMe() }
    }

    LaunchedEffect(pendingConversationId) {
        val conversationId = pendingConversationId
        if (!conversationId.isNullOrBlank()) {
            navController.navigate(Routes.room(conversationId)) {
                launchSingleTop = true
            }
            container.requestOpenConversation(null)
        }
    }

    val bannerText: String? = when (connectionState) {
        ConnectionState.CONNECTED -> null
        ConnectionState.CONNECTING, ConnectionState.RECONNECTING -> "连接中…"
        ConnectionState.DISCONNECTED -> "已断开，点击重连"
    }
    val bannerClickable = connectionState == ConnectionState.DISCONNECTED

    BackHandler(enabled = drawerState.isOpen) {
        drawerScope.launch { drawerState.close() }
    }

    ModalNavigationDrawer(
        drawerState = drawerState,
        gesturesEnabled = currentRoute == Routes.CHATS || drawerState.isOpen,
        drawerContent = {
            UserSettingsDrawer(
                container = container,
                currentUser = currentUser,
                isOpen = drawerState.isOpen,
                onClose = {
                    drawerScope.launch { drawerState.close() }
                },
                onOpenGlobalLlm = {
                    drawerScope.launch {
                        drawerState.close()
                        navController.navigate(Routes.ADMIN_GLOBAL_LLM) {
                            launchSingleTop = true
                        }
                    }
                },
                onLogout = { onLoggedOut() }
            )
        }
    ) {
    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        bottomBar = {
            if (showBottomBar) {
                NavigationBar(
                    containerColor = MaterialTheme.colorScheme.surface
                ) {
                    NavigationBarItem(
                        selected = currentRoute == Routes.CHATS || currentRoute == null,
                        onClick = { navigateTab(navController, Routes.CHATS) },
                        icon = {
                            BadgedBox(
                                badge = {
                                    if (totalUnread > 0) {
                                        Badge {
                                            Text(formatUnreadCount(totalUnread))
                                        }
                                    }
                                }
                            ) {
                                Icon(
                                    imageVector = if (
                                        currentRoute == Routes.CHATS ||
                                        currentRoute == null
                                    ) {
                                        Icons.AutoMirrored.Filled.Chat
                                    } else {
                                        Icons.Filled.ChatBubbleOutline
                                    },
                                    contentDescription = "消息"
                                )
                            }
                        },
                        label = { Text("消息") }
                    )
                    NavigationBarItem(
                        selected = currentRoute == Routes.CONTACTS,
                        onClick = { navigateTab(navController, Routes.CONTACTS) },
                        icon = {
                            Icon(
                                imageVector = if (currentRoute == Routes.CONTACTS) {
                                    Icons.Filled.People
                                } else {
                                    Icons.Outlined.People
                                },
                                contentDescription = "好友"
                            )
                        },
                        label = { Text("好友") }
                    )
                    NavigationBarItem(
                        selected = currentRoute == Routes.FEED,
                        onClick = { navigateTab(navController, Routes.FEED) },
                        icon = {
                            Icon(
                                imageVector = if (currentRoute == Routes.FEED) {
                                    Icons.Filled.Explore
                                } else {
                                    Icons.Outlined.Explore
                                },
                                contentDescription = "广场"
                            )
                        },
                        label = { Text("广场") }
                    )
                }
            }
        }
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .then(
                    if (bannerText != null) Modifier.statusBarsPadding() else Modifier
                )
        ) {
            if (bannerText != null) {
                ConnectionBanner(
                    text = bannerText,
                    clickable = bannerClickable,
                    onClick = { container.realtimeClient.reconnectNow() }
                )
            }
            NavHost(
                navController = navController,
                startDestination = Routes.CHATS,
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
            ) {
                composable(Routes.CHATS) {
                    ChatsScreen(
                        container = container,
                        currentUser = currentUser,
                        onOpenSettings = {
                            drawerScope.launch { drawerState.open() }
                        },
                        onOpenChat = { conversationId, highlightMessageId ->
                            navController.navigate(Routes.room(conversationId))
                            if (!highlightMessageId.isNullOrBlank()) {
                                navController.currentBackStackEntry
                                    ?.savedStateHandle
                                    ?.set(
                                        Routes.HIGHLIGHT_MESSAGE_ID,
                                        highlightMessageId
                                    )
                            }
                        }
                    )
                }
                composable(Routes.FEED) {
                    FeedScreen(
                        container = container,
                        onOpenPost = { postId ->
                            navController.navigate(Routes.feedDetail(postId))
                        },
                        onComposePost = {
                            navController.navigate(Routes.COMPOSE_POST)
                        }
                    )
                }
                composable(Routes.CONTACTS) {
                    ContactsScreen(
                        container = container,
                        currentUser = currentUser,
                        onOpenChat = { conversationId ->
                            navController.navigate(Routes.room(conversationId))
                        },
                        onOpenAdminBot = { botId ->
                            navController.navigate(Routes.adminBot(botId))
                        }
                    )
                }
                composable(
                    route = Routes.ROOM,
                    arguments = listOf(
                        navArgument("conversationId") { type = NavType.StringType }
                    )
                ) { entry ->
                    val conversationId = entry.arguments
                        ?.getString("conversationId")
                        .orEmpty()
                    if (conversationId.isNotEmpty()) {
                        val highlightMessageId by entry.savedStateHandle
                            .getStateFlow<String?>(Routes.HIGHLIGHT_MESSAGE_ID, null)
                            .collectAsState()
                        ChatRoomScreen(
                            container = container,
                            conversationId = conversationId,
                            onBack = { navController.popBackStack() },
                            onOpenSearch = {
                                navController.navigate(Routes.chatSearch(conversationId))
                            },
                            onOpenGroupManage = {
                                navController.navigate(Routes.groupManage(conversationId))
                            },
                            highlightMessageId = highlightMessageId,
                            onHighlightConsumed = {
                                entry.savedStateHandle[Routes.HIGHLIGHT_MESSAGE_ID] = null
                            }
                        )
                    }
                }
                composable(
                    route = Routes.CHAT_SEARCH,
                    arguments = listOf(
                        navArgument("conversationId") { type = NavType.StringType }
                    )
                ) { entry ->
                    val conversationId = entry.arguments
                        ?.getString("conversationId")
                        .orEmpty()
                    if (conversationId.isNotEmpty()) {
                        ChatSearchScreen(
                            container = container,
                            conversationId = conversationId,
                            onBack = { navController.popBackStack() },
                            onMessageSelected = { messageId ->
                                navController.previousBackStackEntry
                                    ?.savedStateHandle
                                    ?.set(Routes.HIGHLIGHT_MESSAGE_ID, messageId)
                                navController.popBackStack()
                            }
                        )
                    }
                }
                composable(
                    route = Routes.GROUP_MANAGE,
                    arguments = listOf(
                        navArgument("conversationId") { type = NavType.StringType }
                    )
                ) { entry ->
                    val conversationId = entry.arguments
                        ?.getString("conversationId")
                        .orEmpty()
                    if (conversationId.isNotEmpty()) {
                        GroupManageScreen(
                            container = container,
                            conversationId = conversationId,
                            onBack = { navController.popBackStack() },
                            onExited = {
                                navController.navigate(Routes.CHATS) {
                                    popUpTo(Routes.CHATS) { inclusive = false }
                                    launchSingleTop = true
                                }
                            }
                        )
                    }
                }
                composable(
                    route = Routes.FEED_DETAIL,
                    arguments = listOf(
                        navArgument("postId") { type = NavType.StringType }
                    )
                ) { entry ->
                    val postId = entry.arguments?.getString("postId").orEmpty()
                    if (postId.isNotEmpty()) {
                        FeedDetailScreen(
                            container = container,
                            postId = postId,
                            onBack = { navController.popBackStack() }
                        )
                    }
                }
                composable(Routes.COMPOSE_POST) {
                    ComposePostScreen(
                        container = container,
                        onBack = { navController.popBackStack() },
                        onPublished = { navController.popBackStack() }
                    )
                }
                composable(
                    route = Routes.ADMIN_BOT,
                    arguments = listOf(
                        navArgument("botId") { type = NavType.StringType }
                    )
                ) { entry ->
                    val botId = entry.arguments
                        ?.getString("botId")
                        .orEmpty()
                    if (botId.isNotEmpty()) {
                        AdminBotConfigScreen(
                            container = container,
                            botId = botId,
                            onBack = { navController.popBackStack() }
                        )
                    }
                }
                composable(Routes.ADMIN_GLOBAL_LLM) {
                    AdminGlobalLlmScreen(
                        container = container,
                        onBack = { navController.popBackStack() }
                    )
                }
            }
        }
    }
    }
}

@Composable
private fun ConnectionBanner(
    text: String,
    clickable: Boolean,
    onClick: () -> Unit
) {
    Surface(color = MaterialTheme.colorScheme.secondaryContainer) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .then(if (clickable) Modifier.clickable { onClick() } else Modifier)
                .padding(horizontal = 16.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center
        ) {
            if (clickable) {
                Icon(
                    imageVector = Icons.Filled.CloudOff,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSecondaryContainer,
                    modifier = Modifier.size(14.dp)
                )
            } else {
                CircularProgressIndicator(
                    modifier = Modifier.size(12.dp),
                    strokeWidth = 1.5.dp,
                    color = MaterialTheme.colorScheme.onSecondaryContainer
                )
            }
            Spacer(Modifier.width(8.dp))
            Text(
                text = text,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSecondaryContainer
            )
        }
    }
}

private fun navigateTab(navController: NavHostController, route: String) {
    navController.navigate(route) {
        popUpTo(navController.graph.findStartDestination().id) {
            saveState = true
        }
        launchSingleTop = true
        restoreState = true
    }
}
