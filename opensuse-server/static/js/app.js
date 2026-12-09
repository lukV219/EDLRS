/**
 * app.js - Multimodal AIoT Emergency & Biometric Response Console
 * Handles:
 * 1. WebSockets for telemetry, HR-IMU dataset stream & WebRTC signaling
 * 2. Real-time Chart.js Accelerometer & Heart Rate BPM waveforms
 * 3. Multimodal Synchronization Pipeline HUD (Motion + HR + Geofence -> Agent)
 * 4. OpenStreetMap Geofence + Offline Visual GPS Radar fallback
 * 5. Real WebRTC 2-way live video/audio stream + Remote Admin Commands
 * 6. Backend-evaluated Simulation Suite
 */

let dashboardWs = null;
let signalingWs = null;
let peerConnection = null;
let localAdminStream = null;
let isEmergencyActive = false;
let isSirenMuted = false;
let audioContext = null;
let sirenOscillator = null;
let sirenAutoStopTimer = null;
let lastAlarmIncident = null;
let sirenArmed = true; // one short beep burst per emergency session; re-armed on dismiss
let isDatasetPlaying = true;

// Live decision log throttling: telemetry arrives at ~4 Hz, but the evidence
// table should not get four identical rows per second.
let lastLiveDecisionKey = '';
let lastLiveDecisionTs = 0;
const WITHHELD_FALL_ACTIONS = new Set([
    'WITHHELD_SAFE_ZONE',
    'WITHHELD_EXERCISE',
    'WITHHELD_PICKUP',
    'WITHHELD_NO_FALL_SIGNATURE',
    'WITHHELD_WEAK_SIGNATURE',
    'WITHHELD_NORMAL_HR'
]);

function isWithheldFallAction(action) {
    return WITHHELD_FALL_ACTIONS.has(String(action || ''));
}

function appendLiveDecision(d) {
    const now = Date.now();
    const key = `${d.state || ''}:${d.action || ''}`;
    if (key === lastLiveDecisionKey && now - lastLiveDecisionTs < 4000) return;
    lastLiveDecisionKey = key;
    lastLiveDecisionTs = now;
    appendDecisionRow(d);
}

// Thresholds
const thresholdFields = {
    impact_threshold: 'inputMotionThresh',
    extreme_impact_threshold: 'inputExtremeThresh',
    hr_threshold_bpm: 'inputHrThresh',
    hr_duration_sec: 'inputHrDuration'
};
let motionThreshold;
let extremeImpactThreshold;
let hrThresholdBpm;

// Telemetry & Map Coordinates (null until a real GPS fix arrives — no dummy fallback)
let currentDeviceLat = null;
let currentDeviceLon = null;
let safeZoneLat = null;
let safeZoneLon = null;
let safeZoneRadius = 100;
let safeZoneConfigured = false;

// Charts
let accelChart = null;
let hrChart = null;
const MAX_CHART_SAMPLES = 50;
const chartLabels = Array(MAX_CHART_SAMPLES).fill('');
const gForceData = Array(MAX_CHART_SAMPLES).fill(9.8);
const accelerationPeakData = Array(MAX_CHART_SAMPLES).fill(null);
const accelXData = Array(MAX_CHART_SAMPLES).fill(0.0);
const accelYData = Array(MAX_CHART_SAMPLES).fill(0.0);
const accelZData = Array(MAX_CHART_SAMPLES).fill(9.8);
const hrBpmData = Array(MAX_CHART_SAMPLES).fill(71.0);

// Map
let map = null;
let deviceMarker = null;
let safeZoneCircle = null;
let isMapAvailable = false;

document.addEventListener('DOMContentLoaded', async () => {
    motionThreshold = Number(document.getElementById(thresholdFields.impact_threshold).value);
    extremeImpactThreshold = Number(document.getElementById(thresholdFields.extreme_impact_threshold).value);
    hrThresholdBpm = Number(document.getElementById(thresholdFields.hr_threshold_bpm).value);

    await loadServerConfig();
    initCharts();
    initOpenStreetMap();
    updateSafeZoneUI();
    initWebSockets();
    initControls();
    loadPastDecisions();
});

async function loadServerConfig() {
    try {
        const res = await fetch('/api/health');
        if (!res.ok) return;
        const cfg = await res.json();
        applySafeZoneConfig(cfg.safe_zone);
    } catch (err) {
        console.warn("Server config unavailable:", err);
    }
}

// ---------------- 1. Charts Initialization ----------------

