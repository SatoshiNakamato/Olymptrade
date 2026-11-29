import unittest
from datetime import datetime, timezone
from binary_signal_bot.strategy import evaluate, _ema, _rsi
from binary_signal_bot.worker import _in_scan_window, _seconds_until_start

class BinarySignalBotTests(unittest.TestCase):
    def test_insufficient_history_fails_closed(self):
        self.assertEqual(evaluate([], [])["action"], "WAIT")

    def test_ema_and_rsi_are_standard_library_only(self):
        values = [float(i) for i in range(1, 80)]
        self.assertEqual(len(_ema(values, 20)), len(values))
        self.assertEqual(len(_rsi(values)), len(values))
        self.assertGreater(_rsi(values)[-1], 50)

    def test_only_weekdays_after_1130_ist_are_in_scan_window(self):
        before = datetime(2026, 11, 30, 5, 59, tzinfo=timezone.utc)
        after = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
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
