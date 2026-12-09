package com.aiot.emergency

import android.Manifest
import android.app.KeyguardManager
import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.View
import android.view.WindowManager
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.aiot.emergency.databinding.ActivityEmergencyBinding
import com.aiot.emergency.utils.PreferencesManager
import com.aiot.emergency.webrtc.SignalingClient
import com.aiot.emergency.webrtc.WebRtcClient
import org.webrtc.IceCandidate
import org.webrtc.SessionDescription

/**
 * Emergency Activity launched via Full-Screen Intent.
 * - Displays over Keyguard / Lock Screen (showWhenLocked, turnScreenOn)
 * - Automatically connects WebRTC live 2-way audio & video stream to openSUSE admin dashboard
 * - Listens for and executes remote admin commands (Toggle Torch, Switch Camera, Cancel Alarm)
 * - Guarded against crashes if camera permission was not pre-granted.
 */
class EmergencyActivity : AppCompatActivity(), SignalingClient.SignalingListener {

    private lateinit var binding: ActivityEmergencyBinding
    private lateinit var prefs: PreferencesManager

    private var signalingClient: SignalingClient? = null
    private var webRtcClient: WebRtcClient? = null

    private val mainHandler = Handler(Looper.getMainLooper())
    private var isFlashlightOn = false

    companion object {
        private const val TAG = "EmergencyActivity"
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        unlockAndTurnScreenOn()

        binding = ActivityEmergencyBinding.inflate(layoutInflater)
        setContentView(binding.root)

        prefs = PreferencesManager(this)

        displayIntentTelemetry()
        setupLocalControls()
        initWebRtcAndSignaling()
    }

