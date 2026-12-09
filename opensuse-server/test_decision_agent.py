"""Regression tests for independent triggers and the existing incident policy."""

import unittest
from unittest.mock import patch

from decision_agent import EmergencyDecisionAgent, LIVE_HR_SOURCE


class EmergencyDecisionTests(unittest.TestCase):
    def setUp(self):
        self.agent = EmergencyDecisionAgent(safe_lat=37.5, safe_lon=127.0)
        for name in ("decision_agent.log_decision", "decision_agent.time.monotonic"):
            patcher = patch(name)
            mock = patcher.start()
            self.addCleanup(patcher.stop)
            if name.endswith("monotonic"):
                self.clock = mock
            else:
                self.log = mock
        patcher = patch.object(self.agent, "trigger_host_audible_alert")
        self.alarm = patcher.start()
        self.addCleanup(patcher.stop)

    def hr(self, second, bpm=115, *, source=LIVE_HR_SOURCE, age=0, stream="phone", **values):
        self.clock.return_value = second
        return self.agent.evaluate({
            "g_force": 9.8,
            "heart_rate_bpm": bpm,
            "hr_source": source,
            "hr_sample_elapsed_ms": int(second * 1000) - age,
            "hr_sample_age_ms": age,
            **values,
        }, hr_stream=stream)

    def test_sustained_hr_without_impact_and_rearm_after_recovery(self):
        for second in range(8):
            self.assertFalse(self.hr(second)["should_wake_android"])
        decision = self.hr(8)
        self.assertEqual(decision["trigger_reason"], "SUSTAINED_HIGH_HR")
        self.assertTrue(decision["should_wake_android"])
        self.assertIn("Sustained heart rate", self.log.call_args.kwargs["reasoning"])
        self.assertEqual(self.hr(9)["incident_id"], decision["incident_id"])
        self.assertFalse(self.hr(10)["should_wake_android"])
        self.agent.evaluate({"type": "CANCEL_ALERT"})
        self.assertFalse(self.hr(11)["should_wake_android"])
        self.hr(12, bpm=114)
        for second in range(13, 21):
            self.assertFalse(self.hr(second)["should_wake_android"])
        self.assertTrue(self.hr(21)["should_wake_android"])
        self.assertEqual(self.alarm.call_count, 2)

    def test_spike_low_missing_stale_and_disconnected_readings_reset_timer(self):
        # Clear the run and restart the clock for each type of break.
        for interruption in ("low", "missing", "stale", "repeated", "gap", "disconnect"):
            with self.subTest(interruption=interruption):
                self.agent.reset_heart_rate("phone")
                for second in range(5):
                    self.assertFalse(self.hr(second)["should_wake_android"])
                restart = 6
                if interruption == "low":
                    self.hr(5, bpm=114)
                elif interruption == "missing":
                    self.hr(5, bpm=None)
                elif interruption == "stale":
                    self.hr(5, age=3000)
                elif interruption == "repeated":
                    for second in (5, 6, 7, 8):
                        self.assertFalse(self.hr(second, hr_sample_elapsed_ms=4000)["should_wake_android"])
                    restart = 9
                elif interruption == "gap":
                    restart = 7
                elif interruption == "disconnect":
                    self.agent.reset_heart_rate("phone")
                for second in range(restart, restart + 8):
                    self.assertFalse(self.hr(second)["should_wake_android"])
                alarm = self.hr(restart + 8)
                self.assertTrue(alarm["should_wake_android"])
                self.agent.resolve_incident()

    def test_queued_hr_burst_does_not_count_as_live_observation(self):
        for sample in range(9):
            decision = self.hr(0, hr_sample_elapsed_ms=sample * 1000)
            self.assertFalse(decision["should_wake_android"])
        self.alarm.assert_not_called()

    def test_demo_does_not_trigger_and_streams_never_combine(self):
        for second in range(12):
            self.assertFalse(self.hr(second, 150, source="HR_IMU_DATASET:HIGH")["should_wake_android"])
        for second in range(12, 20):
            stream = "first" if second < 17 else "second"
            self.assertFalse(self.hr(second, stream=stream)["should_wake_android"])
        self.alarm.assert_not_called()

    def test_routine_bumps_and_ordinary_impacts_wait_for_fall_verification(self):
        for acceleration in (20, 25, 30, 34.99, 35, 59.99):
            self.assertFalse(self.agent.evaluate({"g_force": acceleration})["should_wake_android"])
        rejected = self.agent.evaluate({
            "type": "FALL_TRIGGER", "g_force": 38, "impact_peak_g": 38,
            "free_fall_detected": False, "post_impact_stillness": False,
            "orientation_change_deg": 3, "pickup_detected": True,
        })
        self.assertEqual(rejected["state"], "NON_EMERGENCY_WITHHELD")
        self.alarm.assert_not_called()

    def test_extreme_interval_peak_with_normal_recent_high_or_missing_hr(self):
        for bpm in (72, 125, None):
            with self.subTest(bpm=bpm):
                self.agent.reset_heart_rate("phone")
                alarm = self.hr(0, bpm=bpm, acceleration_peak_mps2=60)
                self.assertTrue(alarm["should_wake_android"])
                self.assertEqual(alarm["trigger_reason"], "EXTREME_IMPACT")
                self.assertEqual(alarm["g_force"], 60)
                self.assertFalse(self.hr(1, bpm=bpm, acceleration_peak_mps2=65)["should_wake_android"])
                self.agent.resolve_incident()
        # An old instantaneous value on a new packet with no samples cannot retrigger.
        self.assertFalse(self.agent.evaluate({"g_force": 70, "acceleration_peak_mps2": 0})["should_wake_android"])
        self.assertEqual(self.alarm.call_count, 3)

    def test_simultaneous_triggers_dispatch_once(self):
        for second in range(8):
            self.hr(second)
        decision = self.hr(8, acceleration_peak_mps2=90)
        self.assertTrue(decision["should_wake_android"])
        self.assertEqual(decision["trigger_reason"], "EXTREME_IMPACT")
        self.assertIn("Sustained heart rate", decision["reasoning"])
        self.assertEqual(self.hr(9, acceleration_peak_mps2=90)["incident_id"], decision["incident_id"])
        self.assertFalse(self.agent.evaluate({"type": "MANUAL_SOS"})["should_wake_android"])
        self.alarm.assert_called_once()

    def test_safe_zone_withholds_automatic_alerts_and_manual_sos_bypasses(self):
        safe = {"latitude": 37.5, "longitude": 127.0}
        fall = {
            "type": "FALL_TRIGGER", "g_force": 38, "impact_peak_g": 38,
            "free_fall_detected": True, "free_fall_ms": 150,
            "post_impact_stillness": True, "orientation_change_deg": 60,
            "heart_rate_bpm": 72,
        }
        self.assertEqual(self.agent.evaluate({**fall, **safe})["action"], "WITHHELD_SAFE_ZONE")
        self.assertEqual(self.hr(0, **safe, acceleration_peak_mps2=65)["action"], "WITHHELD_SAFE_ZONE")
        for second in range(1, 8):
            self.hr(second, **safe)
        self.assertEqual(self.hr(8, **safe)["action"], "WITHHELD_SAFE_ZONE")
        self.alarm.assert_not_called()

        manual = self.agent.evaluate({"type": "MANUAL_SOS", **safe})
        self.assertEqual(manual["trigger_reason"], "MANUAL_SOS")
        self.assertTrue(manual["should_wake_android"])
        self.agent.evaluate({"type": "CANCEL_EMERGENCY"})
        self.assertEqual(self.agent.evaluate(fall)["trigger_reason"], "CONFIRMED_FALL")
        self.agent.resolve_incident()
        self.agent.enable_safe_zone = False
        self.assertTrue(self.hr(9, **safe, acceleration_peak_mps2=65)["should_wake_android"])

    def test_duration_configuration_and_invalid_threshold_order(self):
        for duration in (5, 10):
            self.agent.resolve_incident()
            self.agent.configure_thresholds(36, 65, 120, duration)
            for second in range(duration):
                self.assertFalse(self.hr(second, bpm=120)["should_wake_android"])
            self.assertTrue(self.hr(duration, bpm=120)["should_wake_android"])
        for impact, extreme, duration in ((65, 65, 8), (70, 60, 8), (35, 60, 4), (35, 60, 11)):
            with self.assertRaises(ValueError):
                self.agent.configure_thresholds(impact, extreme, 120, duration)
        self.assertEqual(self.agent.hr_duration_sec, 10)


if __name__ == "__main__":
    unittest.main()
