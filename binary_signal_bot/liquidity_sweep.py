"""Primary EUR/USD liquidity-sweep binary strategy.

Pure, deterministic strategy/risk logic. This module never places broker orders.
All market inputs must be completed candles and a live bid/ask snapshot supplied
by a separately configured data adapter. Missing quotes fail closed.
"""
from __future__ import annotations

import csv
import json
import math
import os
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from statistics import fmean
from zoneinfo import ZoneInfo
from .strategy_config import CONFIG

UTC = timezone.utc
IST = ZoneInfo("Asia/Kolkata")
LONDON = ZoneInfo("Europe/London")
NEW_YORK = ZoneInfo("America/New_York")
PIP = float(CONFIG["pip"])
STRATEGY_NAME = "EURUSD_LIQUIDITY_SWEEP_V1"
TARGET_SECONDS = int(CONFIG["expiry"]["target_seconds"])
ENTRY_GREEN_SECONDS = int(CONFIG["entry_validity"]["green_seconds"])
ENTRY_HARD_SECONDS = int(CONFIG["entry_validity"]["hard_cut_seconds"])
MAX_SPREAD_PIPS = float(CONFIG["prices"]["max_spread_pips"])
MAX_SLIPPAGE_PIPS = float(CONFIG["prices"]["max_slippage_pips"])
MAX_LEVEL_DISTANCE_PIPS = float(CONFIG["levels"]["maximum_distance_pips"])
MIN_SWEEP_PIPS = float(CONFIG["sweep"]["minimum_wick_pips"])
MIN_SWEEP_BODY_PIPS = float(CONFIG["sweep"]["minimum_body_pips"])
MIN_CLOSE_REENTRY_FRACTION = float(CONFIG["sweep"]["minimum_close_reentry_fraction"])
MIN_ENGULF_BODY_PIPS = float(CONFIG["engulf"]["minimum_confirmation_body_pips"])
MIN_ENGULF_BODY_RATIO = float(CONFIG["engulf"]["minimum_body_range_fraction"])
ATR_PERIOD = int(CONFIG["atr"]["period"])
ATR_SMA_PERIOD = int(CONFIG["atr"]["sma_period"])
EMA_FAST = int(CONFIG["h1_bias"]["ema_fast"])
EMA_SLOW = int(CONFIG["h1_bias"]["ema_slow"])
MIN_EMA_SEPARATION_PIPS = float(CONFIG["h1_bias"]["minimum_separation_pips"])
COMPRESSION_ADR_FRACTION = float(CONFIG["compression"]["adr_fraction"])
MIN_COMPRESSION_BARS = int(CONFIG["compression"]["minimum_closed_m5_bars"])


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _body(c):
    return abs(float(c["close"]) - float(c["open"]))


def _range(c):
    return max(0.0, float(c["high"]) - float(c["low"]))


def _bull(c):
    return float(c["close"]) > float(c["open"])


def _bear(c):
    return float(c["close"]) < float(c["open"])


def _validate_candle(c):
    vals = [float(c[k]) for k in ("open", "high", "low", "close")]
    return (all(math.isfinite(v) and v > 0 for v in vals)
            and vals[2] <= min(vals[0], vals[3])
            and vals[1] >= max(vals[0], vals[3]))


def _closed(rows, interval_minutes, now):
    now = _aware(now)
    out = []
    for row in sorted(rows, key=lambda x: _aware(x["datetime"])):
        if not _validate_candle(row):
            continue
        stamp = _aware(row["datetime"])
        if stamp + timedelta(minutes=interval_minutes) <= now:
            out.append(row)
    return out


def adr20(d1, now=None):
    """Mean high-low range in pips across 20 completed days, excluding today."""
    rows = _closed(d1, 1440, now or datetime.now(UTC))
    if len(rows) < 20:
        return None
    sample = rows[-20:]
    return fmean((float(x["high"]) - float(x["low"])) / PIP for x in sample)


def _today_rows(m5, now):
    local_day = _aware(now).astimezone(IST).date()
    return [r for r in m5 if _aware(r["datetime"]).astimezone(IST).date() == local_day]


def _range_of(rows):
    if not rows:
        return None
    return {"high": max(float(x["high"]) for x in rows),
            "low": min(float(x["low"]) for x in rows)}


