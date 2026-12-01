"""Standalone EUR/USD binary candlestick email worker. Alert-only; no broker execution."""
import json, os, signal, smtplib, tempfile, time
from datetime import datetime, time as clock_time, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo
from .data import fetch_closed_candles
from .strict_strategy import evaluate_early_setup, evaluate_recovery_confirmation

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


def _candle_colour(details):
    """Describe the completed candle's OHLC colour; never use it as a filter."""
    if not isinstance(details, dict) or "open" not in details or "close" not in details:
        return "UNAVAILABLE"
    if details["close"] > details["open"]:
        return "GREEN"
    if details["close"] < details["open"]:
        return "RED"
    return "DOJI"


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
    if signal_data.get("recovery_confirmation"):
        direction = "UP" if signal_data["action"] == "BUY" else "DOWN"
        detected_at = datetime.fromisoformat(signal_data.get("alert_sent_time", datetime.now(timezone.utc).isoformat()))
        if detected_at.tzinfo is None:
            detected_at = detected_at.replace(tzinfo=timezone.utc)
        detected_label = detected_at.astimezone(IST).strftime("%I:%M:%S %p").lstrip("0")
        msg = EmailMessage()
        msg["Subject"] = f"EUR/USD — MARTINGALE {direction}"
        msg["From"], msg["To"] = sender, recipient
        msg.set_content(
            f"DETECTED AT: {detected_label} IST\n\n"
            f"POSSIBLE {direction} RECOVERY CONFIRMATION\n\n"
            f"PREVIOUS CANDLE: {_candle_colour(signal_data.get('confirmation_candle_details'))} (recovery confirmation)\\n\\n"
            f"{signal_data.get('reason', '')}\\n\\n"
            "Alert only. Not a certain outcome. Decide yourself whether to act."
        )
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
            smtp.login(sender, password)
            smtp.send_message(msg)
        return
    raw_action = signal_data["action"]
    action = "UP" if raw_action == "BUY" else "DOWN" if raw_action == "SELL" else "MIXED"
    detected_at = datetime.fromisoformat(
        signal_data.get("alert_sent_time", datetime.now(timezone.utc).isoformat())
    )
    if detected_at.tzinfo is None:
        detected_at = detected_at.replace(tzinfo=timezone.utc)
    detected_label = detected_at.astimezone(IST).strftime("%I:%M:%S %p").lstrip("0")
    pattern = signal_data.get("pattern") or "Candlestick pattern"
    if action == "UP":
        subject = "EUR/USD — EARLY SETUP CALL UP"
        instruction = (
            "NEXT CANDLE: WAIT FOR IT TO CLOSE.\n"
            "CALL UP check: bigger GREEN body than the setup candle OR a longer LOWER wick."
        )
        decision = ""
    elif action == "DOWN":
        subject = "EUR/USD — EARLY SETUP CALL DOWN"
        instruction = (
            "NEXT CANDLE: WAIT FOR IT TO CLOSE.\n"
            "CALL DOWN check: bigger RED body than the setup candle OR a longer UPPER wick."
        )
        decision = ""
    else:
        subject = "EUR/USD — MIXED SETUP — WAIT"
        instruction = (
            "NEXT CANDLE: WAIT FOR IT TO CLOSE.\n"
            "CALL UP check: bigger GREEN body than the setup candle OR a longer LOWER wick.\n"
            "CALL DOWN check: bigger RED body than the setup candle OR a longer UPPER wick."
        )
        decision = (
            "\nDECISION: Choose UP only if its check qualifies and DOWN does not. "
            "Choose DOWN only if its check qualifies and UP does not. "
            "If both or neither qualify, NO CALL."
        )
    label = "MIXED SETUP: WAIT" if action == "MIXED" else f"EARLY SETUP: CALL {action}"
    plain_body = (
        f"DETECTED AT: {detected_label} IST\n\n"
        f"EUR/USD — {label}\n\n"
        f"Patterns: {pattern}\\n"
        f"PREVIOUS CANDLE: {_candle_colour(signal_data.get('setup_candle_details'))}\\n\\n"
        f"{instruction}{decision}\\n"
    )
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"], msg["To"] = sender, recipient
    msg.set_content(plain_body)
    html_lines = instruction.splitlines()
    msg.add_alternative(
        "<html><body>"
        f"<p><strong>DETECTED AT: {detected_label} IST</strong></p>"
        f"<p>EUR/USD — {label}</p>"
        f"<p>Patterns: {pattern}</p>"
        f"<p>PREVIOUS CANDLE: {_candle_colour(signal_data.get('setup_candle_details'))}</p>"
        + "".join(f"<p>{line}</p>" for line in html_lines)
        + (f"<p>{decision.strip()}</p>" if decision else "")
        + "</body></html>",
        subtype="html",
    )
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg)

def _restore_last_setup_slot(state):
    """Restore the persisted slot key, with compatibility for older timestamp state."""
    slot = state.get("last_early_setup_slot")
    if isinstance(slot, (str, int)) and str(slot).isdigit():
        return str(slot)
    legacy_candle = state.get("last_early_setup_candle")
    return _setup_slot_key(legacy_candle or slot)


