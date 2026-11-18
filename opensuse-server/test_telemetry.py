#!/usr/bin/env python3
"""
test_telemetry.py - CLI tool to simulate Android 16 client telemetry streams to openSUSE host.
Tests:
1. Normal walking accelerometer stream
2. High-impact fall (> 25 m/s²) outside Safe Zone -> True Emergency
3. High-impact fall inside Safe Zone -> Withheld Non-Emergency
4. Remote command listener
"""

import sys
import json
import time
import math
import random
import asyncio

try:
    import websockets
except ImportError:
    print("Error: 'websockets' module not found. Run 'pip install websockets' first.")
    sys.exit(1)

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000
TELEMETRY_WS = f"ws://{SERVER_HOST}:{SERVER_PORT}/ws/telemetry"
SIGNALING_WS = f"ws://{SERVER_HOST}:{SERVER_PORT}/ws/signaling?peer=android"

async def simulate_normal_walk(duration_seconds=5):
    print(f"\n[+] Simulating normal walking pattern ({duration_seconds}s)...")
    async with websockets.connect(TELEMETRY_WS) as ws:
        start = time.time()
        while time.time() - start < duration_seconds:
            t = time.time()
            # 1g baseline with walking oscillation
            ax = 1.0 * math.sin(t * 3) + random.uniform(-0.3, 0.3)
            ay = 1.5 * math.cos(t * 3) + random.uniform(-0.3, 0.3)
            az = 9.8 + 2.0 * math.sin(t * 6) + random.uniform(-0.4, 0.4)
            g_force = math.sqrt(ax**2 + ay**2 + az**2)

            payload = {
                "type": "TELEMETRY",
                "timestamp": int(time.time() * 1000),
                "device_id": "simulated_android_16",
                "g_force": round(g_force, 2),
                "accel_x": round(ax, 2),
                "accel_y": round(ay, 2),
                "accel_z": round(az, 2),
                "latitude": 37.7750,
                "longitude": -122.4195,
                "in_safe_zone": True,
                "distance_to_safe_zone_m": 15.0,
                "trigger_source": "AUTO_SENSOR"
            }
            await ws.send(json.dumps(payload))
            await asyncio.sleep(0.25)
    print("[✓] Normal walking simulation complete.")

async def simulate_hard_fall_outside_safe_zone():
    print("\n[!] Simulating HARD IMPACT FALL (>25 m/s²) OUTSIDE Safe Zone (True Emergency)...")
    async with websockets.connect(TELEMETRY_WS) as ws:
        # Step 1: Free fall drop
        print("  -> Phase 1: Free fall drop (G-force < 4 m/s²)...")
        drop_payload = {
            "type": "TELEMETRY",
            "timestamp": int(time.time() * 1000),
            "device_id": "simulated_android_16",
            "g_force": 2.8,
            "accel_x": 0.5, "accel_y": 0.5, "accel_z": 2.7,
            "latitude": 37.7855, "longitude": -122.4010,
            "in_safe_zone": False, "distance_to_safe_zone_m": 1850.0
        }
        await ws.send(json.dumps(drop_payload))
        await asyncio.sleep(0.3)

        # Step 2: High G impact spike (>25 m/s²)
        impact_g = 34.6
        print(f"  -> Phase 2: HARD IMPACT COLLISION ({impact_g} m/s²)...")
        impact_payload = {
            "type": "FALL_TRIGGER",
            "timestamp": int(time.time() * 1000),
            "device_id": "simulated_android_16",
            "g_force": impact_g,
            "accel_x": 18.5, "accel_y": 14.2, "accel_z": 25.6,
            "latitude": 37.7855, "longitude": -122.4010,
            "in_safe_zone": False, "distance_to_safe_zone_m": 1850.0,
            "trigger_source": "AUTO_SENSOR"
        }
        await ws.send(json.dumps(impact_payload))
        await asyncio.sleep(0.5)

        # Step 3: Stillness
        print("  -> Phase 3: Post-impact stillness (1.5s immobility)...")
        for _ in range(5):
            still_payload = {
                "type": "TELEMETRY",
                "timestamp": int(time.time() * 1000),
                "device_id": "simulated_android_16",
                "g_force": 9.81,
                "accel_x": 0.1, "accel_y": 0.1, "accel_z": 9.8,
                "latitude": 37.7855, "longitude": -122.4010,
                "in_safe_zone": False, "distance_to_safe_zone_m": 1850.0
            }
            await ws.send(json.dumps(still_payload))
            await asyncio.sleep(0.3)

    print("[✓] True emergency trigger simulation sent to openSUSE host.")

async def simulate_fall_inside_safe_zone():
    print("\n[i] Simulating Impact Spike INSIDE Safe Zone (Expected: Withheld Non-Emergency)...")
    async with websockets.connect(TELEMETRY_WS) as ws:
        impact_payload = {
            "type": "FALL_TRIGGER",
            "timestamp": int(time.time() * 1000),
            "device_id": "simulated_android_16",
            "g_force": 29.2,
            "accel_x": 14.5, "accel_y": 11.2, "accel_z": 22.6,
            "latitude": 37.7749, "longitude": -122.4194, # Exactly at safe zone center
            "in_safe_zone": True,
            "distance_to_safe_zone_m": 5.0,
            "trigger_source": "AUTO_SENSOR"
        }
        await ws.send(json.dumps(impact_payload))
    print("[✓] Safe zone impact sent. Host AI agent should withhold alarm.")

async def test_remote_signaling():
    print(f"\n[+] Connecting to WebRTC signaling endpoint as Android client: {SIGNALING_WS}")
    async with websockets.connect(SIGNALING_WS) as ws:
        # Send mock offer
        mock_offer = {
            "type": "offer",
            "sdp": "v=0\r\no=- 12345 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\na=sendrecv\r\n"
        }
        await ws.send(json.dumps(mock_offer))
        print("  -> Sent mock WebRTC Offer. Waiting for Admin answer or remote commands (10s)...")
        
        try:
            while True:
                msg = await asyncio.wait_for(ws.recv(), timeout=6.0)
                data = json.loads(msg)
                print(f"  [<- Received from Admin Host]: {data}")
        except asyncio.TimeoutError:
            print("  [i] Signaling wait finished.")

async def main():
    print("=" * 70)
    print(" AIoT Emergency Detection System - Simulation Test Client")
    print(f" Target Host: {SERVER_HOST}:{SERVER_PORT}")
    print("=" * 70)

    try:
        await simulate_normal_walk(duration_seconds=3)
        await asyncio.sleep(1)
        await simulate_fall_inside_safe_zone()
        await asyncio.sleep(1)
        await simulate_hard_fall_outside_safe_zone()
        await asyncio.sleep(1)
        await test_remote_signaling()
        print("\n[✓] All simulation tests completed successfully.")
    except Exception as e:
        print(f"\n[-] Error connecting to host server: {e}")
        print("    Ensure the openSUSE server is running: python3 server.py")

if __name__ == "__main__":
    asyncio.run(main())
