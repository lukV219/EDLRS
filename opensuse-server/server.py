"""
server.py - FastAPI Host Server for AIoT Emergency Detection & Live Response System.
Runs on openSUSE Linux: handles WebSockets, WebRTC signaling, Multimodal AI Decision Agent
(Motion + HR-IMU Dataset + GPS), LAN IP discovery, and SQLite logging.
"""

import asyncio
import json
import logging
import os
import socket
import time
from contextlib import asynccontextmanager, suppress
from typing import Any, Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from database import init_db, log_telemetry, get_recent_decisions, get_recent_telemetry
from decision_agent import EmergencyDecisionAgent
from hr_dataset import HeartRateDatasetEngine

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


# Initialize SQLite database
init_db()

# Initialize HR-IMU Dataset Engine & Multimodal Reasoning Agent
hr_dataset = HeartRateDatasetEngine(HR_DATASET_PATH)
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
# Ordered by most recent real telemetry, with location scoped to each connected phone.
android_telemetry_sockets: Dict[WebSocket, Dict] = {}
playback_changed = asyncio.Event()
playback_dispatches: Set[asyncio.Task] = set()
android_signaling_sockets: Set[WebSocket] = set()
dashboard_signaling_sockets: Set[WebSocket] = set()

# Latest cached system state
latest_telemetry: Dict = {}
latest_decision: Dict = {}
latest_webrtc_offer: Optional[str] = None


def apply_csv_heart_rate(data: Dict, sample: Dict) -> None:
    data["heart_rate_bpm"] = sample["hr_bpm"] or 0.0
    data["hrv_rmssd_ms"] = sample["hrv_rmssd_ms"] or 0.0
    data["hr_source"] = sample["hr_source"]


def dispatch_playback_message(coroutine):
    task = asyncio.create_task(coroutine)
    playback_dispatches.add(task)
    task.add_done_callback(playback_dispatches.discard)


def play_csv_sample(now: float):
    """Evaluate one scheduled sample before dispatching network messages."""
    global latest_decision
    playback = hr_dataset.advance(now)
    if playback is None:
        return
    if playback.interrupted or playback.looped:
        # A new lap starts a fresh timer, while an all-high profile stays consumed
        # until a low sample, missing sample, or playback interruption rearms it.
        agent.reset_heart_rate(rearm=playback.interrupted)

    target = next(
        (ws for ws, location in reversed(android_telemetry_sockets.items()) if location),
        next(reversed(android_telemetry_sockets), None),
    )
    data = {"type": "HR_DATASET_SAMPLE", **android_telemetry_sockets.get(target, {})}
    apply_csv_heart_rate(data, playback.data)
    decision = agent.evaluate(data, replayed_at=playback.scheduled_at)
    payload = {"type": "HR_DATASET_TICK", "hr_sample": playback.data}
    if decision["action"] != "EMERGENCY_LATCHED":
        latest_decision = decision
        payload["decision"] = decision
    if decision["should_wake_android"]:
        dispatch_playback_message(asyncio.to_thread(agent.trigger_host_audible_alert))
        if target is not None:
            dispatch_playback_message(notify_android_wakeup(decision, target))
    if dashboard_sockets:
        dispatch_playback_message(broadcast_playback_sample(payload))


async def broadcast_playback_sample(payload: Dict):
    # A stalled dashboard must not delay the next CSV slot or build up a backlog.
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(broadcast_to_dashboards(payload), timeout=1.0)


