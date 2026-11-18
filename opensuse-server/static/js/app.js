/**
 * app.js - Admin Web Dashboard interactive logic.
 * Handles:
 * 1. WebSockets for telemetry & decision stream
 * 2. WebRTC PeerConnection for 2-way live video/audio with Android client
 * 3. Real-time Chart.js accelerometer graphs
 * 4. Leaflet.js interactive GPS geofence map
 * 5. Web Audio API synthesized alarm siren
 * 6. Remote commands dispatch (Torch, Camera Switch, Cancel)
 */

// Global State
let dashboardWs = null;
let signalingWs = null;
let peerConnection = null;
let localAdminStream = null;
let isEmergencyActive = false;
let isSirenMuted = false;
let audioContext = null;
let sirenOscillator = null;

// Telemetry & Map Coordinates
let currentDeviceLat = 37.7749;
let currentDeviceLon = -122.4194;
let safeZoneLat = 37.7749;
let safeZoneLon = -122.4194;
let safeZoneRadius = 100;

// Chart.js instance
let accelChart = null;
const MAX_CHART_SAMPLES = 50;
const chartLabels = Array(MAX_CHART_SAMPLES).fill('');
const gForceData = Array(MAX_CHART_SAMPLES).fill(9.8);
const accelXData = Array(MAX_CHART_SAMPLES).fill(0.0);
const accelYData = Array(MAX_CHART_SAMPLES).fill(0.0);
const accelZData = Array(MAX_CHART_SAMPLES).fill(9.8);

// Leaflet Map Elements
let map = null;
let deviceMarker = null;
let safeZoneCircle = null;

document.addEventListener('DOMContentLoaded', () => {
    initChart();
    initMap();
    initWebSockets();
    initControls();
    loadPastDecisions();
});

// ---------------- 1. Chart.js Initialization ----------------

function initChart() {
    const ctx = document.getElementById('accelerometerChart').getContext('2d');
    accelChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: chartLabels,
            datasets: [
                {
                    label: 'Total G-Force (m/s²)',
                    data: gForceData,
                    borderColor: '#00e5ff',
                    backgroundColor: 'rgba(0, 229, 255, 0.08)',
                    borderWidth: 2,
                    fill: true,
                    tension: 0.3,
                    pointRadius: 0
                },
                {
                    label: 'Impact Threshold (25 m/s²)',
                    data: Array(MAX_CHART_SAMPLES).fill(25.0),
                    borderColor: '#ff1744',
                    borderWidth: 1.5,
                    borderDash: [5, 5],
                    pointRadius: 0,
                    fill: false
                },
                {
                    label: 'X (Lateral)',
                    data: accelXData,
                    borderColor: '#94a3b8',
                    borderWidth: 1,
                    pointRadius: 0,
                    hidden: true
                },
                {
                    label: 'Y (Longitudinal)',
                    data: accelYData,
                    borderColor: '#ffd600',
                    borderWidth: 1,
                    pointRadius: 0,
                    hidden: true
                },
                {
                    label: 'Z (Vertical)',
                    data: accelZData,
                    borderColor: '#00e676',
                    borderWidth: 1,
                    pointRadius: 0,
                    hidden: true
                }
            ]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            scales: {
                y: {
                    min: 0,
                    max: 45,
                    grid: { color: 'rgba(35, 49, 80, 0.4)' },
                    ticks: { color: '#64748b', font: { family: 'JetBrains Mono' } }
                },
                x: {
                    display: false
                }
            },
            plugins: {
                legend: {
                    labels: { color: '#94a3b8', font: { size: 10 } }
                }
            }
        }
    });
}

function updateChart(g, x, y, z) {
    gForceData.shift();
    gForceData.push(g);

    accelXData.shift();
    accelXData.push(x);

    accelYData.shift();
    accelYData.push(y);

    accelZData.shift();
    accelZData.push(z);

    accelChart.update('none');
}

// ---------------- 2. Leaflet Map Initialization ----------------

