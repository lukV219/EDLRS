"""
decision_agent.py - Multimodal AI Reasoning Agent (v2).

The agent no longer treats "any G-force spike + high heart rate" as an emergency.
A fall is only considered when the phone sends a confirmed fall event
(`FALL_TRIGGER`) carrying a physical fall signature:

    impact peak, impact duration/impulse, free-fall phase, post-impact
    stillness, orientation change, pickup/motion after impact and rhythmic
    exercise cadence.

Those features are scored deterministically (0-100). The decision is explicit
and explainable: every factor that raised or lowered the score is reported.
Continuous live sensor HR and extreme raw acceleration can also start an
incident. Demo HR is display-only.

The agent also latches one incident at a time, so a single fall produces one
alarm/wakeup instead of a burst of emergency packets.
"""

import sys
import math
import time
import uuid
import subprocess
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Any, Tuple, Optional
from database import log_decision


# Telemetry keys that make up the phone-side fall signature (B2).
FALL_FEATURE_KEYS = (
    "impact_peak_g",
    "impact_duration_ms",
    "impact_impulse",
    "free_fall_detected",
    "free_fall_ms",
    "post_impact_stillness",
    "post_impact_std_dev",
    "orientation_change_deg",
    "pickup_detected",
    "exercise_cadence",
    "time_to_stillness_ms",
)

# HR sources that are synthetic/demo data and must never gate an alert.
SYNTHETIC_HR_PREFIXES = (
    "HR_IMU_DATASET",
    "DATASET_SYNC",
    "DATASET_DEFAULT",
    "SIMULATION_MODE",
    "ANDROID_TEST_MODE",
    "FAKE_TEST_HR",
)


DEFAULT_IMPACT_THRESHOLD = 35.0
DEFAULT_EXTREME_IMPACT_THRESHOLD = 60.0
DEFAULT_HR_THRESHOLD_BPM = 115.0
DEFAULT_HR_DURATION_SEC = 8.0
MAX_HR_SAMPLE_AGE_MS = 3000
LIVE_HR_SOURCE = "ANDROID_HEART_RATE"


@dataclass
class HighHeartRate:
    start_ms: float
    last_ms: float
    first_received: float
    last_received: float
    reported: bool = False


