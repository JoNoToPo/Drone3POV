package ca.bcit.drone3pov.bridge

import android.content.Context
import android.util.Log
import ca.bcit.drone3pov.bridge.core.BridgeError
import ca.bcit.drone3pov.bridge.core.DroneControl
import ca.bcit.drone3pov.bridge.core.Limits
import ca.bcit.drone3pov.bridge.core.SimulatorPose
import ca.bcit.drone3pov.bridge.core.SimulatorStart
import ca.bcit.drone3pov.bridge.core.Telemetry
import ca.bcit.drone3pov.bridge.core.Velocity
import ca.bcit.drone3pov.bridge.core.VelocityGate
import ca.bcit.drone3pov.bridge.core.VideoFeedKind
import ca.bcit.drone3pov.bridge.core.VideoHub
import ca.bcit.drone3pov.bridge.core.VideoSource
import ca.bcit.drone3pov.bridge.core.VideoStreamControl
import dji.common.error.DJIError
import dji.common.error.DJISDKError
import dji.common.flightcontroller.FlightControllerState
import dji.common.flightcontroller.FlightMode
import dji.common.flightcontroller.simulator.InitializationData
import dji.common.flightcontroller.virtualstick.FlightControlData
import dji.common.flightcontroller.virtualstick.FlightCoordinateSystem
import dji.common.flightcontroller.virtualstick.RollPitchControlMode
import dji.common.flightcontroller.virtualstick.VerticalControlMode
import dji.common.flightcontroller.virtualstick.YawControlMode
import dji.common.model.LocationCoordinate2D
import dji.sdk.base.BaseComponent
import dji.sdk.base.BaseProduct
import dji.sdk.camera.VideoFeeder
import dji.sdk.flightcontroller.FlightController
import dji.sdk.products.Aircraft
import dji.sdk.sdkmanager.DJISDKInitEvent
import dji.sdk.sdkmanager.DJISDKManager
import java.io.InputStream
import java.net.URI
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

private const val TAG = "Drone3POV.DjiDrone"

/**
 * Flies the Mavic Mini through DJI Mobile SDK v4 virtual sticks.
 *
 * Threading: SDK callbacks arrive on SDK threads, HTTP requests on NanoHTTPD threads, and the
 * stick loop on its own executor. Shared state is @Volatile or lives in [VelocityGate].
 */
class DjiDrone(private val context: Context) : DroneControl, VideoSource, VideoStreamControl {

    private val gate = VelocityGate()
    private val loop: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor()

    @Volatile var sdkStatus = "not started"; private set
    @Volatile private var registered = false
    @Volatile private var aircraft: Aircraft? = null

    // Cached state, updated by SDK callbacks.
    @Volatile private var batteryPct: Int? = null
    @Volatile private var heightM: Float? = null
    @Volatile private var latitude: Double? = null
    @Volatile private var longitude: Double? = null
    @Volatile private var gpsSignalLevel: String? = null
    @Volatile private var gpsValid = false

    // Measured velocity in m/s (north, east, down). Indoors it comes from the downward vision
    // sensors, so the edge can estimate how far the drone has drifted without GPS.
    @Volatile private var velocityNorth: Float? = null
    @Volatile private var velocityEast: Float? = null
    @Volatile private var velocityDown: Float? = null
    @Volatile private var flying = false
    @Volatile private var motorsOn = false
    @Volatile private var flightMode: FlightMode? = null
    @Volatile private var lastStateAt = 0L

    @Volatile private var virtualStickOn = false
    @Volatile private var enableSticksWhenAirborne = false
    @Volatile private var landingRequested = false
    @Volatile private var lastSendError: String? = null

    // Raw H.264 from the drone's camera, fanned out to GET /v1/video viewers.
    private val primaryVideo = VideoHub()
    private val transcodedVideo = VideoHub()
    private val primaryListener = VideoFeeder.VideoDataListener { data, size -> primaryVideo.publish(data, size) }
    private val transcodedListener = VideoFeeder.VideoDataListener { data, size -> transcodedVideo.publish(data, size) }
    @Volatile private var transcodedAttached = false

    /** Latest state from DJI's simulator; null when it isn't running. */
    @Volatile private var simPose: SimulatorPose? = null

