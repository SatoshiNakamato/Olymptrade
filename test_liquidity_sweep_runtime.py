import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from binary_signal_bot.liquidity_sweep_runtime import (
    new_state, reset_for_block, arm_window_open, arm_level, wick_crossed_level,
    block_sweep_history, mark_swept, mark_confirmation, fire_signal,
    miss_fire, acknowledge_placed, record_result, advance_trading_day,
    gate_bitmask,
)

UTC = timezone.utc


class RuntimeStateTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 3, 7, 0, tzinfo=UTC)
        self.block = {"name": "LONDON", "start": self.start,
                      "end": self.start + timedelta(hours=3)}
        self.level = {"rung": "PRIOR_DAY", "level": 1.1000,
                      "side": "LOW", "direction": "CALL"}

    def test_arm_only_first_90_minutes(self):
        self.assertTrue(arm_window_open(self.start + timedelta(minutes=89), self.block))
        self.assertFalse(arm_window_open(self.start + timedelta(minutes=90), self.block))


    def test_arm_rejects_missing_or_wide_spread_and_prior_block_wick(self):
        state = new_state()
        now = self.start + timedelta(minutes=5)
        state, reason = arm_level(state, self.level, self.block, now,
                                  spread_pips=None, candles_in_block=[])
        self.assertEqual(reason, "ARM_SPREAD_GATE")
        state, reason = arm_level(state, self.level, self.block, now,
                                  spread_pips=0.8, candles_in_block=[])
        self.assertEqual(reason, "ARMED")
        state = new_state()
        prior = {"datetime": self.start + timedelta(minutes=1), "open": 1.1001,
                 "high": 1.1002, "low": 1.0998, "close": 1.1001}
        state, reason = arm_level(state, self.level, self.block, now,
                                  spread_pips=0.8, candles_in_block=[prior])
        self.assertEqual(reason, "LEVEL_ALREADY_SWEPT_THIS_BLOCK")

    def test_first_sweep_is_wick_only_and_block_scoped(self):
        candle = {"datetime": self.start, "open": 1.1001, "high": 1.1002,
                  "low": 1.0998, "close": 1.1001}
        self.assertTrue(wick_crossed_level(candle, 1.1000, "LOW"))
        self.assertTrue(block_sweep_history([candle], 1.1000, "LOW", self.start))
        old = dict(candle, datetime=self.start - timedelta(minutes=5))
        self.assertFalse(block_sweep_history([old], 1.1000, "LOW", self.start))

    def test_miss_releases_and_two_miss_limit(self):
        state = new_state()
        state.update({"state": "FIRED", "block_id": "LONDON"})
        state, status = miss_fire(state, self.start, "USER_MISS")
        self.assertEqual(status, "MISS")
        self.assertFalse(state["daily_lock"])
        self.assertEqual(state["state"], "IDLE")
        state.update({"state": "FIRED"})
        state, _ = miss_fire(state, self.start, "TIMEOUT")
        self.assertEqual(state["misses_in_block"], 2)

    def test_full_transition_and_ack_locks_only_placed(self):
        state = new_state()
        state, _ = reset_for_block(state, self.block), "RESET"
        state.update({"state": "ARMED"})
        candle = {"datetime": self.start, "open": 1.1002, "high": 1.1002,
                  "low": 1.0997, "close": 1.0999}
        state, _ = mark_swept(state, candle, self.level, self.block,
                              self.start + timedelta(minutes=5), [candle])
        state, _ = mark_confirmation(state, True, self.start + timedelta(minutes=10))
        signal = {"confirmation_close": (self.start + timedelta(minutes=10)).isoformat(),
                  "spread_pips": 0.8}
        state, _ = fire_signal(state, signal, self.start + timedelta(minutes=10))
        self.assertFalse(state["daily_lock"])
        placed_at = self.start + timedelta(minutes=10, seconds=30)
        state, result = acknowledge_placed(state, signal, placed_at)
        self.assertEqual(result["status"], "PLACED")
        self.assertTrue(state["daily_lock"])
        self.assertEqual(state["trades_today"], 1)

    def test_expiry_misalignment_becomes_miss_without_lock(self):
        state = new_state()
        state["state"] = "FIRED"
        signal = {"confirmation_close": self.start.isoformat()}
        state, result = acknowledge_placed(
            state, signal, self.start + timedelta(seconds=92))
        self.assertEqual(result["status"], "MISS")
        self.assertFalse(state["daily_lock"])

    def test_two_losses_start_two_trading_day_stand_down(self):
        state = new_state()
        state.update({"daily_lock": True, "last_trade_date": "2026-12-03"})
        state = record_result(state, "LOSS", "2026-12-03")
        # A second loss must belong to a second placed trade, not a duplicate result.
        state.update({"daily_lock": True, "result_recorded": False,
                      "last_trade_date": "2026-12-04"})
        state = record_result(state, "LOSS", "2026-12-04")
        self.assertEqual(state["stand_down_days_remaining"], 2)
        state = advance_trading_day(state, "2026-12-05")
        self.assertEqual(state["stand_down_days_remaining"], 1)
        state = advance_trading_day(state, "2026-12-06")
        self.assertEqual(state["stand_down_days_remaining"], 0)

    def test_gate_bitmask_records_each_rejection(self):
        mask, rejected = gate_bitmask({"spread": True, "atr": False, "bias": False},
                                      ["spread", "atr", "bias"])
        self.assertEqual(mask, 6)
        self.assertEqual(rejected, ["atr", "bias"])

    def test_block_reset_preserves_daily_lock(self):
        state = new_state()
        state["daily_lock"] = True
        later = {"name": "NEW_YORK", "start": self.start + timedelta(hours=5),
                 "end": self.start + timedelta(hours=8)}
        state = reset_for_block(state, later)
        self.assertEqual(state["state"], "IDLE")
        self.assertTrue(state["daily_lock"])


if __name__ == "__main__":
    unittest.main()
