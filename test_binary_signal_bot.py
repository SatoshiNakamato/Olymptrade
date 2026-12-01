import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from binary_signal_bot.strict_strategy import evaluate_strict, evaluate_early_setup, evaluate_recovery_confirmation, _pattern, _detect_patterns, PATTERN_CATALOG
from binary_signal_bot import worker as binary_worker
from binary_signal_bot.worker import (
    _in_scan_window, _seconds_until_start, _market_is_open,
    _load_last_candle, _save_last_candle, _send, _resolve_pending_outcome,
    _remaining_signal_window, _setup_slot_key, _restore_last_setup_slot,
    _handle_pending_recovery, _alert_cooldown_remaining,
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

    def test_early_setup_detects_latest_completed_pattern_without_confirmation(self):
        m5, m15, now = hammer_setup()
        stamp = m5[-1]["datetime"]
        m5[-1] = candle(stamp, 1.0833, 1.0848, 1.0770, 1.0839)
        for i, row in enumerate(m15):
            row["close"] = 1.0 + i * 0.01
        result = evaluate_early_setup(m5, m15, now)
        self.assertEqual(result["action"], "BUY")
        self.assertIn("Hammer", result["pattern"].split(" + "))
        self.assertIn("Hammer", result["detected_patterns"])
        self.assertEqual(result["context_15m"], "BULLISH")
        self.assertIn("manual", result["reason"].lower())

    def test_early_setup_rejects_buy_when_15m_context_is_bearish(self):
        m5, m15, now = hammer_setup()
        stamp = m5[-1]["datetime"]
        m5[-1] = candle(stamp, 1.0833, 1.0848, 1.0770, 1.0839)
        result = evaluate_early_setup(m5, m15, now)
        self.assertEqual(result["action"], "WAIT")
        self.assertEqual(result["context_15m"], "BEARISH")
        self.assertIn("does not align with BUY", result["reason"])

    def test_early_setup_rejects_directional_setup_when_15m_is_flat(self):
        m5, m15, now = hammer_setup()
        stamp = m5[-1]["datetime"]
        m5[-1] = candle(stamp, 1.0833, 1.0848, 1.0770, 1.0839)
        for row in m15:
            row["close"] = 1.0
        result = evaluate_early_setup(m5, m15, now)
        self.assertEqual(result["action"], "WAIT")
        self.assertEqual(result["context_15m"], "FLAT")

    def test_early_setup_rejects_sell_when_15m_context_is_bullish(self):
        m5, m15, now = hammer_setup()
        for i, row in enumerate(m15):
            row["close"] = 1.0 + i * 0.01
        with patch("binary_signal_bot.strict_strategy._detect_patterns", return_value=[
            ("Bearish Engulfing", "SELL")
        ]):
            result = evaluate_early_setup(m5, m15, now)
        self.assertEqual(result["action"], "WAIT")
        self.assertEqual(result["context_15m"], "BULLISH")
        self.assertIn("does not align with SELL", result["reason"])

    def test_early_setup_allows_sell_when_15m_context_is_bearish(self):
        m5, m15, now = hammer_setup()
        with patch("binary_signal_bot.strict_strategy._detect_patterns", return_value=[
            ("Bearish Engulfing", "SELL")
        ]):
            result = evaluate_early_setup(m5, m15, now)
        self.assertEqual(result["action"], "SELL")
        self.assertEqual(result["context_15m"], "BEARISH")

    def test_early_setup_waits_for_latest_candle_to_close(self):
        m5, m15, now = hammer_setup()
        stamp = m5[-1]["datetime"]
        m5[-1] = candle(stamp, 1.0833, 1.0848, 1.0770, 1.0839)
        result = evaluate_early_setup(m5, m15, now - timedelta(minutes=2))
        self.assertEqual(result["action"], "WAIT")
        self.assertIn("not fully closed", result["reason"])

    def test_early_setup_conflicting_patterns_follow_bullish_15m_context(self):
        m5, m15, now = hammer_setup()
        stamp = m5[-1]["datetime"]
        m5[-1] = candle(stamp, 1.0833, 1.0848, 1.0770, 1.0839)
        for i, row in enumerate(m15):
            row["close"] = 1.0 + i * 0.01
        with patch("binary_signal_bot.strict_strategy._detect_patterns", return_value=[
            ("Bullish Engulfing", "BUY"), ("Bearish Engulfing", "SELL")
        ]):
            result = evaluate_early_setup(m5, m15, now)
        self.assertEqual(result["action"], "BUY")
        self.assertIn("Bullish Engulfing", result["pattern"])
        self.assertNotIn("Bearish Engulfing", result["pattern"])

    def test_early_setup_conflicting_patterns_wait_when_15m_is_flat(self):
        m5, m15, now = hammer_setup()
        stamp = m5[-1]["datetime"]
        m5[-1] = candle(stamp, 1.0833, 1.0848, 1.0770, 1.0839)
        for row in m15:
            row["close"] = 1.0
        with patch("binary_signal_bot.strict_strategy._detect_patterns", return_value=[
            ("Bullish Engulfing", "BUY"), ("Bearish Engulfing", "SELL")
        ]):
            result = evaluate_early_setup(m5, m15, now)
        self.assertEqual(result["action"], "WAIT")
        self.assertEqual(result["context_15m"], "FLAT")

    def test_mixed_email_shows_both_checks_and_no_call_rule(self):
        signal_data = {
            "action": "MIXED",
            "pattern": "Bullish Engulfing + Bearish Engulfing",
            "alert_sent_time": "2026-12-01T08:00:23+00:00",
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["Subject"], "EUR/USD — MIXED SETUP — WAIT")
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("bigger GREEN body", body)
        self.assertIn("bigger RED body", body)
        self.assertIn("If both or neither qualify, NO CALL", body)

    def test_saved_setup_slot_is_restored_after_restart(self):
        saved_slot = _setup_slot_key("2026-12-01T08:15:00+00:00")
        restored = _restore_last_setup_slot({
            "last_early_setup_slot": saved_slot,
            "last_early_setup_candle": "2026-12-01T08:15:00+00:00",
        })
        self.assertEqual(restored, saved_slot)
        self.assertEqual(
            _restore_last_setup_slot({"last_early_setup_candle": "2026-12-01T08:15:00+00:00"}),
            saved_slot,
        )

    def test_pending_recovery_sends_once_and_clears_state(self):
        setup_time = datetime(2026, 12, 1, 8, 15, tzinfo=timezone.utc)
        confirmation = candle(setup_time + timedelta(minutes=5), 1.1, 1.102, 1.098, 1.099)
        state = {
            "pending_recovery_setup": {
                "direction": "BUY",
                "candle_time": setup_time.isoformat(),
                "setup_candle": {"low": 1.09, "high": 1.11},
            }
        }
        recovery = {
            "action": "BUY", "recovery_confirmation": True, "reason": "test recovery"
        }
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            with patch("binary_signal_bot.worker.evaluate_recovery_confirmation", return_value=recovery) as evaluate, \
                 patch("binary_signal_bot.worker._send") as send:
                result = _handle_pending_recovery(
                    state, [confirmation], [], setup_time + timedelta(minutes=10), path
                )
                self.assertIs(result, recovery)
                evaluate.assert_called_once()
                send.assert_called_once()
                self.assertNotIn("pending_recovery_setup", state)
                with open(path, encoding="utf-8") as handle:
                    self.assertNotIn("pending_recovery_setup", json.load(handle))
                self.assertIsNone(_handle_pending_recovery(
                    state, [confirmation], [], setup_time + timedelta(minutes=11), path
                ))
                send.assert_called_once()

    def test_invalid_pending_recovery_does_not_send_email(self):
        state = {
            "pending_recovery_setup": {
                "direction": "BUY",
                "candle_time": "not-a-timestamp",
                "setup_candle": {"low": 1.09, "high": 1.11},
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            with patch("binary_signal_bot.worker._send") as send:
                self.assertIsNone(_handle_pending_recovery(state, [], [], datetime.now(timezone.utc), path))
                send.assert_not_called()
                self.assertNotIn("pending_recovery_setup", state)

    def test_normal_alert_cooldown_blocks_opposite_signal_for_five_minutes(self):
        sent = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
        state = {"last_early_setup_alert_at": sent.isoformat()}
        self.assertEqual(
            _alert_cooldown_remaining(state, sent + timedelta(seconds=50)), 250
        )
        self.assertEqual(
            _alert_cooldown_remaining(state, sent + timedelta(minutes=5)), 0
        )

    def test_invalid_alert_cooldown_state_does_not_block_signals(self):
        now = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(
            _alert_cooldown_remaining({"last_early_setup_alert_at": "bad-time"}, now), 0
        )

    def test_dedupe_uses_five_minute_slot_not_raw_timestamp(self):
        first = "2026-12-01T08:15:00+00:00"
        same_slot = "2026-12-01T08:15:28+00:00"
        next_slot = "2026-12-01T08:20:00+00:00"
        self.assertEqual(_setup_slot_key(first), _setup_slot_key(same_slot))
        self.assertNotEqual(_setup_slot_key(first), _setup_slot_key(next_slot))

    def test_email_contains_simple_manual_up_confirmation_rule(self):
        signal_data = {
            "action": "BUY", "pattern": "Hammer",
            "setup_candle_details": {"open": 1.1, "close": 1.2},
            "alert_sent_time": "2026-12-01T08:00:23+00:00",
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["Subject"], "EUR/USD — EARLY SETUP CALL UP")
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("bigger GREEN body than the setup candle OR a longer LOWER wick", body)
        self.assertIn("PREVIOUS CANDLE: GREEN", body)
        self.assertIn("WAIT FOR IT TO CLOSE", body)
        self.assertNotIn("small body", body.lower())
        self.assertNotIn("long upper wick", body.lower())
        self.assertNotIn("quality", body.lower())
        self.assertNotIn("martingale", body.lower())

    def test_email_contains_mirrored_manual_down_confirmation_rule(self):
        signal_data = {
            "action": "SELL", "pattern": "Shooting Star",
            "setup_candle_details": {"open": 1.2, "close": 1.1},
            "alert_sent_time": "2026-12-01T08:00:23+00:00",
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["Subject"], "EUR/USD — EARLY SETUP CALL DOWN")
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("bigger RED body than the setup candle OR a longer UPPER wick", body)
        self.assertIn("PREVIOUS CANDLE: RED", body)
        self.assertIn("WAIT FOR IT TO CLOSE", body)

    def test_worker_imports_recovery_evaluator(self):
        self.assertIs(binary_worker.evaluate_recovery_confirmation, evaluate_recovery_confirmation)

    def test_martingale_email_uses_real_line_breaks(self):
        signal_data = {
            "action": "BUY", "recovery_confirmation": True,
            "confirmation_candle_details": {"open": 1.2, "close": 1.1},
            "reason": "Red candle with lower-wick rejection",
            "alert_sent_time": "2026-12-01T08:00:23+00:00",
        }
        with patch.dict(os.environ, {
            "GMAIL_SENDER": "sender@example.com",
            "GMAIL_APP_PASSWORD": "test-password",
            "ALERT_TO": "recipient@example.com",
        }), patch("binary_signal_bot.worker.smtplib.SMTP_SSL") as smtp:
            _send(signal_data)
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["Subject"], "EUR/USD — MARTINGALE UP")
        body = message.get_content()
        self.assertIn("DETECTED AT:", body)
        self.assertIn("PREVIOUS CANDLE: RED (recovery confirmation)", body)
        self.assertIn("POSSIBLE UP RECOVERY CONFIRMATION", body)

    def test_up_recovery_requires_red_rejection_wick_and_bullish_15m(self):
        m5, m15, now = hammer_setup()
        setup = candle(now - timedelta(minutes=10), 1.0800, 1.0820, 1.0780, 1.0810)
        confirm = candle(now - timedelta(minutes=5), 1.0810, 1.0815, 1.0780, 1.0808)
        for i, row in enumerate(m15):
            row["close"] = 1.0 + i * 0.01
        result = evaluate_recovery_confirmation("BUY", setup, confirm, m15, now)
        self.assertEqual(result["action"], "BUY")
        self.assertTrue(result["recovery_confirmation"])
        self.assertEqual(result["confirmation_candle_details"]["open"], confirm["open"])
        self.assertEqual(result["confirmation_candle_details"]["close"], confirm["close"])

    def test_recovery_rejected_when_15m_context_opposes(self):
        m5, m15, now = hammer_setup()
        setup = candle(now - timedelta(minutes=10), 1.0800, 1.0820, 1.0780, 1.0810)
        confirm = candle(now - timedelta(minutes=5), 1.0810, 1.0815, 1.0780, 1.0808)
        for i, row in enumerate(m15):
            row["close"] = 1.10 - i * 0.01
        result = evaluate_recovery_confirmation("BUY", setup, confirm, m15, now)
        self.assertEqual(result["action"], "WAIT")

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



if __name__ == "__main__":
    unittest.main()