    /** Short log for the on-screen status. */
    val events = EventLog(40)

    // ---------------------------------------------------------------- SDK setup

    fun start() {
        sdkStatus = "registering"
        DJISDKManager.getInstance().registerApp(context.applicationContext, object : DJISDKManager.SDKManagerCallback {
            override fun onRegister(error: DJIError?) {
                if (error == DJISDKError.REGISTRATION_SUCCESS) {
                    registered = true
                    sdkStatus = "registered, waiting for the RC"
                    events.add("SDK registered")
                    DJISDKManager.getInstance().startConnectionToProduct()
                } else {
                    sdkStatus = "registration failed: ${error?.description}"
                    events.add(sdkStatus)
                }
            }

            override fun onProductDisconnect() {
                events.add("product disconnected")
                detach()
            }

            override fun onProductConnect(product: BaseProduct?) {
                events.add("product connected: ${product?.model?.displayName}")
                attach(product)
            }

            override fun onProductChanged(product: BaseProduct?) = attach(product)

            override fun onComponentChange(
                key: BaseProduct.ComponentKey?,
                old: BaseComponent?,
                new: BaseComponent?,
            ) {
                // The flight controller or battery can show up after the product does.
                attach(DJISDKManager.getInstance().product)
            }

            override fun onInitProcess(event: DJISDKInitEvent?, totalProcess: Int) {}
            override fun onDatabaseDownloadProgress(current: Long, total: Long) {}
        })

        loop.scheduleAtFixedRate({ tick() }, 0, Limits.SEND_PERIOD_MS, TimeUnit.MILLISECONDS)
    }

    fun shutdown() {
        runCatching { DJISDKManager.getInstance().liveStreamManager?.stopStream() }
        loop.shutdownNow()
        aircraft?.flightController?.setVirtualStickModeEnabled(false, null)
    }

    private fun attach(product: BaseProduct?) {
        val a = product as? Aircraft ?: return
        aircraft = a
        sdkStatus = "connected: ${a.model?.displayName}"
        a.battery?.setStateCallback { s -> batteryPct = s.chargeRemainingInPercent }
        a.flightController?.setStateCallback { s -> onState(a.flightController, s) }
        attachPrimaryVideo()
        a.flightController?.simulator?.setStateCallback { st ->
            simPose = SimulatorPose(
                northM = st.positionX,
                eastM = st.positionY,
                heightM = st.positionZ,
                yawDeg = st.yaw,
                flying = st.isFlying,
                motorsOn = st.areMotorsOn(),
            )
        }
    }

    private fun detach() {
        runCatching { DJISDKManager.getInstance().liveStreamManager?.stopStream() }
        aircraft = null
        virtualStickOn = false
        enableSticksWhenAirborne = false
        lastStateAt = 0L
        latitude = null
        longitude = null
        gpsSignalLevel = null
        gpsValid = false
        velocityNorth = null
        velocityEast = null
        velocityDown = null
        simPose = null
        primaryVideo.closeAll("drone disconnected")
        transcodedVideo.closeAll("drone disconnected")
        sdkStatus = if (registered) "registered, waiting for the RC" else sdkStatus
    }

    private fun onState(fc: FlightController, s: FlightControllerState) {
        lastStateAt = System.currentTimeMillis()
        // DJI reports NaN for values it doesn't have (e.g. no GPS indoors). org.json refuses NaN,
        // which would break /v1/telemetry, so unknown values are stored as null.
        val location = s.aircraftLocation
        heightM = location?.altitude?.takeIf { it.isFinite() }
        latitude = location?.latitude?.takeIf { it.isFinite() }
        longitude = location?.longitude?.takeIf { it.isFinite() }
        gpsSignalLevel = s.gpsSignalLevel?.name
        gpsValid = latitude != null && longitude != null && gpsSignalLevel in setOf("LEVEL_3", "LEVEL_4", "LEVEL_5")
        velocityNorth = s.velocityX.takeIf { it.isFinite() }
        velocityEast = s.velocityY.takeIf { it.isFinite() }
        velocityDown = s.velocityZ.takeIf { it.isFinite() }
        flying = s.isFlying
        motorsOn = s.areMotorsOn()
        flightMode = s.flightMode

        // Turn on virtual sticks once auto takeoff has finished, not during it.
        if (enableSticksWhenAirborne && !gate.stopped && !landingRequested &&
            s.isFlying && s.flightMode != FlightMode.AUTO_TAKEOFF
        ) {
            enableSticksWhenAirborne = false
            enableVirtualSticks(fc)
        }

        // The Mavic Mini pauses about 0.3 m above the ground and waits for confirmation.
        if (landingRequested && s.isLandingConfirmationNeeded) {
            fc.confirmLanding { err -> log("confirm landing", err) }
        }
        if (landingRequested && !s.areMotorsOn()) landingRequested = false
    }