def _handle_pending_recovery(state, m5, m15, scan_time, path=STATE_FILE):
    """Evaluate the next completed candle for a pending recovery exactly once."""
    pending = state.get("pending_recovery_setup")
    if not isinstance(pending, dict):
        return None
    try:
        setup_time = datetime.fromisoformat(pending["candle_time"].replace("Z", "+00:00"))
        if setup_time.tzinfo is None:
            setup_time = setup_time.replace(tzinfo=timezone.utc)
        confirmation_time = setup_time + timedelta(minutes=5)
        confirmation = next((row for row in m5 if row["datetime"] == confirmation_time), None)
        if confirmation is None:
            return None
        recovery = evaluate_recovery_confirmation(
            pending["direction"], pending["setup_candle"], confirmation, m15, now=scan_time
        )
        log(f"RECOVERY_CHECK action={recovery.get('action')} reason={recovery.get('reason')}")
        if recovery.get("recovery_confirmation"):
            recovery["alert_sent_time"] = scan_time.isoformat()
            _send(recovery)
            log(f"RECOVERY_CONFIRMATION_EMAIL_SENT direction={recovery['action']}")
        state.pop("pending_recovery_setup", None)
        _save_state(state, path)
        return recovery
    except (KeyError, TypeError, ValueError) as exc:
        log(f"RECOVERY_STATE_WARNING {type(exc).__name__}: {exc}")
        state.pop("pending_recovery_setup", None)
        _save_state(state, path)
        return None


def _setup_slot_key(candle_time):
    """Return a stable UTC 5-minute slot key, independent of timestamp formatting."""
    if not isinstance(candle_time, str):
        return None
    try:
        stamp = datetime.fromisoformat(candle_time.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return str(int(stamp.timestamp()) // 300)
    except (TypeError, ValueError, OverflowError):
        return None


def _alert_cooldown_remaining(state, now, cooldown=timedelta(minutes=5)):
    """Return seconds remaining before another normal setup email may be sent."""
    value = state.get("last_early_setup_alert_at")
    if not isinstance(value, str):
        return 0
    try:
        previous = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        current = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return max(0, int((previous + cooldown - current).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return 0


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
    log("EURUSD_BINARY_CANDLESTICK_BOT_STARTED patterns=18 mode=early_setup_plus_opposite_color_recovery_confirmation poll_seconds=20 alert_only=true pandas=false price_feed=biquote_external olymptrade_chart_match=unverified")
    state = _load_state()
    last_setup = _restore_last_setup_slot(state)
    log(f"EARLY_SETUP_DEDUPE_LOADED last_setup={last_setup or 'none'}")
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
            scan_time = datetime.now(timezone.utc)
            _handle_pending_recovery(state, m5, m15, scan_time)
            result = evaluate_early_setup(m5, m15, now=scan_time)
            log(f"EARLY_SETUP_SCAN action={result.get('action')} pattern={result.get('pattern', 'none')} reason={result.get('reason')} candle={result.get('pattern_candle_time', 'none')}")
            candle = result.get("pattern_candle_time")
            setup_slot = _setup_slot_key(candle)
            if result.get("action") in {"BUY", "SELL"} and setup_slot and setup_slot != last_setup:
                alert_time = datetime.now(timezone.utc)
                cooldown = _alert_cooldown_remaining(state, alert_time)
                if cooldown:
                    # Consume this setup candle while cooling down; do not send
                    # a stale signal after the cooldown expires.
                    state["last_early_setup_candle"] = candle
                    state["last_early_setup_slot"] = setup_slot
                    _save_state(state)
                    last_setup = setup_slot
                    log(f"EARLY_SETUP_SUPPRESSED reason=alert_cooldown remaining_seconds={cooldown} candidate={result['action']}")
                else:
                    result["alert_sent_time"] = alert_time.isoformat()
                    _send(result)
                    state["last_early_setup_candle"] = candle
                    state["last_early_setup_slot"] = setup_slot
                    state["last_early_setup_alert_at"] = alert_time.isoformat()
                    state["pending_recovery_setup"] = {
                        "direction": result["action"],
                        "candle_time": candle,
                        "setup_candle": result["setup_candle_details"],
                    }
                    _save_state(state)
                    last_setup = setup_slot
                    log(f"EARLY_SETUP_EMAIL_SENT direction={result['action']} pattern={result['pattern']} candle={candle} slot={setup_slot}")
            else:
                log(f"NO_EARLY_SETUP reason={result.get('reason', 'already_alerted_for_setup_candle')}")
        except Exception as exc:
            log(f"SCAN_ERROR {type(exc).__name__}: {exc}; no signal sent")
        for _ in range(POLL_SECONDS):
            if STOP:
                break
            time.sleep(1)
    log("EURUSD_BINARY_CANDLESTICK_BOT_STOPPED")


if __name__ == "__main__":
    main()
