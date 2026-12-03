"""Massive-only EUR/USD H1 bias data with strict Biquote overlap validation."""
from __future__ import annotations

import json
import math
import os
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .biquote_adapter import get_candles, MarketDataError, parse_timestamp
from .strategy_config import CONFIG

UTC = timezone.utc
H1_CONFIG = CONFIG["data_sources"]["h1"]
PIP = float(CONFIG["pip"])
MASSIVE_ROOT = "https://api.massive.com"
TICKER = H1_CONFIG["ticker"]
NEW_YORK = ZoneInfo("America/New_York")


class H1FeedError(RuntimeError):
    pass


def aggregate_biquote_m5_to_h1(m5_rows):
    """Build closed, hour-aligned H1 buckets; empty hours are omitted, never filled."""
    ordered = sorted(m5_rows, key=lambda row: row["datetime"])
    buckets = {}
    for row in ordered:
        stamp = row["datetime"]
        if stamp.tzinfo is None:
            raise H1FeedError("M5 timestamps must be timezone-aware")
        bucket = stamp.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        item = buckets.setdefault(bucket, {"datetime": bucket, "open": float(row["open"]),
            "high": float(row["high"]), "low": float(row["low"]), "close": float(row["close"]),
            "complete": False, "source": "BIQUOTE_M5_VALIDATION_ONLY"})
        item["high"] = max(item["high"], float(row["high"]))
        item["low"] = min(item["low"], float(row["low"]))
        item["close"] = float(row["close"])
    starts = sorted(buckets)
    result = []
    for index, stamp in enumerate(starts):
        # A bucket is complete only when a later M5 bar belongs to another hour.
        if index + 1 < len(starts):
            buckets[stamp]["complete"] = True
            result.append(buckets[stamp])
    return result


def _massive_request(api_key, start, end, timeout=12):
    if not api_key:
        raise H1FeedError("MASSIVE_API_KEY is required; H1 arming is blocked")
    url = f"{MASSIVE_ROOT}/v2/aggs/ticker/{TICKER}/range/1/hour/{start}/{end}?" + urlencode(
        {"adjusted": "true", "sort": "asc", "limit": int(H1_CONFIG["request_limit"]), "apiKey": api_key})
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "EURUSD-LiquiditySweep/1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise H1FeedError(f"Massive H1 request failed: {type(exc).__name__}") from None
    if not isinstance(payload, dict) or payload.get("status") not in {"OK", "DELAYED"}:
        raise H1FeedError("Massive H1 response status is not OK")
    return payload


def _fx_market_open(stamp):
    local = stamp.astimezone(NEW_YORK)
    if local.weekday() < 4:
        return True
    if local.weekday() == 4:
        return local.hour < 17
    if local.weekday() == 6:
        return local.hour >= 17
    return False


def _validate_h1_continuity(rows):
    """Reject missing H1 buckets during the FX week; weekend closure is not zero-filled."""
    for previous, current in zip(rows, rows[1:]):
        expected = previous["datetime"] + timedelta(hours=1)
        while expected < current["datetime"]:
            if _fx_market_open(expected):
                raise H1FeedError(f"Missing Massive H1 bucket during FX market hours at {expected.isoformat()}")
            expected += timedelta(hours=1)