    private fun enableVirtualSticks(fc: FlightController) {
        fc.setRollPitchControlMode(RollPitchControlMode.VELOCITY)
        fc.setYawControlMode(YawControlMode.ANGULAR_VELOCITY)
        fc.setVerticalControlMode(VerticalControlMode.VELOCITY)
        fc.setRollPitchCoordinateSystem(FlightCoordinateSystem.BODY)
        fc.setVirtualStickModeEnabled(true) { err ->
            virtualStickOn = err == null
            log("enable virtual sticks", err)
        }
    }

    // ---------------------------------------------------------------- stick loop

    private fun tick() {
        try {
            val fc = aircraft?.flightController ?: return
            if (!virtualStickOn || !flying) return
            fc.sendVirtualStickFlightControlData(toStickData(gate.next(heightM))) { err ->
                lastSendError = err?.description
            }
        } catch (e: Exception) {
            // An exception would cancel the scheduled loop, so swallow it and keep ticking.
            Log.e(TAG, "tick failed", e)
        }
    }

    /**
     * In MSDK v4 VELOCITY mode with the BODY frame, `roll` is the forward (x) speed and
     * `pitch` is the right (y) speed. The names look swapped but match DJI's VirtualStickView
     * sample. Check this with the propellers off before the first flight.
     */
    private fun toStickData(v: Velocity) = FlightControlData(
        /* pitch = */ v.rightMps,
        /* roll = */ v.forwardMps,
        /* yaw = */ v.yawDps,
        /* verticalThrottle = */ v.upMps,
    )

    // ---------------------------------------------------------------- DroneControl

    override fun connect(): Map<String, Any?> {
        val fc = requireFlightController()
        gate.rearm()
        events.add("connect: emergency stop cleared")
        return mapOf(
            "product" to aircraft?.model?.displayName,
            "flying" to flying,
            "virtual_stick" to virtualStickOn,
            "fc_connected" to fc.isConnected,
        )
    }

    override fun takeoff() {
        val fc = requireFlightController()
        if (gate.stopped) throw BridgeError(409, "emergency stop is latched; POST /v1/connect to re-arm")
        if (flying) {
            // Already up (maybe the pilot took off by hand). Just make sure the sticks are on.
            if (!virtualStickOn) enableVirtualSticks(fc)
            return
        }
        gate.clear()
        landingRequested = false
        fc.startTakeoff { err ->
            log("takeoff", err)
            // The takeoff reply can arrive after a land or emergency stop; don't undo those.
            if (err == null && !gate.stopped && !landingRequested) enableSticksWhenAirborne = true
        }
    }

    override fun land() {
        val fc = requireFlightController()
        gate.clear()
        // A land request always wins over a pending takeoff: don't turn the sticks on afterwards.
        enableSticksWhenAirborne = false
        if (!flying && !motorsOn) return

        // Still taking off (motors running but not airborne yet, or in auto-takeoff): cancel the
        // takeoff first, otherwise the drone would carry on climbing after "stop" was pressed.
        if (!flying || flightMode == FlightMode.AUTO_TAKEOFF) {
            landingRequested = true
            fc.cancelTakeoff { err ->
                log("cancel takeoff", err)
                if (flying) fc.startLanding { e -> log("land", e) }
            }
            return
        }
        landingRequested = true
        // Hand control back from virtual sticks first, then auto-land.
        fc.setVirtualStickModeEnabled(false) { err ->
            virtualStickOn = false
            log("disable virtual sticks for landing", err)
            fc.startLanding { e -> log("land", e) }
        }
    }

