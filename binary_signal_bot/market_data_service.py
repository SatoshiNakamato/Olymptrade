"""Fail-closed market-data service for the isolated EUR/USD strategy runner."""
from __future__ import annotations

from datetime import datetime, timezone

from .biquote_adapter import QuoteCadenceRecorder, get_candles, get_quotes
from .h1_data import load_verified_h1
from .strategy_config import CONFIG

DATA_CONFIG = CONFIG["data_sources"]["biquote"]


def load_strategy_inputs(now=None, state_dir="state", integration=False):
    """Acquire all inputs or raise; no partial/degraded data set is returned."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    cadence = QuoteCadenceRecorder(f"{state_dir}/biquote_quote_cadence.json")
    quote = get_quotes(now=current, cadence_recorder=cadence)
    m5 = get_candles("EUR/USD", "M5", int(DATA_CONFIG["m5_history_bars"]), completed_only=True, now=current)
    d1 = get_candles("EUR/USD", "D1", int(DATA_CONFIG["d1_history_bars"]), completed_only=True, now=current)
    h1 = load_verified_h1(
        api_key=None,
        state_path=f"{state_dir}/massive_h1_validation.json",
        now=current,
        integration=integration,
        biquote_m5=m5,
    )
    return {
        "symbol": "EUR/USD",
        "quote": quote,
        "m5": m5,
        "h1": h1,
        "d1": d1,
        "data_sources": {"quote": "BIQUOTE", "m5": "BIQUOTE",
                         "d1": "BIQUOTE", "h1": "MASSIVE"},
        "h1_validated": True,
    }
