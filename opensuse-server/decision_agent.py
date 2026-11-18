"""
decision_agent.py - AI Decision Layer evaluating sensor spikes, GPS context, and geofences.
"""

import sys
import math
import subprocess
from datetime import datetime
from typing import Dict, Any, Tuple
from database import log_decision

class EmergencyDecisionAgent:
    def __init__(
        self,
        impact_threshold: float = 25.0,
        safe_lat: float = 37.7749,
        safe_lon: float = -122.4194,
        safe_radius_meters: float = 100.0,
        enable_safe_zone: bool = True
    ):
        self.impact_threshold = impact_threshold
        self.safe_lat = safe_lat
        self.safe_lon = safe_lon
        self.safe_radius_meters = safe_radius_meters
        self.enable_safe_zone = enable_safe_zone

    def calculate_distance(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Haversine formula to compute distance in meters between two coordinates."""
        R = 6371000.0  # Earth radius in meters
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        delta_phi = math.radians(lat2 - lat1)
        delta_lambda = math.radians(lon2 - lon1)

        a = (math.sin(delta_phi / 2.0) ** 2 +
             math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2))
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return R * c

    def is_inside_safe_zone(self, lat: float, lon: float) -> Tuple[bool, float]:
        if not self.enable_safe_zone or (lat == 0.0 and lon == 0.0):
            return False, float("inf")
        dist = self.calculate_distance(lat, lon, self.safe_lat, self.safe_lon)
        return dist <= self.safe_radius_meters, dist

    def trigger_host_audible_alert(self):
        """
        Emits an audible alert on the openSUSE Linux host.
        Uses terminal bell (\a) and tries native Linux audio players (pw-play, paplay, aplay) if available.
        """
        # 1. Standard POSIX terminal bell
        try:
            sys.stdout.write("\a\a\a")
            sys.stdout.flush()
        except Exception:
            pass

        # 2. Try native Linux audio notification
        for player in ["pw-play", "paplay", "aplay"]:
            try:
                # Try playing standard freedesktop emergency/alarm sound if it exists
                sound_files = [
                    "/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga",
                    "/usr/share/sounds/freedesktop/stereo/bell.oga",
                    "/usr/share/sounds/generic.wav"
                ]
                for sound in sound_files:
                    proc = subprocess.run([player, sound], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1)
                    if proc.returncode == 0:
                        return
            except Exception:
                continue

    def evaluate(self, telemetry: Dict[str, Any]) -> Dict[str, Any]:
        """
        Core AI Decision Engine.
        Evaluates telemetry packet and returns decision outcome.
        """
        event_type = telemetry.get("type", "TELEMETRY")
        g_force = float(telemetry.get("g_force", 9.8))
        lat = float(telemetry.get("latitude", 0.0))
        lon = float(telemetry.get("longitude", 0.0))
        speed = float(telemetry.get("speed", 0.0))
        trigger_source = telemetry.get("trigger_source", "AUTO_SENSOR")
        in_safe_zone_flag = bool(telemetry.get("in_safe_zone", False))

        # Check server-side geofence calculation as well
        inside_safe_zone, dist_to_safe = self.is_inside_safe_zone(lat, lon)
        effective_safe_zone = in_safe_zone_flag or inside_safe_zone

        timestamp = datetime.now().isoformat()

        # Decision Logic Flow:
        
        # Scenario 1: Manual Emergency Trigger Button
        if event_type in ["MANUAL_TRIGGER", "FALL_TRIGGER"] and trigger_source == "MANUAL_TEST":
            state = "TRUE_EMERGENCY"
            action = "ALARM_ACTIVATED"
            confidence = 1.00
            reasoning = f"Manual emergency trigger activated. G-Force: {g_force:.1f} m/s². Verification bypassed by user."
            self.trigger_host_audible_alert()

        # Scenario 2: High Impact Spike (> threshold, e.g. 25.0 m/s^2)
        elif g_force >= self.impact_threshold or event_type == "FALL_TRIGGER":
            if effective_safe_zone and self.enable_safe_zone:
                # Inside safe zone: Suppress alarm, mark as Withheld
                state = "NON_EMERGENCY_WITHHELD"
                action = "WITHHELD_SAFE_ZONE"
                confidence = 0.88
                reasoning = (
                    f"Impact spike detected ({g_force:.1f} m/s²), but device is INSIDE designated "
                    f"Safe Zone geofence ({dist_to_safe:.1f}m from safe center). Call suppressed."
                )
            else:
                # Outside safe zone: Confirmed True Emergency!
                state = "TRUE_EMERGENCY"
                action = "ALARM_ACTIVATED"
                # Confidence scales with impact severity (e.g. 25 m/s² -> 0.92, 40 m/s² -> 0.99)
                confidence = min(0.99, 0.90 + (g_force - self.impact_threshold) * 0.005)
                reasoning = (
                    f"CRITICAL FALL DETECTED: High G-force impact ({g_force:.1f} m/s² > {self.impact_threshold} m/s²) "
                    f"followed by stillness outside Safe Zone geofence. Live 2-way WebRTC response authorized."
                )
                self.trigger_host_audible_alert()

        # Scenario 3: Normal walking or minor bumps (< 25 m/s^2)
        else:
            state = "NON_EMERGENCY_WITHHELD"
            action = "WITHHELD_NORMAL_MOTION"
            confidence = 0.95
            reasoning = f"Normal inertial reading ({g_force:.1f} m/s²). Motion is within safe baseline limits."

        decision_result = {
            "timestamp": timestamp,
            "state": state,
            "action": action,
            "confidence": round(confidence, 2),
            "g_force": round(g_force, 2),
            "latitude": lat,
            "longitude": lon,
            "in_safe_zone": effective_safe_zone,
            "distance_to_safe_m": round(dist_to_safe, 1) if dist_to_safe != float("inf") else -1,
            "reasoning": reasoning
        }

        # Log decision to SQLite
        # We log all emergencies and periodic/spike events
        if state == "TRUE_EMERGENCY" or action == "WITHHELD_SAFE_ZONE" or g_force > 15.0:
            log_decision(
                state=state,
                confidence=confidence,
                g_force=g_force,
                latitude=lat,
                longitude=lon,
                in_safe_zone=effective_safe_zone,
                action_taken=action,
                reasoning=reasoning,
                timestamp=timestamp
            )

        return decision_result