    override fun emergencyStop(): String {
        // Latch first, so no velocity command can slip in after this point.
        gate.stop()
        // Never turn virtual sticks on after an emergency stop, even if a takeoff was in progress.
        enableSticksWhenAirborne = false
        events.add("EMERGENCY STOP")
        val fc = aircraft?.flightController ?: return "no_aircraft"

        // Brake now instead of waiting up to one tick.
        if (virtualStickOn) fc.sendVirtualStickFlightControlData(toStickData(Velocity.ZERO), null)

        return when {
            !motorsOn -> "already_stopped"
            !flying -> {
                fc.turnOffMotors { err -> log("motors off", err) }
                "motors_off"
            }
            flightMode == FlightMode.AUTO_TAKEOFF -> {
                // Still climbing: cancel the takeoff, then land in place.
                landingRequested = true
                fc.cancelTakeoff { err ->
                    log("emergency cancel takeoff", err)
                    fc.startLanding { e -> log("emergency land", e) }
                }
                "hover_then_land"
            }
            else -> {
                // MSDK v4 can't cut the motors in flight on the Mavic Mini. Hover, then land in place.
                landingRequested = true
                fc.setVirtualStickModeEnabled(false) { err ->
                    virtualStickOn = false
                    fc.startLanding { e -> log("emergency land", e) }
                    if (err != null) log("disable virtual sticks", err)
                }
                "hover_then_land"
            }
        }
    }

    override fun velocity(v: Velocity) {
        requireFlightController()
        if (!flying) throw BridgeError(409, "not flying")
        if (landingRequested) throw BridgeError(409, "landing")
        if (!virtualStickOn) throw BridgeError(409, "virtual sticks not enabled yet")
        gate.submit(v)
    }

    override fun startSimulator(start: SimulatorStart): Map<String, Any?> {
        val fc = requireFlightController()
        val sim = fc.simulator ?: throw BridgeError(503, "this aircraft has no simulator")
        if (simulatorActive(fc)) return mapOf("simulator_active" to true, "note" to "already running")
        if (flying || motorsOn) throw BridgeError(409, "start the simulator on the ground with the motors off")

        gate.clear()
        val data = InitializationData.createInstance(
            LocationCoordinate2D(start.latitude, start.longitude),
            SimulatorStart.UPDATE_HZ,
            SimulatorStart.SATELLITES,
        )
        events.add("starting simulator (propellers must be off)")
        sim.start(data) { err -> log("start simulator", err) }
        // Starting is asynchronous; poll /v1/telemetry until simulator_active is true.
        return mapOf("accepted" to true, "latitude" to start.latitude, "longitude" to start.longitude)
    }

    override fun stopSimulator(): Map<String, Any?> {
        val fc = requireFlightController()
        val sim = fc.simulator ?: throw BridgeError(503, "this aircraft has no simulator")
        if (!simulatorActive(fc)) return mapOf("simulator_active" to false, "note" to "not running")
        if (flying) throw BridgeError(409, "the simulated aircraft is flying; POST /v1/land first")

        gate.clear()
        sim.stop { err ->
            log("stop simulator", err)
            if (err == null) simPose = null
        }
        return mapOf("accepted" to true)
    }

    // ---------------------------------------------------------------- video

    /** Optional: publish the camera to an RTMP server (e.g. MediaMTX on the edge laptop). */
    override fun startVideoStream(url: String): Map<String, Any?> {
        val uri = runCatching { URI(url) }.getOrElse {
            throw BridgeError(400, "url must be a valid RTMP URL")
        }
        if (uri.scheme != "rtmp" || uri.host.isNullOrBlank()) {
            throw BridgeError(400, "url must start with rtmp:// and include a server host")
        }
        if (!registered || aircraft == null) {
            throw BridgeError(503, "connect the DJI SDK and aircraft before starting video")
        }
        val manager = DJISDKManager.getInstance().liveStreamManager
            ?: throw BridgeError(503, "DJI live stream manager is unavailable")
        manager.setLiveUrl(url)
        manager.setAudioStreamingEnabled(false)
        val result = manager.startStream()
        if (result != 0) {
            events.add("video stream start failed: DJI code $result")
            throw BridgeError(503, "DJI RTMP stream failed to start (code $result)")
        }
        events.add("video stream publishing to $url")
        return mapOf("accepted" to true, "streaming" to manager.isStreaming, "url" to url)
    }

