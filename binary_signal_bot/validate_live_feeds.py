"""Run and serialize the real Massive/Biquote H1 overlap contract.

Requires MASSIVE_API_KEY and MASSIVE_PLAN_TIER. This command records measurements only;
it does not arm or start a scanner.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .biquote_adapter import get_candles
from .h1_data import compare_h1_feeds, fetch_massive_h1


def run(output_path):
    now = datetime.now(timezone.utc)
    plan_tier = os.getenv("MASSIVE_PLAN_TIER", "UNDECLARED")
    artifact = {
        "schema_version": 1,
        "created_at_utc": now.isoformat(),
        "symbol": "EUR/USD",
        "massive_ticker": "C:EURUSD",
        "massive_plan_tier": plan_tier,
        "massive_price_basis": "BID",
        "underlying_liquidity_provider": "NOT_DISCLOSED_IN_PUBLIC_VENDOR_DOCUMENTATION",
        "status": "FAILED",
    }
    try:
        massive = fetch_massive_h1(now=now)
        m5 = get_candles("EUR/USD", "M5", 288, completed_only=True, now=now)
        validation = compare_h1_feeds(massive, m5)
        artifact.update({
            "status": "PASS",
            "massive_completed_h1_bar_count": len(massive),
            "biquote_completed_m5_bar_count": len(m5),
            "overlap_h1_bucket_count": validation["overlap_buckets"],
            "metrics": validation["metrics"],
            "validated_at_utc": validation["validated_at"],
        })
    except Exception as exc:
        artifact["failure"] = f"{type(exc).__name__}: {exc}"
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if artifact["status"] != "PASS":
        raise SystemExit(1)
    return artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="artifacts/massive_biquote_integration.json")
    args = parser.parse_args()
    result = run(args.output)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