function initCharts() {
    const accelCtx = document.getElementById('accelerometerChart').getContext('2d');
    accelChart = new Chart(accelCtx, {
        type: 'line',
        data: {
            labels: chartLabels,
            datasets: [
                {
                    label: 'Raw acceleration (m/s²)',
                    data: gForceData,
                    borderColor: '#00e5ff',
                    backgroundColor: 'rgba(0, 229, 255, 0.09)',
                    borderWidth: 2,
                    fill: true,
                    tension: 0.3,
                    pointRadius: 0
                },
                {
                    label: 'Ordinary impact threshold',
                    data: Array(MAX_CHART_SAMPLES).fill(motionThreshold),
                    borderColor: '#ff1744',
                    borderWidth: 1.5,
                    borderDash: [5, 5],
                    pointRadius: 0,
                    fill: false
                },
                {
                    label: 'Extreme impact threshold',
                    data: Array(MAX_CHART_SAMPLES).fill(extremeImpactThreshold),
                    borderColor: '#ff5252',
                    borderWidth: 1.5,
                    borderDash: [2, 4],
                    pointRadius: 0
                },
                {
                    label: 'Between-sample peak (m/s²)',
                    data: accelerationPeakData,
                    backgroundColor: '#00e5ff',
                    showLine: false,
                    pointRadius: 2
                },
                {
                    label: 'X',
                    data: accelXData,
                    borderColor: '#94a3b8',
                    borderWidth: 1,
                    pointRadius: 0,
                    hidden: true
                },
                {
                    label: 'Y',
                    data: accelYData,
                    borderColor: '#fbbf24',
                    borderWidth: 1,
                    pointRadius: 0,
                    hidden: true
                },
                {
                    label: 'Z',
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
                    max: 70,
                    grid: { color: 'rgba(33, 48, 77, 0.45)' },
                    ticks: { color: '#64748b', font: { family: 'JetBrains Mono', size: 10 } }
                },
                x: { display: false }
            },
            plugins: {
                legend: { labels: { color: '#94a3b8', font: { size: 10 } } }
            }
        }
    });

    const hrCtx = document.getElementById('heartRateChart').getContext('2d');
    hrChart = new Chart(hrCtx, {
        type: 'line',
        data: {
            labels: chartLabels,
            datasets: [
                {
                    label: 'Heart Rate (BPM)',
                    data: hrBpmData,
                    borderColor: '#fb7185',
                    backgroundColor: 'rgba(251, 113, 133, 0.14)',
                    borderWidth: 2.2,
                    fill: true,
                    tension: 0.35,
                    pointRadius: 0
                },
                {
                    label: 'HR Threshold (BPM)',
                    data: Array(MAX_CHART_SAMPLES).fill(hrThresholdBpm),
                    borderColor: '#fbbf24',
                    borderWidth: 1.5,
                    borderDash: [5, 5],
                    pointRadius: 0,
                    fill: false
                }
            ]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            scales: {
                y: {
                    min: 45,
                    max: 185,
                    grid: { color: 'rgba(33, 48, 77, 0.45)' },
                    ticks: { color: '#94a3b8', font: { family: 'JetBrains Mono', size: 10 } }
                },
                x: { display: false }
            },
            plugins: {
                legend: { labels: { color: '#94a3b8', font: { size: 10 } } }
            }
        }
    });
    updateThresholdLines();
}

const lastAxisReduction = new WeakMap();

function updateChartRange(chart, normalMin, normalMax, now = performance.now()) {
    let low = normalMin;
    let high = normalMin;
    chart.data.datasets.forEach((dataset, index) => {
        if (!chart.isDatasetVisible(index)) return;
        for (const value of dataset.data) {
            if (!Number.isFinite(value)) continue;
            low = Math.min(low, value);
            high = Math.max(high, value);
        }
    });

    const axis = chart.options.scales.y;
    const step = 10;
    const headroom = Math.max(5, (high - low) * 0.12);
    const wantedMax = Math.max(normalMax, Math.ceil((high + headroom) / step) * step);
    const wantedMin = low < normalMin ? Math.floor((low - 5) / step) * step : normalMin;
    const oldMin = axis.min;
    const oldMax = axis.max;

    // Expand before drawing the new point. Tighten in steps after peaks age out.
    if (wantedMax > oldMax) axis.max = wantedMax;
    if (wantedMin < oldMin) axis.min = wantedMin;
    if (now - (lastAxisReduction.get(chart) ?? -Infinity) >= 500 &&
        (wantedMax < oldMax || wantedMin > oldMin)) {
        const reduction = Math.max(step, Math.floor((oldMax - oldMin) * 0.2 / step) * step);
        if (wantedMax < oldMax) axis.max = Math.max(wantedMax, oldMax - reduction);
        if (wantedMin > oldMin) axis.min = Math.min(wantedMin, oldMin + reduction);
        lastAxisReduction.set(chart, now);
    }
    chart.update('none');
}

function updateAccelChart(g, x, y, z, peak) {
    gForceData.shift();
    gForceData.push(g);
    accelerationPeakData.shift();
    accelerationPeakData.push(Number.isFinite(peak) && peak > g ? peak : null);
    accelXData.shift();
    accelXData.push(x);
    accelYData.shift();
    accelYData.push(y);
    accelZData.shift();
    accelZData.push(z);
    updateChartRange(accelChart, 0, 70);
}

function updateHrChart(bpm) {
    hrBpmData.shift();
    hrBpmData.push(Number.isFinite(bpm) && bpm > 0 ? bpm : null);
    updateChartRange(hrChart, 45, 185);
}

function applyThresholds(thresholds) {
    for (const [field, id] of Object.entries(thresholdFields)) {
        document.getElementById(id).value = thresholds[field];
    }
    motionThreshold = thresholds.impact_threshold;
    extremeImpactThreshold = thresholds.extreme_impact_threshold;
    hrThresholdBpm = thresholds.hr_threshold_bpm;
    updateThresholdLines();
}

function updateThresholdLines() {
    if (accelChart) {
        accelChart.data.datasets[1].data = Array(MAX_CHART_SAMPLES).fill(motionThreshold);
        accelChart.data.datasets[2].data = Array(MAX_CHART_SAMPLES).fill(extremeImpactThreshold);
        updateChartRange(accelChart, 0, 70);
    }
    if (hrChart) {
        hrChart.data.datasets[1].data = Array(MAX_CHART_SAMPLES).fill(hrThresholdBpm);
        updateChartRange(hrChart, 45, 185);
    }
}

// ---------------- 2. OpenStreetMap (OSM) Initialization ----------------

function initOpenStreetMap() {
    try {
        if (typeof L === 'undefined') throw new Error("Leaflet not loaded");

        map = L.map('map', { zoomControl: true, attributionControl: true });

        L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
            maxZoom: 19,
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a>'
        }).addTo(map);

        if (safeZoneConfigured) {
            map.setView([safeZoneLat, safeZoneLon], 16);
            drawSafeZone();
        } else {
            // Neutral world view until a real device fix or safe zone exists.
            map.setView([20, 0], 2);
        }

        // The device marker is created lazily on the first real GPS fix.
        deviceMarker = null;
        isMapAvailable = true;
        document.getElementById('offlineRadar').style.display = 'none';
    } catch (err) {
        console.warn("OSM offline fallback activated:", err);
        isMapAvailable = false;
        document.getElementById('map').style.display = 'none';
        document.getElementById('offlineRadar').style.display = 'flex';
    }
}

