"""Standard-library EUR/USD OHLC reader; rejects incomplete/stale candles."""
from datetime import datetime, timezone, timedelta
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

BASE_URL = "https://biquote.io/api/EURUSD/ohlc"

class MarketDataError(RuntimeError):
    pass

def _parse_time(value):
    if isinstance(value, (int, float)):
        # Support Unix seconds or milliseconds.
        stamp = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(stamp, timezone.utc)
    if not isinstance(value, str):
        raise ValueError("invalid candle timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)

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
            if min(row[k] for k in ("open", "high", "low", "close")) <= 0:
                continue
            if row["high"] < max(row["open"], row["close"], row["low"]):
                continue
            if row["low"] > min(row["open"], row["close"], row["high"]):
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
    age = datetime.now(timezone.utc) - (rows[-1]["datetime"] + timedelta(minutes=minutes))
    if age < timedelta(seconds=-30) or age > timedelta(minutes=minutes * 2):
        raise MarketDataError(f"Latest completed {interval} candle is not fresh ({age.total_seconds():.0f}s since close)")
    return rows[-limit:]
