"""Standard-library EUR/USD OHLC reader; rejects incomplete, stale and gapped candles."""
from datetime import datetime, timezone, timedelta
import math
from zoneinfo import ZoneInfo
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

BASE_URL = "https://biquote.io/api/EURUSD/ohlc"
NEW_YORK = ZoneInfo("America/New_York")
RECENT_GAP_CHECK_CANDLES = 20
FRESHNESS_GRACE_SECONDS = 90


class MarketDataError(RuntimeError):
    pass


def _parse_time(value):
    if isinstance(value, (int, float)):
        stamp = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(stamp, timezone.utc)
    if not isinstance(value, str):
        raise ValueError("invalid candle timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _valid_ohlc(row):
    """Return whether all OHLC values are finite, positive and internally consistent."""
    values = [row[key] for key in ("open", "high", "low", "close")]
    if not all(math.isfinite(value) and value > 0 for value in values):
        return False
    return row["high"] >= max(row["open"], row["close"], row["low"]) and row["low"] <= min(
        row["open"], row["close"], row["high"]
    )


def _fx_market_is_open(stamp):
    """Approximate global spot-FX session using the New York clock."""
    local = stamp.astimezone(NEW_YORK)
    weekday = local.weekday()
    clock = local.time().replace(tzinfo=None)
    if weekday < 4:
        return True
    if weekday == 4:
        return clock < datetime.strptime("17:00", "%H:%M").time()
    if weekday == 6:
        return clock >= datetime.strptime("17:05", "%H:%M").time()
    return False


def _validate_recent_continuity(rows, minutes):
    """Reject missing candles during open FX hours; allow the weekend closure."""
    recent = rows[-RECENT_GAP_CHECK_CANDLES:]
    step = timedelta(minutes=minutes)
    for previous, current in zip(recent, recent[1:]):
        expected = previous["datetime"] + step
        if current["datetime"] - expected > timedelta(days=7):
            raise MarketDataError("Recent candle history has a gap longer than 7 days")
        while expected < current["datetime"]:
            if _fx_market_is_open(expected):
                raise MarketDataError(
                    f"Missing {minutes}m candle during FX market hours near "
                    f"{expected.isoformat()}"
                )
            expected += step


def _validate_freshness(rows, minutes, now=None, interval=None):
    """Reject candles more than the configured grace period past their close."""
    if not rows:
        raise MarketDataError("No completed candles available")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    age = current - (rows[-1]["datetime"] + timedelta(minutes=minutes))
    # The 5m setup must be acted on soon after it closes; the 15m context candle
    # naturally remains the latest completed candle throughout the next 15m bar.
    max_age = (timedelta(seconds=FRESHNESS_GRACE_SECONDS) if minutes == 5 else
               timedelta(minutes=minutes, seconds=FRESHNESS_GRACE_SECONDS))
    label = interval or f"{minutes}m"
    if age < timedelta(seconds=-30) or age > max_age:
        raise MarketDataError(
            f"Latest completed {label} candle is not fresh "
            f"({age.total_seconds():.0f}s since close; maximum {max_age.total_seconds():.0f}s)"
        )


def fetch_closed_candles(interval: str, limit: int):
    if interval not in {"5m", "15m"}:
        raise ValueError("interval must be 5m or 15m")
    url = BASE_URL + "?" + urlencode({"interval": interval, "limit": limit})
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "EURUSD-Binary-Alerts/1.0"})
    try:
        with urlopen(request, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (URLError, HTTPError, TimeoutError, ValueError, OSError) as exc:
        raise MarketDataError(f"EUR/USD {interval} feed unavailable: {type(exc).__name__}") from None
    bars = payload.get("bars") if isinstance(payload, dict) else None
    if not isinstance(bars, list):
        raise MarketDataError("EUR/USD feed returned no candle list")
    rows, seen = [], set()
    for bar in bars:
        if not isinstance(bar, dict) or bar.get("isOpen", False):
            continue
        try:
            row = {"datetime": _parse_time(bar.get("openTime"))}
            for key in ("open", "high", "low", "close"):
                row[key] = float(bar[key])
            if not _valid_ohlc(row):
                continue
            if row["datetime"] not in seen:
                rows.append(row)
                seen.add(row["datetime"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    rows.sort(key=lambda row: row["datetime"])
    if len(rows) < min(60, limit):
        raise MarketDataError(f"Only {len(rows)} valid completed {interval} candles; insufficient history")
    minutes = 5 if interval == "5m" else 15
    _validate_freshness(rows, minutes, interval=interval)
    _validate_recent_continuity(rows, minutes)
    return rows[-limit:]