function initMap() {
    map = L.map('map', {
        zoomControl: true,
        attributionControl: false
    }).setView([safeZoneLat, safeZoneLon], 16);

    L.tileLayer('https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png', {
        maxZoom: 19
    }).addTo(map);

    // Green Safe Zone Geofence circle
    safeZoneCircle = L.circle([safeZoneLat, safeZoneLon], {
        color: '#00e676',
        fillColor: '#00e676',
        fillOpacity: 0.15,
        radius: safeZoneRadius
    }).addTo(map).bindPopup("Safe Zone (Campus / Home)");

    // Device Marker
    const deviceIcon = L.divIcon({
        className: 'custom-map-pin',
        html: `<div style="background-color:#00e5ff; width:16px; height:16px; border-radius:50%; border:2px solid #fff; box-shadow:0 0 10px #00e5ff;"></div>`,
        iconSize: [16, 16],
        iconAnchor: [8, 8]
    });

    deviceMarker = L.marker([currentDeviceLat, currentDeviceLon], { icon: deviceIcon }).addTo(map)
        .bindPopup("Android Client Device");
}

function updateMap(lat, lon, inSafeZone) {
    if (!lat || !lon || (lat === 0 && lon === 0)) return;
    currentDeviceLat = lat;
    currentDeviceLon = lon;

    deviceMarker.setLatLng([lat, lon]);

    const pinColor = inSafeZone ? '#00e676' : '#ff1744';
    const pinHtml = `<div style="background-color:${pinColor}; width:16px; height:16px; border-radius:50%; border:2px solid #fff; box-shadow:0 0 10px ${pinColor};"></div>`;
    deviceMarker.setIcon(L.divIcon({
        className: 'custom-map-pin',
        html: pinHtml,
        iconSize: [16, 16],
        iconAnchor: [8, 8]
    }));

    // Update zone badge
    const zoneBadge = document.getElementById('zoneBadge');
    if (inSafeZone) {
        zoneBadge.className = 'zone-badge safe';
        zoneBadge.innerText = 'ZONE: SAFE (CAMPUS/HOME)';
    } else {
        zoneBadge.className = 'zone-badge outside';
        zoneBadge.innerText = 'ZONE: OUTSIDE SAFE ZONE';
    }
}

// ---------------- 3. WebSockets (Telemetry & WebRTC Signaling) ----------------

function initWebSockets() {
    const loc = window.location;
    const wsProto = loc.protocol === 'https:' ? 'wss:' : 'ws:';
    
    // Connect Dashboard telemetry feed
    const dashboardUrl = `${wsProto}//${loc.host}/ws/dashboard`;
    dashboardWs = new WebSocket(dashboardUrl);

    dashboardWs.onopen = () => {
        console.log("Connected to dashboard WebSocket");
    };

    dashboardWs.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        handleDashboardMessage(msg);
    };

    dashboardWs.onclose = () => {
        setTimeout(initWebSockets, 3000);
    };

    // Connect WebRTC signaling feed
    const signalingUrl = `${wsProto}//${loc.host}/ws/signaling?peer=dashboard`;
    signalingWs = new WebSocket(signalingUrl);

    signalingWs.onopen = () => {
        console.log("Connected to WebRTC signaling WebSocket");
    };

    signalingWs.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        handleSignalingMessage(msg);
    };

    signalingWs.onclose = () => {
        setTimeout(initWebSockets, 3000);
    };
}

function handleDashboardMessage(msg) {
    if (msg.type === "LIVE_TELEMETRY" || msg.type === "INITIAL_STATE") {
        const t = msg.telemetry || {};
        const d = msg.decision || {};

        // Update Android connection indicator
        document.getElementById('androidDot').className = 'status-dot green';
        document.getElementById('androidStatusText').innerText = `ANDROID CLIENT: CONNECTED (${t.device_id || 'Client'})`;

        // Update Telemetry Display
        const gForce = t.g_force || 9.8;
        document.getElementById('chipGForce').innerText = `${gForce.toFixed(1)} m/s²`;
        document.getElementById('valX').innerText = (t.accel_x || 0).toFixed(2);
        document.getElementById('valY').innerText = (t.accel_y || 0).toFixed(2);
        document.getElementById('valZ').innerText = (t.accel_z || 0).toFixed(2);

        updateChart(gForce, t.accel_x || 0, t.accel_y || 0, t.accel_z || 0);

        if (t.latitude && t.longitude) {
            updateMap(t.latitude, t.longitude, t.in_safe_zone);
            if (t.distance_to_safe_zone_m !== undefined) {
                document.getElementById('distanceDisplay').innerText = `Distance: ${Math.round(t.distance_to_safe_zone_m)} m`;
            }
        }

        // Process AI Decision
        if (d && d.state) {
            handleAgentDecision(d);
        }
    }
}

