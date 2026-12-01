"""Single 5m candlestick-pattern + next-candle confirmation strategy.

A signal is issued only after the confirmation candle closes. The CALL/PUT
prediction is for the immediately following 5-minute candle. No EMA/RSI
trend-following strategy is used.
"""
from datetime import datetime, timezone, timedelta

BULLISH = "BUY"
BEARISH = "SELL"


def _body(row):
    return abs(row["close"] - row["open"])


def _range(row):
    return max(0.0, row["high"] - row["low"])


def _upper(row):
    return row["high"] - max(row["open"], row["close"])


def _lower(row):
    return min(row["open"], row["close"]) - row["low"]


def _bull(row):
    return row["close"] > row["open"]


def _bear(row):
    return row["close"] < row["open"]


def _small_body(row, fraction=0.30):
    span = _range(row)
    return span > 0 and _body(row) <= span * fraction


def _doji(row, fraction=0.10):
    span = _range(row)
    return span > 0 and _body(row) <= span * fraction


def _trend(rows, direction, lookback=5):
    sample = rows[-(lookback + 1):-1]
    if len(sample) < lookback:
        return False
    change = sample[-1]["close"] - sample[0]["close"]
    return change > 0 if direction == "UP" else change < 0


def _pattern(rows):
    """Return one strongest eligible pattern ending on rows[-2], or None."""
    # rows[-1] is reserved for the independent confirmation candle.
    if len(rows) < 8:
        return None
    a, b, c, d = rows[-5], rows[-4], rows[-3], rows[-2]
    prev, signal = rows[-3], rows[-2]
    span = _range(signal)
    if span <= 0:
        return None
    body = _body(signal)
    uptrend = _trend(rows[:-1], "UP", 5)
    downtrend = _trend(rows[:-1], "DOWN", 5)

    # Three-candle reversal patterns; the pattern ends at c.
    first, middle, third = rows[-4], rows[-3], rows[-2]
    first_span, third_span = _range(first), _range(third)
    if (downtrend and _bear(first) and first_span and _small_body(middle, 0.35)
            and _bull(third) and third_span and _body(third) >= first_span * 0.45
            and third["close"] >= (first["open"] + first["close"]) / 2):
        return ("Morning Star", BULLISH)
    if (uptrend and _bull(first) and first_span and _small_body(middle, 0.35)
            and _bear(third) and third_span and _body(third) >= first_span * 0.45
            and third["close"] <= (first["open"] + first["close"]) / 2):
        return ("Evening Star", BEARISH)

    # Three advancing/declining candles.
    x, y, z = rows[-4], rows[-3], rows[-2]
    if (_bull(x) and _bull(y) and _bull(z) and _body(x) > 0 and _body(y) > 0
            and _body(z) > 0 and x["close"] < y["close"] < z["close"]
            and x["open"] < y["open"] < x["close"]
            and y["open"] < z["open"] < y["close"]
            and _upper(x) < _body(x) * 0.45 and _upper(y) < _body(y) * 0.45
            and _upper(z) < _body(z) * 0.45):
        return ("Three White Soldiers", BULLISH)
    if (_bear(x) and _bear(y) and _bear(z) and _body(x) > 0 and _body(y) > 0
            and _body(z) > 0 and x["close"] > y["close"] > z["close"]
            and x["close"] < y["open"] < x["open"]
            and y["close"] < z["open"] < y["open"]
            and _lower(x) < _body(x) * 0.45 and _lower(y) < _body(y) * 0.45
            and _lower(z) < _body(z) * 0.45):
        return ("Three Black Crows", BEARISH)

    # Two-candle reversal patterns.
    p, q = rows[-3], rows[-2]
    if _bear(p) and _bull(q) and q["open"] <= p["close"] and q["close"] >= p["open"]:
        return ("Bullish Engulfing", BULLISH)
    if _bull(p) and _bear(q) and q["open"] >= p["close"] and q["close"] <= p["open"]:
        return ("Bearish Engulfing", BEARISH)
    midpoint = (p["open"] + p["close"]) / 2
    if _bear(p) and _bull(q) and q["open"] < p["close"] and q["close"] > midpoint and q["close"] < p["open"]:
        return ("Piercing Line", BULLISH)
    if _bull(p) and _bear(q) and q["open"] > p["close"] and q["close"] < midpoint and q["close"] > p["open"]:
        return ("Dark Cloud Cover", BEARISH)

    # Tweezer reversals: highs/lows within a small fraction of the pattern range.
    tolerance = max(_range(p), _range(q)) * 0.12
    if downtrend and abs(p["low"] - q["low"]) <= tolerance and _bear(p) and _bull(q):
        return ("Tweezer Bottom", BULLISH)
    if uptrend and abs(p["high"] - q["high"]) <= tolerance and _bull(p) and _bear(q):
        return ("Tweezer Top", BEARISH)

    # Inside-bar breakout is confirmed against the mother candle.
    mother, inside = rows[-3], rows[-2]
    if inside["high"] < mother["high"] and inside["low"] > mother["low"]:
        # Direction is resolved by the confirmation candle below.
        return ("Inside Bar", "NEUTRAL")

    # Doji variants must be checked before their hammer/shooting-star lookalikes.
    if _doji(signal) and _lower(signal) >= span * 0.60 and _upper(signal) <= span * 0.10 and downtrend:
        return ("Dragonfly Doji", BULLISH)
    if _doji(signal) and _upper(signal) >= span * 0.60 and _lower(signal) <= span * 0.10 and uptrend:
        return ("Gravestone Doji", BEARISH)

    # Single-candle reversal patterns, with trend context to distinguish lookalikes.
    if _small_body(signal, 0.32) and _lower(signal) >= max(body * 2.0, span * 0.55) and _upper(signal) <= span * 0.12:
        if downtrend:
            return ("Hammer", BULLISH)
        if uptrend:
            return ("Hanging Man", BEARISH)
    if _small_body(signal, 0.32) and _upper(signal) >= max(body * 2.0, span * 0.55) and _lower(signal) <= span * 0.12:
        if uptrend:
            return ("Shooting Star", BEARISH)

    # Doji and spinning tops are logged as indecision, never directional signals.
    if _doji(signal):
        return ("Doji", "NEUTRAL")
    if _small_body(signal, 0.30) and _upper(signal) >= body and _lower(signal) >= body:
        return ("Spinning Top", "NEUTRAL")
    return None