def live_heart_rate(telemetry: Dict[str, Any]) -> Optional[float]:
    """Use fresh, positive native sensor readings with a monotonic sample timestamp."""
    if telemetry.get("hr_source") != LIVE_HR_SOURCE:
        return None
    try:
        bpm = float(telemetry["heart_rate_bpm"])
        sample_ms = float(telemetry["hr_sample_elapsed_ms"])
        age_ms = float(telemetry["hr_sample_age_ms"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (
        not math.isfinite(bpm) or bpm <= 0
        or not math.isfinite(sample_ms) or sample_ms < 0
        or not 0 <= age_ms < MAX_HR_SAMPLE_AGE_MS
    ):
        return None
    return bpm


class EmergencyDecisionAgent:
    def __init__(
        self,
        impact_threshold: float = DEFAULT_IMPACT_THRESHOLD,
        hr_threshold_bpm: float = DEFAULT_HR_THRESHOLD_BPM,
        sync_window_sec: float = 8.0,
        # No dummy geofence: the safe zone stays unset until the dashboard sends one.
        safe_lat: Optional[float] = None,
        safe_lon: Optional[float] = None,
        safe_radius_meters: float = 100.0,
        enable_safe_zone: bool = True,
        # Fall-signature scoring (0-100).
        fall_score_threshold: float = 60.0,
        # One incident at a time; auto-expire only if the cancel is lost.
        incident_max_duration_sec: float = 180.0,
        exercise_window_sec: float = 10.0,
        exercise_min_spikes: int = 5,
        extreme_impact_threshold: float = DEFAULT_EXTREME_IMPACT_THRESHOLD,
        hr_duration_sec: float = DEFAULT_HR_DURATION_SEC,
    ):
        self.high_heart_rate: Dict[object, HighHeartRate] = {}
        self.configure_thresholds(impact_threshold, extreme_impact_threshold, hr_threshold_bpm, hr_duration_sec)
        self.sync_window_sec = sync_window_sec
        self.safe_lat = safe_lat
        self.safe_lon = safe_lon
        self.safe_radius_meters = safe_radius_meters
        self.enable_safe_zone = enable_safe_zone
        self.fall_score_threshold = fall_score_threshold
        self.incident_max_duration_sec = incident_max_duration_sec
        self.exercise_window_sec = exercise_window_sec
        self.exercise_min_spikes = exercise_min_spikes

        # Temporal memory for HR watch + exercise context (not fall triggering).
        self.last_motion_spike_ts: float = 0.0
        self.last_motion_spike_g: float = 0.0
        self.last_high_hr_ts: float = 0.0
        self.last_high_hr_bpm: float = 0.0
        self.last_logged_non_emergency_ts: float = 0.0
        self.motion_spike_history: deque = deque()

        # Incident latch: one fall -> one alarm -> one wakeup.
        self.incident_id: Optional[str] = None
        self.incident_started_ts: float = 0.0
        self.incident_active: bool = False
        self.incident_trigger_reason: Optional[str] = None

    def configure_thresholds(self, impact: float, extreme: float, bpm: float, duration: float) -> None:
        if not (math.isfinite(extreme) and 0 < impact < extreme):
            raise ValueError("Extreme impact threshold must exceed the positive ordinary impact threshold.")
        if not (math.isfinite(bpm) and bpm > 0 and 5 <= duration <= 10):
            raise ValueError("Enter a positive heart-rate threshold and a duration from 5 to 10 seconds.")
        if self.high_heart_rate and (bpm, duration) != (self.hr_threshold_bpm, self.hr_duration_sec):
            self.high_heart_rate.clear()
        self.impact_threshold = impact
        self.extreme_impact_threshold = extreme
        self.hr_threshold_bpm = bpm
        self.hr_duration_sec = duration

    def reset_heart_rate(self, stream: object) -> None:
        self.high_heart_rate.pop(stream, None)

    def _track_high_heart_rate(self, telemetry: Dict[str, Any], stream: object) -> Optional[HighHeartRate]:
        bpm = live_heart_rate(telemetry)
        if bpm is None or bpm < self.hr_threshold_bpm:
            self.reset_heart_rate(stream)
            return None
        sample_ms = float(telemetry["hr_sample_elapsed_ms"])
        now = time.monotonic()
        run = self.high_heart_rate.get(stream)
        if (
            run is None or sample_ms < run.last_ms
            or sample_ms - run.last_ms >= MAX_HR_SAMPLE_AGE_MS
            or (now - run.last_received) * 1000 >= MAX_HR_SAMPLE_AGE_MS
        ):
            self.high_heart_rate[stream] = HighHeartRate(start_ms=sample_ms, last_ms=sample_ms, first_received=now, last_received=now)
            return None
        if sample_ms == run.last_ms:
            return None  # Retransmitting the same sensor reading cannot advance the timer.
        run.last_ms = sample_ms
        run.last_received = now
        # A burst of queued packets must not stand in for a live observation window.
        if (
            not run.reported
            and run.last_ms - run.start_ms >= self.hr_duration_sec * 1000
            and now - run.first_received >= self.hr_duration_sec
        ):
            return run
        return None

    # ------------------------------------------------------------------
    # Geo helpers
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Incident lifecycle
    # ------------------------------------------------------------------
    def resolve_incident(self) -> None:
        """Clear the active incident (user pressed 'I am OK'/cancel)."""
        self.incident_active = False
        self.incident_id = None
        self.incident_started_ts = 0.0
        self.incident_trigger_reason = None

    def _latch_incident(self, now_epoch: float, trigger_reason: str) -> str:
        self.incident_active = True
        self.incident_started_ts = now_epoch
        self.incident_trigger_reason = trigger_reason
        self.incident_id = f"inc-{uuid.uuid4().hex[:8]}"
        return self.incident_id

    def _incident_still_valid(self, now_epoch: float) -> bool:
        if not self.incident_active:
            return False
        if now_epoch - self.incident_started_ts > self.incident_max_duration_sec:
            self.resolve_incident()
            return False
        return True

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

    # ------------------------------------------------------------------
    # Feature helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _as_float(value, default: Optional[float] = 0.0) -> Optional[float]:
        if value is None:
            return default
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _as_bool(value) -> Optional[bool]:
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True
            if lowered in ("false", "0", "no", "off"):
                return False
        return None

    @staticmethod
    def _is_synthetic_hr(hr_source: str) -> bool:
        source = (hr_source or "").upper()
        return any(source.startswith(prefix) for prefix in SYNTHETIC_HR_PREFIXES)

    def _record_motion_spike(self, now_epoch: float, g_force: float) -> None:
        if g_force < self.impact_threshold:
            return
        self.last_motion_spike_ts = now_epoch
        self.last_motion_spike_g = max(self.last_motion_spike_g, g_force)
        self.motion_spike_history.append(now_epoch)
        cutoff = now_epoch - max(self.exercise_window_sec, 12.0)
        while self.motion_spike_history and self.motion_spike_history[0] < cutoff:
            self.motion_spike_history.popleft()

    def _is_rhythmic_exercise(self, now_epoch: float) -> bool:
        """
        Repeated impact spikes with a steady cadence = walking/running/handling,
        not a single fall. Used as context/negative evidence, never as a trigger.
        """
        recent = [ts for ts in self.motion_spike_history if now_epoch - ts <= self.exercise_window_sec]
        if len(recent) < self.exercise_min_spikes:
            return False
        intervals = sorted(
            recent[i + 1] - recent[i]
            for i in range(len(recent) - 1)
            if recent[i + 1] > recent[i]
        )
        if not intervals:
            return False
        median = intervals[len(intervals) // 2]
        return 0.25 <= median <= 2.0

    def _score_fall_signature(self, telemetry: Dict[str, Any], exercise_cadence: bool) -> Tuple[float, Dict[str, Any], Dict[str, Any]]:
        """
        Deterministic, explainable fall score. Returns (score 0-100, factors,
        normalized features). Every weight is visible in `factors`.
        """
        peak = self._as_float(telemetry.get("impact_peak_g"), None)
        if peak is None:
            peak = self._as_float(telemetry.get("g_force"), 0.0)
        duration_ms = self._as_float(telemetry.get("impact_duration_ms"), None)
        impulse = self._as_float(telemetry.get("impact_impulse"), None)
        free_fall = self._as_bool(telemetry.get("free_fall_detected"))
        free_fall_ms = self._as_float(telemetry.get("free_fall_ms"), None)
        stillness = self._as_bool(telemetry.get("post_impact_stillness"))
        std_dev = self._as_float(telemetry.get("post_impact_std_dev"), None)
        orientation = self._as_float(telemetry.get("orientation_change_deg"), None)
        pickup = self._as_bool(telemetry.get("pickup_detected"))
        time_to_stillness = self._as_float(telemetry.get("time_to_stillness_ms"), None)

        factors: Dict[str, Any] = {}
        score = 0.0

        # Impact energy.
        if peak is not None and peak >= self.impact_threshold:
            impact_points = 30.0 + min(15.0, (peak - self.impact_threshold) * 0.5)
            factors["impact_peak"] = round(impact_points, 1)
            score += impact_points
        else:
            impact_points = max(0.0, (peak or 0.0) / max(1.0, self.impact_threshold) * 25.0)
            factors["impact_peak"] = round(impact_points, 1)
            score += impact_points

        # Free fall is the strongest single fall-specific signal.
        if free_fall is True:
            factors["free_fall"] = 25.0
            score += 25.0
            if free_fall_ms is not None and 100.0 <= free_fall_ms <= 600.0:
                factors["free_fall_duration"] = 5.0
                score += 5.0
        elif free_fall is False:
            factors["no_free_fall"] = -15.0
            score -= 15.0

        # Post-impact immobility.
        if stillness is True:
            factors["post_impact_stillness"] = 20.0
            score += 20.0
        elif stillness is False:
            factors["post_impact_motion"] = -10.0
            score -= 10.0

        # Impact shape: a short hard impulse is fall-like; a long chaotic
        # shake is more like handling or exercise.
        if duration_ms is not None:
            if 15.0 <= duration_ms <= 350.0:
                factors["impact_shape"] = 8.0
                score += 8.0
            elif duration_ms > 700.0:
                factors["impact_too_long"] = -12.0
                score -= 12.0

        if impulse is not None and impulse >= 4.0:
            factors["impact_impulse"] = min(5.0, impulse * 0.25)
            score += factors["impact_impulse"]

        # Body orientation usually changes in a fall. Phones dropped flat can
        # also rotate, so this is supporting evidence, not conclusive.
        if orientation is not None:
            if orientation >= 45.0:
                factors["orientation_change"] = 15.0
                score += 15.0
            elif orientation >= 25.0:
                factors["orientation_change"] = 8.0
                score += 8.0
            elif orientation < 10.0:
                factors["no_orientation_change"] = -5.0
                score -= 5.0

        # A phone that is picked up right after the impact is a drop, not a fall.
        if pickup is True:
            factors["pickup_after_impact"] = -35.0
            score -= 35.0

        if std_dev is not None and std_dev > 6.0:
            factors["unstable_after_impact"] = -15.0
            score -= 15.0

        if time_to_stillness is not None and time_to_stillness > 2500.0:
            factors["slow_to_settle"] = -5.0
            score -= 5.0

        # Rhythmic motion is strong evidence against a single fall unless the
        # free-fall phase proves the body actually dropped.
        if exercise_cadence and free_fall is not True:
            factors["exercise_cadence"] = -25.0
            score -= 25.0

        score = max(0.0, min(100.0, score))
        features = {
            "impact_peak_g": round(peak, 2) if peak is not None else None,
            "impact_duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
            "impact_impulse": round(impulse, 2) if impulse is not None else None,
            "free_fall_detected": free_fall,
            "free_fall_ms": round(free_fall_ms, 1) if free_fall_ms is not None else None,
            "post_impact_stillness": stillness,
            "post_impact_std_dev": round(std_dev, 2) if std_dev is not None else None,
            "orientation_change_deg": round(orientation, 1) if orientation is not None else None,
            "pickup_detected": pickup,
            "exercise_cadence": exercise_cadence,
            "time_to_stillness_ms": round(time_to_stillness, 1) if time_to_stillness is not None else None,
        }
        return score, factors, features

    # ------------------------------------------------------------------
    # Main evaluation
    # ------------------------------------------------------------------
    def evaluate(self, telemetry: Dict[str, Any], hr_stream: object = None) -> Dict[str, Any]:
        """
        Evaluate one telemetry packet or fall event.

        States:
          MONITORING            normal baseline
          ELEVATED_HR_WATCH     elevated HR being monitored
          NON_EMERGENCY_WITHHELD  fall-like event rejected by the signature/score
          TRUE_EMERGENCY        confirmed fall, manual SOS or independent sensor trigger
        """
        now_epoch = time.time()
        timestamp = datetime.now().isoformat()

        event_type = telemetry.get("type", "TELEMETRY")
        g_force = self._as_float(telemetry.get("g_force"), 9.8)
        g_force = 9.8 if g_force is None else g_force
        heart_rate_bpm = self._as_float(telemetry.get("heart_rate_bpm"), 72.0)
        heart_rate_bpm = 72.0 if heart_rate_bpm is None else heart_rate_bpm
        hrv_rmssd = self._as_float(telemetry.get("hrv_rmssd_ms"), 35.0)
        hrv_rmssd = 35.0 if hrv_rmssd is None else hrv_rmssd
        hr_source = str(telemetry.get("hr_source", "HR_IMU_DATASET"))
        lat = self._as_float(telemetry.get("latitude"), 0.0)
        lat = 0.0 if lat is None else lat
        lon = self._as_float(telemetry.get("longitude"), 0.0)
        lon = 0.0 if lon is None else lon
        has_gps_fix = bool(telemetry.get("has_gps_fix", not (lat == 0.0 and lon == 0.0)))
        trigger_source = telemetry.get("trigger_source", "AUTO_SENSOR")

        # Geofence check.
        in_safe_zone_flag = bool(telemetry.get("in_safe_zone", False))
        inside_safe_zone, dist_to_safe = self.is_inside_safe_zone(lat, lon)
        if trigger_source in ("MANUAL_TEST", "DATASET_REPLAY"):
            effective_safe_zone = in_safe_zone_flag
        else:
            effective_safe_zone = in_safe_zone_flag or inside_safe_zone

        high_hr_run = None
        extreme_peak = None
        if event_type == "TELEMETRY":
            stream = hr_stream if hr_stream is not None else telemetry.get("device_id", "default")
            high_hr_run = self._track_high_heart_rate(telemetry, stream)
            if trigger_source == "AUTO_SENSOR":
                peak = self._as_float(telemetry.get("acceleration_peak_mps2"), g_force)
                if math.isfinite(peak) and peak >= self.extreme_impact_threshold:
                    extreme_peak = peak

        # Preserve motion cadence and the elevated HR watch for fall evaluation.
        self._record_motion_spike(now_epoch, g_force)
        hr_triggered_now = heart_rate_bpm >= self.hr_threshold_bpm
        if hr_triggered_now:
            self.last_high_hr_ts = now_epoch
            self.last_high_hr_bpm = heart_rate_bpm

        hr_recent = (now_epoch - self.last_high_hr_ts) <= self.sync_window_sec
        motion_recent = (now_epoch - self.last_motion_spike_ts) <= self.sync_window_sec
        exercise_cadence = self._is_rhythmic_exercise(now_epoch) or (
            self._as_bool(telemetry.get("exercise_cadence")) is True
        )
        hr_used_for_decision = not self._is_synthetic_hr(hr_source)

        should_wake_android = False
        should_log_db = False
        risk_score = 0.0
        factors: Dict[str, Any] = {}
        features: Dict[str, Any] = {}
        active_incident = self._incident_still_valid(now_epoch)
        incident_id = self.incident_id
        if active_incident and high_hr_run:
            high_hr_run.reported = True

        # Explicit user cancel ends the current incident.
        if event_type in ("CANCEL_ALERT", "CANCEL_EMERGENCY"):
            self.resolve_incident()
            incident_id = None
            state = "MONITORING"
            action = "INCIDENT_RESOLVED"
            confidence = 1.0
            reasoning = "User cancelled the emergency. Incident closed; monitoring resumed."
            should_log_db = True

        elif event_type == "MANUAL_SOS" and not active_incident:
            # Manual panic button bypasses automatic suppression.
            incident_id = self._latch_incident(now_epoch, "MANUAL_SOS")
            state = "TRUE_EMERGENCY"
            action = "ALARM_ACTIVATED"
            confidence = 1.00
            risk_score = 100.0
            should_wake_android = True
            should_log_db = True
            reasoning = (
                f"Manual SOS panic button pressed (G-Force: {g_force:.1f} m/s², "
                f"HR: {heart_rate_bpm:.0f} BPM). Immediate response dispatched."
            )

        elif active_incident:
            # The incident stays latched until the user cancels or it expires.
            incident_id = self.incident_id
            state = "TRUE_EMERGENCY"
            action = "EMERGENCY_LATCHED"
            confidence = 1.0
            risk_score = 100.0
            reasoning = (
                f"Incident {self.incident_id} is still active. Alarm already dispatched; "
                f"holding the emergency state until the user cancels."
            )

        elif extreme_peak is not None or high_hr_run is not None:
            reasons = []
            if extreme_peak is not None:
                g_force = extreme_peak
                reasons.append(f"Extreme impact ({extreme_peak:.1f} m/s² ≥ {self.extreme_impact_threshold:g} m/s²)")
            if high_hr_run is not None:
                elapsed = (high_hr_run.last_ms - high_hr_run.start_ms) / 1000
                reasons.append(f"Sustained heart rate ({heart_rate_bpm:.1f} BPM ≥ {self.hr_threshold_bpm:g} BPM for {elapsed:.1f} s)")
            reasoning = " and ".join(reasons)
            if effective_safe_zone and self.enable_safe_zone:
                state = "NON_EMERGENCY_WITHHELD"
                action = "WITHHELD_SAFE_ZONE"
                confidence = 0.89
                should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 2.0
                reasoning += ". Inside Safe Zone. Alarm withheld per Safe Zone policy."
            else:
                if high_hr_run is not None:
                    high_hr_run.reported = True
                trigger = "EXTREME_IMPACT" if extreme_peak is not None else "SUSTAINED_HIGH_HR"
                incident_id = self._latch_incident(now_epoch, trigger)
                state = "TRUE_EMERGENCY"
                action = "ALARM_ACTIVATED"
                confidence = 1.0
                risk_score = 100.0
                should_wake_android = True
                should_log_db = True

        elif event_type == "FALL_TRIGGER":
            has_signature = any(telemetry.get(key) is not None for key in FALL_FEATURE_KEYS)
            risk_score, factors, features = self._score_fall_signature(telemetry, exercise_cadence)
            peak_g = features.get("impact_peak_g") or g_force

            if not has_signature:
                # Legacy simulations/tests may only send type + g_force.
                if peak_g >= self.impact_threshold:
                    risk_score = max(risk_score, 70.0 if trigger_source == "MANUAL_TEST" else 65.0)
                    factors["legacy_impact_event"] = round(risk_score, 1)
                else:
                    risk_score = min(risk_score, 35.0)
                    factors["below_impact_threshold"] = -20.0

            if effective_safe_zone and self.enable_safe_zone:
                state = "NON_EMERGENCY_WITHHELD"
                action = "WITHHELD_SAFE_ZONE"
                confidence = 0.89
                should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 2.0
                reasoning = (
                    f"Fall-like event (risk {risk_score:.0f}/100, impact {peak_g:.1f} m/s², "
                    f"HR {heart_rate_bpm:.0f} BPM) but the device is INSIDE the safe zone "
                    f"({dist_to_safe:.0f} m). Alarm withheld per safe-zone policy."
                )
            elif exercise_cadence and features.get("free_fall_detected") is not True:
                state = "NON_EMERGENCY_WITHHELD"
                action = "WITHHELD_EXERCISE"
                confidence = 0.84
                should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 1.5
                reasoning = (
                    f"Impact {peak_g:.1f} m/s² during rhythmic exercise cadence "
                    f"(no free-fall phase). Risk {risk_score:.0f}/100 — treated as "
                    f"exercise/handling, not a fall. HR {heart_rate_bpm:.0f} BPM is informational only."
                )
            elif risk_score >= self.fall_score_threshold:
                incident_id = self._latch_incident(now_epoch, "CONFIRMED_FALL")
                state = "TRUE_EMERGENCY"
                action = "ALARM_ACTIVATED"
                confidence = round(min(0.99, max(0.55, risk_score / 100.0)), 2)
                should_wake_android = True
                should_log_db = True
                factor_text = ", ".join(f"{k} {v:+.0f}" for k, v in factors.items())
                reasoning = (
                    f"FALL SIGNATURE CONFIRMED (risk {risk_score:.0f}/100 ≥ "
                    f"{self.fall_score_threshold:.0f}). Impact {peak_g:.1f} m/s², "
                    f"free-fall={features.get('free_fall_detected')}, "
                    f"stillness={features.get('post_impact_stillness')}, "
                    f"orientation={features.get('orientation_change_deg')}°. "
                    f"Factors: {factor_text}. HR {heart_rate_bpm:.0f} BPM "
                    f"({'real sensor' if hr_used_for_decision else 'demo/not used'})."
                )
            else:
                if features.get("pickup_detected") is True:
                    action = "WITHHELD_PICKUP"
                    confidence = 0.82
                    reason = "the phone was picked up right after the impact"
                elif features.get("free_fall_detected") is False:
                    action = "WITHHELD_NO_FALL_SIGNATURE"
                    confidence = 0.85
                    reason = "no free-fall phase was detected"
                else:
                    action = "WITHHELD_WEAK_SIGNATURE"
                    confidence = round(min(0.90, max(0.55, 1.0 - risk_score / 100.0)), 2)
                    reason = "the fall signature was too weak"
                state = "NON_EMERGENCY_WITHHELD"
                should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 1.5
                factor_text = ", ".join(f"{k} {v:+.0f}" for k, v in factors.items() if v)
                reasoning = (
                    f"Impact {peak_g:.1f} m/s² rejected: {reason}. Risk {risk_score:.0f}/100 "
                    f"< {self.fall_score_threshold:.0f}. Factors: {factor_text or 'none'}. "
                    f"HR {heart_rate_bpm:.0f} BPM is informational only."
                )

        elif hr_triggered_now and exercise_cadence:
            state = "ELEVATED_HR_WATCH"
            action = "MONITORING_EXERCISE"
            confidence = 0.82
            should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 4.0
            reasoning = (
                f"Elevated Heart Rate ({heart_rate_bpm:.0f} BPM ≥ {self.hr_threshold_bpm:.0f}) "
                f"with rhythmic exercise motion. Monitoring for a sustained live reading."
            )

        elif hr_triggered_now:
            state = "ELEVATED_HR_WATCH"
            action = "MONITORING_HR_ELEVATED"
            confidence = 0.74
            should_log_db = (now_epoch - self.last_logged_non_emergency_ts) > 4.0
            reasoning = (
                f"Elevated Heart Rate detected ({heart_rate_bpm:.0f} BPM ≥ "
                f"{self.hr_threshold_bpm:.0f} BPM, {hr_source}). Monitoring for a sustained live reading."
            )

        else:
            state = "MONITORING"
            action = "WITHHELD_NORMAL_MOTION"
            confidence = 0.96
            reasoning = (
                f"Normal baseline: Motion {g_force:.1f} m/s², Heart Rate {heart_rate_bpm:.0f} BPM. "
                f"No fall event; alarm stays off."
            )

        if should_wake_android:
            self.trigger_host_audible_alert()

        if should_log_db and state != "TRUE_EMERGENCY":
            self.last_logged_non_emergency_ts = now_epoch

        decision_result = {
            "timestamp": timestamp,
            "state": state,
            "action": action,
            "confidence": round(confidence, 2),
            "risk_score": round(risk_score, 1),
            "risk_threshold": self.fall_score_threshold,
            "factors": {k: round(float(v), 1) for k, v in factors.items()},
            "fall_features": features,
            "incident_id": incident_id,
            "trigger_reason": self.incident_trigger_reason,
            "incident_active": self.incident_active,
            "g_force": round(g_force, 2),
            "heart_rate_bpm": round(heart_rate_bpm, 1),
            "hr_source": hr_source,
            "hr_used_for_decision": hr_used_for_decision,
            "hrv_rmssd_ms": round(hrv_rmssd, 1),
            "motion_active": motion_recent,
            "hr_elevated": hr_recent,
            "exercise_cadence": exercise_cadence,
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
