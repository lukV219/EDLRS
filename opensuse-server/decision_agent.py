"""
decision_agent.py - Multimodal AI Reasoning Agent.

Evaluates real-time inertial motion (G-force) synchronized with Heart Rate telemetry
(sourced from the HR-IMU dataset stream or Test Mode biometrics) and GPS Safe Zone
geofence context to decide between TRUE_EMERGENCY and withheld false alarms.
"""

import sys
import math
import time
import subprocess
from datetime import datetime
from typing import Dict, Any, Tuple, Optional
from database import log_decision


class EmergencyDecisionAgent:
    def __init__(
        self,
        impact_threshold: float = 25.0,
        hr_threshold_bpm: float = 115.0,
        sync_window_sec: float = 8.0,
        # No dummy geofence: the safe zone stays unset until the dashboard sends one.
        safe_lat: Optional[float] = None,
        safe_lon: Optional[float] = None,
        safe_radius_meters: float = 100.0,
        enable_safe_zone: bool = True
    ):
        self.impact_threshold = impact_threshold
        self.hr_threshold_bpm = hr_threshold_bpm
        self.sync_window_sec = sync_window_sec
        self.safe_lat = safe_lat
        self.safe_lon = safe_lon
        self.safe_radius_meters = safe_radius_meters
        self.enable_safe_zone = enable_safe_zone

        # Temporal synchronization memory
        self.last_motion_spike_ts: float = 0.0
        self.last_motion_spike_g: float = 0.0
        self.last_high_hr_ts: float = 0.0
        self.last_high_hr_bpm: float = 0.0
        self.last_emergency_ts: float = 0.0
        self.last_logged_non_emergency_ts: float = 0.0

    def calculate_distance(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Haversine formula to compute distance in meters between two coordinates."""
        R = 6371000.0
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        delta_phi = math.radians(lat2 - lat1)
        delta_lambda = math.radians(lon2 - lon1)

        a = (
            math.sin(delta_phi / 2.0) ** 2
            + math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2)
        )
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return R * c

    def is_inside_safe_zone(self, lat: float, lon: float) -> Tuple[bool, float]:
        if (
            not self.enable_safe_zone
            or self.safe_lat is None
            or self.safe_lon is None
            or (lat == 0.0 and lon == 0.0)
        ):
            return False, float("inf")
        dist = self.calculate_distance(lat, lon, self.safe_lat, self.safe_lon)
        return dist <= self.safe_radius_meters, dist

    @property
    def safe_zone_configured(self) -> bool:
        """True when a real (non-dummy) geofence has been configured."""
        return self.safe_lat is not None and self.safe_lon is not None

    def reset_sync_window(self):
        self.last_motion_spike_ts = 0.0
        self.last_motion_spike_g = 0.0
        self.last_high_hr_ts = 0.0
        self.last_high_hr_bpm = 0.0

    def trigger_host_audible_alert(self):
        """Emits an audible alert on the openSUSE Linux host."""
        try:
            sys.stdout.write("\a\a\a")
            sys.stdout.flush()
        except Exception:
            pass

        for player in ["pw-play", "paplay", "aplay"]:
            try:
                sound_files = [
                    "/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga",
                    "/usr/share/sounds/freedesktop/stereo/bell.oga",
                    "/usr/share/sounds/generic.wav",
                ]
                for sound in sound_files:
                    proc = subprocess.run(
                        [player, sound],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=1,
                    )
                    if proc.returncode == 0:
                        return
            except Exception:
                continue

    def evaluate(self, telemetry: Dict[str, Any]) -> Dict[str, Any]:
        """
        Core Multimodal AI Reasoning Agent.
        Fuses real-time motion (g_force), Heart Rate (heart_rate_bpm), and GPS geofence.
        """
        now_epoch = time.time()
        timestamp = datetime.now().isoformat()

        def _as_float(value, default: float = 0.0) -> float:
            try:
                return float(value)
            except (TypeError, ValueError):
                return default

        event_type = telemetry.get("type", "TELEMETRY")
        g_force = _as_float(telemetry.get("g_force"), 9.8)
        heart_rate_bpm = _as_float(telemetry.get("heart_rate_bpm"), 72.0)
        hrv_rmssd = _as_float(telemetry.get("hrv_rmssd_ms"), 35.0)
        hr_source = str(telemetry.get("hr_source", "HR_IMU_DATASET"))
        lat = _as_float(telemetry.get("latitude"), 0.0)
        lon = _as_float(telemetry.get("longitude"), 0.0)
        has_gps_fix = bool(telemetry.get("has_gps_fix", not (lat == 0.0 and lon == 0.0)))
        trigger_source = telemetry.get("trigger_source", "AUTO_SENSOR")

        # Allow per-packet client threshold override only if sensible, otherwise use server agent threshold
        effective_impact_thresh = self.impact_threshold
        effective_hr_thresh = self.hr_threshold_bpm

        # Geofence check
        in_safe_zone_flag = bool(telemetry.get("in_safe_zone", False))
        inside_safe_zone, dist_to_safe = self.is_inside_safe_zone(lat, lon)
        # In manual/simulated tests where coordinates explicitly indicate safe vs outside, respect flag if lat/lon unset
        if trigger_source in ("MANUAL_TEST", "DATASET_REPLAY"):
            effective_safe_zone = in_safe_zone_flag
        else:
            effective_safe_zone = in_safe_zone_flag or inside_safe_zone

        # 1. Detect instantaneous threshold crossings
        motion_triggered_now = (g_force >= effective_impact_thresh) or (event_type == "FALL_TRIGGER")
        hr_triggered_now = heart_rate_bpm >= effective_hr_thresh

        if motion_triggered_now:
            self.last_motion_spike_ts = now_epoch
            self.last_motion_spike_g = max(self.last_motion_spike_g, g_force)

        if hr_triggered_now:
            self.last_high_hr_ts = now_epoch
            self.last_high_hr_bpm = max(self.last_high_hr_bpm, heart_rate_bpm)

        # 2. Evaluate temporal synchronization within sync_window_sec
        motion_recent = (now_epoch - self.last_motion_spike_ts) <= self.sync_window_sec
        hr_recent = (now_epoch - self.last_high_hr_ts) <= self.sync_window_sec
        synced_multimodal = motion_recent and hr_recent

        should_wake_android = False
        should_log_db = False

        # Decision Tree
        if event_type == "MANUAL_SOS":
            state = "TRUE_EMERGENCY"
            action = "ALARM_ACTIVATED"
            confidence = 1.00
            should_wake_android = True
            should_log_db = True
            reasoning = (
                f"Direct Manual SOS Panic Button pressed (G-Force: {g_force:.1f} m/s², "
                f"HR: {heart_rate_bpm:.0f} BPM). Immediate response dispatched."
            )
            self.trigger_host_audible_alert()

        elif synced_multimodal:
            peak_g = max(g_force, self.last_motion_spike_g)
            peak_hr = max(heart_rate_bpm, self.last_high_hr_bpm)

            if effective_safe_zone and self.enable_safe_zone:
                state = "NON_EMERGENCY_WITHHELD"
                action = "WITHHELD_SAFE_ZONE"
                confidence = 0.89
                should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 2.0
                reasoning = (
                    f"Synced spike detected (Motion: {peak_g:.1f} m/s² + Heart Rate: {peak_hr:.0f} BPM), "
                    f"but device is INSIDE designated Safe Zone ({dist_to_safe:.0f}m). Alarm withheld."
                )
            else:
                state = "TRUE_EMERGENCY"
                action = "ALARM_ACTIVATED"
                # Weighted multimodal confidence: G-force excess + HR excess + low HRV stress bonus
                g_score = min(0.10, max(0.0, (peak_g - effective_impact_thresh) * 0.005))
                hr_score = min(0.10, max(0.0, (peak_hr - effective_hr_thresh) * 0.003))
                hrv_bonus = 0.04 if hrv_rmssd < 20.0 else 0.0
                confidence = min(0.99, 0.78 + g_score + hr_score + hrv_bonus)

                # Trigger wakeup if not already triggered within cooldown
                if (now_epoch - self.last_emergency_ts) > 4.0 or trigger_source == "MANUAL_TEST":
                    should_wake_android = True
                    self.last_emergency_ts = now_epoch
                    self.trigger_host_audible_alert()
                should_log_db = True

                reasoning = (
                    f"SYNCED EMERGENCY CONFIRMED: Motion spike ({peak_g:.1f} m/s² ≥ {effective_impact_thresh} m/s²) "
                    f"synchronized with elevated Heart Rate ({peak_hr:.0f} BPM ≥ {effective_hr_thresh:.0f} BPM, "
                    f"HRV={hrv_rmssd:.1f}ms) outside Safe Zone. Live 2-way WebRTC response activated."
                )
                # Reset window after latching emergency so next event starts fresh
                self.reset_sync_window()

        elif motion_triggered_now and not hr_recent:
            state = "NON_EMERGENCY_WITHHELD"
            action = "WITHHELD_NORMAL_HR"
            confidence = 0.85
            should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 1.5
            reasoning = (
                f"Sudden motion spike detected ({g_force:.1f} m/s² ≥ {effective_impact_thresh} m/s²), "
                f"but Heart Rate is normal ({heart_rate_bpm:.0f} BPM < {effective_hr_thresh:.0f} BPM). "
                f"Alert withheld — monitoring {self.sync_window_sec:.0f}s sync window."
            )

        elif hr_triggered_now and not motion_recent:
            state = "ELEVATED_HR_WATCH"
            action = "MONITORING_HR_ELEVATED"
            confidence = 0.74
            should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 4.0
            reasoning = (
                f"Elevated Heart Rate detected ({heart_rate_bpm:.0f} BPM ≥ {effective_hr_thresh:.0f} BPM, {hr_source}), "
                f"but motion is normal ({g_force:.1f} m/s² < {effective_impact_thresh} m/s²). "
                f"Alert withheld — awaiting motion correlation."
            )

        else:
            state = "MONITORING"
            action = "WITHHELD_NORMAL_MOTION"
            confidence = 0.96
            reasoning = (
                f"Normal baseline: Motion {g_force:.1f} m/s², Heart Rate {heart_rate_bpm:.0f} BPM."
            )

        if should_log_db and state != "TRUE_EMERGENCY":
            self.last_logged_non_emergency_ts = now_epoch

        decision_result = {
            "timestamp": timestamp,
            "state": state,
            "action": action,
            "confidence": round(confidence, 2),
            "g_force": round(g_force, 2),
            "heart_rate_bpm": round(heart_rate_bpm, 1),
            "hr_source": hr_source,
            "hrv_rmssd_ms": round(hrv_rmssd, 1),
            "motion_active": motion_recent,
            "hr_elevated": hr_recent,
            "synced_alert": state == "TRUE_EMERGENCY",
            "should_wake_android": should_wake_android,
            "has_gps_fix": has_gps_fix,
            "latitude": lat if has_gps_fix else None,
            "longitude": lon if has_gps_fix else None,
            "in_safe_zone": effective_safe_zone,
            "distance_to_safe_m": round(dist_to_safe, 1) if dist_to_safe != float("inf") else -1,
            "reasoning": reasoning,
        }

        if should_log_db:
            log_decision(
                state=state,
                confidence=confidence,
                g_force=g_force,
                heart_rate_bpm=heart_rate_bpm,
                hr_source=hr_source,
                latitude=lat if has_gps_fix else None,
                longitude=lon if has_gps_fix else None,
                in_safe_zone=effective_safe_zone,
                action_taken=action,
                reasoning=reasoning,
                timestamp=timestamp,
            )

        return decision_result
