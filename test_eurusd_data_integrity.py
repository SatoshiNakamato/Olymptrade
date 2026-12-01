import unittest
from datetime import datetime, timezone

from binary_signal_bot.data import MarketDataError, _validate_recent_continuity, _valid_ohlc


class EurUsdCandleContinuityTests(unittest.TestCase):
    def test_rejects_nan_and_infinite_ohlc_values(self):
        base = {"open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15}
        for key in base:
            for invalid in (float("nan"), float("inf"), float("-inf")):
                row = dict(base)
                row[key] = invalid
                self.assertFalse(_valid_ohlc(row), (key, invalid))

    def test_rejects_inconsistent_ohlc_ranges(self):
        self.assertFalse(_valid_ohlc({"open": 1.1, "high": 1.05, "low": 1.0, "close": 1.15}))
        self.assertFalse(_valid_ohlc({"open": 1.1, "high": 1.2, "low": 1.12, "close": 1.15}))

    def test_accepts_valid_ohlc(self):
        self.assertTrue(_valid_ohlc({"open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15}))

    def test_rejects_missing_weekday_candle(self):
        rows = [
            {"datetime": datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)},
            {"datetime": datetime(2026, 11, 30, 15, 10, tzinfo=timezone.utc)},
        ]
        with self.assertRaises(MarketDataError):
            _validate_recent_continuity(rows, 5)

    def test_allows_friday_to_sunday_fx_weekend_gap(self):
        rows = [
            {"datetime": datetime(2026, 11, 27, 21, 55, tzinfo=timezone.utc)},
            {"datetime": datetime(2026, 11, 29, 22, 5, tzinfo=timezone.utc)},
        ]
        _validate_recent_continuity(rows, 5)


if __name__ == "__main__":
    unittest.main()
