"""Single 5m candlestick strategy with simultaneous pattern detection.

Every supported pattern is evaluated on each scan. A signal is issued only
after a separate completed confirmation candle and predicts the next 5m candle.
"""
from datetime import datetime, timezone, timedelta

BULLISH = "BUY"
BEARISH = "SELL"
NEUTRAL = "NEUTRAL"

PATTERN_CATALOG = (
    "Hammer", "Hanging Man", "Shooting Star", "Dragonfly Doji",
    "Gravestone Doji", "Bullish Engulfing", "Bearish Engulfing",
    "Morning Star", "Evening Star", "Three White Soldiers",
    "Three Black Crows", "Piercing Line", "Dark Cloud Cover",
    "Doji", "Spinning Top", "Inside Bar", "Tweezer Top", "Tweezer Bottom",
)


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


def _detect_patterns(rows):
    """Return every pattern detected on the latest completed setup candle.

    rows[-1] is reserved for the independent confirmation candle. The list
    can contain overlapping labels when one candle genuinely meets multiple
    geometric definitions (for example, a dragonfly doji can also be hammer-
    shaped). Doji and spinning top remain neutral, never directional alone.
    """
    if len(rows) < 8:
        return []
    signal = rows[-2]
    previous = rows[-3]
    span = _range(signal)
    if span <= 0:
        return []

    hits = []
    uptrend = _trend(rows[:-1], "UP", 5)
    downtrend = _trend(rows[:-1], "DOWN", 5)

    # Three-candle Morning/Evening Star patterns.
    first, middle, third = rows[-4], rows[-3], rows[-2]
    first_span, third_span = _range(first), _range(third)
    if (downtrend and _bear(first) and first_span and _small_body(middle, 0.35)
            and _bull(third) and third_span and _body(third) >= first_span * 0.45
            and third["close"] >= (first["open"] + first["close"]) / 2):
        hits.append(("Morning Star", BULLISH))
    if (uptrend and _bull(first) and first_span and _small_body(middle, 0.35)
            and _bear(third) and third_span and _body(third) >= first_span * 0.45
            and third["close"] <= (first["open"] + first["close"]) / 2):
        hits.append(("Evening Star", BEARISH))

    # Three White Soldiers / Three Black Crows.
    x, y, z = rows[-4], rows[-3], rows[-2]
    if (_bull(x) and _bull(y) and _bull(z) and _body(x) > 0 and _body(y) > 0
            and _body(z) > 0 and x["close"] < y["close"] < z["close"]
            and x["open"] < y["open"] < x["close"]
            and y["open"] < z["open"] < y["close"]
            and _upper(x) < _body(x) * 0.45 and _upper(y) < _body(y) * 0.45
            and _upper(z) < _body(z) * 0.45):
        hits.append(("Three White Soldiers", BULLISH))
    if (_bear(x) and _bear(y) and _bear(z) and _body(x) > 0 and _body(y) > 0
            and _body(z) > 0 and x["close"] > y["close"] > z["close"]
            and x["close"] < y["open"] < x["open"]
            and y["close"] < z["open"] < y["open"]
            and _lower(x) < _body(x) * 0.45 and _lower(y) < _body(y) * 0.45
            and _lower(z) < _body(z) * 0.45):
        hits.append(("Three Black Crows", BEARISH))

    # Two-candle Engulfing, Piercing Line and Dark Cloud Cover.
    p, q = previous, signal
    if _bear(p) and _bull(q) and q["open"] <= p["close"] and q["close"] >= p["open"]:
        hits.append(("Bullish Engulfing", BULLISH))
    if _bull(p) and _bear(q) and q["open"] >= p["close"] and q["close"] <= p["open"]:
        hits.append(("Bearish Engulfing", BEARISH))
    midpoint = (p["open"] + p["close"]) / 2
    if _bear(p) and _bull(q) and q["open"] < p["close"] and midpoint < q["close"] < p["open"]:
        hits.append(("Piercing Line", BULLISH))
    if _bull(p) and _bear(q) and q["open"] > p["close"] and p["open"] > q["close"] > midpoint:
        hits.append(("Dark Cloud Cover", BEARISH))

    # Tweezer reversals.
    tolerance = max(_range(p), _range(q)) * 0.12
    if downtrend and abs(p["low"] - q["low"]) <= tolerance and _bear(p) and _bull(q):
        hits.append(("Tweezer Bottom", BULLISH))
    if uptrend and abs(p["high"] - q["high"]) <= tolerance and _bull(p) and _bear(q):
        hits.append(("Tweezer Top", BEARISH))

    # Inside Bar: the confirmation candle must break the mother candle.
    mother, inside = rows[-3], rows[-2]
    if inside["high"] < mother["high"] and inside["low"] > mother["low"]:
        hits.append(("Inside Bar", NEUTRAL))

    # Wick-dominant doji variants. These can also meet hammer/star geometry.
    if (_doji(signal) and _lower(signal) >= span * 0.60
            and _upper(signal) <= span * 0.10 and downtrend):
        hits.append(("Dragonfly Doji", BULLISH))
    if (_doji(signal) and _upper(signal) >= span * 0.60
            and _lower(signal) <= span * 0.10 and uptrend):
        hits.append(("Gravestone Doji", BEARISH))

    # Hammer / Hanging Man and Shooting Star.
    body = _body(signal)
    if (_small_body(signal, 0.32)
            and _lower(signal) >= max(body * 2.0, span * 0.55)
            and _upper(signal) <= span * 0.12):
        if downtrend:
            hits.append(("Hammer", BULLISH))
        if uptrend:
            hits.append(("Hanging Man", BEARISH))
    if (_small_body(signal, 0.32)
            and _upper(signal) >= max(body * 2.0, span * 0.55)
            and _lower(signal) <= span * 0.12 and uptrend):
        hits.append(("Shooting Star", BEARISH))

    # Neutral indecision patterns are still detected and can be reported.
    if _doji(signal):
        hits.append(("Doji", NEUTRAL))
    if (_small_body(signal, 0.30) and _upper(signal) >= body
            and _lower(signal) >= body):
        hits.append(("Spinning Top", NEUTRAL))

    # Keep a stable catalogue order and guard against duplicate labels.
    found = {name: direction for name, direction in hits}
    return [(name, found[name]) for name in PATTERN_CATALOG if name in found]


