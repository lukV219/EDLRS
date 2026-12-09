package com.aiot.emergency

import android.app.*
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.*
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.aiot.emergency.sensor.FallDetectionEngine
import com.aiot.emergency.sensor.TelemetryData
import com.aiot.emergency.utils.PreferencesManager
import com.aiot.emergency.utils.SafeZoneHelper
import com.google.android.gms.location.*
import com.google.gson.Gson
import com.google.gson.JsonObject
import okhttp3.*
import java.util.concurrent.TimeUnit

/**
 * Background Foreground Service strictly compliant with Android 14–16 FGS standards.
 * - Runs a location foreground service, with the health type when a permitted HR sensor is available
 * - Continuously samples accelerometer G-force & GPS coordinates
 * - Streams real-time motion to openSUSE Host Reasoning Agent
 * - Streams native heart-rate samples when available and receives agent decisions from the host
 * - Launches EmergencyActivity via Legal Full-Screen Intent when Agent confirms TRUE_EMERGENCY
 */
class SensorMonitorService : Service(), SensorEventListener {

    companion object {
        private const val TAG = "SensorMonitorService"
        private const val LIVE_HR_SOURCE = "ANDROID_HEART_RATE"
        private const val MAX_HR_SAMPLE_AGE_MS = 3000L
        const val CHANNEL_ID_MONITOR = "aiot_monitor_channel"
        const val CHANNEL_ID_EMERGENCY = "aiot_emergency_alarm_channel"
        const val MONITOR_NOTIFICATION_ID = 1001
        const val EMERGENCY_NOTIFICATION_ID = 9999

        const val ACTION_START_SERVICE = "com.aiot.emergency.START_SERVICE"
        const val ACTION_STOP_SERVICE = "com.aiot.emergency.STOP_SERVICE"
        const val ACTION_SIMULATE_WITH_HR = "com.aiot.emergency.SIMULATE_WITH_HR"
        const val ACTION_DIRECT_SOS = "com.aiot.emergency.DIRECT_SOS"

        const val EXTRA_FAKE_HR = "EXTRA_FAKE_HR"
        const val EXTRA_FORCE_SAFE_ZONE = "EXTRA_FORCE_SAFE_ZONE"
        const val SIMULATED_FALL_MPS2 = 38.0
        const val EXTRA_GFORCE = "EXTRA_GFORCE"

        const val BROADCAST_TELEMETRY = "com.aiot.emergency.TELEMETRY_UPDATE"
    }

    private lateinit var prefs: PreferencesManager
    private lateinit var sensorManager: SensorManager
    private var accelerometer: Sensor? = null
    private var heartRateSensor: Sensor? = null
    private var heartRateRegistered = false
    private var lastHeartRateBpm = 0f
    private var lastHeartRateSampleMs: Long? = null
    private lateinit var fusedLocationClient: FusedLocationProviderClient
    private lateinit var locationCallback: LocationCallback
    private var nativeLocationManager: LocationManager? = null
    private var nativeLocationListener: LocationListener? = null

    private lateinit var fallEngine: FallDetectionEngine
    private var wakeLock: PowerManager.WakeLock? = null

    // No dummy location: stay at 0,0 until a real fix arrives from the OS.
    private var currentLat: Double = 0.0
    private var currentLon: Double = 0.0
    private var currentSpeed: Float = 0f
    private var currentAccuracy: Float = 0f
    private var hasRealGpsFix: Boolean = false
    private var inSafeZone: Boolean = false
    private var distanceToSafeZone: Float = Float.MAX_VALUE
    private var lastAccelX: Float = 0f
    private var lastAccelY: Float = 0f
    private var lastAccelZ: Float = 9.8f

    // Synced state from openSUSE Reasoning Agent
    private var latestSyncedHrBpm: Float = 72f
    private var latestHrSource: String = "DATASET_SYNC"
    private var latestAgentState: String = "MONITORING"
    private var latestAgentReasoning: String = ""
    private var isWsConnected: Boolean = false
    private var isMonitoringActive: Boolean = false

    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .build()
    private var telemetryWebSocket: WebSocket? = null
    private var pendingPayloadJson: String? = null
    private val gson = Gson()
    private val handler = Handler(Looper.getMainLooper())
    private var lastTelemetrySendTime = 0L
    private var lastGForceSample = 9.8
    private var accelerationPeak: Double? = null
    private var latestHrThreshold = PreferencesManager.DEFAULT_HR_THRESHOLD
    private var lastLaunchedIncident: String? = null