function applySafeZoneConfig(zone) {
    if (!zone || zone.lat === null || zone.lat === undefined ||
        zone.lon === null || zone.lon === undefined) {
        safeZoneConfigured = false;
        safeZoneLat = null;
        safeZoneLon = null;
        return;
    }

    safeZoneLat = Number(zone.lat);
    safeZoneLon = Number(zone.lon);
    safeZoneRadius = Number(zone.radius_m ?? safeZoneRadius);
    safeZoneConfigured = Number.isFinite(safeZoneLat) && Number.isFinite(safeZoneLon);
}

function drawSafeZone() {
    if (!map || !safeZoneConfigured) return;
    if (!safeZoneCircle) {
        safeZoneCircle = L.circle([safeZoneLat, safeZoneLon], {
            color: '#00e676',
            fillColor: '#00e676',
            fillOpacity: 0.18,
            radius: safeZoneRadius
        }).addTo(map).bindPopup("Safe Zone");
    } else {
        safeZoneCircle.setLatLng([safeZoneLat, safeZoneLon]);
        safeZoneCircle.setRadius(safeZoneRadius);
    }
}

function updateSafeZoneUI() {
    const display = document.getElementById('safeZoneDisplay');
    if (display) {
        display.innerText = safeZoneConfigured
            ? `${safeZoneLat.toFixed(4)}, ${safeZoneLon.toFixed(4)}`
            : 'Not set';
    }
    drawSafeZone();
}

function makeDeviceIcon(inSafeZone) {
    const pinColor = inSafeZone ? '#00e676' : '#00e5ff';
    return L.divIcon({
        className: 'custom-map-pin',
        html: `<div style="background-color:${pinColor}; width:16px; height:16px; border-radius:50%; border:2px solid #fff; box-shadow:0 0 10px ${pinColor};"></div>`,
        iconSize: [16, 16],
        iconAnchor: [8, 8]
    });
}

function updateMap(lat, lon, inSafeZone) {
    const hasFix = Number.isFinite(lat) && Number.isFinite(lon) && !(lat === 0 && lon === 0);
    if (!hasFix) {
        document.getElementById('currentGpsCoords').innerText = "Acquiring GPS fix…";
        return;
    }

    currentDeviceLat = lat;
    currentDeviceLon = lon;
    document.getElementById('currentGpsCoords').innerText = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;

    if (isMapAvailable && map) {
        if (!deviceMarker) {
            // First real fix: create the marker and center the map on it once.
            deviceMarker = L.marker([lat, lon], { icon: makeDeviceIcon(inSafeZone) })
                .addTo(map).bindPopup("Android Client Device");
            map.setView([lat, lon], 17);
        } else {
            deviceMarker.setLatLng([lat, lon]);
            deviceMarker.setIcon(makeDeviceIcon(inSafeZone));
            if (!map.getBounds().contains([lat, lon])) {
                map.panInside([lat, lon], { animate: true });
            }
        }
    } else {
        updateOfflineRadar(lat, lon, inSafeZone);
    }

    const zoneBadge = document.getElementById('zoneBadge');
    const nodeZone = document.getElementById('nodeZone');
    document.getElementById('fusionZoneVal').innerText = inSafeZone ? 'INSIDE SAFE' : 'OUTSIDE SAFE';
    document.getElementById('fusionZoneSub').innerText = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;

    if (inSafeZone) {
        zoneBadge.className = 'zone-badge safe';
        zoneBadge.innerText = 'ZONE: SAFE (CAMPUS/HOME)';
        nodeZone.className = 'fusion-node safe-ok';
    } else {
        zoneBadge.className = 'zone-badge outside';
        zoneBadge.innerText = 'ZONE: OUTSIDE SAFE ZONE';
        nodeZone.className = 'fusion-node';
    }
}

function updateOfflineRadar(lat, lon, inSafeZone) {
    const pin = document.getElementById('radarDevicePin');
    if (!pin) return;
    const hasFix = Number.isFinite(lat) && Number.isFinite(lon) && !(lat === 0 && lon === 0);
    if (!hasFix) return;

    if (safeZoneConfigured) {
        const dLat = (lat - safeZoneLat) * 111000;
        const dLon = (lon - safeZoneLon) * 111000 * Math.cos(safeZoneLat * Math.PI / 180);
        const scale = 100 / 200;
        const posX = Math.max(-100, Math.min(100, dLon * scale));
        const posY = Math.max(-100, Math.min(100, -dLat * scale));
        pin.style.left = `calc(50% + ${posX}px)`;
        pin.style.top = `calc(50% + ${posY}px)`;
    } else {
        // Without a configured safe zone, show the device centered in the radar.
        pin.style.left = '50%';
        pin.style.top = '50%';
    }
    pin.style.backgroundColor = inSafeZone ? '#00e676' : '#ff1744';
}

// ---------------- 3. WebSockets ----------------

function initWebSockets() {
    const loc = window.location;
    const wsProto = loc.protocol === 'https:' ? 'wss:' : 'ws:';

    dashboardWs = new WebSocket(`${wsProto}//${loc.host}/ws/dashboard`);
    dashboardWs.onmessage = (event) => handleDashboardMessage(JSON.parse(event.data));
    dashboardWs.onclose = () => setTimeout(initWebSockets, 3000);

    signalingWs = new WebSocket(`${wsProto}//${loc.host}/ws/signaling?peer=dashboard`);
    signalingWs.onopen = () => signalingWs.send(JSON.stringify({ type: "request_offer" }));
    signalingWs.onmessage = (event) => handleSignalingMessage(JSON.parse(event.data));
    signalingWs.onclose = () => setTimeout(initWebSockets, 3000);
}

