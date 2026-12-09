package com.aiot.emergency.utils

import android.location.Location

/**
 * Utility to calculate geographic distances and evaluate geofence safe zone rules.
 */
object SafeZoneHelper {

    data class EvaluationResult(
        val inSafeZone: Boolean,
        val distanceMeters: Float
    )

    /**
     * Evaluates if (lat, lon) is within the safe geofence circle.
     */
    fun evaluate(
        currentLat: Double,
        currentLon: Double,
        safeLat: Double,
        safeLon: Double,
        radiusMeters: Float,
        safeZoneEnabled: Boolean
    ): EvaluationResult {
        // Without a configured safe zone (or a real GPS fix) there is nothing to evaluate.
        if (!safeZoneEnabled ||
            currentLat.isNaN() || currentLon.isNaN() ||
            safeLat.isNaN() || safeLon.isNaN() ||
            (currentLat == 0.0 && currentLon == 0.0)
        ) {
            return EvaluationResult(inSafeZone = false, distanceMeters = Float.MAX_VALUE)
        }

        val results = FloatArray(1)
        Location.distanceBetween(currentLat, currentLon, safeLat, safeLon, results)
        val distance = results[0]

        if (distance.isNaN()) {
            return EvaluationResult(inSafeZone = false, distanceMeters = Float.MAX_VALUE)
        }

        val isInside = distance <= radiusMeters
        return EvaluationResult(inSafeZone = isInside, distanceMeters = distance)
    }
}
