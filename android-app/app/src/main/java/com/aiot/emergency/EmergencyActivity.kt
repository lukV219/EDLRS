package com.aiot.emergency

import android.app.KeyguardManager
import android.app.NotificationManager
import android.content.Context
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.WindowManager
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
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
 */
class EmergencyActivity : AppCompatActivity(), SignalingClient.SignalingListener {

    private lateinit var binding: ActivityEmergencyBinding
    private lateinit var prefs: PreferencesManager

    private var signalingClient: SignalingClient? = null
    private var webRtcClient: WebRtcClient? = null

    private val mainHandler = Handler(Looper.getMainLooper())
    private var isFlashlightOn = false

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
    }

    private fun displayIntentTelemetry() {
        val peakGForce = intent.getDoubleExtra("PEAK_GFORCE", 25.0)
        val lat = intent.getDoubleExtra("LATITUDE", 0.0)
        val lon = intent.getDoubleExtra("LONGITUDE", 0.0)
        val inSafeZone = intent.getBooleanExtra("IN_SAFE_ZONE", false)

        binding.tvHudGForce.text = "Peak Impact: ${"%.1f".format(peakGForce)} m/s²"
        binding.tvHudGps.text = "GPS: ${"%.5f".format(lat)}, ${"%.5f".format(lon)}"
        binding.tvHudSafeZone.text = if (inSafeZone) "Zone: INSIDE SAFE ZONE" else "Zone: OUTSIDE SAFE ZONE"
        binding.tvHudSafeZone.setTextColor(
            getColor(if (inSafeZone) R.color.safe_green else R.color.emergency_red)
        )
    }

    private fun setupLocalControls() {
        binding.btnSwitchCamera.setOnClickListener {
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
        val signalingUrl = prefs.getWsSignalingUrl()
        binding.tvStreamStatus.text = "Connecting to Host: $signalingUrl…"

        signalingClient = SignalingClient(signalingUrl, this)

        webRtcClient = WebRtcClient(
            context = this,
            localRenderer = binding.webrtcVideoView,
            signalingClient = signalingClient!!
        )

        // Start capturing local camera and microphone
        webRtcClient?.startLocalMedia()
        webRtcClient?.createPeerConnection()

        // Connect signaling socket
        signalingClient?.connect()
    }

    // --- SignalingClient.SignalingListener Callbacks ---

    override fun onConnected() {
        mainHandler.post {
            binding.tvStreamStatus.text = getString(R.string.connected_streaming)
            showCommandBanner("Signaling Connected. Initiating WebRTC Stream…")
            // Send Offer to Admin Dashboard
            webRtcClient?.startCallAsCaller()
        }
    }

    override fun onRemoteOfferReceived(sdp: SessionDescription) {
        // Android client is caller, but if dashboard offers, handle it
    }

    override fun onRemoteAnswerReceived(sdp: SessionDescription) {
        mainHandler.post {
            showCommandBanner("Admin Dashboard connected. Live Call Active.")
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

                "CANCEL_EMERGENCY", "END_CALL" -> {
                    showCommandBanner("Remote Command: Emergency Dismissed by Admin")
                    mainHandler.postDelayed({ cancelEmergency() }, 1000L)
                }

                else -> {
                    showCommandBanner("Remote Command: $command")
                }
            }
        }
    }

    override fun onDisconnected() {
        mainHandler.post {
            binding.tvStreamStatus.text = "Signaling disconnected. Retrying..."
        }
    }

    override fun onError(error: String) {
        mainHandler.post {
            binding.tvStreamStatus.text = "Stream error: $error"
            Toast.makeText(this, "Host stream error: $error", Toast.LENGTH_SHORT).show()
        }
    }

    private fun showCommandBanner(message: String) {
        binding.tvRemoteCommandBanner.text = message
        binding.tvRemoteCommandBanner.visibility = View.VISIBLE
        mainHandler.removeCallbacks(hideBannerRunnable)
        mainHandler.postDelayed(hideBannerRunnable, 3500L)
    }

    private val hideBannerRunnable = Runnable {
        binding.tvRemoteCommandBanner.visibility = View.GONE
    }

    private fun cancelEmergency() {
        // Send cancel alert command to signaling so admin dashboard knows
        signalingClient?.sendCommand("CANCEL_EMERGENCY")

        // Dismiss persistent emergency notification
        val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        notificationManager.cancel(SensorMonitorService.EMERGENCY_NOTIFICATION_ID)

        finish()
    }

    override fun onDestroy() {
        webRtcClient?.close()
        signalingClient?.disconnect()
        super.onDestroy()
    }
}
