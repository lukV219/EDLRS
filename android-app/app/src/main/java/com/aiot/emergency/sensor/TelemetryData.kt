package com.aiot.emergency.sensor

import com.google.gson.annotations.SerializedName

/**
 * Data model for multimodal live telemetry (Motion + Heart Rate + GPS)
 * transmitted to the openSUSE host reasoning agent.
 */
data class TelemetryData(
    @SerializedName("type")
    val type: String = "TELEMETRY", // "TELEMETRY", "FALL_TRIGGER", "MANUAL_SOS", "CANCEL_ALERT"

    @SerializedName("timestamp")
    val timestamp: Long = System.currentTimeMillis(),

    @SerializedName("device_id")
    val deviceId: String = "android_client_01",

    // Raw accelerometer readings and interval peak, including gravity, in m/s².
    @SerializedName("g_force")
    val gForce: Double = 9.8,

    @SerializedName("acceleration_peak_mps2")
    val accelerationPeakMps2: Double? = null,

    @SerializedName("accel_x")
    val accelX: Float = 0f,

    @SerializedName("accel_y")
    val accelY: Float = 0f,

    @SerializedName("accel_z")
    val accelZ: Float = 9.8f,

    // Native BPM or demo data. Timing is present only for a valid native reading.
    @SerializedName("heart_rate_bpm")
    val heartRateBpm: Float = 0f,

    @SerializedName("hr_sample_elapsed_ms")
    val hrSampleElapsedMs: Long? = null,

    @SerializedName("hr_sample_age_ms")
    val hrSampleAgeMs: Long? = null,

    @SerializedName("hrv_rmssd_ms")
    val hrvRmssdMs: Float = 32f,

    @SerializedName("hr_source")
    val hrSource: String = "DATASET_SYNC", // "DATASET_SYNC" or "FAKE_TEST_HR"

    // GPS Location (sent at ~1 Hz independent of motion while monitoring is active)
    @SerializedName("has_gps_fix")
    val hasGpsFix: Boolean = false,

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

    // Event Metadata
    @SerializedName("trigger_source")
    val triggerSource: String = "AUTO_SENSOR", // "AUTO_SENSOR" or "MANUAL_TEST"

    // Fall Signature (populated on FALL_TRIGGER only; omitted from normal telemetry)
    @SerializedName("impact_peak_g")
    val impactPeakG: Double? = null,

    @SerializedName("impact_duration_ms")
    val impactDurationMs: Long? = null,

    @SerializedName("impact_impulse")
    val impactImpulse: Double? = null,

    @SerializedName("free_fall_detected")
    val freeFallDetected: Boolean? = null,

    @SerializedName("free_fall_ms")
    val freeFallMs: Long? = null,

    @SerializedName("post_impact_stillness")
    val postImpactStillness: Boolean? = null,

    @SerializedName("post_impact_std_dev")
    val postImpactStdDev: Double? = null,

    @SerializedName("orientation_change_deg")
    val orientationChangeDeg: Double? = null,

    @SerializedName("pickup_detected")
    val pickupDetected: Boolean? = null,

    @SerializedName("exercise_cadence")
    val exerciseCadence: Boolean? = null,

    @SerializedName("time_to_stillness_ms")
    val timeToStillnessMs: Long? = null,

    @SerializedName("notes")
    val notes: String = ""
)
