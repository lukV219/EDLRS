package com.aiot.emergency.utils

import android.content.Context
import android.content.SharedPreferences

/**
 * Manages local persistent configuration: server IP/Port, Safe Zone coordinates, and sensor thresholds.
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

        const val DEFAULT_SERVER_IP = "192.168.1.100"
        const val DEFAULT_SERVER_PORT = 8000
        const val DEFAULT_SAFE_LAT = 37.7749
        const val DEFAULT_SAFE_LON = -122.4194
        const val DEFAULT_SAFE_RADIUS = 100f
        const val DEFAULT_GFORCE_THRESHOLD = 25.0f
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

    var gforceThreshold: Float
        get() = prefs.getFloat(KEY_GFORCE_THRESHOLD, DEFAULT_GFORCE_THRESHOLD)
        set(value) = prefs.edit().putFloat(KEY_GFORCE_THRESHOLD, value).apply()

    fun getWsTelemetryUrl(): String = "ws://$serverIp:$serverPort/ws/telemetry?device_id=android_client_01"

    fun getWsSignalingUrl(): String = "ws://$serverIp:$serverPort/ws/signaling?peer=android"
}
