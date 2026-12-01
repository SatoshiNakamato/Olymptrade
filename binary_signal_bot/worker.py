"""Standalone EUR/USD binary candlestick email worker. Alert-only; no broker execution."""
import json, os, signal, smtplib, tempfile, time
from datetime import datetime, time as clock_time, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo
from .data import fetch_closed_candles
from .strict_strategy import evaluate_strict

IST = ZoneInfo("Asia/Kolkata")
NEW_YORK = ZoneInfo("America/New_York")
STOP = False
POLL_SECONDS = 20
SCAN_START = clock_time(11, 30)
FX_FRIDAY_CLOSE = clock_time(17, 0)
FX_SUNDAY_OPEN = clock_time(17, 5)
STATE_FILE = os.environ.get("EURUSD_STATE_FILE", ".eurusd_binary_state.json")


def log(message):
    print(f"[{datetime.now(IST).isoformat(timespec='seconds')}] {message}", flush=True)


def _stop(signum, frame):
    global STOP
    STOP = True
    log(f"STOP_REQUESTED signal={signum}")


def _market_is_open(now):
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


def _load_state(path=STATE_FILE):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        if isinstance(state, dict):
            return state
        # Migrate the old state file, which contained only a candle timestamp string.
        if isinstance(state, str):
            return {"last_emailed_candle": state}
        return {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError) as exc:
        log(f"STATE_LOAD_WARNING {type(exc).__name__}: starting without persisted state")
        return {}


def _save_state(state, path=STATE_FILE):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix=".eurusd-state-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _load_last_candle(path=STATE_FILE):
    value = _load_state(path).get("last_emailed_candle")
    return value if isinstance(value, str) else None


def _save_last_candle(candle, path=STATE_FILE):
    state = _load_state(path)
    state["last_emailed_candle"] = candle
    _save_state(state, path)


def _resolve_pending_outcome(m5, state):
    """Resolve the previous prediction only after its full 5m outcome candle closes."""
    pending = state.get("pending_signal")
    if not isinstance(pending, dict):
        return None
    try:
        confirmation_open = datetime.fromisoformat(pending["candle_time"].replace("Z", "+00:00"))
        outcome_open = confirmation_open + timedelta(minutes=5)
        expected_direction = pending["action"]
    except (KeyError, TypeError, ValueError):
        state.pop("pending_signal", None)
        return "INVALID_PENDING_STATE"
    candle = next((row for row in m5 if row["datetime"] == outcome_open), None)
    if candle is None:
        return None
    if candle["close"] == candle["open"]:
        check = "DOJI"
    elif (expected_direction == "BUY" and candle["close"] > candle["open"]) or (
        expected_direction == "SELL" and candle["close"] < candle["open"]
    ):
        check = "DIRECTION_MATCH"
    else:
        check = "DIRECTION_MISMATCH"
    # Candle colour is not a binary-options result: entry quote and exact expiry
    # settlement are unknown. Never call this WIN/LOSS or use it for recovery.
    state["previous_outcome"] = {
        "direction_check": check,
        "pattern": pending.get("pattern"),
        "action": expected_direction,
        "outcome_candle_time": outcome_open.isoformat(),
    }
    state.pop("pending_signal", None)
    state.pop("recovery_after_loss", None)
    return check


def _remaining_signal_window(candle_time, now=None):
    """Seconds left until the candle immediately after confirmation closes."""
    stamp = datetime.fromisoformat(candle_time.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0, int((stamp + timedelta(minutes=10) - current).total_seconds()))


def _format_candle_details(details):
    if not isinstance(details, dict):
        return "unavailable"
    return (
        f"O={details.get('open', 0):.6f} H={details.get('high', 0):.6f} "
        f"L={details.get('low', 0):.6f} C={details.get('close', 0):.6f}; "
        f"body={details.get('body', 0):.6f}, "
        f"upper_wick={details.get('upper_wick', 0):.6f}, "
        f"lower_wick={details.get('lower_wick', 0):.6f}, "
        f"range={details.get('range', 0):.6f}"
    )