function updateHeartRateUI(hr) {
    if (!hr) return;
    const bpm = Number(hr.hr_bpm);
    if (!Number.isFinite(bpm) || bpm <= 0) {
        for (const id of ['chipHrBpm', 'hrBigBpm', 'hrDelta', 'hrRrInterval', 'hrvRmssd', 'fusionHrVal']) {
            document.getElementById(id).innerText = '—';
        }
        document.getElementById('chipHrBpm').className = 'chip-hr';
        document.getElementById('hrBigBpm').className = 'hr-big-num';
        document.getElementById('nodeHr').className = 'fusion-node';
        document.getElementById('fusionHrStatus').innerText = 'HR UNAVAILABLE';
        document.getElementById('hrSourceLabel').innerText = hr.hr_source || '—';
        document.getElementById('datasetActivityLabel').innerText = hr.activity_label || '';
        updateHrChart(null);
        return;
    }
    const isHigh = bpm >= hrThresholdBpm;

    document.getElementById('chipHrBpm').innerText = `${bpm.toFixed(0)} BPM`;
    document.getElementById('chipHrBpm').className = isHigh ? 'chip-hr critical' : 'chip-hr';

    const bigNum = document.getElementById('hrBigBpm');
    bigNum.innerText = bpm.toFixed(0);
    bigNum.className = isHigh ? 'hr-big-num critical' : 'hr-big-num';

    const delta = hr.bpm_delta !== undefined ? hr.bpm_delta : (bpm - 72.0);
    const sign = delta >= 0 ? '+' : '';
    document.getElementById('hrDelta').innerText = `Δ ${sign}${delta.toFixed(1)} vs base`;

    document.getElementById('hrRrInterval').innerText = `${(hr.rr_interval_ms || (60000 / bpm)).toFixed(0)} ms`;
    document.getElementById('hrvRmssd').innerText = Number.isFinite(hr.hrv_rmssd_ms)
        ? `${hr.hrv_rmssd_ms.toFixed(1)} ms` : '—';
    document.getElementById('hrSourceLabel').innerText = (hr.hr_source || 'DATASET').replace('HR_IMU_DATASET:', '');

    if (hr.activity_label) {
        document.getElementById('datasetActivityLabel').innerText =
            `${hr.activity_label}${hr.sample_idx ? ` (#${hr.sample_idx}/${hr.total_samples})` : ''}`;
    }

    // Pulse animation rate proportional to BPM
    const beatSec = Math.max(0.35, 60.0 / bpm);
    document.getElementById('hrPulseIcon').style.animationDuration = `${beatSec.toFixed(2)}s`;

    // Update Fusion Strip HR node
    const nodeHr = document.getElementById('nodeHr');
    document.getElementById('fusionHrVal').innerText = `${bpm.toFixed(0)} BPM`;
    document.getElementById('fusionHrStatus').innerText = isHigh ? `ELEVATED (≥ ${hrThresholdBpm})` : 'NORMAL BASELINE';
    nodeHr.className = isHigh ? 'fusion-node triggered' : 'fusion-node';

    updateHrChart(bpm);
}

function setAndroidConnectionStatus(connected, deviceId, clientIp) {
    const dot = document.getElementById('androidDot');
    const txt = document.getElementById('androidStatusText');
    if (connected) {
        dot.className = 'status-dot green';
        txt.innerText = `ANDROID: CONNECTED${clientIp ? ` (${clientIp})` : ''}`;
    } else {
        dot.className = 'status-dot grey';
        txt.innerText = 'ANDROID: WAITING';
    }
}

function handleDashboardMessage(msg) {
    if (msg.type === "HR_DATASET_TICK") {
        updateHeartRateUI(msg.hr_sample);
        if (msg.android_connected !== undefined) {
            setAndroidConnectionStatus(msg.android_connected);
        }
        return;
    }

    if (msg.type === "ANDROID_STATUS") {
        setAndroidConnectionStatus(msg.android_connected);
        return;
    }

    if (msg.type === "THRESHOLD_UPDATE") {
        applyThresholds(msg);
        return;
    }

    if (msg.type === "CONFIG_UPDATE") {
        applySafeZoneConfig({
            lat: msg.safe_lat,
            lon: msg.safe_lon,
            radius_m: msg.safe_radius,
        });
        updateSafeZoneUI();
        return;
    }

    if (msg.type === "LIVE_TELEMETRY" || msg.type === "INITIAL_STATE") {
        const t = msg.telemetry || {};
        const d = msg.decision || {};
        const hr = msg.hr_sample;

        if (msg.type === "INITIAL_STATE" && msg.thresholds) applyThresholds(msg.thresholds);

        if (msg.type === "INITIAL_STATE" && msg.safe_zone) {
            applySafeZoneConfig(msg.safe_zone);
            updateSafeZoneUI();
        }

        if (msg.android_connected !== undefined) {
            setAndroidConnectionStatus(msg.android_connected, t.device_id, msg.client_ip);
        } else if (t.device_id && t.device_id !== 'dashboard_sim') {
            setAndroidConnectionStatus(true, t.device_id, msg.client_ip);
        }

        if (hr) {
            updateHeartRateUI(hr);
        } else if (t.heart_rate_bpm) {
            updateHeartRateUI({
                hr_bpm: t.heart_rate_bpm,
                hrv_rmssd_ms: t.hrv_rmssd_ms || 30.0,
                hr_source: t.hr_source || 'TELEMETRY',
            });
        }

        if (t.g_force !== undefined) {
            const gForce = Number(t.g_force);
            document.getElementById('chipGForce').innerText = `${gForce.toFixed(1)} m/s²`;
            document.getElementById('valX').innerText = (t.accel_x || 0).toFixed(2);
            document.getElementById('valY').innerText = (t.accel_y || 0).toFixed(2);
            document.getElementById('valZ').innerText = (t.accel_z || 0).toFixed(2);

            const intervalPeak = Number(t.acceleration_peak_mps2);
            const peak = Math.max(gForce, Number.isFinite(intervalPeak) ? intervalPeak : gForce);
            const isMotionHigh = peak >= motionThreshold;
            const nodeMotion = document.getElementById('nodeMotion');
            document.getElementById('fusionMotionVal').innerText = `${gForce.toFixed(1)} m/s²`;
            document.getElementById('fusionMotionStatus').innerText = peak >= extremeImpactThreshold
                ? `EXTREME IMPACT (≥ ${extremeImpactThreshold})`
                : isMotionHigh ? `IMPACT (≥ ${motionThreshold})` : 'NORMAL MOTION';
            nodeMotion.className = isMotionHigh ? 'fusion-node triggered' : 'fusion-node';

            updateAccelChart(gForce, t.accel_x || 0, t.accel_y || 0, t.accel_z || 0, intervalPeak);
        }

        if (t.latitude !== undefined && t.longitude !== undefined) {
            updateMap(t.latitude, t.longitude, t.in_safe_zone);
            if (t.distance_to_safe_zone_m !== undefined &&
                t.distance_to_safe_zone_m >= 0 && t.distance_to_safe_zone_m < 999999) {
                document.getElementById('distanceDisplay').innerText = `Distance: ${Math.round(t.distance_to_safe_zone_m)} m`;
            } else {
                document.getElementById('distanceDisplay').innerText = 'Distance: -- m';
            }
        }

        if (d && d.state) {
            handleAgentDecision(d);
        }
    }
}

function handleAgentDecision(d) {
    const badge = document.getElementById('emergencyBadge');
    const stateText = document.getElementById('emergencyStateText');
    const nodeAgent = document.getElementById('nodeAgent');
    const agentVal = document.getElementById('fusionAgentVal');
    const agentSub = document.getElementById('fusionAgentSub');

    if (d.state === "TRUE_EMERGENCY") {
        isEmergencyActive = true;
        badge.className = 'status-indicator-badge emergency-state-badge active-emergency';
        const triggerLabels = {
            CONFIRMED_FALL: 'Confirmed fall',
            EXTREME_IMPACT: 'Extreme impact',
            SUSTAINED_HIGH_HR: 'Sustained high heart rate',
            MANUAL_SOS: 'Manual SOS'
        };
        const triggerLabel = triggerLabels[d.trigger_reason] || 'Emergency';
        stateText.innerText = `🚨 ${triggerLabel} (${(d.confidence * 100).toFixed(0)}%)`;

        nodeAgent.className = 'fusion-node fusion-result triggered';
        agentVal.innerText = 'TRUE EMERGENCY';
        agentSub.innerText = d.action === 'EMERGENCY_LATCHED'
            ? 'Incident active — awaiting cancel'
            : `${triggerLabel}. Alert sent`;

        document.getElementById('valPeakG').innerText = `${d.g_force.toFixed(1)} m/s²`;
        document.getElementById('hudGForce').innerText = `Impact: ${d.g_force.toFixed(1)} m/s²`;
        document.getElementById('hudHr').innerText = `Heart Rate: ${(d.heart_rate_bpm || 0).toFixed(0)} BPM`;
        document.getElementById('hudLocation').innerText =
            (d.latitude !== null && d.latitude !== undefined &&
             d.longitude !== null && d.longitude !== undefined)
                ? `GPS: ${Number(d.latitude).toFixed(4)}, ${Number(d.longitude).toFixed(4)}`
                : 'GPS: acquiring fix…';

        document.getElementById('webrtcCallCard').classList.add('alarm-active');
        const newAlarm = d.incident_id ? d.incident_id !== lastAlarmIncident : sirenArmed;
        if (newAlarm) {
            lastAlarmIncident = d.incident_id || null;
            sirenArmed = false;
            playEmergencySiren();
        }

        const video = document.getElementById('remoteVideo');
        if (video.style.display !== 'block') {
            setStreamStatus('warning', 'fa-tower-broadcast fa-fade', 'Connecting to Android Camera…', 'Synced emergency confirmed. Establishing WebRTC live stream.');
        }

        // Latched packets repeat the same incident on every telemetry frame;
        // only log the initial alarm so the evidence table stays readable.
        if (d.action !== 'EMERGENCY_LATCHED') appendDecisionRow(d);

    } else if (isWithheldFallAction(d.action)) {
        badge.className = 'status-indicator-badge emergency-state-badge watch-hr';
        const withheldLabels = {
            WITHHELD_SAFE_ZONE: 'SAFE ZONE',
            WITHHELD_EXERCISE: 'EXERCISE',
            WITHHELD_PICKUP: 'PHONE PICKED UP',
            WITHHELD_NO_FALL_SIGNATURE: 'NO FALL SIGNATURE',
            WITHHELD_WEAK_SIGNATURE: 'WEAK SIGNATURE',
            WITHHELD_NORMAL_HR: 'NORMAL HR'
        };
        const withheldDetails = {
            WITHHELD_SAFE_ZONE: 'Inside Safe Zone',
            WITHHELD_EXERCISE: 'Rhythmic exercise, no free-fall',
            WITHHELD_PICKUP: 'Picked up right after impact',
            WITHHELD_NO_FALL_SIGNATURE: 'No free-fall phase',
            WITHHELD_WEAK_SIGNATURE: 'Fall evidence too weak',
            WITHHELD_NORMAL_HR: 'Motion spike, HR normal'
        };
        stateText.innerText = `WITHHELD: ${withheldLabels[d.action] || String(d.action).replace('WITHHELD_', '').replace(/_/g, ' ')}`;

        nodeAgent.className = 'fusion-node fusion-result safe-ok';
        agentVal.innerText = 'WITHHELD (FALSE ALARM)';
        agentSub.innerText = withheldDetails[d.action] || 'Fall signature rejected';

        appendLiveDecision(d);

    } else if (d.state === "ELEVATED_HR_WATCH") {
        if (!isEmergencyActive) {
            badge.className = 'status-indicator-badge emergency-state-badge watch-hr';
            stateText.innerText = `ELEVATED HR WATCH`;
            nodeAgent.className = 'fusion-node fusion-result';
            agentVal.innerText = 'HR WATCH';
            agentSub.innerText = 'Monitoring heart-rate duration';
        }
        appendLiveDecision(d);

    } else {
        if (!isEmergencyActive) {
            badge.className = 'status-indicator-badge emergency-state-badge';
            stateText.innerText = 'AGENT: MONITORING';
            nodeAgent.className = 'fusion-node fusion-result';
            agentVal.innerText = 'MONITORING';
            agentSub.innerText = 'Monitoring emergency triggers';
        }
    }
}

function appendDecisionRow(d) {
    const tbody = document.getElementById('decisionTableBody');
    const tr = document.createElement('tr');

    let badgeClass = 'badge-normal';
    if (d.state === 'TRUE_EMERGENCY') badgeClass = 'badge-emergency';
    else if (isWithheldFallAction(d.action)) badgeClass = 'badge-withheld';
    else if (d.state === 'ELEVATED_HR_WATCH') badgeClass = 'badge-watch';

    const timeStr = d.timestamp ? d.timestamp.split('T')[1].substring(0, 8) : new Date().toLocaleTimeString();
    const hrVal = d.heart_rate_bpm ? `${Number(d.heart_rate_bpm).toFixed(0)} BPM` : '--';

    tr.innerHTML = `
        <td>${timeStr}</td>
        <td><span class="badge ${badgeClass}">${d.state}</span></td>
        <td><strong>${(d.confidence * 100).toFixed(0)}%</strong></td>
        <td>${Number(d.g_force).toFixed(1)} m/s²</td>
        <td style="color:${Number(d.heart_rate_bpm) >= hrThresholdBpm ? '#ff5252' : '#fb7185'}"><strong>${hrVal}</strong></td>
        <td>${d.in_safe_zone ? '<span style="color:#00e676">INSIDE</span>' : '<span style="color:#ff1744">OUTSIDE</span>'}</td>
        <td>${d.reasoning}</td>
    `;

    tbody.insertBefore(tr, tbody.firstChild);
    if (tbody.children.length > 40) tbody.removeChild(tbody.lastChild);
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

// ---------------- 4. WebRTC Live Camera Stream ----------------

async function handleSignalingMessage(msg) {
    if (msg.type === "offer") {
        await acceptIncomingCall(msg.sdp);
    } else if (msg.type === "candidate" && peerConnection && msg.candidate) {
        try {
            await peerConnection.addIceCandidate(new RTCIceCandidate({
                candidate: msg.candidate,
                sdpMid: msg.sdpMid,
                sdpMLineIndex: msg.sdpMLineIndex
            }));
        } catch (err) {
            console.error("Error adding ICE candidate:", err);
        }
    } else if (msg.type === "command") {
        const action = msg.action || "";
        if (action === "CANCEL_EMERGENCY") {
            endEmergencyCall();
        } else if (action === "STATUS:CAMERA_PERMISSION_NOT_GRANTED") {
            setStreamStatus('error', 'fa-triangle-exclamation', 'Camera Permission Not Granted on Device',
                'Allow CAMERA and RECORD_AUDIO permissions in Android Settings.');
        } else if (action === "STATUS:CAMERA_CONNECTED") {
            setStreamStatus('info', 'fa-video', 'Device Camera Active', 'WebRTC stream starting…');
        }
    }
}

async function acceptIncomingCall(remoteOfferSdp) {
    const video = document.getElementById('remoteVideo');
    video.muted = true;

    const config = { iceServers: [{ urls: 'stun:stun.l.google.com:19302' }] };
    if (peerConnection) peerConnection.close();
    peerConnection = new RTCPeerConnection(config);

    peerConnection.ontrack = (event) => {
        if (event.streams && event.streams[0]) {
            video.srcObject = event.streams[0];
        } else {
            if (!video.srcObject) video.srcObject = new MediaStream();
            video.srcObject.addTrack(event.track);
        }
        video.style.display = 'block';
        document.getElementById('streamStatusOverlay').style.display = 'none';
        document.getElementById('videoHud').style.display = 'flex';
        const livePill = document.getElementById('livePill');
        livePill.className = 'live-pill active';
        livePill.innerHTML = '<i class="fa-solid fa-circle"></i> LIVE CAMERA FEED';
        video.play().catch(e => console.warn("Video play exception:", e));
    };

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

    try {
        if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
            localAdminStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
            localAdminStream.getTracks().forEach(track => peerConnection.addTrack(track, localAdminStream));
        }
    } catch (micErr) {
        console.warn("Admin mic unavailable:", micErr);
    }

    await peerConnection.setRemoteDescription(new RTCSessionDescription({ type: 'offer', sdp: remoteOfferSdp }));
    const answer = await peerConnection.createAnswer();
    await peerConnection.setLocalDescription(answer);

    if (signalingWs && signalingWs.readyState === WebSocket.OPEN) {
        signalingWs.send(JSON.stringify({ type: 'answer', sdp: answer.sdp }));
    }
}

function setStreamStatus(type, iconClass, title, desc) {
    const overlay = document.getElementById('streamStatusOverlay');
    overlay.style.display = 'flex';
    document.getElementById('remoteVideo').style.display = 'none';
    document.getElementById('videoHud').style.display = 'none';
    document.getElementById('statusIconWrapper').className = 'status-icon-wrapper ' + (type || '');
    document.getElementById('statusIcon').className = 'fa-solid ' + iconClass;
    document.getElementById('statusTitle').innerText = title;
    document.getElementById('statusDesc').innerText = desc;
}

function sendRemoteCommand(action) {
    if (signalingWs && signalingWs.readyState === WebSocket.OPEN) {
        signalingWs.send(JSON.stringify({ type: 'command', action }));
    } else {
        fetch('/api/command', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action })
        });
    }
}

