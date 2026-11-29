"""Selective 15m trend + 5m pullback confirmation; standard library only."""
from datetime import datetime, timezone, timedelta

def _ema(values, period):
    alpha = 2.0 / (period + 1)
    result = []
    current = values[0]
    for value in values:
        current = alpha * value + (1 - alpha) * current
        result.append(current)
    return result

def _rsi(values, period=14):
    gains, losses = [], []
    for previous, current in zip(values, values[1:]):
        delta = current - previous
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    if len(gains) < period:
        return [50.0] * len(values)
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out = [50.0] * period
    def calc(g, l):
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)
    out.append(calc(avg_gain, avg_loss))
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = ((period - 1) * avg_gain + gain) / period
        avg_loss = ((period - 1) * avg_loss + loss) / period
        out.append(calc(avg_gain, avg_loss))
    return out[-len(values):]

def evaluate(m5, m15, now=None):
    """Return BUY/SELL only when every rule passes; otherwise WAIT."""
    if len(m5) < 60 or len(m15) < 60:
        return {"action": "WAIT", "reason": "Insufficient completed candle history"}
    m5 = sorted(m5, key=lambda row: row["datetime"])
    m15 = sorted(m15, key=lambda row: row["datetime"])
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if m5[-1]["datetime"] + timedelta(minutes=5) > current or m15[-1]["datetime"] + timedelta(minutes=15) > current:
        return {"action": "WAIT", "reason": "Latest candle is not fully closed"}
    closes15 = [r["close"] for r in m15]
    fast15, slow15 = _ema(closes15, 20), _ema(closes15, 50)
    if fast15[-1] > slow15[-1] and fast15[-1] > fast15[-4] and closes15[-1] > fast15[-1]:
        direction = "BUY"
    elif fast15[-1] < slow15[-1] and fast15[-1] < fast15[-4] and closes15[-1] < fast15[-1]:
        direction = "SELL"
    else:
        return {"action": "WAIT", "reason": "15m EMA20/EMA50 trend is not clearly aligned"}
    closes5 = [r["close"] for r in m5]
    fast5, slow5, rsi = _ema(closes5, 20), _ema(closes5, 50), _rsi(closes5)
    last, prev = m5[-1], m5[-2]
    if direction == "BUY":
        touched = prev["low"] <= fast5[-2] * 1.00015
        candle_ok = last["close"] > last["open"] and last["close"] > fast5[-1]
        momentum_ok = rsi[-1] >= 55 and rsi[-1] > rsi[-2]
        trend_ok = fast5[-1] > slow5[-1]
    else:
        touched = prev["high"] >= fast5[-2] * 0.99985
        candle_ok = last["close"] < last["open"] and last["close"] < fast5[-1]
        momentum_ok = rsi[-1] <= 45 and rsi[-1] < rsi[-2]
        trend_ok = fast5[-1] < slow5[-1]
    if not (touched and candle_ok and momentum_ok and trend_ok):
        return {"action": "WAIT", "reason": "5m pullback, candle close, EMA alignment and RSI must all confirm"}
    stamp = last["datetime"]
    return {
        "action": direction, "symbol": "EUR/USD",
        "candle_time": stamp.isoformat(),
        "signal_time": datetime.now(timezone.utc).isoformat(),
        "entry_window_end": (stamp + timedelta(minutes=10)).isoformat(),
        "expiry_minutes": 5, "rsi": round(rsi[-1], 2),
        "ema20_5m": fast5[-1], "ema50_5m": slow5[-1],
        "ema20_15m": fast15[-1], "ema50_15m": slow15[-1],
        "reason": f"15m trend aligned; 5m EMA20 pullback and candle close confirmed; RSI={rsi[-1]:.1f}"
    }
