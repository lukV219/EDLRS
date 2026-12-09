package com.aiot.emergency.sensor

import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import kotlin.math.abs
import kotlin.math.acos
import kotlin.math.max
import kotlin.math.sqrt
import com.aiot.emergency.utils.PreferencesManager

/**
 * Physical fall-signature detector (v2).
 *
 * Instead of treating any high G-force reading as a fall, the engine builds an
 * evidence packet around an impact:
 *
 *  1. Free-fall phase  - gravity magnitude drops below ~4 m/s² for >= 100 ms
 *                        shortly before the impact.
 *  2. Impact           - peak G, duration above threshold and impulse
 *                        (area of the acceleration excess).
 *  3. Post-impact      - stillness verification for 2 s. Rhythmic/chaotic
 *                        motion (jogging, handling) or a pickup cancels it.
 *  4. Orientation      - change of the gravity vector between the pre-impact
 *                        and post-impact posture.
 *
 * Only a confirmed signature is reported upward; the server then scores these
 * features instead of guessing from a single G-force number.
 */
class FallDetectionEngine(
    private var impactThreshold: Float = PreferencesManager.DEFAULT_GFORCE_THRESHOLD,
    private val onFallConfirmed: (FallFeatures) -> Unit
) {

    enum class DetectionState {
        MONITORING,
        AWAITING_STILLNESS
    }

    data class FallFeatures(
        val impactPeakG: Double,
        val impactDurationMs: Long,
        val impactImpulse: Double,
        val freeFallDetected: Boolean,
        val freeFallMs: Long,
        val postImpactStillness: Boolean,
        val postImpactStdDev: Double,
        val orientationChangeDeg: Double,
        val pickupDetected: Boolean,
        val exerciseCadence: Boolean,
        val timeToStillnessMs: Long
    )

    private data class Sample(
        val magnitude: Double,
        val x: Float,
        val y: Float,
        val z: Float,
        val atMs: Long
    )

    private var currentState = DetectionState.MONITORING

    // Rolling pre-impact history (used for free-fall and orientation).
    private val historyWindowMs = 1500L
    private val history = ArrayList<Sample>(128)

    // Impact bookkeeping.
    private var impactTimestamp: Long = 0L
    private var lastSampleTimestamp: Long = 0L
    private var sampleIntervalMs: Long = 20L
    private var peakGForceRecorded: Double = 0.0
    private var impactDurationMs: Long = 0L
    private var impactImpulse: Double = 0.0
    private var freeFallDetected: Boolean = false
    private var freeFallMs: Long = 0L
    private var preImpactVector: Triple<Double, Double, Double>? = null
    private var postImpactMotionDetected: Boolean = false

    // Cadence history across impacts (jogging/walking guard).
    private val cadenceTimestamps = ArrayDeque<Long>()

    // Stillness sampling window (samples only after the impact transient).
    private val impactWindowMs = 500L
    private val stillnessWindowMs = 2000L
    private val stillnessStartMs = 500L
    private val stillnessStdDevThreshold = 3.0
    private val stillnessMeanTolerance = 4.0
    private val freeFallThresholdG = 4.0
    private val freeFallMinMs = 100L
    private val freeFallMaxMs = 800L
    private val pickupMotionThresholdG = 22.0
    private val pickupStdDevThreshold = 8.0
    private val cadenceWindowMs = 8000L

    private val stillnessSamples = ArrayList<Sample>(192)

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
        val nowMs = SystemClock.elapsedRealtime()
        val magnitude = sqrt((x * x + y * y + z * z).toDouble())
        val sample = Sample(magnitude, x, y, z, nowMs)

        when (currentState) {
            DetectionState.MONITORING -> {
                if (magnitude >= impactThreshold) {
                    beginImpact(sample)
                } else {
                    appendHistory(sample)
                }
            }

            DetectionState.AWAITING_STILLNESS -> {
                val elapsed = nowMs - impactTimestamp
                val dtSec = max(0.0, (nowMs - lastSampleTimestamp).toDouble() / 1000.0)
                lastSampleTimestamp = nowMs
                if (magnitude > peakGForceRecorded) {
                    peakGForceRecorded = magnitude
                }

                if (elapsed <= impactWindowMs) {
                    if (magnitude >= impactThreshold) {
                        impactDurationMs = elapsed + sampleIntervalMs
                    }
                    // Impulse = integral of acceleration above 1g over the impact.
                    impactImpulse += max(0.0, magnitude - 9.8) * dtSec
                } else {
                    stillnessSamples.add(sample)

                    // If the phone is picked up / shaken after the impact, this
                    // is handling or exercise, not an unresponsive fall.
                    if (elapsed > 650L) {
                        if (magnitude > pickupMotionThresholdG) {
                            postImpactMotionDetected = true
                        }
                        if (recentStillnessStdDev() > pickupStdDevThreshold) {
                            postImpactMotionDetected = true
                        }
                    }
                    if (postImpactMotionDetected) {
                        resetToMonitoring()
                        // Re-seed history so the next event still has context.
                        appendHistory(sample)
                    }
                }
            }
        }

        return magnitude
    }

    private fun beginImpact(sample: Sample) {
        currentState = DetectionState.AWAITING_STILLNESS
        impactTimestamp = sample.atMs
        lastSampleTimestamp = sample.atMs
        sampleIntervalMs = estimateSampleInterval()
        peakGForceRecorded = sample.magnitude
        impactDurationMs = sampleIntervalMs
        impactImpulse = 0.0
        postImpactMotionDetected = false
        stillnessSamples.clear()

        preImpactVector = averageVector(history.takeLast(10))
        freeFallDetected = false
        freeFallMs = 0L

        // Detect a contiguous low-gravity run immediately before the impact.
        var firstLow: Sample? = null
        var lastLow: Sample? = null
        for (i in history.indices.reversed()) {
            val previous = history[i]
            if (previous.magnitude < freeFallThresholdG) {
                firstLow = previous
                if (lastLow == null) lastLow = previous
            } else {
                break
            }
        }
        if (firstLow != null && lastLow != null) {
            val duration = lastLow.atMs - firstLow.atMs
            freeFallMs = duration
            freeFallDetected = duration >= freeFallMinMs && duration <= freeFallMaxMs
        }

        recordCadenceImpact(sample.atMs)
        scheduleStillnessCheck()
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

        val elapsed = SystemClock.elapsedRealtime() - impactTimestamp
        val mean: Double
        val stdDev: Double
        if (stillnessSamples.isNotEmpty()) {
            mean = stillnessSamples.sumOf { it.magnitude } / stillnessSamples.size
            var sumDiffSq = 0.0
            for (sample in stillnessSamples) {
                val diff = sample.magnitude - mean
                sumDiffSq += diff * diff
            }
            stdDev = sqrt(sumDiffSq / stillnessSamples.size)
        } else {
            mean = 9.8
            stdDev = Double.MAX_VALUE
        }

        val isStationary = !postImpactMotionDetected &&
                stdDev <= stillnessStdDevThreshold &&
                abs(mean - 9.8) <= stillnessMeanTolerance

        if (isStationary) {
            val orientation = orientationChangeDeg()
            val features = FallFeatures(
                impactPeakG = peakGForceRecorded,
                impactDurationMs = impactDurationMs,
                impactImpulse = impactImpulse,
                freeFallDetected = freeFallDetected,
                freeFallMs = freeFallMs,
                postImpactStillness = true,
                postImpactStdDev = stdDev,
                orientationChangeDeg = orientation,
                pickupDetected = postImpactMotionDetected,
                exerciseCadence = isRhythmicCadence(),
                timeToStillnessMs = elapsed
            )
            resetToMonitoring()
            onFallConfirmed(features)
            return
        }

        // False alarm / user got back up / running: reset.
        resetToMonitoring()
    }

    private fun orientationChangeDeg(): Double {
        val pre = preImpactVector ?: return 0.0
        val post = averageVector(stillnessSamples.takeLast(12)) ?: return 0.0
        val dot = pre.first * post.first + pre.second * post.second + pre.third * post.third
        val clamped = dot.coerceIn(-1.0, 1.0)
        return Math.toDegrees(acos(clamped))
    }

    private fun averageVector(samples: List<Sample>): Triple<Double, Double, Double>? {
        if (samples.isEmpty()) return null
        var sx = 0.0
        var sy = 0.0
        var sz = 0.0
        for (sample in samples) {
            sx += sample.x
            sy += sample.y
            sz += sample.z
        }
        val n = samples.size.toDouble()
        val x = sx / n
        val y = sy / n
        val z = sz / n
        val length = sqrt(x * x + y * y + z * z)
        if (length < 1e-6) return null
        return Triple(x / length, y / length, z / length)
    }

    private fun recentStillnessStdDev(): Double {
        if (stillnessSamples.size < 4) return 0.0
        val recent = stillnessSamples.takeLast(minOf(25, stillnessSamples.size))
        val mean = recent.sumOf { it.magnitude } / recent.size
        var sumDiffSq = 0.0
        for (sample in recent) {
            val diff = sample.magnitude - mean
            sumDiffSq += diff * diff
        }
        return sqrt(sumDiffSq / recent.size)
    }

    private fun appendHistory(sample: Sample) {
        history.add(sample)
        val cutoff = sample.atMs - historyWindowMs
        while (history.isNotEmpty() && history[0].atMs < cutoff) {
            history.removeAt(0)
        }
        if (history.size > 160) {
            history.removeAt(0)
        }
    }

    private fun recordCadenceImpact(nowMs: Long) {
        cadenceTimestamps.addLast(nowMs)
        while (cadenceTimestamps.isNotEmpty() && nowMs - cadenceTimestamps.first() > cadenceWindowMs) {
            cadenceTimestamps.removeFirst()
        }
    }

    private fun estimateSampleInterval(): Long {
        if (history.size < 2) return 20L
        val intervals = history.takeLast(10)
            .zipWithNext { a, b -> b.atMs - a.atMs }
            .filter { it > 0 }
            .sorted()
        if (intervals.isEmpty()) return 20L
        return intervals[intervals.size / 2].coerceIn(5L, 100L)
    }

    private fun isRhythmicCadence(): Boolean {
        if (cadenceTimestamps.size < 4) return false
        val timestamps = cadenceTimestamps.toList()
        val intervals = timestamps.zipWithNext { a, b -> b - a }
            .filter { it > 0 }
            .sorted()
        if (intervals.isEmpty()) return false
        val median = intervals[intervals.size / 2]
        return median in 250L..2000L
    }

    @Synchronized
    fun resetToMonitoring() {
        currentState = DetectionState.MONITORING
        peakGForceRecorded = 0.0
        impactDurationMs = 0L
        impactImpulse = 0.0
        freeFallDetected = false
        freeFallMs = 0L
        postImpactMotionDetected = false
        preImpactVector = null
        stillnessSamples.clear()
        stillnessTimeoutRunnable?.let {
            mainHandler.removeCallbacks(it)
            stillnessTimeoutRunnable = null
        }
    }
}