    /**
     * Wakes screen, turns on display, and allows activity to appear above lock screen.
     */
    private fun unlockAndTurnScreenOn() {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
                setShowWhenLocked(true)
                setTurnScreenOn(true)
                val keyguardManager = getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
                keyguardManager.requestDismissKeyguard(this, null)
            } else {
                @Suppress("DEPRECATION")
                window.addFlags(
                    WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                    WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON or
                    WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON or
                    WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD
                )
            }
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } catch (e: Exception) {
            Log.e(TAG, "Screen wakeup error: ${e.message}")
        }
    }

    private fun displayIntentTelemetry() {
        val peakGForce = intent.getDoubleExtra("PEAK_GFORCE", 25.0)
        val heartRateBpm = intent.getFloatExtra("HEART_RATE_BPM", 0f)
        val lat = intent.getDoubleExtra("LATITUDE", 0.0)
        val lon = intent.getDoubleExtra("LONGITUDE", 0.0)
        val hasGpsFix = intent.getBooleanExtra("HAS_GPS_FIX", lat != 0.0 && lon != 0.0)
        val inSafeZone = intent.getBooleanExtra("IN_SAFE_ZONE", false)
        val safeZoneConfigured = intent.getBooleanExtra("SAFE_ZONE_CONFIGURED", false)

        binding.tvHudGForce.text = "Peak Impact: ${"%.1f".format(peakGForce)} m/s²"
        binding.tvHudHeartRate.text = if (heartRateBpm > 0f) "Heart Rate: ${"%.0f".format(heartRateBpm)} BPM" else "Heart Rate: Synced"
        binding.tvHudGps.text = if (hasGpsFix) "GPS: ${"%.5f".format(lat)}, ${"%.5f".format(lon)}" else "GPS: Acquiring fix…"
        binding.tvHudSafeZone.text = when {
            !safeZoneConfigured -> "Zone: SAFE ZONE NOT SET"
            inSafeZone -> "Zone: INSIDE SAFE ZONE"
            else -> "Zone: OUTSIDE SAFE ZONE"
        }
        binding.tvHudSafeZone.setTextColor(
            ContextCompat.getColor(
                this,
                if (!safeZoneConfigured) R.color.text_muted else if (inSafeZone) R.color.safe_green else R.color.emergency_red
            )
        )
    }

    private fun setupLocalControls() {
        binding.btnSwitchCamera.setOnClickListener {
            if (webRtcClient == null) {
                showCommandBanner("⚠️ Camera not ready")
                return@setOnClickListener
            }
            showCommandBanner("Switching camera…")
            webRtcClient?.switchCamera { isFront ->
                showCommandBanner(if (isFront) "Switched to Front Camera" else "Switched to Rear Camera")
            }
        }

        binding.btnToggleFlash.setOnClickListener {
            toggleFlashlight()
        }

        binding.btnCancelEmergency.setOnClickListener {
            cancelEmergency()
        }
    }

    private fun toggleFlashlight() {
        webRtcClient?.let { client ->
            isFlashlightOn = client.toggleTorch()
            showCommandBanner(if (isFlashlightOn) "🔦 Flashlight ON" else "Flashlight OFF")
        }
    }

    private fun initWebRtcAndSignaling() {
        val hasCamera = ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        val hasAudio = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

        val signalingUrl = prefs.getWsSignalingUrl()
        binding.tvStreamStatus.text = "Connecting to Host: $signalingUrl…"

        signalingClient = SignalingClient(signalingUrl, this)
        signalingClient?.connect()

        if (!hasCamera || !hasAudio) {
            binding.tvStreamStatus.text = "⚠️ Camera/Mic Permission Not Granted on Device"
            showCommandBanner("⚠️ CAMERA PERMISSION NOT GRANTED")
            signalingClient?.sendCommand("STATUS:CAMERA_PERMISSION_NOT_GRANTED")
            return
        }

        try {
            webRtcClient = WebRtcClient(
                context = this,
                localRenderer = binding.webrtcVideoView,
                signalingClient = signalingClient!!
            )

            // Start capturing local camera and microphone
            val mediaStarted = webRtcClient?.startLocalMedia() == true
            if (mediaStarted) {
                webRtcClient?.createPeerConnection()
                signalingClient?.sendCommand("STATUS:CAMERA_CONNECTED")
            } else {
                binding.tvStreamStatus.text = "⚠️ Camera in use or unavailable"
            }
        } catch (e: Exception) {
            Log.e(TAG, "WebRTC initialization error: ${e.message}", e)
            binding.tvStreamStatus.text = "Stream init error: ${e.message}"
        }
    }

    // --- SignalingClient.SignalingListener Callbacks ---

    override fun onConnected() {
        mainHandler.post {
            binding.tvStreamStatus.text = getString(R.string.connected_streaming)
            showCommandBanner("Connected to Host. Streaming Live Video…")
            webRtcClient?.startCallAsCaller()
        }
    }

    override fun onRemoteOfferReceived(sdp: SessionDescription) {}

    override fun onRemoteAnswerReceived(sdp: SessionDescription) {
        mainHandler.post {
            showCommandBanner("Live 2-Way Audio/Video Connected!")
            webRtcClient?.onRemoteAnswerReceived(sdp)
        }
    }

    override fun onRemoteIceCandidateReceived(candidate: IceCandidate) {
        mainHandler.post {
            webRtcClient?.addRemoteIceCandidate(candidate)
        }
    }

    /**
     * Executes remote commands sent by the admin from the openSUSE dashboard!
     */
    override fun onRemoteCommandReceived(command: String) {
        mainHandler.post {
            when (command.uppercase()) {
                "SWITCH_CAMERA" -> {
                    showCommandBanner("Remote Command: Switch Camera")
                    webRtcClient?.switchCamera()
                }

                "TOGGLE_FLASH", "TOGGLE_TORCH" -> {
                    toggleFlashlight()
                }

                "REGENERATE_OFFER", "REQUEST_STREAM" -> {
                    showCommandBanner("Host requested live camera stream…")
                    webRtcClient?.startCallAsCaller()
                }

                "CANCEL_EMERGENCY", "END_CALL" -> {
                    showCommandBanner("Remote Command: Emergency Dismissed by Admin")
                    mainHandler.postDelayed({ cancelEmergency() }, 1000L)
                }

                else -> {
                    showCommandBanner("Remote: $command")
                }
            }
        }
    }

    override fun onDisconnected() {
        mainHandler.post {
            binding.tvStreamStatus.text = "Signaling disconnected. Retrying…"
        }
    }

    override fun onError(error: String) {
        mainHandler.post {
            binding.tvStreamStatus.text = "Stream error: $error"
            Log.w(TAG, "Host stream error: $error")
        }
    }

    private fun showCommandBanner(message: String) {
        // May be invoked from WebRTC camera callbacks; views must be touched on main.
        mainHandler.post {
            binding.tvRemoteCommandBanner.text = message
            binding.tvRemoteCommandBanner.visibility = View.VISIBLE
            mainHandler.removeCallbacks(hideBannerRunnable)
            mainHandler.postDelayed(hideBannerRunnable, 3500L)
        }
    }

    private val hideBannerRunnable = Runnable {
        binding.tvRemoteCommandBanner.visibility = View.GONE
    }

    private fun cancelEmergency() {
        try {
            signalingClient?.sendCommand("CANCEL_EMERGENCY")
            val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            notificationManager.cancel(SensorMonitorService.EMERGENCY_NOTIFICATION_ID)
        } catch (e: Exception) {
            Log.e(TAG, "Cancel error: ${e.message}")
        }
        finish()
    }

    override fun onDestroy() {
        try {
            webRtcClient?.close()
            signalingClient?.disconnect()
        } catch (e: Exception) {
            Log.e(TAG, "Destroy error: ${e.message}")
        }
        super.onDestroy()
    }
}