def _context(m15):
    if len(m15) < 4:
        return "UNKNOWN"
    change = m15[-1]["close"] - m15[-4]["close"]
    if change > 0:
        return "BULLISH"
    if change < 0:
        return "BEARISH"
    return "FLAT"



def _quality_score(pattern_name, direction, confirm, setup, context):
    """Transparent heuristic quality score; it is not a win probability."""
    if pattern_name in {"Three White Soldiers", "Three Black Crows"}:
        pattern_points = 20
    elif pattern_name in {"Morning Star", "Evening Star", "Bullish Engulfing",
                          "Bearish Engulfing", "Piercing Line", "Dark Cloud Cover",
                          "Tweezer Top", "Tweezer Bottom"}:
        pattern_points = 19
    elif pattern_name in {"Hammer", "Hanging Man", "Shooting Star",
                          "Dragonfly Doji", "Gravestone Doji"}:
        pattern_points = 18
    else:
        pattern_points = 16
    span = _range(confirm)
    body_ratio = (_body(confirm) / span) if span > 0 else 0.0
    structure_points = 15 if body_ratio >= 0.70 else 12 if body_ratio >= 0.55 else 9 if body_ratio >= 0.40 else 6
    if (direction == BULLISH and context == "BULLISH") or (direction == BEARISH and context == "BEARISH"):
        context_points = 20
    elif context == "FLAT":
        context_points = 10
    else:
        context_points = 0
    setup_span = _range(setup)
    size_points = 10 if setup_span > 0 and span <= setup_span * 1.5 else 6
    confirmation_points = 25
    freshness_points = 10
    total = min(100, pattern_points + structure_points + context_points + size_points + confirmation_points + freshness_points)
    grade = "A+" if total >= 85 else "A" if total >= 75 else "B" if total >= 65 else "C"
    return total, grade, {
        "pattern": pattern_points, "confirmation": confirmation_points,
        "15m_context": context_points, "candle_structure": structure_points,
        "candle_size": size_points, "freshness": freshness_points,
    }


