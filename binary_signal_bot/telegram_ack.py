"""Telegram ACK/MISS transport for synthetic or production FIRE payloads.

The host runner must call tick() on its 1-second/15-second alert loop and route
Telegram webhook updates to handle_update(). This module never places broker orders.
"""
from __future__ import annotations

import json
import os
import hmac
import logging
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


class TelegramTransportError(RuntimeError):
    pass


def _utc_now():
    return datetime.now(timezone.utc)


class TelegramAckTransport:
    def __init__(self, state_path="state/telegram_ack.json", token=None, chat_id=None,
                 api_root="https://api.telegram.org", clock=None, webhook_secret_token=None):
        self.token = token or os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat_id = str(chat_id or os.getenv("TELEGRAM_CHAT_ID") or "")
        self.webhook_secret_token = webhook_secret_token or os.getenv("TELEGRAM_WEBHOOK_SECRET")
        self.api_root = api_root.rstrip("/")
        self.path = Path(state_path)
        self.clock = clock or _utc_now

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"fires": {}, "callback_ids": []}
        except (OSError, ValueError):
            return {"fires": {}, "callback_ids": []}

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    def _api(self, method, payload):
        if not self.token:
            raise TelegramTransportError("TELEGRAM_BOT_TOKEN is required")
        request = Request(
            f"{self.api_root}/bot{self.token}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=10) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise TelegramTransportError(f"Telegram {method} failed: {type(exc).__name__}") from None
        if not result.get("ok"):
            raise TelegramTransportError(f"Telegram {method} returned ok=false")
        return result.get("result")

    @staticmethod
    def _fire_text(payload, amber=False):
        lines = [
            f"EUR/USD LIQUIDITY SWEEP — {'AMBER' if amber else 'FIRE'}",
            f"Direction: {payload['direction']}",
            f"Reference price: {payload['reference_price']}",
            f"Target expiry: {payload['target_expiry_clock']} (duration calculated on ACK)",
            "spread ok",
            "no news",
            "direction",
        ]
        return "\n".join(lines)

    def send_fire(self, fire_id, payload):
        if not self.chat_id:
            raise TelegramTransportError("TELEGRAM_CHAT_ID is required")
        now = self.clock()
        if now.tzinfo is None:
            raise TelegramTransportError("Clock must return timezone-aware time")
        data = self._read()
        fires = data.setdefault("fires", {})
        if fire_id in fires:
            raise TelegramTransportError("FIRE id already exists")
        sent_epoch = now.timestamp()
        keyboard = {"inline_keyboard": [[
            {"text": "ACK — I placed the trade", "callback_data": f"ack|{fire_id}"},
            {"text": "MISS — no trade", "callback_data": f"miss|{fire_id}"},
        ]]}
        message = self._api("sendMessage", {
            "chat_id": self.chat_id, "text": self._fire_text(payload),
            "reply_markup": keyboard, "disable_notification": False,
        })
        fires[fire_id] = {
            "payload": payload, "sent_at": sent_epoch,
            "chat_id": message["chat"]["id"], "message_id": message["message_id"],
            "status": "PENDING", "last_repeat_at": sent_epoch,
            "repeat_count": 0, "amber_sent": False, "callback_ids": [], "repeat_message_ids": [],
        }
        self._write(data)
        return message

    def _edit_original(self, fire, text, keyboard=None):
        body = {"chat_id": fire["chat_id"], "message_id": fire["message_id"], "text": text}
        if keyboard is not None:
            body["reply_markup"] = keyboard
        return self._api("editMessageText", body)

    def _answer_callback(self, callback_id, text):
        return self._api("answerCallbackQuery", {
            "callback_query_id": callback_id, "text": text, "show_alert": False,
        })

    def handle_update(self, update, now=None, webhook_secret=None):
        if not self.webhook_secret_token or not webhook_secret or not hmac.compare_digest(
                str(webhook_secret), str(self.webhook_secret_token)):
            return {"accepted": False, "reason": "unauthenticated_webhook"}
        query = update.get("callback_query") if isinstance(update, dict) else None
        if not isinstance(query, dict):
            return {"accepted": False, "reason": "not_callback"}
        callback_id = str(query.get("id", ""))
        data_value = str(query.get("data", ""))
        action, sep, fire_id = data_value.partition("|")
        if not callback_id or not sep or action not in {"ack", "miss"} or not fire_id:
            return {"accepted": False, "reason": "invalid_callback"}
        current = now or self.clock()
        if current.tzinfo is None:
            raise TelegramTransportError("Callback time must be timezone-aware")
        state = self._read()
        if callback_id in state.setdefault("callback_ids", []):
            return {"accepted": False, "reason": "duplicate_callback"}
        fire = state.setdefault("fires", {}).get(fire_id)
        if not fire:
            self._answer_callback(callback_id, "This alert is no longer available")
            return {"accepted": False, "reason": "unknown_fire"}
        if fire["status"] != "PENDING":
            self._answer_callback(callback_id, "This alert has already been closed")
            return {"accepted": False, "reason": "already_used"}
        latency = current.timestamp() - float(fire["sent_at"])
        if latency < 0 or latency > 120:
            self._answer_callback(callback_id, "Alert expired — do not trade")
            return {"accepted": False, "reason": "callback_expired"}
        message = query.get("message") or {}
        valid_message_ids = [int(fire["message_id"])] + [int(value) for value in fire.get("repeat_message_ids", [])]
        if str((message.get("chat") or {}).get("id", "")) != str(fire["chat_id"]) or int(message.get("message_id", -1)) not in valid_message_ids:
            self._answer_callback(callback_id, "Invalid alert message")
            return {"accepted": False, "reason": "message_mismatch"}
        fire["status"] = "ACK" if action == "ack" else "MISS"
        fire["callback_id"] = callback_id
        fire["callback_received_at"] = current.isoformat()
        fire["callback_latency_seconds"] = latency
        fire["callback_ids"].append(callback_id)
        state["callback_ids"].append(callback_id)
        logging.info("TELEGRAM_ACK_CALLBACK fire_id=%s callback_id=%s action=%s latency_seconds=%.3f",
                     fire_id, callback_id, action.upper(), latency)
        state["callback_ids"] = state["callback_ids"][-5000:]
        if action == "ack":
            target = float(fire["payload"]["target_expiry_epoch"])
            duration = int(round((target - current.timestamp()) / 60.0) * 60)
            actual_expiry = current.timestamp() + duration
            aligned = duration > 0 and abs(actual_expiry - target) <= 30
            fire["computed_duration_seconds"] = duration if aligned else None
            fire["expiry_alignment_ok"] = bool(aligned)
            result_text = (f"ACK RECORDED — latency {latency:.1f}s\n"
                           f"Duration: {duration}s" if aligned else
                           f"ACK RECORDED — latency {latency:.1f}s\n"
                           "Expiry alignment failed — do not trade")
            fire["status"] = "ACK" if aligned else "ACK_INVALID_EXPIRY"
        else:
            result_text = f"MISS RECORDED — latency {latency:.1f}s"
        self._edit_original(fire, result_text, {"inline_keyboard": []})
        self._answer_callback(callback_id, "Recorded")
        self._write(state)
        return {"accepted": True, "status": fire["status"],
                "callback_latency_seconds": latency,
                "computed_duration_seconds": fire.get("computed_duration_seconds")}

    def tick(self, fire_id, now=None, next_m5_close_epoch=None):
        """Call periodically from the host loop; sends 15s reminders and 60s amber."""
        current = now or self.clock()
        if current.tzinfo is None:
            raise TelegramTransportError("Tick time must be timezone-aware")
        state = self._read()
        fire = state.setdefault("fires", {}).get(fire_id)
        if not fire or fire["status"] != "PENDING":
            return {"status": "CLOSED"}
        elapsed = current.timestamp() - float(fire["sent_at"])
        hard_cut = min(float(fire["sent_at"]) + 90,
                       float(next_m5_close_epoch) if next_m5_close_epoch is not None else float("inf"))
        if current.timestamp() >= hard_cut:
            fire["status"] = "MISS_TIMEOUT"
            fire["closed_at"] = current.isoformat()
            logging.info("TELEGRAM_ACK_HARD_CUT fire_id=%s elapsed_seconds=%.3f", fire_id, elapsed)
            self._edit_original(fire, "MISS — entry window expired", {"inline_keyboard": []})
            self._write(state)
            return {"status": fire["status"]}
        if elapsed >= 60 and not fire["amber_sent"]:
            self._edit_original(fire, self._fire_text(fire["payload"], amber=True))
            fire["amber_sent"] = True
        if current.timestamp() - float(fire["last_repeat_at"]) >= 15:
            repeated = self._api("sendMessage", {
                "chat_id": fire["chat_id"],
                "text": self._fire_text(fire["payload"], amber=elapsed >= 60),
                "reply_markup": {"inline_keyboard": [[
                    {"text": "ACK", "callback_data": f"ack|{fire_id}"},
                    {"text": "MISS", "callback_data": f"miss|{fire_id}"},
                ]]},
                "disable_notification": False,
            })
            fire.setdefault("repeat_message_ids", []).append(repeated["message_id"])
            fire["last_repeat_at"] = current.timestamp()
            fire["repeat_count"] += 1
        self._write(state)
        return {"status": "PENDING", "elapsed_seconds": elapsed,
                "amber": fire["amber_sent"], "repeat_count": fire["repeat_count"]}
