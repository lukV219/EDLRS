"""Server-side playback for the HR-IMU CSV."""

import csv
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def _number(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


@dataclass
class PlaybackSample:
    data: dict
    scheduled_at: float
    looped: bool
    interrupted: bool


class HeartRateDatasetEngine:
    sample_interval_sec = 1.0

    def __init__(self, csv_path):
        csv_path = Path(csv_path).absolute()
        self.scenarios: dict[str, dict[int, dict]] = {}
        required_columns = {
            "scenario", "sample_idx", "hr_bpm", "rr_interval_ms",
            "hrv_rmssd_ms", "imu_total_ms2", "activity_label",
        }
        try:
            with csv_path.open(encoding="utf-8", newline="") as csv_file:
                reader = csv.DictReader(csv_file, strict=True)
                missing_columns = required_columns.difference(reader.fieldnames or [])
                if missing_columns:
                    raise ValueError(f"Missing columns: {', '.join(sorted(missing_columns))}")
                for row in reader:
                    scenario = (row["scenario"] or "").strip()
                    index = int(row["sample_idx"] or "-1")
                    if not scenario or index < 0:
                        raise ValueError(f"Invalid profile or sample index on line {reader.line_num}")
                    bpm = _number(row["hr_bpm"])
                    self.scenarios.setdefault(scenario, {})[index] = {
                        "hr_bpm": bpm if bpm is not None and bpm > 0 else None,
                        "rr_interval_ms": _number(row["rr_interval_ms"]),
                        "hrv_rmssd_ms": _number(row["hrv_rmssd_ms"]),
                        "dataset_imu_ms2": _number(row["imu_total_ms2"]),
                        "activity_label": (row["activity_label"] or "").strip(),
                    }
                if not self.scenarios:
                    raise ValueError("No playback samples found")
        except (OSError, ValueError, csv.Error) as exc:
            raise RuntimeError(f"Cannot load heart-rate CSV at {csv_path}: {exc}") from exc

        self.active_scenario = "DEMO_REALISTIC_HR"
        if self.active_scenario not in self.scenarios:
            self.active_scenario = next(iter(self.scenarios))
        self.is_playing = True
        self.baseline_bpm = 72.0
        self.sample_cursor = 0
        self.next_sample_at: Optional[float] = None
        self.current_sample = self._empty_sample()

    def _empty_sample(self) -> dict:
        return {
            "scenario": self.active_scenario,
            "sample_idx": 0,
            "total_samples": self._profile_length(),
            "hr_bpm": None,
            "hrv_rmssd_ms": None,
            "hr_source": f"HR_IMU_DATASET:{self.active_scenario}",
            "activity_label": "Waiting for CSV playback",
            "baseline_bpm": self.baseline_bpm,
        }

    def _profile_length(self) -> int:
        return max(self.scenarios.get(self.active_scenario, {}), default=-1) + 1

    def list_scenarios(self) -> list[dict]:
        summary = []
        for name, rows in self.scenarios.items():
            bpms = [row["hr_bpm"] for row in rows.values() if row["hr_bpm"] is not None]
            summary.append({
                "scenario": name,
                "count": len(rows),
                "min_bpm": min(bpms, default=None),
                "max_bpm": max(bpms, default=None),
                "avg_bpm": round(sum(bpms) / len(bpms), 1) if bpms else None,
                "sample_label": rows[max(rows)]["activity_label"],
            })
        return summary

    def configure(self, scenario: str, playing: Optional[bool], now: float) -> bool:
        """Apply a playback change and indicate whether the HR timer needs a reset."""
        if scenario not in self.scenarios:
            raise ValueError(f"Unknown scenario: {scenario}")
        changed_profile = scenario != self.active_scenario
        playing = self.is_playing if playing is None else playing
        if not changed_profile and playing == self.is_playing:
            return False
        if changed_profile:
            self.active_scenario = scenario
            self.sample_cursor = 0
            self.current_sample = self._empty_sample()
        self.is_playing = playing
        self.next_sample_at = now if playing else None
        return True

    def get_current_sample(self) -> dict:
        """Read the last published sample without advancing playback."""
        return self.current_sample

    def advance(self, now: float) -> Optional[PlaybackSample]:
        """Play one scheduled CSV slot, skipping slots missed during a scheduler interruption."""
        length = self._profile_length()
        if not self.is_playing or not length:
            return None
        due = now if self.next_sample_at is None else self.next_sample_at
        if now < due:
            return None

        missed = int((now - due) // self.sample_interval_sec)
        scheduled_at = due + missed * self.sample_interval_sec
        self.next_sample_at = scheduled_at + self.sample_interval_sec
        index = (self.sample_cursor + missed) % length
        looped = index == 0 and self.current_sample["sample_idx"] != 0
        self.sample_cursor = (index + 1) % length

        row = self.scenarios[self.active_scenario].get(index)
        bpm = row["hr_bpm"] if row is not None else None
        if bpm is not None and self.active_scenario in ("BASELINE_REST", "NORMAL_WALKING"):
            self.baseline_bpm = round(0.95 * self.baseline_bpm + 0.05 * bpm, 1)
        self.current_sample = {
            **self._empty_sample(),
            **(row or {"activity_label": "Missing CSV sample"}),
            "sample_idx": index + 1,
            "bpm_delta": round(bpm - self.baseline_bpm, 1) if bpm is not None else None,
        }
        return PlaybackSample(self.current_sample, scheduled_at, looped, interrupted=missed > 0)
