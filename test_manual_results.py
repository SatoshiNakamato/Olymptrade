import csv
import os
import tempfile
import unittest

from binary_signal_bot.manual_results import submit_manual_result


class ManualResultTests(unittest.TestCase):
    def test_manual_result_is_journaled_once_for_placed_trade(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "journal.csv")
            state = {"daily_lock": True, "result_recorded": False,
                     "consecutive_losses": 0}
            updated = submit_manual_result(
                state, "WIN", "2026-12-03", 82.5, path,
                context={"block": "LONDON", "direction": "CALL"},
            )
            self.assertEqual(updated["last_result"], "WIN")
            with open(path, newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["result"], "WIN")
            self.assertEqual(rows[0]["payout_percent"], "82.5")

    def test_invalid_result_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                submit_manual_result(
                    {"daily_lock": True}, "MAYBE", "2026-12-03", 80,
                    os.path.join(folder, "journal.csv"),
                )


if __name__ == "__main__":
    unittest.main()
