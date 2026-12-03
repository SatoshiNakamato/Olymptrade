import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from binary_signal_bot.telegram_ack import TelegramAckTransport

UTC = timezone.utc


class FakeTelegram(TelegramAckTransport):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []

    def _api(self, method, payload):
        self.calls.append((method, payload))
        if method == "sendMessage":
            return {"message_id": 77 + sum(1 for name, _ in self.calls if name == "sendMessage"),
                    "chat": {"id": 123}}
        return {"ok": True}


class TelegramAckTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
        self.bot = FakeTelegram(self.tmp.name + "/state.json", token="synthetic",
                                chat_id="123", clock=lambda: self.now,
                                webhook_secret_token="synthetic-secret")
        self.payload = {"direction": "CALL UP", "reference_price": "1.1000",
                        "target_expiry_epoch": self.now.timestamp() + 600,
                        "target_expiry_clock": "08:10:00 UTC"}

    def tearDown(self):
        self.tmp.cleanup()

    def fire(self):
        return self.bot.send_fire("fire-001", self.payload)

    def update(self, action, callback_id="cb-1", message_id=78):
        return {"callback_query": {"id": callback_id, "data": action + "|fire-001",
            "message": {"message_id": message_id, "chat": {"id": 123}}}}

    def test_fire_contains_three_line_checklist_and_ack_miss_buttons(self):
        self.fire()
        method, payload = self.bot.calls[0]
        self.assertEqual(method, "sendMessage")
        self.assertIn("spread ok / no news / direction", payload["text"])
        self.assertEqual(len(payload["reply_markup"]["inline_keyboard"][0]), 2)

    def test_ack_is_single_use_edits_original_and_computes_duration(self):
        self.fire()
        result = self.bot.handle_update(self.update("ack"), now=self.now + timedelta(seconds=12), webhook_secret="synthetic-secret")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["status"], "ACK")
        self.assertEqual(result["computed_duration_seconds"], 600)
        self.assertTrue(any(name == "editMessageText" for name, _ in self.bot.calls))
        duplicate = self.bot.handle_update(self.update("ack", "cb-2"), now=self.now + timedelta(seconds=13), webhook_secret="synthetic-secret")
        self.assertFalse(duplicate["accepted"])
        self.assertEqual(duplicate["reason"], "already_used")

    def test_callback_older_than_120_seconds_is_rejected(self):
        self.fire()
        result = self.bot.handle_update(self.update("miss"), now=self.now + timedelta(seconds=121), webhook_secret="synthetic-secret")
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "callback_expired")

    def test_webhook_rejects_missing_or_wrong_secret(self):
        self.fire()
        update = self.update("ack")
        self.assertEqual(self.bot.handle_update(update, now=self.now)["reason"],
                         "unauthenticated_webhook")
        self.assertEqual(self.bot.handle_update(update, now=self.now,
                         webhook_secret="wrong")["reason"], "unauthenticated_webhook")

    def test_miss_closes_alert_without_ack(self):
        self.fire()
        result = self.bot.handle_update(self.update("miss"), now=self.now + timedelta(seconds=5), webhook_secret="synthetic-secret")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["status"], "MISS")

    def test_tick_repeats_at_15_seconds_amber_at_60_and_hard_cuts_at_90(self):
        self.fire()
        self.bot.tick("fire-001", now=self.now + timedelta(seconds=15))
        self.assertEqual(sum(name == "sendMessage" for name, _ in self.bot.calls), 2)
        amber = self.bot.tick("fire-001", now=self.now + timedelta(seconds=60))
        self.assertTrue(amber["amber"])
        cut = self.bot.tick("fire-001", now=self.now + timedelta(seconds=90))
        self.assertEqual(cut["status"], "MISS_TIMEOUT")


if __name__ == "__main__":
    unittest.main()
