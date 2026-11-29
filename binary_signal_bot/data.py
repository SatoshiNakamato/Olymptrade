"""Strict Biquote OHLC reader for live EUR/USD closed candles."""
from datetime import datetime, timezone
import requests
import pandas as pd

BASE_URL = "https://biquote.io/api/EURUSD/ohlc"

class MarketDataError(RuntimeError):
    pass

def fetch_closed_candles(interval: str, limit: int) -> pd.DataFrame:
    if interval not in {"5m", "15m"}:
        raise ValueError("interval must be 5m or 15m")
    try:
        response = requests.get(
            BASE_URL,
            params={"interval": interval, "limit": limit},
            headers={"Accept": "application/json", "User-Agent": "EURUSD-Binary-Alerts/1.0"},
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise MarketDataError(f"EUR/USD {interval} feed unavailable: {type(exc).__name__}") from None
    bars = payload.get("bars") if isinstance(payload, dict) else None
    if not isinstance(bars, list):
        raise MarketDataError("EUR/USD feed returned no candle list")
    closed = [b for b in bars if isinstance(b, dict) and not b.get("isOpen", False)]
    if len(closed) < min(60, limit):
        raise MarketDataError(f"Only {len(closed)} completed {interval} candles; insufficient history")
    frame = pd.DataFrame(closed)
    required = ["openTime", "open", "high", "low", "close"]
    if any(k not in frame.columns for k in required):
        raise MarketDataError("EUR/USD feed candle fields are incomplete")
    frame["datetime"] = pd.to_datetime(frame["openTime"], utc=True, errors="coerce")
    for key in ("open", "high", "low", "close"):
        frame[key] = pd.to_numeric(frame[key], errors="coerce")
    frame = frame.dropna(subset=["datetime", "open", "high", "low", "close"])
    frame = frame[["datetime", "open", "high", "low", "close"]].sort_values("datetime").drop_duplicates("datetime").reset_index(drop=True)
    valid = ((frame.high >= frame[["open", "close", "low"]].max(axis=1)) &
             (frame.low <= frame[["open", "close", "high"]].min(axis=1)) &
             (frame[["open", "high", "low", "close"]] > 0).all(axis=1))
    frame = frame.loc[valid].reset_index(drop=True)
    if len(frame) < min(60, limit):
        raise MarketDataError("EUR/USD candles failed OHLC validation")
    minutes = 5 if interval == "5m" else 15
    latest_open = pd.Timestamp(frame.datetime.iloc[-1])
    now = pd.Timestamp.now(tz="UTC")
    latest_close = latest_open + pd.Timedelta(minutes=minutes)
    age = now - latest_close
    if age < pd.Timedelta(seconds=-30) or age > pd.Timedelta(minutes=minutes * 2):
        raise MarketDataError(f"Latest completed {interval} candle is not fresh ({age.total_seconds():.0f}s since close)")
    return frame.tail(limit).reset_index(drop=True)
