package com.aiot.emergency.webrtc

import android.content.Context
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.os.Handler
import android.os.Looper
import android.util.Log
import org.webrtc.*

/**
 * Handles WebRTC PeerConnection, Camera2 video capturing, two-way audio streaming,
 * and remote hardware controls (camera switch & flashlight torch).
 * Hardened with defensive guards against Double-Init, Camera-in-Use, and hardware encoder failures.
 */
class WebRtcClient(
    private val context: Context,
    private val localRenderer: SurfaceViewRenderer,
    private val signalingClient: SignalingClient
) {

    private val eglBase: EglBase = EglBase.create()
    private var peerConnectionFactory: PeerConnectionFactory? = null
    private var peerConnection: PeerConnection? = null

    private var videoCapturer: CameraVideoCapturer? = null
    private var surfaceTextureHelper: SurfaceTextureHelper? = null
    private var localVideoSource: VideoSource? = null
    private var localVideoTrack: VideoTrack? = null

    private var localAudioSource: AudioSource? = null
    private var localAudioTrack: AudioTrack? = null

    private var isTorchOn = false
    private var isRendererInitialized = false
    private var currentCameraId: String? = null
    private val cameraManager = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager

    // WebRTC invokes camera-switch callbacks on its camera thread; UI work must be
    // bounced back to the main thread or Android throws CalledFromWrongThreadException.
    private val mainHandler = Handler(Looper.getMainLooper())

    @Volatile
    private var isClosed = false

    companion object {
        private const val TAG = "WebRtcClient"
        private const val VIDEO_WIDTH = 640
        private const val VIDEO_HEIGHT = 480
        private const val VIDEO_FPS = 30
    }

    init {
        initEglAndRenderer()
        initPeerConnectionFactory()
        configureAudioSettings()
    }

    private fun initEglAndRenderer() {
        if (!isRendererInitialized) {
            try {
                localRenderer.init(eglBase.eglBaseContext, null)
                localRenderer.setEnableHardwareScaler(true)
                localRenderer.setMirror(false)
                isRendererInitialized = true
                Log.d(TAG, "SurfaceViewRenderer initialized successfully.")
            } catch (e: Exception) {
                Log.w(TAG, "Renderer initialization skipped/already active: ${e.message}")
            }
        }
    }

    private fun configureAudioSettings() {
        try {
            audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
            audioManager.isSpeakerphoneOn = true
        } catch (e: Exception) {
            Log.w(TAG, "Audio manager configuration warning: ${e.message}")
        }
    }

    private fun initPeerConnectionFactory() {
        try {
            val initializationOptions = PeerConnectionFactory.InitializationOptions.builder(context)
                .setEnableInternalTracer(true)
                .createInitializationOptions()
            PeerConnectionFactory.initialize(initializationOptions)

            val encoderFactory = DefaultVideoEncoderFactory(eglBase.eglBaseContext, true, true)
            val decoderFactory = DefaultVideoDecoderFactory(eglBase.eglBaseContext)

            peerConnectionFactory = PeerConnectionFactory.builder()
                .setVideoEncoderFactory(encoderFactory)
                .setVideoDecoderFactory(decoderFactory)
                .setOptions(PeerConnectionFactory.Options())
                .createPeerConnectionFactory()
        } catch (e: Exception) {
            Log.e(TAG, "Error initializing PeerConnectionFactory: ${e.message}", e)
        }
    }

    fun startLocalMedia(): Boolean {
        val factory = peerConnectionFactory ?: return false

        try {
            // Setup Video Track
            surfaceTextureHelper = SurfaceTextureHelper.create("CaptureThread", eglBase.eglBaseContext)
            videoCapturer = createCameraCapturer()
            if (videoCapturer != null) {
                localVideoSource = factory.createVideoSource(videoCapturer!!.isScreencast)
                videoCapturer?.initialize(surfaceTextureHelper, context, localVideoSource!!.capturerObserver)
                videoCapturer?.startCapture(VIDEO_WIDTH, VIDEO_HEIGHT, VIDEO_FPS)

                localVideoTrack = factory.createVideoTrack("ARDAMSv0", localVideoSource)
                localVideoTrack?.addSink(localRenderer)
                Log.d(TAG, "Local video track attached to renderer.")
            } else {
                Log.w(TAG, "No valid Camera2 capturer created (permission or device unavailable).")
                return false
            }

            // Setup Audio Track
            val audioConstraints = MediaConstraints().apply {
                mandatory.add(MediaConstraints.KeyValuePair("googEchoCancellation", "true"))
                mandatory.add(MediaConstraints.KeyValuePair("googAutoGainControl", "true"))
                mandatory.add(MediaConstraints.KeyValuePair("googHighpassFilter", "true"))
                mandatory.add(MediaConstraints.KeyValuePair("googNoiseSuppression", "true"))
            }
            localAudioSource = factory.createAudioSource(audioConstraints)
            localAudioTrack = factory.createAudioTrack("ARDAMSa0", localAudioSource)
            return true
        } catch (e: Exception) {
            Log.e(TAG, "startLocalMedia failed: ${e.message}", e)
            return false
        }
    }

    private fun createCameraCapturer(): CameraVideoCapturer? {
        try {
            val enumerator = Camera2Enumerator(context)
            val deviceNames = enumerator.deviceNames

            // Prefer back camera for scene overview; fall back to front
            for (deviceName in deviceNames) {
                if (enumerator.isBackFacing(deviceName)) {
                    currentCameraId = deviceName
                    return enumerator.createCapturer(deviceName, null)
                }
            }
            for (deviceName in deviceNames) {
                if (enumerator.isFrontFacing(deviceName)) {
                    currentCameraId = deviceName
                    return enumerator.createCapturer(deviceName, null)
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to enumerate Camera2 devices: ${e.message}", e)
        }
        return null
    }

    fun createPeerConnection() {
        val rtcConfig = PeerConnection.RTCConfiguration(
            listOf(
                PeerConnection.IceServer.builder("stun:stun.l.google.com:19302").createIceServer()
            )
        ).apply {
            sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            continualGatheringPolicy = PeerConnection.ContinualGatheringPolicy.GATHER_CONTINUALLY
        }

        peerConnection = peerConnectionFactory?.createPeerConnection(rtcConfig, object : PeerConnection.Observer {
            override fun onIceCandidate(candidate: IceCandidate) {
                signalingClient.sendIceCandidate(candidate)
            }

            override fun onIceCandidatesRemoved(candidates: Array<out IceCandidate>?) {}

            override fun onSignalingChange(state: PeerConnection.SignalingState?) {
                Log.d(TAG, "SignalingState changed: $state")
            }

            override fun onIceConnectionChange(state: PeerConnection.IceConnectionState?) {
                Log.d(TAG, "IceConnectionState changed: $state")
            }

            override fun onIceConnectionReceivingChange(receiving: Boolean) {}

            override fun onIceGatheringChange(state: PeerConnection.IceGatheringState?) {}

            override fun onAddStream(stream: MediaStream?) {}

            override fun onRemoveStream(stream: MediaStream?) {}

            override fun onDataChannel(channel: DataChannel?) {}

            override fun onRenegotiationNeeded() {
                Log.d(TAG, "WebRTC RenegotiationNeeded")
            }

            override fun onTrack(transceiver: RtpTransceiver?) {
                Log.d(TAG, "Remote track received: ${transceiver?.receiver?.track()?.kind()}")
            }
        })

        // Add local tracks to PeerConnection
        try {
            localVideoTrack?.let { peerConnection?.addTrack(it, listOf("ARDAMS")) }
            localAudioTrack?.let { peerConnection?.addTrack(it, listOf("ARDAMS")) }
        } catch (e: Exception) {
            Log.e(TAG, "Error adding tracks to PeerConnection: ${e.message}", e)
        }
    }

    fun startCallAsCaller() {
        val constraints = MediaConstraints().apply {
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveVideo", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveAudio", "true"))
        }

        peerConnection?.createOffer(object : SdpObserver {
            override fun onCreateSuccess(sdp: SessionDescription) {
                peerConnection?.setLocalDescription(object : SdpObserver {
                    override fun onCreateSuccess(p0: SessionDescription?) {}
                    override fun onSetSuccess() {
                        Log.d(TAG, "Local description set. Sending offer to openSUSE host.")
                        signalingClient.sendOffer(sdp)
                    }
                    override fun onCreateFailure(p0: String?) {}
                    override fun onSetFailure(error: String?) {
                        Log.e(TAG, "setLocalDescription failure: $error")
                    }
                }, sdp)
            }

            override fun onSetSuccess() {}
            override fun onCreateFailure(error: String?) {
                Log.e(TAG, "createOffer failure: $error")
            }
            override fun onSetFailure(error: String?) {}
        }, constraints)
    }

    fun onRemoteAnswerReceived(sdp: SessionDescription) {
        peerConnection?.setRemoteDescription(object : SdpObserver {
            override fun onCreateSuccess(p0: SessionDescription?) {}
            override fun onSetSuccess() {
                Log.d(TAG, "Remote answer set successfully. Stream active!")
            }
            override fun onCreateFailure(p0: String?) {}
            override fun onSetFailure(error: String?) {
                Log.e(TAG, "setRemoteDescription failure: $error")
            }
        }, sdp)
    }

    fun addRemoteIceCandidate(candidate: IceCandidate) {
        peerConnection?.addIceCandidate(candidate)
    }

    fun switchCamera(onComplete: ((isFront: Boolean) -> Unit)? = null) {
        val capturer = videoCapturer
        if (capturer == null) {
            Log.w(TAG, "Camera switch ignored: no active video capturer")
            return
        }

        try {
            capturer.switchCamera(object : CameraVideoCapturer.CameraSwitchHandler {
                override fun onCameraSwitchDone(isFrontCamera: Boolean) {
                    Log.d(TAG, "Camera switched. Front facing: $isFrontCamera")
                    // This callback arrives on WebRTC's camera thread. Mirroring the
                    // renderer and running caller UI code must happen on the main thread.
                    mainHandler.post {
                        if (!isClosed) {
                            localRenderer.setMirror(isFrontCamera)
                            onComplete?.invoke(isFrontCamera)
                        }
                    }
                }

                override fun onCameraSwitchError(errorDescription: String?) {
                    Log.e(TAG, "Camera switch error: $errorDescription")
                }
            })
        } catch (e: Exception) {
            // Some devices throw if a switch is requested while the session is
            // still changing cameras; never let that take down the emergency UI.
            Log.e(TAG, "switchCamera failed: ${e.message}", e)
        }
    }

    fun toggleTorch(): Boolean {
        try {
            for (id in cameraManager.cameraIdList) {
                val characteristics = cameraManager.getCameraCharacteristics(id)
                val hasFlash = characteristics.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
                val isBack = characteristics.get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK

                if (hasFlash && isBack) {
                    isTorchOn = !isTorchOn
                    cameraManager.setTorchMode(id, isTorchOn)
                    Log.d(TAG, "Flashlight torch set to: $isTorchOn")
                    return isTorchOn
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "Flashlight toggle safely caught (camera session in use): ${e.message}")
        }
        return false
    }

    fun close() {
        isClosed = true
        try {
            if (isTorchOn) {
                toggleTorch()
            }
            videoCapturer?.stopCapture()
            videoCapturer?.dispose()
            videoCapturer = null

            surfaceTextureHelper?.dispose()
            surfaceTextureHelper = null

            localVideoTrack?.dispose()
            localVideoTrack = null

            localAudioTrack?.dispose()
            localAudioTrack = null

            peerConnection?.close()
            peerConnection?.dispose()
            peerConnection = null

            peerConnectionFactory?.dispose()
            peerConnectionFactory = null

            if (isRendererInitialized) {
                localRenderer.release()
                isRendererInitialized = false
            }
            eglBase.release()

            audioManager.mode = AudioManager.MODE_NORMAL
            audioManager.isSpeakerphoneOn = false
        } catch (e: Exception) {
            Log.e(TAG, "Error disposing WebRTC client: ${e.message}", e)
        }
    }
}
