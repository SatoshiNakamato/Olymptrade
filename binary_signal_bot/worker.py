"""Standalone EUR/USD binary signal email worker. Alert-only; no broker execution."""
import os
import signal
import smtplib
import time
from datetime import datetime, time as clock_time, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import pandas as pd

from .data import fetch_closed_candles, MarketDataError
from .strategy import evaluate

IST = ZoneInfo("Asia/Kolkata")
STOP = False
POLL_SECONDS = 20
SCAN_START = clock_time(11, 30)


def log(message):
    print(f"[{datetime.now(IST).isoformat(timespec='seconds')}] {message}", flush=True)


def _stop(signum, frame):
    global STOP
    STOP = True
    log(f"STOP_REQUESTED signal={signum}")


def _send(signal_data):
    sender = os.environ.get("GMAIL_SENDER")
    password = os.environ.get("GMAIL_APP_PASSWORD")
    recipient = os.environ.get("ALERT_TO", "Ineed2pnaga@gmail.com")
    if not sender or not password or not recipient:
        raise RuntimeError("Missing GMAIL_SENDER, GMAIL_APP_PASSWORD or ALERT_TO environment variable")
    action = "UP" if signal_data["action"] == "BUY" else "DOWN"
    msg = EmailMessage()
    msg["Subject"] = f"{action} EUR/USD | 5-minute binary signal"
    msg["From"], msg["To"] = sender, recipient
    msg.set_content(
        f"EUR/USD {action} SIGNAL — ALERT ONLY\n\n"
        f"Direction: {action}\n"
        f"Chart: 5-minute candles\nSuggested expiry to align with next candle close: {signal_data.get('suggested_expiry_seconds', 300)} seconds\n"
        f"Completed candle (UTC): {signal_data['candle_time']}\n"
        f"Alert generated (UTC): {signal_data['signal_time']}\n"
        f"Entry window ends (UTC): {signal_data['entry_window_end']}\n"
        f"RSI(14): {signal_data['rsi']}\n"
        f"5m EMA20: {signal_data['ema20_5m']:.5f}\n5m EMA50: {signal_data['ema50_5m']:.5f}\n"
        f"15m EMA20: {signal_data['ema20_15m']:.5f}\n15m EMA50: {signal_data['ema50_15m']:.5f}\n\n"
        f"Confirmation: {signal_data['reason']}\n\n"
        "IMPORTANT: This is a technical alert, not a sure-shot prediction. Verify the live Olymptrade quote and ensure the entry window has not expired. Ignore late alerts. The bot does not place trades."
    )
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg)


def _in_scan_window(now):
    local = now.astimezone(IST)
    return local.weekday() < 5 and local.time().replace(tzinfo=None) >= SCAN_START


def _seconds_until_start(now):
    local = now.astimezone(IST)
    start = local.replace(hour=11, minute=30, second=0, microsecond=0)
    if local >= start:
        start += timedelta(days=1)
    while start.weekday() >= 5:
        start += timedelta(days=1)
    return max(1, (start.astimezone(timezone.utc) - now).total_seconds())


def main():
    global STOP
    STOP = False
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log("EURUSD_BINARY_BOT_STARTED symbol=EUR/USD start_time=11:30_IST weekdays=true poll_seconds=20 alert_only=true")
    last_candle = None
    while not STOP:
        now = datetime.now(timezone.utc)
        if not _in_scan_window(now):
            delay = _seconds_until_start(now)
            log(f"IDLE_WAIT until_next_1130_IST seconds={int(delay)}")
            for _ in range(int(delay)):
                if STOP:
                    break
                time.sleep(min(1, delay))
                delay -= 1
            continue
        try:
            m5 = fetch_closed_candles("5m", 288)
            m15 = fetch_closed_candles("15m", 192)
            result = evaluate(m5, m15, now=pd.Timestamp.now(tz="UTC"))
            candle = result.get("candle_time")
            if result.get("action") in {"BUY", "SELL"} and candle and candle != last_candle:
                age = (datetime.now(timezone.utc) - pd.Timestamp(candle).to_pydatetime()).total_seconds() - 300
                if age > 60:
                    log(f"SIGNAL_REJECTED_LATE direction={result['action']} candle={candle} delay_seconds={int(age)}")
                else:
                    result["suggested_expiry_seconds"] = max(60, 300 - int(max(0, age)))
                    _send(result)
                    last_candle = candle
                    log(f"SIGNAL_EMAIL_SENT direction={'UP' if result['action'] == 'BUY' else 'DOWN'} candle={candle} alert_delay_seconds={max(0,int(age))} suggested_expiry_seconds={result['suggested_expiry_seconds']}")
            else:
                log(f"NO_SIGNAL reason={result.get('reason','already_alerted_for_candle')}")
        except (MarketDataError, Exception) as exc:
            log(f"SCAN_ERROR {type(exc).__name__}: {exc}; no signal sent")
        for _ in range(POLL_SECONDS):
            if STOP:
                break
            time.sleep(1)
    log("EURUSD_BINARY_BOT_STOPPED")


if __name__ == "__main__":
    main()