def _pattern(rows):
    """Backward-compatible helper: return first directional hit, if any."""
    for name, direction in _detect_patterns(rows):
        if direction != NEUTRAL:
            return name, direction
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


def _quality_score(pattern_name, direction, confirm, setup, context, now,
                   confirmation_open, same_direction_patterns):
    """Transparent rule-based score, not a calibrated win probability."""
    multi_candle = {
        "Morning Star", "Evening Star", "Three White Soldiers",
        "Three Black Crows", "Bullish Engulfing", "Bearish Engulfing",
        "Piercing Line", "Dark Cloud Cover", "Tweezer Top", "Tweezer Bottom",
    }
    pattern_points = 20 if pattern_name in multi_candle else 17

    confirm_span = _range(confirm)
    body_ratio = _body(confirm) / confirm_span if confirm_span else 0.0
    confirmation_points = (
        25 if body_ratio >= 0.70 else
        22 if body_ratio >= 0.55 else
        19 if body_ratio >= 0.40 else 16
    )

    if ((direction == BULLISH and context == "BULLISH")
            or (direction == BEARISH and context == "BEARISH")):
        context_points = 15
    elif context == "FLAT":
        context_points = 8
    else:
        context_points = 0

    setup_span = _range(setup)
    wick_ratio = max(_upper(setup), _lower(setup)) / setup_span if setup_span else 0.0
    anatomy_points = 15 if wick_ratio >= 0.55 else 12 if wick_ratio >= 0.35 else 10

    size_points = (
        10 if setup_span > 0 and confirm_span <= setup_span * 1.5 else
        7 if setup_span > 0 and confirm_span <= setup_span * 2.0 else 4
    )
    confluence_points = 5 if same_direction_patterns >= 2 else 0

    age_seconds = max(0.0, (now - (confirmation_open + timedelta(minutes=5))).total_seconds())
    freshness_points = 10 if age_seconds <= 30 else 8 if age_seconds <= 60 else 5 if age_seconds <= 120 else 0

    total = min(100, pattern_points + confirmation_points + context_points
                + anatomy_points + size_points + confluence_points + freshness_points)
    grade = "A+" if total >= 85 else "A" if total >= 75 else "B" if total >= 65 else "C"
    return total, grade, {
        "pattern_strength": pattern_points,
        "confirmation_strength": confirmation_points,
        "15m_context": context_points,
        "setup_candle_anatomy": anatomy_points,
        "not_overextended": size_points,
        "pattern_confluence": confluence_points,
        "signal_freshness": freshness_points,
    }


def _candle_details(row):
    span = _range(row)
    return {
        "open": row["open"],
        "high": row["high"],
        "low": row["low"],
        "close": row["close"],
        "body": _body(row),
        "upper_wick": _upper(row),
        "lower_wick": _lower(row),
        "range": span,
    }



