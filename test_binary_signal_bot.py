import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from binary_signal_bot.strict_strategy import evaluate_strict, _pattern, _detect_patterns, PATTERN_CATALOG
from binary_signal_bot.worker import (
    _in_scan_window, _seconds_until_start, _market_is_open,
    _load_last_candle, _save_last_candle, _send, _resolve_pending_outcome,
    _remaining_signal_window,
)


def candle(stamp, open_, high, low, close):
    return {"datetime": stamp, "open": open_, "high": high, "low": low, "close": close}


def hammer_setup():
    base = datetime(2026, 11, 30, 0, 0, tzinfo=timezone.utc)
    rows = []
    # Clear preceding downtrend.
    for i in range(18):
        close = 1.1000 - i * 0.001
        rows.append(candle(base + timedelta(minutes=5*i), close + 0.0003,
                           close + 0.0005, close - 0.0005, close))
    # Hammer pattern candle.
    rows.append(candle(base + timedelta(minutes=90), 1.0833, 1.0848, 1.0770, 1.0839))
    # Separate bullish confirmation closes above the hammer high.
    rows.append(candle(base + timedelta(minutes=95), 1.0840, 1.0870, 1.0838, 1.0868))
    m15 = []
    for i in range(4):
        close = 1.10 - i * 0.002
        m15.append(candle(base + timedelta(minutes=15*i), close, close + 0.001,
                          close - 0.001, close))
    now = base + timedelta(minutes=101)
    return rows, m15, now


