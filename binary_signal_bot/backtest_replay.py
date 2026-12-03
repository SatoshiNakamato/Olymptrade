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
                     pip=0.0001, payout=0.80, next_bar_close=None):
    """Return MISS or a simulated binary outcome; no tick after hard cut can fill."""
    confirmation = parse_time(candidate["confirmation_close"])
    hard_cut = confirmation + timedelta(seconds=latency_seconds)
    if next_bar_close is not None:
        hard_cut = min(hard_cut, parse_time(next_bar_close))
    fill_tick = next((tick for tick in ticks
                      if confirmation <= tick["timestamp"] < hard_cut), None)
    if fill_tick is None:
        return {"status": "MISS", "included_in_stats": False}
    direction = candidate["direction"]
    raw_fill = fill_tick["ask"] if direction == "CALL" else fill_tick["bid"]
    fill = raw_fill + slippage_pips * pip if direction == "CALL" else raw_fill - slippage_pips * pip
    target = confirmation + timedelta(seconds=600)
    expiry_tick = next((tick for tick in ticks if tick["timestamp"] >= target), None)
    if expiry_tick is None:
        return {"status": "NO_EXPIRY_DATA", "included_in_stats": False}
    exit_price = expiry_tick["bid"] if direction == "CALL" else expiry_tick["ask"]
    won = exit_price > fill if direction == "CALL" else exit_price < fill
    return {
        "status": "WIN" if won else "LOSS", "included_in_stats": True,
        "fill_time": fill_tick["timestamp"].isoformat(), "fill_price": fill,
        "target_expiry": target.isoformat(), "actual_expiry": expiry_tick["timestamp"].isoformat(),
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
