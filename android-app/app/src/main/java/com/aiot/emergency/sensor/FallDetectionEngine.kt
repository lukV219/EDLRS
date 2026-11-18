package com.aiot.emergency.sensor

import android.os.Handler
import android.os.Looper
import kotlin.math.abs
import kotlin.math.sqrt

/**
 * Robust fall and high-impact detection engine.
 * Implements a multi-stage physical model:
 * 1. Impact spike stage (G-force > impactThreshold, e.g., 25.0 m/s²)
 * 2. Post-impact stillness verification window (~2.0 seconds) to filter out transient bumps or dropped phones picked up immediately.
 */
class FallDetectionEngine(
    private var impactThreshold: Float = 25.0f,
    private val onFallConfirmed: (peakGForce: Double) -> Unit
) {

    enum class DetectionState {
        MONITORING,
        AWAITING_STILLNESS
    }

    private var currentState = DetectionState.MONITORING
    private var peakGForceRecorded: Double = 0.0
    private var impactTimestamp: Long = 0L

    // Stillness sampling window
    private val stillnessWindowMs = 2000L // 2.0 seconds stillness requirement
    private val stillnessVarianceThreshold = 3.0 // m/s^2 deviation max for stillness
    private val stillnessSamples = ArrayList<Double>()

    private val mainHandler = Handler(Looper.getMainLooper())
    private var stillnessTimeoutRunnable: Runnable? = null

    fun setThreshold(threshold: Float) {
        this.impactThreshold = threshold
    }

    fun getThreshold(): Float = this.impactThreshold

    /**
     * Process each incoming accelerometer sample.
     * @return current computed G-force magnitude in m/s^2
     */
    @Synchronized
    fun processSensorSample(x: Float, y: Float, z: Float): Double {
        val magnitude = sqrt((x * x + y * y + z * z).toDouble())

        when (currentState) {
            DetectionState.MONITORING -> {
                if (magnitude >= impactThreshold) {
                    // Impact spike detected! Transition to AWAITING_STILLNESS
                    currentState = DetectionState.AWAITING_STILLNESS
                    peakGForceRecorded = magnitude
                    impactTimestamp = System.currentTimeMillis()
                    stillnessSamples.clear()

                    // Schedule stillness verification timeout
                    scheduleStillnessCheck()
                }
            }

            DetectionState.AWAITING_STILLNESS -> {
                // Track highest peak during impact window
                if (magnitude > peakGForceRecorded) {
                    peakGForceRecorded = magnitude
                }

                // Collect samples to check post-impact immobility
                stillnessSamples.add(magnitude)

                // If massive continuous chaotic motion persists (e.g. running or continued shaking > 22 m/s²), cancel
                if (magnitude > 22.0 && (System.currentTimeMillis() - impactTimestamp) > 600) {
                    resetToMonitoring()
                }
            }
        }

        return magnitude
    }

    private fun scheduleStillnessCheck() {
        stillnessTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }

        val runnable = Runnable {
            verifyStillnessAndTrigger()
        }
        stillnessTimeoutRunnable = runnable
        mainHandler.postDelayed(runnable, stillnessWindowMs)
    }

    @Synchronized
    private fun verifyStillnessAndTrigger() {
        if (currentState != DetectionState.AWAITING_STILLNESS) return

        // Evaluate samples collected during stillness window
        if (stillnessSamples.isNotEmpty()) {
            val mean = stillnessSamples.average()
            // Variance / standard deviation from 9.8 m/s^2 (stationary gravity)
            var sumDiffSq = 0.0
            for (sample in stillnessSamples) {
                sumDiffSq += (sample - mean) * (sample - mean)
            }
            val stdDev = sqrt(sumDiffSq / stillnessSamples.size)

            // If the user remains still (standard deviation is low and mean is near gravity), confirm fall!
            val isStationary = stdDev <= stillnessVarianceThreshold && abs(mean - 9.8) <= 4.0

            if (isStationary) {
                val finalPeak = peakGForceRecorded
                resetToMonitoring()
                onFallConfirmed(finalPeak)
                return
            }
        }

        // False alarm / user got back up or was running: reset
        resetToMonitoring()
    }

    @Synchronized
    fun resetToMonitoring() {
        currentState = DetectionState.MONITORING
        peakGForceRecorded = 0.0
        stillnessSamples.clear()
        stillnessTimeoutRunnable?.let {
            mainHandler.removeCallbacks(it)
            stillnessTimeoutRunnable = null
        }
    }
}