function handleAgentDecision(d) {
    const badge = document.getElementById('emergencyBadge');
    const stateText = document.getElementById('emergencyStateText');

    if (d.state === "TRUE_EMERGENCY") {
        isEmergencyActive = true;
        badge.className = 'status-indicator-badge emergency-state-badge active-emergency';
        stateText.innerText = `🚨 CRITICAL EMERGENCY (CONF: ${(d.confidence * 100).toFixed(0)}%)`;

        document.getElementById('valPeakG').innerText = `${d.g_force.toFixed(1)} m/s²`;
        document.getElementById('hudGForce').innerText = `Impact: ${d.g_force.toFixed(1)} m/s²`;
        document.getElementById('hudLocation').innerText = `GPS: ${d.latitude.toFixed(4)}, ${d.longitude.toFixed(4)}`;

        // Expand/Highlight WebRTC video card & play siren
        document.getElementById('webrtcCallCard').classList.add('alarm-active');
        playEmergencySiren();

        // Prepend to Decision Audit Table
        appendDecisionRow(d);

    } else if (d.action === "WITHHELD_SAFE_ZONE") {
        badge.className = 'status-indicator-badge emergency-state-badge';
        stateText.innerText = `STATE: SAFE ZONE SUPPRESSION`;
        appendDecisionRow(d);

    } else {
        if (!isEmergencyActive) {
            badge.className = 'status-indicator-badge emergency-state-badge';
            stateText.innerText = `STATE: MONITORING`;
        }
    }
}

function appendDecisionRow(d) {
    const tbody = document.getElementById('decisionTableBody');
    const tr = document.createElement('tr');

    let badgeClass = 'badge-normal';
    if (d.state === 'TRUE_EMERGENCY') badgeClass = 'badge-emergency';
    else if (d.action === 'WITHHELD_SAFE_ZONE') badgeClass = 'badge-withheld';

    const timeStr = d.timestamp ? d.timestamp.split('T')[1].substring(0, 8) : new Date().toLocaleTimeString();

    tr.innerHTML = `
        <td>${timeStr}</td>
        <td><span class="badge ${badgeClass}">${d.state}</span></td>
        <td><strong>${(d.confidence * 100).toFixed(0)}%</strong></td>
        <td>${d.g_force.toFixed(1)} m/s²</td>
        <td>${d.in_safe_zone ? '<span style="color:#00e676">INSIDE</span>' : '<span style="color:#ff1744">OUTSIDE</span>'}</td>
        <td>${d.reasoning}</td>
    `;

    tbody.insertBefore(tr, tbody.firstChild);

    // Keep table to 40 entries
    if (tbody.children.length > 40) {
        tbody.removeChild(tbody.lastChild);
    }
}

async function loadPastDecisions() {
    try {
        const res = await fetch('/api/decisions');
        const decisions = await res.json();
        const tbody = document.getElementById('decisionTableBody');
        tbody.innerHTML = '';
        decisions.forEach(d => appendDecisionRow(d));
    } catch (e) {
        console.error("Failed to load decisions history:", e);
    }
}

// ---------------- 4. WebRTC Live 2-Way Audio/Video Streaming ----------------

async function handleSignalingMessage(msg) {
    console.log("Signaling message received:", msg.type);

    if (msg.type === "offer") {
        // Android client initiated emergency call!
        await acceptIncomingCall(msg.sdp);
    } else if (msg.type === "candidate") {
        if (peerConnection && msg.candidate) {
            try {
                await peerConnection.addIceCandidate(new RTCIceCandidate({
                    candidate: msg.candidate,
                    sdpMid: msg.sdpMid,
                    sdpMLineIndex: msg.sdpMLineIndex
                }));
            } catch (err) {
                console.error("Error adding remote ICE candidate:", err);
            }
        }
    } else if (msg.type === "command" && msg.action === "CANCEL_EMERGENCY") {
        endEmergencyCall();
    }
}