    override fun stopVideoStream(): Map<String, Any?> {
        val manager = DJISDKManager.getInstance().liveStreamManager
            ?: throw BridgeError(503, "DJI live stream manager is unavailable")
        if (manager.isStreaming) manager.stopStream()
        events.add("video stream stopped")
        return mapOf("accepted" to true, "streaming" to false)
    }

    /** The raw feed is always listened to once the drone connects; it costs nothing without viewers. */
    private fun attachPrimaryVideo() {
        runCatching {
            val feed = VideoFeeder.getInstance()?.primaryVideoFeed ?: return
            if (primaryListener !in feed.listeners) {
                feed.addVideoDataListener(primaryListener)
                events.add("video: listening to the primary feed")
            }
        }.onFailure { Log.e(TAG, "attach primary video", it) }
    }

    /** Transcoding uses phone CPU, so it only starts when someone asks for it. */
    private fun attachTranscodedVideo() {
        if (transcodedAttached) return
        val feed = VideoFeeder.getInstance()?.provideTranscodedVideoFeed()
            ?: throw BridgeError(503, "the SDK has no transcoded video feed")
        feed.addVideoDataListener(transcodedListener)
        transcodedAttached = true
        events.add("video: transcoded feed started")
    }

    override fun openVideo(feed: VideoFeedKind): InputStream {
        requireFlightController()
        return when (feed) {
            VideoFeedKind.PRIMARY -> {
                attachPrimaryVideo()
                primaryVideo.open()
            }
            VideoFeedKind.TRANSCODED -> {
                attachTranscodedVideo()
                transcodedVideo.open()
            }
        }.also { events.add("video: viewer connected (${feed.name.lowercase()})") }
    }

    private fun simulatorActive(fc: FlightController?): Boolean =
        runCatching { fc?.simulator?.isSimulatorActive ?: false }.getOrDefault(false)

    override fun telemetry(): Telemetry {
        val fc = aircraft?.flightController
        val fresh = System.currentTimeMillis() - lastStateAt <= Limits.STATE_STALE_MS
        val linkOk = fc != null && fc.isConnected && fresh
        return Telemetry(
            // mini2.py needs numbers here, so unknown reads as 0 with link_ok false.
            batteryPct = batteryPct ?: 0,
            heightM = heightM ?: 0f,
            linkOk = linkOk,
            extra = mapOf(
                "sdk" to sdkStatus,
                "flying" to flying,
                "motors_on" to motorsOn,
                "flight_mode" to flightMode?.name,
                "virtual_stick" to virtualStickOn,
                "landing" to landingRequested,
                "estopped" to gate.stopped,
                "last_send_error" to lastSendError,
                "simulator_active" to simulatorActive(fc),
                "video" to primaryVideo.status(),
                "video_transcoded" to if (transcodedAttached) transcodedVideo.status() else null,
                "simulator" to simPose?.toMap(),
                "latitude" to latitude,
                "longitude" to longitude,
                "gps_signal_level" to gpsSignalLevel,
                "gps_valid" to gpsValid,
                "velocity_north_mps" to velocityNorth,
                "velocity_east_mps" to velocityEast,
                "velocity_down_mps" to velocityDown,
            ),
        )
    }

    // ---------------------------------------------------------------- helpers

    private fun requireFlightController(): FlightController {
        if (!registered) throw BridgeError(503, "DJI SDK not registered ($sdkStatus). The phone needs internet on first run.")
        val a = aircraft ?: throw BridgeError(503, "Mavic Mini not connected. Plug the phone into the RC and power on the drone.")
        return a.flightController ?: throw BridgeError(503, "flight controller not available yet")
    }

    private fun log(what: String, err: DJIError?) {
        val line = if (err == null) "$what: ok" else "$what failed: ${err.description}"
        Log.i(TAG, line)
        events.add(line)
    }
}

/** Fixed-size, thread-safe list of recent events for the status screen. */
class EventLog(private val size: Int) {
    private val lines = ArrayDeque<String>()

    @Synchronized
    fun add(line: String) {
        val t = java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.US).format(java.util.Date())
        lines.addFirst("$t  $line")
        while (lines.size > size) lines.removeLast()
    }

    @Synchronized
    fun snapshot(): List<String> = lines.toList()
}