    override fun onCreate() {
        super.onCreate()
        prefs = PreferencesManager(this)
        latestHrThreshold = prefs.hrThresholdBpm

        sensorManager = getSystemService(Context.SENSOR_SERVICE) as SensorManager
        accelerometer = sensorManager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        heartRateSensor = sensorManager.getDefaultSensor(Sensor.TYPE_HEART_RATE)
        fusedLocationClient = LocationServices.getFusedLocationProviderClient(this)
        nativeLocationManager = getSystemService(Context.LOCATION_SERVICE) as? LocationManager

        val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager
        try {
            wakeLock = powerManager.newWakeLock(
                PowerManager.PARTIAL_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
                "AIoTEmergency::MonitorWakeLock"
            ).apply {
                setReferenceCounted(false)
            }
        } catch (e: Exception) {
            Log.w(TAG, "WakeLock init warning: ${e.message}")
        }

        setupFallEngine()
        setupLocationUpdates()
        createNotificationChannels()
    }

    private fun setupFallEngine() {
        fallEngine = FallDetectionEngine(
            impactThreshold = prefs.gforceThreshold,
            onFallConfirmed = { features ->
                Log.w(
                    TAG,
                    "FALL/IMPACT CONFIRMED ON DEVICE: Peak G = ${features.impactPeakG} m/s², " +
                        "freeFall=${features.freeFallDetected} (${features.freeFallMs}ms), " +
                        "stillness=${features.postImpactStillness}, " +
                        "orientation=${"%.0f".format(features.orientationChangeDeg)}° -> Forwarding to Reasoning Agent"
                )
                sendFallToReasoningAgent(
                    peakGForce = features.impactPeakG,
                    hrSource = "DATASET_SYNC",
                    fakeHrBpm = 0f,
                    isSimulated = false,
                    forceSafeZone = null,
                    features = features
                )
            }
        )
    }

    private fun setupLocationUpdates() {
        locationCallback = object : LocationCallback() {
            override fun onLocationResult(result: LocationResult) {
                result.lastLocation?.let { onNewLocation(it) }
            }
        }
        nativeLocationListener = LocationListener { onNewLocation(it) }
        fetchLastKnownLocation()
    }

