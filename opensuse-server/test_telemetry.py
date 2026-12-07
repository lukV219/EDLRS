#!/usr/bin/env python3
"""
test_telemetry.py - CLI tool to test multimodal telemetry (Real-Time Motion + HR)
against the openSUSE Host Reasoning Agent.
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
    print("Error: 'websockets' module not found. Activate venv first.")
    sys.exit(1)

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000
TELEMETRY_WS = f"ws://{SERVER_HOST}:{SERVER_PORT}/ws/telemetry"


async def send_and_read(ws, payload: dict):
    await ws.send(json.dumps(payload))
    reply = json.loads(await ws.recv())
    return reply


async def main():
    print("=" * 70)
    print(" AIoT Multimodal Emergency Detection - Reasoning Agent Test Client")
    print(f" Target Host: {SERVER_HOST}:{SERVER_PORT}")
    print("=" * 70)

    async with websockets.connect(TELEMETRY_WS) as ws:
        # 1. Normal walking (Synced with active HR dataset)
        print("\n[1] Normal walking (real-time motion + dataset HR sync)...")
        for i in range(4):
            ax = 0.8 * math.sin(i)
            ay = 1.1 * math.cos(i)
            az = 9.8 + random.uniform(-0.5, 0.5)
            g = math.sqrt(ax**2 + ay**2 + az**2)
            reply = await send_and_read(ws, {
                "type": "TELEMETRY",
                "timestamp": int(time.time() * 1000),
                "device_id": "cli_test_android",
                "g_force": round(g, 2),
                "accel_x": round(ax, 2),
                "accel_y": round(ay, 2),
                "accel_z": round(az, 2),
                "hr_source": "DATASET_SYNC",
                "latitude": 37.7750,
                "longitude": -122.4195,
                "in_safe_zone": True,
            })
            print(f"    -> Motion={g:.1f} m/s², DatasetHR={reply['synced_hr_bpm']} BPM, State={reply['agent_state']}")
            await asyncio.sleep(0.3)

        # 2. Sudden Motion Spike + Normal HR (False Alarm Test)
        print("\n[2] Testing Motion Spike (30.5 m/s²) + Normal HR (74 BPM)...")
        reply = await send_and_read(ws, {
            "type": "FALL_TRIGGER",
            "timestamp": int(time.time() * 1000),
            "device_id": "cli_test_android",
            "g_force": 30.5,
            "heart_rate_bpm": 74.0,
            "hr_source": "FAKE_TEST_HR",
            "latitude": 37.7855,
            "longitude": -122.4010,
            "in_safe_zone": False,
            "trigger_source": "MANUAL_TEST",
        })
        print(f"    -> State={reply['agent_state']}, Action={reply['action']}")
        print(f"       Reasoning: {reply['decision']['reasoning']}")

        await asyncio.sleep(0.5)

        # 3. Synced Fall + High HR Outside Safe Zone (True Emergency!)
        print("\n[3] Testing Synced Fall (34.2 m/s²) + High HR (152 BPM) Outside Safe Zone...")
        reply = await send_and_read(ws, {
            "type": "FALL_TRIGGER",
            "timestamp": int(time.time() * 1000),
            "device_id": "cli_test_android",
            "g_force": 34.2,
            "heart_rate_bpm": 152.0,
            "hrv_rmssd_ms": 10.2,
            "hr_source": "FAKE_TEST_HR",
            "latitude": 37.7855,
            "longitude": -122.4010,
            "in_safe_zone": False,
            "trigger_source": "MANUAL_TEST",
        })
        print(f"    -> State={reply['agent_state']}, Action={reply['action']}, Confidence={reply['decision']['confidence']}")
        print(f"       Reasoning: {reply['decision']['reasoning']}")

    print("\n[✓] All multimodal tests completed.")


if __name__ == "__main__":
    asyncio.run(main())
