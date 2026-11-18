/**
 * app.js - Admin Web Dashboard interactive logic.
 * Handles:
 * 1. WebSockets for telemetry & decision stream
 * 2. WebRTC PeerConnection for 2-way live video/audio with Android client (No Mockups/Placeholders)
 * 3. OpenStreetMap tile layer + Offline Visual GPS Radar fallback
 * 4. Real-time Chart.js accelerometer graphs
 * 5. Web Audio API synthesized alarm siren
 * 6. Remote commands dispatch (Torch, Camera Switch, Request Stream, Cancel)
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
let isMapAvailable = false;

document.addEventListener('DOMContentLoaded', () => {
    initChart();
    initOpenStreetMap();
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

// ---------------- 2. OpenStreetMap (OSM) Initialization ----------------

function initOpenStreetMap() {
    try {
        if (typeof L === 'undefined') {
            throw new Error("Leaflet library not loaded");
        }

        map = L.map('map', {
            zoomControl: true,
            attributionControl: true
        }).setView([safeZoneLat, safeZoneLon], 16);

        // Official OpenStreetMap Tile Layer (100% Free, Open Source ODbL)
        L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
            maxZoom: 19,
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors'
        }).addTo(map);

        // Green Safe Zone Geofence Circle
        safeZoneCircle = L.circle([safeZoneLat, safeZoneLon], {
            color: '#00e676',
            fillColor: '#00e676',
            fillOpacity: 0.18,
            radius: safeZoneRadius
        }).addTo(map).bindPopup("Safe Zone (Campus / Home)");

        // Android Device Location Marker
        const deviceIcon = L.divIcon({
            className: 'custom-map-pin',
            html: `<div style="background-color:#00e5ff; width:16px; height:16px; border-radius:50%; border:2px solid #fff; box-shadow:0 0 10px #00e5ff;"></div>`,
            iconSize: [16, 16],
            iconAnchor: [8, 8]
        });

        deviceMarker = L.marker([currentDeviceLat, currentDeviceLon], { icon: deviceIcon }).addTo(map)
            .bindPopup("Android Client Device");

        isMapAvailable = true;
        document.getElementById('offlineRadar').style.display = 'none';

    } catch (err) {
        console.warn("OpenStreetMap / Leaflet tiles offline or unavailable. Activating Offline Visual GPS Radar:", err);
        isMapAvailable = false;
        document.getElementById('map').style.display = 'none';
        document.getElementById('offlineRadar').style.display = 'flex';
    }
}

function updateMap(lat, lon, inSafeZone) {
    if (!lat || !lon || (lat === 0 && lon === 0)) {
        document.getElementById('currentGpsCoords').innerText = "Acquiring GPS fix (Network / Satellites)…";
        return;
    }

    currentDeviceLat = lat;
    currentDeviceLon = lon;

    document.getElementById('currentGpsCoords').innerText = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;

    if (isMapAvailable && map && deviceMarker) {
        deviceMarker.setLatLng([lat, lon]);
        const pinColor = inSafeZone ? '#00e676' : '#ff1744';
        const pinHtml = `<div style="background-color:${pinColor}; width:16px; height:16px; border-radius:50%; border:2px solid #fff; box-shadow:0 0 10px ${pinColor};"></div>`;
        deviceMarker.setIcon(L.divIcon({
            className: 'custom-map-pin',
            html: pinHtml,
            iconSize: [16, 16],
            iconAnchor: [8, 8]
        }));
    } else {
        // Update Offline Visual Radar
        updateOfflineRadar(lat, lon, inSafeZone);
    }

    // Update Zone Badge
    const zoneBadge = document.getElementById('zoneBadge');
    if (inSafeZone) {
        zoneBadge.className = 'zone-badge safe';
        zoneBadge.innerText = 'ZONE: SAFE (CAMPUS/HOME)';
    } else {
        zoneBadge.className = 'zone-badge outside';
        zoneBadge.innerText = 'ZONE: OUTSIDE SAFE ZONE';
    }
}

function updateOfflineRadar(lat, lon, inSafeZone) {
    const pin = document.getElementById('radarDevicePin');
    if (!pin) return;

    // Calculate relative offset from safe zone
    const dLat = (lat - safeZoneLat) * 111000;
    const dLon = (lon - safeZoneLon) * 111000 * Math.cos(safeZoneLat * Math.PI / 180);
    
    // Scale 200m to 100px radius
    const scale = 100 / 200;
    const posX = Math.max(-100, Math.min(100, dLon * scale));
    const posY = Math.max(-100, Math.min(100, -dLat * scale));

    pin.style.left = `calc(50% + ${posX}px)`;
    pin.style.top = `calc(50% + ${posY}px)`;
    pin.style.backgroundColor = inSafeZone ? '#00e676' : '#ff1744';
    pin.style.boxShadow = `0 0 12px ${inSafeZone ? '#00e676' : '#ff1744'}`;
}

// ---------------- 3. WebSockets (Telemetry & WebRTC Signaling) ----------------

function initWebSockets() {
    const loc = window.location;
    const wsProto = loc.protocol === 'https:' ? 'wss:' : 'ws:';
    
    // Connect Dashboard Telemetry Feed
    const dashboardUrl = `${wsProto}//${loc.host}/ws/dashboard`;
    dashboardWs = new WebSocket(dashboardUrl);

    dashboardWs.onopen = () => {
        console.log("Connected to dashboard telemetry WebSocket");
    };

    dashboardWs.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        handleDashboardMessage(msg);
    };

    dashboardWs.onclose = () => {
        setTimeout(initWebSockets, 3000);
    };

    // Connect WebRTC Signaling Feed
    const signalingUrl = `${wsProto}//${loc.host}/ws/signaling?peer=dashboard`;
    signalingWs = new WebSocket(signalingUrl);

    signalingWs.onopen = () => {
        console.log("Connected to WebRTC signaling WebSocket");
        // Request live offer if phone is already active
        signalingWs.send(JSON.stringify({ type: "request_offer" }));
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

        // Update Android Connection Indicator
        document.getElementById('androidDot').className = 'status-dot green';
        document.getElementById('androidStatusText').innerText = `ANDROID CLIENT: CONNECTED (${t.device_id || 'Client'})`;

        // Update Telemetry Display
        const gForce = t.g_force || 9.8;
        document.getElementById('chipGForce').innerText = `${gForce.toFixed(1)} m/s²`;
        document.getElementById('valX').innerText = (t.accel_x || 0).toFixed(2);
        document.getElementById('valY').innerText = (t.accel_y || 0).toFixed(2);
        document.getElementById('valZ').innerText = (t.accel_z || 0).toFixed(2);

        updateChart(gForce, t.accel_x || 0, t.accel_y || 0, t.accel_z || 0);

        if (t.latitude !== undefined && t.longitude !== undefined) {
            updateMap(t.latitude, t.longitude, t.in_safe_zone);
            if (t.distance_to_safe_zone_m !== undefined && t.distance_to_safe_zone_m < 999999) {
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

        // If video stream is not yet active, show connecting state
        const video = document.getElementById('remoteVideo');
        if (video.style.display !== 'block') {
            setStreamStatus('warning', 'fa-tower-broadcast fa-fade', 'Connecting to Android Camera…', 'Emergency confirmed. Establishing WebRTC peer connection.');
        }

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

// ---------------- 4. Real WebRTC Live Camera Stream (No Placeholders) ----------------

async function handleSignalingMessage(msg) {
    console.log("Signaling message received:", msg.type, msg);

    if (msg.type === "offer") {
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
    } else if (msg.type === "command") {
        const action = msg.action || "";
        if (action === "CANCEL_EMERGENCY") {
            endEmergencyCall();
        } else if (action === "STATUS:CAMERA_PERMISSION_NOT_GRANTED") {
            setStreamStatus(
                'error',
                'fa-triangle-exclamation',
                'Camera Permission Not Granted on Device',
                'The Android app was not granted CAMERA or RECORD_AUDIO permission. Please allow permissions in Android Settings.'
            );
        } else if (action === "STATUS:CAMERA_CONNECTED") {
            setStreamStatus('info', 'fa-video', 'Device Camera Active', 'WebRTC stream starting…');
        }
    }
}

async function acceptIncomingCall(remoteOfferSdp) {
    console.log("Accepting incoming WebRTC live camera stream from Android...");

    const video = document.getElementById('remoteVideo');
    video.muted = true; // Essential: allows autoplay without user gesture block

    // Setup RTCPeerConnection with STUN + LAN support
    const config = {
        iceServers: [{ urls: 'stun:stun.l.google.com:19302' }]
    };
    if (peerConnection) {
        peerConnection.close();
    }
    peerConnection = new RTCPeerConnection(config);

    // Track remote camera video and mic audio
    peerConnection.ontrack = (event) => {
        console.log("Remote WebRTC track received:", event.track.kind);
        if (event.streams && event.streams[0]) {
            video.srcObject = event.streams[0];
        } else {
            if (!video.srcObject) {
                video.srcObject = new MediaStream();
            }
            video.srcObject.addTrack(event.track);
        }

        // Display active live stream
        video.style.display = 'block';
        document.getElementById('streamStatusOverlay').style.display = 'none';
        document.getElementById('videoHud').style.display = 'flex';
        
        const livePill = document.getElementById('livePill');
        livePill.className = 'live-pill active';
        livePill.innerHTML = '<i class="fa-solid fa-circle"></i> LIVE CAMERA FEED';

        video.play().catch(e => console.warn("Video play exception:", e));
    };

    // Relay local ICE candidates to phone
    peerConnection.onicecandidate = (event) => {
        if (event.candidate && signalingWs && signalingWs.readyState === WebSocket.OPEN) {
            signalingWs.send(JSON.stringify({
                type: 'candidate',
                candidate: event.candidate.candidate,
                sdpMid: event.candidate.sdpMid,
                sdpMLineIndex: event.candidate.sdpMLineIndex
            }));
        }
    };

    // Attach Admin microphone for 2-way audio if available
    try {
        if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
            localAdminStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
            localAdminStream.getTracks().forEach(track => {
                peerConnection.addTrack(track, localAdminStream);
            });
            console.log("Admin microphone attached for 2-way response.");
        }
    } catch (micErr) {
        console.warn("Admin mic not available (ignoring talkback):", micErr);
    }

    // Set Remote Offer and Create Local Answer
    await peerConnection.setRemoteDescription(new RTCSessionDescription({
        type: 'offer',
        sdp: remoteOfferSdp
    }));

    const answer = await peerConnection.createAnswer();
    await peerConnection.setLocalDescription(answer);

    if (signalingWs && signalingWs.readyState === WebSocket.OPEN) {
        signalingWs.send(JSON.stringify({
            type: 'answer',
            sdp: answer.sdp
        }));
    }
}

function setStreamStatus(type, iconClass, title, desc) {
    const overlay = document.getElementById('streamStatusOverlay');
    const iconWrapper = document.getElementById('statusIconWrapper');
    const icon = document.getElementById('statusIcon');
    const titleEl = document.getElementById('statusTitle');
    const descEl = document.getElementById('statusDesc');

    overlay.style.display = 'flex';
    document.getElementById('remoteVideo').style.display = 'none';
    document.getElementById('videoHud').style.display = 'none';

    iconWrapper.className = 'status-icon-wrapper ' + (type || '');
    icon.className = 'fa-solid ' + iconClass;
    titleEl.innerText = title;
    descEl.innerText = desc;
}

function sendRemoteCommand(action) {
    if (signalingWs && signalingWs.readyState === WebSocket.OPEN) {
        signalingWs.send(JSON.stringify({
            type: 'command',
            action: action
        }));
        console.log("Dispatched remote command to Android:", action);
    } else {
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

    setStreamStatus('normal', 'fa-video-slash', 'Live Camera Stream Standby', 'Emergency ended. Live stream disconnected.');

    document.getElementById('webrtcCallCard').classList.remove('alarm-active');
    document.getElementById('livePill').className = 'live-pill';
    document.getElementById('livePill').innerHTML = '<i class="fa-solid fa-circle"></i> WEBRTC READY';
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
    // Switch Camera Button
    document.getElementById('btnSwitchCamera').addEventListener('click', () => {
        sendRemoteCommand('SWITCH_CAMERA');
    });

    // Toggle Flashlight Button
    document.getElementById('btnToggleFlashlight').addEventListener('click', () => {
        sendRemoteCommand('TOGGLE_FLASH');
    });

    // Unmute / Mute Video Audio
    document.getElementById('btnToggleAudio').addEventListener('click', () => {
        const video = document.getElementById('remoteVideo');
        video.muted = !video.muted;
        document.getElementById('audioBtnText').innerText = video.muted ? "Unmute Audio" : "Mute Audio";
    });

    // Request Live Camera Stream Button
    document.getElementById('btnRequestStream').addEventListener('click', () => {
        sendRemoteCommand('REQUEST_STREAM');
        setStreamStatus('info', 'fa-rotate fa-spin', 'Requesting Live Camera Stream…', 'Signaling phone to open camera and stream feed.');
    });

    // End Emergency Button
    document.getElementById('btnCancelEmergency').addEventListener('click', () => {
        sendRemoteCommand('CANCEL_EMERGENCY');
        endEmergencyCall();
    });

    // Mute Host Siren
    document.getElementById('btnMuteSiren').addEventListener('click', () => {
        isSirenMuted = !isSirenMuted;
        stopEmergencySiren();
        document.getElementById('btnMuteSiren').innerText = isSirenMuted ? "Unmute Host Siren" : "Mute Host Siren";
    });

    // Clear UI Logs
    document.getElementById('btnClearLog').addEventListener('click', () => {
        document.getElementById('decisionTableBody').innerHTML = '';
    });

    // Set Safe Zone to current Device GPS
    document.getElementById('btnUpdateSafeZone').addEventListener('click', async () => {
        if (currentDeviceLat && currentDeviceLon && currentDeviceLat !== 0) {
            safeZoneLat = currentDeviceLat;
            safeZoneLon = currentDeviceLon;
            if (safeZoneCircle) safeZoneCircle.setLatLng([safeZoneLat, safeZoneLon]);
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
            alert(`Safe zone center updated to device GPS: ${safeZoneLat.toFixed(5)}, ${safeZoneLon.toFixed(5)}`);
        } else {
            alert("Waiting for valid device GPS fix before setting Safe Zone.");
        }
    });

    // Simulation Handlers
    document.getElementById('simFallSpike').addEventListener('click', () => {
        injectSimulatedTelemetry({
            type: "FALL_TRIGGER",
            g_force: 32.4,
            accel_x: 18.2,
            accel_y: 12.1,
            accel_z: 23.8,
            latitude: 37.7850,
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
            latitude: safeZoneLat,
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