class CandlestickBinaryTests(unittest.TestCase):

    def test_catalog_contains_all_18_patterns(self):
        self.assertEqual(len(PATTERN_CATALOG), 18)
        self.assertEqual(len(set(PATTERN_CATALOG)), 18)

    def test_detector_reports_overlapping_patterns_in_one_pass(self):
        m5, _, _ = hammer_setup()
        stamp = m5[-2]["datetime"]
        # This geometry simultaneously qualifies as Hammer, Dragonfly Doji and Doji.
        m5[-2] = candle(stamp, 1.0833, 1.0845, 1.0770, 1.0839)
        names = [name for name, _ in _detect_patterns(m5)]
        self.assertIn("Hammer", names)
        self.assertIn("Dragonfly Doji", names)
        self.assertIn("Doji", names)

    def test_hammer_plus_separate_confirmation_generates_call(self):
        m5, m15, now = hammer_setup()
        result = evaluate_strict(m5, m15, now)
        self.assertEqual(result["action"], "BUY")
        self.assertEqual(result["pattern"], "Hammer")
        self.assertEqual(result["expiry_minutes"], 5)
        self.assertIn("confirmation", result["reason"].lower())
        self.assertGreaterEqual(result["quality_score"], 65)
        self.assertIn(result["quality_grade"], {"A+", "A", "B"})
        self.assertIn("Hammer", result["detected_patterns"])
        self.assertIn("open", result["pattern_candle_details"])
        self.assertIn("lower_wick", result["confirmation_candle_details"])

    def test_hammer_without_breakout_confirmation_waits(self):
        m5, m15, now = hammer_setup()
        m5[-1] = candle(m5[-1]["datetime"], 1.0840, 1.0850, 1.0838, 1.0848)
        result = evaluate_strict(m5, m15, now)
        self.assertEqual(result["action"], "WAIT")
        self.assertIn("confirmation candle did not close", result["reason"].lower())

    def test_doji_is_not_a_directional_signal(self):
        m5, m15, now = hammer_setup()
        stamp = m5[-2]["datetime"]
        m5[-2] = candle(stamp, 1.0800, 1.0850, 1.0750, 1.0801)
        result = evaluate_strict(m5, m15, now)
        self.assertEqual(result["action"], "WAIT")

    def test_latest_incomplete_confirmation_candle_is_rejected(self):
        m5, m15, now = hammer_setup()
        result = evaluate_strict(m5, m15, now - timedelta(minutes=2))
        self.assertEqual(result["action"], "WAIT")
        self.assertIn("not fully closed", result["reason"])

    def test_insufficient_history_fails_closed(self):
        self.assertEqual(evaluate_strict([], [])["action"], "WAIT")

    def test_signal_window_countdown(self):
        candle_open = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(_remaining_signal_window(candle_open.isoformat(), candle_open), 600)
        self.assertEqual(_remaining_signal_window(candle_open.isoformat(), candle_open + timedelta(minutes=5, seconds=30)), 270)
        self.assertEqual(_remaining_signal_window(candle_open.isoformat(), candle_open + timedelta(minutes=10)), 0)

    def test_last_emailed_candle_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            self.assertIsNone(_load_last_candle(path))
            _save_last_candle("2026-11-30T06:00:00+00:00", path)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["last_emailed_candle"],
                                 "2026-11-30T06:00:00+00:00")
            self.assertEqual(_load_last_candle(path), "2026-11-30T06:00:00+00:00")

    def test_scan_starts_at_1130_ist_on_weekdays(self):
        before = datetime(2026, 11, 30, 5, 59, tzinfo=timezone.utc)
        after = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
        self.assertFalse(_in_scan_window(before))
        self.assertTrue(_in_scan_window(after))

    def test_friday_session_continues_into_saturday_ist_until_new_york_close(self):
        open_session = datetime(2026, 11, 27, 21, 50, tzinfo=timezone.utc)
        closed_session = datetime(2026, 11, 27, 22, 0, tzinfo=timezone.utc)
        self.assertTrue(_market_is_open(open_session))
        self.assertFalse(_market_is_open(closed_session))
        self.assertTrue(_in_scan_window(open_session))
        self.assertFalse(_in_scan_window(closed_session))

    def test_sunday_before_open_and_monday_session(self):
        self.assertFalse(_market_is_open(datetime(2026, 11, 29, 21, 0, tzinfo=timezone.utc)))
        self.assertTrue(_market_is_open(datetime(2026, 11, 29, 22, 5, tzinfo=timezone.utc)))

    def test_weekend_waits_until_monday_1130_ist(self):
        saturday = datetime(2026, 11, 28, 7, 0, tzinfo=timezone.utc)
        monday_start = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
        self.assertEqual(_seconds_until_start(saturday), (monday_start - saturday).total_seconds())

    def test_email_includes_pattern_and_next_candle_expiry(self):
        signal_data = {
            "action": "BUY", "pattern": "Hammer",
            "pattern_candle_time": "2026-11-30T10:20:00+00:00",
            "candle_time": "2026-11-30T10:25:00+00:00",
            "context_15m": "BEARISH", "suggested_expiry_seconds": 265,
            "alert_sent_time": "2026-11-30T10:29:35+00:00",
            "quality_score": 82, "quality_grade": "A",
            "quality_components": {"pattern_strength": 20, "confirmation_strength": 25},
            "detected_patterns": ["Hammer", "Dragonfly Doji"],
            "pattern_candle_details": {
                "open": 1.08, "high": 1.09, "low": 1.07, "close": 1.085,
                "body": 0.005, "upper_wick": 0.005, "lower_wick": 0.01, "range": 0.02,
            },
            "confirmation_candle_details": {
                "open": 1.085, "high": 1.10, "low": 1.084, "close": 1.099,
                "body": 0.014, "upper_wick": 0.001, "lower_wick": 0.001, "range": 0.016,
            },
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
        self.assertIn("Primary pattern: Hammer", body)
        self.assertIn("Signal quality: 82/100 (A)", body)
        self.assertIn("Quality breakdown:", body)
        self.assertIn("All detected patterns: Hammer, Dragonfly Doji", body)
        self.assertIn("Pattern candle OHLC:", body)
        self.assertIn("Confirmation candle OHLC:", body)
        self.assertIn("Martingale assessment: NOT RECOMMENDED", body)
        self.assertIn("Suggested trade duration: 5 minutes from your entry", body)
        self.assertIn("Alert sent time (IST): 2026-11-30 03:59:35 PM IST", body)
        self.assertIn("Alert sent time (UTC): 2026-11-30 10:29:35 UTC", body)
        self.assertIn("Time remaining in target next candle at alert: 4 min 25 sec (265 seconds)", body)
        self.assertIn("duration starts when you enter", body)
        self.assertIn("decide your entry/expiry", body)
        self.assertNotIn("Only consider entry when at least 4 min 30 sec remain", body)

    def test_pending_call_is_direction_mismatch_not_a_claimed_binary_loss(self):
        m5, _, _ = hammer_setup()
        confirm_open = m5[-1]["datetime"]
        outcome_open = confirm_open + timedelta(minutes=5)
        state = {"pending_signal": {
            "action": "BUY", "pattern": "Hammer",
            "candle_time": confirm_open.isoformat(),
        }}
        self.assertIsNone(_resolve_pending_outcome(m5, state))
        m5.append(candle(outcome_open, 1.0868, 1.0870, 1.0840, 1.0842))
        self.assertEqual(_resolve_pending_outcome(m5, state), "DIRECTION_MISMATCH")
        self.assertEqual(state["previous_outcome"]["direction_check"], "DIRECTION_MISMATCH")
        self.assertNotIn("recovery_after_loss", state)
        self.assertNotIn("pending_signal", state)

    def test_pending_put_direction_match_is_not_a_claimed_binary_win(self):
        m5, _, _ = hammer_setup()
        confirm_open = m5[-1]["datetime"]
        outcome_open = confirm_open + timedelta(minutes=5)
        state = {"pending_signal": {
            "action": "SELL", "pattern": "Shooting Star",
            "candle_time": confirm_open.isoformat(),
        }}
        m5.append(candle(outcome_open, 1.0868, 1.0870, 1.0840, 1.0842))
        self.assertEqual(_resolve_pending_outcome(m5, state), "DIRECTION_MATCH")
        self.assertEqual(state["previous_outcome"]["direction_check"], "DIRECTION_MATCH")
        self.assertNotIn("recovery_after_loss", state)

    def test_email_labels_previous_direction_check_without_claiming_recovery(self):
        signal_data = {
            "action": "BUY", "pattern": "Hammer",
            "pattern_candle_time": "2026-11-30T10:20:00+00:00",
            "candle_time": "2026-11-30T10:25:00+00:00",
            "context_15m": "BEARISH", "suggested_expiry_seconds": 265,
            "previous_direction_check": "DIRECTION_MISMATCH",
            "quality_score": 70, "quality_grade": "B",
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        body = message.get_content()
        self.assertIn("Previous candle direction check: DIRECTION_MISMATCH", body)
        self.assertIn("NOT a confirmed binary-options result", body)
        self.assertNotIn("SECOND-CHANCE SETUP", body)
        self.assertIn("B grade — lowest available stake only", body)
        self.assertIn("Do not double", body)
        self.assertIn("Martingale assessment: NOT RECOMMENDED", body)

    def test_email_down_subject(self):
        signal_data = {
            "action": "SELL", "pattern": "Shooting Star",
            "pattern_candle_time": "2026-11-30T10:20:00+00:00",
            "candle_time": "2026-11-30T10:25:00+00:00",
            "context_15m": "BULLISH", "suggested_expiry_seconds": 205,
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["Subject"], "Call Down")
        self.assertIn("Primary pattern: Shooting Star", message.get_content())
        self.assertIn("Quality grade unavailable — do not trade", message.get_content())


if __name__ == "__main__":
    unittest.main()
