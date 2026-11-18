package com.aiot.emergency.sensor

import com.google.gson.annotations.SerializedName

/**
 * Data model for live sensor telemetry and emergency event reporting to the openSUSE server.
 */
data class TelemetryData(
    @SerializedName("type")
    val type: String = "TELEMETRY", // "TELEMETRY", "FALL_TRIGGER", "MANUAL_TRIGGER", "CANCEL_ALERT"

    @SerializedName("timestamp")
    val timestamp: Long = System.currentTimeMillis(),

    @SerializedName("device_id")
    val deviceId: String = "android_client_01",

    // Accelerometer Readings
    @SerializedName("g_force")
    val gForce: Double = 9.8,

    @SerializedName("accel_x")
    val accelX: Float = 0f,

    @SerializedName("accel_y")
    val accelY: Float = 0f,

    @SerializedName("accel_z")
    val accelZ: Float = 9.8f,

    // GPS Location
    @SerializedName("latitude")
    val latitude: Double = 0.0,

    @SerializedName("longitude")
    val longitude: Double = 0.0,

    @SerializedName("accuracy")
    val accuracy: Float = 0f,

    @SerializedName("speed")
    val speed: Float = 0f,

    // Geofence / Safe Zone Context
    @SerializedName("in_safe_zone")
    val inSafeZone: Boolean = false,

    @SerializedName("distance_to_safe_zone_m")
    val distanceToSafeZoneM: Float = 0f,

    @SerializedName("safe_zone_enabled")
    val safeZoneEnabled: Boolean = true,

    // Optional Event Metadata
    @SerializedName("trigger_source")
    val triggerSource: String = "AUTO_SENSOR", // "AUTO_SENSOR" or "MANUAL_BUTTON"

    @SerializedName("notes")
    val notes: String = ""
)