def compression_range(m5, now, summer=None):
    """Return the completed winter IST 11:30-12:30 range; never use a partial window."""
    now = _aware(now)
    local = now.astimezone(IST)
    if summer is None:
        summer = bool(now.astimezone(LONDON).dst())
    if summer:
        return None
    start = local.replace(hour=11, minute=30, second=0, microsecond=0)
    end = local.replace(hour=12, minute=30, second=0, microsecond=0)
    if local < end:
        return None
    rows = [r for r in _closed(m5, 5, now)
            if start <= _aware(r["datetime"]).astimezone(IST) < end]
    return _range_of(rows) if len(rows) >= MIN_COMPRESSION_BARS else None


def asian_range(m5, now=None):
    """00:00-07:00 Europe/London from a separately supplied 24-hour feed."""
    now = _aware(now or datetime.now(UTC))
    rows = []
    for r in _closed(m5, 5, now):
        local = _aware(r["datetime"]).astimezone(LONDON)
        if local.hour < 7: 
            rows.append(r)
    if not rows:
        return None
    # Only the most recent London calendar date is relevant.
    day = _aware(rows[-1]["datetime"]).astimezone(LONDON).date()
    return _range_of([r for r in rows
                      if _aware(r["datetime"]).astimezone(LONDON).date() == day])


def session_block(now):
    """Return London/NY block using each jurisdiction's own DST calendar."""
    now = _aware(now)
    uk = now.astimezone(LONDON)
    ny = now.astimezone(NEW_YORK)
    uk_cfg = CONFIG["sessions"]["london"]
    uk_start = time.fromisoformat(uk_cfg["start"])
    uk_end = time.fromisoformat(uk_cfg["end"])
    if uk.weekday() < 5 and uk_start <= uk.time().replace(tzinfo=None) < uk_end:
        return {"name": "LONDON", "start": uk.replace(hour=uk_start.hour, minute=uk_start.minute,
                second=0, microsecond=0), "end": uk.replace(hour=uk_end.hour, minute=uk_end.minute,
                second=0, microsecond=0)}
    ny_cfg = CONFIG["sessions"]["new_york"]
    ny_start = time.fromisoformat(ny_cfg["start"])
    ny_end = time.fromisoformat(ny_cfg["end"])
    if ny.weekday() < 5 and ny_start <= ny.time().replace(tzinfo=None) < ny_end:
        # Blackout is first 15m after NY start? The specified blackout is middle 30m.
        blackout_start = (datetime.combine(ny.date(), ny_start)
                          + timedelta(minutes=int(ny_cfg["blackout_start_minutes"]))).time()
        blackout_end = (datetime.combine(ny.date(), ny_start)
                        + timedelta(minutes=int(ny_cfg["blackout_end_minutes"]))).time()
        if blackout_start <= ny.time().replace(tzinfo=None) < blackout_end:
            return {"name": "NY_BLACKOUT", "start": None, "end": None}
        return {"name": "NEW_YORK", "start": ny.replace(hour=ny_start.hour, minute=ny_start.minute,
                second=0, microsecond=0), "end": ny.replace(hour=ny_end.hour, minute=ny_end.minute,
                second=0, microsecond=0)}
    return None



def atr14_filter(m5):
    """Require latest ATR(14) >= its 20-value SMA; closed M5 candles only."""
    if len(m5) < ATR_PERIOD + ATR_SMA_PERIOD:
        return False, None, None
    true_ranges = []
    previous_close = float(m5[0]["close"])
    for row in m5[1:]:
        high, low = float(row["high"]), float(row["low"])
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
        previous_close = float(row["close"])
    atrs = []
    for i in range(ATR_PERIOD - 1, len(true_ranges)):
        atrs.append(fmean(true_ranges[i - ATR_PERIOD + 1:i + 1]))
    if len(atrs) < ATR_SMA_PERIOD:
        return False, None, None
    baseline = fmean(atrs[-ATR_SMA_PERIOD:])
    latest = atrs[-1]
    return latest >= baseline, latest, baseline


