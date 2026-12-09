"""Regression tests for independent triggers and the existing incident policy."""

import unittest
from unittest.mock import patch

from decision_agent import EmergencyDecisionAgent


class EmergencyDecisionTests(unittest.TestCase):
    def setUp(self):
        self.agent = EmergencyDecisionAgent(safe_lat=37.5, safe_lon=127.0)
        for patcher in (patch("decision_agent.log_decision"),
                        patch.object(self.agent, "trigger_host_audible_alert")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_sensor_telemetry_cannot_advance_the_csv_hr_timer(self):
        for second in range(12):
            decision = self.agent.evaluate({
                "type": "TELEMETRY",
                "g_force": 9.8,
                "heart_rate_bpm": 150,
                "hr_source": "ANDROID_HEART_RATE",
                "hr_sample_elapsed_ms": second * 1000,
                "hr_sample_age_ms": 0,
            })
            self.assertFalse(decision["should_wake_android"])
        self.assertIsNone(self.agent.hr_started_at)

    def test_routine_bumps_and_ordinary_impacts_wait_for_fall_verification(self):
        for acceleration in (20, 25, 30, 34.99, 35, 59.99):
            self.assertFalse(self.agent.evaluate({"g_force": acceleration})["should_wake_android"])
        rejected = self.agent.evaluate({
            "type": "FALL_TRIGGER", "g_force": 38, "impact_peak_g": 38,
            "free_fall_detected": False, "post_impact_stillness": False,
            "orientation_change_deg": 3, "pickup_detected": True,
        })
        self.assertEqual(rejected["state"], "NON_EMERGENCY_WITHHELD")
        self.agent.trigger_host_audible_alert.assert_not_called()

    def test_extreme_impact_with_normal_high_or_missing_hr_dispatches_once(self):
        for bpm in (72, 125, None):
            with self.subTest(bpm=bpm):
                data = {"g_force": 9.8, "acceleration_peak_mps2": 60, "heart_rate_bpm": bpm}
                decision = self.agent.evaluate(data)
                self.assertTrue(decision["should_wake_android"])
                self.assertEqual(decision["trigger_reason"], "EXTREME_IMPACT")
                self.assertFalse(self.agent.evaluate(data)["should_wake_android"])
                self.agent.resolve_incident()
        self.assertFalse(self.agent.evaluate({"g_force": 70, "acceleration_peak_mps2": 0})["should_wake_android"])
        self.assertEqual(self.agent.trigger_host_audible_alert.call_count, 3)

    def test_safe_zone_withholds_automatic_alerts_and_manual_sos_bypasses(self):
        safe = {"latitude": 37.5, "longitude": 127.0}
        fall = {
            "type": "FALL_TRIGGER", "g_force": 38, "impact_peak_g": 38,
            "free_fall_detected": True, "free_fall_ms": 150,
            "post_impact_stillness": True, "orientation_change_deg": 60,
        }
        self.assertEqual(self.agent.evaluate({**fall, **safe})["action"], "WITHHELD_SAFE_ZONE")
        self.assertEqual(self.agent.evaluate({**safe, "g_force": 65})["action"], "WITHHELD_SAFE_ZONE")
        self.agent.trigger_host_audible_alert.assert_not_called()
        self.assertEqual(self.agent.evaluate({"type": "MANUAL_SOS", **safe})["trigger_reason"], "MANUAL_SOS")
        self.agent.evaluate({"type": "CANCEL_EMERGENCY"})
        self.assertEqual(self.agent.evaluate(fall)["trigger_reason"], "CONFIRMED_FALL")

    def test_invalid_threshold_order_and_duration(self):
        for impact, extreme, duration in ((65, 65, 8), (70, 60, 8), (35, 60, 4), (35, 60, 11)):
            with self.assertRaises(ValueError):
                self.agent.configure_thresholds(impact, extreme, 120, duration)
        self.assertEqual(self.agent.hr_duration_sec, 8)