async function acceptIncomingCall(remoteOfferSdp) {
    console.log("Accepting incoming WebRTC emergency call from Android client...");

    // Show video elements
    document.getElementById('noStreamPlaceholder').style.display = 'none';
    const video = document.getElementById('remoteVideo');
    video.style.display = 'block';
    document.getElementById('videoHud').style.display = 'flex';

    // Create RTCPeerConnection
    const config = {
        iceServers: [{ urls: 'stun:stun.l.google.com:19302' }]
    };
    peerConnection = new RTCPeerConnection(config);

    // Handle remote track (video/audio from phone)
    peerConnection.ontrack = (event) => {
        console.log("Remote WebRTC track received:", event.track.kind);
        if (event.streams && event.streams[0]) {
            video.srcObject = event.streams[0];
        }
    };

    // Handle ICE candidates
    peerConnection.onicecandidate = (event) => {
        if (event.candidate && signalingWs) {
            signalingWs.send(JSON.stringify({
                type: 'candidate',
                candidate: event.candidate.candidate,
                sdpMid: event.candidate.sdpMid,
                sdpMLineIndex: event.candidate.sdpMLineIndex
            }));
        }
    };

    // Capture Admin local microphone for 2-way talkback
    try {
        localAdminStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
        localAdminStream.getTracks().forEach(track => {
            peerConnection.addTrack(track, localAdminStream);
        });
        console.log("Admin 2-way talkback microphone track attached.");
    } catch (micErr) {
        console.warn("Could not acquire admin microphone (audio talkback disabled):", micErr);
    }

    // Set remote offer & create answer
    await peerConnection.setRemoteDescription(new RTCSessionDescription({
        type: 'offer',
        sdp: remoteOfferSdp
    }));

    const answer = await peerConnection.createAnswer();
    await peerConnection.setLocalDescription(answer);

    // Send answer back to Android client
    signalingWs.send(JSON.stringify({
        type: 'answer',
        sdp: answer.sdp
    }));
}

function sendRemoteCommand(action) {
    if (signalingWs && signalingWs.readyState === WebSocket.OPEN) {
        signalingWs.send(JSON.stringify({
            type: 'command',
            action: action
        }));
        console.log("Dispatched remote command to Android:", action);
    } else {
        // Fallback to REST API
        fetch('/api/command', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action: action })
        });
    }
}

function endEmergencyCall() {
    isEmergencyActive = false;
    stopEmergencySiren();

    if (peerConnection) {
        peerConnection.close();
        peerConnection = null;
    }
    if (localAdminStream) {
        localAdminStream.getTracks().forEach(t => t.stop());
        localAdminStream = null;
    }

    document.getElementById('remoteVideo').style.display = 'none';
    document.getElementById('videoHud').style.display = 'none';
    document.getElementById('noStreamPlaceholder').style.display = 'flex';
    document.getElementById('webrtcCallCard').classList.remove('alarm-active');
    document.getElementById('emergencyBadge').className = 'status-indicator-badge emergency-state-badge';
    document.getElementById('emergencyStateText').innerText = 'STATE: MONITORING';
}

// ---------------- 5. Synthesized Emergency Audio Siren ----------------

function playEmergencySiren() {
    if (isSirenMuted) return;
    try {
        if (!audioContext) {
            audioContext = new (window.AudioContext || window.webkitAudioContext)();
        }
        if (sirenOscillator) return;

        sirenOscillator = audioContext.createOscillator();
        const gainNode = audioContext.createGain();

        sirenOscillator.type = 'sawtooth';
        gainNode.gain.setValueAtTime(0.2, audioContext.currentTime);

        // Modulate frequency between 700Hz and 1200Hz
        const now = audioContext.currentTime;
        sirenOscillator.frequency.setValueAtTime(700, now);
        for (let i = 0; i < 20; i++) {
            sirenOscillator.frequency.exponentialRampToValueAtTime(1200, now + (i * 0.8) + 0.4);
            sirenOscillator.frequency.exponentialRampToValueAtTime(700, now + (i * 0.8) + 0.8);
        }

        sirenOscillator.connect(gainNode);
        gainNode.connect(audioContext.destination);
        sirenOscillator.start();
    } catch (e) {
        console.warn("Audio siren error:", e);
    }
}

function stopEmergencySiren() {
    if (sirenOscillator) {
        try {
            sirenOscillator.stop();
            sirenOscillator.disconnect();
        } catch (e) {}
        sirenOscillator = null;
    }
}

// ---------------- 6. Controls & Simulation Handlers ----------------