def compression_gate(m5, d1, now):
    """Winter: 60m compression <=0.35 ADR20; summer: prior-day range <=0.35 ADR20."""
    now = _aware(now)
    summer = bool(now.astimezone(LONDON).dst())
    adr = adr20(d1, now)
    if adr is None or adr <= 0:
        return False, None, None
    if summer:
        completed = _closed(d1, 1440, now)
        if not completed:
            return False, None, adr
        rng = (float(completed[-1]["high"]) - float(completed[-1]["low"])) / PIP
    else:
        comp = compression_range(m5, now, summer=False)
        if comp is None:
            return False, None, adr
        rng = (comp["high"] - comp["low"]) / PIP
    return rng <= COMPRESSION_ADR_FRACTION * adr, rng, adr

def h1_bias(h1, now=None):
    """H1 EMA50/EMA200 separation >=3 pips; price must be on correct side."""
    rows = _closed(h1, 60, now or datetime.now(UTC))
    closes = [float(x["close"]) for x in rows]
    if len(closes) < EMA_SLOW:
        return "UNKNOWN"
    def ema(values, period):
        alpha = 2.0 / (period + 1)
        value = values[0]
        for item in values[1:]:
            value = alpha * item + (1 - alpha) * value
        return value
    e50, e200 = ema(closes, EMA_FAST), ema(closes, EMA_SLOW)
    gap = abs(e50 - e200) / PIP
    if gap < MIN_EMA_SEPARATION_PIPS:
        return "FLAT"
    if e50 > e200 and closes[-1] > e50:
        return "CALL"
    if e50 < e200 and closes[-1] < e50:
        return "PUT"
    return "FLAT"


def sweep(candle, level, side):
    """A sweep must wick >=1 pip through, close back inside by >=30%, body >=2 pips."""
    span = _range(candle)
    if span <= 0 or _body(candle) < MIN_SWEEP_BODY_PIPS * PIP:
        return False
    if side == "LOW":
        penetration = level - float(candle["low"])
        return (penetration >= MIN_SWEEP_PIPS * PIP
                and float(candle["close"]) >= float(candle["low"]) + MIN_CLOSE_REENTRY_FRACTION * span
                and float(candle["close"]) < level)
    penetration = float(candle["high"]) - level
    return (penetration >= MIN_SWEEP_PIPS * PIP
            and float(candle["close"]) <= float(candle["high"]) - MIN_CLOSE_REENTRY_FRACTION * span
            and float(candle["close"]) > level)


def engulfing(sweep_candle, confirm_candle, direction):
    """Strict body engulfing; equality at either boundary is accepted."""
    span = _range(confirm_candle)
    body = _body(confirm_candle)
    if span <= 0 or body < MIN_ENGULF_BODY_PIPS * PIP or body < MIN_ENGULF_BODY_RATIO * span:
        return False
    if direction == "CALL":
        return (_bear(sweep_candle) and _bull(confirm_candle)
                and float(confirm_candle["open"]) <= float(sweep_candle["close"])
                and float(confirm_candle["close"]) >= float(sweep_candle["open"]))
    return (_bull(sweep_candle) and _bear(confirm_candle)
            and float(confirm_candle["open"]) >= float(sweep_candle["close"])
            and float(confirm_candle["close"]) <= float(sweep_candle["open"]))


