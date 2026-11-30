import unittest
import json
import os
import tempfile
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from binary_signal_bot.strategy import evaluate, _ema, _rsi
from binary_signal_bot.strict_strategy import evaluate_strict, _atr, _within_entry_distance
from binary_signal_bot.worker import _in_scan_window, _seconds_until_start, _market_is_open, _load_last_candle, _save_last_candle, _send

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

    def test_entry_distance_accepts_close_within_limit_on_either_side(self):
        self.assertTrue(_within_entry_distance(1.1000, 1.1000, 0.0010))
        self.assertTrue(_within_entry_distance(1.1002, 1.1000, 0.0010))
        self.assertTrue(_within_entry_distance(1.0998, 1.1000, 0.0010))

    def test_entry_distance_rejects_too_far_above_or_below_ema20(self):
        self.assertFalse(_within_entry_distance(1.1004, 1.1000, 0.0010))
        self.assertFalse(_within_entry_distance(1.0996, 1.1000, 0.0010))

    def test_entry_distance_accepts_exact_threshold(self):
        self.assertTrue(_within_entry_distance(0.35, 0.0, 1.0))
        self.assertTrue(_within_entry_distance(-0.35, 0.0, 1.0))

    def test_entry_distance_rejects_invalid_atr(self):
        self.assertFalse(_within_entry_distance(1.1000, 1.1000, 0))
        self.assertFalse(_within_entry_distance(1.1000, 1.1000, -0.001))

    def _run_strict_with_mocked_indicators(self, direction, entry_close, candle_color=None):
        base = datetime(2026, 11, 30, tzinfo=timezone.utc)

        m5 = [
            {
                "datetime": base + timedelta(minutes=5 * i),
                "open": 1.0, "high": 2.0, "low": 0.0, "close": 1.0
            }
            for i in range(80)
        ]
        m15 = [
            {
                "datetime": base + timedelta(minutes=15 * i),
                "open": 1.0, "high": 2.0, "low": 0.0,
                "close": 3.0 if direction == "BUY" else 0.0
            }
            for i in range(80)
        ]

        if direction == "BUY":
            m5[-1].update({
                "open": entry_close - 0.15,
                "high": entry_close + 0.01,
                "low": 2.0,
                "close": entry_close
            })
            e20_15 = [1.5] * 80
            e20_15[-1] = 2.0
            e50_15 = [1.0] * 80
            e20_5 = [1.5] * 80
            e20_5[-1] = 2.0
            e50_5 = [1.0] * 80
            rsi = [59.0] * 79 + [60.0]
        else:
            m5[-1].update({
                "open": entry_close + 0.15,
                "high": 1.0,
                "low": entry_close - 0.01,
                "close": entry_close
            })
            e20_15 = [1.5] * 80
            e20_15[-1] = 1.0
            e50_15 = [2.0] * 80
            e20_5 = [1.5] * 80
            e20_5[-1] = 1.0
            e50_5 = [2.0] * 80
            rsi = [41.0] * 79 + [40.0]

        # Candle colour is informational only. Keep OHLC valid and allow either body colour.
        m5[-1].update({
            "high": entry_close + 0.01,
            "low": entry_close - 0.01,
            "close": entry_close,
            "open": entry_close - 0.005 if candle_color == "GREEN" else entry_close + 0.005,
        })

        now = base + timedelta(days=2)
        with (
            patch("binary_signal_bot.strict_strategy._ema",
                  side_effect=[e20_15, e50_15, e20_5, e50_5]),
            patch("binary_signal_bot.strict_strategy._rsi", return_value=rsi),
            patch("binary_signal_bot.strict_strategy._atr",
                  side_effect=[[1.0] * 80, [1.0] * 80])
        ):
            return evaluate_strict(m5, m15, now=now)

    def test_strict_evaluator_rejects_overextended_buy(self):
        result = self._run_strict_with_mocked_indicators("BUY", 2.5)
        self.assertEqual(result["action"], "WAIT")
        self.assertIn("entry is too extended", result["reason"])

    def test_strict_evaluator_rejects_overextended_sell(self):
        result = self._run_strict_with_mocked_indicators("SELL", 0.5)
        self.assertEqual(result["action"], "WAIT")
        self.assertIn("entry is too extended", result["reason"])

    def test_strict_evaluator_accepts_buy_within_entry_distance(self):
        result = self._run_strict_with_mocked_indicators("BUY", 2.2)
        self.assertEqual(result["action"], "BUY")

    def test_strict_evaluator_accepts_sell_within_entry_distance(self):
        result = self._run_strict_with_mocked_indicators("SELL", 0.8)
        self.assertEqual(result["action"], "SELL")

    def test_buy_signal_allows_both_previous_candle_colours(self):
        for color in ("GREEN", "RED"):
            with self.subTest(previous_candle=color):
                result = self._run_strict_with_mocked_indicators("BUY", 2.2, candle_color=color)
                self.assertEqual(result["action"], "BUY")
                self.assertEqual(result["candle_color"], color)

    def test_sell_signal_allows_both_previous_candle_colours(self):
        for color in ("GREEN", "RED"):
            with self.subTest(previous_candle=color):
                result = self._run_strict_with_mocked_indicators("SELL", 0.8, candle_color=color)
                self.assertEqual(result["action"], "SELL")
                self.assertEqual(result["candle_color"], color)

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


    def test_call_up_email_has_short_subject_candle_color_and_remaining_time(self):
        signal_data = {
            "action": "BUY",
            "candle_time": "2026-11-30T10:25:00+00:00",
            "candle_color": "RED",
            "suggested_expiry_seconds": 265,
            "ema20_5m": 1.09000, "ema50_5m": 1.08950,
            "ema20_15m": 1.08980, "ema50_15m": 1.08900,
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        body = message.get_content()
        self.assertEqual(message["Subject"], "Call Up")
        self.assertIn("Previous candle: RED", body)
        self.assertIn("Time remaining: 4 min 25 sec", body)
        self.assertIn("5m EMA20: 1.09000", body)
        self.assertNotIn("RSI(14)", body)
        self.assertNotIn("ALERT ONLY", body)

    def test_call_down_email_has_short_subject_and_red_candle(self):
        signal_data = {
            "action": "SELL",
            "candle_time": "2026-11-30T10:25:00+00:00",
            "candle_color": "GREEN",
            "suggested_expiry_seconds": 205,
            "ema20_5m": 1.09000, "ema50_5m": 1.09050,
            "ema20_15m": 1.09020, "ema50_15m": 1.09100,
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["Subject"], "Call Down")
        self.assertIn("Previous candle: GREEN", message.get_content())
        self.assertIn("Time remaining: 3 min 25 sec", message.get_content())

if __name__ == "__main__":
    unittest.main()
