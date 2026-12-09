# AIoT Emergency Detection & Live Response System

A 100% locally hosted, zero-cloud AIoT emergency detection and response system designed for local Wi-Fi operation.

---

## Architecture Overview

```
                      +------------------------------------------+
                      |         openSUSE Linux Host Server       |
                      |  - FastAPI (WebSockets & WebRTC)         |
                      |  - AI Decision Engine (Safe Zone Filter) |
                      |  - SQLite Audit Trail Logger             |
                      |  - Web Admin Dashboard (Charts + Map)    |
                      +--------------------+---------------------+
                                           ^
                          Local Wi-Fi      | 2-Way WebRTC Audio/Video
                         Signaling & Live  | Remote Admin Commands
                         Sensor Telemetry  | (Flashlight, Cam, Cancel)
                                           v
                      +--------------------+---------------------+
                      |       Android 16 Client App (Kotlin)     |
                      |  - Foreground Service (location FGS)     |
                      |  - Accelerometer G-Force Engine          |
                      |  - GPS FusedLocation & Geofencing        |
                      |  - Legal Full-Screen Intent Wakeup       |
                      |  - EmergencyActivity (WebRTC Streamer)   |
                      +------------------------------------------+
```

---

## 1. Project Directory Structure

```
├── android-app/                          # Android Client (Kotlin / Android SDK 35+)
│   ├── build.gradle.kts                  # Root Gradle build script
│   ├── settings.gradle.kts               # Module configuration
│   ├── gradle.properties                 # JVM and AndroidX settings
│   └── app/
│       ├── build.gradle.kts              # App dependencies (WebRTC, Play Services, Coroutines)
│       ├── proguard-rules.pro            # Proguard preservation for WebRTC and models
│       └── src/main/
│           ├── AndroidManifest.xml       # Android 14–16 FGS permissions & activities
│           ├── java/com/aiot/emergency/
│           │   ├── MainActivity.kt       # Host IP config, safe-zone setup, service controls
│           │   ├── EmergencyActivity.kt  # Full-screen lockscreen wakeup & WebRTC caller
│           │   ├── SensorMonitorService.kt # Foreground service reading sensors & GPS
│           │   ├── sensor/
│           │   │   ├── FallDetectionEngine.kt # Free-fall + impact + stillness + orientation signature
│           │   │   └── TelemetryData.kt       # JSON telemetry model
│           │   ├── webrtc/
│           │   │   ├── WebRtcClient.kt        # Camera2 capturer, audio, and peer connection
│           │   │   └── SignalingClient.kt     # WebSocket signaling client
│           │   └── utils/
│           │       ├── SafeZoneHelper.kt      # Geodesic distance & geofence evaluation
│           │       └── PreferencesManager.kt  # Persistent settings
│           └── res/                      # XML layouts, drawables, strings, colors, themes
│
├── opensuse-server/                      # Host Server (Python / openSUSE Linux)
│   ├── server.py                         # FastAPI server (WebSockets, WebRTC signaling, API, HR-IMU dataset engine)
│   ├── decision_agent.py                 # AI Decision Agent & Linux host audible alert
│   ├── database.py                       # SQLite database schema and logging
│   ├── requirements.txt                  # Python dependencies
│   ├── run_server.sh                     # Automated startup script
│   ├── test_telemetry.py                 # Client simulation test CLI
│   ├── static/
│   │   ├── css/style.css                 # Dark glassmorphic incident-room theme
│   │   └── js/app.js                     # Chart.js, Leaflet map, WebRTC peer connection
│   └── templates/
│       └── index.html                    # Admin Web Dashboard UI
└── README.md
```

---

## 2. Android Client Specification & Compliance

### Android 14–16 Background Execution & FGS Restrictions
To strictly adhere to Android 14 (API 34) and Android 15/16 (API 35+) Foreground Service restrictions:
1. **Background Sensor Monitoring**:
   - `SensorMonitorService` runs under `android:foregroundServiceType="location"`.
   - Initiated with `startForeground(ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION)`.
   - Continuous accelerometer ($G = \sqrt{x^2 + y^2 + z^2}$) and GPS tracking without camera/mic access in background.
2. **Legal Background-to-Foreground Wakeup**:
   - Because Android strictly blocks background services from silently acquiring the camera or microphone, when an emergency is verified, the service fires a high-priority notification with a **Full-Screen Intent** (`setFullScreenIntent(pendingIntent, true)`) targeting `EmergencyActivity`.
   - Uses `android.permission.USE_FULL_SCREEN_INTENT`.
3. **EmergencyActivity Foreground Media**:
   - Registered with `android:showWhenLocked="true"` and `android:turnScreenOn="true"`.
   - Wakes the screen, bypasses/dismisses keyguard, and legally initializes WebRTC camera and two-way microphone in the foreground.

---

## 3. openSUSE Host Server Specification