def _send(signal_data):
    sender, password = os.environ.get("GMAIL_SENDER"), os.environ.get("GMAIL_APP_PASSWORD")
    recipient = os.environ.get("ALERT_TO")
    if not sender or not password or not recipient:
        raise RuntimeError("Missing GMAIL_SENDER, GMAIL_APP_PASSWORD or ALERT_TO environment variable")
    action = "UP" if signal_data["action"] == "BUY" else "DOWN"
    msg = EmailMessage()
    msg["Subject"] = f"EUR/USD — CALL {action}"
    msg["From"], msg["To"] = sender, recipient
    remaining = max(0, int(signal_data["suggested_expiry_seconds"]))
    alert_sent_time = datetime.fromisoformat(
        signal_data.get("alert_sent_time", datetime.now(timezone.utc).isoformat())
    )
    if alert_sent_time.tzinfo is None:
        alert_sent_time = alert_sent_time.replace(tzinfo=timezone.utc)
    detected_at = alert_sent_time.astimezone(IST).strftime("%I:%M:%S %p").lstrip("0")
    remaining_minutes, remaining_seconds = divmod(remaining, 60)
    pattern = signal_data.get("pattern") or "Unavailable"
    quality = signal_data.get("quality_score", "N/A")
    grade = signal_data.get("quality_grade") or "N/A"
    plain_body = (
        f"DETECTED AT: {detected_at} IST\\n"
        f"\\n"
        f"EUR/USD — CALL {action}\\n"
        f"\\n"
        f"Pattern: {pattern}\\n"
        f"\\n"
        f"Signal quality: {quality}/100 ({grade})\\n"
        f"\\n"
        f"Time remaining: {remaining_minutes} min {remaining_seconds} sec\\n"
    )
    msg.set_content(plain_body)
    msg.add_alternative(
        f"<html><body>"
        f"<p><strong>DETECTED AT: {detected_at} IST</strong></p>"
        f"<p>EUR/USD — CALL {action}</p>"
        f"<p>Pattern: {pattern}</p>"
        f"<p>Signal quality: {quality}/100 ({grade})</p>"
        f"<p>Time remaining: {remaining_minutes} min {remaining_seconds} sec</p>"
        f"</body></html>",
        subtype="html",
    )
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg)


def _in_scan_window(now):
    local = now.astimezone(IST)
    if not _market_is_open(now):
        return False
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
    log("EURUSD_BINARY_CANDLESTICK_BOT_STARTED patterns=18 confirmation=next_completed_5m_candle prediction=following_5m_candle poll_seconds=20 alert_only=true pandas=false price_feed=biquote_external olymptrade_chart_match=unverified")
    state = _load_state()
    last_candle = state.get("last_emailed_candle")
    log(f"DEDUPE_STATE_LOADED last_emailed_candle={last_candle or 'none'}")
    while not STOP:
        now = datetime.now(timezone.utc)
        if not _in_scan_window(now):
            delay = int(_seconds_until_start(now))
            log(f"IDLE_WAIT market_open={_market_is_open(now)} until_next_1130_IST seconds={delay}")
            for _ in range(delay):
                if STOP:
                    break
                time.sleep(1)
            continue
        try:
            m5 = fetch_closed_candles("5m", 288)
            m15 = fetch_closed_candles("15m", 192)
            outcome = _resolve_pending_outcome(m5, state)
            if outcome:
                log(f"PREVIOUS_SIGNAL_OUTCOME outcome={outcome} details={state.get('previous_outcome')}")
                _save_state(state)
            scan_time = datetime.now(timezone.utc)
            result = evaluate_strict(m5, m15, now=scan_time)
            log(f"CANDLESTICK_LIVE action={result.get('action')} pattern={result.get('pattern', 'none')} reason={result.get('reason')} candle={result.get('candle_time', 'none')}")
            candle = result.get("candle_time")
            if result.get("action") in {"BUY", "SELL"} and candle and candle != last_candle:
                alert_time = datetime.now(timezone.utc)
                remaining = _remaining_signal_window(candle, alert_time)
                result["alert_sent_time"] = alert_time.isoformat()
                result["suggested_expiry_seconds"] = remaining
                previous = state.get("previous_outcome")
                result["previous_direction_check"] = (
                    previous.get("direction_check") if isinstance(previous, dict) else None
                )
                _send(result)
                state["last_emailed_candle"] = candle
                state["pending_signal"] = {
                    "action": result["action"], "pattern": result["pattern"],
                    "candle_time": candle,
                }
                state.pop("recovery_after_loss", None)
                state.pop("previous_outcome", None)
                _save_state(state)
                last_candle = candle
                signal_time = datetime.fromisoformat(result.get("signal_time", alert_time.isoformat()))
                alert_delay = max(0, int((alert_time - signal_time).total_seconds()))
                log(f"SIGNAL_EMAIL_SENT direction={'UP' if result['action']=='BUY' else 'DOWN'} pattern={result['pattern']} candle={candle} previous_direction_check={result.get('previous_direction_check') or 'none'} alert_delay_seconds={alert_delay} target_candle_seconds_left={remaining}")
            else:
                log(f"NO_SIGNAL reason={result.get('reason', 'already_alerted_for_candle')}")
        except Exception as exc:
            log(f"SCAN_ERROR {type(exc).__name__}: {exc}; no signal sent")
        for _ in range(POLL_SECONDS):
            if STOP:
                break
            time.sleep(1)
    log("EURUSD_BINARY_CANDLESTICK_BOT_STOPPED")


if __name__ == "__main__":
    main()
