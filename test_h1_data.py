import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from binary_signal_bot.h1_data import (
    DailyH1Validator, H1FeedError, aggregate_biquote_m5_to_h1,
    compare_h1_feeds, fetch_massive_h1, load_verified_h1, _validate_h1_continuity,
)

UTC = timezone.utc
BASE = datetime(2026, 11, 30, 0, 0, tzinfo=UTC)


def massive_rows(count=250):
    rows = []
    for i in range(count):
        stamp = BASE + timedelta(hours=i)
        price = 1.1000 + i * 0.00001
        rows.append({"datetime": stamp, "open": price, "high": price + 0.0002,
                     "low": price - 0.0002, "close": price + 0.00005,
                     "complete": True, "source": "MASSIVE"})
    return rows


def m5_rows(hours=24, shift=0.0):
    rows = []
    start = BASE + timedelta(hours=250-hours)
    for hour in range(hours):
        stamp = start + timedelta(hours=hour)
        # Four completed M5 candles per hour are enough to test aggregation.
        for minute in (0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55):
            p = 1.1000 + ((stamp - BASE).total_seconds() / 3600) * 0.00001 + shift
            rows.append({"datetime": stamp + timedelta(minutes=minute),
                         "open": p, "high": p + 0.0002,
                         "low": p - 0.0002, "close": p + 0.00005,
                         "complete": True})
    return rows


