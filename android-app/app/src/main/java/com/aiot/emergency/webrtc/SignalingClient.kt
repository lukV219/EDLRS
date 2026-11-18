package com.aiot.emergency.webrtc

import android.util.Log
import com.google.gson.Gson
import com.google.gson.JsonObject
import okhttp3.*
import org.webrtc.IceCandidate
import org.webrtc.SessionDescription

/**
 * WebSocket-based WebRTC signaling client communicating with openSUSE FastAPI backend.
 */
class SignalingClient(
    private val serverUrl: String,
    private val listener: SignalingListener
) {

    interface SignalingListener {
        fun onConnected()
        fun onRemoteOfferReceived(sdp: SessionDescription)
        fun onRemoteAnswerReceived(sdp: SessionDescription)
        fun onRemoteIceCandidateReceived(candidate: IceCandidate)
        fun onRemoteCommandReceived(command: String)
        fun onDisconnected()
        fun onError(error: String)
    }

    private val gson = Gson()
    private val client = OkHttpClient.Builder().build()
    private var webSocket: WebSocket? = null

    companion object {
        private const val TAG = "SignalingClient"
    }

    fun connect() {
        val request = Request.Builder().url(serverUrl).build()
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(ws: WebSocket, response: Response) {
                Log.d(TAG, "Signaling WebSocket connected to: $serverUrl")
                listener.onConnected()
            }

            override fun onMessage(ws: WebSocket, text: String) {
                handleIncomingMessage(text)
            }

            override fun onClosing(ws: WebSocket, code: Int, reason: String) {
                ws.close(1000, null)
                listener.onDisconnected()
            }

            override fun onFailure(ws: WebSocket, t: Throwable, response: Response?) {
                Log.e(TAG, "Signaling failure: ${t.message}", t)
                listener.onError(t.message ?: "WebSocket connection failed")
            }
        })
    }

    private fun handleIncomingMessage(text: String) {
        try {
            val json = gson.fromJson(text, JsonObject::class.java)
            val type = json.get("type")?.asString ?: return

            when (type) {
                "offer" -> {
                    val sdp = json.get("sdp").asString
                    val description = SessionDescription(SessionDescription.Type.OFFER, sdp)
                    listener.onRemoteOfferReceived(description)
                }

                "answer" -> {
                    val sdp = json.get("sdp").asString
                    val description = SessionDescription(SessionDescription.Type.ANSWER, sdp)
                    listener.onRemoteAnswerReceived(description)
                }

                "candidate" -> {
                    val sdpMid = json.get("sdpMid")?.asString ?: "0"
                    val sdpMLineIndex = json.get("sdpMLineIndex")?.asInt ?: 0
                    val candidateStr = json.get("candidate").asString
                    val iceCandidate = IceCandidate(sdpMid, sdpMLineIndex, candidateStr)
                    listener.onRemoteIceCandidateReceived(iceCandidate)
                }

                "command" -> {
                    val action = json.get("action")?.asString ?: ""
                    listener.onRemoteCommandReceived(action)
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Error parsing signaling message: ${e.message}", e)
        }
    }

    fun sendOffer(sdp: SessionDescription) {
        val json = JsonObject().apply {
            addProperty("type", "offer")
            addProperty("sdp", sdp.description)
        }
        send(json.toString())
    }

    fun sendAnswer(sdp: SessionDescription) {
        val json = JsonObject().apply {
            addProperty("type", "answer")
            addProperty("sdp", sdp.description)
        }
        send(json.toString())
    }

    fun sendIceCandidate(candidate: IceCandidate) {
        val json = JsonObject().apply {
            addProperty("type", "candidate")
            addProperty("candidate", candidate.sdp)
            addProperty("sdpMid", candidate.sdpMid)
            addProperty("sdpMLineIndex", candidate.sdpMLineIndex)
        }
        send(json.toString())
    }

    fun sendCommand(action: String) {
        val json = JsonObject().apply {
            addProperty("type", "command")
            addProperty("action", action)
        }
        send(json.toString())
    }

    private fun send(message: String) {
        webSocket?.send(message)
    }

    fun disconnect() {
        webSocket?.close(1000, "Normal closure")
        webSocket = null
    }
}
