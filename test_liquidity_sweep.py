import unittest
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

from binary_signal_bot.liquidity_sweep import (
    sweep, engulfing, expiry_plan, entry_validity, session_block,
    apply_miss, apply_placed, save_state, load_state,
)

UTC = timezone.utc


class LiquiditySweepTests(unittest.TestCase):
    def test_sweep_requires_penetration_reentry_and_body(self):
        level = 1.1000
        good = {"open": 1.0997, "high": 1.1001, "low": 1.0998,
                "close": 1.09995}
        self.assertTrue(sweep(good, level, "LOW"))
        shallow = dict(good, low=1.09995)
        self.assertFalse(sweep(shallow, level, "LOW"))

    def test_bullish_engulf_allows_equal_body_boundaries(self):
        swept = {"open": 1.1010, "high": 1.1011, "low": 1.0990, "close": 1.1000}
        confirm = {"open": 1.1000, "high": 1.1018, "low": 1.0999, "close": 1.1010}
        self.assertTrue(engulfing(swept, confirm, "CALL"))

    def test_gap_reverse_not_engulf(self):
        swept = {"open": 1.1010, "high": 1.1011, "low": 1.0990, "close": 1.1000}
        confirm = {"open": 1.1001, "high": 1.1018, "low": 1.1000, "close": 1.1011}
        self.assertFalse(engulfing(swept, confirm, "CALL"))

    def test_bearish_engulf_mirror(self):
        swept = {"open": 1.1000, "high": 1.1020, "low": 1.0999, "close": 1.1010}
        confirm = {"open": 1.1010, "high": 1.1011, "low": 1.0992, "close": 1.1000}
        self.assertTrue(engulfing(swept, confirm, "PUT"))

    def test_expiry_alignment_and_rejection(self):
        close = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
        ack = close + timedelta(seconds=40)
        plan = expiry_plan(close, ack)
        self.assertIsNotNone(plan)
        self.assertLessEqual(abs((plan["actual_expiry"] - plan["target_expiry"]).total_seconds()), 30)
        self.assertIsNotNone(expiry_plan(close, close + timedelta(seconds=92)))
        self.assertIsNone(expiry_plan(close, close + timedelta(seconds=590)))

    def test_entry_window_green_amber_hard_cut(self):
        close = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
        self.assertEqual(entry_validity(close, close + timedelta(seconds=30)), "GREEN")
        self.assertEqual(entry_validity(close, close + timedelta(seconds=75)), "AMBER")
        self.assertEqual(entry_validity(close, close + timedelta(seconds=90)), "MISS")

    def test_london_session_uses_uk_dst(self):
        winter = datetime(2026, 1, 15, 7, 30, tzinfo=UTC)
        summer = datetime(2026, 7, 15, 6, 30, tzinfo=UTC)
        self.assertEqual(session_block(winter)["name"], "LONDON")
        self.assertEqual(session_block(summer)["name"], "LONDON")

    def test_new_york_session_and_blackout_use_us_dst(self):
        winter = datetime(2026, 1, 15, 12, 30, tzinfo=UTC)  # 07:30 New York
        winter_blackout = datetime(2026, 1, 15, 13, 20, tzinfo=UTC)  # 08:20
        summer = datetime(2026, 7, 15, 11, 30, tzinfo=UTC)  # 07:30 New York
        self.assertEqual(session_block(winter)["name"], "NEW_YORK")
        self.assertEqual(session_block(winter_blackout)["name"], "NY_BLACKOUT")
        self.assertEqual(session_block(summer)["name"], "NEW_YORK")


    def test_dst_desynchronization_uses_us_clock_independently(self):
        # 2026-03-09: US DST has begun, UK DST has not.
        march = datetime(2026, 3, 9, 11, 30, tzinfo=UTC)
        self.assertEqual(session_block(march)["name"], "NEW_YORK")
        # 2026-10-26: UK has returned to winter time, US remains on DST.
        october = datetime(2026, 10, 26, 11, 30, tzinfo=UTC)
        self.assertEqual(session_block(october)["name"], "NEW_YORK")

    def test_new_york_blackout_boundaries_are_start_inclusive_end_exclusive(self):
        start = datetime(2026, 1, 15, 12, 15, tzinfo=UTC)  # 08:15 NY
        end = datetime(2026, 1, 15, 12, 45, tzinfo=UTC)    # 08:45 NY
        inside = datetime(2026, 1, 15, 12, 30, tzinfo=UTC)
        self.assertEqual(session_block(start)["name"], "NY_BLACKOUT")
        self.assertEqual(session_block(inside)["name"], "NY_BLACKOUT")
        self.assertEqual(session_block(end)["name"], "NEW_YORK")

    def test_miss_releases_without_daily_lock_placed_locks(self):
        state = apply_miss({"daily_lock": False}, "PDH", "LONDON")
        self.assertFalse(state["daily_lock"])
        self.assertEqual(state["state"], "IDLE")
        placed = apply_placed(state, "2026-12-03", {"status": "PLACED"})
        self.assertTrue(placed["daily_lock"])
        self.assertEqual(placed["state"], "DONE")

    def test_state_persists(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state.json")
            save_state(path, {"daily_lock": True})
            self.assertTrue(load_state(path)["daily_lock"])


if __name__ == "__main__":
    unittest.main()