function endEmergencyCall() {
    isEmergencyActive = false;
    stopEmergencySiren();
    sirenArmed = true; // a future alert gets its own short beep burst
    if (peerConnection) { peerConnection.close(); peerConnection = null; }
    if (localAdminStream) { localAdminStream.getTracks().forEach(t => t.stop()); localAdminStream = null; }

    setStreamStatus('normal', 'fa-video-slash', 'Live Camera Stream Standby', 'Emergency ended. Live stream disconnected.');
    document.getElementById('webrtcCallCard').classList.remove('alarm-active');
    document.getElementById('livePill').className = 'live-pill';
    document.getElementById('livePill').innerHTML = '<i class="fa-solid fa-circle"></i> WEBRTC READY';
    document.getElementById('emergencyBadge').className = 'status-indicator-badge emergency-state-badge';
    document.getElementById('emergencyStateText').innerText = 'AGENT: MONITORING';
}

// ---------------- 5. Siren Audio ----------------

function playEmergencySiren() {
    if (isSirenMuted) return;
    try {
        if (!audioContext) audioContext = new (window.AudioContext || window.webkitAudioContext)();
        if (sirenOscillator) return;

        const now = audioContext.currentTime;
        const SIREN_MAX_SECONDS = 3.0; // never annoy the operator for longer than this
        const BEEP_ON = 0.16;
        const BEEP_GAP = 0.10;
        const BEEP_COUNT = 3;          // quick "BEEP BEEP BEEP" burst (~0.8 s)

        sirenOscillator = audioContext.createOscillator();
        const gainNode = audioContext.createGain();
        sirenOscillator.type = 'square';
        gainNode.gain.setValueAtTime(0.0001, now);

        let t = now;
        for (let i = 0; i < BEEP_COUNT; i++) {
            sirenOscillator.frequency.setValueAtTime(i % 2 === 0 ? 880 : 660, t);
            gainNode.gain.exponentialRampToValueAtTime(0.22, t + 0.012);
            gainNode.gain.exponentialRampToValueAtTime(0.0001, t + BEEP_ON);
            t += BEEP_ON + BEEP_GAP;
        }

        const endAt = Math.min(now + SIREN_MAX_SECONDS, t);
        sirenOscillator.connect(gainNode);
        gainNode.connect(audioContext.destination);
        sirenOscillator.start(now);
        sirenOscillator.stop(endAt);

        // Clear the reference shortly after the scheduled stop so the next alert
        // can create a fresh oscillator.
        if (sirenAutoStopTimer) clearTimeout(sirenAutoStopTimer);
        sirenAutoStopTimer = setTimeout(() => {
            if (sirenOscillator) {
                try { sirenOscillator.disconnect(); } catch (e) {}
                sirenOscillator = null;
            }
            sirenAutoStopTimer = null;
        }, Math.ceil((endAt - now) * 1000) + 150);
    } catch (e) {
        console.warn("Audio siren error:", e);
    }
}

