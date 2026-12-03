"""Typed Biquote EUR/USD adapter: quote, completed M5 and completed D1 only."""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .strategy_config import CONFIG

BIQUOTE_CONFIG = CONFIG["data_sources"]["biquote"]

API_ROOT = "https://biquote.io/api"
SYMBOL = "EURUSD"


class MarketDataError(RuntimeError):
    pass


def _request_json(url, timeout=8):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "EURUSD-LiquiditySweep/1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise MarketDataError(f"Biquote request failed: {type(exc).__name__}") from None
    if not isinstance(payload, dict):
        raise MarketDataError("Biquote returned a non-object payload")
    return payload


def parse_timestamp(value):
    if isinstance(value, (int, float)):
        stamp = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(stamp, timezone.utc)
    if not isinstance(value, str):
        raise MarketDataError("Invalid Biquote timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise MarketDataError("Biquote timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def get_quotes(now=None, max_age_seconds=None, cadence_recorder=None):
    """Return {bid, ask, spread, server_ts}; measured cadence sets the age limit."""

    payload = _request_json(f"{API_ROOT}/{SYMBOL}")
    try:
        bid, ask = float(payload["bid"]), float(payload["ask"])
        server_ts = parse_timestamp(payload.get("lastQuoteAt") or payload.get("timestamp"))
    except (KeyError, TypeError, ValueError) as exc:
        raise MarketDataError(f"Invalid Biquote quote contract: {exc}") from None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise MarketDataError("now must be timezone-aware")
    age = (current.astimezone(timezone.utc) - server_ts).total_seconds()
    threshold = float(max_age_seconds) if max_age_seconds is not None else float(BIQUOTE_CONFIG["quote_freshness_floor_seconds"])
    if cadence_recorder is not None:
        threshold = cadence_recorder.record(server_ts)
    if not (math.isfinite(bid) and math.isfinite(ask) and bid > 0 and ask >= bid):
        raise MarketDataError("Invalid bid/ask values")
    if age < 0 or age > threshold:
        logging.warning("BIQUOTE_QUOTE_REJECTED age_seconds=%.3f threshold_seconds=%.3f source=BIQUOTE", age, threshold)
        raise MarketDataError(f"Rejected stale Biquote quote age={age:.3f}s threshold={threshold:.3f}s")
    spread = ask - bid
    spread_pips = spread / float(CONFIG["pip"])
    spread_limit = float(BIQUOTE_CONFIG["spread_proxy_threshold_pips"])
    if spread_pips > spread_limit:
        logging.warning("BIQUOTE_SPREAD_PROXY_REJECTED spread_pips=%.3f threshold_pips=%.3f source=BIQUOTE_PROXY", spread_pips, spread_limit)
        raise MarketDataError(f"Biquote spread proxy {spread_pips:.3f} pips exceeds {spread_limit:.3f} pips")
    return {"bid": bid, "ask": ask, "spread": spread, "spread_pips": spread_pips,
            "broker_spread_pips": None, "spread_mode": "BIQUOTE_PROXY",
            "spread_proxy": True, "server_ts": server_ts,
            "age_seconds": age, "source": "BIQUOTE"}


def get_candles(pair="EUR/USD", tf="M5", count=288, completed_only=True, now=None):
    """Typed OHLC contract. Supported timeframes are M5 and D1; open bars fail closed."""
    if pair != "EUR/USD" or tf not in {"M5", "D1"}:
        raise ValueError("Biquote adapter supports EUR/USD M5 and D1 only")
    interval = {"M5": "5m", "D1": "1d"}[tf]
    payload = _request_json(f"{API_ROOT}/{SYMBOL}/ohlc?" + urlencode({"interval": interval, "limit": int(count)}))
    raw = payload.get("bars")
    if not isinstance(raw, list):
        raise MarketDataError("Biquote OHLC response missing bars")
    rows, seen = [], set()
    duration = {"M5": 300, "D1": 86400}[tf]
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise MarketDataError("now must be timezone-aware")
    for item in raw:
        if not isinstance(item, dict):
            raise MarketDataError("Malformed Biquote bar")
        if completed_only and bool(item.get("isOpen", False)):
            continue
        try:
            stamp = parse_timestamp(item["openTime"])
            values = {k: float(item[source]) for k, source in
                      (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"))}
        except (KeyError, TypeError, ValueError) as exc:
            raise MarketDataError(f"Malformed Biquote OHLC bar: {exc}") from None
        if stamp.timestamp() + duration > current.timestamp():
            if completed_only:
                continue
            complete = False
        else:
            complete = True
        if not all(math.isfinite(v) and v > 0 for v in values.values()):
            raise MarketDataError("Non-finite or non-positive Biquote OHLC")
        if values["h"] < max(values["o"], values["c"], values["l"]) or values["l"] > min(values["o"], values["c"]):
            raise MarketDataError("Inconsistent Biquote OHLC range")
        if stamp in seen:
            raise MarketDataError("Duplicate Biquote candle timestamp")
        seen.add(stamp)
        rows.append({"datetime": stamp, "open": values["o"], "high": values["h"],
                     "low": values["l"], "close": values["c"], "complete": complete})
    rows.sort(key=lambda row: row["datetime"])
    minimum = int(BIQUOTE_CONFIG["minimum_completed_m5_bars"] if tf == "M5" else BIQUOTE_CONFIG["minimum_completed_d1_bars"])
    if len(rows) < minimum:
        raise MarketDataError(f"Biquote {tf} depth short: need at least {minimum} completed bars, received {len(rows)}")
    return rows[-int(count):]


class QuoteCadenceRecorder:
    """Persist quote update intervals; derive the seven-day p95 threshold."""
    def __init__(self, path, observation_days=None, minimum_intervals=None,
                 floor_seconds=None, multiplier=None):
        self.path = Path(path)
        self.observation_days = int(observation_days if observation_days is not None else BIQUOTE_CONFIG["quote_cadence_observation_days"])
        self.minimum_intervals = int(minimum_intervals if minimum_intervals is not None else BIQUOTE_CONFIG["quote_cadence_minimum_intervals"])
        self.floor_seconds = float(floor_seconds if floor_seconds is not None else BIQUOTE_CONFIG["quote_freshness_floor_seconds"])
        self.multiplier = float(multiplier if multiplier is not None else BIQUOTE_CONFIG["quote_cadence_p95_multiplier"])

    def record(self, server_ts):
        stamp = parse_timestamp(server_ts)
        previous = None
        if self.path.exists():
            try:
                previous = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = None
        data = previous if isinstance(previous, dict) else {"timestamps": [], "intervals": []}
        stamps = data.setdefault("timestamps", [])
        intervals = data.setdefault("intervals", [])
        if stamps:
            prior = parse_timestamp(stamps[-1])
            delta = (stamp - prior).total_seconds()
            if delta > 0:
                intervals.append({"at": stamp.isoformat(), "seconds": delta})
        stamps.append(stamp.isoformat())
        cutoff = stamp.timestamp() - self.observation_days * 86400
        intervals[:] = [x for x in intervals if parse_timestamp(x["at"]).timestamp() >= cutoff]
        stamps[:] = [x for x in stamps if parse_timestamp(x).timestamp() >= cutoff]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        return self.threshold(data, stamp)

    def summary(self, now=None):
        """Return auditable observation count, p95 cadence and derived freshness threshold."""
        if not self.path.exists():
            data = {"timestamps": [], "intervals": []}
        else:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {"timestamps": [], "intervals": []}
        current = now or datetime.now(timezone.utc)
        cutoff = current.timestamp() - self.observation_days * 86400
        samples = sorted(float(item["seconds"]) for item in data.get("intervals", [])
                         if parse_timestamp(item["at"]).timestamp() >= cutoff)
        p95 = None
        if samples:
            p95 = samples[min(len(samples) - 1, math.ceil(0.95 * len(samples)) - 1)]
        return {"observation_days": self.observation_days,
                "interval_count": len(samples), "required_intervals": self.minimum_intervals,
                "p95_seconds": p95,
                "freshness_threshold_seconds": max(self.floor_seconds, p95 * self.multiplier)
                    if p95 is not None and len(samples) >= self.minimum_intervals else self.floor_seconds,
                "threshold_derived": len(samples) >= self.minimum_intervals}

    def threshold(self, data=None, now=None):
        if data is None:
            if not self.path.exists():
                return self.floor_seconds
            data = json.loads(self.path.read_text(encoding="utf-8"))
        current = now or datetime.now(timezone.utc)
        cutoff = current.timestamp() - self.observation_days * 86400
        samples = [float(x["seconds"]) for x in data.get("intervals", [])
                   if parse_timestamp(x["at"]).timestamp() >= cutoff]
        if len(samples) < self.minimum_intervals:
            return self.floor_seconds
        samples.sort()
        p95 = samples[min(len(samples) - 1, math.ceil(0.95 * len(samples)) - 1)]
        return max(self.floor_seconds, p95 * self.multiplier)
