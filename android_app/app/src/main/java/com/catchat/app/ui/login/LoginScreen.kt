@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package com.catchat.app.ui.login

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Language
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.zIndex
import coil.compose.AsyncImage
import coil.request.ImageRequest
import com.catchat.app.AppContainer
import com.catchat.app.R
import com.catchat.app.ui.common.AppLanguage
import com.catchat.app.ui.common.localizedApiErrorMessage
import java.io.File
import kotlinx.coroutines.launch

@Composable
fun LoginScreen(
    container: AppContainer,
    onLoggedIn: () -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var serverUrl by remember { mutableStateOf(container.prefs.serverUrl) }
    var username by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var passwordVisible by remember { mutableStateOf(false) }
    var testing by remember { mutableStateOf(false) }
    var loggingIn by remember { mutableStateOf(false) }
    var healthMessage by remember { mutableStateOf<String?>(null) }
    var healthOk by remember { mutableStateOf<Boolean?>(null) }
    var loginError by remember { mutableStateOf<String?>(null) }
    var showLanguageDialog by remember { mutableStateOf(false) }

    fun testConnection() {
        if (testing || loggingIn) return
        val raw = serverUrl.trim()
        if (raw.isEmpty()) {
            healthOk = false
            healthMessage = context.getString(R.string.login_enter_server)
            return
        }
        testing = true
        healthOk = null
        healthMessage = context.getString(R.string.login_testing_connection)
        loginError = null
        scope.launch {
            try {
                val health = container.authRepository.healthCheck(raw)
                if (health.ok) {
                    healthOk = true
                    val service = health.service.ifBlank { "catchat" }
                    val version = health.version.ifBlank {
                        context.getString(R.string.login_unknown_version)
                    }
                    healthMessage = context.getString(
                        R.string.login_connected,
                        service,
                        version
                    )
                } else {
                    healthOk = false
                    healthMessage = context.getString(
                        R.string.login_response_error
                    )
                }
            } catch (error: Exception) {
                healthOk = false
                healthMessage = context.getString(
                    R.string.login_connection_failed,
                    localizedApiErrorMessage(context, error)
                )
            } finally {
                testing = false
            }
        }
    }

    fun submitLogin() {
        if (loggingIn || testing) return
        if (serverUrl.trim().isEmpty()) {
            loginError = context.getString(R.string.login_enter_server)
            return
        }
        val name = username.trim()
        val pwd = password
        if (name.isEmpty()) {
            loginError = context.getString(R.string.login_enter_username)
            return
        }
        if (pwd.isEmpty()) {
            loginError = context.getString(R.string.login_enter_password)
            return
        }
        loggingIn = true
        loginError = null
        scope.launch {
            try {
                container.authRepository.login(serverUrl.trim(), name, pwd)
                onLoggedIn()
            } catch (error: Exception) {
                loginError = localizedApiErrorMessage(context, error)
            } finally {
                loggingIn = false
            }
        }
    }

    val cachedAvatarPath = container.prefs.lastLoginAvatarPath
        ?.takeIf { it.isNotBlank() && File(it).isFile }
    val avatarFile = cachedAvatarPath?.let(::File)

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .statusBarsPadding()
                .navigationBarsPadding()
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp, vertical = 28.dp),
            horizontalAlignment = Alignment.CenterHorizontally
        ) {
            Spacer(Modifier.height(36.dp))
            Box(
                modifier = Modifier
                    .size(88.dp)
                    .clip(CircleShape),
                contentAlignment = Alignment.Center
            ) {
                if (cachedAvatarPath != null && avatarFile != null) {
                    AsyncImage(
                        model = ImageRequest.Builder(context)
                            .data(avatarFile)
                            .crossfade(true)
                            .memoryCacheKey(
                                "$cachedAvatarPath:${avatarFile.lastModified()}:${avatarFile.length()}"
                            )
                            .diskCachePolicy(coil.request.CachePolicy.DISABLED)
                            .error(R.drawable.default_admin_avatar)
                            .build(),
                        imageLoader = container.imageLoader,
                        contentDescription = stringResource(
                            R.string.login_avatar_desc
                        ),
                        contentScale = ContentScale.Crop,
                        modifier = Modifier
                            .size(88.dp)
                            .clip(CircleShape)
                    )
                } else {
                    Image(
                        painter = painterResource(
                            R.drawable.default_admin_avatar
                        ),
                        contentDescription = stringResource(
                            R.string.login_avatar_desc
                        ),
                        contentScale = ContentScale.Crop,
                        modifier = Modifier
                            .size(88.dp)
                            .clip(CircleShape)
                    )
                }
            }
            Spacer(Modifier.height(10.dp))
            Text(
                text = stringResource(R.string.login_with_catchat),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
            Spacer(Modifier.height(26.dp))

            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(20.dp),
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.surface
                ),
                elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
            ) {
                Column(
                    modifier = Modifier.padding(18.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp)
                ) {
                    Text(
                        text = stringResource(R.string.login_server_address),
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    OutlinedTextField(
                        value = serverUrl,
                        onValueChange = {
                            serverUrl = it
                            healthMessage = null
                            healthOk = null
                            loginError = null
                        },
                        modifier = Modifier.fillMaxWidth(),
                        placeholder = {
                            Text(
                                stringResource(
                                    R.string.login_server_placeholder
                                )
                            )
                        },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(
                            keyboardType = KeyboardType.Uri
                        ),
                        shape = RoundedCornerShape(12.dp)
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Button(
                            onClick = { testConnection() },
                            enabled = !testing && !loggingIn
                        ) {
                            if (testing) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(16.dp),
                                    strokeWidth = 2.dp,
                                    color = MaterialTheme.colorScheme.onPrimary
                                )
                                Spacer(Modifier.width(8.dp))
                            }
                            Text(
                                if (testing) {
                                    stringResource(R.string.login_testing)
                                } else {
                                    stringResource(
                                        R.string.login_test_connection
                                    )
                                }
                            )
                        }
                        if (healthMessage != null) {
                            Spacer(Modifier.width(12.dp))
                            Text(
                                text = healthMessage.orEmpty(),
                                style = MaterialTheme.typography.bodySmall,
                                color = when (healthOk) {
                                    true -> MaterialTheme.colorScheme.primary
                                    false -> MaterialTheme.colorScheme.error
                                    null -> MaterialTheme.colorScheme.onSurfaceVariant
                                },
                                modifier = Modifier.weight(1f)
                            )
                        }
                    }

                    HorizontalDivider(
                        color = MaterialTheme.colorScheme.outlineVariant
                    )

                    Text(
                        text = stringResource(R.string.login_account),
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    OutlinedTextField(
                        value = username,
                        onValueChange = {
                            username = it
                            loginError = null
                        },
                        modifier = Modifier.fillMaxWidth(),
                        label = {
                            Text(stringResource(R.string.login_username))
                        },
                        leadingIcon = {
                            Icon(Icons.Filled.Person, contentDescription = null)
                        },
                        singleLine = true,
                        shape = RoundedCornerShape(12.dp)
                    )
                    OutlinedTextField(
                        value = password,
                        onValueChange = {
                            password = it
                            loginError = null
                        },
                        modifier = Modifier.fillMaxWidth(),
                        label = {
                            Text(stringResource(R.string.login_password))
                        },
                        leadingIcon = {
                            Icon(Icons.Filled.Lock, contentDescription = null)
                        },
                        trailingIcon = {
                            IconButton(
                                onClick = { passwordVisible = !passwordVisible }
                            ) {
                                Icon(
                                    imageVector = if (passwordVisible) {
                                        Icons.Filled.VisibilityOff
                                    } else {
                                        Icons.Filled.Visibility
                                    },
                                    contentDescription = stringResource(
                                        if (passwordVisible) {
                                            R.string.login_hide_password
                                        } else {
                                            R.string.login_show_password
                                        }
                                    )
                                )
                            }
                        },
                        singleLine = true,
                        visualTransformation = if (passwordVisible) {
                            VisualTransformation.None
                        } else {
                            PasswordVisualTransformation()
                        },
                        keyboardOptions = KeyboardOptions(
                            keyboardType = KeyboardType.Password
                        ),
                        shape = RoundedCornerShape(12.dp)
                    )
                    if (loginError != null) {
                        Text(
                            text = loginError.orEmpty(),
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall
                        )
                    }
                    Button(
                        onClick = { submitLogin() },
                        enabled = !loggingIn && !testing,
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(48.dp),
                        shape = RoundedCornerShape(12.dp)
                    ) {
                        if (loggingIn) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(18.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.onPrimary
                            )
                            Spacer(Modifier.width(8.dp))
                            Text(stringResource(R.string.login_signing_in))
                        } else {
                            Text(
                                text = stringResource(R.string.login_button),
                                style = MaterialTheme.typography.titleMedium
                            )
                        }
                    }
                }
            }
            Spacer(Modifier.height(18.dp))
            Text(
                text = stringResource(R.string.login_support_hint),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center
            )
        }
        IconButton(
            onClick = { showLanguageDialog = true },
            modifier = Modifier
                .align(Alignment.TopEnd)
                .statusBarsPadding()
                .padding(top = 8.dp, end = 8.dp)
                .zIndex(1f)
        ) {
            Icon(
                imageVector = Icons.Filled.Language,
                contentDescription = stringResource(
                    R.string.language_dialog_title
                )
            )
        }
    }
    if (showLanguageDialog) {
        LanguageSelectionDialog(
            currentTag = container.prefs.appLanguage,
            onSelect = { language ->
                container.prefs.appLanguage = language.tag
                showLanguageDialog = false
            },
            onDismiss = { showLanguageDialog = false }
        )
    }
}

@Composable
fun LanguageSelectionDialog(
    currentTag: String,
    onSelect: (AppLanguage) -> Unit,
    onDismiss: () -> Unit
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Text(stringResource(R.string.language_dialog_title))
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                AppLanguage.values().forEach { language ->
                    TextButton(
                        onClick = { onSelect(language) },
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(
                            text = language.nativeLabel,
                            color = if (language.tag == currentTag) {
                                MaterialTheme.colorScheme.primary
                            } else {
                                MaterialTheme.colorScheme.onSurface
                            }
                        )
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text(stringResource(R.string.common_cancel))
            }
        }
    )
}
