""""Standalone EUR/USD binary signal email worker. Alert-only; no broker execution."""
import os, signal, smtplib, time
from datetime import datetime, time as clock_time, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo
from .data import fetch_closed_candles, MarketDataError
from .strategy import evaluate

IST = ZoneInfo("Asia/Kolkata")
NEW_YORK = ZoneInfo("America/New_York")
STOP = False
POLL_SECONDS = 20
SCAN_START = clock_time(11, 30)
FX_FRIDAY_CLOSE = clock_time(17, 0)
FX_SUNDAY_OPEN = clock_time(17, 5)

def log(message):
    print(f"[{datetime.now(IST).isoformat(timespec='seconds')}] {message}", flush=True)

def _stop(signum, frame):
    global STOP
    STOP = True
    log(f"STOP_REQUESTED signal={signum}")

def _market_is_open(now):
    """Approximate global spot-FX session; New York clock handles DST."""
    ny = now.astimezone(NEW_YORK)
    weekday = ny.weekday()
    local_time = ny.time().replace(tzinfo=None)
    if weekday < 4:
        return True
    if weekday == 4:
        return local_time < FX_FRIDAY_CLOSE
    if weekday == 6:
        return local_time >= FX_SUNDAY_OPEN
    return False

def _send(signal_data):
    sender, password = os.environ.get("GMAIL_SENDER"), os.environ.get("GMAIL_APP_PASSWORD")
    recipient = os.environ.get("ALERT_TO")
    if not sender or not password or not recipient:
        raise RuntimeError("Missing GMAIL_SENDER, GMAIL_APP_PASSWORD or ALERT_TO environment variable")
    action = "UP" if signal_data["action"] == "BUY" else "DOWN"
    msg = EmailMessage()
    msg["Subject"] = f"{action} EUR/USD | 5-minute binary signal"
    msg["From"], msg["To"] = sender, recipient
    msg.set_content(
        f"EUR/USD {action} SIGNAL — ALERT ONLY\\n\\nDirection: {action}\\n"
        f"Price feed: external Biquote feed; exact match to Olymptrade live chart is NOT verified.\\n"
        f"Chart: 5-minute; trend filter: 15-minute\\n"
        f"Suggested remaining expiry: {signal_data['suggested_expiry_seconds']} seconds\\n"
        f"Completed candle (UTC): {signal_data['candle_time']}\\n"
        f"Alert generated (UTC): {signal_data['signal_time']}\\n"
        f"Entry window ends (UTC): {signal_data['entry_window_end']}\\n"
        f"RSI(14): {signal_data['rsi']}\\n"
        f"5m EMA20/EMA50: {signal_data['ema20_5m']:.5f} / {signal_data['ema50_5m']:.5f}\\n"
        f"15m EMA20/EMA50: {signal_data['ema20_15m']:.5f} / {signal_data['ema50_15m']:.5f}\\n\\n"
        f"Confirmation: {signal_data['reason']}\\n\\n"
        "Before acting, compare the direction and current quote with Olymptrade's LIVE EUR/USD chart (not EUR/USD OTC). "
        "Do not use this alert if the live asset is closed or the prices disagree. "
        "This alert does not place trades or increase stake."
    )
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg)

def _in_scan_window(now):
    local = now.astimezone(IST)
    if not _market_is_open(now):
        return False
    # Normal daily start Mon-Fri; allow Friday's live FX session to continue
    # into Saturday IST until the New York Friday close.
    return (local.weekday() < 5 and local.time().replace(tzinfo=None) >= SCAN_START) or local.weekday() == 5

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
    log("EURUSD_BINARY_BOT_STARTED symbol=EUR/USD start_time=11:30_IST weekdays=true friday_session_continues_until_new_york_17:00=true poll_seconds=20 alert_only=true pandas=false price_feed=biquote_external olymptrade_chart_match=unverified")
    last_candle = None
    while not STOP:
        now = datetime.now(timezone.utc)
        if not _in_scan_window(now):
            delay = int(_seconds_until_start(now))
            log(f"IDLE_WAIT market_open={_market_is_open(now)} until_next_1130_IST seconds={delay}")
            for _ in range(delay):
                if STOP: break
                time.sleep(1)
            continue
        try:
            m5 = fetch_closed_candles("5m", 288)
            m15 = fetch_closed_candles("15m", 192)
            result = evaluate(m5, m15, now=datetime.now(timezone.utc))
            candle = result.get("candle_time")
            if result.get("action") in {"BUY", "SELL"} and candle and candle != last_candle:
                candle_dt = datetime.fromisoformat(candle.replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - candle_dt).total_seconds() - 300
                if age > 60:
                    log(f"SIGNAL_REJECTED_LATE direction={result['action']} candle={candle} delay_seconds={int(age)}")
                elif age < -5:
                    log(f"SIGNAL_REJECTED_EARLY candle={candle}")
                else:
                    result["suggested_expiry_seconds"] = max(1, 300 - max(0, int(age)))
                    _send(result)
                    last_candle = candle
                    log(f"SIGNAL_EMAIL_SENT direction={'UP' if result['action']=='BUY' else 'DOWN'} candle={candle} alert_delay_seconds={max(0,int(age))} suggested_expiry_seconds={result['suggested_expiry_seconds']}")
            else:
                log(f"NO_SIGNAL reason={result.get('reason','already_alerted_for_candle')}")
        except Exception as exc:
            log(f"SCAN_ERROR {type(exc).__name__}: {exc}; no signal sent")
        for _ in range(POLL_SECONDS):
            if STOP: break
            time.sleep(1)
    log("EURUSD_BINARY_BOT_STOPPED")

if __name__ == "__main__":
    main()