def evaluate_strict(m5, m15, now=None):
    """Evaluate a completed 5m pattern and a separate completed confirmation candle."""
    if len(m5) < 20 or len(m15) < 4:
        return {"action": "WAIT", "reason": "Candlestick mode: insufficient completed candle history"}
    m5 = sorted(m5, key=lambda row: row["datetime"])
    m15 = sorted(m15, key=lambda row: row["datetime"])
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if (m5[-1]["datetime"] + timedelta(minutes=5) > current
            or m15[-1]["datetime"] + timedelta(minutes=15) > current):
        return {"action": "WAIT", "reason": "Candlestick mode: latest candle is not fully closed"}

    found = _pattern(m5)
    if not found:
        return {"action": "WAIT", "reason": "No supported candlestick pattern on the latest completed setup candle"}
    pattern_name, direction = found
    pattern_candle = m5[-2]
    confirm = m5[-1]
    mother = m5[-3] if pattern_name == "Inside Bar" else pattern_candle
    if direction == "NEUTRAL":
        if pattern_name == "Inside Bar":
            if confirm["close"] > mother["high"]:
                direction = BULLISH
            elif confirm["close"] < mother["low"]:
                direction = BEARISH
            else:
                return {"action": "WAIT", "reason": "Inside Bar: confirmation did not break the mother candle"}
        else:
            return {"action": "WAIT", "reason": f"{pattern_name}: indecision only; no directional signal"}

    # Confirmation must close beyond the setup candle's extreme, with a directional body.
    if direction == BULLISH:
        confirmed = _bull(confirm) and confirm["close"] > mother["high"]
        close_strength = _range(confirm) > 0 and (confirm["high"] - confirm["close"]) <= _range(confirm) * 0.25
        action = "BUY"
    else:
        confirmed = _bear(confirm) and confirm["close"] < mother["low"]
        close_strength = _range(confirm) > 0 and (confirm["close"] - confirm["low"]) <= _range(confirm) * 0.25
        action = "SELL"
    if not confirmed:
        return {"action": "WAIT", "reason": f"{pattern_name}: waiting for a completed {action} confirmation beyond pattern high/low"}
    if not close_strength:
        return {"action": "WAIT", "reason": f"{pattern_name}: confirmation candle did not close near its directional extreme"}

    confirm_range = _range(confirm)
    setup_range = _range(mother)
    if setup_range <= 0 or confirm_range > setup_range * 2.5:
        return {"action": "WAIT", "reason": f"{pattern_name}: confirmation candle is oversized; avoid chasing"}
    context = _context(m15)
    quality_score, quality_grade, quality_components = _quality_score(
        pattern_name, direction, confirm, mother, context
    )
    if quality_score < 75:
        return {
            "action": "WAIT",
            "reason": f"{pattern_name}: signal quality {quality_score}/100 ({quality_grade}) is below the A-grade threshold",
            "quality_score": quality_score,
            "quality_grade": quality_grade,
            "quality_components": quality_components,
        }
    stamp = confirm["datetime"]
    return {
        "action": action,
        "quality_score": quality_score,
        "quality_grade": quality_grade,
        "quality_components": quality_components,
        "symbol": "EUR/USD",
        "pattern": pattern_name,
        "pattern_candle_time": pattern_candle["datetime"].isoformat(),
        "candle_time": stamp.isoformat(),
        "signal_time": current.isoformat(),
        "entry_window_end": (stamp + timedelta(minutes=10)).isoformat(),
        "candle_color": "GREEN" if confirm["close"] > confirm["open"] else "RED",
        "expiry_minutes": 5,
        "context_15m": context,
        "reason": f"{pattern_name} on completed 5m candle; separate 5m confirmation closed beyond setup extreme; 15m context={context}",
    }