def choose_levels(d1, m5, now, current_price, summer=None, exclude_latest=0,
                  block_start=None, block_end=None):
    """Priority ladder; FIRST_SWEEP is a wick-only test scoped to this block."""
    d1c = _closed(d1, 1440, now)
    if not d1c:
        return []
    prev = d1c[-1]
    today = _today_rows(m5, now)
    if block_start is not None:
        start = _aware(block_start)
        end = _aware(block_end) if block_end is not None else _aware(now)
        today = [x for x in today if start <= _aware(x["datetime"]) < end]
    if exclude_latest:
        excluded = {_aware(x["datetime"]) for x in m5[-exclude_latest:]}
        today = [x for x in today if _aware(x["datetime"]) not in excluded]
    comp = compression_range(m5, now, summer)
    asian = asian_range(m5, now)
    def crossed(extreme, side):
        return any(
            (extreme - float(c["low"]) >= MIN_SWEEP_PIPS * PIP) if side == "LOW"
            else (float(c["high"]) - extreme >= MIN_SWEEP_PIPS * PIP)
            for c in today
        )
    # If both sides of a rung were wicked by >=1 pip in this block, the
    # entire block is dead; do not fall through to a lower-priority rung.
    if crossed(float(prev["low"]), "LOW") and crossed(float(prev["high"]), "HIGH"):
        return []
    if comp and crossed(float(comp["low"]), "LOW") and crossed(float(comp["high"]), "HIGH"):
        return []
    if asian and crossed(float(asian["low"]), "LOW") and crossed(float(asian["high"]), "HIGH"):
        return []
    candidates = [
        ("PRIOR_DAY", "HIGH", float(prev["high"]), "PUT"),
        ("PRIOR_DAY", "LOW", float(prev["low"]), "CALL"),
    ]
    if comp:
        candidates += [("COMPRESSION", "HIGH", comp["high"], "PUT"),
                       ("COMPRESSION", "LOW", comp["low"], "CALL")]
    if asian:
        candidates += [("ASIAN", "HIGH", asian["high"], "PUT"),
                       ("ASIAN", "LOW", asian["low"], "CALL")]
    valid = []
    for rung, side, level, direction in candidates:
        if abs(current_price - level) / PIP > MAX_LEVEL_DISTANCE_PIPS:
            continue
        # FIRST_SWEEP is any >=1 pip wick beyond this level, irrespective of
        # candle colour, close location or minimum sweep-body requirement.
        already_swept = any(
            (level - float(c["low"]) >= MIN_SWEEP_PIPS * PIP) if side == "LOW"
            else (float(c["high"]) - level >= MIN_SWEEP_PIPS * PIP)
            for c in today
        )
        if not already_swept:
            valid.append({"rung": rung, "side": side, "level": level,
                          "direction": direction})
    return valid


def expiry_plan(confirm_close, ack_time):
    target = _aware(confirm_close) + timedelta(seconds=TARGET_SECONDS)
    ack = _aware(ack_time)
    remaining = (target - ack).total_seconds()
    if remaining <= 0:
        return None
    duration_seconds = int(math.floor(remaining / 60.0 + 0.5)) * 60
    if duration_seconds <= 0:
        return None
    actual = ack + timedelta(seconds=duration_seconds)
    if abs((actual - target).total_seconds()) > 30:
        return None
    return {"target_expiry": target, "duration_seconds": duration_seconds,
            "actual_expiry": actual}


def entry_validity(confirm_close, now, next_bar_close=None):
    age = (_aware(now) - _aware(confirm_close)).total_seconds()
    hard_cut = ENTRY_HARD_SECONDS
    if next_bar_close is not None:
        hard_cut = min(hard_cut, (_aware(next_bar_close) - _aware(confirm_close)).total_seconds())
    if age < 0 or age >= hard_cut:
        return "MISS"
    return "GREEN" if age <= ENTRY_GREEN_SECONDS else "AMBER"


