"""
server.py - FastAPI Host Server for AIoT Emergency Detection & Live Response System.
Runs on openSUSE Linux: handles WebSockets, WebRTC signaling, Multimodal AI Decision Agent
(Motion + HR-IMU Dataset + GPS), LAN IP discovery, and SQLite logging.
"""

import asyncio
import csv
import json
import logging
import os
import random
import socket
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from database import init_db, log_telemetry, get_recent_decisions, get_recent_telemetry
from decision_agent import EmergencyDecisionAgent, LIVE_HR_SOURCE, live_heart_rate

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("AIoT_Server")

SERVER_PORT = int(os.environ.get("AIOT_PORT", "8000"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HR_DATASET_PATH = os.path.join(BASE_DIR, "datasets", "hr_imu_dataset.csv")


def _to_float(value, default: Optional[float] = None) -> Optional[float]:
    """Best-effort float conversion that tolerates None/missing JSON fields."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_location(data: Dict) -> None:
    """
    Normalize GPS fields coming from the phone.

    A phone without a fix may omit coordinates or send 0,0. In that case we drop
    the coordinates so the dashboard never renders a dummy location. A real fix
    sets has_gps_fix=True and keeps the values.
    """
    lat = _to_float(data.get("latitude"))
    lon = _to_float(data.get("longitude"))
    claimed_fix = data.get("has_gps_fix")

    has_fix = lat is not None and lon is not None and not (lat == 0.0 and lon == 0.0)
    if claimed_fix is not None:
        has_fix = bool(claimed_fix) and has_fix

    data["has_gps_fix"] = has_fix
    data["latitude"] = lat if has_fix else None
    data["longitude"] = lon if has_fix else None
    data["accuracy"] = _to_float(data.get("accuracy"), 0.0) or 0.0


def get_local_lan_ips() -> List[str]:
    """Discovers non-loopback IPv4 addresses on the local Wi-Fi / LAN."""
    import subprocess
    import re
    ips: List[str] = []

    # Method 1: Parse Linux global scope IPv4 interfaces (works on any subnet: 192.168/10/172)
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "scope", "global"], text=True, timeout=2)
        for match in re.findall(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", out):
            if not match.startswith("127.") and match not in ips:
                ips.append(match)
    except Exception:
        pass

    # Method 2: UDP route probe (no packets sent over wire)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        primary_ip = s.getsockname()[0]
        s.close()
        if primary_ip and not primary_ip.startswith("127.") and primary_ip not in ips:
            ips.insert(0, primary_ip)
    except Exception:
        pass

    # Method 3: Hostname resolution fallback
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            addr = info[4][0]
            if addr and not addr.startswith("127.") and addr not in ips:
                ips.append(addr)
    except Exception:
        pass

    if not ips:
        ips.append("127.0.0.1")
    return ips


# ----------------- HR-IMU Dataset Engine -----------------

class HeartRateDatasetEngine:
    """
    Real-time HR-IMU dataset loader and synchronizer.

    Loads datasets/hr_imu_dataset.csv and streams synchronized BPM, RR-interval,
    and HRV RMSSD values to fuse with real-time smartphone accelerometer
    telemetry. Kept in server.py so the host server remains a small, self-contained
    module set (server + agent + database).
    """

    def __init__(self, csv_path: str = HR_DATASET_PATH):
        self.csv_path = csv_path
        self.scenarios: Dict[str, List[Dict[str, Any]]] = {}
        # Default to a realistic demo profile: first high-HR episode after ~9 s,
        # then irregular episodes roughly every 16-22 s (not a tight loop).
        self.active_scenario: str = "DEMO_REALISTIC_HR"
        self.sample_cursor: int = 0
        self.last_advance_time: float = time.time()
        self.sample_interval_sec: float = 1.0  # advance dataset row every 1.0s
        self.is_playing: bool = True

        # Rolling history of recent HR values for trend / delta analysis
        self.recent_bpm: deque = deque(maxlen=30)
        self.baseline_bpm: float = 72.0

        self._load_csv()

    def _load_csv(self):
        self.scenarios.clear()
        if not os.path.exists(self.csv_path):
            raise FileNotFoundError(f"Heart rate dataset not found at: {self.csv_path}")

        with open(self.csv_path, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                scenario = row["scenario"].strip()
                entry = {
                    "scenario": scenario,
                    "sample_idx": int(row["sample_idx"]),
                    "elapsed_sec": float(row["elapsed_sec"]),
                    "hr_bpm": float(row["hr_bpm"]),
                    "rr_interval_ms": float(row["rr_interval_ms"]),
                    "hrv_rmssd_ms": float(row["hrv_rmssd_ms"]),
                    "imu_ax_g": float(row["imu_ax_g"]),
                    "imu_ay_g": float(row["imu_ay_g"]),
                    "imu_az_g": float(row["imu_az_g"]),
                    "imu_total_ms2": float(row["imu_total_ms2"]),
                    "activity_label": row["activity_label"].strip(),
                    "is_emergency_hr": bool(int(row["is_emergency_hr"])),
                }
                self.scenarios.setdefault(scenario, []).append(entry)

        if self.active_scenario not in self.scenarios and self.scenarios:
            self.active_scenario = next(iter(self.scenarios.keys()))

    def list_scenarios(self) -> List[Dict[str, Any]]:
        summary = []
        for name, rows in self.scenarios.items():
            bpms = [r["hr_bpm"] for r in rows]
            summary.append({
                "scenario": name,
                "count": len(rows),
                "min_bpm": min(bpms),
                "max_bpm": max(bpms),
                "avg_bpm": round(sum(bpms) / len(bpms), 1),
                "sample_label": rows[-1]["activity_label"] if rows else name,
            })
        return summary

    def set_scenario(self, scenario_name: str):
        if scenario_name in self.scenarios:
            self.active_scenario = scenario_name
            self.sample_cursor = 0
            self.last_advance_time = time.time()
            self.is_playing = True
            return True
        return False

    def get_current_sample(self, advance_if_due: bool = True) -> Dict[str, Any]:
        rows = self.scenarios.get(self.active_scenario, [])
        if not rows:
            return {
                "scenario": "NONE",
                "hr_bpm": 72.0,
                "rr_interval_ms": 833.3,
                "hrv_rmssd_ms": 40.0,
                "activity_label": "No Dataset",
                "sample_idx": 0,
                "total_samples": 0,
                "hr_source": "DATASET_DEFAULT",
                "baseline_bpm": self.baseline_bpm,
                "bpm_delta": 0.0,
            }

        now = time.time()
        if advance_if_due and self.is_playing and (now - self.last_advance_time >= self.sample_interval_sec):
            self.sample_cursor = (self.sample_cursor + 1) % len(rows)
            self.last_advance_time = now

        row = rows[self.sample_cursor]
        # Subtle physiological beat-to-beat micro-jitter (+/- 0.8 BPM) so live monitor is realistic
        jitter = random.uniform(-0.8, 0.8)
        bpm = round(max(40.0, row["hr_bpm"] + jitter), 1)
        rr_ms = round(60000.0 / bpm, 1)

        self.recent_bpm.append(bpm)
        if self.active_scenario in ("BASELINE_REST", "NORMAL_WALKING"):
            # Slowly adapt personal resting baseline
            self.baseline_bpm = round(0.95 * self.baseline_bpm + 0.05 * bpm, 1)

        return {
            "scenario": row["scenario"],
            "sample_idx": self.sample_cursor + 1,
            "total_samples": len(rows),
            "hr_bpm": bpm,
            "rr_interval_ms": rr_ms,
            "hrv_rmssd_ms": row["hrv_rmssd_ms"],
            "activity_label": row["activity_label"],
            "dataset_imu_ms2": row["imu_total_ms2"],
            "hr_source": f"HR_IMU_DATASET:{row['scenario']}",
            "baseline_bpm": self.baseline_bpm,
            "bpm_delta": round(bpm - self.baseline_bpm, 1),
        }

    def get_next_full_imu_hr_packet(self, scenario_override: Optional[str] = None) -> Dict[str, Any]:
        """Returns a full synchronized HR + IMU row from the CSV for dataset replay testing."""
        target = scenario_override if scenario_override in self.scenarios else self.active_scenario
        rows = self.scenarios.get(target, [])
        if not rows:
            return {}
        idx = self.sample_cursor % len(rows)
        self.sample_cursor = (self.sample_cursor + 1) % len(rows)
        return dict(rows[idx])


# Initialize SQLite database
init_db()

# Initialize HR-IMU Dataset Engine & Multimodal Reasoning Agent
hr_dataset = HeartRateDatasetEngine()
agent = EmergencyDecisionAgent(
    # Safe zone is unset until the dashboard/user configures it (no dummy coords).
    safe_lat=None,
    safe_lon=None,
    safe_radius_meters=100.0,
    enable_safe_zone=True,
    # A fall event must reach 60/100 on the explainable fall signature.
    fall_score_threshold=60.0,
)

def current_thresholds() -> Dict[str, float]:
    return {
        "impact_threshold": agent.impact_threshold,
        "extreme_impact_threshold": agent.extreme_impact_threshold,
        "hr_threshold_bpm": agent.hr_threshold_bpm,
        "hr_duration_sec": agent.hr_duration_sec,
    }


# Active WebSocket connections
dashboard_sockets: Set[WebSocket] = set()
android_telemetry_sockets: Set[WebSocket] = set()
android_signaling_sockets: Set[WebSocket] = set()
dashboard_signaling_sockets: Set[WebSocket] = set()

# Latest cached system state
latest_telemetry: Dict = {}
latest_decision: Dict = {}
latest_webrtc_offer: Optional[str] = None
last_android_packet_time: float = 0.0


async def hr_dataset_heartbeat_loop():
    """
    Streams Heart Rate dataset updates to the Web Dashboard every 1.0s when no
    high-rate Android telemetry has arrived in the last 1.2s, keeping the
    Heart Rate Monitor graph alive and responsive.
    """
    while True:
        await asyncio.sleep(1.0)
        try:
            now = time.time()
            # If Android is actively streaming at 4Hz, /ws/telemetry handles broadcasts
            if (now - last_android_packet_time) > 1.2 and dashboard_sockets:
                hr_sample = hr_dataset.get_current_sample(advance_if_due=True)
                await broadcast_to_dashboards({
                    "type": "HR_DATASET_TICK",
                    "hr_sample": hr_sample,
                    "android_connected": len(android_telemetry_sockets) > 0,
                    "thresholds": current_thresholds(),
                })
        except Exception as e:
            logger.debug(f"HR heartbeat tick error: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    lan_ips = get_local_lan_ips()
    primary_ip = lan_ips[0]
    banner = (
        "\n" + "=" * 68 + "\n"
        "  AIoT EMERGENCY DETECTION & MULTIMODAL RESPONSE SERVER READY\n"
        + "=" * 68 + "\n"
        f"  Admin Web Dashboard (Local) : http://localhost:{SERVER_PORT}\n"
        f"  Server LAN IP (Enter in App): {primary_ip}\n"
        f"  Server Port                 : {SERVER_PORT}\n"
        f"  All Detected LAN IPs        : {', '.join(lan_ips)}\n"
        f"  HR Dataset Loaded           : {len(hr_dataset.scenarios)} scenarios\n"
        + "=" * 68 + "\n"
    )
    print(banner, flush=True)
    task = asyncio.create_task(hr_dataset_heartbeat_loop())
    yield
    task.cancel()


app = FastAPI(title="AIoT Emergency Response Host Server", lifespan=lifespan)

# Mount static and template directories
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")

os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(TEMPLATES_DIR, exist_ok=True)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)


# ----------------- Pydantic Models -----------------

class SafeZoneConfig(BaseModel):
    latitude: float
    longitude: float
    radius_meters: float
    enabled: bool


class ThresholdConfig(BaseModel):
    impact_threshold: float
    hr_threshold_bpm: float
    extreme_impact_threshold: Optional[float] = None
    hr_duration_sec: Optional[float] = None


class DatasetScenarioRequest(BaseModel):
    scenario: str
    is_playing: Optional[bool] = True


class RemoteCommand(BaseModel):
    action: str


class SimulationRequest(BaseModel):
    type: str = "FALL_TRIGGER"
    g_force: float = 38.0
    heart_rate_bpm: float = 148.0
    hrv_rmssd_ms: float = 11.5
    accel_x: float = 18.2
    accel_y: float = 12.1
    accel_z: float = 23.8
    latitude: float = 0.0
    longitude: float = 0.0
    in_safe_zone: bool = False
    trigger_source: str = "MANUAL_TEST"
    # Optional phone-side fall signature (B2). Missing values fall back to a
    # legacy impact-only evaluation for old simulations.
    impact_peak_g: Optional[float] = None
    impact_duration_ms: Optional[float] = None
    impact_impulse: Optional[float] = None
    free_fall_detected: Optional[bool] = None
    free_fall_ms: Optional[float] = None
    post_impact_stillness: Optional[bool] = None
    post_impact_std_dev: Optional[float] = None
    orientation_change_deg: Optional[float] = None
    pickup_detected: Optional[bool] = None
    exercise_cadence: Optional[bool] = None
    time_to_stillness_ms: Optional[float] = None


# ----------------- HTTP Routes -----------------

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    """Serves the Admin Web Dashboard UI with detected openSUSE LAN IP."""
    lan_ips = get_local_lan_ips()
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "server_ip": lan_ips[0],
            "all_server_ips": ", ".join(lan_ips),
            "server_port": SERVER_PORT,
            "safe_lat": agent.safe_lat,
            "safe_lon": agent.safe_lon,
            "safe_radius": agent.safe_radius_meters,
            "safe_zone_enabled": agent.enable_safe_zone,
            "safe_zone_configured": agent.safe_zone_configured,
            **current_thresholds(),
            "scenarios": hr_dataset.list_scenarios(),
            "active_scenario": hr_dataset.active_scenario,
        },
    )


@app.get("/api/health")
async def health_check():
    """Used by the Android client 'Test Connection' button to verify connectivity."""
    lan_ips = get_local_lan_ips()
    return {
        "status": "ok",
        "server_ip": lan_ips[0],
        "all_ips": lan_ips,
        "port": SERVER_PORT,
        "active_hr_scenario": hr_dataset.active_scenario,
        **current_thresholds(),
        "safe_zone": {
            "lat": agent.safe_lat,
            "lon": agent.safe_lon,
            "radius_m": agent.safe_radius_meters,
            "enabled": agent.enable_safe_zone,
            "configured": agent.safe_zone_configured,
        },
    }


@app.get("/api/decisions")
async def get_decisions():
    """Retrieve recent AI agent decisions from SQLite."""
    return JSONResponse(get_recent_decisions(limit=50))


@app.get("/api/telemetry")
async def get_telemetry():
    """Retrieve recent sensor telemetry from SQLite."""
    return JSONResponse(get_recent_telemetry(limit=60))


@app.get("/api/dataset/scenarios")
async def get_dataset_scenarios():
    """List available Heart Rate + IMU dataset scenarios."""
    return {
        "active_scenario": hr_dataset.active_scenario,
        "is_playing": hr_dataset.is_playing,
        "scenarios": hr_dataset.list_scenarios(),
    }


@app.post("/api/dataset/scenario")
async def set_dataset_scenario(req: DatasetScenarioRequest):
    """Switch the live Heart Rate dataset stream scenario."""
    ok = hr_dataset.set_scenario(req.scenario)
    if req.is_playing is not None:
        hr_dataset.is_playing = req.is_playing
    if not ok:
        return JSONResponse({"status": "error", "message": f"Unknown scenario: {req.scenario}"}, status_code=400)

    sample = hr_dataset.get_current_sample(advance_if_due=False)
    await broadcast_to_dashboards({
        "type": "HR_DATASET_TICK",
        "hr_sample": sample,
        "android_connected": len(android_telemetry_sockets) > 0,
    })
    logger.info(f"HR Dataset scenario switched to: {req.scenario} (HR ~ {sample['hr_bpm']} BPM)")
    return {"status": "ok", "active_scenario": req.scenario, "sample": sample}


@app.post("/api/config/safezone")
async def update_safe_zone(config: SafeZoneConfig):
    """Update Safe Zone Geofence parameters dynamically."""
    agent.safe_lat = config.latitude
    agent.safe_lon = config.longitude
    agent.safe_radius_meters = config.radius_meters
    agent.enable_safe_zone = config.enabled
    logger.info(f"Safe zone updated: {config.latitude}, {config.longitude} (r={config.radius_meters}m, enabled={config.enabled})")

    await broadcast_to_dashboards({
        "type": "CONFIG_UPDATE",
        "safe_lat": agent.safe_lat,
        "safe_lon": agent.safe_lon,
        "safe_radius": agent.safe_radius_meters,
        "safe_zone_enabled": agent.enable_safe_zone,
    })
    return {"status": "success", "message": "Safe Zone configuration updated."}


@app.post("/api/config/thresholds")
async def update_thresholds(cfg: ThresholdConfig):
    """Apply the detector settings together so a rejected update changes nothing."""
    try:
        agent.configure_thresholds(
            cfg.impact_threshold,
            cfg.extreme_impact_threshold if cfg.extreme_impact_threshold is not None else agent.extreme_impact_threshold,
            cfg.hr_threshold_bpm,
            cfg.hr_duration_sec if cfg.hr_duration_sec is not None else agent.hr_duration_sec,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    thresholds = current_thresholds()
    logger.info("Agent thresholds updated: %s", thresholds)
    await broadcast_to_dashboards({"type": "THRESHOLD_UPDATE", **thresholds})
    return {"status": "success", **thresholds}


@app.post("/api/simulate")
async def run_server_simulation(sim: SimulationRequest):
    """Executes a multimodal simulation directly through the AI Reasoning Agent."""
    global latest_telemetry, latest_decision
    data = sim.model_dump()
    data["device_id"] = "dashboard_sim"
    data["hr_source"] = "SIMULATION_MODE"
    _normalize_location(data)

    log_telemetry(data)
    decision = agent.evaluate(data)
    latest_telemetry = data
    latest_decision = decision

    await broadcast_to_dashboards({
        "type": "LIVE_TELEMETRY",
        "telemetry": data,
        "decision": decision,
        "hr_sample": {
            "scenario": "SIMULATION",
            "hr_bpm": data["heart_rate_bpm"],
            "rr_interval_ms": round(60000.0 / max(40.0, data["heart_rate_bpm"]), 1),
            "hrv_rmssd_ms": data["hrv_rmssd_ms"],
            "baseline_bpm": hr_dataset.baseline_bpm,
            "bpm_delta": round(data["heart_rate_bpm"] - hr_dataset.baseline_bpm, 1),
            "activity_label": "Simulated Biometric Spike" if data["heart_rate_bpm"] >= agent.hr_threshold_bpm else "Simulated Normal HR",
            "hr_source": "SIMULATION_MODE",
        },
    })

    # If simulation triggered TRUE_EMERGENCY and a real phone is connected, optionally alert
    if decision.get("should_wake_android"):
        await notify_android_wakeup(decision)

    return {"status": "ok", "decision": decision}


@app.post("/api/command")
async def send_command(cmd: RemoteCommand):
    """Relay admin remote control command to connected Android client."""
    if cmd.action == "CANCEL_EMERGENCY":
        agent.resolve_incident()
    msg = json.dumps({"type": "command", "action": cmd.action})
    sent_count = 0
    for ws in list(android_signaling_sockets):
        try:
            await ws.send_text(msg)
            sent_count += 1
        except Exception:
            pass
    logger.info(f"Dispatched command '{cmd.action}' to {sent_count} Android clients.")
    return {"status": "dispatched", "recipients": sent_count, "command": cmd.action}


async def notify_android_wakeup(decision: Dict):
    """Instructs connected Android clients on /ws/telemetry to wake up EmergencyActivity."""
    payload = json.dumps({
        "type": "AGENT_DECISION",
        "action": "TRIGGER_EMERGENCY_CALL",
        "decision": decision,
    })
    for ws in list(android_telemetry_sockets):
        try:
            await ws.send_text(payload)
        except Exception:
            android_telemetry_sockets.discard(ws)


# ----------------- WebSockets: Telemetry & Decision Stream -----------------

@app.websocket("/ws/telemetry")
async def ws_telemetry_endpoint(websocket: WebSocket):
    """
    Receives real-time motion (accelerometer) + GPS (+ optional fake Test Mode HR)
    from Android. Fuses with live HR-IMU dataset stream when Android uses dataset sync,
    evaluates through the Multimodal Reasoning Agent, and returns decision + synced BPM.
    """
    await websocket.accept()
    android_telemetry_sockets.add(websocket)
    client_host = websocket.client.host if websocket.client else "unknown"
    logger.info(f"Android Client ({client_host}) connected to /ws/telemetry")

    global latest_telemetry, latest_decision, last_android_packet_time
    try:
        while True:
            text = await websocket.receive_text()
            data = json.loads(text)
            last_android_packet_time = time.time()

            # Drop dummy/missing coordinates so no fake location reaches the UI.
            _normalize_location(data)

            # Fuse with HR-IMU Dataset unless Android Test Mode sent an explicit fake HR override
            hr_mode = data.get("hr_source", "DATASET_SYNC")
            hr_sample = hr_dataset.get_current_sample(advance_if_due=True)

            if hr_mode == LIVE_HR_SOURCE:
                effective_hr = live_heart_rate(data)
                data["heart_rate_bpm"] = effective_hr or 0.0
                data["hrv_rmssd_ms"] = 0.0  # Android's BPM sensor does not measure HRV.
                hr_sample_for_ui = {
                    "hr_bpm": effective_hr,
                    "hr_source": LIVE_HR_SOURCE,
                    "activity_label": "Android heart-rate sensor",
                }
            elif hr_mode == "FAKE_TEST_HR" and float(data.get("heart_rate_bpm", 0.0)) > 0:
                # Use the Android Test Mode's simulated heart rate
                effective_hr = float(data["heart_rate_bpm"])
                hr_sample_for_ui = {
                    **hr_sample,
                    "hr_bpm": effective_hr,
                    "rr_interval_ms": round(60000.0 / max(40.0, effective_hr), 1),
                    "hr_source": "ANDROID_TEST_MODE",
                    "activity_label": "Android Test Mode HR",
                    "bpm_delta": round(effective_hr - hr_dataset.baseline_bpm, 1),
                }
            else:
                # Sync real-time Android motion with the active HR-IMU Dataset stream
                data["heart_rate_bpm"] = hr_sample["hr_bpm"]
                data["hrv_rmssd_ms"] = hr_sample["hrv_rmssd_ms"]
                data["hr_source"] = hr_sample["hr_source"]
                hr_sample_for_ui = hr_sample

            latest_telemetry = data

            # Log fused telemetry
            log_telemetry(data)

            # Evaluate through Multimodal AI Reasoning Agent
            decision = agent.evaluate(data, hr_stream=websocket)
            latest_decision = decision

            # Reply back to Android with synced BPM + Reasoning Agent Decision
            ack_payload = {
                "type": "AGENT_DECISION",
                "synced_hr_bpm": data["heart_rate_bpm"],
                "hr_source": data["hr_source"],
                "agent_state": decision["state"],
                "action": "TRIGGER_EMERGENCY_CALL" if decision["should_wake_android"] else "MONITOR",
                "decision": decision,
                "thresholds": current_thresholds(),
            }
            await websocket.send_text(json.dumps(ack_payload))

            # Broadcast live fused telemetry + decision to all Admin Web Dashboards
            await broadcast_to_dashboards({
                "type": "LIVE_TELEMETRY",
                "telemetry": data,
                "decision": decision,
                "hr_sample": hr_sample_for_ui,
                "android_connected": True,
                "client_ip": client_host,
            })

    except WebSocketDisconnect:
        android_telemetry_sockets.discard(websocket)
        logger.warning(f"Android Client ({client_host}) disconnected from /ws/telemetry")
        await broadcast_to_dashboards({
            "type": "ANDROID_STATUS",
            "android_connected": len(android_telemetry_sockets) > 0,
        })
    except Exception as e:
        android_telemetry_sockets.discard(websocket)
        logger.error(f"Error in telemetry websocket: {e}")
    finally:
        agent.reset_heart_rate(websocket)


@app.websocket("/ws/dashboard")
async def ws_dashboard_endpoint(websocket: WebSocket):
    """Broadcast channel for the Admin Web Dashboard UI."""
    await websocket.accept()
    dashboard_sockets.add(websocket)
    logger.info(f"Admin Dashboard connected to /ws/dashboard. Total clients: {len(dashboard_sockets)}")

    hr_sample = hr_dataset.get_current_sample(advance_if_due=False)
    await websocket.send_text(json.dumps({
        "type": "INITIAL_STATE",
        "telemetry": latest_telemetry,
        "decision": latest_decision,
        "hr_sample": {
            "hr_bpm": latest_telemetry.get("heart_rate_bpm"),
            "hr_source": LIVE_HR_SOURCE,
            "activity_label": "Android heart-rate sensor",
        } if latest_telemetry.get("hr_source") == LIVE_HR_SOURCE else hr_sample,
        "thresholds": current_thresholds(),
        "android_connected": len(android_telemetry_sockets) > 0,
        "safe_zone": {
            "lat": agent.safe_lat,
            "lon": agent.safe_lon,
            "radius_m": agent.safe_radius_meters,
            "enabled": agent.enable_safe_zone,
            "configured": agent.safe_zone_configured,
        },
    }))

    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        dashboard_sockets.discard(websocket)
        logger.info("Admin Dashboard disconnected from /ws/dashboard")


async def broadcast_to_dashboards(payload: Dict):
    text = json.dumps(payload)
    for ws in list(dashboard_sockets):
        try:
            await ws.send_text(text)
        except Exception:
            dashboard_sockets.discard(ws)


# ----------------- WebSockets: WebRTC Audio/Video Signaling -----------------

@app.websocket("/ws/signaling")
async def ws_signaling_endpoint(websocket: WebSocket, peer: Optional[str] = "unknown"):
    """
    Handles WebRTC signaling (SDP offer/answer, ICE candidates) and remote commands
    between Android client (?peer=android) and Admin Dashboard (?peer=dashboard).
    """
    await websocket.accept()
    global latest_webrtc_offer

    if peer == "android":
        android_signaling_sockets.add(websocket)
        logger.info(f"Android client connected to WebRTC signaling. Total: {len(android_signaling_sockets)}")
        for ws in list(dashboard_signaling_sockets):
            try:
                await ws.send_text(json.dumps({"type": "command", "action": "STATUS:CAMERA_CONNECTED"}))
            except Exception:
                pass
    elif peer == "dashboard":
        dashboard_signaling_sockets.add(websocket)
        logger.info(f"Dashboard connected to WebRTC signaling. Total: {len(dashboard_signaling_sockets)}")
        if latest_webrtc_offer:
            try:
                await websocket.send_text(latest_webrtc_offer)
            except Exception:
                pass
    else:
        logger.info(f"Unknown peer connected to signaling: {peer}")

    try:
        while True:
            text = await websocket.receive_text()
            data = json.loads(text)
            msg_type = data.get("type", "")

            if peer == "android":
                if msg_type == "offer":
                    latest_webrtc_offer = text
                elif msg_type == "command" and data.get("action") == "CANCEL_EMERGENCY":
                    latest_webrtc_offer = None
                    agent.resolve_incident()

                for ws in list(dashboard_signaling_sockets):
                    try:
                        await ws.send_text(text)
                    except Exception:
                        dashboard_signaling_sockets.discard(ws)

            elif peer == "dashboard":
                if msg_type == "request_offer":
                    for ws in list(android_signaling_sockets):
                        try:
                            await ws.send_text(json.dumps({"type": "command", "action": "REGENERATE_OFFER"}))
                        except Exception:
                            pass
                elif msg_type == "command" and data.get("action") == "CANCEL_EMERGENCY":
                    latest_webrtc_offer = None
                    agent.resolve_incident()

                for ws in list(android_signaling_sockets):
                    try:
                        await ws.send_text(text)
                    except Exception:
                        android_signaling_sockets.discard(ws)

    except WebSocketDisconnect:
        if peer == "android":
            android_signaling_sockets.discard(websocket)
            logger.info("Android client disconnected from WebRTC signaling.")
            latest_webrtc_offer = None
        elif peer == "dashboard":
            dashboard_signaling_sockets.discard(websocket)
            logger.info("Dashboard disconnected from WebRTC signaling.")
    except Exception as e:
        logger.error(f"Signaling error: {e}")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=SERVER_PORT)