### AI Decision Engine
Incoming telemetry is evaluated through `EmergencyDecisionAgent` (fall-signature v2):
* **True Emergency State**:
  - The phone must send a confirmed `FALL_TRIGGER` carrying a physical signature (impact peak/duration/impulse, free-fall phase, post-impact stillness, orientation change, pickup check) that scores **≥ 60/100**, **AND** coordinates are outside the designated Safe Zone geofence (or a manual SOS is pressed).
  - Outcome: Confidence = risk score, executes Linux host audible alarm (`\a` + native audio alert), logs the scored factors to SQLite, expands live WebRTC call window on dashboard. The incident is latched so one fall produces **one** alarm and **one** phone wakeup.
* **Non-Emergency / Action Withheld (Safe Zone)**:
  - A scored fall occurs **INSIDE** the designated Safe Zone geofence (Home / Campus).
  - Outcome: suppresses noisy emergency sirens/call popup, logs to SQLite audit trail as `WITHHELD_SAFE_ZONE`.
* **Non-Emergency / Action Withheld (Signature/Exercise)**:
  - Impact without a free-fall phase, a phone picked up after impact, or repeated rhythmic impacts (walking/jogging) are rejected as `WITHHELD_EXERCISE`, `WITHHELD_PICKUP` or `WITHHELD_NO_FALL_SIGNATURE`.
  - Heart rate alone never triggers an alarm. Demo HR-IMU dataset values are informational; a real HR sensor would only add corroboration to the risk score.
* **Monitoring**:
  - Normal motion, or elevated HR without a fall event, is shown live but does not escalate.

---

## 4. Setup and Run Guide

### Step 1: Start openSUSE Host Server
On openSUSE Linux:
```bash
cd opensuse-server
# Run automated setup script (creates virtual environment and starts server)
./run_server.sh
```
Or manually:
```bash
cd opensuse-server
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python3 server.py
```
Open your browser to: **`http://localhost:8000`**

### Step 2: Build & Install Android Client
1. Open the `/android-app` directory in Android Studio.
2. Build and run on an Android device running Android 14, 15, or 16 connected to the same Wi-Fi network.
3. In `MainActivity`:
   - Enter your openSUSE host machine IP (e.g. `192.168.1.100`) and Port (`8000`).
   - Tap **"Save IP"**.
   - Configure Safe Zone coordinates or tap **"Use GPS"** to set your current location as safe.
   - Tap **"Start Background Monitor"**.
   - While monitoring is active the app streams a real GPS fix roughly once per second (plus 4 Hz accelerometer telemetry). The dashboard map centres on the first real fix and moves the device marker as it changes. No dummy San Francisco location is used: the map shows **"Acquiring GPS fix…"** until the phone reports actual coordinates, and the safe zone stays **"Not set"** until you configure it.

### Emergency thresholds

Configure the thresholds on the dashboard or use **Apply & Sync Thresholds to Server** on Android. The defaults are 35 m/s² for ordinary fall verification, 60 m/s² for an independent extreme-impact alert, and 115 BPM for 8 seconds for a sustained heart-rate alert. The heart-rate duration accepts 5–10 seconds. Acceleration thresholds use the raw sensor magnitude, including gravity. Android sends the maximum sampled between telemetry packets so the server can evaluate short impacts.

The server uses `opensuse-server/datasets/hr_imu_dataset.csv` for the displayed heart rate and sustained heart-rate alerts. The timer resets on a below-threshold or missing reading, a playback interruption, a profile change, or a new loop. A connected Android client receives the emergency signal even without a hardware heart-rate sensor. Safe Zones suppress automatic alerts, and manual SOS bypasses the Safe Zone.

### Step 3: Simulation & Testing
You can simulate client events right from the terminal on openSUSE:
```bash
# In another terminal:
source opensuse-server/venv/bin/activate
python3 opensuse-server/test_telemetry.py
```
Or use the simulation buttons directly on the Admin Dashboard footer:
- **Confirmed Fall (38 m/s²)**: sends a full fall signature (free-fall + stillness + orientation) and triggers the True Emergency alarm, host siren, and WebRTC call prompt.
- **Motion/Impact without Fall Signature**: sends an impact with no free-fall, long duration and unstable post-impact motion — withheld as `WITHHELD_NO_FALL_SIGNATURE`.
- **Safe Zone Fall**: sends a valid fall inside the geofence — withheld as `WITHHELD_SAFE_ZONE` without disrupting the screen.
- **Simulate Normal Walking**: verifies live Chart.js accelerometer graph streaming.
- **CSV heart-rate profiles**. Select `TEST_SUSTAINED_HIGH` in **Dataset Profile** and start playback while Android monitoring is connected and outside an enabled Safe Zone. The profile stays above 115 BPM from 0 through 11 seconds, so it can test any duration from 5 to 10 seconds. Its recovery sample clears the high-heart-rate condition for a future incident.
