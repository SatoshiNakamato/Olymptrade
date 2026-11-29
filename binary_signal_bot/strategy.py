"""Selective 15m trend + 5m pullback confirmation. Signals only on closed candles."""
import pandas as pd


def _ema(series, period):
    return series.ewm(span=period, adjust=False).mean()


def _rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, float("nan"))
    return 100 - 100 / (1 + rs)


def evaluate(m5: pd.DataFrame, m15: pd.DataFrame, now=None):
    """Return BUY/SELL only when every rule passes; otherwise WAIT with reason."""
    if len(m5) < 60 or len(m15) < 60:
        return {"action": "WAIT", "reason": "Insufficient completed candle history"}
    m5 = m5.copy().sort_values("datetime").reset_index(drop=True)
    m15 = m15.copy().sort_values("datetime").reset_index(drop=True)
    for frame, mins in ((m5, 5), (m15, 15)):
        frame["close_time"] = frame.datetime + pd.to_timedelta(mins, unit="m")
        if frame.close_time.iloc[-1] > (pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)):
            return {"action": "WAIT", "reason": "Latest candle is not fully closed"}
    h = m15.close
    fast15, slow15 = _ema(h, 20), _ema(h, 50)
    if fast15.iloc[-1] > slow15.iloc[-1] and fast15.iloc[-1] > fast15.iloc[-4] and h.iloc[-1] > fast15.iloc[-1]:
        direction = "BUY"
    elif fast15.iloc[-1] < slow15.iloc[-1] and fast15.iloc[-1] < fast15.iloc[-4] and h.iloc[-1] < fast15.iloc[-1]:
        direction = "SELL"
    else:
        return {"action": "WAIT", "reason": "15m EMA20/EMA50 trend is not clearly aligned"}
    fast5 = _ema(m5.close, 20)
    slow5 = _ema(m5.close, 50)
    rsi = _rsi(m5.close)
    last, prev = m5.iloc[-1], m5.iloc[-2]
    # Pullback must have touched EMA20 on the prior completed candle; current candle must reclaim it.
    if direction == "BUY":
        touched = float(prev.low) <= float(fast5.iloc[-2]) * 1.00015
        candle_ok = float(last.close) > float(last.open) and float(last.close) > float(fast5.iloc[-1])
        momentum_ok = float(rsi.iloc[-1]) >= 55 and float(rsi.iloc[-1]) > float(rsi.iloc[-2])
        trend_ok = float(fast5.iloc[-1]) > float(slow5.iloc[-1])
    else:
        touched = float(prev.high) >= float(fast5.iloc[-2]) * 0.99985
        candle_ok = float(last.close) < float(last.open) and float(last.close) < float(fast5.iloc[-1])
        momentum_ok = float(rsi.iloc[-1]) <= 45 and float(rsi.iloc[-1]) < float(rsi.iloc[-2])
        trend_ok = float(fast5.iloc[-1]) < float(slow5.iloc[-1])
    if not (touched and candle_ok and momentum_ok and trend_ok):
        return {"action": "WAIT", "reason": "5m pullback, candle close, EMA alignment and RSI must all confirm"}
    candle_time = pd.Timestamp(last.datetime).isoformat()
    return {
        "action": direction,
        "symbol": "EUR/USD",
        "candle_time": candle_time,
        "signal_time": pd.Timestamp.now(tz="UTC").isoformat(),
        "entry_window_end": (pd.Timestamp(last.datetime) + pd.Timedelta(minutes=10)).isoformat(),
        "expiry_minutes": 5,
        "rsi": round(float(rsi.iloc[-1]), 2),
        "ema20_5m": float(fast5.iloc[-1]),
        "ema50_5m": float(slow5.iloc[-1]),
        "ema20_15m": float(fast15.iloc[-1]),
        "ema50_15m": float(slow15.iloc[-1]),
        "reason": f"15m trend aligned; 5m EMA20 pullback and candle close confirmed; RSI={float(rsi.iloc[-1]):.1f}"
    }
