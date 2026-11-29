import unittest
from datetime import datetime, timezone
import pandas as pd

from binary_signal_bot.strategy import evaluate
from binary_signal_bot.worker import _in_scan_window, _seconds_until_start


class BinarySignalBotTests(unittest.TestCase):
    def test_insufficient_history_fails_closed(self):
        small = pd.DataFrame(columns=["datetime", "open", "high", "low", "close"])
        result = evaluate(small, small)
        self.assertEqual(result["action"], "WAIT")

    def test_only_weekdays_after_1130_ist_are_in_scan_window(self):
        before = datetime(2026, 11, 30, 5, 59, tzinfo=timezone.utc)  # 11:29 IST Monday
        after = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)   # 11:30 IST Monday
        saturday = datetime(2026, 11, 28, 7, 0, tzinfo=timezone.utc)
        self.assertFalse(_in_scan_window(before))
        self.assertTrue(_in_scan_window(after))
        self.assertFalse(_in_scan_window(saturday))

    def test_weekend_waits_until_monday_1130_ist(self):
        saturday = datetime(2026, 11, 28, 7, 0, tzinfo=timezone.utc)
        seconds = _seconds_until_start(saturday)
        monday_open = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
        self.assertEqual(seconds, (monday_open - saturday).total_seconds())


if __name__ == "__main__":
    unittest.main()