    private fun fetchLastKnownLocation() {
        val hasPermission = ContextCompat.checkSelfPermission(
            this, android.Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED || ContextCompat.checkSelfPermission(
            this, android.Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED

        if (!hasPermission) return

        try {
            fusedLocationClient.lastLocation.addOnSuccessListener { loc ->
                if (loc != null) onNewLocation(loc)
            }
            nativeLocationManager?.let { lm ->
                val netLoc = lm.getLastKnownLocation(LocationManager.NETWORK_PROVIDER)
                if (netLoc != null && !hasRealGpsFix) onNewLocation(netLoc)
                val gpsLoc = lm.getLastKnownLocation(LocationManager.GPS_PROVIDER)
                if (gpsLoc != null) onNewLocation(gpsLoc)
            }
        } catch (e: SecurityException) {
            Log.e(TAG, "SecurityException fetching last location: ${e.message}")
        }
    }

    private fun onNewLocation(location: Location) {
        // Reject the classic "no fix" sentinel so we never publish a dummy location.
        if (location.latitude == 0.0 && location.longitude == 0.0) {
            Log.d(TAG, "Ignoring empty location fix (0,0)")
            return
        }

        currentLat = location.latitude
        currentLon = location.longitude
        currentSpeed = if (location.hasSpeed()) location.speed else 0f
        currentAccuracy = if (location.hasAccuracy()) location.accuracy else 0f
        hasRealGpsFix = true

        if (prefs.isSafeZoneEnabled && prefs.hasConfiguredSafeZone) {
            val evaluation = SafeZoneHelper.evaluate(
                currentLat = currentLat,
                currentLon = currentLon,
                safeLat = prefs.safeLatitude,
                safeLon = prefs.safeLongitude,
                radiusMeters = prefs.safeRadiusMeters,
                safeZoneEnabled = true
            )
            inSafeZone = evaluation.inSafeZone
            distanceToSafeZone = evaluation.distanceMeters
        } else {
            inSafeZone = false
            distanceToSafeZone = Float.MAX_VALUE
        }

        Log.d(
            TAG,
            "GPS fix: %.5f, %.5f (±%.0fm, provider=%s)".format(
                currentLat, currentLon, currentAccuracy, location.provider ?: "unknown"
            )
        )

        // Push the new fix immediately (and keep the UI in sync) instead of waiting
        // for the next accelerometer sample.
        broadcastUiUpdate(lastGForceSample)
        if (isMonitoringActive) transmitTelemetry(force = true)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {

        when (intent?.action) {
            ACTION_STOP_SERVICE -> {
                stopMonitoring()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_SIMULATE_WITH_HR -> {
                if (!isMonitoringActive) startMonitoring()
                val fakeHr = intent.getFloatExtra(EXTRA_FAKE_HR, 145f)
                val forceSafe = intent.getBooleanExtra(EXTRA_FORCE_SAFE_ZONE, false)
                val simG = intent.getDoubleExtra(EXTRA_GFORCE, SIMULATED_FALL_MPS2)
                Log.d(TAG, "Test Mode Fall dispatched -> G=$simG, FakeHR=$fakeHr, safeZone=$forceSafe")
                sendFallToReasoningAgent(
                    peakGForce = simG,
                    hrSource = "FAKE_TEST_HR",
                    fakeHrBpm = fakeHr,
                    isSimulated = true,
                    forceSafeZone = forceSafe,
                    features = FallDetectionEngine.FallFeatures(
                        impactPeakG = simG,
                        impactDurationMs = 120L,
                        impactImpulse = 3.2,
                        freeFallDetected = true,
                        freeFallMs = 220L,
                        postImpactStillness = true,
                        postImpactStdDev = 1.2,
                        orientationChangeDeg = 65.0,
                        pickupDetected = false,
                        exerciseCadence = false,
                        timeToStillnessMs = 2000L
                    )
                )
                return START_STICKY
            }
            ACTION_DIRECT_SOS -> {
                if (!isMonitoringActive) startMonitoring()
                val fakeHr = intent.getFloatExtra(EXTRA_FAKE_HR, 150f)
                val sosPayload = TelemetryData(
                    type = "MANUAL_SOS",
                    timestamp = System.currentTimeMillis(),
                    deviceId = prefs.getDeviceId(),
                    gForce = 30.0,
                    heartRateBpm = fakeHr,
                    hrSource = "FAKE_TEST_HR",
                    hasGpsFix = hasRealGpsFix,
                    latitude = if (hasRealGpsFix) currentLat else 0.0,
                    longitude = if (hasRealGpsFix) currentLon else 0.0,
                    inSafeZone = false,
                    distanceToSafeZoneM = if (distanceToSafeZone == Float.MAX_VALUE) -1f else distanceToSafeZone,
                    safeZoneEnabled = prefs.isSafeZoneEnabled,
                    triggerSource = "MANUAL_TEST",
                    notes = "Direct SOS panic trigger"
                )
                sendJsonOverWebSocket(gson.toJson(sosPayload))
                wakeDeviceAndLaunchEmergencyActivity(30.0, fakeHr, false, "MANUAL_SOS")
                return START_STICKY
            }
            else -> {
                startMonitoring()
            }
        }
        return START_STICKY
    }

    private fun startMonitoring() {
        if (isMonitoringActive) {
            // Reconnect WS if server IP changed
            connectTelemetryWebSocket()
            return
        }
        isMonitoringActive = true

        val canReadHeartRate = heartRateSensor != null && ContextCompat.checkSelfPermission(
            this, android.Manifest.permission.BODY_SENSORS
        ) == PackageManager.PERMISSION_GRANTED
        val notification = buildMonitorNotification()
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val locationType = ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
                if (canReadHeartRate && Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                    try {
                        startForeground(
                            MONITOR_NOTIFICATION_ID, notification,
                            locationType or ServiceInfo.FOREGROUND_SERVICE_TYPE_HEALTH
                        )
                    } catch (e: SecurityException) {
                        Log.w(TAG, "Health foreground service unavailable", e)
                        startForeground(MONITOR_NOTIFICATION_ID, notification, locationType)
                    }
                } else {
                    startForeground(MONITOR_NOTIFICATION_ID, notification, locationType)
                }
            } else {
                startForeground(MONITOR_NOTIFICATION_ID, notification)
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed startForeground: ${e.message}")
        }

        accelerometer?.let {
            sensorManager.registerListener(this, it, SensorManager.SENSOR_DELAY_GAME)
        }

        if (canReadHeartRate) {
            try {
                heartRateRegistered = sensorManager.registerListener(
                    this, heartRateSensor, SensorManager.SENSOR_DELAY_NORMAL
                )
            } catch (e: SecurityException) {
                Log.w(TAG, "Heart-rate sensor unavailable", e)
            }
        }

        val fineGranted = ContextCompat.checkSelfPermission(
            this, android.Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED
        val locationPriority = if (fineGranted) {
            Priority.PRIORITY_HIGH_ACCURACY
        } else {
            Priority.PRIORITY_BALANCED_POWER_ACCURACY
        }

        try {
            fusedLocationClient.requestLocationUpdates(
                LocationRequest.Builder(locationPriority, 2000L)
                    .setMinUpdateIntervalMillis(1000L)
                    .setMinUpdateDistanceMeters(0f)
                    .setWaitForAccurateLocation(false)
                    .build(),
                locationCallback,
                Looper.getMainLooper()
            )
            // Ask for an immediate fix so the map populates without waiting.
            fusedLocationClient.getCurrentLocation(locationPriority, null)
                .addOnSuccessListener { loc -> loc?.let { onNewLocation(it) } }

            nativeLocationManager?.let { lm ->
                nativeLocationListener?.let { listener ->
                    if (lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                        lm.requestLocationUpdates(LocationManager.NETWORK_PROVIDER, 2000L, 0f, listener, Looper.getMainLooper())
                    }
                    if (lm.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                        lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 2000L, 0f, listener, Looper.getMainLooper())
                    }
                }
            }
        } catch (e: SecurityException) {
            Log.e(TAG, "Missing location permission for FGS: ${e.message}")
        } catch (e: Exception) {
            Log.e(TAG, "Error registering location updates: ${e.message}")
        }

        // Guarantee a location-carrying telemetry packet every second even when the
        // user is stationary and the accelerometer is quiet.
        handler.postDelayed(telemetryTicker, 1000L)

        connectTelemetryWebSocket()
    }

    private fun stopMonitoring() {
        isMonitoringActive = false
        isWsConnected = false
        heartRateRegistered = false
        lastHeartRateSampleMs = null
        accelerationPeak = null
        pendingPayloadJson = null
        try {
            handler.removeCallbacks(telemetryTicker)
            sensorManager.unregisterListener(this)
            fusedLocationClient.removeLocationUpdates(locationCallback)
            nativeLocationListener?.let { nativeLocationManager?.removeUpdates(it) }
            telemetryWebSocket?.close(1000, "Service stopped")
            telemetryWebSocket = null
            stopForeground(STOP_FOREGROUND_REMOVE)
            broadcastUiUpdate(lastGForceSample)
        } catch (e: Exception) {
            Log.e(TAG, "Error stopping service: ${e.message}")
        }
    }

    private fun connectTelemetryWebSocket() {
        val url = prefs.getWsTelemetryUrl()
        val request = Request.Builder().url(url).build()
        if (telemetryWebSocket?.request()?.url == request.url) return
        telemetryWebSocket?.close(1000, "Reconnecting")
        isWsConnected = false
        accelerationPeak = null

        telemetryWebSocket = httpClient.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                handler.post {
                    if (webSocket !== telemetryWebSocket) return@post
                    Log.d(TAG, "Telemetry WebSocket connected to $url")
                    isWsConnected = true
                    pendingPayloadJson?.let {
                        if (webSocket.send(it)) pendingPayloadJson = null
                    }
                    transmitTelemetry(force = true)
                }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handler.post {
                    if (webSocket === telemetryWebSocket) handleServerAgentReply(text)
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                handleDisconnectedSocket(webSocket)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "Telemetry WebSocket error: ${t.message}. Retrying in 4s...")
                handleDisconnectedSocket(webSocket)
            }
        })
    }