def evaluate_early_setup(m5, m15, now=None):
    """Detect a directional setup on the latest completed 5m candle.

    The next 5m candle is left for the user to inspect manually; this function
    does not wait for or score a confirmation candle.
    """
    if len(m5) < 20 or len(m15) < 4:
        return {"action": "WAIT", "reason": "Early setup: insufficient completed candle history"}
    m5 = sorted(m5, key=lambda row: row["datetime"])
    m15 = sorted(m15, key=lambda row: row["datetime"])
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if (m5[-1]["datetime"] + timedelta(minutes=5) > current
            or m15[-1]["datetime"] + timedelta(minutes=15) > current):
        return {"action": "WAIT", "reason": "Early setup: latest candle is not fully closed"}

    # _detect_patterns reserves rows[-1] as a future confirmation candle.
    # Duplicate the last completed row as a harmless placeholder so rows[-2]
    # is the newly completed setup candle, with all real history retained.
    detections = _detect_patterns(m5 + [m5[-1]])
    directional = [(name, direction) for name, direction in detections
                   if direction != NEUTRAL]
    if not directional:
        return {"action": "WAIT", "reason": "No directional setup pattern on latest completed candle"}
    directions = {direction for _, direction in directional}
    setup = m5[-1]
    context = _context(m15)
    if len(directions) > 1:
        # Resolve conflicting 5m patterns only in the direction of the
        # completed 15m context. Never emit an unfiltered MIXED alert.
        if context == "BULLISH":
            directional = [(name, direction) for name, direction in directional
                           if direction == BULLISH]
        elif context == "BEARISH":
            directional = [(name, direction) for name, direction in directional
                           if direction == BEARISH]
        else:
            directional = []
        if not directional:
            return {
                "action": "WAIT",
                "symbol": "EUR/USD",
                "pattern": " + ".join(name for name, _ in detections),
                "detected_patterns": [pattern for pattern, _ in detections],
                "pattern_candle_time": setup["datetime"].isoformat(),
                "setup_candle_details": _candle_details(setup),
                "context_15m": context,
                "signal_time": current.isoformat(),
                "reason": f"Conflicting patterns rejected: no direction aligns with 15m context={context}",
            }
    direction = directional[0][1]
    name = " + ".join(pattern for pattern, _ in directional)
    aligned_context = (
        (direction == BULLISH and context == "BULLISH")
        or (direction == BEARISH and context == "BEARISH")
    )
    if not aligned_context:
        return {
            "action": "WAIT",
            "symbol": "EUR/USD",
            "pattern": name,
            "detected_patterns": [pattern for pattern, _ in detections],
            "pattern_candle_time": setup["datetime"].isoformat(),
            "setup_candle_details": _candle_details(setup),
            "context_15m": context,
            "signal_time": current.isoformat(),
            "reason": (
                f"Early {name} setup rejected: 15m context={context} "
                f"does not align with {direction}"
            ),
        }
    return {
        "action": direction,
        "symbol": "EUR/USD",
        "pattern": name,
        "detected_patterns": [pattern for pattern, _ in detections],
        "pattern_candle_time": setup["datetime"].isoformat(),
        "setup_candle_details": _candle_details(setup),
        "context_15m": context,
        "signal_time": current.isoformat(),
        "reason": f"Early {name} setup detected; inspect the next completed 5m candle manually",
    }



def evaluate_recovery_confirmation(direction, setup_candle, confirmation, m15, now=None):
    """Conservative opposite-colour recovery filter; never a certainty claim."""
    if direction not in {"BUY", "SELL"} or not isinstance(setup_candle, dict):
        return {"action": "WAIT", "reason": "Invalid recovery setup"}
    if len(m15) < 4:
        return {"action": "WAIT", "reason": "Insufficient 15m context"}
    m15 = sorted(m15, key=lambda row: row["datetime"])
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if (confirmation["datetime"] + timedelta(minutes=5) > current
            or m15[-1]["datetime"] + timedelta(minutes=15) > current):
        return {"action": "WAIT", "reason": "Recovery confirmation candle is not fully closed"}
    context = _context(m15)
    aligned = (direction == "BUY" and context == "BULLISH") or (direction == "SELL" and context == "BEARISH")
    if not aligned:
        return {"action": "WAIT", "reason": "15m context does not align with recovery direction"}
    span = _range(confirmation)
    if span <= 0:
        return {"action": "WAIT", "reason": "Invalid confirmation candle range"}
    body = _body(confirmation)
    if body / span > 0.60:
        return {"action": "WAIT", "reason": "Opposite-colour candle has a strong body; recovery rejected"}
    if direction == "BUY":
        valid = (_bear(confirmation) and _lower(confirmation) >= span * 0.40
                 and confirmation["close"] >= confirmation["low"] + span * 0.60
                 and confirmation["close"] > setup_candle["low"])
        wick = "lower"
    else:
        valid = (_bull(confirmation) and _upper(confirmation) >= span * 0.40
                 and confirmation["close"] <= confirmation["high"] - span * 0.60
                 and confirmation["close"] < setup_candle["high"])
        wick = "upper"
    if not valid:
        return {"action": "WAIT", "reason": "Opposite-colour candle lacks the required rejection wick and close location"}
    return {
        "action": direction, "recovery_confirmation": True,
        "context_15m": context, "confirmation_candle_time": confirmation["datetime"].isoformat(),
        "confirmation_candle_details": _candle_details(confirmation),
        "reason": f"Possible recovery confirmation: opposite-colour candle shows a long {wick} rejection wick and 15m context aligns; not a guarantee",
    }

