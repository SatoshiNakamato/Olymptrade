"""Latency-aware replay helpers for precomputed FIRE candidates and bid/ask ticks.

Input is CSV because historical tick sources have different schemas. The caller
must normalize to UTC timestamp,bid,ask. This module never fabricates data.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc


def parse_time(value):
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


def load_ticks(path):
    ticks = []
    with Path(path).open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            bid, ask = float(row["bid"]), float(row["ask"])
            if bid <= 0 or ask < bid:
                continue
            ticks.append({"timestamp": parse_time(row["timestamp"]), "bid": bid, "ask": ask})
    return sorted(ticks, key=lambda item: item["timestamp"])


def replay_candidate(candidate, ticks, latency_seconds=90, slippage_pips=0.5,
                     pip=0.0001, payout=0.80, next_bar_close=None,
                     maximum_spread_pips=1.2):
    """Replay a candidate with the 90s/next-bar hard cut and executable bid/ask."""
    confirmation = parse_time(candidate["confirmation_close"])
    hard_cut = confirmation + timedelta(seconds=latency_seconds)
    if next_bar_close is not None:
        hard_cut = min(hard_cut, parse_time(next_bar_close))
    fill_tick = next((tick for tick in ticks
                      if confirmation <= tick["timestamp"] < hard_cut), None)
    if fill_tick is None:
        return {"status": "MISS", "included_in_stats": False}
    spread = (fill_tick["ask"] - fill_tick["bid"]) / pip
    if spread >= maximum_spread_pips:
        return {"status": "MISS_SPREAD", "included_in_stats": False,
                "spread_pips": spread}
    direction = candidate.get("direction", candidate.get("action"))
    if direction not in {"CALL", "PUT"}:
        return {"status": "INVALID_DIRECTION", "included_in_stats": False}
    raw_fill = fill_tick["ask"] if direction == "CALL" else fill_tick["bid"]
    fill = raw_fill + slippage_pips * pip if direction == "CALL" else raw_fill - slippage_pips * pip
    target = confirmation + timedelta(seconds=600)
    remaining = (target - fill_tick["timestamp"]).total_seconds()
    duration = int((remaining + 30) // 60) * 60
    if duration <= 0:
        return {"status": "MISS", "included_in_stats": False}
    actual_expiry = fill_tick["timestamp"] + timedelta(seconds=duration)
    if abs((actual_expiry - target).total_seconds()) > 30:
        return {"status": "MISS_EXPIRY", "included_in_stats": False}
    expiry_tick = next((tick for tick in ticks if tick["timestamp"] >= actual_expiry), None)
    if expiry_tick is None:
        return {"status": "NO_EXPIRY_DATA", "included_in_stats": False}
    exit_price = expiry_tick["bid"] if direction == "CALL" else expiry_tick["ask"]
    if exit_price == fill:
        return {"status": "TIE_UNRESOLVED", "included_in_stats": False,
                "fill_price": fill, "exit_price": exit_price}
    won = exit_price > fill if direction == "CALL" else exit_price < fill
    return {
        "status": "WIN" if won else "LOSS", "included_in_stats": True,
        "fill_time": fill_tick["timestamp"].isoformat(), "fill_price": fill,
        "spread_pips": spread, "target_expiry": target.isoformat(),
        "computed_duration_seconds": duration, "actual_expiry": actual_expiry.isoformat(),
        "observed_expiry_tick": expiry_tick["timestamp"].isoformat(),
        "exit_price": exit_price, "payout": float(payout),
        "net_return_per_unit": float(payout) if won else -1.0,
    }


def walk_forward_split(rows, in_sample_fraction=0.70):
    ordered = sorted(rows, key=lambda row: parse_time(row["confirmation_close"]))
    split = int(len(ordered) * in_sample_fraction)
    return ordered[:split], ordered[split:]


def summarize(results):
    trades = [row for row in results if row.get("included_in_stats")]
    wins = [row for row in trades if row["status"] == "WIN"]
    losses = [row for row in trades if row["status"] == "LOSS"]
    gross_profit = sum(row["payout"] for row in wins)
    gross_loss = float(len(losses))
    net = gross_profit - gross_loss
    return {
        "trades": len(trades), "wins": len(wins), "losses": len(losses),
        "hit_rate": len(wins) / len(trades) if trades else None,
        "expectancy": net / len(trades) if trades else None,
        "profit_factor": gross_profit / gross_loss if gross_loss else (float("inf") if gross_profit else None),
        "misses_excluded": sum(1 for row in results if row.get("status") == "MISS"),
        "max_consecutive_losses": _max_loss_streak(trades),
    }


def _max_loss_streak(trades):
    best = current = 0
    for row in trades:
        current = current + 1 if row["status"] == "LOSS" else 0
        best = max(best, current)
    return best
