"""
server.py - FastAPI Host Server for AIoT Emergency Detection & Live Response System.
Runs on openSUSE Linux: handles WebSockets, WebRTC signaling, AI decision agent, and SQLite logging.
"""

import json
import logging
from typing import Dict, List, Set, Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from database import init_db, log_telemetry, get_recent_decisions, get_recent_telemetry
from decision_agent import EmergencyDecisionAgent

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("AIoT_Server")

app = FastAPI(title="AIoT Emergency Response Host Server")

# Initialize SQLite database
init_db()

# Mount static and template directories
import os
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")

os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(TEMPLATES_DIR, exist_ok=True)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)

# Initialize AI Decision Agent with default Safe Zone (Campus/Home)
agent = EmergencyDecisionAgent(
    impact_threshold=25.0,
    safe_lat=37.7749,
    safe_lon=-122.4194,
    safe_radius_meters=100.0,
    enable_safe_zone=True
)

# Active WebSocket connections
dashboard_sockets: Set[WebSocket] = set()
android_signaling_sockets: Set[WebSocket] = set()
dashboard_signaling_sockets: Set[WebSocket] = set()

# Latest cached system state
latest_telemetry: Dict = {}
latest_decision: Dict = {}
latest_webrtc_offer: Optional[str] = None

class SafeZoneConfig(BaseModel):
    latitude: float
    longitude: float
    radius_meters: float
    enabled: bool

class RemoteCommand(BaseModel):
    action: str  # "SWITCH_CAMERA", "TOGGLE_FLASH", "CANCEL_EMERGENCY"

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)

@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    """Serves the Admin Web Dashboard UI."""
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "safe_lat": agent.safe_lat,
            "safe_lon": agent.safe_lon,
            "safe_radius": agent.safe_radius_meters,
            "safe_zone_enabled": agent.enable_safe_zone
        }
    )

@app.get("/api/decisions")
async def get_decisions():
    """Retrieve recent AI agent decisions from SQLite."""
    return JSONResponse(get_recent_decisions(limit=50))

@app.get("/api/telemetry")
async def get_telemetry():
    """Retrieve recent sensor telemetry from SQLite."""
    return JSONResponse(get_recent_telemetry(limit=60))

@app.post("/api/config/safezone")
async def update_safe_zone(config: SafeZoneConfig):
    """Update Safe Zone Geofence parameters dynamically."""
    agent.safe_lat = config.latitude
    agent.safe_lon = config.longitude
    agent.safe_radius_meters = config.radius_meters
    agent.enable_safe_zone = config.enabled
    logger.info(f"Safe zone updated: {config.latitude}, {config.longitude} (r={config.radius_meters}m, enabled={config.enabled})")
    
    # Broadcast configuration update to connected dashboards
    await broadcast_to_dashboards({
        "type": "CONFIG_UPDATE",
        "safe_lat": agent.safe_lat,
        "safe_lon": agent.safe_lon,
        "safe_radius": agent.safe_radius_meters,
        "safe_zone_enabled": agent.enable_safe_zone
    })
    return {"status": "success", "message": "Safe Zone configuration updated."}

@app.post("/api/command")
async def send_command(cmd: RemoteCommand):
    """Relay admin remote control command to connected Android client."""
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

# ----------------- WebSockets: Telemetry & Decision Stream -----------------

@app.websocket("/ws/telemetry")
async def ws_telemetry_endpoint(websocket: WebSocket):
    """
    Receives continuous motion (accelerometer) + GPS telemetry packets from Android.
    Evaluates them through the AI Decision Agent and broadcasts them to the dashboard.
    """
    await websocket.accept()
    logger.info("Android Client connected to /ws/telemetry")
    global latest_telemetry, latest_decision
    try:
        while True:
            text = await websocket.receive_text()
            data = json.loads(text)
            latest_telemetry = data
            
            # Log raw telemetry
            log_telemetry(data)
            
            # Evaluate telemetry with AI Decision Agent
            decision = agent.evaluate(data)
            latest_decision = decision
            
            # Broadcast live sensor data + AI decision to connected dashboards
            payload = {
                "type": "LIVE_TELEMETRY",
                "telemetry": data,
                "decision": decision
            }
            await broadcast_to_dashboards(payload)
            
    except WebSocketDisconnect:
        logger.warning("Android Client disconnected from /ws/telemetry")
    except Exception as e:
        logger.error(f"Error in telemetry websocket: {e}")

@app.websocket("/ws/dashboard")
async def ws_dashboard_endpoint(websocket: WebSocket):
    """
    Broadcast channel for the Admin Web Dashboard UI to receive live telemetry,
    live accelerometer charts, and AI decision events.
    """
    await websocket.accept()
    dashboard_sockets.add(websocket)
    logger.info(f"Admin Dashboard connected to /ws/dashboard. Total clients: {len(dashboard_sockets)}")
    
    # Send initial state
    if latest_telemetry or latest_decision:
        await websocket.send_text(json.dumps({
            "type": "INITIAL_STATE",
            "telemetry": latest_telemetry,
            "decision": latest_decision
        }))
        
    try:
        while True:
            # Keep-alive ping/pong
            await websocket.receive_text()
    except WebSocketDisconnect:
        dashboard_sockets.remove(websocket)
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
        # Notify dashboard that device is connected
        for ws in list(dashboard_signaling_sockets):
            try:
                await ws.send_text(json.dumps({"type": "command", "action": "STATUS:CAMERA_CONNECTED"}))
            except Exception:
                pass
    elif peer == "dashboard":
        dashboard_signaling_sockets.add(websocket)
        logger.info(f"Dashboard connected to WebRTC signaling. Total: {len(dashboard_signaling_sockets)}")
        # If there is a cached active offer, send it immediately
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

            # Relay messages between Android and Dashboard
            if peer == "android":
                if msg_type == "offer":
                    latest_webrtc_offer = text
                elif msg_type == "command" and data.get("action") == "CANCEL_EMERGENCY":
                    latest_webrtc_offer = None

                # Android -> Dashboard (offer, candidate, cancel alert)
                for ws in list(dashboard_signaling_sockets):
                    try:
                        await ws.send_text(text)
                    except Exception:
                        dashboard_signaling_sockets.discard(ws)

            elif peer == "dashboard":
                if msg_type == "request_offer":
                    # Ask all android clients to re-send offer
                    for ws in list(android_signaling_sockets):
                        try:
                            await ws.send_text(json.dumps({"type": "command", "action": "REGENERATE_OFFER"}))
                        except Exception:
                            pass
                elif msg_type == "command" and data.get("action") == "CANCEL_EMERGENCY":
                    latest_webrtc_offer = None

                # Dashboard -> Android (answer, candidate, remote command)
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
    # Bind to 0.0.0.0 so both the local Linux machine and Android device on local Wi-Fi can connect
    uvicorn.run(app, host="0.0.0.0", port=8000)