def evaluate_strict(m5, m15, now=None):
    """Evaluate all patterns on a completed setup candle plus confirmation."""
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

    detections = _detect_patterns(m5)
    if not detections:
        return {"action": "WAIT", "reason": "No supported candlestick pattern on the latest completed setup candle"}

    pattern_candle = m5[-2]
    confirmation = m5[-1]
    mother = m5[-3]
    detected_names = [name for name, _ in detections]

    directional = []
    for name, direction in detections:
        if direction == NEUTRAL:
            if name == "Inside Bar":
                if confirmation["close"] > mother["high"]:
                    directional.append((name, BULLISH, mother))
                elif confirmation["close"] < mother["low"]:
                    directional.append((name, BEARISH, mother))
            continue
        directional.append((name, direction, pattern_candle))

    if not directional:
        return {"action": "WAIT", "reason": "Only neutral Doji/Spinning Top patterns detected; no directional signal"}

    directions = {direction for _, direction, _ in directional}
    if len(directions) > 1:
        return {"action": "WAIT", "reason": "Conflicting bullish and bearish patterns detected; no signal"}

    direction = next(iter(directions))
    # Prefer the first directional pattern in the stable catalogue order.
    pattern_name, _, setup = directional[0]

    if direction == BULLISH:
        confirmed = _bull(confirmation) and confirmation["close"] > setup["high"]
        close_strength = (_range(confirmation) > 0 and
                          (confirmation["high"] - confirmation["close"]) <= _range(confirmation) * 0.25)
        action = "BUY"
    else:
        confirmed = _bear(confirmation) and confirmation["close"] < setup["low"]
        close_strength = (_range(confirmation) > 0 and
                          (confirmation["close"] - confirmation["low"]) <= _range(confirmation) * 0.25)
        action = "SELL"

    if not confirmed:
        return {"action": "WAIT", "reason": f"{pattern_name}: confirmation candle did not close beyond the setup extreme"}
    if not close_strength:
        return {"action": "WAIT", "reason": f"{pattern_name}: confirmation candle did not close near its directional extreme"}

    confirmation_range = _range(confirmation)
    setup_range = _range(setup)
    if setup_range <= 0 or confirmation_range > setup_range * 2.5:
        return {"action": "WAIT", "reason": f"{pattern_name}: confirmation candle is oversized; avoid chasing"}

    context = _context(m15)
    same_direction_count = sum(1 for _, found_direction, _ in directional if found_direction == direction)
    score, grade, components = _quality_score(
        pattern_name, direction, confirmation, setup, context, current,
        confirmation["datetime"], same_direction_count,
    )
    if score < 65:
        return {
            "action": "WAIT",
            "reason": f"{pattern_name}: signal quality {score}/100 ({grade}) is below the B-grade threshold",
            "quality_score": score, "quality_grade": grade,
            "quality_components": components, "detected_patterns": detected_names,
        }

    stamp = confirmation["datetime"]
    return {
        "action": action,
        "quality_score": score,
        "quality_grade": grade,
        "quality_components": components,
        "symbol": "EUR/USD",
        "pattern": pattern_name,
        "detected_patterns": detected_names,
        "pattern_candle_time": pattern_candle["datetime"].isoformat(),
        "candle_time": stamp.isoformat(),
        "signal_time": current.isoformat(),
        "entry_window_end": (stamp + timedelta(minutes=10)).isoformat(),
        "candle_color": "GREEN" if confirmation["close"] > confirmation["open"] else "RED",
        "pattern_candle_details": _candle_details(pattern_candle),
        "confirmation_candle_details": _candle_details(confirmation),
        "expiry_minutes": 5,
        "context_15m": context,
        "reason": f"{pattern_name} with separate completed 5m confirmation; 15m context={context}",
    }