function stopEmergencySiren() {
    if (sirenAutoStopTimer) {
        clearTimeout(sirenAutoStopTimer);
        sirenAutoStopTimer = null;
    }
    if (sirenOscillator) {
        try { sirenOscillator.stop(); } catch (e) {}
        try { sirenOscillator.disconnect(); } catch (e) {}
        sirenOscillator = null;
    }
}

// ---------------- 6. Controls & Simulation Handlers ----------------

function initControls() {
    // Copy Server IP button
    document.getElementById('btnCopyIp').addEventListener('click', () => {
        const ip = document.getElementById('serverIpValue').innerText;
        navigator.clipboard?.writeText(ip).catch(() => {});
        const btn = document.getElementById('btnCopyIp');
        btn.querySelector('.copy-icon').className = 'fa-solid fa-check copy-icon';
        setTimeout(() => { btn.querySelector('.copy-icon').className = 'fa-regular fa-copy copy-icon'; }, 1800);
    });

    // Apply thresholds
    document.getElementById('btnApplyThresholds').addEventListener('click', async () => {
        const payload = {};
        for (const [field, id] of Object.entries(thresholdFields)) {
            const input = document.getElementById(id);
            input.setCustomValidity('');
            if (!input.reportValidity()) return;
            payload[field] = input.valueAsNumber;
        }
        const extremeInput = document.getElementById(thresholdFields.extreme_impact_threshold);
        if (payload.extreme_impact_threshold <= payload.impact_threshold) {
            extremeInput.setCustomValidity('Must exceed the ordinary impact threshold.');
            extremeInput.reportValidity();
            return;
        }
        try {
            const response = await fetch('/api/config/thresholds', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (!response.ok) throw new Error('The server rejected the threshold settings.');
            applyThresholds(await response.json());
        } catch (error) {
            window.alert(error.message);
        }
    });

    // Dataset Scenario selector
    const scenarioSel = document.getElementById('datasetScenarioSelect');
    scenarioSel.addEventListener('change', async () => {
        await fetch('/api/dataset/scenario', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ scenario: scenarioSel.value, is_playing: isDatasetPlaying })
        });
    });

    // Play/Pause dataset stream
    document.getElementById('btnToggleDatasetPlay').addEventListener('click', async () => {
        isDatasetPlaying = !isDatasetPlaying;
        document.getElementById('btnToggleDatasetPlay').innerHTML = isDatasetPlaying
            ? '<i class="fa-solid fa-pause"></i> Pause'
            : '<i class="fa-solid fa-play"></i> Play';
        await fetch('/api/dataset/scenario', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ scenario: scenarioSel.value, is_playing: isDatasetPlaying })
        });
    });

    // WebRTC controls
    document.getElementById('btnSwitchCamera').addEventListener('click', () => sendRemoteCommand('SWITCH_CAMERA'));
    document.getElementById('btnToggleFlashlight').addEventListener('click', () => sendRemoteCommand('TOGGLE_FLASH'));
    document.getElementById('btnToggleAudio').addEventListener('click', () => {
        const video = document.getElementById('remoteVideo');
        video.muted = !video.muted;
        document.getElementById('audioBtnText').innerText = video.muted ? "Unmute" : "Mute";
    });
    document.getElementById('btnRequestStream').addEventListener('click', () => {
        sendRemoteCommand('REQUEST_STREAM');
        setStreamStatus('info', 'fa-rotate fa-spin', 'Requesting Live Camera Stream…', 'Signaling phone to open camera.');
    });
    document.getElementById('btnCancelEmergency').addEventListener('click', () => {
        sendRemoteCommand('CANCEL_EMERGENCY');
        endEmergencyCall();
    });

    document.getElementById('btnMuteSiren').addEventListener('click', () => {
        isSirenMuted = !isSirenMuted;
        stopEmergencySiren();
        document.getElementById('btnMuteSiren').innerHTML = isSirenMuted
            ? '<i class="fa-solid fa-volume-high"></i> Unmute Host Siren'
            : '<i class="fa-solid fa-volume-xmark"></i> Mute Host Siren';
    });

    document.getElementById('btnClearLog').addEventListener('click', () => {
        document.getElementById('decisionTableBody').innerHTML = '';
    });

    document.getElementById('btnUpdateSafeZone').addEventListener('click', async () => {
        if (currentDeviceLat === null || currentDeviceLon === null ||
            (currentDeviceLat === 0 && currentDeviceLon === 0)) {
            alert("Waiting for a real device GPS fix before setting the safe zone.");
            return;
        }
        safeZoneLat = currentDeviceLat;
        safeZoneLon = currentDeviceLon;
        safeZoneConfigured = true;
        updateSafeZoneUI();
        await fetch('/api/config/safezone', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ latitude: safeZoneLat, longitude: safeZoneLon, radius_meters: safeZoneRadius, enabled: true })
        });
    });

    // Backend-Evaluated Simulation Suite (uses real device coords when available)
    function simLat() { return currentDeviceLat ?? safeZoneLat ?? 0; }
    function simLon() { return currentDeviceLon ?? safeZoneLon ?? 0; }
    function safeLat() { return safeZoneConfigured ? safeZoneLat : simLat(); }
    function safeLon() { return safeZoneConfigured ? safeZoneLon : simLon(); }

    document.getElementById('simSyncedEmergency').addEventListener('click', () => runBackendSimulation({
        type: "FALL_TRIGGER",
        g_force: 38.0,
        heart_rate_bpm: 148.0,
        hrv_rmssd_ms: 10.5,
        accel_x: 18.2, accel_y: 12.1, accel_z: 23.8,
        latitude: simLat(), longitude: simLon(),
        in_safe_zone: false,
        trigger_source: "MANUAL_TEST",
        impact_peak_g: 38.0,
        impact_duration_ms: 120,
        impact_impulse: 3.4,
        free_fall_detected: true,
        free_fall_ms: 220,
        post_impact_stillness: true,
        post_impact_std_dev: 1.2,
        orientation_change_deg: 68,
        pickup_detected: false,
        exercise_cadence: false,
        time_to_stillness_ms: 2000
    }));

    document.getElementById('simMotionOnlyFalseAlarm').addEventListener('click', () => runBackendSimulation({
        type: "FALL_TRIGGER",
        g_force: 30.1,
        heart_rate_bpm: 74.0,
        hrv_rmssd_ms: 38.2,
        accel_x: 16.0, accel_y: 10.4, accel_z: 23.2,
        latitude: simLat(), longitude: simLon(),
        in_safe_zone: false,
        trigger_source: "MANUAL_TEST",
        impact_peak_g: 30.1,
        impact_duration_ms: 850,
        impact_impulse: 1.2,
        free_fall_detected: false,
        free_fall_ms: 0,
        post_impact_stillness: false,
        post_impact_std_dev: 9.5,
        orientation_change_deg: 4,
        pickup_detected: false,
        exercise_cadence: false,
        time_to_stillness_ms: 2000
    }));

    document.getElementById('simSafeFall').addEventListener('click', () => runBackendSimulation({
        type: "FALL_TRIGGER",
        g_force: 28.4,
        heart_rate_bpm: 142.0,
        hrv_rmssd_ms: 12.1,
        accel_x: 12.0, accel_y: 8.5, accel_z: 22.1,
        latitude: safeLat(), longitude: safeLon(),
        in_safe_zone: true,
        trigger_source: "MANUAL_TEST",
        impact_peak_g: 28.4,
        impact_duration_ms: 140,
        impact_impulse: 2.8,
        free_fall_detected: true,
        free_fall_ms: 180,
        post_impact_stillness: true,
        post_impact_std_dev: 1.5,
        orientation_change_deg: 60,
        pickup_detected: false,
        exercise_cadence: false,
        time_to_stillness_ms: 2000
    }));

    document.getElementById('simNormalWalk').addEventListener('click', () => runBackendSimulation({
        type: "TELEMETRY",
        g_force: 11.2,
        heart_rate_bpm: 84.0,
        hrv_rmssd_ms: 33.0,
        accel_x: 1.2, accel_y: 2.1, accel_z: 10.8,
        latitude: simLat(), longitude: simLon(),
        in_safe_zone: true,
        trigger_source: "AUTO_SENSOR"
    }));
}

async function runBackendSimulation(payload) {
    try {
        await fetch('/api/simulate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
    } catch (e) {
        console.error("Simulation request failed:", e);
    }
}
