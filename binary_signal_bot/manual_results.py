"""Manual binary-result capture; this module never contacts a broker."""
from datetime import datetime, timezone

from .liquidity_sweep import append_journal
from .liquidity_sweep_runtime import record_result


def submit_manual_result(state, result, trading_day, payout_percent,
                         journal_path, context=None, now=None):
    """Record one user-entered result for an already placed trade."""
    context = dict(context or {})
    stamp = now or datetime.now(timezone.utc)
    normalized = str(result).strip().upper()
    if normalized not in {"WIN", "LOSS", "TIE"}:
        raise ValueError("Choose WIN, LOSS or TIE")
    payout = float(payout_percent)
    if not 0.0 <= payout <= 100.0:
        raise ValueError("payout_percent must be between 0 and 100")
    updated = record_result(state, normalized, trading_day, now=stamp)
    row = {
        "timestamp": stamp.isoformat(), "block": context.get("block", ""),
        "rung": context.get("rung", ""), "bias": context.get("bias", ""),
        "level": context.get("level", ""), "gate_bitmask": context.get("gate_bitmask", ""),
        "state": "DONE", "spread": context.get("spread", ""),
        "atr": context.get("atr", ""), "adr_percent": context.get("adr_percent", ""),
        "alert_type": "MANUAL_RESULT", "direction": context.get("direction", ""),
        "reference_price": context.get("reference_price", ""),
        "fill_price": context.get("fill_price", ""),
        "slippage": context.get("slippage", ""),
        "target_expiry": context.get("target_expiry", ""),
        "computed_duration": context.get("computed_duration", ""),
        "actual_expiry": context.get("actual_expiry", ""),
        "ack_miss": "ACK", "result": normalized, "payout_percent": payout,
        "rejection_gate": "",
    }
    append_journal(journal_path, row)
    return updated
