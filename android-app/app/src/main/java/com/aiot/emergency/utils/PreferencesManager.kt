package com.aiot.emergency.utils

import android.content.Context
import android.content.SharedPreferences
import android.os.Build

/**
 * Manages persistent configuration: openSUSE server IP/Port, Safe Zone coordinates,
 * motion/HR thresholds, and Test Mode settings.
 */
class PreferencesManager(context: Context) {

    private val prefs: SharedPreferences =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    companion object {
        private const val PREFS_NAME = "aiot_emergency_prefs"
        private const val KEY_SERVER_IP = "key_server_ip"
        private const val KEY_SERVER_PORT = "key_server_port"
        private const val KEY_SAFE_ZONE_ENABLED = "key_safe_zone_enabled"
        private const val KEY_SAFE_LAT = "key_safe_lat"
        private const val KEY_SAFE_LON = "key_safe_lon"
        private const val KEY_SAFE_RADIUS = "key_safe_radius"
        private const val KEY_GFORCE_THRESHOLD = "key_gforce_threshold"
        private const val KEY_EXTREME_THRESHOLD = "key_extreme_threshold"
        private const val KEY_HR_DURATION = "key_hr_duration"
        private const val KEY_HR_THRESHOLD = "key_hr_threshold"
        private const val KEY_FAKE_TEST_HR = "key_fake_test_hr"

        const val DEFAULT_SERVER_IP = "192.168.1.100"
        const val DEFAULT_SERVER_PORT = 8000
        // No dummy location: the safe zone stays unset until the user captures it.
        val DEFAULT_SAFE_LAT = Double.NaN
        val DEFAULT_SAFE_LON = Double.NaN
        const val DEFAULT_SAFE_RADIUS = 100f
        const val DEFAULT_GFORCE_THRESHOLD = 35.0f
        const val DEFAULT_EXTREME_THRESHOLD = 60.0f
        const val DEFAULT_HR_DURATION_SEC = 8.0f
        const val DEFAULT_HR_THRESHOLD = 115.0f
        const val DEFAULT_FAKE_TEST_HR = 145
    }

    init {
        clearLegacyDummySafeZone()
        // Old versions saved the default with general settings, even when it was never edited.
        if (!prefs.contains(KEY_EXTREME_THRESHOLD) && gforceThreshold == 25.0f) {
            prefs.edit().remove(KEY_GFORCE_THRESHOLD).apply()
        }
    }

    /**
     * Older builds seeded the safe zone with San Francisco demo coordinates.
     * Clear those once so the app no longer reports a dummy location/geofence.
     */
    private fun clearLegacyDummySafeZone() {
        val lat = java.lang.Double.longBitsToDouble(
            prefs.getLong(KEY_SAFE_LAT, java.lang.Double.doubleToLongBits(Double.NaN))
        )
        val lon = java.lang.Double.longBitsToDouble(
            prefs.getLong(KEY_SAFE_LON, java.lang.Double.doubleToLongBits(Double.NaN))
        )
        val isLegacyDummy = kotlin.math.abs(lat - 37.7749) < 1e-6 &&
            kotlin.math.abs(lon + 122.4194) < 1e-6
        if (isLegacyDummy) {
            prefs.edit().remove(KEY_SAFE_LAT).remove(KEY_SAFE_LON).apply()
        }
    }

    var serverIp: String
        get() = prefs.getString(KEY_SERVER_IP, DEFAULT_SERVER_IP) ?: DEFAULT_SERVER_IP
        set(value) = prefs.edit().putString(KEY_SERVER_IP, value.trim()).apply()

    var serverPort: Int
        get() = prefs.getInt(KEY_SERVER_PORT, DEFAULT_SERVER_PORT)
        set(value) = prefs.edit().putInt(KEY_SERVER_PORT, value).apply()

    var isSafeZoneEnabled: Boolean
        get() = prefs.getBoolean(KEY_SAFE_ZONE_ENABLED, true)
        set(value) = prefs.edit().putBoolean(KEY_SAFE_ZONE_ENABLED, value).apply()

    var safeLatitude: Double
        get() = java.lang.Double.longBitsToDouble(
            prefs.getLong(KEY_SAFE_LAT, java.lang.Double.doubleToLongBits(DEFAULT_SAFE_LAT))
        )
        set(value) = prefs.edit().putLong(KEY_SAFE_LAT, java.lang.Double.doubleToLongBits(value)).apply()

    var safeLongitude: Double
        get() = java.lang.Double.longBitsToDouble(
            prefs.getLong(KEY_SAFE_LON, java.lang.Double.doubleToLongBits(DEFAULT_SAFE_LON))
        )
        set(value) = prefs.edit().putLong(KEY_SAFE_LON, java.lang.Double.doubleToLongBits(value)).apply()

    var safeRadiusMeters: Float
        get() = prefs.getFloat(KEY_SAFE_RADIUS, DEFAULT_SAFE_RADIUS)
        set(value) = prefs.edit().putFloat(KEY_SAFE_RADIUS, value).apply()

    /** True only when the user has captured/entered real safe-zone coordinates. */
    val hasConfiguredSafeZone: Boolean
        get() = !safeLatitude.isNaN() && !safeLongitude.isNaN()

    var gforceThreshold: Float
        get() = prefs.getFloat(KEY_GFORCE_THRESHOLD, DEFAULT_GFORCE_THRESHOLD)
        set(value) = prefs.edit().putFloat(KEY_GFORCE_THRESHOLD, value).apply()

    var extremeThreshold: Float
        get() = prefs.getFloat(KEY_EXTREME_THRESHOLD, DEFAULT_EXTREME_THRESHOLD)
        set(value) = prefs.edit().putFloat(KEY_EXTREME_THRESHOLD, value).apply()

    var hrDurationSec: Float
        get() = prefs.getFloat(KEY_HR_DURATION, DEFAULT_HR_DURATION_SEC)
        set(value) = prefs.edit().putFloat(KEY_HR_DURATION, value).apply()

    var hrThresholdBpm: Float
        get() = prefs.getFloat(KEY_HR_THRESHOLD, DEFAULT_HR_THRESHOLD)
        set(value) = prefs.edit().putFloat(KEY_HR_THRESHOLD, value).apply()

    var fakeTestHrBpm: Int
        get() = prefs.getInt(KEY_FAKE_TEST_HR, DEFAULT_FAKE_TEST_HR)
        set(value) = prefs.edit().putInt(KEY_FAKE_TEST_HR, value).apply()

    fun getDeviceId(): String {
        val model = Build.MODEL?.replace(" ", "_") ?: "Android"
        return "${Build.MANUFACTURER}_$model"
    }

    fun getBaseHttpUrl(): String = "http://$serverIp:$serverPort"

    fun getHealthCheckUrl(): String = "${getBaseHttpUrl()}/api/health"

    fun getThresholdConfigUrl(): String = "${getBaseHttpUrl()}/api/config/thresholds"

    fun getWsTelemetryUrl(): String = "ws://$serverIp:$serverPort/ws/telemetry?device_id=${getDeviceId()}"

    fun getWsSignalingUrl(): String = "ws://$serverIp:$serverPort/ws/signaling?peer=android"
}
