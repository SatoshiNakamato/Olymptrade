import unittest
import json
import os
import tempfile
from datetime import datetime, timezone
from binary_signal_bot.strategy import evaluate, _ema, _rsi
from binary_signal_bot.strict_strategy import evaluate_strict, _atr
from binary_signal_bot.worker import _in_scan_window, _seconds_until_start, _market_is_open, _load_last_candle, _save_last_candle

class BinarySignalBotTests(unittest.TestCase):
    def test_last_emailed_candle_survives_worker_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            self.assertIsNone(_load_last_candle(path))
            _save_last_candle("2026-11-30T06:00:00+00:00", path)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["last_emailed_candle"], "2026-11-30T06:00:00+00:00")
            self.assertEqual(_load_last_candle(path), "2026-11-30T06:00:00+00:00")

    def test_insufficient_history_fails_closed(self):
        self.assertEqual(evaluate([], [])["action"], "WAIT")
        self.assertEqual(evaluate_strict([], [])["action"], "WAIT")

    def test_atr_is_positive_for_valid_ohlc(self):
        rows = [{"open": 1.0 + i * 0.001, "high": 1.01 + i * 0.001, "low": 0.99 + i * 0.001, "close": 1.005 + i * 0.001} for i in range(20)]
        self.assertGreater(_atr(rows)[-1], 0)

    def test_ema_and_rsi_are_standard_library_only(self):
        values = [float(i) for i in range(1, 80)]
        self.assertEqual(len(_ema(values, 20)), len(values))
        self.assertEqual(len(_rsi(values)), len(values))
        self.assertGreater(_rsi(values)[-1], 50)

    def test_scan_starts_at_1130_ist_on_weekdays(self):
        before = datetime(2026, 11, 30, 5, 59, tzinfo=timezone.utc)
        after = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
        self.assertFalse(_in_scan_window(before))
        self.assertTrue(_in_scan_window(after))

    def test_friday_fx_session_continues_into_saturday_ist_until_ny_close(self):
        # Nov 27 2026, 16:50 New York = Nov 28 2026, 03:20 IST.
        open_session = datetime(2026, 11, 27, 21, 50, tzinfo=timezone.utc)
        # Nov 27 2026, 17:00 New York = Nov 28 2026, 03:30 IST.
        closed_session = datetime(2026, 11, 27, 22, 0, tzinfo=timezone.utc)
        self.assertTrue(_market_is_open(open_session))
        self.assertFalse(_market_is_open(closed_session))
        self.assertTrue(_in_scan_window(open_session))
        self.assertFalse(_in_scan_window(closed_session))

    def test_sunday_before_open_is_closed_and_monday_session_is_open(self):
        sunday_before_open = datetime(2026, 11, 29, 21, 0, tzinfo=timezone.utc)
        sunday_open = datetime(2026, 11, 29, 22, 5, tzinfo=timezone.utc)
        self.assertFalse(_market_is_open(sunday_before_open))
        self.assertTrue(_market_is_open(sunday_open))

    def test_weekend_waits_until_monday_1130_ist(self):
        saturday = datetime(2026, 11, 28, 7, 0, tzinfo=timezone.utc)
        seconds = _seconds_until_start(saturday)
        monday_start = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
        self.assertEqual(seconds, (monday_start - saturday).total_seconds())

if __name__ == "__main__":
    unittest.main()
