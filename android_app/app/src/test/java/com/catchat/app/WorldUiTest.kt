package com.catchat.app

import com.catchat.app.data.remote.ApiClient
import com.catchat.app.data.remote.AppJson
import com.catchat.app.data.remote.RealtimeClient
import com.catchat.app.data.remote.RuntimeConfigView
import com.catchat.app.data.remote.RuntimeGlobalConfigDto
import com.catchat.app.data.remote.UpdateGlobalRuntimeRequest
import com.catchat.app.data.remote.UpdateUserWorldRequest
import com.catchat.app.data.remote.WorldNearbyActor
import com.catchat.app.data.remote.WorldNearbyScene
import com.catchat.app.data.remote.WorldObservableEvent
import com.catchat.app.data.remote.WorldSceneMember
import com.catchat.app.data.remote.WorldSceneView
import com.catchat.app.data.remote.WorldSelfState
import com.catchat.app.data.remote.WorldUserView
import com.catchat.app.data.remote.WsEvent
import com.catchat.app.data.repo.WorldRepository
import com.catchat.app.ui.common.filterActiveObservableEvents
import com.catchat.app.ui.common.formatObservableEventSummary
import com.catchat.app.ui.common.shouldShowWorldBanner
import com.catchat.app.ui.common.shouldShowWorldLeaveAction
import com.catchat.app.ui.common.worldCompanionNames
import com.catchat.app.ui.common.worldEffectiveLocation
import com.catchat.app.ui.common.worldHasPerceivedState
import com.catchat.app.ui.common.worldIndependentNearbyActors
import com.catchat.app.ui.common.worldNearbyNames
import com.catchat.app.ui.common.worldObservableEventsForPlace
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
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

class WorldUiTest {
    private lateinit var server: MockWebServer
    private lateinit var client: ApiClient

    private val fullViewJson = """
        {
          "enabled": true,
          "nowMs": 1780284600000,
          "self": {
            "actorType": "user",
            "actorId": "u-1",
            "displayName": "王同学",
            "location": "301实验室",
            "activity": "做实验",
            "personalLocation": "301实验室",
            "personalActivity": "做实验",
            "tier": "activity",
            "confidence": "authoritative",
            "homeLocation": "",
            "homeActivity": "",
            "routineSlots": [],
            "needsHomeSetup": false,
            "placeId": "place:301实验室",
            "movementState": "present",
            "destinationLocation": null,
            "lastTransitionNote": "",
            "updatedAt": 1780284600000,
            "expiresAt": 1780291800000
          },
          "location": "",
          "placeId": "place:301实验室",
          "activity": "",
          "movementState": "present",
          "destinationPlaceId": null,
          "destinationLocation": null,
          "physicalScene": null,
          "virtualScene": null,
          "scene": null,
          "physicalCompanions": [],
          "virtualCompanions": [],
          "nearbyActors": [
            {
              "actorType": "bot",
              "actorId": "b-1",
              "displayName": "苏禾",
              "activity": "调试设备",
              "sceneId": "ws-1",
              "sceneActivity": "调试设备",
              "confidence": "authoritative"
            },
            {
              "actorType": "bot",
              "actorId": "b-2",
              "displayName": "程飒",
              "activity": "写论文",
              "sceneId": null,
              "sceneActivity": null,
              "confidence": "authoritative"
            }
          ],
          "nearbyScenes": [
            {
              "id": "ws-1",
              "activity": "调试设备",
              "members": [
                {"actorType": "bot", "actorId": "b-1", "displayName": "苏禾"},
                {"actorType": "bot", "actorId": "b-3", "displayName": "南枝"}
              ]
            }
          ],
          "recentPlaces": ["301实验室", "楼梯间", "城西火锅店"],
          "pendingProposals": []
        }
    """.trimIndent()

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        client = ApiClient(server.url("/").toString(), "token-world")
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