class H1ProviderContractTests(unittest.TestCase):
    def test_missing_open_market_h1_bucket_fails_instead_of_hanging(self):
        rows = massive_rows(4)
        del rows[2]
        with self.assertRaisesRegex(H1FeedError, "Missing Massive H1 bucket"):
            _validate_h1_continuity(rows)

    def test_weekend_hours_are_skipped_not_zero_filled(self):
        friday = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)
        rows = []
        for stamp in (friday, friday + timedelta(minutes=5),
                      datetime(2026, 11, 29, 22, 0, tzinfo=UTC),
                      datetime(2026, 11, 29, 22, 5, tzinfo=UTC),
                      datetime(2026, 11, 29, 23, 0, tzinfo=UTC)):
            rows.append({"datetime": stamp, "open": 1.1, "high": 1.101,
                         "low": 1.099, "close": 1.1005})
        built = aggregate_biquote_m5_to_h1(rows)
        stamps = [x["datetime"] for x in built]
        self.assertEqual(stamps, [friday.replace(minute=0), datetime(2026, 11, 29, 22, 0, tzinfo=UTC)])
        self.assertNotIn(datetime(2026, 11, 28, 12, 0, tzinfo=UTC), stamps)

    def test_arming_blocked_below_200_h1_bars(self):
        with tempfile.TemporaryDirectory() as folder:
            validator = DailyH1Validator(folder + "/state.json")
            with self.assertRaisesRegex(H1FeedError, "at least 200"):
                validator.require_arming(massive_rows(199), m5_rows())

    def test_arming_blocked_when_overlap_has_fewer_than_20_buckets(self):
        with tempfile.TemporaryDirectory() as folder:
            validator = DailyH1Validator(folder + "/state.json")
            with self.assertRaisesRegex(H1FeedError, "Only .*overlap"):
                validator.require_arming(massive_rows(), m5_rows(19), now=BASE + timedelta(days=20), integration=True)

    def test_arming_blocked_on_1_6_pip_mean_difference(self):
        with tempfile.TemporaryDirectory() as folder:
            validator = DailyH1Validator(folder + "/state.json")
            # All 24 overlap buckets differ by 1.6 pips in close/high/low.
            shifted = m5_rows(24, shift=0.00016)
            with self.assertRaisesRegex(H1FeedError, "signed feed bias|cross-feed MAD"):
                validator.require_arming(massive_rows(), shifted, now=BASE + timedelta(days=20), integration=True)

    def test_arming_blocked_on_single_3_1_pip_outlier(self):
        rows = m5_rows(24)
        # Alter every M5 bar in one hour, shifting the resulting H/L/C by 3.1 pips.
        target = rows[-24:-12]
        for row in target:
            for key in ("open", "high", "low", "close"):
                row[key] += 0.00031
        with self.assertRaisesRegex(H1FeedError, "single-bucket difference"):
            compare_h1_feeds(massive_rows(), rows)

    def test_massive_timestamps_are_utc_epoch_milliseconds_aligned_to_exact_hour(self):
        now = BASE + timedelta(hours=251)
        payload = {"status": "OK", "results": [{"t": int((BASE + timedelta(hours=i)).timestamp() * 1000),
            "o": 1.1, "h": 1.101, "l": 1.099, "c": 1.1005} for i in range(250)]}
        with patch.dict("os.environ", {"MASSIVE_PLAN_TIER": "CURRENCIES_STARTER"}):
            with patch("binary_signal_bot.h1_data._massive_request", return_value=payload):
                rows = fetch_massive_h1("test", now=now)
        self.assertTrue(all(row["datetime"].tzinfo == UTC and row["datetime"].minute == 0
                            and row["datetime"].second == 0 for row in rows))
        payload["results"][0]["t"] += 30 * 60 * 1000
        with patch.dict("os.environ", {"MASSIVE_PLAN_TIER": "CURRENCIES_STARTER"}):
            with patch("binary_signal_bot.h1_data._massive_request", return_value=payload):
                with self.assertRaisesRegex(H1FeedError, "UTC epoch time aligned exactly"):
                    fetch_massive_h1("test", now=now)

    def test_signed_bias_rejects_constant_bid_mid_offset(self):
        with self.assertRaisesRegex(H1FeedError, "signed feed bias"):
            compare_h1_feeds(massive_rows(), m5_rows(24, shift=0.00011))

    def test_rolling_20_day_mad_drift_suspends_arming(self):
        with tempfile.TemporaryDirectory() as folder:
            validator = DailyH1Validator(folder + "/state.json")
            rows = m5_rows(24)
            # Alternating +1.2/-1.2 pip hourly offsets keep signed bias near zero
            # while the mean absolute difference remains above the 1.0-pip drift limit.
            for index, row in enumerate(rows):
                hour_index = int((row["datetime"] - rows[0]["datetime"]).total_seconds() // 3600)
                shift = 0.00012 if hour_index % 2 == 0 else -0.00012
                for key in ("open", "high", "low", "close"):
                    row[key] += shift
            start = BASE + timedelta(days=20)
            for day in range(19):
                validator.require_arming(massive_rows(), rows,
                    now=start + timedelta(days=day), integration=True)
            with self.assertRaisesRegex(H1FeedError, "Rolling 20-day mean MAD"):
                validator.require_arming(massive_rows(), rows,
                    now=start + timedelta(days=19), integration=True)

    def test_massive_startup_probe_rejects_undeclared_plan_tier(self):
        with patch.dict("os.environ", {"MASSIVE_PLAN_TIER": "UNDECLARED"}):
            with self.assertRaisesRegex(H1FeedError, "plan tier is missing or insufficient"):
                fetch_massive_h1("test", now=BASE + timedelta(days=20))

    def test_massive_startup_probe_rejects_delayed_plan_response(self):
        with patch.dict("os.environ", {"MASSIVE_PLAN_TIER": "CURRENCIES_STARTER"}):
            with patch("binary_signal_bot.h1_data._massive_request",
                       return_value={"status": "DELAYED", "results": []}):
                with self.assertRaisesRegex(H1FeedError, "real-time entitlement probe failed"):
                    fetch_massive_h1("test", now=BASE + timedelta(days=20))

    def test_provider_b_down_blocks_arming(self):
        with patch("binary_signal_bot.h1_data.fetch_massive_h1", side_effect=H1FeedError("provider down")):
            with self.assertRaisesRegex(H1FeedError, "provider down"):
                load_verified_h1(api_key="test", state_path="/tmp/not-used.json",
                                 now=BASE + timedelta(days=20), biquote_m5=m5_rows())

    def test_identical_historical_fetches_produce_identical_h1_series_and_ema_bias(self):
        results = []
        for i in range(250):
            stamp = int((BASE + timedelta(hours=i)).timestamp() * 1000)
            price = 1.1 + i * 0.00001
            results.append({"t": stamp, "o": price, "h": price + .0002,
                            "l": price - .0002, "c": price + .00005})
        payload = {"status": "OK", "results": results}
        now = BASE + timedelta(hours=251)
        with patch.dict("os.environ", {"MASSIVE_PLAN_TIER": "CURRENCIES_STARTER"}):
            with patch("binary_signal_bot.h1_data._massive_request", return_value=payload):
                first = fetch_massive_h1("test", now=now)
                second = fetch_massive_h1("test", now=now)
        self.assertEqual(first, second)
        from binary_signal_bot.liquidity_sweep import h1_bias
        self.assertEqual(h1_bias(first, now), h1_bias(second, now))

    def test_daily_revalidation_breach_suspends_until_human_clearance(self):
        with tempfile.TemporaryDirectory() as folder:
            validator = DailyH1Validator(folder + "/state.json")
            day1 = BASE + timedelta(days=20)
            validator.require_arming(massive_rows(), m5_rows(), now=day1, integration=True)
            with self.assertRaises(H1FeedError):
                validator.require_arming(massive_rows(), m5_rows(24, shift=.0002),
                                         now=day1 + timedelta(days=1))
            with self.assertRaisesRegex(H1FeedError, "suspended"):
                validator.require_arming(massive_rows(), m5_rows(),
                                         now=day1 + timedelta(days=2))
            validator.clear_suspension("Reviewed vendor feed divergence")
            validator.require_arming(massive_rows(), m5_rows(),
                                     now=day1 + timedelta(days=2), integration=True)


if __name__ == "__main__":
    unittest.main()
