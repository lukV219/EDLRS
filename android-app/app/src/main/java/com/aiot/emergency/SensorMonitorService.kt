package com.aiot.emergency

import android.app.*
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.location.Location
import android.os.*
import android.util.Log
import androidx.core.app.NotificationCompat
import com.aiot.emergency.sensor.FallDetectionEngine
import com.aiot.emergency.sensor.TelemetryData
import com.aiot.emergency.utils.PreferencesManager
import com.aiot.emergency.utils.SafeZoneHelper
import com.google.android.gms.location.*
import com.google.gson.Gson
import okhttp3.*
import java.util.concurrent.TimeUnit

/**
 * Background Foreground Service strictly compliant with Android 14–16 FGS standards.
 * - Runs foregroundServiceType="location"
 * - Continuously samples accelerometer data & GPS coordinates
 * - Evaluates falls and safe zones
 * - Dispatches Full-Screen Intent on true emergencies to wake device and launch EmergencyActivity
 */
class SensorMonitorService : Service(), SensorEventListener {

    companion object {
        private const val TAG = "SensorMonitorService"
        const val CHANNEL_ID_MONITOR = "aiot_monitor_channel"
        const val CHANNEL_ID_EMERGENCY = "aiot_emergency_alarm_channel"
        const val MONITOR_NOTIFICATION_ID = 1001
        const val EMERGENCY_NOTIFICATION_ID = 9999

        const val ACTION_START_SERVICE = "com.aiot.emergency.START_SERVICE"
        const val ACTION_STOP_SERVICE = "com.aiot.emergency.STOP_SERVICE"
        const val ACTION_SIMULATE_FALL = "com.aiot.emergency.SIMULATE_FALL"
        const val ACTION_SIMULATE_SAFE_FALL = "com.aiot.emergency.SIMULATE_SAFE_FALL"

        const val BROADCAST_TELEMETRY = "com.aiot.emergency.TELEMETRY_UPDATE"
    }

    private lateinit var prefs: PreferencesManager
    private lateinit var sensorManager: SensorManager
    private var accelerometer: Sensor? = null
    private lateinit var fusedLocationClient: FusedLocationProviderClient
    private lateinit var locationCallback: LocationCallback
    private lateinit var fallEngine: FallDetectionEngine
    private var wakeLock: PowerManager.WakeLock? = null

    private var currentLat: Double = 0.0
    private var currentLon: Double = 0.0
    private var currentSpeed: Float = 0f
    private var currentAccuracy: Float = 0f
    private var inSafeZone: Boolean = false
    private var distanceToSafeZone: Float = Float.MAX_VALUE

    // OkHttp WebSocket client for telemetry transmission
    private val httpClient = OkHttpClient.Builder()
        .readTimeout(10, TimeUnit.SECONDS)
        .build()
    private var telemetryWebSocket: WebSocket? = null
    private val gson = Gson()
    private val handler = Handler(Looper.getMainLooper())
    private var lastTelemetrySendTime = 0L

    override fun onCreate() {
        super.onCreate()
        prefs = PreferencesManager(this)
        sensorManager = getSystemService(Context.SENSOR_SERVICE) as SensorManager
        accelerometer = sensorManager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        fusedLocationClient = LocationServices.getFusedLocationProviderClient(this)

        val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = powerManager.newWakeLock(
            PowerManager.PARTIAL_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
            "AIoTEmergency::MonitorWakeLock"
        )

        setupFallEngine()
        setupLocationUpdates()
        createNotificationChannels()
    }

    private fun setupFallEngine() {
        fallEngine = FallDetectionEngine(
            impactThreshold = prefs.gforceThreshold,
            onFallConfirmed = { peakGForce ->
                Log.w(TAG, "FALL CONFIRMED: Peak G-force = $peakGForce m/s^2")
                handleFallDetected(peakGForce, isSimulated = false)
            }
        )
    }

    private fun setupLocationUpdates() {
        val locationRequest = LocationRequest.Builder(
            Priority.PRIORITY_HIGH_ACCURACY,
            3000L
        ).setMinUpdateIntervalMillis(1000L).build()

        locationCallback = object : LocationCallback() {
            override fun onLocationResult(result: LocationResult) {
                result.lastLocation?.let { location ->
                    onNewLocation(location)
                }
            }
        }
    }

