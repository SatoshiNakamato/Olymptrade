"""Runtime state/risk engine for the EUR/USD liquidity-sweep strategy.

This module is deliberately independent of email/UI and broker APIs. It enforces
block-scoped first sweeps, state transitions, placement-only daily locks,
miss limits, and consecutive-loss stand-down. No order execution exists here.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any

from .liquidity_sweep import PIP, MIN_SWEEP_PIPS, MAX_SPREAD_PIPS, sweep, expiry_plan

UTC = timezone.utc
VALID_STATES = {"IDLE", "ARMED", "SWEPT", "CONFIRMED", "FIRED", "DONE"}


def as_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def block_identity(block: dict) -> str:
    if not block or not block.get("start") or not block.get("end"):
        return ""
    return f"{block['name']}:{as_utc(block['start']).isoformat()}"


def arm_window_open(now, block, arm_minutes=90) -> bool:
    now = as_utc(now)
    if not block or not block.get("start") or not block.get("end"):
        return False
    start, end = as_utc(block["start"]), as_utc(block["end"])
    return start <= now < min(end, start + timedelta(minutes=arm_minutes))


def wick_crossed_level(candle: dict, level: float, side: str,
                       minimum_pips: float = MIN_SWEEP_PIPS) -> bool:
    """FIRST_SWEEP is wick-only: candle colour, close and body do not matter."""
    distance = minimum_pips * PIP
    if side == "LOW":
        return float(candle["low"]) <= float(level) - distance
    if side == "HIGH":
        return float(candle["high"]) >= float(level) + distance
    raise ValueError("side must be LOW or HIGH")


def block_sweep_history(candles, level, side, block_start, before=None):
    start = as_utc(block_start)
    end = as_utc(before) if before is not None else None
    for candle in candles:
        stamp = as_utc(candle["datetime"])
        if stamp < start or (end is not None and stamp >= end):
            continue
        if wick_crossed_level(candle, level, side):
            return True
    return False


def both_extremes_swept(candles, low_level, high_level, block_start, before=None):
    return (
        block_sweep_history(candles, low_level, "LOW", block_start, before)
        and block_sweep_history(candles, high_level, "HIGH", block_start, before)
    )


def new_state():
    return {
        "state": "IDLE",
        "block_id": "",
        "block_name": "",
        "rung": None,
        "level": None,
        "level_side": None,
        "direction": None,
        "misses_in_block": 0,
        "trades_today": 0,
        "daily_lock": False,
        "consecutive_losses": 0,
        "stand_down_until": None,
        "last_trade_date": None,
        "last_result": None,
        "active_fire": None,
    }


def normalize_state(value):
    result = new_state()
    if isinstance(value, dict):
        result.update(deepcopy(value))
    if result["state"] not in VALID_STATES:
        result["state"] = "IDLE"
    return result


def reset_for_block(state, block):
    state = normalize_state(state)
    identity = block_identity(block)
    if identity and identity != state.get("block_id"):
        # Block counters and setup state reset; daily risk locks survive.
        state.update({
            "state": "IDLE", "block_id": identity,
            "block_name": block.get("name"), "rung": None, "level": None,
            "level_side": None, "direction": None, "misses_in_block": 0,
            "active_fire": None,
        })
    return state


def arm_level(state, level, block, now, arm_minutes=90, candles_in_block=None,
              opposite_level=None, opposite_side=None, spread_pips=None):
    state = reset_for_block(state, block)
    now = as_utc(now)
    if not arm_window_open(now, block, arm_minutes):
        return state, "ARM_WINDOW_CLOSED"
    if spread_pips is None or float(spread_pips) >= MAX_SPREAD_PIPS:
        return state, "ARM_SPREAD_GATE"
    if state.get("daily_lock") or int(state.get("trades_today", 0)) >= 1:
        return state, "DAILY_LOCK"
    until = state.get("stand_down_until")
    if int(state.get("stand_down_days_remaining", 0)) > 0:
        return state, "LOSS_STAND_DOWN"
    if until and now.date() <= as_utc(until).date():
        return state, "LOSS_STAND_DOWN"
    history = candles_in_block or []
    if block_sweep_history(history, level["level"], level["side"], block["start"], before=now):
        return state, "LEVEL_ALREADY_SWEPT_THIS_BLOCK"
    if (opposite_level is not None and opposite_side is not None
            and block_sweep_history(history, opposite_level, opposite_side,
                                    block["start"], before=now)):
        return state, "BLOCK_DEAD_BOTH_EXTREMES_SWEPT"
    if state["misses_in_block"] >= 2:
        return state, "BLOCK_MISS_LIMIT"
    if state["state"] not in {"IDLE"}:
        return state, "STATE_NOT_IDLE"
    state.update({
        "state": "ARMED", "rung": level["rung"], "level": float(level["level"]),
        "level_side": level["side"], "direction": level["direction"],
    })
    return state, "ARMED"


def mark_swept(state, candle, level, block, now, candles_in_block):
    state = reset_for_block(state, block)
    if state["state"] != "ARMED":
        return state, "NOT_ARMED"
    if both_extremes_swept(
        candles_in_block,
        level.get("opposite_low", level["level"] if level["side"] == "LOW" else float("-inf")),
        level.get("opposite_high", level["level"] if level["side"] == "HIGH" else float("inf")),
        block["start"], before=as_utc(candle["datetime"]) + timedelta(minutes=5)
    ) if level.get("opposite_low") is not None and level.get("opposite_high") is not None else False:
        state["state"] = "IDLE"
        return state, "BLOCK_DEAD_BOTH_EXTREMES_SWEPT"
    if not sweep(candle, float(level["level"]), level["side"]):
        return state, "NO_QUALIFYING_SWEEP"
    state["state"] = "SWEPT"
    state["sweep_bar_time"] = as_utc(candle["datetime"]).isoformat()
    return state, "GET_READY"


def mark_confirmation(state, confirms, now):
    state = normalize_state(state)
    if state["state"] != "SWEPT":
        return state, "NOT_SWEPT"
    if not confirms:
        state.update({"state": "IDLE", "sweep_bar_time": None})
        return state, "STAND_DOWN_NON_CONFIRMING_CANDLE"
    state["state"] = "CONFIRMED"
    state["confirmation_close"] = as_utc(now).isoformat()
    return state, "CONFIRMED"


def fire_signal(state, signal, now):
    state = normalize_state(state)
    if state["state"] != "CONFIRMED":
        return state, "NOT_CONFIRMED"
    spread = signal.get("spread_pips")
    if spread is None or float(spread) >= MAX_SPREAD_PIPS:
        state.update({"state": "IDLE", "active_fire": None})
        return state, "FIRE_SPREAD_GATE"
    state["state"] = "FIRED"
    state["active_fire"] = deepcopy(signal)
    state["fire_sent_at"] = as_utc(now).isoformat()
    return state, "FIRE"


def miss_fire(state, now, reason):
    state = normalize_state(state)
    if state["state"] not in {"FIRED", "CONFIRMED"}:
        return state, "NO_ACTIVE_FIRE"
    state["misses_in_block"] = int(state.get("misses_in_block", 0)) + 1
    state.update({
        "state": "IDLE", "active_fire": None, "sweep_bar_time": None,
        "last_miss_at": as_utc(now).isoformat(), "last_miss_reason": str(reason),
    })
    # A MISS never locks the day or consumes a placed-trade slot.
    return state, "MISS"


def acknowledge_placed(state, signal, ack_time, fill_time=None, next_bar_close=None):
    state = normalize_state(state)
    if state["state"] != "FIRED":
        return state, {"status": "REJECTED", "reason": "No active FIRE"}
    confirmation = as_utc(signal["confirmation_close"])
    placed_at = as_utc(fill_time or ack_time)
    hard_cut = confirmation + timedelta(seconds=90)
    if next_bar_close is not None:
        hard_cut = min(hard_cut, as_utc(next_bar_close))
    if placed_at >= hard_cut:
        state, _ = miss_fire(state, ack_time, "ENTRY_VALIDITY_EXPIRED")
        return state, {"status": "MISS", "reason": "90-second or next-bar hard cut"}
    result = expiry_plan(confirmation, placed_at)
    if result is None:
        state, _ = miss_fire(state, ack_time, "EXPIRY_ALIGNMENT_FAILED")
        return state, {"status": "MISS", "reason": "Expiry outside +/-30 seconds"}
    trade_date = as_utc(fill_time or ack_time).date().isoformat()
    state.update({
        "state": "DONE", "daily_lock": True, "trades_today": 1,
        "last_trade_date": trade_date, "active_fire": None, "result_recorded": False,
        "placed_record": {
            "placed_at": as_utc(fill_time or ack_time).isoformat(),
            "target_expiry": result["target_expiry"].isoformat(),
            "duration_seconds": result["duration_seconds"],
            "actual_expiry": result["actual_expiry"].isoformat(),
        },
    })
    return state, {"status": "PLACED", **{
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in result.items()
    }}


def record_result(state, result, trading_day, now=None, stand_down_days=2):
    state = normalize_state(state)
    normalized = str(result).strip().upper()
    if normalized not in {"WIN", "LOSS", "TIE"}:
        raise ValueError("result must be WIN, LOSS or TIE")
    if not state.get("daily_lock"):
        raise ValueError("cannot record result without a placed trade")
    if state.get("result_recorded"):
        raise ValueError("result already recorded for this placed trade")
    if normalized == "LOSS":
        state["consecutive_losses"] = int(state.get("consecutive_losses", 0)) + 1
    elif normalized == "WIN":
        state["consecutive_losses"] = 0
    state["last_result"] = normalized
    state["result_recorded"] = True
    if state["consecutive_losses"] >= 2:
        # Calendar days are persisted; caller supplies trading-day calendar
        # progression when advancing the lock via advance_trading_day().
        state["stand_down_days_remaining"] = int(stand_down_days)
        state["stand_down_started"] = str(trading_day)
    return state


def advance_trading_day(state, trading_day):
    state = normalize_state(state)
    current = str(trading_day)
    if state.get("last_trade_date") and current != state["last_trade_date"]:
        state["daily_lock"] = False
        state["trades_today"] = 0
        state["state"] = "IDLE" if state["state"] == "DONE" else state["state"]
    remaining = int(state.get("stand_down_days_remaining", 0))
    if remaining and current != state.get("stand_down_started"):
        state["stand_down_days_remaining"] = max(0, remaining - 1)
        state["stand_down_started"] = current
        if state["stand_down_days_remaining"] == 0:
            state["consecutive_losses"] = 0
    return state


def gate_bitmask(gates: dict[str, bool], order=None):
    """Stable gate bitmask; bit 0 is the first configured gate."""
    names = list(order or sorted(gates))
    mask = 0
    rejected = []
    for index, name in enumerate(names):
        if not gates.get(name, False):
            mask |= 1 << index
            rejected.append(name)
    return mask, rejected
