"""Live strict EUR/USD 15m trend + 5m pullback strategy for alert generation."""
from datetime import datetime, timezone, timedelta
from .strategy import _ema, _rsi


def _atr(rows, period=14):
    true_ranges = []
    for i, row in enumerate(rows):
        previous_close = rows[i - 1]["close"] if i else row["close"]
        true_ranges.append(max(
            row["high"] - row["low"],
            abs(row["high"] - previous_close),
            abs(row["low"] - previous_close),
        ))
    if len(true_ranges) < period:
        return [0.0] * len(rows)
    out = [sum(true_ranges[:period]) / period] * period
    value = out[-1]
    for tr in true_ranges[period:]:
        value = (value * (period - 1) + tr) / period
        out.append(value)
    return out[-len(rows):]


def _within_entry_distance(close, ema20, atr, max_atr=0.35):
    """Require the entry close to be within max_atr of EMA20, on either side."""
    if atr <= 0:
        return False
    return abs(close - ema20) <= max_atr * atr


def evaluate_strict(m5, m15, now=None):
    """Conservative filter. Returns WAIT unless every independent quality gate passes."""
    if len(m5) < 80 or len(m15) < 80:
        return {"action": "WAIT", "reason": "Strict mode: insufficient candle history"}
    m5 = sorted(m5, key=lambda row: row["datetime"])
    m15 = sorted(m15, key=lambda row: row["datetime"])
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if m5[-1]["datetime"] + timedelta(minutes=5) > current or m15[-1]["datetime"] + timedelta(minutes=15) > current:
        return {"action": "WAIT", "reason": "Strict mode: latest candle is not fully closed"}

    c15 = [r["close"] for r in m15]
    e20_15, e50_15 = _ema(c15, 20), _ema(c15, 50)
    atr15 = _atr(m15)
    if atr15[-1] <= 0:
        return {"action": "WAIT", "reason": "Strict mode: invalid 15m ATR"}
    gap15 = abs(e20_15[-1] - e50_15[-1]) / atr15[-1]
    slope15 = abs(e20_15[-1] - e20_15[-5]) / atr15[-1]
    if e20_15[-1] > e50_15[-1] and e20_15[-1] > e20_15[-5] and c15[-1] > e20_15[-1]:
        direction = "BUY"
    elif e20_15[-1] < e50_15[-1] and e20_15[-1] < e20_15[-5] and c15[-1] < e20_15[-1]:
        direction = "SELL"
    else:
        return {"action": "WAIT", "reason": "Strict mode: 15m trend direction/slope not aligned"}
    if gap15 < 0.12 or slope15 < 0.10:
        return {"action": "WAIT", "reason": "Strict mode: 15m trend too weak or flat"}

    c5 = [r["close"] for r in m5]
    e20_5, e50_5, rsi = _ema(c5, 20), _ema(c5, 50), _rsi(c5)
    atr5 = _atr(m5)
    last = m5[-1]
    if atr5[-1] <= 0:
        return {"action": "WAIT", "reason": "Strict mode: invalid 5m ATR"}
    gap5 = abs(e20_5[-1] - e50_5[-1]) / atr5[-1]
    if direction == "BUY":
        aligned = e20_5[-1] > e50_5[-1] and e20_5[-1] > e20_5[-5]
        pullback = any(row["low"] <= e20_5[i] + 0.15 * atr5[i] for i, row in enumerate(m5[-4:-1], start=len(m5)-4))
        rsi_ok = 56 <= rsi[-1] <= 64 and rsi[-1] > rsi[-2]
        close_position = (last["close"] - last["low"]) / max(last["high"] - last["low"], 1e-12)
        candle_ok = last["close"] > last["open"] and close_position >= 0.75
        not_extended = _within_entry_distance(last["close"], e20_5[-1], atr5[-1])
    else:
        aligned = e20_5[-1] < e50_5[-1] and e20_5[-1] < e20_5[-5]
        pullback = any(row["high"] >= e20_5[i] - 0.15 * atr5[i] for i, row in enumerate(m5[-4:-1], start=len(m5)-4))
        rsi_ok = 36 <= rsi[-1] <= 44 and rsi[-1] < rsi[-2]
        close_position = (last["close"] - last["low"]) / max(last["high"] - last["low"], 1e-12)
        candle_ok = last["close"] < last["open"] and close_position <= 0.25
        not_extended = _within_entry_distance(last["close"], e20_5[-1], atr5[-1])
    candle_range = last["high"] - last["low"]
    if not aligned:
        return {"action": "WAIT", "reason": "Strict mode: 5m EMA direction/slope not aligned"}
    if gap5 < 0.08 or gap5 > 1.20:
        return {"action": "WAIT", "reason": "Strict mode: 5m EMA spread outside quality range"}
    if not pullback:
        return {"action": "WAIT", "reason": "Strict mode: no recent 5m EMA20 pullback"}
    if not candle_ok:
        return {"action": "WAIT", "reason": "Strict mode: confirmation candle lacks strong directional close"}
    if not rsi_ok:
        return {"action": "WAIT", "reason": "Strict mode: RSI momentum outside preferred range"}
    if not not_extended:
        return {"action": "WAIT", "reason": "Strict mode: entry is too extended from EMA20"}
    if candle_range > 1.8 * atr5[-1]:
        return {"action": "WAIT", "reason": "Strict mode: oversized confirmation candle"}

    stamp = last["datetime"]
    return {
        "action": direction, "symbol": "EUR/USD",
        "candle_time": stamp.isoformat(),
        "signal_time": current.isoformat(),
        "entry_window_end": (stamp + timedelta(minutes=5)).isoformat(),
        "candle_color": "GREEN" if last["close"] > last["open"] else "RED",
        "expiry_minutes": 5, "rsi": round(rsi[-1], 2),
        "ema20_5m": e20_5[-1], "ema50_5m": e50_5[-1],
        "ema20_15m": e20_15[-1], "ema50_15m": e50_15[-1],
        "reason": "STRICT: strong 15m trend; 5m EMA20 pullback; directional candle close; RSI, ATR and extension filters passed"
    }