    private fun onNewLocation(location: Location) {
        currentLat = location.latitude
        currentLon = location.longitude
        currentSpeed = location.speed
        currentAccuracy = location.accuracy

        val evaluation = SafeZoneHelper.evaluate(
            currentLat = currentLat,
            currentLon = currentLon,
            safeLat = prefs.safeLatitude,
            safeLon = prefs.safeLongitude,
            radiusMeters = prefs.safeRadiusMeters,
            safeZoneEnabled = prefs.isSafeZoneEnabled
        )
        inSafeZone = evaluation.inSafeZone
        distanceToSafeZone = evaluation.distanceMeters
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP_SERVICE -> {
                stopMonitoring()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_SIMULATE_FALL -> {
                Log.d(TAG, "Simulating true fall trigger outside safe zone")
                handleFallDetected(peakGForce = 28.5, isSimulated = true, forceSafeZone = false)
                return START_STICKY
            }
            ACTION_SIMULATE_SAFE_FALL -> {
                Log.d(TAG, "Simulating fall trigger inside safe zone")
                handleFallDetected(peakGForce = 26.8, isSimulated = true, forceSafeZone = true)
                return START_STICKY
            }
            else -> {
                startMonitoring()
            }
        }
        return START_STICKY
    }

    private fun startMonitoring() {
        // Android 14+ FGS location compliance
        val notification = buildMonitorNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                MONITOR_NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
            )
        } else {
            startForeground(MONITOR_NOTIFICATION_ID, notification)
        }

        // Register accelerometer
        accelerometer?.let {
            sensorManager.registerListener(this, it, SensorManager.SENSOR_DELAY_GAME)
        }

        // Request Location updates
        try {
            fusedLocationClient.requestLocationUpdates(
                LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 3000L).build(),
                locationCallback,
                Looper.getMainLooper()
            )
        } catch (e: SecurityException) {
            Log.e(TAG, "Missing location permission for FGS: ${e.message}")
        }

        connectTelemetryWebSocket()
    }

    private fun stopMonitoring() {
        try {
            sensorManager.unregisterListener(this)
            fusedLocationClient.removeLocationUpdates(locationCallback)
            telemetryWebSocket?.close(1000, "Service stopped")
            telemetryWebSocket = null
            stopForeground(STOP_FOREGROUND_REMOVE)
        } catch (e: Exception) {
            Log.e(TAG, "Error stopping service: ${e.message}")
        }
    }

    private fun connectTelemetryWebSocket() {
        val url = prefs.getWsTelemetryUrl()
        val request = Request.Builder().url(url).build()

        telemetryWebSocket = httpClient.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                Log.d(TAG, "Telemetry WebSocket connected to openSUSE host")
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "Telemetry WebSocket error: ${t.message}. Retrying in 5s...")
                handler.postDelayed({ connectTelemetryWebSocket() }, 5000L)
            }
        })
    }

    override fun onSensorChanged(event: SensorEvent?) {
        if (event == null || event.sensor.type != Sensor.TYPE_ACCELEROMETER) return

        val x = event.values[0]
        val y = event.values[1]
        val z = event.values[2]

        val magnitude = fallEngine.processSensorSample(x, y, z)

        val now = System.currentTimeMillis()
        // Send continuous telemetry every 250ms (4Hz)
        if (now - lastTelemetrySendTime > 250) {
            lastTelemetrySendTime = now

            val telemetry = TelemetryData(
                type = "TELEMETRY",
                timestamp = now,
                gForce = magnitude,
                accelX = x,
                accelY = y,
                accelZ = z,
                latitude = currentLat,
                longitude = currentLon,
                accuracy = currentAccuracy,
                speed = currentSpeed,
                inSafeZone = inSafeZone,
                distanceToSafeZoneM = distanceToSafeZone,
                safeZoneEnabled = prefs.isSafeZoneEnabled
            )

            // Send to host over WebSocket
            telemetryWebSocket?.send(gson.toJson(telemetry))

            // Broadcast locally for MainActivity UI
            val localIntent = Intent(BROADCAST_TELEMETRY).apply {
                putExtra("G_FORCE", magnitude)
                putExtra("LAT", currentLat)
                putExtra("LON", currentLon)
                putExtra("IN_SAFE_ZONE", inSafeZone)
                putExtra("DISTANCE_SAFE", distanceToSafeZone)
            }
            sendBroadcast(localIntent)
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}

    /**
     * Handles detected or simulated fall.
     */
    private fun handleFallDetected(peakGForce: Double, isSimulated: Boolean, forceSafeZone: Boolean? = null) {
        val effectiveInSafeZone = forceSafeZone ?: inSafeZone

        // Prepare emergency payload
        val alertPayload = TelemetryData(
            type = "FALL_TRIGGER",
            timestamp = System.currentTimeMillis(),
            gForce = peakGForce,
            latitude = currentLat,
            longitude = currentLon,
            inSafeZone = effectiveInSafeZone,
            distanceToSafeZoneM = distanceToSafeZone,
            safeZoneEnabled = prefs.isSafeZoneEnabled,
            triggerSource = if (isSimulated) "MANUAL_TEST" else "AUTO_SENSOR",
            notes = if (effectiveInSafeZone) "Impact inside Safe Zone geofence" else "High impact outside Safe Zone"
        )

        // Transmit immediately to openSUSE Host Decision Agent
        telemetryWebSocket?.send(gson.toJson(alertPayload))

        // If Safe Zone suppression is enabled AND device is inside safe zone:
        // openSUSE host AI agent logs this as WITHHELD. We log it and avoid waking full screen if suppressed.
        if (prefs.isSafeZoneEnabled && effectiveInSafeZone && !isSimulated) {
            Log.i(TAG, "Fall event withheld locally due to active Safe Zone geofence.")
            return
        }

        // True emergency: execute Legal Full-Screen Intent Wakeup
        wakeDeviceAndLaunchEmergencyActivity(peakGForce, effectiveInSafeZone)
    }

    /**
     * Android 14-16 compliant Full-Screen Intent execution.
     * Wakes the device, turns the screen on, and surfaces EmergencyActivity.
     */
    private fun wakeDeviceAndLaunchEmergencyActivity(peakGForce: Double, insideSafeZone: Boolean) {
        // 1. Acquire WakeLock to wake CPU & Screen
        wakeLock?.acquire(30000L) // hold wake lock for 30 seconds

        // 2. Prepare target Intent
        val emergencyIntent = Intent(this, EmergencyActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("PEAK_GFORCE", peakGForce)
            putExtra("LATITUDE", currentLat)
            putExtra("LONGITUDE", currentLon)
            putExtra("IN_SAFE_ZONE", insideSafeZone)
        }

        val fullScreenPendingIntent = PendingIntent.getActivity(
            this,
            101,
            emergencyIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        // 3. Build High-Priority Alarm Notification with Full-Screen Intent
        val notification = NotificationCompat.Builder(this, CHANNEL_ID_EMERGENCY)
            .setSmallIcon(R.drawable.ic_emergency)
            .setContentTitle("🚨 CRITICAL EMERGENCY DETECTED!")
            .setContentText("Impact: ${"%.1f".format(peakGForce)} m/s². Starting live WebRTC audio/video...")
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(false)
            .setOngoing(true)
            .setContentIntent(fullScreenPendingIntent)
            .setFullScreenIntent(fullScreenPendingIntent, true) // Key Android Full-Screen Intent API!
            .build()

        val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        notificationManager.notify(EMERGENCY_NOTIFICATION_ID, notification)

        // 4. Also call startActivity as backup in case device is already unlocked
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

            // Background Monitor Channel (Low importance)
            val monitorChannel = NotificationChannel(
                CHANNEL_ID_MONITOR,
                "Sensor Monitor Background Service",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Shows persistent status of the background sensor monitor."
            }

            // High Priority Emergency Alarm Channel (High importance, sound, vibration)
            val emergencyChannel = NotificationChannel(
                CHANNEL_ID_EMERGENCY,
                "Critical Emergency Alarm & Full-Screen Alerts",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Wakes device on fall or impact detection."
                enableVibration(true)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }

            manager.createNotificationChannel(monitorChannel)
            manager.createNotificationChannel(emergencyChannel)
        }
    }

    override fun onDestroy() {
        stopMonitoring()
        wakeLock?.let {
            if (it.isHeld) it.release()
        }
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