def fetch_massive_h1(api_key=None, now=None, minimum_bars=None, lookback_days=None):
    """Fetch a reproducible full H1 series from Massive; no Biquote splicing."""
    minimum_bars = int(minimum_bars if minimum_bars is not None else H1_CONFIG["provider_bars_minimum"])
    lookback_days = int(lookback_days if lookback_days is not None else H1_CONFIG["lookback_days"])
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        raise H1FeedError("now must be timezone-aware")
    current = current.astimezone(UTC)
    start = (current - timedelta(days=int(lookback_days))).date().isoformat()
    end = current.date().isoformat()
    key = api_key or os.getenv("MASSIVE_API_KEY")
    plan_tier = os.getenv("MASSIVE_PLAN_TIER", "UNDECLARED").strip().upper()
    allowed_tiers = {"STARTER", "CURRENCIES_STARTER", "BUSINESS", "CURRENCIES_BUSINESS"}
    if not key:
        raise H1FeedError("MASSIVE_API_KEY is required; H1 arming is blocked")
    logging.info("MASSIVE_STARTUP_PROBE ticker=%s plan_tier=%s required_completed_bars=%s",
                 TICKER, plan_tier, minimum_bars)
    if plan_tier not in allowed_tiers:
        raise H1FeedError(f"Massive plan tier is missing or insufficient: plan_tier={plan_tier}; require Currencies Starter or Business")
    payload = _massive_request(key, start, end)
    if payload.get("status") != "OK":
        raise H1FeedError(f"Massive real-time entitlement probe failed: status={payload.get('status')} plan_tier={plan_tier}")
    raw = payload.get("results")
    if not isinstance(raw, list):
        raise H1FeedError("Massive H1 response missing results")
    rows, seen = [], set()
    for item in raw:
        try:
            raw_timestamp = item["t"]
            if isinstance(raw_timestamp, bool) or not isinstance(raw_timestamp, (int, float)):
                raise TypeError("timestamp must be numeric UTC epoch milliseconds")
            stamp = datetime.fromtimestamp(float(raw_timestamp) / 1000.0, UTC)
            values = {key: float(item[source]) for key, source in
                      (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"))}
        except (KeyError, TypeError, ValueError, OverflowError):
            raise H1FeedError("Malformed Massive H1 aggregate; expected UTC epoch milliseconds") from None
        if stamp.tzinfo != UTC or stamp.minute != 0 or stamp.second != 0 or stamp.microsecond != 0:
            raise H1FeedError("Massive timestamp must be UTC epoch time aligned exactly to HH:00:00")
        if stamp + timedelta(hours=1) > current:
            continue
        if stamp in seen:
            raise H1FeedError("Duplicate Massive H1 bucket")
        if not all(math.isfinite(v) and v > 0 for v in values.values()):
            raise H1FeedError("Invalid Massive H1 OHLC values")
        if values["high"] < max(values["open"], values["close"], values["low"]) or values["low"] > min(values["open"], values["close"]):
            raise H1FeedError("Inconsistent Massive H1 OHLC")
        seen.add(stamp)
        rows.append({"datetime": stamp, **values, "complete": True, "source": "MASSIVE"})
    rows.sort(key=lambda row: row["datetime"])
    _validate_h1_continuity(rows)
    if len(rows) < int(minimum_bars):
        raise H1FeedError(f"Massive plan/key probe failed: plan_tier={plan_tier} supplied={len(rows)} completed H1 bars; need={minimum_bars}")
    logging.info("MASSIVE_STARTUP_PROBE_OK plan_tier=%s completed_h1_bars=%s", plan_tier, len(rows))
    return rows


def compare_h1_feeds(massive_rows, biquote_m5_rows, min_overlap=None,
                     mean_limit_pips=None, bucket_limit_pips=None):
    min_overlap = int(min_overlap if min_overlap is not None else H1_CONFIG["overlap_minimum_buckets"])
    mean_limit_pips = float(mean_limit_pips if mean_limit_pips is not None else H1_CONFIG["mean_absolute_difference_max_pips"])
    bucket_limit_pips = float(bucket_limit_pips if bucket_limit_pips is not None else H1_CONFIG["single_bucket_difference_max_pips"])
    """Compare high/low/close independently. Biquote overlap is validation only."""
    check_rows = aggregate_biquote_m5_to_h1(biquote_m5_rows)
    massive = {row["datetime"].astimezone(UTC): row for row in massive_rows}
    aligned = []
    for row in check_rows:
        stamp = row["datetime"].astimezone(UTC)
        if stamp.minute or stamp.second or stamp.microsecond:
            raise H1FeedError("Biquote overlap bucket is not hour-aligned")
        if stamp in massive:
            aligned.append((massive[stamp], row))
    if len(aligned) < int(min_overlap):
        raise H1FeedError(f"Only {len(aligned)} aligned H1 overlap buckets; need {min_overlap}")
    metrics = {}
    bias_limit = float(H1_CONFIG.get("mean_signed_difference_max_pips", 1.0))
    for field in ("close", "high", "low"):
        signed = [(float(a[field]) - float(b[field])) / PIP for a, b in aligned]
        mean_signed = sum(signed) / len(signed)
        mad = sum(abs(value) for value in signed) / len(signed)
        maximum = max(abs(value) for value in signed)
        metrics[field] = {"mean_signed_difference_pips": mean_signed,
                          "mean_absolute_difference_pips": mad,
                          "maximum_bucket_difference_pips": maximum}
        if abs(mean_signed) > bias_limit:
            raise H1FeedError(f"{field} signed feed bias {mean_signed:.4f} pips exceeds {bias_limit}")
        if mad > float(mean_limit_pips):
            raise H1FeedError(f"{field} cross-feed MAD {mad:.4f} pips exceeds {mean_limit_pips}")
        if maximum > float(bucket_limit_pips):
            raise H1FeedError(f"{field} single-bucket difference {maximum:.4f} pips exceeds {bucket_limit_pips}")
    return {"overlap_buckets": len(aligned), "metrics": metrics,
            "validated_at": datetime.now(UTC).isoformat()}


class DailyH1Validator:
    """Integration + once-daily revalidation. A breach persists a human-clear lock."""
    def __init__(self, state_path, min_overlap=None, mean_limit_pips=None,
                 bucket_limit_pips=None, drift_window_days=None, drift_limit_pips=None):
        self.path = Path(state_path)
        self.min_overlap = int(min_overlap if min_overlap is not None else H1_CONFIG["overlap_minimum_buckets"])
        self.mean_limit_pips = float(mean_limit_pips if mean_limit_pips is not None else H1_CONFIG["mean_absolute_difference_max_pips"])
        self.bucket_limit_pips = float(bucket_limit_pips if bucket_limit_pips is not None else H1_CONFIG["single_bucket_difference_max_pips"])
        self.drift_window_days = int(drift_window_days if drift_window_days is not None else H1_CONFIG.get("drift_window_days", 20))
        self.drift_limit_pips = float(drift_limit_pips if drift_limit_pips is not None else H1_CONFIG.get("rolling_daily_mad_max_pips", 1.0))

    def _read(self):
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def validate(self, massive_rows, biquote_m5_rows, now=None, integration=False):
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            raise H1FeedError("Validation time must be timezone-aware")
        current = current.astimezone(UTC)
        state = self._read()
        if state.get("suspended"):
            raise H1FeedError("H1 feed suspended pending explicit human clearance")
        day = current.date().isoformat()
        if not integration and state.get("validated_day") == day:
            return state["last_validation"]
        try:
            result = compare_h1_feeds(massive_rows, biquote_m5_rows, self.min_overlap,
                                      self.mean_limit_pips, self.bucket_limit_pips)
        except H1FeedError as exc:
            state.update({"suspended": True, "suspension_reason": str(exc),
                          "breach_at": current.isoformat()})
            self._write(state)
            raise
        result["validated_at"] = current.isoformat()
        daily_mad = sum(result["metrics"][field]["mean_absolute_difference_pips"]
                        for field in ("close", "high", "low")) / 3.0
        history = state.setdefault("daily_mad_history", [])
        history[:] = [item for item in history if item.get("day") != day]
        history.append({"day": day, "mad_pips": daily_mad})
        history.sort(key=lambda item: item["day"])
        del history[:-self.drift_window_days]
        rolling_mad = sum(float(item["mad_pips"]) for item in history) / len(history)
        result["daily_mean_mad_pips"] = daily_mad
        result["rolling_20_day_mean_mad_pips"] = rolling_mad
        result["rolling_mad_days"] = len(history)
        state.update({"suspended": False, "validated_day": day,
                      "last_validation": result, "last_daily_mad": result["metrics"],
                      "daily_mad_history": history})
        if len(history) >= self.drift_window_days and rolling_mad > self.drift_limit_pips:
            state.update({"suspended": True,
                          "suspension_reason": f"Rolling {self.drift_window_days}-day mean MAD {rolling_mad:.4f} pips exceeds {self.drift_limit_pips:.4f}",
                          "breach_at": current.isoformat()})
            self._write(state)
            raise H1FeedError(state["suspension_reason"])
        self._write(state)
        return result

    def require_arming(self, massive_rows, biquote_m5_rows, now=None, integration=False):
        if len(massive_rows) < int(H1_CONFIG["ema_minimum_completed_bars"]):
            raise H1FeedError("H1 EMA200 requires at least 200 completed Provider B bars")
        result = self.validate(massive_rows, biquote_m5_rows, now, integration)
        if len(massive_rows) < int(H1_CONFIG["provider_bars_minimum"]):
            raise H1FeedError("Provider B history buffer requires at least 250 completed H1 bars")
        return result

    def clear_suspension(self, human_reason):
        if not isinstance(human_reason, str) or not human_reason.strip():
            raise ValueError("A human clearance reason is required")
        state = self._read()
        state.update({"suspended": False, "cleared_at": datetime.now(UTC).isoformat(),
                      "cleared_by_human_reason": human_reason.strip()})
        self._write(state)

    def _write(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        temp.replace(self.path)


def load_verified_h1(api_key=None, state_path="state/h1_validation.json",
                     now=None, integration=False, biquote_m5=None):
    """Single production entry point: provider outage or validation breach blocks arming."""
    current = now or datetime.now(UTC)
    massive_rows = fetch_massive_h1(api_key, current, minimum_bars=int(H1_CONFIG["provider_bars_minimum"]))
    overlap_rows = biquote_m5 if biquote_m5 is not None else get_candles(
        "EUR/USD", "M5", 288, completed_only=True, now=current)
    validator = DailyH1Validator(state_path)
    validator.require_arming(massive_rows, overlap_rows, current, integration)
    return massive_rows