    private fun handleDisconnectedSocket(socket: WebSocket) {
        handler.post {
            if (socket !== telemetryWebSocket) return@post
            isWsConnected = false
            accelerationPeak = null
            telemetryWebSocket = null
            broadcastUiUpdate(lastGForceSample)
            handler.postDelayed({
                if (isMonitoringActive && telemetryWebSocket == null) connectTelemetryWebSocket()
            }, 4000L)
        }
    }

    private fun handleServerAgentReply(text: String) {
        try {
            val json = gson.fromJson(text, JsonObject::class.java)
            val type = json.get("type")?.asString ?: return
            if (type == "AGENT_DECISION") {
                latestSyncedHrBpm = json.get("synced_hr_bpm")?.asFloat ?: latestSyncedHrBpm
                latestHrSource = json.get("hr_source")?.asString ?: latestHrSource
                latestAgentState = json.get("agent_state")?.asString ?: latestAgentState
                val action = json.get("action")?.asString ?: "MONITOR"

                json.getAsJsonObject("thresholds")?.let { thresholds ->
                    thresholds.get("impact_threshold")?.asFloat?.let(fallEngine::setThreshold)
                    latestHrThreshold = thresholds.get("hr_threshold_bpm")?.asFloat ?: latestHrThreshold
                }

                val decisionObj = json.getAsJsonObject("decision")
                val peakG = decisionObj?.get("g_force")?.asDouble ?: lastGForceSample
                val insideSafe = decisionObj?.get("in_safe_zone")?.asBoolean ?: inSafeZone
                latestAgentReasoning = decisionObj?.get("reasoning")?.asString ?: ""

                broadcastUiUpdate(lastGForceSample)

                if (action == "TRIGGER_EMERGENCY_CALL") {
                    val incident = decisionObj?.get("incident_id")?.takeUnless { it.isJsonNull }?.asString
                    val reason = decisionObj?.get("trigger_reason")?.takeUnless { it.isJsonNull }?.asString
                    val localSosAcknowledged = reason == "MANUAL_SOS" && json.has("thresholds")
                    if (!localSosAcknowledged && (incident == null || incident != lastLaunchedIncident)) {
                        lastLaunchedIncident = incident
                        Log.w(TAG, "Emergency ${reason ?: "confirmed"}: $latestAgentReasoning")
                        wakeDeviceAndLaunchEmergencyActivity(peakG, latestSyncedHrBpm, insideSafe, reason)
                    }
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed parsing agent reply: ${e.message}")
        }
    }

    private fun sendJsonOverWebSocket(payload: String) {
        val ws = telemetryWebSocket
        if (ws == null || !isWsConnected || !ws.send(payload)) {
            pendingPayloadJson = payload
            if (ws == null) connectTelemetryWebSocket()
        }
    }

    override fun onSensorChanged(event: SensorEvent?) {
        if (event == null || !isMonitoringActive) return
        if (event.sensor.type == Sensor.TYPE_HEART_RATE) {
            val bpm = event.values[0]
            lastHeartRateBpm = bpm
            lastHeartRateSampleMs = if (bpm.isFinite() && bpm > 0 && event.accuracy > SensorManager.SENSOR_STATUS_UNRELIABLE) {
                event.timestamp / 1_000_000L
            } else {
                null
            }
            // Forward every HR event, including a brief low value or loss of contact.
            transmitTelemetry(force = true)
            return
        }
        if (event.sensor.type != Sensor.TYPE_ACCELEROMETER) return

        lastAccelX = event.values[0]
        lastAccelY = event.values[1]
        lastAccelZ = event.values[2]

        lastGForceSample = fallEngine.processSensorSample(lastAccelX, lastAccelY, lastAccelZ)
        if (isWsConnected) {
            accelerationPeak = maxOf(accelerationPeak ?: lastGForceSample, lastGForceSample)
        }
        transmitTelemetry()
    }

    /** Sends the current sensor + GPS snapshot, throttled unless forced. */
    private fun transmitTelemetry(force: Boolean = false) {
        val now = SystemClock.elapsedRealtime()
        if (!force && now - lastTelemetrySendTime < 250) return
        lastTelemetrySendTime = now
        val sampleMs = lastHeartRateSampleMs?.takeIf { now - it in 0L until MAX_HR_SAMPLE_AGE_MS }

        val telemetry = TelemetryData(
            type = "TELEMETRY",
            timestamp = System.currentTimeMillis(),
            deviceId = prefs.getDeviceId(),
            gForce = lastGForceSample,
            accelerationPeakMps2 = accelerationPeak ?: 0.0,
            accelX = lastAccelX,
            accelY = lastAccelY,
            accelZ = lastAccelZ,
            heartRateBpm = if (sampleMs != null) lastHeartRateBpm else 0f,
            hrSource = if (heartRateRegistered) LIVE_HR_SOURCE else "DATASET_SYNC",
            hrSampleElapsedMs = sampleMs,
            hrSampleAgeMs = sampleMs?.let { now - it },
            hasGpsFix = hasRealGpsFix,
            latitude = if (hasRealGpsFix) currentLat else 0.0,
            longitude = if (hasRealGpsFix) currentLon else 0.0,
            accuracy = currentAccuracy,
            speed = currentSpeed,
            inSafeZone = inSafeZone,
            distanceToSafeZoneM = if (distanceToSafeZone == Float.MAX_VALUE) -1f else distanceToSafeZone,
            safeZoneEnabled = prefs.isSafeZoneEnabled
        )

        if (isWsConnected && telemetryWebSocket?.send(gson.toJson(telemetry)) == true) {
            accelerationPeak = null
        }
        broadcastUiUpdate(lastGForceSample)
    }

    /** Keeps GPS flowing at ~1 Hz for the whole time monitoring is active. */
    private val telemetryTicker = object : Runnable {
        override fun run() {
            if (!isMonitoringActive) return
            transmitTelemetry(force = true)
            handler.postDelayed(this, 1000L)
        }
    }

    private fun broadcastUiUpdate(gForce: Double) {
        val localIntent = Intent(BROADCAST_TELEMETRY).apply {
            putExtra("G_FORCE", gForce)
            putExtra("HAS_GPS_FIX", hasRealGpsFix)
            putExtra("LAT", currentLat)
            putExtra("LON", currentLon)
            putExtra("IN_SAFE_ZONE", inSafeZone)
            putExtra("DISTANCE_SAFE", distanceToSafeZone)
            putExtra("HEART_RATE_BPM", latestSyncedHrBpm)
            putExtra("IMPACT_THRESHOLD", fallEngine.getThreshold())
            putExtra("HR_THRESHOLD", latestHrThreshold)
            putExtra("HR_SOURCE", latestHrSource)
            putExtra("AGENT_STATE", latestAgentState)
            putExtra("AGENT_REASONING", latestAgentReasoning)
            putExtra("SERVER_CONNECTED", isWsConnected)
        }
        sendBroadcast(localIntent)
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {
        if (isMonitoringActive && sensor?.type == Sensor.TYPE_HEART_RATE &&
            accuracy <= SensorManager.SENSOR_STATUS_UNRELIABLE
        ) {
            lastHeartRateSampleMs = null
            transmitTelemetry(force = true)
        }
    }

    private fun sendFallToReasoningAgent(
        peakGForce: Double,
        hrSource: String,
        fakeHrBpm: Float,
        isSimulated: Boolean,
        forceSafeZone: Boolean?,
        features: FallDetectionEngine.FallFeatures? = null
    ) {
        val effectiveInSafeZone = forceSafeZone ?: inSafeZone

        val alertPayload = TelemetryData(
            type = "FALL_TRIGGER",
            timestamp = System.currentTimeMillis(),
            deviceId = prefs.getDeviceId(),
            gForce = peakGForce,
            heartRateBpm = fakeHrBpm,
            hrvRmssdMs = if (fakeHrBpm >= prefs.hrThresholdBpm) 11.2f else 36.0f,
            hrSource = hrSource,
            hasGpsFix = hasRealGpsFix,
            latitude = if (hasRealGpsFix) currentLat else 0.0,
            longitude = if (hasRealGpsFix) currentLon else 0.0,
            inSafeZone = effectiveInSafeZone,
            distanceToSafeZoneM = if (distanceToSafeZone == Float.MAX_VALUE) -1f else distanceToSafeZone,
            safeZoneEnabled = prefs.isSafeZoneEnabled,
            triggerSource = if (isSimulated) "MANUAL_TEST" else "AUTO_SENSOR",
            impactPeakG = features?.impactPeakG ?: peakGForce,
            impactDurationMs = features?.impactDurationMs,
            impactImpulse = features?.impactImpulse,
            freeFallDetected = features?.freeFallDetected,
            freeFallMs = features?.freeFallMs,
            postImpactStillness = features?.postImpactStillness,
            postImpactStdDev = features?.postImpactStdDev,
            orientationChangeDeg = features?.orientationChangeDeg,
            pickupDetected = features?.pickupDetected,
            exerciseCadence = features?.exerciseCadence,
            timeToStillnessMs = features?.timeToStillnessMs,
            notes = if (effectiveInSafeZone) "Impact inside Safe Zone" else "Impact outside Safe Zone"
        )

        sendJsonOverWebSocket(gson.toJson(alertPayload))
    }

    private fun wakeDeviceAndLaunchEmergencyActivity(
        peakGForce: Double, syncedHrBpm: Float, insideSafeZone: Boolean, triggerReason: String?
    ) {
        try {
            wakeLock?.acquire(30000L)
        } catch (e: Exception) {
            Log.w(TAG, "WakeLock acquire caught: ${e.message}")
        }

        val emergencyIntent = Intent(this, EmergencyActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("PEAK_GFORCE", peakGForce)
            putExtra("HEART_RATE_BPM", syncedHrBpm)
            putExtra("HAS_GPS_FIX", hasRealGpsFix)
            putExtra("LATITUDE", currentLat)
            putExtra("LONGITUDE", currentLon)
            putExtra("IN_SAFE_ZONE", insideSafeZone)
            putExtra("SAFE_ZONE_CONFIGURED", prefs.isSafeZoneEnabled && prefs.hasConfiguredSafeZone)
        }

        val fullScreenPendingIntent = PendingIntent.getActivity(
            this,
            101,
            emergencyIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val detail = when (triggerReason) {
            "SUSTAINED_HIGH_HR" -> "Sustained heart rate: ${"%.0f".format(syncedHrBpm)} BPM"
            "EXTREME_IMPACT" -> "Extreme impact: ${"%.1f".format(peakGForce)} m/s²"
            "MANUAL_SOS" -> "Manual SOS"
            else -> "Impact: ${"%.1f".format(peakGForce)} m/s²"
        }
        val notification = NotificationCompat.Builder(this, CHANNEL_ID_EMERGENCY)
            .setSmallIcon(R.drawable.ic_emergency)
            .setContentTitle("🚨 EMERGENCY DETECTED!")
            .setContentText("$detail. Starting WebRTC…")
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(false)
            .setOngoing(true)
            .setContentIntent(fullScreenPendingIntent)
            .setFullScreenIntent(fullScreenPendingIntent, true)
            .build()

        val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        notificationManager.notify(EMERGENCY_NOTIFICATION_ID, notification)

        try {
            startActivity(emergencyIntent)
        } catch (e: Exception) {
            Log.e(TAG, "Direct startActivity fallback: ${e.message}")
        }
    }

    private fun buildMonitorNotification(): Notification {
        val openIntent = Intent(this, MainActivity::class.java)
        val pendingIntent = PendingIntent.getActivity(
            this, 0, openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, CHANNEL_ID_MONITOR)
            .setContentTitle(getString(R.string.service_running_title))
            .setContentText(getString(R.string.service_running_desc))
            .setSmallIcon(R.drawable.ic_emergency)
            .setOngoing(true)
            .setContentIntent(pendingIntent)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    private fun createNotificationChannels() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

            val monitorChannel = NotificationChannel(
                CHANNEL_ID_MONITOR,
                "Sensor Monitor Background Service",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Shows persistent status of the background sensor monitor."
            }

            val emergencyChannel = NotificationChannel(
                CHANNEL_ID_EMERGENCY,
                "Critical Emergency Alarm & Full-Screen Alerts",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Wakes the device when an emergency is detected."
                enableVibration(true)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }

            manager.createNotificationChannel(monitorChannel)
            manager.createNotificationChannel(emergencyChannel)
        }
    }

    override fun onDestroy() {
        stopMonitoring()
        try {
            wakeLock?.let { if (it.isHeld) it.release() }
        } catch (e: Exception) {
            Log.w(TAG, "WakeLock release caught: ${e.message}")
        }
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
