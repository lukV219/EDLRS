"""CSV playback and sustained heart-rate regression tests."""

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from decision_agent import EmergencyDecisionAgent
from hr_dataset import HeartRateDatasetEngine


DATASET = Path(__file__).parent / "datasets" / "hr_imu_dataset.csv"


class HeartRatePlaybackTests(unittest.TestCase):
    def setUp(self):
        self.agent = EmergencyDecisionAgent()
        patcher = patch("decision_agent.log_decision")
        self.log = patcher.start()
        self.addCleanup(patcher.stop)
        alarm = patch.object(EmergencyDecisionAgent, "trigger_host_audible_alert")
        alarm.start()
        self.addCleanup(alarm.stop)

    def play(self, engine, now, **context):
        sample = engine.advance(now)
        self.assertIsNotNone(sample)
        if sample.interrupted or sample.looped:
            self.agent.reset_heart_rate(rearm=sample.interrupted)
        self.assertIs(engine.get_current_sample(), sample.data)
        return self.agent.evaluate({
            "type": "HR_DATASET_SAMPLE",
            "heart_rate_bpm": sample.data["hr_bpm"],
            "hr_source": sample.data["hr_source"],
            **context,
        }, replayed_at=sample.scheduled_at)

    def synthetic_profile(self, profiles):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "samples.csv"
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["scenario", "sample_idx", "hr_bpm", "rr_interval_ms",
                             "hrv_rmssd_ms", "imu_total_ms2", "activity_label"])
            for profile, bpms in profiles.items():
                for index, bpm in enumerate(bpms):
                    if bpm != "missing":
                        writer.writerow([profile, index, bpm, "", "", 9.8, "test"])
        return HeartRateDatasetEngine(path)

    def test_real_high_profile_supports_every_configured_whole_second_duration(self):
        for duration in range(5, 11):
            with self.subTest(duration=duration):
                self.agent = EmergencyDecisionAgent(hr_duration_sec=duration)
                engine = HeartRateDatasetEngine(DATASET)
                engine.configure("TEST_SUSTAINED_HIGH", True, 100)
                for second in range(12):
                    decision = self.play(engine, 100 + second)
                    self.assertEqual(decision["should_wake_android"], second == duration)
                    if second == duration:
                        self.assertEqual(decision["trigger_reason"], "SUSTAINED_HIGH_HR")
                        self.assertEqual(decision["g_force"], 9.8)
                        self.assertEqual(decision["heart_rate_bpm"], engine.get_current_sample()["hr_bpm"])
                        self.assertIn("SUSTAINED_HIGH_HR", self.log.call_args.kwargs["reasoning"])
                    self.assertIsNone(engine.advance(100 + second))
                self.play(engine, 112)
                self.assertFalse(self.agent.hr_reported)

    def test_repository_profiles_use_csv_bpm_and_timestamps(self):
        profiles = {}
        with DATASET.open(encoding="utf-8", newline="") as csv_file:
            for row in csv.DictReader(csv_file):
                profiles.setdefault(row["scenario"], []).append(row)

        engine = HeartRateDatasetEngine(DATASET)
        self.assertEqual({item["scenario"] for item in engine.list_scenarios()}, set(profiles))
        for profile, rows in profiles.items():
            with self.subTest(profile=profile):
                engine.configure(profile, True, 100)
                for row in rows:
                    scheduled_at = 100 + float(row["elapsed_sec"])
                    sample = engine.advance(scheduled_at)
                    self.assertIsNotNone(sample)
                    self.assertEqual(sample.scheduled_at, scheduled_at)
                    self.assertEqual(sample.data["scenario"], profile)
                    self.assertEqual(sample.data["hr_bpm"], float(row["hr_bpm"]))

    def test_missing_or_unreadable_csv_includes_expected_path(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "hr_imu_dataset.csv"
            with self.assertRaises(RuntimeError) as error:
                HeartRateDatasetEngine(missing)
            self.assertIn(str(missing), str(error.exception))
            self.assertIsInstance(error.exception.__cause__, FileNotFoundError)

        with patch.object(Path, "open", side_effect=PermissionError("Permission denied")):
            with self.assertRaises(RuntimeError) as error:
                HeartRateDatasetEngine(DATASET)
            self.assertIn(str(DATASET.absolute()), str(error.exception))
            self.assertIn("Permission denied", str(error.exception))

    def test_spike_low_missing_and_invalid_samples_break_continuity(self):
        for interruption in (95, "missing", "", "nan"):
            with self.subTest(interruption=interruption):
                self.agent = EmergencyDecisionAgent()
                engine = self.synthetic_profile({"TEST": [115] * 6 + [interruption] + [115] * 9})
                for second in range(16):
                    decision = self.play(engine, second)
                    self.assertEqual(decision["should_wake_android"], second == 15)

    def test_profile_change_and_pause_restart_timing(self):
        engine = self.synthetic_profile({"FIRST": [115] * 20, "SECOND": [115] * 20})
        for second in range(6):
            self.assertFalse(self.play(engine, second)["should_wake_android"])
        self.assertTrue(engine.configure("SECOND", True, 6))
        self.agent.reset_heart_rate()
        for second in range(6, 12):
            self.assertFalse(self.play(engine, second)["should_wake_android"])
        self.assertTrue(engine.configure("SECOND", False, 12))
        self.agent.reset_heart_rate()
        self.assertIsNone(engine.advance(25))
        self.assertTrue(engine.configure("SECOND", True, 26))
        self.agent.reset_heart_rate()
        for second in range(26, 34):
            self.assertFalse(self.play(engine, second)["should_wake_android"])
        self.assertTrue(self.play(engine, 34)["should_wake_android"])

    def test_short_all_high_profile_never_bridges_loop(self):
        engine = self.synthetic_profile({"SHORT": [150] * 6})
        for second in range(20):
            self.assertFalse(self.play(engine, second)["should_wake_android"])

    def test_all_high_loop_keeps_alert_consumed_until_condition_clears(self):
        engine = self.synthetic_profile({"HIGH": [150] * 10})
        for second in range(25):
            decision = self.play(engine, second)
            self.assertEqual(decision["should_wake_android"], second == 8)
            if second == 8:
                self.agent.resolve_incident()

    def test_scheduler_interruption_starts_a_new_window(self):
        engine = self.synthetic_profile({"HIGH": [130] * 30})
        for second in [0, 1, 2, 3, 4, 5, *range(9, 17)]:
            self.assertFalse(self.play(engine, second)["should_wake_android"])
        self.assertTrue(self.play(engine, 17)["should_wake_android"])

    def test_incident_stays_latched_during_repeated_telemetry_and_rearms_after_recovery(self):
        engine = HeartRateDatasetEngine(DATASET)
        engine.configure("TEST_SUSTAINED_HIGH", True, 0)
        for second in range(9):
            decision = self.play(engine, second)
        incident_id = decision["incident_id"]
        for _ in range(50):
            repeated = self.agent.evaluate({"g_force": 9.8, "heart_rate_bpm": 130})
            self.assertFalse(repeated["should_wake_android"])
            self.assertEqual(repeated["incident_id"], incident_id)
        self.agent.resolve_incident()
        for second in range(9, 21):
            self.assertFalse(self.play(engine, second)["should_wake_android"])
        self.assertTrue(self.play(engine, 21)["should_wake_android"])

    def test_safe_zone_applies_to_csv_and_extreme_impact_can_latch_first(self):
        self.agent.safe_lat, self.agent.safe_lon = 37.5, 127.0
        engine = self.synthetic_profile({"HIGH": [130] * 30})
        for second in range(9):
            decision = self.play(engine, second, latitude=37.5, longitude=127.0)
        self.assertEqual(decision["action"], "WITHHELD_SAFE_ZONE")
        self.assertFalse(decision["should_wake_android"])
        impact = self.agent.evaluate({"g_force": 60})
        self.assertEqual(impact["trigger_reason"], "EXTREME_IMPACT")
        decision = self.play(engine, 9)
        self.assertFalse(decision["should_wake_android"])
        self.assertEqual(decision["incident_id"], impact["incident_id"])
