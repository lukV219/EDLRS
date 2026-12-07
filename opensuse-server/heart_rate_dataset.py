"""
heart_rate_dataset.py - Real-Time HR-IMU Dataset Loader & Synchronizer.

Loads the multimodal Heart Rate + IMU dataset (datasets/hr_imu_dataset.csv,
modeled after the IEEE Access HR-IMU / HIFD physiological fall-detection dataset)
and streams synchronized BPM, RR-interval, and HRV RMSSD values to fuse with
real-time smartphone accelerometer telemetry.
"""

import csv
import os
import random
import time
from collections import deque
from typing import Dict, Any, List, Optional

DATASET_PATH = os.path.join(os.path.dirname(__file__), "datasets", "hr_imu_dataset.csv")


class HeartRateDatasetEngine:
    def __init__(self, csv_path: str = DATASET_PATH):
        self.csv_path = csv_path
        self.scenarios: Dict[str, List[Dict[str, Any]]] = {}
        self.active_scenario: str = "BASELINE_REST"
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
