package com.catchat.app

import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.ApiException
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.ServerUrls
import com.catchat.app.data.remote.SessionStore
import com.catchat.app.data.remote.UserProfile
import com.catchat.app.data.repo.AuthRepository
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

private class FakeSessionStore(initialServerUrl: String) : SessionStore {
    override var serverUrl: String = initialServerUrl
    override var accessToken: String? = null
    override var currentUserJson: String? = null
    private var storedUser: UserProfile? = null

    override fun currentUser(): UserProfile? = storedUser

    override fun saveUser(user: UserProfile) {
        storedUser = user
        currentUserJson = user.id
    }

    override fun saveLogin(serverUrl: String, accessToken: String, user: UserProfile) {
        this.serverUrl = serverUrl
        this.accessToken = accessToken
        saveUser(user)
    }

    override fun clearToken() {
        accessToken = null
        currentUserJson = null
        storedUser = null
    }

    override fun isLoggedIn(): Boolean = !accessToken.isNullOrBlank()
}

class AuthRepositoryTest {
    private lateinit var server: MockWebServer
    private val oldServerUrl = "http://old-server.example:8787"

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun enqueueJson(json: String, code: Int = 200) {
        server.enqueue(
            MockResponse()
                .setResponseCode(code)
                .addHeader("Content-Type", "application/json; charset=utf-8")
                .setBody(json)
        )
    }

    private fun newRepository(prefs: SessionStore): AuthRepository =
        AuthRepository(
            prefs = prefs,
            apiClient = ApiClient(oldServerUrl, null),
            realtimeClient = RealtimeClient(oldServerUrl)
        )

    @Test
    fun failedLoginDoesNotOverwriteStoredServerUrl() = runBlocking {
        enqueueJson(
            """{"error":{"code":"UNAUTHORIZED","message":"用户名或密码错误","details":null}}""",
            401
        )
        val prefs = FakeSessionStore(oldServerUrl)
        val repository = newRepository(prefs)

        var caught: ApiException? = null
        try {
            repository.login(server.url("/").toString(), "alice", "wrong")
        } catch (error: ApiException) {
            caught = error
        }

        assertNotNull(caught)
        assertEquals(401, caught!!.statusCode)
        assertEquals("UNAUTHORIZED", caught!!.code)
        assertEquals("用户名或密码错误", caught!!.message)
        // Failed login must not touch persisted server URL / credentials.
        assertEquals(oldServerUrl, prefs.serverUrl)
        assertNull(prefs.accessToken)
        assertNull(prefs.currentUser())
        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/auth/login", request.path)
        assertNull(request.getHeader("Authorization"))
    }

    @Test
    fun successfulLoginUsesCandidateServerAndPersistsAfterSuccess() = runBlocking {
        enqueueJson(
            """{"accessToken":"jwt-new","user":{"id":"u-2","type":"user","username":"bob","displayName":"Bob","bio":"","role":"user","online":false,"avatarUrl":null}}"""
        )
        val prefs = FakeSessionStore(oldServerUrl)
        prefs.saveLogin(
            oldServerUrl,
            "old-token",
            UserProfile(id = "u-1", username = "alice", displayName = "Alice")
        )
        val repository = newRepository(prefs)
        val candidateUrl = server.url("/").toString()

        val user = repository.login(candidateUrl, "bob", "secret")

        assertEquals("u-2", user.id)
        assertEquals(ServerUrls.normalize(candidateUrl), prefs.serverUrl)
        assertEquals("jwt-new", prefs.accessToken)
        assertEquals("u-2", prefs.currentUser()?.id)
        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/auth/login", request.path)
        assertNull(request.getHeader("Authorization"))
    }

    @Test
    fun detectsAccountOrServerSwitchForLocalDataReset() {
        assertTrue(
            AuthRepository.shouldResetLocalAccountData(
                previousServerUrl = "http://a",
                previousUserId = "u-1",
                newServerUrl = "http://a",
                newUserId = "u-2"
            )
        )
        assertTrue(
            AuthRepository.shouldResetLocalAccountData(
                previousServerUrl = "http://a",
                previousUserId = "u-1",
                newServerUrl = "http://b",
                newUserId = "u-1"
            )
        )
        assertTrue(
            AuthRepository.shouldResetLocalAccountData(
                previousServerUrl = "http://a",
                previousUserId = null,
                newServerUrl = "http://a",
                newUserId = "u-1"
            )
        )
        assertFalse(
            AuthRepository.shouldResetLocalAccountData(
                previousServerUrl = "http://a",
                previousUserId = "u-1",
                newServerUrl = "http://a",
                newUserId = "u-1"
            )
        )
    }
}