def evaluate(m5, h1, d1, quote, now, state=None):
    """Evaluate only the newest two closed M5 bars; return WAIT or a FIRE candidate."""
    state = state if isinstance(state, dict) else {}
    now = _aware(now)
    bars = _closed(m5, 5, now)
    if len(bars) < 2:
        return {"action": "WAIT", "reason": "Need two completed M5 candles"}
    if not isinstance(quote, dict) or not all(k in quote for k in ("bid", "ask")):
        return {"action": "WAIT", "reason": "Live bid/ask quote unavailable; fail closed"}
    bid, ask = float(quote["bid"]), float(quote["ask"])
    if not all(math.isfinite(x) and x > 0 for x in (bid, ask)) or ask < bid:
        return {"action": "WAIT", "reason": "Invalid bid/ask quote"}
    spread = (ask - bid) / PIP
    if spread >= MAX_SPREAD_PIPS:
        return {"action": "WAIT", "reason": f"Spread {spread:.2f} pips is not below 1.2"}
    block = session_block(now)
    if not block or block["name"] == "NY_BLACKOUT":
        return {"action": "WAIT", "reason": "Outside session or inside NY blackout"}
    atr_ok, atr_value, atr_average = atr14_filter(bars)
    if not atr_ok:
        return {"action": "WAIT", "reason": "M5 ATR14 is below its 20-value average or history is insufficient"}
    compression_ok, compression_pips, adr = compression_gate(bars, d1, now)
    if not compression_ok:
        return {"action": "WAIT", "reason": "Compression gate failed or required range/ADR20 data is missing"}
    bias = h1_bias(h1, now)
    if bias not in {"CALL", "PUT"}:
        return {"action": "WAIT", "reason": "H1 EMA50/EMA200 bias is flat or unavailable"}
    current = (bid + ask) / 2
    levels = choose_levels(
        d1, bars, now, current, exclude_latest=2,
        block_start=block["start"], block_end=now
    )
    levels = [x for x in levels if x["direction"] == bias]
    if not levels:
        return {"action": "WAIT", "reason": "No valid unswept level within 25 pips in H1 bias"}
    # The latest bar is the confirmation; preceding bar must be a qualifying sweep.
    sweep_bar, confirm_bar = bars[-2], bars[-1]
    for level in levels:
        if not sweep(sweep_bar, level["level"], level["side"]):
            continue
        if not engulfing(sweep_bar, confirm_bar, level["direction"]):
            continue
        confirm_close = _aware(confirm_bar["datetime"]) + timedelta(minutes=5)
        validity = entry_validity(confirm_close, now, confirm_close + timedelta(minutes=5))
        if validity == "MISS":
            continue
        fill = ask if bias == "CALL" else bid
        slippage = abs(fill - float(confirm_bar["close"])) / PIP
        # Section 0 defines the combined slippage/spread skip. The separate
        # hard spread gate above remains mandatory at FIRE, so slippage alone
        # must not become an additional undocumented rejection gate.
        if slippage > MAX_SLIPPAGE_PIPS and spread > MAX_SPREAD_PIPS:
            continue
        if confirm_close + timedelta(seconds=TARGET_SECONDS) > _aware(block["end"]) + timedelta(minutes=5):
            continue
        return {"action": bias, "symbol": "EUR/USD", "strategy": STRATEGY_NAME,
                "alert_type": "FIRE", "rung": level["rung"], "level": level["level"],
                "reference_price": float(confirm_bar["close"]), "fill_price": fill,
                "spread_pips": spread, "slippage_pips": slippage, "atr14": atr_value,
                "atr14_sma20": atr_average, "compression_pips": compression_pips, "adr20_pips": adr,
                "confirmation_close": confirm_close.isoformat(),
                "target_expiry": (confirm_close + timedelta(seconds=TARGET_SECONDS)).isoformat(),
                "entry_status": validity, "block": block["name"],
                "reason": "Closed M5 sweep followed by strict engulfing confirmation"}
    return {"action": "WAIT", "reason": "No complete sweep-and-engulf trigger"}


def acknowledge_fire(signal_data, ack_time, fill_time=None):
    """ACK means user confirms an actual placement; fill_time defaults to ACK."""
    placed_at = _aware(fill_time or ack_time)
    confirm = datetime.fromisoformat(signal_data["confirmation_close"])
    plan = expiry_plan(confirm, placed_at)
    if not plan:
        return {"status": "MISS", "reason": "Expiry cannot align within +/-30 seconds"}
    return {"status": "PLACED", "placed_at": placed_at.isoformat(), **{
        k: v.isoformat() if isinstance(v, datetime) else v for k, v in plan.items()}}


def apply_miss(state, level_key, block_key):
    state = dict(state or {})
    state["last_miss"] = {"level_key": level_key, "block_key": block_key}
    state["daily_lock"] = False
    state["state"] = "IDLE"
    return state


def apply_placed(state, trade_date, placed_record):
    state = dict(state or {})
    state["daily_lock"] = True
    state["trade_date"] = str(trade_date)
    state["placed_trade"] = placed_record
    state["state"] = "DONE"
    return state


def append_journal(path, record):
    """Append one CSV journal record; create a stable header on first write."""
    fields = ["timestamp", "block", "rung", "bias", "level", "gate_bitmask",
              "state", "spread", "atr", "adr_percent", "alert_type", "direction",
              "reference_price", "fill_price", "slippage", "target_expiry",
              "computed_duration", "actual_expiry", "ack_miss", "result", "payout_percent",
              "rejection_gate"]
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    new_file = not file.exists()
    with file.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        if new_file:
            writer.writeheader()
        writer.writerow({key: record.get(key, "") for key in fields})


def load_state(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, state):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, default=str, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)