    @Test
    fun shouldShowWorldBannerHidesDisabledAndEmptyAndShowsMeaningfulStates() {
        assertFalse(shouldShowWorldBanner(null))
        assertFalse(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = false,
                    self = WorldSelfState(location = "301实验室")
                )
            )
        )
        // All-empty/unknown view is completely hidden.
        assertFalse(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    self = WorldSelfState(
                        location = "unknown",
                        activity = "unknown",
                        movementState = "unknown"
                    )
                )
            )
        )
        assertFalse(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    location = "",
                    activity = "",
                    movementState = "present",
                    nearbyActors = listOf(WorldNearbyActor()),
                    nearbyScenes = listOf(WorldNearbyScene())
                )
            )
        )
        // Present at an explicit location.
        assertTrue(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    self = WorldSelfState(
                        location = "301实验室",
                        activity = "做实验",
                        movementState = "present"
                    )
                )
            )
        )
        // Top-level location fallback (server field compatibility).
        assertTrue(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    location = "楼梯间",
                    movementState = "present"
                )
            )
        )
        // Nearby people / scenes / companions are enough even without location.
        assertTrue(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    self = WorldSelfState(location = "unknown"),
                    nearbyActors = listOf(
                        WorldNearbyActor(displayName = "程飒", activity = "写论文")
                    )
                )
            )
        )
        assertTrue(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    self = WorldSelfState(location = "unknown"),
                    nearbyScenes = listOf(
                        WorldNearbyScene(
                            id = "ws-1",
                            activity = "抱在一起",
                            members = listOf(
                                WorldSceneMember(displayName = "南枝"),
                                WorldSceneMember(displayName = "程飒")
                            )
                        )
                    )
                )
            )
        )
        val withCompanion = WorldUserView(
            enabled = true,
            self = WorldSelfState(location = "unknown"),
            physicalCompanions = listOf(
                WorldSceneMember(actorType = "bot", actorId = "b-1", displayName = "苏禾")
            )
        )
        assertTrue(shouldShowWorldBanner(withCompanion))
        assertEquals(listOf("苏禾"), worldCompanionNames(withCompanion))
        // En route with a destination is shown, without destination is empty.
        assertTrue(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    self = WorldSelfState(
                        location = "unknown",
                        movementState = "en_route",
                        destinationLocation = "301实验室"
                    )
                )
            )
        )
        assertFalse(
            shouldShowWorldBanner(
                WorldUserView(
                    enabled = true,
                    self = WorldSelfState(
                        location = "unknown",
                        movementState = "en_route",
                        destinationLocation = null
                    )
                )
            )
        )
    }

    @Test
    fun decodesWorldUserViewAndWsEventFromServerJson() {
        val view = AppJson.decodeFromString<WorldUserView>(fullViewJson)
        assertTrue(view.enabled)
        assertEquals(1780284600000L, view.nowMs)
        assertEquals("301实验室", view.self?.location)
        assertEquals("place:301实验室", view.self?.placeId)
        assertEquals("present", view.self?.movementState)
        assertEquals("place:301实验室", view.placeId)
        assertEquals("present", view.movementState)
        assertEquals(2, view.nearbyActors.size)
        assertEquals("苏禾", view.nearbyActors[0].displayName)
        assertEquals("写论文", view.nearbyActors[1].activity)
        assertNull(view.nearbyActors[1].sceneId)
        assertEquals(1, view.nearbyScenes.size)
        assertEquals("调试设备", view.nearbyScenes[0].activity)
        assertEquals(2, view.nearbyScenes[0].members.size)
        assertEquals("南枝", view.nearbyScenes[0].members[1].displayName)
        assertEquals(
            listOf("301实验室", "楼梯间", "城西火锅店"),
            view.recentPlaces
        )
        assertEquals("301实验室", worldEffectiveLocation(view))
        assertEquals(
            listOf("苏禾", "南枝", "程飒"),
            worldNearbyNames(view)
        )
        assertTrue(shouldShowWorldBanner(view))

        // Disabled response only carries {"enabled": false}.
        val disabled = AppJson.decodeFromString<WorldUserView>("""{"enabled":false}""")
        assertFalse(disabled.enabled)
        assertNull(disabled.self)
        assertEquals("unknown", disabled.movementState)
        assertTrue(disabled.nearbyActors.isEmpty())
        assertTrue(disabled.recentPlaces.isEmpty())
        assertFalse(shouldShowWorldBanner(disabled))

        // WS world.view.updated event carries the full nested view.
        val frame = """{"type":"world.view.updated","userIds":["u-1"],"view":$fullViewJson}"""
        val event = AppJson.decodeFromString<WsEvent>(frame)
        assertEquals("world.view.updated", event.type)
        assertNotNull(event.view)
        assertEquals("301实验室", event.view?.self?.location)
        assertEquals(2, event.view?.nearbyActors?.size)
        assertEquals(
            listOf("301实验室", "楼梯间", "城西火锅店"),
            event.view?.recentPlaces
        )
        // Legacy event without view still decodes safely.
        val noView = AppJson.decodeFromString<WsEvent>("""{"type":"world.view.updated"}""")
        assertNull(noView.view)
    }

    @Test
    fun updateUserWorldRequestEncodesActionAndOptionalFields() {
        val defaultRequest = UpdateUserWorldRequest()
        assertEquals("present", defaultRequest.action)
        assertNull(defaultRequest.location)
        val encodedDefault = AppJson.encodeToString(defaultRequest)
        val defaultJson = Json.parseToJsonElement(encodedDefault).jsonObject
        assertEquals("present", defaultJson["action"]?.jsonPrimitive?.content)
        assertFalse(defaultJson.containsKey("location"))
        val request = UpdateUserWorldRequest(
            action = "present",
            location = "301实验室",
            activity = "调试设备",
            destination = null,
            ttlMinutes = 120
        )
        val encoded = Json.parseToJsonElement(
            AppJson.encodeToString(request)
        ).jsonObject
        assertEquals("present", encoded["action"]?.jsonPrimitive?.content)
        assertEquals("301实验室", encoded["location"]?.jsonPrimitive?.content)
        assertEquals("调试设备", encoded["activity"]?.jsonPrimitive?.content)
        assertEquals("120", encoded["ttlMinutes"]?.jsonPrimitive?.content)
        assertFalse(encoded.containsKey("destination"))
    }

    @Test
    fun apiClientGetWorldMeDisabledAndEnabled() = runBlocking {
        enqueueJson("""{"enabled":false}""")
        val disabled = client.getWorldMe()
        assertFalse(disabled.enabled)
        assertTrue(disabled.nearbyActors.isEmpty())
        val disabledRequest = server.takeRequest()
        assertEquals("GET", disabledRequest.method)
        assertEquals("/api/world/me", disabledRequest.path)
        assertEquals("Bearer token-world", disabledRequest.getHeader("Authorization"))

        enqueueJson(fullViewJson)
        val enabled = client.getWorldMe()
        assertTrue(enabled.enabled)
        assertEquals("301实验室", enabled.self?.location)
        assertEquals("place:301实验室", enabled.placeId)
        assertEquals(2, enabled.nearbyActors.size)
        assertEquals(1, enabled.nearbyScenes.size)
        assertEquals(3, enabled.recentPlaces.size)
        val enabledRequest = server.takeRequest()
        assertEquals("GET", enabledRequest.method)
        assertEquals("/api/world/me", enabledRequest.path)
    }

    @Test
    fun apiClientUpdateWorldMeSendsBodyAndParsesUpdatedView() = runBlocking {
        val putResponseJson = "{\"ok\":true," + fullViewJson.removePrefix("{")
        enqueueJson(putResponseJson)
        val updated = client.updateWorldMe(
            UpdateUserWorldRequest(
                action = "present",
                location = "301实验室",
                activity = "调试设备",
                ttlMinutes = 120
            )
        )
        assertTrue(updated.enabled)
        assertEquals("301实验室", updated.self?.location)
        assertEquals(2, updated.nearbyActors.size)
        assertEquals(3, updated.recentPlaces.size)
        val request = server.takeRequest()
        assertEquals("PUT", request.method)
        assertEquals("/api/world/me", request.path)
        assertEquals("Bearer token-world", request.getHeader("Authorization"))
        val body = Json.parseToJsonElement(request.body.readUtf8()).jsonObject
        assertEquals("present", body["action"]?.jsonPrimitive?.content)
        assertEquals("301实验室", body["location"]?.jsonPrimitive?.content)
        assertEquals("调试设备", body["activity"]?.jsonPrimitive?.content)
        assertEquals("120", body["ttlMinutes"]?.jsonPrimitive?.content)
    }

    @Test
    fun worldRepositoryRefreshesSilentlyUpdatesFromEventsAndClearsOnReset() = runBlocking {
        val realtime = RealtimeClient(server.url("/").toString(), "token-world")
        val repository = WorldRepository(
            apiClient = client,
            realtimeClient = realtime,
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        )
        // Disabled/404 refresh is silent and maps to enabled=false.
        enqueueJson(
            """{"error":{"code":"NOT_FOUND","message":"not found","details":null}}""",
            404
        )
        val refreshed = repository.refreshWorldView()
        assertNotNull(refreshed)
        assertFalse(refreshed!!.enabled)
        assertFalse(repository.worldView.value?.enabled ?: true)
        val request = server.takeRequest()
        assertEquals("/api/world/me", request.path)

        // WS event with a direct view updates state without network call.
        val view = AppJson.decodeFromString<WorldUserView>(fullViewJson)
        repository.handleRealtimeEvent(
            WsEvent(type = "world.view.updated", view = view)
        )
        assertTrue(repository.worldView.value?.enabled == true)
        assertEquals(
            "301实验室",
            repository.worldView.value?.self?.location
        )
        assertEquals(1, server.requestCount)

        // updateMyWorldPresence PUT updates state too.
        val putResponseJson = "{\"ok\":true," + fullViewJson.removePrefix("{")
        enqueueJson(putResponseJson)
        val updated = repository.updateMyWorldPresence(
            action = "present",
            location = "301实验室",
            activity = "做实验"
        )
        assertTrue(updated.enabled)
        assertEquals("301实验室", repository.worldView.value?.self?.location)
        server.takeRequest()

        // WS event without view triggers best-effort refresh.
        enqueueJson(fullViewJson)
        repository.handleRealtimeEvent(WsEvent(type = "world.view.updated"))
        assertTrue(repository.worldView.value?.enabled == true)
        server.takeRequest()

        // Local on/off switching updates the StateFlow immediately.
        repository.applyWorldEnabled(false)
        assertEquals(false, repository.worldView.value?.enabled)
        assertEquals(
            "301实验室",
            repository.worldView.value?.self?.location
        )
        repository.setWorldEnabled(true)
        assertEquals(true, repository.worldView.value?.enabled)

        repository.resetInMemoryState()
        assertNull(repository.worldView.value)
    }

    @Test
    fun decodesRuntimeGlobalConfigWorldSwitchesAndAdminFlag() {
        val runtimeJson = """
            {
              "timezone": "Asia/Shanghai",
              "global": {
                "timezone": "Asia/Shanghai",
                "worldStateEnabled": true,
                "worldFallbackEnabled": false,
                "worldEventExtractEnabled": true
              },
              "providers": {},
              "defaultLlm": {},
              "bots": []
            }
        """.trimIndent()
        val config = AppJson.decodeFromString<RuntimeConfigView>(runtimeJson)
        assertEquals("Asia/Shanghai", config.global.timezone)
        assertEquals(true, config.global.worldStateEnabled)
        assertEquals(false, config.global.worldFallbackEnabled)
        assertEquals(true, config.global.worldEventExtractEnabled)

        // Legacy payload without global still decodes with safe defaults.
        val legacy = AppJson.decodeFromString<RuntimeConfigView>(
            """{"timezone":"UTC","providers":{},"defaultLlm":{},"bots":[]}"""
        )
        assertNull(legacy.global.worldStateEnabled)
        assertNull(legacy.global.worldFallbackEnabled)
        assertNull(legacy.global.worldEventExtractEnabled)

        // UpdateGlobalRuntimeRequest supports the hot switch fields too.
        val payload = UpdateGlobalRuntimeRequest(
            worldStateEnabled = false,
            worldFallbackEnabled = true,
            worldEventExtractEnabled = false
        )
        val encoded = Json.parseToJsonElement(
            AppJson.encodeToString(payload)
        ).jsonObject
        assertEquals("false", encoded["worldStateEnabled"]?.jsonPrimitive?.content)
        assertEquals("true", encoded["worldFallbackEnabled"]?.jsonPrimitive?.content)
        assertEquals("false", encoded["worldEventExtractEnabled"]?.jsonPrimitive?.content)
        assertEquals(RuntimeGlobalConfigDto(worldStateEnabled = false).worldStateEnabled, false)

        val admin = com.catchat.app.data.remote.UserProfile(role = "admin")
        assertTrue(admin.isAdmin)
        assertFalse(com.catchat.app.data.remote.UserProfile(role = "user").isAdmin)
    }

    @Test
    fun apiClientUpdatesRuntimeWorldStateSwitch() = runBlocking {
        val responseJson = """
            {
              "timezone": "Asia/Shanghai",
              "global": {"worldStateEnabled": false},
              "providers": {},
              "defaultLlm": {},
              "bots": []
            }
        """.trimIndent()
        enqueueJson(responseJson)
        val updated = client.updateRuntimeWorldStateEnabled(false)
        assertEquals(false, updated.global.worldStateEnabled)
        val request = server.takeRequest()
        assertEquals("PUT", request.method)
        assertEquals("/api/admin/runtime/global", request.path)
        assertEquals("Bearer token-world", request.getHeader("Authorization"))
        val body = Json.parseToJsonElement(
            request.body.readUtf8()
        ).jsonObject
        assertEquals(setOf("worldStateEnabled"), body.keys)
        assertEquals("false", body["worldStateEnabled"]?.jsonPrimitive?.content)

        enqueueJson(
            responseJson.replace(
                "\"worldStateEnabled\": false",
                "\"worldStateEnabled\": true"
            )
        )
        val enabled = client.updateRuntimeGlobal(worldStateEnabled = true)
        assertEquals(true, enabled.global.worldStateEnabled)
        val request2 = server.takeRequest()
        assertEquals("PUT", request2.method)
        assertEquals("/api/admin/runtime/global", request2.path)
        val body2 = Json.parseToJsonElement(
            request2.body.readUtf8()
        ).jsonObject
        assertEquals(setOf("worldStateEnabled"), body2.keys)
        assertEquals("true", body2["worldStateEnabled"]?.jsonPrimitive?.content)
    }

    @Test
    fun readOnlyStatusHelpersGateContentAndLeaveAction() {
        val empty = WorldUserView(enabled = true)
        assertFalse(worldHasPerceivedState(null))
        assertFalse(worldHasPerceivedState(WorldUserView(enabled = false)))
        assertFalse(worldHasPerceivedState(empty))
        assertFalse(shouldShowWorldLeaveAction(null))
        assertFalse(
            shouldShowWorldLeaveAction(
                WorldUserView(
                    enabled = false,
                    self = WorldSelfState(location = "301实验室")
                )
            )
        )
        assertFalse(shouldShowWorldLeaveAction(empty))

        val present = WorldUserView(
            enabled = true,
            self = WorldSelfState(
                location = "301实验室",
                activity = "调试设备",
                movementState = "present"
            ),
            physicalCompanions = listOf(
                WorldSceneMember(displayName = "苏禾")
            ),
            nearbyScenes = listOf(
                WorldNearbyScene(
                    id = "ws-1",
                    activity = "调试设备",
                    members = listOf(
                        WorldSceneMember(actorId = "b-1", displayName = "苏禾"),
                        WorldSceneMember(actorId = "b-2", displayName = "南枝")
                    )
                )
            ),
            nearbyActors = listOf(
                WorldNearbyActor(actorId = "b-2", displayName = "南枝"),
                WorldNearbyActor(actorId = "b-3", displayName = "程飒", activity = "写论文")
            )
        )
        assertTrue(worldHasPerceivedState(present))
        assertTrue(shouldShowWorldLeaveAction(present))
        assertEquals(
            listOf("程飒"),
            worldIndependentNearbyActors(present).map { it.displayName }
        )

        val enRoute = WorldUserView(
            enabled = true,
            self = WorldSelfState(
                location = "unknown",
                movementState = "en_route",
                destinationLocation = "301实验室"
            )
        )
        assertTrue(worldHasPerceivedState(enRoute))
        assertTrue(shouldShowWorldLeaveAction(enRoute))

        val placeOnly = WorldUserView(enabled = true, placeId = "place:301实验室")
        assertTrue(shouldShowWorldLeaveAction(placeOnly))

        // Chat list must no longer render the legacy top banner or dialog,
        // and the status sheet must contain no handwritten place form.
        val chatsFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/chats/ChatsScreen.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/chats/ChatsScreen.kt")
        ).first { it.isFile }
        val chatsSource = chatsFile.readText()
        assertFalse(chatsSource.contains("WorldStatusBanner"))
        assertFalse(chatsSource.contains("WorldStatusDialog"))
        assertFalse(chatsSource.contains("WorldStatusSheet"))
        assertFalse(chatsSource.contains("showWorldDialog"))

        val componentsFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/common/WorldStatusComponents.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/common/WorldStatusComponents.kt")
        ).first { it.isFile }
        val componentsSource = componentsFile.readText()
        assertFalse(componentsSource.contains("OutlinedTextField"))
        assertFalse(componentsSource.contains("FilterChip"))
        assertFalse(componentsSource.contains("recentPlaces"))
    }

    @Test
    fun decodesWorldObservableEventsWithTargetsAndSafeDefaults() {
        val json = """
            {
              "enabled": true,
              "placeId": "place:stairs",
              "observableEvents": [
                {
                  "id": "we_001",
                  "placeId": "place:stairs",
                  "actorType": "bot",
                  "actorId": "b-a",
                  "actorName": "苏禾",
                  "targets": [
                    {
                      "actorType": "bot",
                      "actorId": "b-b",
                      "displayName": "南枝"
                    }
                  ],
                  "description": "走过去一把抱住了南枝",
                  "kind": "ongoing",
                  "createdAt": 1780000000000,
                  "expiresAt": 1780000150000
                }
              ]
            }
        """.trimIndent()
        val view = AppJson.decodeFromString<WorldUserView>(json)
        assertEquals(1, view.observableEvents.size)
        val event = view.observableEvents.single()
        assertEquals("we_001", event.id)
        assertEquals("place:stairs", event.placeId)
        assertEquals("bot", event.actorType)
        assertEquals("b-a", event.actorId)
        assertEquals("苏禾", event.actorName)
        assertEquals("走过去一把抱住了南枝", event.description)
        assertEquals("ongoing", event.kind)
        assertEquals(1780000000000L, event.createdAt)
        assertEquals(1780000150000L, event.expiresAt)
        assertEquals("南枝", event.targets.single().displayName)
        assertEquals("b-b", event.targets.single().actorId)

        val legacy = AppJson.decodeFromString<WorldUserView>(
            """{"enabled":true,"self":{"location":"楼梯间"}}"""
        )
        assertTrue(legacy.observableEvents.isEmpty())
        val minimalEvent = AppJson.decodeFromString<WorldObservableEvent>(
            """{"id":"we_min","description":"挥了挥手"}"""
        )
        assertEquals("", minimalEvent.placeId)
        assertEquals("bot", minimalEvent.actorType)
        assertEquals("", minimalEvent.actorId)
        assertEquals("", minimalEvent.actorName)
        assertTrue(minimalEvent.targets.isEmpty())
        assertEquals("ongoing", minimalEvent.kind)
        assertEquals(0L, minimalEvent.createdAt)
        assertEquals(0L, minimalEvent.expiresAt)
        val fullyDefault = WorldObservableEvent()
        assertEquals("", fullyDefault.id)
        assertEquals("bot", fullyDefault.actorType)
        assertEquals("ongoing", fullyDefault.kind)
    }

    @Test
    fun observableEventsFilterByPlaceDescriptionAndEnabledAndDrivePerceivedState() {
        val stairsHug = WorldObservableEvent(
            id = "we_stairs",
            placeId = "place:stairs",
            actorName = "苏禾",
            description = "走过去一把抱住了南枝"
        )
        val labAction = WorldObservableEvent(
            id = "we_lab",
            placeId = "place:lab",
            actorName = "程飒",
            description = "递过来一把扳手"
        )
        val blankDescription = WorldObservableEvent(
            id = "we_blank",
            placeId = "place:stairs",
            description = "   "
        )
        val stairsWave = WorldObservableEvent(
            id = "we_wave",
            placeId = "place:stairs",
            actorName = "陆遥",
            description = "挥了挥手",
            kind = "instant"
        )
        val view = WorldUserView(
            enabled = true,
            placeId = "place:stairs",
            observableEvents = listOf(
                stairsHug,
                labAction,
                blankDescription,
                stairsWave
            )
        )
        assertTrue(worldObservableEventsForPlace(null).isEmpty())
        assertTrue(
            worldObservableEventsForPlace(
                view.copy(enabled = false)
            ).isEmpty()
        )
        assertEquals(
            listOf("we_stairs", "we_lab", "we_wave"),
            worldObservableEventsForPlace(view).map { it.id }
        )
        assertEquals(
            listOf("we_stairs", "we_wave"),
            worldObservableEventsForPlace(view, "place:stairs")
                .map { it.id }
        )
        assertEquals(
            listOf("we_lab"),
            worldObservableEventsForPlace(view, "place:lab")
                .map { it.id }
        )
        assertTrue(
            worldObservableEventsForPlace(view, "place:other").isEmpty()
        )

        val onlyEvent = WorldUserView(
            enabled = true,
            observableEvents = listOf(stairsHug)
        )
        assertTrue(worldHasPerceivedState(onlyEvent))
        assertFalse(
            worldHasPerceivedState(onlyEvent.copy(enabled = false))
        )
        val onlyBlank = WorldUserView(
            enabled = true,
            observableEvents = listOf(blankDescription)
        )
        assertFalse(worldHasPerceivedState(onlyBlank))

        val componentsFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/common/WorldStatusComponents.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/common/WorldStatusComponents.kt")
        ).first { it.isFile }
        val componentsSource = componentsFile.readText()
        assertTrue(componentsSource.contains("world_observable_title"))
        assertTrue(componentsSource.contains("worldObservableEventsForPlace"))

        val roomFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt")
        ).first { it.isFile }
        val roomSource = roomFile.readText()
        assertTrue(roomSource.contains("worldObservableEventsForPlace"))
        assertTrue(roomSource.contains("isWorldChat && observableEvents.isNotEmpty()"))
        assertTrue(roomSource.contains("world_chat_observable_prefix"))
    }

    @Test
    fun filterActiveObservableEventsBoundaryAndSheetSourceContracts() {
        val expiresSoon = WorldObservableEvent(
            id = "we_expiring",
            description = "快到期",
            expiresAt = 1_001L
        )
        val atBoundary = WorldObservableEvent(
            id = "we_boundary",
            description = "恰好到期",
            expiresAt = 1_000L
        )
        val expired = WorldObservableEvent(
            id = "we_expired",
            description = "已过期",
            expiresAt = 999L
        )
        val noExpiry = WorldObservableEvent(
            id = "we_no_expiry",
            description = "无到期时间",
            expiresAt = 0L
        )
        val events = listOf(
            expiresSoon,
            atBoundary,
            expired,
            noExpiry
        )
        assertEquals(
            listOf("we_expiring", "we_no_expiry"),
            filterActiveObservableEvents(events, 1_000L).map { it.id }
        )
        assertEquals(
            listOf("we_expiring", "we_no_expiry"),
            filterActiveObservableEvents(events, 1_000L).map { it.id }
        )
        assertEquals(
            listOf("we_expiring", "we_boundary", "we_no_expiry"),
            filterActiveObservableEvents(events, 999L).map { it.id }
        )
        assertEquals(
            listOf("we_no_expiry"),
            filterActiveObservableEvents(events, 1_001L).map { it.id }
        )
        assertEquals(
            listOf("we_expiring", "we_boundary", "we_expired", "we_no_expiry"),
            filterActiveObservableEvents(events, 0L).map { it.id }
        )

        val componentsFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/common/WorldStatusComponents.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/common/WorldStatusComponents.kt")
        ).first { it.isFile }
        val componentsSource = componentsFile.readText()
        assertTrue(
            componentsSource.contains(
                "fun filterActiveObservableEvents("
            )
        )
        assertTrue(
            componentsSource.contains(
                "filterActiveObservableEvents(rawObservableEvents, serverNow)"
            )
        )
        assertTrue(componentsSource.contains("LaunchedEffect(Unit)"))
        assertTrue(
            componentsSource.contains(
                "container.worldRepository.refreshWorldView()"
            )
        )
        val submitBlock = componentsSource.substringAfter(
            "fun submitLeave()"
        ).substringBefore("AlertDialog(")
        assertTrue(
            submitBlock.contains(
                "container.chatRepository.refreshConversations()"
            )
        )
    }

    @Test
    fun qaRound2DrawerAndChatRoomSourceContracts() {
        val roomFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt")
        ).first { it.isFile }
        val roomSource = roomFile.readText()
        assertTrue(roomSource.contains("remember(worldView)"))
        assertFalse(roomSource.contains("remember(worldViewBaseNowMs)"))
        assertTrue(
            roomSource.contains(
                "filterActiveObservableEvents(rawObservableEvents, serverNow)"
            )
        )
        val archiveBlock = roomSource.substringAfter(
            "archivedConversations.collect"
        ).substringBefore("DisposableEffect(conversationId)")
        val closeIndex = archiveBlock.indexOf(
            "showWorldMembersDialog = false"
        )
        val backIndex = archiveBlock.indexOf("latestOnBack()")
        assertTrue(closeIndex >= 0)
        assertTrue(backIndex > closeIndex)

        val drawerFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/profile/UserSettingsDrawer.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/profile/UserSettingsDrawer.kt")
        ).first { it.isFile }
        val drawerSource = drawerFile.readText()
        val toggleBlock = drawerSource.substringAfter(
            "fun toggleWorldState("
        ).substringBefore("LaunchedEffect(worldView?.enabled)")
        assertTrue(
            toggleBlock.contains(
                "container.worldRepository.refreshWorldView()"
            )
        )
        assertTrue(
            toggleBlock.contains(
                "container.chatRepository.refreshConversations()"
            )
        )
    }

    @Test
    fun observableEventSummaryIncludesActorNameAndUsesDedicatedDialog() {
        val normalEvent = WorldObservableEvent(
            id = "we_1",
            actorId = "b-1",
            actorName = "苏禾",
            description = "正在煮咖啡"
        )
        assertEquals("苏禾：正在煮咖啡", formatObservableEventSummary(normalEvent))

        val alreadyPrefixed = WorldObservableEvent(
            id = "we_2",
            actorId = "b-1",
            actorName = "苏禾",
            description = "苏禾在厨房倒水"
        )
        assertEquals(
            "苏禾在厨房倒水",
            formatObservableEventSummary(alreadyPrefixed)
        )

        val fallbackNameEvent = WorldObservableEvent(
            id = "we_3",
            actorId = "b-2",
            actorName = "",
            description = "靠在门边看书"
        )
        assertEquals(
            "南枝：靠在门边看书",
            formatObservableEventSummary(fallbackNameEvent, fallbackActorName = "南枝")
        )
        assertEquals(
            "靠在门边看书",
            formatObservableEventSummary(fallbackNameEvent)
        )

        val roomFile = sequenceOf(
            java.io.File("src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt"),
            java.io.File("app/src/main/java/com/catchat/app/ui/room/ChatRoomScreen.kt")
        ).first { it.isFile }
        val roomSource = roomFile.readText()
        // Clicking the world chat title still opens the members dialog.
        assertTrue(roomSource.contains("Modifier.clickable { showWorldMembersDialog = true }"))
        // Clicking the live onsite strip opens the dedicated observable events dialog.
        assertTrue(roomSource.contains("showWorldObservableDialog"))
        assertTrue(roomSource.contains("onClick = { showWorldObservableDialog = true }"))
        assertTrue(roomSource.contains("formatObservableEventSummary("))
        assertTrue(roomSource.contains("world_observable_empty"))
    }

    @Test
    fun worldObservableEventsForPlaceSortsNewestFirstAndDedupsPerActor() {
        val olderA = WorldObservableEvent(
            id = "we_a_old",
            placeId = "place:room",
            actorType = "bot",
            actorId = "b-a",
            actorName = "苏禾",
            description = "坐在椅子上",
            createdAt = 1_000L,
            expiresAt = 160_000L
        )
        val midB = WorldObservableEvent(
            id = "we_b",
            placeId = "place:room",
            actorType = "bot",
            actorId = "b-b",
            actorName = "南枝",
            description = "抱着王同学",
            createdAt = 2_000L,
            expiresAt = 160_000L
        )
        val newestA = WorldObservableEvent(
            id = "we_a_new",
            placeId = "place:room",
            actorType = "bot",
            actorId = "b-a",
            actorName = "苏禾",
            description = "坐在椅子上看着手机，伤心的表情",
            createdAt = 3_000L,
            expiresAt = 170_000L
        )
        val view = WorldUserView(
            enabled = true,
            placeId = "place:room",
            observableEvents = listOf(olderA, midB, newestA)
        )
        val result = worldObservableEventsForPlace(view, "place:room")
        assertEquals(listOf("we_a_new", "we_b"), result.map { it.id })
        assertEquals("坐在椅子上看着手机，伤心的表情", result[0].description)
    }
}