async def hr_dataset_playback_loop():
    while True:
        playback_changed.clear()
        play_csv_sample(time.monotonic())
        next_sample_at = hr_dataset.next_sample_at
        if next_sample_at is None:
            await playback_changed.wait()
        else:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(playback_changed.wait(), max(0, next_sample_at - time.monotonic()))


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
    task = asyncio.create_task(hr_dataset_playback_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        pending = tuple(playback_dispatches)
        for dispatch in pending:
            dispatch.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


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
    try:
        changed = hr_dataset.configure(req.scenario, req.is_playing, time.monotonic())
    except ValueError as exc:
        return JSONResponse({"status": "error", "message": str(exc)}, status_code=400)

    if changed:
        agent.reset_heart_rate()
        playback_changed.set()
        await broadcast_to_dashboards({
            "type": "DATASET_CONFIG",
            "scenario": hr_dataset.active_scenario,
            "is_playing": hr_dataset.is_playing,
            "hr_sample": None if hr_dataset.is_playing else hr_dataset.get_current_sample(),
        })
    return {"status": "ok", "active_scenario": req.scenario, "sample": hr_dataset.get_current_sample()}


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
    apply_csv_heart_rate(data, hr_dataset.get_current_sample())
    _normalize_location(data)

    log_telemetry(data)
    decision = agent.evaluate(data)
    latest_telemetry = data
    latest_decision = decision

    await broadcast_to_dashboards({
        "type": "LIVE_TELEMETRY",
        "telemetry": data,
        "decision": decision,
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


async def notify_android_wakeup(decision: Dict, target: Optional[WebSocket] = None):
    """Instructs connected Android clients on /ws/telemetry to wake up EmergencyActivity."""
    payload = json.dumps({
        "type": "AGENT_DECISION",
        "action": "TRIGGER_EMERGENCY_CALL",
        "synced_hr_bpm": decision["heart_rate_bpm"],
        "hr_source": decision["hr_source"],
        "agent_state": decision["state"],
        "decision": decision,
    })
    targets = (target,) if target is not None else tuple(android_telemetry_sockets)
    for ws in targets:
        try:
            await ws.send_text(payload)
        except Exception:
            android_telemetry_sockets.pop(ws, None)


# ----------------- WebSockets: Telemetry & Decision Stream -----------------

@app.websocket("/ws/telemetry")
async def ws_telemetry_endpoint(websocket: WebSocket):
    """
    Receives Android motion and GPS, attaches the current CSV sample, and
    evaluates motion events. CSV playback has its own clock.
    """
    await websocket.accept()
    android_telemetry_sockets[websocket] = {}
    client_host = websocket.client.host if websocket.client else "unknown"
    logger.info(f"Android Client ({client_host}) connected to /ws/telemetry")

    global latest_telemetry, latest_decision
    try:
        while True:
            text = await websocket.receive_text()
            data = json.loads(text)

            # Drop dummy/missing coordinates so no fake location reaches the UI.
            _normalize_location(data)

            if data.get("type", "TELEMETRY") == "TELEMETRY":
                android_telemetry_sockets.pop(websocket, None)
                android_telemetry_sockets[websocket] = {
                    key: data[key]
                    for key in ("latitude", "longitude", "has_gps_fix", "in_safe_zone")
                    if key in data
                }

            apply_csv_heart_rate(data, hr_dataset.get_current_sample())
            latest_telemetry = data

            # Log fused telemetry
            log_telemetry(data)

            # Evaluate through Multimodal AI Reasoning Agent
            decision = agent.evaluate(data)
            if decision["action"] != "EMERGENCY_LATCHED":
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
                "android_connected": True,
                "client_ip": client_host,
            })

    except WebSocketDisconnect:
        android_telemetry_sockets.pop(websocket, None)
        logger.warning(f"Android Client ({client_host}) disconnected from /ws/telemetry")
        await broadcast_to_dashboards({
            "type": "ANDROID_STATUS",
            "android_connected": len(android_telemetry_sockets) > 0,
        })
    except Exception as e:
        android_telemetry_sockets.pop(websocket, None)
        logger.error(f"Error in telemetry websocket: {e}")


@app.websocket("/ws/dashboard")
async def ws_dashboard_endpoint(websocket: WebSocket):
    """Broadcast channel for the Admin Web Dashboard UI."""
    await websocket.accept()
    dashboard_sockets.add(websocket)
    logger.info(f"Admin Dashboard connected to /ws/dashboard. Total clients: {len(dashboard_sockets)}")

    hr_sample = hr_dataset.get_current_sample()
    await websocket.send_text(json.dumps({
        "type": "INITIAL_STATE",
        "telemetry": latest_telemetry,
        "decision": latest_decision,
        "hr_sample": hr_sample,
        "is_playing": hr_dataset.is_playing,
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