function initControls() {
    // Admin WebRTC Remote Command Buttons
    document.getElementById('btnSwitchCamera').addEventListener('click', () => {
        sendRemoteCommand('SWITCH_CAMERA');
    });

    document.getElementById('btnToggleFlashlight').addEventListener('click', () => {
        sendRemoteCommand('TOGGLE_FLASH');
    });

    document.getElementById('btnToggleMic').addEventListener('click', (e) => {
        if (localAdminStream) {
            const audioTrack = localAdminStream.getAudioTracks()[0];
            if (audioTrack) {
                audioTrack.enabled = !audioTrack.enabled;
                e.target.classList.toggle('active', audioTrack.enabled);
                alert(audioTrack.enabled ? "Admin microphone UNMUTED" : "Admin microphone MUTED");
            }
        }
    });

    document.getElementById('btnCancelEmergency').addEventListener('click', () => {
        sendRemoteCommand('CANCEL_EMERGENCY');
        endEmergencyCall();
    });

    // Mute Siren
    document.getElementById('btnMuteSiren').addEventListener('click', () => {
        isSirenMuted = !isSirenMuted;
        stopEmergencySiren();
        document.getElementById('btnMuteSiren').innerText = isSirenMuted ? "Unmute Siren" : "Mute Siren Audio";
    });

    // Clear UI logs
    document.getElementById('btnClearLog').addEventListener('click', () => {
        document.getElementById('decisionTableBody').innerHTML = '';
    });

    // Geofence center update button
    document.getElementById('btnUpdateSafeZone').addEventListener('click', async () => {
        if (currentDeviceLat && currentDeviceLon) {
            safeZoneLat = currentDeviceLat;
            safeZoneLon = currentDeviceLon;
            safeZoneCircle.setLatLng([safeZoneLat, safeZoneLon]);
            document.getElementById('safeZoneDisplay').innerText = `${safeZoneLat.toFixed(4)}, ${safeZoneLon.toFixed(4)}`;

            await fetch('/api/config/safezone', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    latitude: safeZoneLat,
                    longitude: safeZoneLon,
                    radius_meters: safeZoneRadius,
                    enabled: true
                })
            });
            alert(`Safe zone center updated to: ${safeZoneLat.toFixed(5)}, ${safeZoneLon.toFixed(5)}`);
        }
    });

    // Simulation Suite Buttons
    document.getElementById('simFallSpike').addEventListener('click', () => {
        injectSimulatedTelemetry({
            type: "FALL_TRIGGER",
            g_force: 32.4,
            accel_x: 18.2,
            accel_y: 12.1,
            accel_z: 23.8,
            latitude: 37.7850, // Outside safe zone
            longitude: -122.4050,
            in_safe_zone: false,
            trigger_source: "MANUAL_TEST"
        });
    });

    document.getElementById('simSafeFall').addEventListener('click', () => {
        injectSimulatedTelemetry({
            type: "FALL_TRIGGER",
            g_force: 27.8,
            accel_x: 12.0,
            accel_y: 8.5,
            accel_z: 22.1,
            latitude: safeZoneLat, // Directly inside safe zone
            longitude: safeZoneLon,
            in_safe_zone: true,
            trigger_source: "MANUAL_TEST"
        });
    });

    document.getElementById('simNormalWalk').addEventListener('click', () => {
        injectSimulatedTelemetry({
            type: "TELEMETRY",
            g_force: 11.2,
            accel_x: 1.2,
            accel_y: 2.1,
            accel_z: 10.8,
            latitude: currentDeviceLat,
            longitude: currentDeviceLon,
            in_safe_zone: true,
            trigger_source: "AUTO_SENSOR"
        });
    });
}

function injectSimulatedTelemetry(data) {
    if (dashboardWs && dashboardWs.readyState === WebSocket.OPEN) {
        // Send through backend evaluate cycle via fake telemetry
        console.log("Injecting test telemetry payload:", data);
        handleDashboardMessage({
            type: "LIVE_TELEMETRY",
            telemetry: data,
            decision: {
                timestamp: new Date().toISOString(),
                state: data.in_safe_zone ? "NON_EMERGENCY_WITHHELD" : "TRUE_EMERGENCY",
                action: data.in_safe_zone ? "WITHHELD_SAFE_ZONE" : "ALARM_ACTIVATED",
                confidence: data.in_safe_zone ? 0.88 : 0.98,
                g_force: data.g_force,
                latitude: data.latitude,
                longitude: data.longitude,
                in_safe_zone: data.in_safe_zone,
                reasoning: data.in_safe_zone 
                    ? `Simulated fall (${data.g_force} m/s²) inside Safe Zone. Suppressed.` 
                    : `Simulated high-impact fall (${data.g_force} m/s²) outside Safe Zone geofence.`
            }
        });
    }
}
