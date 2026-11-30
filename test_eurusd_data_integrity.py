import unittest
from datetime import datetime, timezone

from binary_signal_bot.data import MarketDataError, _validate_recent_continuity


class EurUsdCandleContinuityTests(unittest.TestCase):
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
